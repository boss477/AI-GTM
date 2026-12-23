"""Explainable fit scoring: every point has a reason, and unknown data earns none."""

import re
from typing import Any

from gtm.agents import score_intent
from gtm.schemas import EnrichedLead, IcpConfig


def employee_count(text: str) -> int | None:
    """The first number, so a range such as 51-200 is judged by its lower bound."""
    match = re.search(r"\d[\d,]*", text)
    return int(match.group().replace(",", "")) if match else None


def score_lead(lead: EnrichedLead, icp: IcpConfig) -> dict[str, Any]:
    weights = icp.weights
    total = weights.industry + weights.size + weights.geography + weights.intent
    reasons: list[dict[str, Any]] = []
    disqualified: list[str] = []

    def add(criterion: str, weight: int, share: float, why: str, source: str) -> None:
        reasons.append(
            {
                "criterion": criterion,
                "points": round(100 * weight * share / total, 1),
                "maximum": round(100 * weight / total, 1),
                "why": why,
                "source": source,
            }
        )

    industry = lead.fields.get("industry")
    if industry is None:
        add("industry", weights.industry, 0, "Industry unknown", "")
    else:
        # A source may list several, such as "Retail, Design". Any one of them counts.
        whole = industry.value.lower()
        names = {part.strip() for part in [whole, *whole.split(",")]} - {""}
        fits = bool(names & {value.lower() for value in icp.industries})
        why = f"{industry.value} is {'a' if fits else 'not a'} target industry"
        add("industry", weights.industry, float(fits), why, industry.source)
        if names & {value.lower() for value in icp.disqualify_industries}:
            disqualified.append(f"Excluded industry: {industry.value}")

    size = lead.fields.get("employees")
    count = employee_count(size.value) if size else None
    if size is None or count is None:
        add("size", weights.size, 0, "Company size unknown", "")
    else:
        fits = icp.employees_min <= count <= icp.employees_max
        why = f"{count} employees; target {icp.employees_min} to {icp.employees_max}"
        add("size", weights.size, float(fits), why, size.source)
        if count < icp.disqualify_below_employees:
            disqualified.append(f"Fewer than {icp.disqualify_below_employees} employees")

    country = lead.fields.get("country")
    if country is None:
        add("geography", weights.geography, 0, "Country unknown", "")
    else:
        fits = country.value.lower() in {value.lower() for value in icp.countries}
        why = f"{country.value} is {'a' if fits else 'not a'} target country"
        add("geography", weights.geography, float(fits), why, country.source)

    if lead.signal.strip():
        intent = score_intent(lead.signal)
        why = f"Intent {intent}/10: {lead.signal}"
        add("intent", weights.intent, intent / 10, why, "lead record")
    else:
        add("intent", weights.intent, 0, "No buying signal known", "")
    return {
        "company": lead.company,
        "email": lead.email,
        "score": round(sum(reason["points"] for reason in reasons)),
        "disqualified": disqualified,
        "reasons": reasons,
    }


def ranked(leads: list[EnrichedLead], icp: IcpConfig) -> list[tuple[dict[str, Any], EnrichedLead]]:
    """Best fit first, disqualified leads last."""
    return sorted(
        ((score_lead(lead, icp), lead) for lead in leads),
        key=lambda pair: (bool(pair[0]["disqualified"]), -pair[0]["score"], pair[1].company),
    )


def rank(leads: list[EnrichedLead], icp: IcpConfig) -> list[dict[str, Any]]:
    return [score for score, _ in ranked(leads, icp)]
