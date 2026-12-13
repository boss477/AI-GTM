"""One queue and transaction boundary for every demo agent.

BEGIN IMMEDIATE serializes approvals/execution across threads and processes.
Outputs (including PDF bytes) and the executed audit entry commit together.
No external effects occur: a rollback cannot leave a sent email behind.
"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from gtm.agents import fixture_leads, hunt, strategize
from gtm.invoices import generate_invoice

KINDS = {
    "hunter": "Score three seeded market signals",
    "strategist": "Draft a strategy from seeded lead evidence",
    "invoice": "Generate a synthetic USD 250 invoice PDF",
}


class GateError(Exception):
    """An invalid or disallowed state transition."""


class Queue:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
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
                CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
                    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
                    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS plan_immutable BEFORE UPDATE OF kind,title,payload
                    ON plans BEGIN SELECT RAISE(ABORT, 'plan is immutable'); END;
            """)
            # Seed once inside the same write lock, including under simultaneous startup.
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM plans LIMIT 1").fetchone():
                for kind in KINDS:
                    self._propose(db, kind)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def log(db: sqlite3.Connection, plan_id: int, event: str, detail: str = "") -> None:
        db.execute(
            "INSERT INTO audit(plan_id,event,actor,detail) VALUES(?,?,?,?)",
            (plan_id, event, "local reviewer" if event == "approved" else "demo engine", detail),
        )

    def _propose(self, db: sqlite3.Connection, kind: str) -> int:
        cursor = db.execute(
            "INSERT INTO plans(kind,title,payload) VALUES(?,?,?)",
            (kind, KINDS[kind], json.dumps(fixture_leads())),
        )
        assert cursor.lastrowid is not None
        self.log(db, cursor.lastrowid, "proposed", "Immutable fixture input snapshot")
        return cursor.lastrowid

    def propose(self, kind: str) -> int:
        if kind not in KINDS:
            raise ValueError("Unknown agent kind")
        with closing(self.connect()) as db, db:
            return self._propose(db, kind)

    def snapshot(self) -> dict[str, Any]:
        with closing(self.connect()) as db, db:
            # Keep queue and audit from the same SQLite read snapshot.
            db.execute("BEGIN")
            plans = [
                dict(row)
                for row in db.execute(
                    "SELECT id,kind,title,payload,status,result FROM plans ORDER BY id"
                )
            ]
            audit = [dict(row) for row in db.execute("SELECT * FROM audit ORDER BY id")]
        return {"plans": plans, "audit": audit}

    def transition(self, plan_id: int, action: str) -> None:
        error: str | None = None
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
            if row is None:
                raise LookupError("Plan not found")
            expected = {"approve": "proposed", "execute": "approved"}.get(action)
            if expected is None:
                raise ValueError("Unknown action")
            if row["status"] != expected:
                error = f"Cannot {action} a {row['status']} plan"
                self.log(db, plan_id, "blocked", error)
            elif action == "approve":
                db.execute("UPDATE plans SET status='approved' WHERE id=?", (plan_id,))
                self.log(db, plan_id, "approved", "Explicit human approval of saved input")
            else:
                try:
                    leads = json.loads(row["payload"])
                    pdf = None
                    self.log(db, plan_id, "execution_started")
                    if row["kind"] == "hunter":
                        result: Any = hunt(leads)
                    elif row["kind"] == "strategist":
                        result = strategize(leads)
                    elif row["kind"] == "invoice":
                        pdf = generate_invoice(leads[0]["company"], f"DEMO-{plan_id:04d}")
                        result = {"download": f"/api/plans/{plan_id}/invoice.pdf"}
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
                    error = "Execution failed; propose a new plan to retry"
        if error:
            raise GateError(error)

    def invoice(self, plan_id: int) -> bytes:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT pdf FROM plans WHERE id=? AND status='executed' AND kind='invoice'",
                (plan_id,),
            ).fetchone()
            if row is None or row["pdf"] is None:
                raise LookupError("Executed invoice not found")
            return bytes(row["pdf"])
