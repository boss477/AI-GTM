"""Strict schemas: unknown keys, coerced types and oversized values are rejected."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

Mode = Literal["dry_run", "live"]
ConnectorName = Literal["gmail", "slack", "hubspot"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _one_line(value: str) -> str:
    if re.search(r"[\x00-\x1f\x7f\u2028\u2029]", value):
        raise ValueError("control characters and line breaks are not allowed")
    return value.strip()


Line = Annotated[str, Field(max_length=300), AfterValidator(_one_line)]


class Message(Strict):
    """Exactly what a reviewer approves: destination, account, mode and full text."""

    connector: ConnectorName
    tool: Line
    account: Line
    mode: Mode
    recipient: Annotated[str, Field(min_length=1, max_length=254), AfterValidator(_one_line)]
    subject: Line
    body: Annotated[str, Field(min_length=1, max_length=5000)]


FieldName = Literal[
    "domain",
    "industry",
    "employees",
    "country",
    "contact_name",
    "contact_title",
    "technology",
    "description",
    "news",
]


class FieldValue(Strict):
    value: Annotated[str, Field(min_length=1, max_length=1000)]
    source: Line
    confidence: Annotated[float, Field(ge=0, le=1)]
    observed_at: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class EnrichedLead(Strict):
    company: Annotated[str, Field(min_length=1, max_length=200)]
    signal: Annotated[str, Field(max_length=2000)]
    email: Annotated[str, Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
    fields: dict[FieldName, FieldValue]


class InjectionVerdict(Strict):
    injection: bool


# --- request bodies -------------------------------------------------------------------

Reason = Annotated[str, Field(min_length=1, max_length=300), AfterValidator(_one_line)]
# A whole address, or @domain.example for everyone at a domain.
Address = Annotated[str, Field(max_length=254, pattern=r"^[^@\s]*@[^@\s]+\.[^@\s]+$")]


class Rejection(Strict):
    reason: Reason


class Settlement(Strict):
    delivered: bool


class Controls(Strict):
    paused: bool


class Suppression(Strict):
    address: Address
    reason: Reason


class Unsuppression(Strict):
    address: Address
