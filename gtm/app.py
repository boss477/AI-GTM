import os
import secrets
from io import BytesIO
from pathlib import Path
from typing import Any, TypeVar

from flask import Flask, Response, jsonify, render_template, request, send_file, session
from pydantic import BaseModel, ValidationError

from gtm.config import Settings
from gtm.dispatch import Dispatcher
from gtm.gate import PROPOSABLE, GateError, NotFound, Queue
from gtm.schemas import (
    Controls,
    DraftChoice,
    Outcome,
    Rejection,
    Resume,
    Revision,
    Settlement,
    Suppression,
    Unsuppression,
)

Body = TypeVar("Body", bound=BaseModel)


def create_app(
    data_dir: Path | None = None,
    settings: Settings | None = None,
    dispatcher: Dispatcher | None = None,
) -> Flask:
    settings = settings or Settings.from_env()
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        MAX_CONTENT_LENGTH=32768,
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
    )
    queue = Queue(
        (data_dir or Path(os.getenv("GTM_DATA_DIR", ".demo"))) / "queue.sqlite3",
        settings,
        dispatcher,
    )
    app.extensions["queue"] = queue

    @app.before_request
    def protect_writes() -> tuple[Response, int] | None:
        if request.method == "POST":
            token = session.get("csrf", "")
            supplied = request.headers.get("X-CSRF-Token", "")
            if not token or not secrets.compare_digest(token, supplied):
                return jsonify(error="Refresh the dashboard and use its CSRF token"), 403
        return None

    @app.after_request
    def headers(response: Response) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'"
        )
        return response

    def parse(model: type[Body]) -> Body:
        return model.model_validate(request.get_json(silent=True))

    @app.errorhandler(ValidationError)
    def invalid(_: ValidationError) -> tuple[Response, int]:
        return jsonify(error="Request body does not match the expected schema"), 400

    @app.errorhandler(NotFound)
    def missing(exc: NotFound) -> tuple[Response, int]:
        return jsonify(error=str(exc)), 404

    @app.errorhandler(GateError)
    def refused(exc: GateError) -> tuple[Response, int]:
        return jsonify(error=str(exc)), 409

    @app.get("/")
    def dashboard() -> str:
        session.setdefault("csrf", secrets.token_hex(32))
        return render_template(
            "dashboard.html",
            csrf=session["csrf"],
            kinds=PROPOSABLE,
            live=settings.external_calls,
        )

    @app.get("/health")
    def health() -> Response:
        return jsonify(
            status="ok",
            mode="live" if settings.external_calls else "fixture",
            external_calls=settings.external_calls,
        )

    @app.get("/results")
    def results_page() -> str:
        session.setdefault("csrf", secrets.token_hex(32))
        return render_template("results.html", csrf=session["csrf"])

    @app.get("/api/results")
    def results() -> Response:
        return jsonify(queue.results())

    @app.post("/api/replies/check")
    def check_replies() -> tuple[Response, int]:
        if request.get_data():
            return jsonify(error="This action takes no body"), 400
        return jsonify(queue.check_replies()), 200

    @app.post("/api/followups/resume")
    def resume_followups() -> Response:
        body = parse(Resume)
        queue.resume_followups(body.address, body.mode)
        return jsonify(status="ok")

    @app.get("/api/state")
    def state() -> Response:
        queue.recover()
        return jsonify(queue.snapshot())

    @app.post("/api/plans")
    def propose() -> tuple[Response, int]:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or set(body) != {"kind"}:
            return jsonify(error="Provide only an agent kind; input is seeded and immutable"), 400
        kind = body["kind"]
        if not isinstance(kind, str) or kind not in PROPOSABLE:
            return jsonify(error="Unknown agent kind"), 400
        return jsonify(id=queue.propose(kind)), 201

    @app.post("/api/plans/<int:plan_id>/<action>")
    def transition(plan_id: int, action: str) -> tuple[Response, int]:
        if action not in ("approve", "execute"):
            return jsonify(error="Unknown action"), 400
        # Never accept replacement input on an already approved plan.
        if request.get_data():
            return jsonify(error="This action takes no body"), 400
        queue.transition(plan_id, action)
        return jsonify(status="ok"), 200

    @app.post("/api/plans/<int:plan_id>/messages")
    def message(plan_id: int) -> tuple[Response, int]:
        choice = parse(DraftChoice)
        number = queue.propose_message(plan_id, choice.lead, choice.step, choice.connector)
        return jsonify(id=number), 201

    @app.post("/api/plans/<int:plan_id>/revise")
    def revise(plan_id: int) -> tuple[Response, int]:
        edit = parse(Revision)
        return jsonify(id=queue.revise(plan_id, edit.subject, edit.body)), 201

    @app.post("/api/plans/<int:plan_id>/outcome")
    def outcome(plan_id: int) -> Response:
        queue.record_outcome(plan_id, parse(Outcome).outcome)
        return jsonify(status="ok")

    @app.get("/api/plans/<int:plan_id>/report.md")
    def report(plan_id: int) -> Response:
        headers = {"Content-Disposition": f'attachment; filename="teardown-{plan_id:04d}.md"'}
        return Response(queue.report(plan_id), mimetype="text/markdown", headers=headers)

    @app.post("/api/plans/<int:plan_id>/reject")
    def reject(plan_id: int) -> Response:
        queue.reject(plan_id, parse(Rejection).reason)
        return jsonify(status="ok")

    @app.post("/api/plans/<int:plan_id>/resolve")
    def resolve(plan_id: int) -> Response:
        queue.resolve(plan_id, parse(Settlement).delivered)
        return jsonify(status="ok")

    @app.post("/api/controls")
    def controls() -> Response:
        queue.set_paused(parse(Controls).paused)
        return jsonify(status="ok")

    @app.post("/api/suppressions")
    def suppress() -> Response:
        body = parse(Suppression)
        queue.suppress(body.address, body.reason)
        return jsonify(status="ok")

    @app.post("/api/suppressions/remove")
    def unsuppress() -> Response:
        queue.unsuppress(parse(Unsuppression).address)
        return jsonify(status="ok")

    @app.get("/api/plans/<int:plan_id>/invoice.pdf")
    def invoice(plan_id: int) -> Any:
        pdf = queue.invoice(plan_id)
        return send_file(
            BytesIO(pdf),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"DEMO-{plan_id:04d}.pdf",
        )

    return app
