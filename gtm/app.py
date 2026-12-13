import os
import secrets
from io import BytesIO
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template, request, send_file, session

from gtm.gate import KINDS, GateError, Queue


def create_app(data_dir: Path | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        MAX_CONTENT_LENGTH=4096,
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
    )
    queue = Queue((data_dir or Path(os.getenv("GTM_DATA_DIR", ".demo"))) / "queue.sqlite3")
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

    @app.get("/")
    def dashboard() -> str:
        session.setdefault("csrf", secrets.token_hex(32))
        return render_template("dashboard.html", csrf=session["csrf"], kinds=KINDS)

    @app.get("/health")
    def health() -> Response:
        return jsonify(status="ok", mode="fixture", external_calls=False)

    @app.get("/api/state")
    def state() -> Response:
        return jsonify(queue.snapshot())

    @app.post("/api/plans")
    def propose() -> tuple[Response, int]:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or set(body) != {"kind"}:
            return jsonify(error="Provide only an agent kind; input is seeded and immutable"), 400
        kind = body["kind"]
        if not isinstance(kind, str) or kind not in KINDS:
            return jsonify(error="Unknown agent kind"), 400
        return jsonify(id=queue.propose(kind)), 201

    @app.post("/api/plans/<int:plan_id>/<action>")
    def transition(plan_id: int, action: str) -> tuple[Response, int]:
        if action not in ("approve", "execute"):
            return jsonify(error="Unknown action"), 400
        # Never accept replacement input on an already approved plan.
        if request.get_data():
            return jsonify(error="This action takes no body"), 400
        try:
            queue.transition(plan_id, action)
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except GateError as exc:
            return jsonify(error=str(exc)), 409
        return jsonify(status="ok"), 200

    @app.get("/api/plans/<int:plan_id>/invoice.pdf")
    def invoice(plan_id: int) -> Any:
        try:
            pdf = queue.invoice(plan_id)
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        return send_file(
            BytesIO(pdf),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"DEMO-{plan_id:04d}.pdf",
        )

    return app
