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
from pathlib import Path
from typing import Any

from gtm.agents import Lead, fixture_leads, hunt, poisoned_lead, strategize
from gtm.config import Settings
from gtm.dispatch import Dispatcher, NoLiveConnector, Rejected
from gtm.enrichment import build_providers, read_clay_export, read_leads, waterfall
from gtm.guard import screen
from gtm.http import Transport, request
from gtm.invoices import generate_invoice
from gtm.model import ModelClient
from gtm.schemas import Message

KINDS = {
    "hunter": "Score three seeded market signals",
    "strategist": "Draft a strategy from seeded lead evidence",
    "invoice": "Generate a synthetic USD 250 invoice PDF",
    "message": "Send one email through the outbox",
    "enrich": "Enrich leads with company and contact data",
    "clay_import": "Import a finished Clay table",
    "attack": "Try to hack it: a poisoned lead",
}
# Kinds the dashboard can propose, with their button labels.
PROPOSABLE = {
    "hunter": "Hunter",
    "strategist": "Strategist",
    "invoice": "Invoice",
    "message": "Message",
    "enrich": "Enrich",
    "attack": "Try to hack it",
}
SEED_KINDS = ("hunter", "strategist", "invoice")
# These run outside the database transaction, through the outbox.
OUTBOX_KINDS = frozenset({"message", "enrich"})
REVIEWER_EVENTS = frozenset(
    {"approved", "rejected", "resolved", "paused", "resumed", "suppressed", "unsuppressed"}
)
STALE_DISPATCH_SECONDS = 300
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
    ) -> None:
        self.path = path
        self.settings = settings or Settings()
        self.dispatcher = dispatcher or NoLiveConnector()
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
                "budget_usd": self.settings.enrichment_budget_usd,
                "leads": leads,
            }, blocked
        if kind == "message":
            lead = leads[0]
            return self._message(
                recipient=lead["email"],
                subject=f"Workspace planning for {lead['company']}",
                body=f"Hello,\n\nI noticed this signal: {lead['signal']}.\n"
                "Would a short planning call be useful?\n\nExample GTM Studio",
            ).model_dump(), blocked
        return leads, blocked

    def _message(self, recipient: str, subject: str, body: str) -> Message:
        return Message(
            connector="gmail",
            tool="GMAIL_SEND_EMAIL",
            account="demo",
            mode="live" if self.settings.send_mode == "live" else "dry_run",
            recipient=recipient,
            subject=subject,
            body=body,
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
        source = "lead file" if self.settings.leads_file and kind != "invoice" else "fixture"
        return self._insert(db, kind, payload, f"Immutable {source} input snapshot", blocked)

    def propose_clay_import(self, path: Path) -> int:
        records, blocked = screen(read_clay_export(path))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            payload = {"records": records} if records else None
            detail = f"Clay export with {len(records)} usable records"
            return self._insert(db, "clay_import", payload, detail, blocked)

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
                "controls": {
                    "paused": self._paused(db),
                    "paused_by_environment": self.settings.paused,
                    "send_mode": self.settings.send_mode,
                    "daily_send_cap": self.settings.daily_send_cap,
                },
            }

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

    def _suppress(self, db: sqlite3.Connection, plan_id: int, address: str, reason: str) -> None:
        address = address.strip().lower()
        db.execute("INSERT OR REPLACE INTO suppressions VALUES(?,?)", (address, reason))
        self.log(db, plan_id, "suppressed", f"{address}: {reason}")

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
                key = hashlib.sha256(row["payload"].encode()).hexdigest()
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
            elif row["kind"] == "clay_import":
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
            if any(matches(lead["email"], self._suppressed(db)) for lead in payload["leads"]):
                return "A lead was suppressed since approval; propose a new plan"
            return None
        message = Message.model_validate(payload)
        if message.mode != self.settings.send_mode:
            return f"Approved for {message.mode} but the workspace is {self.settings.send_mode}"
        if matches(message.recipient, self._suppressed(db)):
            return "Recipient is on the suppression list"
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
        try:
            state, result, detail = self._perform(kind, payload, key)
        except Rejected as exc:
            state, detail = "failed", str(exc)
        except Exception as exc:
            state, detail = self._uncertain(kind), type(exc).__name__
        self._finish(plan_id, state, result, detail)
        if state == "failed":
            raise GateError(f"Execution failed: {detail}. Propose a new plan to retry")
        if state == "outcome_unknown":
            raise GateError("Outcome unknown. Check the provider, then settle this plan")

    @staticmethod
    def _uncertain(kind: str) -> str:
        """Only a message can have an effect that a repeat would duplicate."""
        return "outcome_unknown" if kind == "message" else "failed"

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
            query = "SELECT plan_id,kind FROM outbox WHERE state='dispatching' AND started_at<?"
            if not db.execute(query, (cutoff,)).fetchone():
                return
            db.execute("BEGIN IMMEDIATE")
            for row in db.execute(query, (cutoff,)).fetchall():
                state = self._uncertain(row["kind"])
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
