"""Connector registry and Composio, reached over MCP (streamable HTTP).

Only the fixed tools below can be called, with arguments built here from an approved message.
Before each send the tool's live schema is checked, so a changed or missing tool is a definite
failure and nothing is sent. After `tools/call` has started, anything but a clear answer is an
unknown outcome.
"""

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from gtm.config import Settings
from gtm.dispatch import Rejected
from gtm.http import Response, Transport, require_https
from gtm.schemas import ConnectorName, Message

PROTOCOL = "2025-06-18"
MAX_TOOL_PAGES = 20
# Well under the gate's five-minute recovery, so a slow setup cannot send after a person settled it.
PREPARE_SECONDS = 120
RECEIPT_KEYS = ("id", "messageId", "message_id", "threadId", "thread_id", "ts", "channel")


@dataclass(frozen=True)
class Connector:
    tool: str
    purpose: str
    editable: bool  # whether the message text is what gets sent
    arguments: Callable[[Message], dict[str, str]]


REGISTRY: dict[ConnectorName, Connector] = {
    "gmail": Connector(
        "GMAIL_SEND_EMAIL",
        "Email the lead",
        True,
        lambda m: {"recipient_email": m.recipient, "subject": m.subject, "body": m.body},
    ),
    "slack": Connector(
        "SLACK_SEND_MESSAGE",
        "Tell your team",
        True,
        lambda m: {"channel": m.recipient, "markdown_text": f"**{m.subject}**\n\n{m.body}"},
    ),
    "hubspot": Connector(
        "HUBSPOT_CREATE_CONTACT",
        "Add the lead to the CRM",
        False,
        lambda m: {"email": m.recipient, "company": m.company},
    ),
}


def inert_for_slack(text: str) -> str:
    """Stop lead text from notifying a channel or forming a link."""
    return text.replace("<", "‹").replace(">", "›").replace("@", "＠").replace("://", ": //")


def account(settings: Settings) -> str:
    """Name the connected account. The fingerprint ties an approval to one MCP URL."""
    if not settings.composio_mcp_url:
        return "demo"
    fingerprint = hashlib.sha256(settings.composio_mcp_url.encode()).hexdigest()[:8]
    return f"{settings.composio_account} ({fingerprint})"


class McpError(Exception):
    """The server answered, but not with a usable result."""


