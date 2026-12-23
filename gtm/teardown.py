"""Competitor teardown from dated, sourced notes. It reports what the notes say, no more."""

import re
from typing import Any

from gtm.schemas import Market

WEIGHT = {"no": 2, "partial": 1, "yes": 0, "unknown": 0}


def plain(text: str) -> str:
    """Make third-party text inert inside Markdown."""
    return re.sub(r"([\\`*_\[\]<>|#!~])", r"\\\1", " ".join(text.split()))


def teardown(market: Market) -> dict[str, Any]:
    rivals = market.competitors
    matrix: list[dict[str, Any]] = [
        {
            "criterion": criterion,
            "ours": market.ours.get(criterion, "unknown"),
            "competitors": {r.name: r.support.get(criterion, "unknown") for r in rivals},
        }
        for criterion in market.criteria
    ]
    openings: list[dict[str, Any]] = []
    risks: list[dict[str, Any]] = []
    unknown: list[str] = []
    for row in matrix:
        criterion, others = row["criterion"], row["competitors"]
        weak = [name for name, support in others.items() if support in ("no", "partial")]
        strong = [name for name, support in others.items() if support == "yes"]
        everyone = [(market.product, row["ours"]), *others.items()]
        unknown += [f"{name}: {criterion}" for name, support in everyone if support == "unknown"]
        if row["ours"] == "yes" and weak:
            strength = sum(WEIGHT[others[name]] for name in weak)
            openings.append({"criterion": criterion, "against": weak, "strength": strength})
        if row["ours"] != "yes" and strong:
            risks.append({"criterion": criterion, "against": strong})
    openings.sort(key=lambda opening: -int(opening["strength"]))
    report = {"matrix": matrix, "openings": openings, "risks": risks, "unknown": unknown}
    return {**report, "markdown": render(market, report)}


def render(market: Market, report: dict[str, Any]) -> str:
    names = [plain(rival.name) for rival in market.competitors]
    lines = [
        f"# Market teardown: {plain(market.product)}",
        "",
        "## Comparison",
        "",
        "| Criterion | " + " | ".join([plain(market.product), *names]) + " |",
        "| --- " * (len(names) + 2) + "|",
    ]
    for row in report["matrix"]:
        cells = [plain(row["criterion"]), row["ours"], *row["competitors"].values()]
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", "## Where to lead", ""]
    for opening in report["openings"]:
        against = ", ".join(map(plain, opening["against"]))
        lines.append(f"- **{plain(opening['criterion'])}** against {against}")
    lines += ["", "## Where to be careful", ""]
    for risk in report["risks"]:
        against = ", ".join(map(plain, risk["against"]))
        lines.append(f"- **{plain(risk['criterion'])}**: ahead of us: {against}")
    lines += ["", "## Not known", "", *(f"- {plain(item)}" for item in report["unknown"])]
    lines += ["", "## Competitors and sources", ""]
    for rival in market.competitors:
        lines += [
            f"### {plain(rival.name)}",
            "",
            f"Positioning: {plain(rival.positioning)}. Pricing: {plain(rival.pricing)}.",
            "",
        ]
        for note in rival.sources:
            lines.append(f"- {plain(note.claim)} ({plain(note.source)}, {note.observed_at})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
