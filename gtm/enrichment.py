"""Waterfall enrichment: ask providers in order and keep provenance for every field.

Clay is asynchronous: its webhook accepts a row and the table fills in later. So the Clay
provider queues rows, and `python -m gtm import-clay FILE` brings the finished table back as
a plan that needs approval like any other.
"""

import csv
import hashlib
import io
import json
from collections.abc import Sequence
from datetime import date, datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Any, Protocol, get_args
from urllib.parse import urlencode

from gtm.agents import Lead
from gtm.config import Settings
from gtm.dispatch import Rejected
from gtm.http import Transport, require_https
from gtm.schemas import EnrichedLead, FieldName, FieldValue

FIELD_NAMES: tuple[FieldName, ...] = get_args(FieldName)
GOOD_ENOUGH = 0.6
Fields = dict[FieldName, FieldValue]


class Provider(Protocol):
    name: str
    cost_usd: float

    def lookup(self, lead: Lead) -> tuple[Fields, str]:
        """Return the fields found and a short status for the trace."""


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def make_fields(found: dict[str, Any], source: str, confidence: float, observed: str) -> Fields:
    return {
        name: FieldValue(
            value=" ".join(str(found[name]).split())[:1000],
            source=source,
            confidence=confidence,
            observed_at=observed,
        )
        for name in FIELD_NAMES
        if found.get(name) not in (None, []) and str(found[name]).strip()
    }


class FixtureProvider:
    """Deterministic and offline. Two of these show the waterfall without any keys."""

    cost_usd = 0.0

    def __init__(self, name: str) -> None:
        self.name = name
        raw = files("gtm").joinpath("fixtures/enrichment.json").read_text(encoding="utf-8")
        self.data = json.loads(raw)[name]

    def lookup(self, lead: Lead) -> tuple[Fields, str]:
        entry = self.data.get(lead["company"])
        if entry is None:
            return {}, "not found"
        fields = make_fields(entry["fields"], self.name, entry["confidence"], entry["observed_at"])
        return fields, "found"


class HunterProvider:
    """Hunter combined person and company lookup by email address."""

    name = "hunter"
    # Hunter returns no confidence per field, so this is an assumption, not a measurement.
    confidence = 0.8

    def __init__(self, api_key: str, cost_usd: float, transport: Transport) -> None:
        self.api_key, self.cost_usd, self.transport = api_key, cost_usd, transport

    def lookup(self, lead: Lead) -> tuple[Fields, str]:
        url = "https://api.hunter.io/v2/combined/find?" + urlencode({"email": lead["email"]})
        response = self.transport("GET", url, {"X-API-KEY": self.api_key}, None)
        if response.status == 404:
            return {}, "not found"
        if response.status != 200:
            return {}, f"error {response.status}"
        data = json.loads(response.body).get("data") or {}
        person, company = data.get("person") or {}, data.get("company") or {}
        found = {
            "domain": company.get("domain"),
            "industry": (company.get("category") or {}).get("industry"),
            "employees": (company.get("metrics") or {}).get("employees"),
            "country": (company.get("geo") or {}).get("country"),
            "contact_name": (person.get("name") or {}).get("fullName"),
            "contact_title": (person.get("employment") or {}).get("title"),
            "technology": ", ".join(map(str, company.get("tech") or [])),
            "description": company.get("description"),
        }
        return make_fields(found, self.name, self.confidence, today()), "found"


class ClayProvider:
    """Queue a row in a Clay table through its webhook source."""

    name = "clay"

    def __init__(self, url: str, token: str, cost_usd: float, transport: Transport) -> None:
        require_https(url)
        self.url, self.token, self.cost_usd, self.transport = url, token, cost_usd, transport

    def lookup(self, lead: Lead) -> tuple[Fields, str]:
        body = json.dumps(lead, sort_keys=True).encode()
        headers = {
            "Content-Type": "application/json",
            "x-clay-webhook-idempotency-key": hashlib.sha256(body).hexdigest(),
        }
        if self.token:
            headers["x-clay-webhook-auth"] = self.token
        response = self.transport("POST", self.url, headers, body)
        if not 200 <= response.status < 300:
            return {}, f"error {response.status}"
        return {}, "queued in Clay; import the finished table"


def build_providers(settings: Settings, transport: Transport) -> list[Provider]:
    providers: list[Provider] = []
    for name in settings.enrichment_providers:
        if name == "clay" and settings.clay_webhook_url:
            providers.append(
                ClayProvider(
                    settings.clay_webhook_url,
                    settings.clay_webhook_token,
                    settings.lookup_cost_usd,
                    transport,
                )
            )
        elif name == "hunter" and settings.hunter_api_key:
            providers.append(
                HunterProvider(settings.hunter_api_key, settings.lookup_cost_usd, transport)
            )
        else:
            raise ValueError(f"Enrichment provider {name!r} is unknown or missing its key")
    return providers or [FixtureProvider("fixture-primary"), FixtureProvider("fixture-secondary")]


def waterfall(
    leads: Sequence[Lead], providers: Sequence[Provider], budget_usd: float
) -> dict[str, Any]:
    spent = 0.0
    trace: list[dict[str, str]] = []
    records = []
    for lead in leads:
        fields: Fields = {}
        for provider in providers:
            step = {"company": lead["company"], "provider": provider.name}
            if all(n in fields and fields[n].confidence >= GOOD_ENOUGH for n in FIELD_NAMES):
                break
            if spent + provider.cost_usd > budget_usd:
                trace.append({**step, "status": "skipped: budget reached"})
                continue
            spent += provider.cost_usd  # providers may charge for misses and errors
            try:
                found, status = provider.lookup(lead)
            except (Rejected, OSError, ValueError, AttributeError, TypeError) as exc:
                # One bad provider must not lose what the others found.
                found, status = {}, f"error {type(exc).__name__}"
            for name, value in found.items():
                current = fields.get(name)
                if current is None or (
                    current.confidence < GOOD_ENOUGH and value.confidence > current.confidence
                ):
                    fields[name] = value
            trace.append({**step, "status": status})
        records.append(EnrichedLead(**lead, fields=fields).model_dump())
    return {"records": records, "trace": trace, "estimated_cost_usd": round(spent, 4)}


def read_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8-sig")
    rows = (
        json.loads(text)
        if path.suffix.lower() == ".json"
        else list(csv.DictReader(io.StringIO(text)))
    )
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected a list of rows")
    return rows


def read_leads(path: Path) -> list[Lead]:
    """Load leads from CSV or JSON with company, email and signal columns."""
    return [
        Lead(company=lead.company, signal=lead.signal, email=lead.email)
        for lead in (
            EnrichedLead(company=r["company"], signal=r["signal"], email=r["email"], fields={})
            for r in read_rows(path)
        )
    ]


def read_clay_export(path: Path) -> list[dict[str, Any]]:
    """Read an exported Clay table. Extra columns are ignored."""
    records = []
    for row in read_rows(path):
        observed = str(row.get("observed_at") or today())
        date.fromisoformat(observed)
        fields = make_fields(row, "clay", 0.7, observed)
        records.append(
            EnrichedLead(
                company=row["company"], signal=row["signal"], email=row["email"], fields=fields
            ).model_dump()
        )
    return records
