import json

import pytest

from gtm.config import Settings
from gtm.connectors import REGISTRY, accepts_text, account, inert_for_slack
from gtm.gate import GateError, Queue
from gtm.http import Response

URL = "https://backend.composio.dev/api/v3/tool_router/session/abc/mcp"
SETTINGS = Settings(
    send_mode="live",
    recipient_allowlist=("*",),
    composio_api_key="secret-key",
    composio_mcp_url=URL,
)
SCHEMAS = {
    "GMAIL_SEND_EMAIL": {
        "properties": {
            "recipient_email": {"anyOf": [{"type": "null"}, {"type": "string"}]},
            "subject": {},
            "body": {},
            "cc": {},
        },
        "required": ["recipient_email"],
    },
    "SLACK_SEND_MESSAGE": {
        "properties": {
            "channel": {"type": "string"},
            "markdown_text": {"type": ["string", "null"]},
        },
        "required": ["channel"],
    },
    "HUBSPOT_CREATE_CONTACT": {"properties": {"email": {}, "company": {}}},
}
EMAIL_LIST = {"recipient_email": {"type": "array"}, "subject": {}, "body": {}}
OK = {"successful": True, "data": {"id": "msg-1", "body": "private"}, "error": None}


class Composio:
    """An MCP server stub: JSON or event-stream replies, sessions and paged tools."""

    def __init__(self, reply=OK, stream=False, schemas=SCHEMAS, fail=None):
        self.reply, self.stream, self.schemas = reply, stream, schemas
        self.fail = fail or {}
        self.calls, self.headers = [], []

    def __call__(self, method, url, headers, body):
        assert (method, url) == ("POST", URL)
        message = json.loads(body)
        name = message["method"]
        self.calls.append(message)
        self.headers.append(headers)
        failure = self.fail.get(name)
        if isinstance(failure, Exception):
            raise failure
        if isinstance(failure, int):
            return Response(failure, {}, b"")
        if isinstance(failure, dict):
            return self.respond({"jsonrpc": "2.0", "id": message["id"], **failure})
        if name == "notifications/initialized":
            return Response(202, {}, b"")
        if name == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {}}
        elif name == "tools/list" and not message["params"]:
            result = {"tools": [{"name": "OTHER"}], "nextCursor": "page-2"}
        elif name == "tools/list":
            result = {"tools": [{"name": n, "inputSchema": s} for n, s in self.schemas.items()]}
        else:
            result = {"content": [{"type": "text", "text": json.dumps(self.reply)}]}
        return self.respond({"jsonrpc": "2.0", "id": message["id"], "result": result})

    def respond(self, message):
        headers = {"content-type": "application/json", "mcp-session-id": "session-1"}
        text = json.dumps(message)
        if self.stream:
            headers["content-type"] = "text/event-stream; charset=utf-8"
            note = json.dumps({"jsonrpc": "2.0", "method": "notifications/progress"})
            text = f": ping\r\n\r\nevent: message\r\ndata: {note}\r\n\r\ndata: {text}\r\n\r\n"
        return Response(200, headers, text.encode())

    def sent(self):
        return [call["params"] for call in self.calls if call["method"] == "tools/call"]


def prepare(tmp_path, server, connector="gmail", settings=SETTINGS):
    queue = Queue(tmp_path / "db", settings, transport=server)
    plan_id = queue.propose("outreach")
    queue.transition(plan_id, "approve")
    queue.transition(plan_id, "execute")
    message = queue.propose_message(plan_id, 0, 0, connector)
    queue.transition(message, "approve")
    return queue, message


def status(queue, plan_id):
    return next(p for p in queue.snapshot()["plans"] if p["id"] == plan_id)["status"]


