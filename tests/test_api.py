from io import BytesIO

import pytest
from pypdf import PdfReader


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