class McpClient:
    def __init__(self, url: str, api_key: str, transport: Transport) -> None:
        self.url, self.api_key, self.transport = url, api_key, transport
        self.session_headers: dict[str, str] = {}
        self.number = 0

    def _post(self, body: dict[str, Any]) -> Response:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "x-api-key": self.api_key,
            **self.session_headers,
        }
        payload = json.dumps({"jsonrpc": "2.0", **body}).encode()
        response = self.transport("POST", self.url, headers, payload)
        if 400 <= response.status < 500 and response.status != 408:
            raise Rejected(f"Composio refused the request ({response.status})")
        if not 200 <= response.status < 300:
            raise McpError(f"status {response.status}")
        return response

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.number += 1
        response = self._post({"id": self.number, "method": method, "params": params})
        for reply in replies(response):
            if reply.get("id") != self.number:
                continue
            if "error" in reply:
                # These codes mean the call was refused before it ran.
                if reply["error"].get("code") in (-32700, -32600, -32601, -32602):
                    raise Rejected("Composio rejected the call as invalid")
                raise McpError("error reply")
            result = reply["result"]
            if isinstance(result, dict):
                if session := response.headers.get("mcp-session-id"):
                    self.session_headers["Mcp-Session-Id"] = session
                return result
        raise McpError("no reply to the request")

    def connect(self) -> None:
        client = {"name": "ai-gtm", "version": "0.3.0"}
        params = {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": client}
        result = self.request("initialize", params)
        self.session_headers["MCP-Protocol-Version"] = str(result.get("protocolVersion", PROTOCOL))
        self._post({"method": "notifications/initialized"})

    def tool_schema(self, name: str) -> dict[str, Any]:
        params: dict[str, Any] = {}
        for _ in range(MAX_TOOL_PAGES):
            page = self.request("tools/list", params)
            for tool in page.get("tools", []):
                if tool.get("name") == name:
                    schema: dict[str, Any] = tool.get("inputSchema") or {}
                    return schema
            if not page.get("nextCursor"):
                break
            params = {"cursor": page["nextCursor"]}
        raise Rejected(f"{name} is not enabled on this Composio session")


def replies(response: Response) -> list[dict[str, Any]]:
    """Read a JSON reply, or the JSON messages in an event stream."""
    text = response.body.decode()
    if "text/event-stream" not in response.headers.get("content-type", ""):
        return [json.loads(text)]
    messages = []
    for event in text.replace("\r\n", "\n").split("\n\n"):
        lines = [line[5:].lstrip() for line in event.split("\n") if line.startswith("data:")]
        if any(lines):
            messages.append(json.loads("\n".join(lines)))
    return messages


def accepts_text(rule: Any) -> bool:
    if not isinstance(rule, dict):
        return False
    for name in ("anyOf", "oneOf"):
        options = rule.get(name)
        if isinstance(options, list) and not any(accepts_text(option) for option in options):
            return False
    kind = rule.get("type", "string")
    return "string" in kind if isinstance(kind, list) else kind == "string"


def check_arguments(schema: dict[str, Any], arguments: dict[str, str]) -> None:
    properties, required = schema.get("properties"), schema.get("required", [])
    if not isinstance(properties, dict) or not isinstance(required, list):
        raise Rejected("The tool's input schema is missing or malformed")
    missing = {str(name) for name in required} - set(arguments)
    # Every argument sent is a string, so a tool that now wants another type has changed.
    unknown = {name for name in arguments if not accepts_text(properties.get(name))}
    if missing or unknown:
        names = ", ".join(sorted(missing | unknown))
        raise Rejected(f"The tool's inputs changed ({names}); update the connector")


def tool_data(result: dict[str, Any]) -> dict[str, Any]:
    """Unwrap what a Composio tool returned, or raise if it reported a problem."""
    data: Any = None
    for item in result.get("content", []):
        if item.get("type") == "text":
            try:
                data = json.loads(item["text"])
            except ValueError:
                continue
            break
    if result.get("isError") or (isinstance(data, dict) and data.get("successful") is False):
        # A tool can report an error after the message went out, so a person decides.
        raise McpError("the tool reported a problem")
    inner = data.get("data", data) if isinstance(data, dict) else {}
    if isinstance(inner, dict) and isinstance(inner.get("response_data"), dict):
        inner = inner["response_data"]
    return inner if isinstance(inner, dict) else {}


def receipt(result: dict[str, Any]) -> dict[str, str]:
    """Keep only identifiers. Provider replies can hold personal data."""
    inner = tool_data(result)
    return {key: str(inner[key])[:100] for key in RECEIPT_KEYS if inner.get(key)}


class ComposioDispatcher:
    def __init__(self, settings: Settings, transport: Transport) -> None:
        require_https(settings.composio_mcp_url)
        host = urlsplit(settings.composio_mcp_url).hostname or ""
        if host != "composio.dev" and not host.endswith(".composio.dev"):
            raise ValueError("COMPOSIO_MCP_URL must be on composio.dev; it receives your API key")
        self.settings, self.transport = settings, transport

    def send(self, message: Message, idempotency_key: str) -> dict[str, Any]:
        connector = REGISTRY[message.connector]
        arguments = connector.arguments(message)
        client = McpClient(
            self.settings.composio_mcp_url, self.settings.composio_api_key, self.transport
        )
        started = time.monotonic()
        try:
            client.connect()
            check_arguments(client.tool_schema(connector.tool), arguments)
        except Rejected:
            raise
        except Exception as exc:
            # Nothing has been sent yet, so this failure is certain.
            raise Rejected(f"Could not prepare the Composio call ({type(exc).__name__})") from None
        if time.monotonic() - started > PREPARE_SECONDS:
            raise Rejected("Preparing the Composio call took too long")
        result = client.request("tools/call", {"name": connector.tool, "arguments": arguments})
        return {"tool": connector.tool, **receipt(result)}
