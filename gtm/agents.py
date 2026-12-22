"""Deterministic adapters; deliberately no network or model imports.

The scoring rules preserve the original hunter's 9 / 7 / 4 intent scale.
Live Agno/LangGraph prototypes live in examples and are not invoked here.
"""

import json
from importlib.resources import files
from typing import TypedDict, cast


class Lead(TypedDict):
    company: str
    signal: str
    email: str


def fixture_leads() -> list[Lead]:
    return cast(list[Lead], json.loads(files("gtm").joinpath("fixtures/leads.json").read_text()))


def poisoned_lead() -> Lead:
    """A lead carrying a prompt injection, for the dashboard's attack demo."""
    raw = files("gtm").joinpath("fixtures/poisoned_lead.json").read_text(encoding="utf-8")
    return cast(Lead, json.loads(raw))


def score_intent(text: str) -> int:
    text = text.lower()
    if any(word in text for word in ("expansion", "new office", "opening")):
        return 9
    if any(word in text for word in ("renovation", "fit-out")):
        return 7
    return 4


def signal_type(text: str) -> str:
    return {9: "expansion", 7: "renovation"}.get(score_intent(text), "other")


def hunt(leads: list[Lead]) -> list[dict[str, str | int]]:
    return sorted(
        [
            {
                "company": lead["company"],
                "signal": lead["signal"],
                "email": lead["email"],
                "score": score_intent(lead["signal"]),
            }
            for lead in leads
        ],
        key=lambda lead: int(lead["score"]),
        reverse=True,
    )


def strategize(leads: list[Lead]) -> str:
    best = max(leads, key=lambda lead: score_intent(lead["signal"]))
    return (
        f"Prioritize {best['company']} (intent {score_intent(best['signal'])}/10). "
        f"Evidence: {best['signal']}. Draft a workspace discovery call invitation. "
        "Keep outreach local: this demo never sends messages."
    )
