"""Three-step outreach drafts in which every factual sentence quotes saved evidence.

A sentence is either copy you approved in the offer file, or it quotes a lead field word for
word. Numbers and names outside the quote must also come from the lead. This does not prove
that the source is right, and it cannot judge a model's other words around a quote, so
messages from model drafts carry a flag for the reviewer.
"""

import re
from typing import Any

from gtm.icp import ranked
from gtm.model import ModelClient
from gtm.schemas import (
    DraftReply,
    DraftStep,
    EnrichedLead,
    Evidence,
    IcpConfig,
    Offer,
    Sentence,
)

DAYS = (0, 4, 9)
MAX_BODY = 5000  # the limit of a message
EMAIL = re.compile(r"[^\s@<>]+@[^\s@<>]+")
LINK = re.compile(r"https?:|www\.|[\w.]+@[\w.]+", re.I)
# Ordinary words that may open a sentence. Any other capitalized opener must be in the evidence.
OPENERS = frozenset(
    "a after also an and as at congratulations following good great hello hi how i if in it last "
    "noticed on our read regarding saw since so that the there this to we what when with workspace "
    "would you your".split()
)
INSTRUCTIONS = (
    "Write three short outreach emails to the lead in the data: a first note, a follow-up and a "
    "final note. Build each from sentences. A sentence is either one line of `approved_copy`, "
    "unchanged, with evidence and quote set to null; or a sentence that contains an exact quote "
    "from one lead field, naming that field in `evidence`. Use at least one quote in the first "
    "email. Add no other facts, names, numbers or links."
)


class UnsupportedClaim(ValueError):
    """A draft says something that its evidence does not."""


def evidence_for(lead: EnrichedLead, field: str, quote: str) -> Evidence:
    if field == "signal":
        value, source, observed, confidence = lead.signal, "lead record", "", 1.0
    elif found := {str(name): value for name, value in lead.fields.items()}.get(field):
        value, source = found.value, found.source
        observed, confidence = found.observed_at, found.confidence
    else:
        raise UnsupportedClaim(f"no evidence field {field}")
    if len(quote) < 3 or quote not in value:
        raise UnsupportedClaim(f"quote is not in {field}")
    return Evidence(
        field=field, quote=quote, source=source, observed_at=observed, confidence=confidence
    )


def approved_copy(lead: EnrichedLead, offer: Offer) -> dict[str, str]:
    contact = lead.fields.get("contact_name")
    first_name = contact.value.split()[0] if contact else "there"
    if len(first_name) > 40:  # not a real name; also keeps every template within MAX_BODY
        first_name = "there"
    copy: dict[str, str] = offer.model_dump()
    copy["greeting"] = copy["greeting"].replace("{first_name}", first_name, 1)
    return copy


def check_wording(text: str, allowed: str) -> None:
    """Numbers, links and capitalized words must appear in the allowed text."""
    if LINK.search(text):
        raise UnsupportedClaim("links and addresses are not allowed")
    known = set(re.findall(r"\w+", allowed))
    words = re.findall(r"\w+", text)
    for position, word in enumerate(words):
        opener = position == 0 and word.lower() in OPENERS
        named = word[0].isupper() and word != "I" and not opener
        if (named or any(c.isdigit() for c in word)) and word not in known:
            raise UnsupportedClaim(f"unsupported detail: {word[:40]}")


def check_step(step: DraftStep, lead: EnrichedLead, offer: Offer) -> list[Evidence]:
    contact = lead.fields.get("contact_name")
    names = f"{lead.company} {contact.value if contact else ''}"
    copy = set(approved_copy(lead, offer).values())
    evidence = []
    for sentence in step.sentences:
        if sentence.evidence is None or sentence.quote is None:
            if sentence.text not in copy:
                raise UnsupportedClaim("a sentence has no evidence and is not approved copy")
            continue
        if sentence.quote not in sentence.text:
            raise UnsupportedClaim("a sentence does not contain its quote")
        evidence.append(evidence_for(lead, sentence.evidence, sentence.quote))
        check_wording(sentence.text, f"{names} {sentence.quote}")
    quotes = " ".join(item.quote for item in evidence)
    check_wording(step.subject, f"{names} {quotes}")
    return evidence


