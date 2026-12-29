"""One queue and approval boundary for every agent.

Local work commits with its audit entry in one BEGIN IMMEDIATE transaction. External work
cannot: a rollback does not unsend an email. It uses an outbox instead:

1. commit the intent (approval, digest and safety checks happen in this transaction)
2. perform the effect with no database lock held
3. commit the result

A crash or timeout between 1 and 3 becomes outcome_unknown. Nothing is retried
automatically; a person checks the provider and settles it.
"""

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from typing import Any

from gtm.agents import (
    Lead,
    fixture_leads,
    hunt,
    poisoned_lead,
    signal_type,
    strategize,
)
from gtm.config import Settings
from gtm.connectors import REGISTRY, ComposioDispatcher, account, inert_for_slack
from gtm.dispatch import Dispatcher, NoLiveConnector, Rejected
from gtm.enrichment import (
    GOOD_ENOUGH,
    build_providers,
    read_leads,
    waterfall,
)
from gtm.guard import screen
from gtm.http import Transport, request
from gtm.icp import rank
from gtm.inbox import ComposioInbox, Finding, Inbox
from gtm.invoices import generate_invoice
from gtm.model import ModelClient
from gtm.outreach import draft_all
from gtm.results import ANSWERED, summarize
from gtm.schemas import ConnectorName, EnrichedLead, Evidence, IcpConfig, Market, Message, Offer
from gtm.teardown import teardown

KINDS = {
    "hunter": "Score three seeded market signals",
    "strategist": "Draft a strategy from seeded lead evidence",
    "invoice": "Generate a synthetic USD 250 invoice PDF",
    "message": "Send one message through the outbox",
    "enrich": "Enrich leads with company and contact data",
    "clay_import": "Import a finished Clay table",
    "opengtm_import": "Import a finished OpenGTM workbook",
    "attack": "Try to hack it: a poisoned lead",
    "icp": "Rank leads against the ideal customer profile",
    "outreach": "Draft a three-step sequence for each good fit",
    "teardown": "Compare competitors from sourced notes",
}
# Kinds the dashboard can propose, with their button labels.
PROPOSABLE = {
    "hunter": "Hunter",
    "strategist": "Strategist",
    "invoice": "Invoice",
    "enrich": "Enrich",
    "icp": "Rank leads",
    "outreach": "Draft outreach",
    "teardown": "Teardown",
    "message": "Message",
    "attack": "Try to hack it",
}
SEED_KINDS = ("hunter", "strategist", "invoice")
# These run outside the database transaction, through the outbox.
OUTBOX_KINDS = frozenset({"message", "enrich", "outreach"})
REVIEWER_EVENTS = frozenset(
    {
        "approved",
        "rejected",
        "resolved",
        "revised",
        "outcome",
        "paused",
        "resumed",
        "suppressed",
        "unsuppressed",
        "followups_resumed",
    }
)
SHARED_MAILBOXES = frozenset({"hello", "info", "team", "sales", "contact", "support", "admin"})
STALE_DISPATCH_SECONDS = 300
# One check looks up this many people, least recently checked first, among recent sends.
REPLY_BATCH = 20
REPLY_WINDOW_SECONDS = 60 * 86400
GENESIS = "0" * 64


class GateError(Exception):
    """An invalid or disallowed state transition."""


class NotFound(LookupError):
    """The requested plan, document or address does not exist."""


def digest(kind: str, title: str, payload: str) -> str:
    return hashlib.sha256(json.dumps([kind, title, payload]).encode()).hexdigest()


def chain_hash(previous: str, row: sqlite3.Row) -> str:
    columns = ("id", "plan_id", "event", "actor", "detail", "created_at")
    return hashlib.sha256(json.dumps([previous, *(row[c] for c in columns)]).encode()).hexdigest()


def effect_key(kind: str, payload: Any) -> str:
    """Identify an effect. Two messages are the same if the recipient would see the same thing."""
    if kind == "message":
        names = ("connector", "tool", "account", "mode", "recipient", "subject", "body")
        payload = [payload[name] for name in names]
        payload[4] = payload[4].lower()  # the same mailbox however it is written
    return hashlib.sha256(json.dumps([kind, payload]).encode()).hexdigest()


def matches(address: str, patterns: set[str]) -> bool:
    address = address.lower()
    return address in patterns or "@" + address.rpartition("@")[2] in patterns