@pytest.mark.parametrize("stream", [False, True])
def test_approved_email_is_sent_once_with_exact_arguments(tmp_path, stream):
    server = Composio(stream=stream)
    queue, plan_id = prepare(tmp_path, server)
    assert server.calls == []  # nothing is contacted before execution
    queue.transition(plan_id, "execute")
    plan = queue.snapshot()["plans"][-1]
    payload = json.loads(plan["payload"])
    assert server.sent() == [
        {
            "name": "GMAIL_SEND_EMAIL",
            "arguments": {
                "recipient_email": "buyer@northstar.example",
                "subject": payload["subject"],
                "body": payload["body"],
            },
        }
    ]
    assert json.loads(plan["result"])["receipt"] == {"tool": "GMAIL_SEND_EMAIL", "id": "msg-1"}
    assert server.headers[-1]["Mcp-Session-Id"] == "session-1"
    assert server.headers[-1]["MCP-Protocol-Version"] == "2025-06-18"
    saved = str(queue.snapshot()) + repr(queue.settings)
    assert "secret-key" not in saved
    assert "session/abc" not in saved


def test_slack_and_hubspot_arguments(tmp_path):
    server = Composio()
    queue, plan_id = prepare(tmp_path, server, "slack")
    queue.transition(plan_id, "execute")
    arguments = server.sent()[0]["arguments"]
    assert arguments["channel"] == "#gtm"
    assert "Northstar Workspace" in arguments["markdown_text"]
    contact = queue.propose_message(4, 0, 0, "hubspot")
    with pytest.raises(GateError, match="nothing to edit"):
        queue.revise(contact, "x", "y")
    queue.transition(contact, "approve")
    queue.transition(contact, "execute")
    assert server.sent()[1] == {
        "name": "HUBSPOT_CREATE_CONTACT",
        "arguments": {"email": "buyer@northstar.example", "company": "Northstar Workspace"},
    }


def test_lead_text_cannot_notify_a_slack_channel():
    text = inert_for_slack("<!channel> @here <https://x.example|click>")
    assert not set("<>@") & set(text)
    assert "://" not in text


@pytest.mark.parametrize("name", list(REGISTRY))
def test_dry_run_contacts_nobody(tmp_path, name):
    server = Composio()
    settings = Settings(composio_api_key="k", composio_mcp_url=URL)
    queue, plan_id = prepare(tmp_path, server, name, settings)
    queue.transition(plan_id, "execute")
    assert server.calls == []
    assert json.loads(queue.snapshot()["plans"][-1]["result"])["delivered"] is False


@pytest.mark.parametrize(
    "server",
    [
        Composio(fail={"initialize": 401}),
        Composio(fail={"initialize": TimeoutError()}),
        Composio(fail={"tools/list": 503}),
        Composio(schemas={}),
        Composio(schemas={"GMAIL_SEND_EMAIL": {"properties": {"to": {}}, "required": ["to"]}}),
        Composio(schemas={"GMAIL_SEND_EMAIL": {}}),
        Composio(schemas={"GMAIL_SEND_EMAIL": {"properties": EMAIL_LIST}}),
        Composio(fail={"tools/call": 429}),
        Composio(fail={"tools/call": {"error": {"code": -32602, "message": "bad"}}}),
    ],
    ids=[
        "auth",
        "timeout-before",
        "down-before",
        "no-tool",
        "new-inputs",
        "no-schema",
        "new-type",
        "limited",
        "invalid",
    ],
)
def test_certain_failures_are_failed(tmp_path, server):
    queue, plan_id = prepare(tmp_path, server)
    with pytest.raises(GateError, match="Execution failed"):
        queue.transition(plan_id, "execute")
    assert status(queue, plan_id) == "failed"


@pytest.mark.parametrize(
    "server",
    [
        Composio(fail={"tools/call": TimeoutError()}),
        Composio(fail={"tools/call": 502}),
        Composio(fail={"tools/call": {"error": {"code": -32000, "message": "?"}}}),
        Composio(fail={"tools/call": {"result": {"isError": True, "content": []}}}),
        Composio(fail={"tools/call": {"result": None}}),
        Composio(reply={"successful": False, "error": "quota"}),
    ],
    ids=["timeout", "gateway", "server-error", "tool-error", "empty", "unsuccessful"],
)
def test_uncertain_results_wait_for_a_person(tmp_path, server):
    queue, plan_id = prepare(tmp_path, server)
    with pytest.raises(GateError, match="Outcome unknown"):
        queue.transition(plan_id, "execute")
    assert status(queue, plan_id) == "outcome_unknown"
    assert len(server.sent()) == 1  # never retried


