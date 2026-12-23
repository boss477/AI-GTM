from io import BytesIO

import pytest
from pypdf import PdfReader

from gtm.app import create_app
from gtm.config import Settings


def test_dashboard_health_state_and_assets(client):
    assert client.get("/").status_code == 200
    assert client.get("/health").json == {
        "status": "ok",
        "mode": "fixture",
        "external_calls": False,
    }
    response = client.get("/api/state")
    assert len(response.json["plans"]) == 3
    assert len(response.json["audit"]) == 3
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    for asset in ("demo.css", "demo.js"):
        assert client.get(f"/static/{asset}").status_code == 200


@pytest.mark.parametrize("plan_id", [1, 2, 3])
def test_http_cannot_bypass_gate(client, csrf, plan_id):
    url = f"/api/plans/{plan_id}"
    assert client.post(url + "/execute", headers=csrf).status_code == 409
    assert client.get(url + "/invoice.pdf").status_code == 404
    assert client.post(url + "/approve", headers=csrf).status_code == 200
    assert client.post(url + "/execute", headers=csrf).status_code == 200
    assert client.post(url + "/execute", headers=csrf).status_code == 409
    if plan_id == 3:
        response = client.get(url + "/invoice.pdf")
        assert response.mimetype == "application/pdf"
        assert "attachment" in response.headers["Content-Disposition"]
        assert "250.00" in PdfReader(BytesIO(response.data)).pages[0].extract_text()


def test_csrf_and_host_checks(client, csrf):
    url = "/api/plans/1/approve"
    assert client.post(url).status_code == 403
    assert client.post(url, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.get("/", headers={"Host": "attacker.example"}).status_code == 400
    assert client.get(url).status_code == 405


@pytest.mark.parametrize(
    "body",
    [{}, {"kind": "shell"}, {"kind": 3}, ["hunter"], {"kind": "hunter", "payload": "override"}],
)
def test_invalid_proposal(client, csrf, body):
    assert client.post("/api/plans", json=body, headers=csrf).status_code == 400


def test_valid_proposal_and_invalid_transitions(client, csrf):
    response = client.post("/api/plans", json={"kind": "hunter"}, headers=csrf)
    assert response.status_code == 201
    assert response.json["id"] == 4
    assert client.post("/api/plans/999/approve", headers=csrf).status_code == 404
    assert client.post("/api/plans/1/delete", headers=csrf).status_code == 400
    assert (
        client.post("/api/plans/1/approve", json={"payload": []}, headers=csrf).status_code == 400
    )
    assert client.get("/api/state").json["plans"][0]["status"] == "proposed"


def test_message_controls_and_settlement_routes(client, csrf):
    def post(url, body=None):
        return client.post(url, json=body, headers=csrf).status_code

    assert post("/api/plans", {"kind": "message"}) == 201
    assert client.post("/api/plans/4/approve", headers=csrf).status_code == 200
    assert post("/api/controls", {"paused": True}) == 200
    assert client.get("/api/state").json["controls"]["paused"] is True
    assert client.post("/api/plans/4/execute", headers=csrf).status_code == 409
    assert post("/api/controls", {"paused": False}) == 200
    assert client.post("/api/plans/4/execute", headers=csrf).status_code == 200
    assert post("/api/plans/4/resolve", {"delivered": True}) == 409
    assert post("/api/plans/1/reject", {"reason": "weak"}) == 200
    entry = {"address": "a@b.example", "reason": "opted out"}
    assert post("/api/suppressions", entry) == 200
    assert client.get("/api/state").json["suppressions"] == [entry]
    assert post("/api/suppressions/remove", {"address": "a@b.example"}) == 200
    assert post("/api/suppressions/remove", {"address": "a@b.example"}) == 404


@pytest.mark.parametrize(
    "url,body",
    [
        ("/api/controls", {"paused": "yes"}),
        ("/api/controls", None),
        ("/api/suppressions", {"address": "not-an-address", "reason": "x"}),
        ("/api/suppressions", {"address": "a@b.example", "reason": ""}),
        ("/api/plans/1/reject", {"reason": "   "}),
        ("/api/plans/1/reject", {"reason": "x", "status": "executed"}),
        ("/api/plans/1/resolve", {"delivered": 1}),
    ],
)
def test_malformed_bodies_are_rejected(client, csrf, url, body):
    assert client.post(url, json=body, headers=csrf).status_code == 400


def test_live_mode_is_reported(tmp_path):
    app = create_app(tmp_path, Settings(send_mode="live"))
    assert app.test_client().get("/health").json["external_calls"] is True
    assert "can contact outside services" in app.test_client().get("/").text