def redact(value: Any) -> Any:
    """Remove email addresses anywhere in the data a model will see."""
    if isinstance(value, str):
        return EMAIL.sub("[address removed]", value)
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def quotable(value: str) -> bool:
    """Links and addresses never go into a draft, so text containing one is left out."""
    return len(value) >= 3 and not LINK.search(value)


def body_of(step: DraftStep) -> str:
    return "\n\n".join(sentence.text for sentence in step.sentences)


def template_steps(lead: EnrichedLead, offer: Offer) -> list[DraftStep]:
    copy = approved_copy(lead, offer)

    def plain(*names: str) -> list[Sentence]:
        return [Sentence(text=copy[name], evidence=None, quote=None) for name in names]

    def quoting(field: str, value: str, lead_in: str) -> Sentence:
        return Sentence(text=f'{lead_in} "{value}".', evidence=field, quote=value)

    first = []
    if quotable(lead.signal):
        first.append(quoting("signal", lead.signal, f"I saw this about {lead.company}:"))
    if (news := lead.fields.get("news")) and quotable(news.value):
        first.append(quoting("news", news.value, "I also read this:"))
    second = plain("greeting", "follow_up")
    if (description := lead.fields.get("description")) and quotable(description.value):
        second.append(quoting("description", description.value, "Your work caught my attention:"))
    return [
        DraftStep(
            subject=f"Workspace planning for {lead.company}",
            sentences=[*plain("greeting"), *first, *plain("value", "ask", "signature")],
        ),
        DraftStep(
            subject=f"Following up with {lead.company}",
            sentences=[*second, *plain("ask", "signature")],
        ),
        DraftStep(
            subject=f"Last note for {lead.company}",
            sentences=plain("greeting", "close", "signature"),
        ),
    ]


def draft(lead: EnrichedLead, offer: Offer, model: ModelClient | None) -> dict[str, Any]:
    author, rejected = "template", None
    steps = template_steps(lead, offer)
    checked = [check_step(step, lead, offer) for step in steps]
    if model:
        data = {
            "lead": lead.model_dump(exclude={"email"}),
            "approved_copy": list(approved_copy(lead, offer).values()),
        }
        candidate = model.ask(INSTRUCTIONS, redact(data), DraftReply).steps
        try:
            found = [check_step(step, lead, offer) for step in candidate]
            if not found[0]:
                raise UnsupportedClaim("the first email quotes no evidence")
            if any(len(body_of(step)) > MAX_BODY for step in candidate):
                raise UnsupportedClaim("an email is too long")
            checked = found
            steps, author = candidate, "model"
        except UnsupportedClaim as exc:
            rejected = str(exc)  # fall back to the template, and say why
    return {
        "company": lead.company,
        "recipient": lead.email,
        "signal": lead.signal,
        "author": author,
        "model_draft_rejected": rejected,
        "steps": [
            {
                "day": day,
                "subject": step.subject,
                "body": body_of(step),
                "evidence": [item.model_dump() for item in evidence],
            }
            for day, step, evidence in zip(DAYS, steps, checked, strict=True)
        ],
    }


def draft_all(
    leads: list[EnrichedLead], icp: IcpConfig, offer: Offer, model: ModelClient | None
) -> dict[str, Any]:
    drafts, skipped = [], []
    for entry, lead in ranked(leads, icp):
        reason = "; ".join(entry["disqualified"])
        if not reason and entry["score"] < icp.minimum_score:
            reason = f"Score {entry['score']} is below {icp.minimum_score}"
        if reason:
            skipped.append({"company": entry["company"], "reason": reason})
        else:
            drafts.append(draft(lead, offer, model))
    return {"drafts": drafts, "skipped": skipped}