@pytest.mark.parametrize(
    "result,expected",
    [
        ({"content": [{"type": "image"}, {"type": "text", "text": "Sent!"}]}, {}),
        ({"content": [{"type": "text", "text": "[1]"}]}, {}),
        ({"content": [{"type": "text", "text": '{"data": [1]}'}]}, {}),
        (
            {"content": [{"type": "text", "text": '{"data": {"response_data": {"ts": 5}}}'}]},
            {"ts": "5"},
        ),
    ],
)
def test_receipts_tolerate_other_shapes(tmp_path, result, expected):
    server = Composio(fail={"tools/call": {"result": result}})
    queue, plan_id = prepare(tmp_path, server)
    queue.transition(plan_id, "execute")
    receipt = json.loads(queue.snapshot()["plans"][-1]["result"])["receipt"]
    assert receipt == {"tool": "GMAIL_SEND_EMAIL", **expected}


def test_approval_is_tied_to_the_connected_account(tmp_path):
    server = Composio()
    _, plan_id = prepare(tmp_path, server)
    other = Settings(**{**vars(SETTINGS), "composio_mcp_url": URL.replace("abc", "other")})
    assert account(other) != account(SETTINGS)
    with pytest.raises(GateError, match="account changed"):
        Queue(tmp_path / "db", other, transport=server).transition(plan_id, "execute")
    assert server.calls == []


def test_disabled_connectors_cannot_be_used(tmp_path):
    server = Composio()
    queue, plan_id = prepare(tmp_path, server, "slack")
    only_gmail = Settings(**{**vars(SETTINGS), "connectors": ("gmail",)})
    limited = Queue(tmp_path / "db", only_gmail, transport=server)
    with pytest.raises(GateError, match="slack connector is not enabled"):
        limited.transition(plan_id, "execute")
    with pytest.raises(GateError, match="not enabled"):
        limited.propose_message(4, 0, 0, "slack")


def test_configuration_mistakes_stop_startup(tmp_path):
    with pytest.raises(ValueError, match="Unknown connectors"):
        Settings.from_env({"GTM_CONNECTORS": "gmail,fax"})
    with pytest.raises(ValueError, match=r"composio\.dev"):
        Queue(tmp_path / "db", Settings(composio_mcp_url="https://composio.dev.evil.example/mcp"))


def test_slow_preparation_never_sends(tmp_path, monkeypatch):
    ticks = iter([0.0, 121.0])
    server = Composio()
    queue, plan_id = prepare(tmp_path, server)
    monkeypatch.setattr("gtm.connectors.time.monotonic", lambda: next(ticks))
    with pytest.raises(GateError, match="too long"):
        queue.transition(plan_id, "execute")
    assert server.sent() == []


def test_no_connectors_means_no_messages(tmp_path):
    settings = Settings.from_env({"GTM_CONNECTORS": ""})
    assert settings.connectors == ()
    with pytest.raises(GateError, match="gmail connector is not enabled"):
        Queue(tmp_path / "db", settings).propose("message")


def test_contacts_come_from_the_first_step_only(tmp_path):
    queue, _ = prepare(tmp_path, Composio())
    with pytest.raises(GateError, match="first step"):
        queue.propose_message(4, 0, 1, "hubspot")


def test_every_schema_alternative_must_accept_text():
    text, number = [{"type": "string"}], [{"type": "number"}]
    assert accepts_text({"anyOf": text, "oneOf": text})
    assert not accepts_text({"anyOf": text, "oneOf": number})
