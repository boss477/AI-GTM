"""The contract between the gate and anything that touches the outside world."""

from typing import Any, Protocol

from gtm.schemas import Message


class Rejected(Exception):
    """The effect definitely did not happen. The text is safe to show and audit.

    Raise any other exception when the outcome is uncertain: the gate records it as
    outcome_unknown and never retries, because a retry could send twice.
    """


class Dispatcher(Protocol):
    def send(self, message: Message, idempotency_key: str) -> dict[str, Any]: ...


class NoLiveConnector:
    def send(self, message: Message, idempotency_key: str) -> dict[str, Any]:
        raise Rejected("No live connector is configured")
