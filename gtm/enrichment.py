"""Waterfall enrichment: ask providers in order and keep provenance for every field.

OpenGTM (open source, self-hosted) and Clay are asynchronous: they accept a row and the table
fills in later. So those providers queue rows, and `python -m gtm import-opengtm FILE` or
`import-clay FILE` brings the finished table back as a plan that needs approval like any other.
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
from urllib.parse import quote, urlencode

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


class OpenGtmProvider:
    """Queue a row in a self-hosted OpenGTM workbook (github.com/debpalash/OpenGTM).

    Queueing is free. Any paid lookup is run, priced and capped inside OpenGTM.
    """

    name = "opengtm"
    cost_usd = 0.0

    def __init__(self, url: str, workbook_id: str, token: str, transport: Transport) -> None:
        require_https(url, allow_local_http=True)
        workbook = quote(workbook_id, safe="")
        self.url = f"{url.rstrip('/')}/api/v2/workbooks/{workbook}/rows/ingest"
        self.token, self.transport = token, transport

    def lookup(self, lead: Lead) -> tuple[Fields, str]:
        # "notes" is a built-in OpenGTM field, so the signal survives the round trip.
        row = {"company": lead["company"], "email": lead["email"], "notes": lead["signal"]}
        # OpenGTM matches duplicates by company, which would drop a second contact there.
        body = json.dumps({"rows": [row], "dedupe": False}, sort_keys=True).encode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.token}",
            "Idempotency-Key": hashlib.sha256(body).hexdigest(),
        }
        response = self.transport("POST", self.url, headers, body)
        if response.status != 200:
            return {}, f"error {response.status}"
        if json.loads(response.body).get("added") != 1:
            return {}, "error: OpenGTM did not add the row"
        return {}, "queued in OpenGTM; import the finished workbook"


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
        elif (
            name == "opengtm"
            and settings.opengtm_url
            and settings.opengtm_workbook_id
            and settings.opengtm_ingest_token
        ):
            providers.append(
                OpenGtmProvider(
                    settings.opengtm_url,
                    settings.opengtm_workbook_id,
                    settings.opengtm_ingest_token,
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


# OpenGTM's lead fields and the names used here. Other columns keep their own name.
OPENGTM_COLUMNS = {
    "work_email": "email",
    "notes": "signal",
    "website": "domain",
    "industry_tags": "industry",
    "company_size": "employees",
    "contact_person": "contact_name",
    "technologies": "technology",
    "recent_news": "news",
}


def opengtm_value(value: Any) -> Any:
    """Undo the export's formula guard and flatten its JSON lists."""
    if not isinstance(value, str):
        return value
    if value[:1] == "'" and value[1:2] in tuple("=+-@"):
        value = value[1:]
    if value.startswith("["):
        try:
            items = json.loads(value)
        except ValueError:
            return value
        if all(isinstance(item, (str, int, float)) for item in items):
            return ", ".join(map(str, items))
    return value


def opengtm_row(row: dict[str, Any]) -> dict[str, Any]:
    """Translate one exported OpenGTM row. Headers are display names such as "Contact Person"."""
    renamed: dict[str, Any] = {}
    for header, value in row.items():
        name = "_".join(str(header).lower().split())
        name = OPENGTM_COLUMNS.get(name, name)
        if not renamed.get(name):  # the first filled column wins
            renamed[name] = opengtm_value(value)
    return renamed


def read_export(path: Path, source: str) -> list[dict[str, Any]]:
    """Read a finished Clay or OpenGTM table. Extra columns are ignored."""
    records = []
    for row in read_rows(path):
        if source == "opengtm":
            row = opengtm_row(row)
        observed = str(row.get("observed_at") or today())
        date.fromisoformat(observed)
        fields = make_fields(row, source, 0.7, observed)
        records.append(
            EnrichedLead(
                company=row["company"], signal=row["signal"], email=row["email"], fields=fields
            ).model_dump()
        )
    return records