class Queue:
    def __init__(
        self,
        path: Path,
        settings: Settings | None = None,
        dispatcher: Dispatcher | None = None,
        now: Callable[[], float] = time.time,
        transport: Transport = request,
        inbox: Inbox | None = None,
    ) -> None:
        self.path = path
        self.settings = settings or Settings()
        self.dispatcher = dispatcher or NoLiveConnector()
        if dispatcher is None and self.settings.composio_mcp_url:
            self.dispatcher = ComposioDispatcher(self.settings, transport)
            inbox = inbox or ComposioInbox(self.settings, transport)
        self.inbox = inbox
        self.now = now
        self.providers = build_providers(self.settings, transport)
        self.model = (
            ModelClient(
                self.settings.model_base_url,
                self.settings.model_id,
                self.settings.model_api_key,
                transport,
            )
            if self.settings.model_base_url
            else None
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            # Only new tables are added, so databases from earlier versions keep working.
            db.executescript("""
                CREATE TABLE IF NOT EXISTS plans (
                    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
                    payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'proposed',
                    result TEXT, pdf BLOB
                );
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY, plan_id INTEGER NOT NULL REFERENCES plans(id),
                    event TEXT NOT NULL, actor TEXT NOT NULL, detail TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS audit_chain (
                    audit_id INTEGER PRIMARY KEY REFERENCES audit(id), hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    plan_id INTEGER PRIMARY KEY REFERENCES plans(id),
                    digest TEXT NOT NULL, expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    plan_id INTEGER PRIMARY KEY REFERENCES plans(id), kind TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL, mode TEXT NOT NULL,
                    state TEXT NOT NULL, started_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS suppressions (
                    address TEXT PRIMARY KEY, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outcomes (
                    plan_id INTEGER NOT NULL REFERENCES plans(id), outcome TEXT NOT NULL,
                    PRIMARY KEY (plan_id, outcome)
                );
                CREATE TABLE IF NOT EXISTS reply_checks (
                    address TEXT PRIMARY KEY, checked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS followups_resumed (
                    address TEXT NOT NULL, mode TEXT NOT NULL, resumed_at REAL NOT NULL,
                    PRIMARY KEY (address, mode)
                );
                CREATE TABLE IF NOT EXISTS controls (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
                    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
                    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS chain_no_update BEFORE UPDATE ON audit_chain
                    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS chain_no_delete BEFORE DELETE ON audit_chain
                    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS approval_no_update BEFORE UPDATE ON approvals
                    BEGIN SELECT RAISE(ABORT, 'approval is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS plan_immutable BEFORE UPDATE OF kind,title,payload
                    ON plans BEGIN SELECT RAISE(ABORT, 'plan is immutable'); END;
            """)
            # Seed once inside the same write lock, including under simultaneous startup.
            db.execute("BEGIN IMMEDIATE")
            # Plan 0 owns workspace-wide audit events such as the kill switch.
            db.execute(
                "INSERT OR IGNORE INTO plans(id,kind,title,payload,status) "
                "VALUES(0,'system','Workspace controls','{}','system')"
            )
            if not db.execute("SELECT 1 FROM audit_chain LIMIT 1").fetchone():
                for row in db.execute("SELECT * FROM audit ORDER BY id").fetchall():
                    self._chain(db, row)  # audit rows written before the chain existed
            if not db.execute("SELECT 1 FROM plans WHERE id>0 LIMIT 1").fetchone():
                for kind in SEED_KINDS:
                    self._propose(db, kind)
        self.recover()

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    # --- audit -----------------------------------------------------------------------

    @staticmethod
    def _chain(db: sqlite3.Connection, row: sqlite3.Row) -> None:
        last = db.execute("SELECT hash FROM audit_chain ORDER BY audit_id DESC LIMIT 1").fetchone()
        db.execute(
            "INSERT INTO audit_chain VALUES(?,?)",
            (row["id"], chain_hash(last["hash"] if last else GENESIS, row)),
        )

    @classmethod
    def log(cls, db: sqlite3.Connection, plan_id: int, event: str, detail: str = "") -> None:
        actor = "local reviewer" if event in REVIEWER_EVENTS else "demo engine"
        cursor = db.execute(
            "INSERT INTO audit(plan_id,event,actor,detail) VALUES(?,?,?,?)",
            (plan_id, event, actor, detail),
        )
        cls._chain(db, db.execute("SELECT * FROM audit WHERE id=?", (cursor.lastrowid,)).fetchone())

    @staticmethod
    def verify_file(path: Path) -> dict[str, Any]:
        """Check a database without migrating or changing it."""
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            return Queue._verify(db)

    @staticmethod
    def _verify(db: sqlite3.Connection) -> dict[str, Any]:
        previous = GENESIS
        hashes = dict(db.execute("SELECT audit_id,hash FROM audit_chain").fetchall())
        rows = db.execute("SELECT * FROM audit ORDER BY id").fetchall()
        for row in rows:
            previous = chain_hash(previous, row)
            if hashes.pop(row["id"], None) != previous:
                return {"valid": False, "broken_at": row["id"], "events": len(rows)}
        if hashes:  # chain entries whose audit rows were removed
            return {"valid": False, "broken_at": min(hashes), "events": len(rows)}
        return {"valid": True, "head": previous, "events": len(rows)}

    # --- proposals -------------------------------------------------------------------

    def _leads(self) -> list[Lead]:
        path = self.settings.leads_file
        return read_leads(Path(path)) if path else fixture_leads()

    def _payload(self, db: sqlite3.Connection, kind: str) -> tuple[Any, list[dict[str, str]]]:
        """Build a plan's input from screened data. An empty payload blocks the plan."""
        if kind == "invoice":
            return fixture_leads(), []
        if kind == "teardown":
            markets, blocked = screen([self._config("market", self.settings.market_file)])
            payload = Market.model_validate(markets[0]).model_dump() if markets else None
            return payload, blocked
        if kind in ("icp", "outreach"):
            return self._ranking_payload(db, kind)
        leads, blocked = screen([poisoned_lead()] if kind == "attack" else self._leads())
        if kind == "enrich":
            stop = self._suppressed(db)  # do not share people who opted out with a provider
            leads = [lead for lead in leads if not matches(lead["email"], stop)]
        if not leads:
            return None, blocked
        if kind == "enrich":
            return {
                "mode": "live" if self.settings.enrichment_providers else "offline",
                "providers": [provider.name for provider in self.providers],
                "services": self._services(),
                "budget_usd": self.settings.enrichment_budget_usd,
                "leads": leads,
            }, blocked
        if kind == "message":
            if "gmail" not in self.settings.connectors:
                raise GateError("The gmail connector is not enabled")
            lead = leads[0]
            return self._message(
                recipient=lead["email"],
                subject=f"Workspace planning for {lead['company']}",
                body=f"Hello,\n\nI noticed this signal: {lead['signal']}.\n"
                "Would a short planning call be useful?\n\nExample GTM Studio",
            ).model_dump(), blocked
        return leads, blocked

    @staticmethod
    def _config(name: str, override: str) -> Any:
        source = Path(override) if override else files("gtm").joinpath(f"fixtures/{name}.json")
        return json.loads(source.read_text(encoding="utf-8"))

    def _records(self, db: sqlite3.Connection) -> list[Any]:
        """The newest approved enrichment, or what is known without one."""
        row = db.execute(
            "SELECT result FROM plans WHERE kind IN ('enrich','clay_import','opengtm_import') "
            "AND status='executed' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row:
            return list(json.loads(row["result"])["records"])
        offline = not (self.settings.leads_file or self.settings.enrichment_providers)
        return list(waterfall(self._leads(), self.providers if offline else [], 0)["records"])

    def _ranking_payload(
        self, db: sqlite3.Connection, kind: str
    ) -> tuple[Any, list[dict[str, str]]]:
        records, blocked = screen(self._records(db))
        icp = IcpConfig.model_validate(self._config("icp", self.settings.icp_file)).model_dump()
        if kind == "outreach":
            stop = self._suppressed(db)
            records = [record for record in records if not matches(record["email"], stop)]
        if not records:
            return None, blocked
        if kind == "icp":
            return {"icp": icp, "records": records}, blocked
        offer = Offer.model_validate(self._config("offer", self.settings.offer_file))
        return {
            "mode": "live" if self.model else "offline",
            "drafter": self._drafter(),
            "services": self._services(),
            "icp": icp,
            "offer": offer.model_dump(),
            "records": records,
        }, blocked

    def _services(self) -> str:
        """Fingerprint of the outside accounts that would receive lead data."""
        s = self.settings
        accounts = {
            "clay": [s.clay_webhook_url, s.clay_webhook_token],
            "hunter": [s.hunter_api_key],
            "opengtm": [s.opengtm_url, s.opengtm_workbook_id, s.opengtm_ingest_token],
        }
        used = {name: accounts.get(name) for name in s.enrichment_providers}
        parts = [used, s.model_base_url, s.model_id, s.model_api_key]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:12]

    def _drafter(self) -> str:
        return f"model:{self.settings.model_id}" if self.model else "template"

    def _message(
        self,
        recipient: str,
        subject: str,
        body: str,
        connector: ConnectorName = "gmail",
        **context: Any,
    ) -> Message:
        return Message(
            connector=connector,
            tool=REGISTRY[connector].tool,
            account=account(self.settings),
            mode="live" if self.settings.send_mode == "live" else "dry_run",
            recipient=recipient,
            subject=subject,
            body=body,
            **context,
        )

    def _insert(
        self,
        db: sqlite3.Connection,
        kind: str,
        payload: Any,
        detail: str,
        blocked: list[dict[str, str]] | None = None,
    ) -> int:
        """Save a plan. With no usable input it is stored already blocked, as evidence."""
        status = "proposed" if payload is not None else "blocked_injection" if blocked else "failed"
        saved = payload if payload is not None else {"blocked": blocked or [], "leads": []}
        cursor = db.execute(
            "INSERT INTO plans(kind,title,payload,status) VALUES(?,?,?,?)",
            (kind, KINDS[kind], json.dumps(saved), status),
        )
        assert cursor.lastrowid is not None
        self.log(db, cursor.lastrowid, "proposed", detail)
        self._log_blocked(db, cursor.lastrowid, blocked or [])
        if status == "failed":
            self.log(db, cursor.lastrowid, "failed", "No usable leads")
        return cursor.lastrowid

    def _log_blocked(
        self, db: sqlite3.Connection, plan_id: int, blocked: list[dict[str, str]]
    ) -> None:
        for entry in blocked:
            self.log(
                db,
                plan_id,
                "blocked_injection",
                f"blocked: possible prompt injection. {entry['company']}: {entry['reason']}",
            )

    def _propose(self, db: sqlite3.Connection, kind: str) -> int:
        payload, blocked = self._payload(db, kind)
        source = (
            "lead file"
            if self.settings.leads_file and kind not in ("invoice", "attack")
            else "fixture"
        )
        return self._insert(db, kind, payload, f"Immutable {source} input snapshot", blocked)

    def propose_message(
        self, plan_id: int, lead: int, step: int, connector: ConnectorName = "gmail"
    ) -> int:
        """Turn one draft from an executed outreach plan into a message to approve."""
        if connector not in self.settings.connectors:
            raise GateError(f"The {connector} connector is not enabled")
        if connector == "hubspot" and step != 0:
            raise GateError("Add a contact from the first step only")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._plan(db, plan_id)
            if row["kind"] != "outreach" or row["status"] != "executed":
                raise GateError("Messages come from an executed outreach plan")
            drafts = json.loads(row["result"])["drafts"]
            if lead >= len(drafts):
                raise NotFound("Draft not found")
            message = self._from_draft(db, drafts[lead], step, connector)
            detail = f"{connector}, from step {step + 1} of outreach plan #{plan_id}"
            return self._insert(db, "message", message.model_dump(), detail)

    def _from_draft(
        self, db: sqlite3.Connection, draft: Any, step: int, connector: ConnectorName
    ) -> Message:
        text = draft["steps"][step]
        company, recipient = draft["company"], draft["recipient"]
        context: dict[str, Any] = {"connector": connector, "company": company}
        if connector == "slack":
            # The signal is left out, so only messages to leads count as outreach results.
            return self._message(
                recipient=self.settings.slack_channel,
                subject=inert_for_slack(f"Outreach drafted for {company}"),
                body=inert_for_slack(
                    f"Signal: {draft['signal']}\nEmail subject: {text['subject']}"
                ),
                **context,
            )
        if connector == "hubspot":
            return self._message(
                recipient=recipient,
                subject=f"New contact: {company}",
                body=f"Create a HubSpot contact with email {recipient} and company {company}.",
                flags=self._flags(db, recipient, []),
                **context,
            )
        flags = self._flags(db, recipient, text["evidence"])
        if draft["author"] == "model":
            flags.append("Written by a model; check the wording around each quote")
        return self._message(
            recipient=recipient,
            subject=text["subject"],
            body=text["body"],
            signal=draft["signal"],
            evidence=[Evidence.model_validate(item) for item in text["evidence"]],
            flags=flags,
            **context,
        )

    def _flags(self, db: sqlite3.Connection, recipient: str, evidence: list[Any]) -> list[str]:
        flags = [
            f"Low confidence: {item['field']} from {item['source']}"
            for item in evidence
            if item["confidence"] < GOOD_ENOUGH
        ]
        if recipient.partition("@")[0].lower() in SHARED_MAILBOXES:
            flags.append("Shared mailbox, not a named person")
        if matches(recipient, self._suppressed(db)):
            flags.append("Recipient is suppressed; this cannot be sent")
        return flags

    def revise(self, plan_id: int, subject: str, body: str) -> int:
        """Save an edited message as a new plan. The edit always needs its own approval."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._plan(db, plan_id)
            if row["kind"] != "message" or row["status"] not in ("proposed", "approved"):
                raise GateError("Only a message that has not been sent can be edited")
            old = json.loads(row["payload"])
            if not REGISTRY[old["connector"]].editable:
                raise GateError("This connector sends fields, not text; there is nothing to edit")
            if (subject, body) == (old["subject"], old["body"]):
                raise GateError("Nothing was changed")
            kept = [item for item in old.get("evidence", []) if item["quote"] in body]
            flags = self._flags(db, old["recipient"], kept)
            message = Message.model_validate(
                {
                    **old,
                    "subject": subject,
                    "body": body,
                    "evidence": kept,
                    "flags": [*flags, "Edited by the reviewer; new wording was not checked"],
                    "revises": plan_id,
                }
            )
            number = self._insert(db, "message", message.model_dump(), f"Edits plan #{plan_id}")
            db.execute("UPDATE plans SET status='superseded' WHERE id=?", (plan_id,))
            self.log(db, plan_id, "revised", f"Replaced by plan #{number}")
            return number

    def record_outcome(self, plan_id: int, outcome: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._plan(db, plan_id)
            if row["kind"] != "message" or row["status"] != "executed":
                raise GateError("Outcomes belong to an executed message")
            if not db.execute(
                "INSERT OR IGNORE INTO outcomes VALUES(?,?)", (plan_id, outcome)
            ).rowcount:
                raise GateError("That outcome is already recorded")
            self.log(db, plan_id, "outcome", outcome)
            message = json.loads(row["payload"])
            if outcome in ANSWERED and message["connector"] == "gmail":
                self._stop_again(db, message["recipient"], message["mode"])
            if outcome in ("bounced", "unsubscribed"):
                self._suppress(db, plan_id, message["recipient"], outcome)

    # --- replies ---------------------------------------------------------------------

    @staticmethod
    def _emails(db: sqlite3.Connection, mode: str) -> list[dict[str, Any]]:
        """Emails that were sent (or practised, in dry-run mode), oldest first."""
        outcomes: dict[int, set[str]] = {}
        for row in db.execute("SELECT * FROM outcomes"):
            outcomes.setdefault(row["plan_id"], set()).add(row["outcome"])
        emails = []
        for row in db.execute(
            "SELECT p.id,p.payload,o.started_at FROM plans p JOIN outbox o ON o.plan_id=p.id "
            "WHERE p.kind='message' AND p.status='executed' AND o.mode=? "
            "ORDER BY o.started_at,p.id",
            (mode,),
        ):
            message = json.loads(row["payload"])
            if message["connector"] == "gmail":
                emails.append(
                    {
                        "plan_id": row["id"],
                        "sent_at": row["started_at"],
                        **{key: message[key] for key in ("recipient", "subject")},
                        "company": message.get("company", ""),
                        "outcomes": outcomes.get(row["id"], set()),
                    }
                )
        return emails

    @classmethod
    def _answered(cls, db: sqlite3.Connection, mode: str) -> set[str]:
        """People whose answer stops further email. Practice answers never stop live email."""
        resumed = {
            row["address"]
            for row in db.execute("SELECT address FROM followups_resumed WHERE mode=?", (mode,))
        }
        answered = {
            email["recipient"].lower()
            for email in cls._emails(db, mode)
            if ANSWERED & email["outcomes"]
        }
        return answered - resumed

    @staticmethod
    def _stop_again(db: sqlite3.Connection, address: str, mode: str) -> None:
        db.execute(
            "DELETE FROM followups_resumed WHERE address=? AND mode=?", (address.lower(), mode)
        )

    def resume_followups(self, address: str, mode: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            address = address.lower()
            if address not in self._answered(db, mode):
                raise NotFound("Follow-ups to this address are not stopped")
            db.execute("INSERT INTO followups_resumed VALUES(?,?,?)", (address, mode, self.now()))
            self.log(db, 0, "followups_resumed", f"{address} ({mode})")

    def _to_check(self, db: sqlite3.Connection) -> dict[str, tuple[float, list[dict[str, Any]]]]:
        """Live recipients still waiting for an answer: when to search from, and their emails."""
        people: dict[str, list[dict[str, Any]]] = {}
        for email in self._emails(db, "live"):
            people.setdefault(email["recipient"].lower(), []).append(email)
        closed, stop = self._answered(db, "live"), self._suppressed(db)
        resumed = dict(
            db.execute(
                "SELECT address,resumed_at FROM followups_resumed WHERE mode='live'"
            ).fetchall()
        )
        return {
            address: (resumed.get(address, emails[0]["sent_at"]), emails)
            for address, emails in people.items()
            if address not in closed and not matches(address, stop)
        }

    def check_replies(self, only: str | None = None) -> dict[str, int]:
        """Search the connected inbox for answers and bounces. No lock is held meanwhile."""
        if self.inbox is None:
            raise GateError("No inbox is connected. Record outcomes on each message instead")
        with closing(self.connect()) as db, db:
            people = self._to_check(db)
            checked = dict(db.execute("SELECT address,checked_at FROM reply_checks").fetchall())
        if only is not None:
            due = [only] if only in people else []
        else:
            recent = self.now() - REPLY_WINDOW_SECONDS
            due = [a for a, (_, emails) in people.items() if emails[-1]["sent_at"] > recent]
            due.sort(key=lambda address: checked.get(address, 0.0))
        found = {"checked": 0, "replied": 0, "bounced": 0, "failed": 0}
        problem = ""
        for address in due[:REPLY_BATCH]:
            since, emails = people[address]
            try:
                finding = self.inbox.find(address, since)
            except Exception as exc:
                # One unreadable answer must not hide the rest; an unreachable inbox ends the check.
                found["failed"] += 1
                problem = str(exc) if isinstance(exc, Rejected) else type(exc).__name__
                if isinstance(exc, OSError):
                    break
                continue
            self._record_finding(address, emails, finding)
            found["checked"] += 1
            if finding:
                found[finding.outcome] += 1
        if problem and not found["checked"]:
            raise GateError(f"Could not check for replies: {problem}")
        found["not_checked"] = len(due) - found["checked"] - found["failed"]
        return found

    def _record_finding(
        self, address: str, emails: list[dict[str, Any]], finding: Finding | None
    ) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR REPLACE INTO reply_checks VALUES(?,?)", (address, self.now()))
            if finding is None:
                return
            # Credit the last email sent before the answer arrived.
            before = [e for e in emails if finding.at is None or e["sent_at"] <= finding.at]
            plan_id = (before or emails[:1])[-1]["plan_id"]
            new = db.execute(
                "INSERT OR IGNORE INTO outcomes VALUES(?,?)", (plan_id, finding.outcome)
            ).rowcount
            if finding.outcome == "bounced" and not new:
                return  # already handled; the address may have been allowed again since
            self.log(db, plan_id, "outcome_detected", f"{finding.outcome}, seen in the inbox")
            if finding.outcome == "replied":
                self._stop_again(db, address, "live")
            else:
                self._suppress(db, plan_id, address, "bounced", "auto_suppressed")

    def _check_before_follow_up(self, plan_id: int) -> None:
        """Look for an answer just before emailing someone again. If that fails, do not send."""
        if self.inbox is None or self.settings.send_mode != "live":
            return
        with closing(self.connect()) as db, db:
            row = self._plan(db, plan_id)
            if row["kind"] != "message" or row["status"] != "approved" or self._paused(db):
                return
            message = json.loads(row["payload"])
        if (message["connector"], message["mode"]) == ("gmail", "live"):
            try:
                self.check_replies(message["recipient"].lower())
            except GateError as exc:
                error = f"{exc}. The follow-up was not sent"
                with closing(self.connect()) as db, db:
                    self.log(db, plan_id, "blocked", error)
                raise GateError(error) from None

    def results(self) -> dict[str, Any]:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            last = db.execute("SELECT MAX(checked_at) FROM reply_checks").fetchone()[0]
            return {
                **{mode: summarize(self._emails(db, mode)) for mode in ("live", "dry_run")},
                "signals": self._learning(db),
                "answered": {m: sorted(self._answered(db, m)) for m in ("live", "dry_run")},
                "inbox_connected": self.inbox is not None,
                "last_checked": last,
            }

    @staticmethod
    def _learning(db: sqlite3.Connection) -> list[dict[str, Any]]:
        """Counts per signal type. Dry runs are kept apart because nobody received them."""
        table: dict[tuple[str, str], dict[str, Any]] = {}
        outcomes: dict[int, list[str]] = {}
        for row in db.execute("SELECT * FROM outcomes"):
            outcomes.setdefault(row["plan_id"], []).append(row["outcome"])
        names = ("executed", "rejected", "replied", "meeting", "bounced", "unsubscribed")
        for row in db.execute("SELECT id,status,payload FROM plans WHERE kind='message'"):
            payload = json.loads(row["payload"])
            if row["status"] not in ("executed", "rejected") or not payload.get("signal"):
                continue
            key = (payload["mode"], signal_type(payload["signal"]))
            entry = table.setdefault(
                key, {"mode": key[0], "signal": key[1], **dict.fromkeys(names, 0)}
            )
            for name in (row["status"], *outcomes.get(row["id"], [])):
                entry[name] += 1
        return [table[key] for key in sorted(table)]

    def propose_import(self, rows: list[dict[str, Any]], source: str) -> int:
        records, blocked = screen(rows)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            payload = {"records": records} if records else None
            detail = f"{source} export with {len(records)} usable records"
            return self._insert(db, f"{source}_import", payload, detail, blocked)

    def propose(self, kind: str) -> int:
        if kind not in PROPOSABLE:
            raise ValueError("Unknown agent kind")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self._propose(db, kind)

    # --- reads -----------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with closing(self.connect()) as db, db:
            # Keep queue and audit from the same SQLite read snapshot.
            db.execute("BEGIN")
            plans = [
                {**dict(row), "digest": digest(row["kind"], row["title"], row["payload"])}
                for row in db.execute(
                    "SELECT p.id,p.kind,p.title,p.payload,p.status,p.result,a.expires_at "
                    "FROM plans p LEFT JOIN approvals a ON a.plan_id=p.id "
                    "WHERE p.id>0 ORDER BY p.id"
                )
            ]
            return {
                "plans": plans,
                "audit": [dict(row) for row in db.execute("SELECT * FROM audit ORDER BY id")],
                "audit_chain": self._verify(db),
                "outbox": [dict(row) for row in db.execute("SELECT * FROM outbox")],
                "suppressions": [
                    dict(row) for row in db.execute("SELECT * FROM suppressions ORDER BY address")
                ],
                "outcomes": [dict(row) for row in db.execute("SELECT * FROM outcomes")],
                "answered": sorted(self._answered(db, self.settings.send_mode)),
                "connectors": [
                    {
                        "name": name,
                        "tool": connector.tool,
                        "purpose": connector.purpose,
                        "editable": connector.editable,
                        "enabled": name in self.settings.connectors,
                    }
                    for name, connector in REGISTRY.items()
                ],
                "controls": {
                    "paused": self._paused(db),
                    "paused_by_environment": self.settings.paused,
                    "send_mode": self.settings.send_mode,
                    "daily_send_cap": self.settings.daily_send_cap,
                },
            }

    def report(self, plan_id: int) -> str:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT result FROM plans WHERE id=? AND status='executed' AND kind='teardown'",
                (plan_id,),
            ).fetchone()
            if row is None:
                raise NotFound("Executed teardown not found")
            return str(json.loads(row["result"])["markdown"])

    def invoice(self, plan_id: int) -> bytes:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT pdf FROM plans WHERE id=? AND status='executed' AND kind='invoice'",
                (plan_id,),
            ).fetchone()
            if row is None or row["pdf"] is None:
                raise NotFound("Executed invoice not found")
            return bytes(row["pdf"])

    # --- workspace controls ----------------------------------------------------------

    def _paused(self, db: sqlite3.Connection) -> bool:
        row = db.execute("SELECT value FROM controls WHERE name='paused'").fetchone()
        return self.settings.paused or (row is not None and row["value"] == "1")

    def set_paused(self, paused: bool) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR REPLACE INTO controls VALUES('paused',?)", (str(int(paused)),))
            self.log(db, 0, "paused" if paused else "resumed", "Outbox kill switch")

    def suppress(self, address: str, reason: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._suppress(db, 0, address, reason)

    def _suppress(
        self,
        db: sqlite3.Connection,
        plan_id: int,
        address: str,
        reason: str,
        event: str = "suppressed",
    ) -> None:
        address = address.strip().lower()
        db.execute("INSERT OR REPLACE INTO suppressions VALUES(?,?)", (address, reason))
        self.log(db, plan_id, event, f"{address}: {reason}")

    def unsuppress(self, address: str) -> None:
        address = address.strip().lower()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("DELETE FROM suppressions WHERE address=?", (address,)).rowcount:
                raise NotFound("Address is not suppressed")
            self.log(db, 0, "unsuppressed", address)

    # --- transitions -----------------------------------------------------------------

    @staticmethod
    def _plan(db: sqlite3.Connection, plan_id: int) -> sqlite3.Row:
        row = db.execute("SELECT * FROM plans WHERE id=? AND id>0", (plan_id,)).fetchone()
        if row is None:
            raise NotFound("Plan not found")
        assert isinstance(row, sqlite3.Row)
        return row

    def transition(self, plan_id: int, action: str) -> None:
        if action == "execute":
            self._check_before_follow_up(plan_id)
        error: str | None = None
        job: tuple[str, Any, str] | None = None
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._plan(db, plan_id)
            expected = {"approve": "proposed", "execute": "approved"}.get(action)
            if expected is None:
                raise ValueError("Unknown action")
            if row["status"] != expected:
                error = f"Cannot {action} a {row['status']} plan"
                self.log(db, plan_id, "blocked", error)
            elif action == "approve":
                self._approve(db, row)
            elif error := self._approval_problem(db, row):
                db.execute("UPDATE plans SET status='expired' WHERE id=?", (plan_id,))
                self.log(db, plan_id, "expired", error)
            elif row["kind"] in OUTBOX_KINDS:
                payload = json.loads(row["payload"])
                key = effect_key(row["kind"], payload)
                if error := self._safety_problem(db, row["kind"], payload, key):
                    # The approval stands: these conditions can clear before it expires.
                    self.log(db, plan_id, "blocked", error)
                else:
                    self._record_intent(db, row, payload, key)
                    job = (row["kind"], payload, key)
            else:
                error = self._execute_local(db, row)
        if error:
            raise GateError(error)
        if job:
            self._execute_outbox(plan_id, *job)

    def _approve(self, db: sqlite3.Connection, row: sqlite3.Row) -> None:
        saved = digest(row["kind"], row["title"], row["payload"])
        expires = self.now() + self.settings.approval_ttl_minutes * 60
        db.execute("INSERT INTO approvals VALUES(?,?,?)", (row["id"], saved, expires))
        db.execute("UPDATE plans SET status='approved' WHERE id=?", (row["id"],))
        self.log(db, row["id"], "approved", f"Explicit human approval of saved input {saved[:12]}")

    def _approval_problem(self, db: sqlite3.Connection, row: sqlite3.Row) -> str | None:
        approval = db.execute("SELECT * FROM approvals WHERE plan_id=?", (row["id"],)).fetchone()
        if approval is None:
            return "Approval is not bound to this input; propose a new plan"
        if approval["digest"] != digest(row["kind"], row["title"], row["payload"]):
            return "Input changed after approval; propose a new plan"
        if approval["expires_at"] <= self.now():
            return "Approval expired; propose a new plan"
        return None

    def _execute_local(self, db: sqlite3.Connection, row: sqlite3.Row) -> str | None:
        plan_id = row["id"]
        try:
            payload = json.loads(row["payload"])
            pdf = None
            self.log(db, plan_id, "execution_started")
            if row["kind"] == "hunter":
                result: Any = hunt(payload)
            elif row["kind"] == "strategist":
                result = strategize(payload)
            elif row["kind"] == "invoice":
                pdf = generate_invoice(payload[0]["company"], f"DEMO-{plan_id:04d}")
                result = {"download": f"/api/plans/{plan_id}/invoice.pdf"}
            elif row["kind"] == "icp":
                leads = [EnrichedLead.model_validate(record) for record in payload["records"]]
                result = {"ranking": rank(leads, IcpConfig.model_validate(payload["icp"]))}
            elif row["kind"] == "teardown":
                result = teardown(Market.model_validate(payload))
            elif row["kind"] in ("clay_import", "opengtm_import"):
                result = payload
            else:
                raise ValueError("Unknown stored agent kind")
            db.execute(
                "UPDATE plans SET status='executed',result=?,pdf=? WHERE id=?",
                (json.dumps(result), pdf, plan_id),
            )
            self.log(db, plan_id, "executed", "Local output committed; no external calls")
        except Exception as exc:
            # Failed plans cannot be retried without a new proposal and approval.
            db.execute("UPDATE plans SET status='failed' WHERE id=?", (plan_id,))
            self.log(db, plan_id, "failed", type(exc).__name__)
            return "Execution failed; propose a new plan to retry"
        return None

    # --- outbox ----------------------------------------------------------------------

    @staticmethod
    def _suppressed(db: sqlite3.Connection) -> set[str]:
        return {row["address"] for row in db.execute("SELECT address FROM suppressions")}

    def _safety_problem(
        self, db: sqlite3.Connection, kind: str, payload: Any, key: str
    ) -> str | None:
        if self._paused(db):
            return "Kill switch is on; no outbox work can start"
        if kind == "enrich":
            if payload["providers"] != [provider.name for provider in self.providers]:
                return "Enrichment providers changed since approval; propose a new plan"
        if kind == "outreach" and payload["drafter"] != self._drafter():
            return "The drafter changed since approval; propose a new plan"
        if kind != "message" and payload.get("services") != self._services():
            return "A connected service changed since approval; propose a new plan"
        if kind != "message":
            people = payload["leads"] if kind == "enrich" else payload["records"]
            if any(matches(person["email"], self._suppressed(db)) for person in people):
                return "A lead was suppressed since approval; propose a new plan"
            return None
        message = Message.model_validate(payload)
        if message.mode != self.settings.send_mode:
            return f"Approved for {message.mode} but the workspace is {self.settings.send_mode}"
        if message.connector not in self.settings.connectors:
            return f"The {message.connector} connector is not enabled"
        if message.account != account(self.settings):
            return "The connected account changed since approval; propose a new plan"
        if matches(message.recipient, self._suppressed(db)):
            return "Recipient is on the suppression list"
        if message.connector == "gmail":
            if message.recipient.lower() in self._answered(db, message.mode):
                return "This person already answered, so follow-ups are stopped"
        if message.mode == "live":
            allowed = set(self.settings.recipient_allowlist)
            if "*" not in allowed and not matches(message.recipient, allowed):
                return "Recipient is not in GTM_RECIPIENT_ALLOWLIST"
            if db.execute(
                "SELECT 1 FROM outbox WHERE idempotency_key=? AND mode='live' "
                "AND state IN ('dispatching','sent','outcome_unknown')",
                (key,),
            ).fetchone():
                return "This exact message was already sent or may have been sent"
        used = db.execute(
            "SELECT COUNT(*) FROM outbox WHERE kind='message' AND mode=? AND started_at>? "
            "AND state!='failed'",
            (message.mode, self.now() - 86400),
        ).fetchone()[0]
        if used >= self.settings.daily_send_cap:
            return f"Daily send cap of {self.settings.daily_send_cap} reached"
        return None

    def _record_intent(
        self, db: sqlite3.Connection, row: sqlite3.Row, payload: Any, key: str
    ) -> None:
        db.execute(
            "INSERT INTO outbox VALUES(?,?,?,?,'dispatching',?)",
            (row["id"], row["kind"], key, payload["mode"], self.now()),
        )
        db.execute("UPDATE plans SET status='dispatching' WHERE id=?", (row["id"],))
        self.log(db, row["id"], "dispatch_intent", f"{payload['mode']} intent {key[:12]} saved")

    def _perform(self, kind: str, payload: Any, key: str) -> tuple[str, Any, str]:
        if kind == "enrich":
            return "done", self._enrich(payload), "Enrichment stored; blocked records removed"
        if kind == "outreach":
            drafts = draft_all(
                [EnrichedLead.model_validate(record) for record in payload["records"]],
                IcpConfig.model_validate(payload["icp"]),
                Offer.model_validate(payload["offer"]),
                self.model,
            )
            return "done", drafts, f"{len(drafts['drafts'])} sequences drafted; nothing sent"
        message = Message.model_validate(payload)
        if message.mode == "dry_run":
            # The dispatcher is never reached in dry-run mode.
            result = {"mode": "dry_run", "delivered": False, "would_send": payload}
            return "dry_run", result, "Dry run recorded; nothing left this machine"
        receipt = self.dispatcher.send(message, key)
        return "sent", {"mode": "live", "delivered": True, "receipt": receipt}, "Provider accepted"

    def _enrich(self, payload: Any) -> dict[str, Any]:
        found = waterfall(payload["leads"], self.providers, payload["budget_usd"])
        usable, blocked = screen(found.pop("records"))
        if self.model:
            # An unavailable detector raises, which fails the plan instead of skipping the check.
            passed = []
            for record in usable:
                if reason := self.model.find_injection(record):
                    blocked.append({"company": record["company"][:40], "reason": reason})
                else:
                    passed.append(record)
            usable = passed
        return {"records": usable, "blocked": blocked, **found}

    def _execute_outbox(self, plan_id: int, kind: str, payload: Any, key: str) -> None:
        result: Any = None
        if not self._claim(plan_id):
            raise GateError("This dispatch was already recovered or settled; nothing was sent")
        try:
            state, result, detail = self._perform(kind, payload, key)
        except Rejected as exc:
            state, detail = "failed", str(exc)
        except Exception as exc:
            state, detail = self._uncertain(kind, payload["mode"]), type(exc).__name__
        self._finish(plan_id, state, result, detail)
        if state == "failed":
            raise GateError(f"Execution failed: {detail}. Propose a new plan to retry")
        if state == "outcome_unknown":
            raise GateError("Outcome unknown. Check the provider, then settle this plan")

    def _claim(self, plan_id: int) -> bool:
        """Restart the clock just before the call, unless recovery already took the plan."""
        with closing(self.connect()) as db, db:
            return bool(
                db.execute(
                    "UPDATE outbox SET started_at=? WHERE plan_id=? AND state='dispatching'",
                    (self.now(), plan_id),
                ).rowcount
            )

    @staticmethod
    def _uncertain(kind: str, mode: str) -> str:
        """Only a live message can have an effect that a repeat would duplicate."""
        return "outcome_unknown" if (kind, mode) == ("message", "live") else "failed"

    def _finish(self, plan_id: int, state: str, result: Any, detail: str) -> None:
        status = state if state in ("failed", "outcome_unknown") else "executed"
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                "UPDATE outbox SET state=? WHERE plan_id=? "
                "AND state IN ('dispatching','outcome_unknown')",
                (state, plan_id),
            ).rowcount
            if not updated:  # a reviewer settled it while the provider was still answering
                self.log(db, plan_id, "late_result", f"{state} arrived after settlement")
                return
            if isinstance(result, dict):
                self._log_blocked(db, plan_id, result.get("blocked", []))
            db.execute(
                "UPDATE plans SET status=?,result=? WHERE id=?",
                (status, json.dumps(result) if result is not None else None, plan_id),
            )
            self.log(db, plan_id, status, detail)

    def recover(self) -> None:
        """Move dispatches abandoned by a crash to a state a person can settle."""
        with closing(self.connect()) as db, db:
            cutoff = self.now() - STALE_DISPATCH_SECONDS
            query = (
                "SELECT plan_id,kind,mode FROM outbox WHERE state='dispatching' AND started_at<?"
            )
            if not db.execute(query, (cutoff,)).fetchone():
                return
            db.execute("BEGIN IMMEDIATE")
            for row in db.execute(query, (cutoff,)).fetchall():
                state = self._uncertain(row["kind"], row["mode"])
                db.execute("UPDATE outbox SET state=? WHERE plan_id=?", (state, row["plan_id"]))
                db.execute("UPDATE plans SET status=? WHERE id=?", (state, row["plan_id"]))
                self.log(db, row["plan_id"], state, "No result was recorded for this dispatch")

    def resolve(self, plan_id: int, delivered: bool) -> None:
        """A person checked the provider and says whether the message went out."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._plan(db, plan_id)["status"] != "outcome_unknown":
                raise GateError("Only a plan with an unknown outcome can be settled")
            state, status = ("sent", "executed") if delivered else ("failed", "failed")
            result = {"mode": "live", "delivered": delivered, "settled_by": "local reviewer"}
            db.execute("UPDATE outbox SET state=? WHERE plan_id=?", (state, plan_id))
            db.execute(
                "UPDATE plans SET status=?,result=? WHERE id=?",
                (status, json.dumps(result), plan_id),
            )
            self.log(db, plan_id, "resolved", "Delivered" if delivered else "Not delivered")

    def reject(self, plan_id: int, reason: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            status = self._plan(db, plan_id)["status"]
            if status not in ("proposed", "approved"):
                raise GateError(f"Cannot reject a {status} plan")
            db.execute("UPDATE plans SET status='rejected' WHERE id=?", (plan_id,))
            self.log(db, plan_id, "rejected", reason)
