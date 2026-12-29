"""Look for answers and bounces in the connected Gmail inbox, through Composio.

Mail is untrusted. Only the sender, subject and time are looked at, and none of it is stored:
the gate records just "replied" or "bounced". A reply in an unexpected format is an error,
never "no answer", so a follow-up is not sent on a guess.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parseaddr
from typing import Any, Literal, Protocol

from gtm.config import Settings
from gtm.connectors import McpClient, McpError, accepts_text, tool_data
from gtm.dispatch import Rejected
from gtm.http import Transport

TOOL = "GMAIL_FETCH_EMAILS"
MAX_RESULTS = 25
PLAIN_ADDRESS = re.compile(r"[\w.+%-]+@[\w-]+(\.[\w-]+)+")  # nothing that could alter a search
AUTOMATIC = re.compile(
    r"\s*((re|fwd?):\s*)*"
    r"(auto(matic|mated)?[ -]?(reply|response|antwort)|auto:|out of (the )?office|ooo\b)",
    re.I,
)
FAILURE = re.compile(r"fail|undeliver|returned to sender|rejected", re.I)
DELAY = re.compile(r"delay|temporar", re.I)


@dataclass(frozen=True)
class Finding:
    outcome: Literal["replied", "bounced"]
    at: float | None  # when it arrived, if the provider said


class Inbox(Protocol):
    def find(self, address: str, since: float) -> Finding | None:
        """Return an answer or a bounce that arrived after `since`, or None."""


class ComposioInbox:
    def __init__(self, settings: Settings, transport: Transport) -> None:
        self.settings, self.transport = settings, transport

    def find(self, address: str, since: float) -> Finding | None:
        if not PLAIN_ADDRESS.fullmatch(address):
            raise Rejected("This address cannot be searched for safely")
        client = McpClient(
            self.settings.composio_mcp_url, self.settings.composio_api_key, self.transport
        )
        client.connect()
        limit = check_inputs(client.tool_schema(TOOL))
        # Mail you sent is left out, so a test message to yourself is not taken for an answer.
        window = f"after:{int(since)} -in:sent"

        def search(query: str) -> list[dict[str, Any]]:
            arguments = {"query": f"{query} {window}", **limit}
            return read_mail(client.request("tools/call", {"name": TOOL, "arguments": arguments}))

        answers = [
            mail
            for mail in search(f'from:"{address}"')
            if sender(mail) == address.lower() and not AUTOMATIC.match(subject(mail))
        ]
        if answers:
            return Finding("replied", min(times(answers), default=None))
        bounces = [
            mail
            for mail in search(f'from:(mailer-daemon OR postmaster) "{address}"')
            if sender(mail).partition("@")[0] in ("mailer-daemon", "postmaster")
            and FAILURE.search(subject(mail))
            and not DELAY.search(subject(mail))
        ]
        # The newest bounce, so one from before the address was allowed again is not reused.
        return Finding("bounced", max(times(bounces), default=None)) if bounces else None


def check_inputs(schema: dict[str, Any]) -> dict[str, int]:
    properties, required = schema.get("properties"), schema.get("required", [])
    if (
        not isinstance(properties, dict)
        or not accepts_text(properties.get("query"))
        or not isinstance(required, list)
        or set(map(str, required)) - {"query"}
    ):
        raise Rejected(f"The inputs of {TOOL} changed; update the inbox reader")
    return {"max_results": MAX_RESULTS} if "max_results" in properties else {}


def read_mail(result: dict[str, Any]) -> list[dict[str, Any]]:
    data = tool_data(result)
    if "messages" not in data and data.get("resultSizeEstimate") == 0:
        return []  # Gmail leaves the list out when nothing matches
    mails = data.get("messages")
    if not isinstance(mails, list) or not all(
        isinstance(mail, dict) and sender(mail) and "subject" in mail for mail in mails
    ):
        raise McpError("unexpected mail format")
    return mails


def sender(mail: dict[str, Any]) -> str:
    return parseaddr(str(mail.get("sender") or mail.get("from") or ""))[1].lower()


def subject(mail: dict[str, Any]) -> str:
    return str(mail.get("subject") or "")


def times(mails: list[dict[str, Any]]) -> list[float]:
    return [at for mail in mails if (at := arrived(mail)) is not None]


def arrived(mail: dict[str, Any]) -> float | None:
    value = mail.get("internalDate") or mail.get("messageTimestamp")
    try:
        if str(value).isdigit():
            return int(str(value)) / 1000  # Gmail counts milliseconds
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()
