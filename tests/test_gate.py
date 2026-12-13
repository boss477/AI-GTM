import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from gtm.gate import GateError, Queue


def test_seed_once_and_persist(tmp_path):
    first = Queue(tmp_path / "db")
    first.transition(1, "approve")
    second = Queue(tmp_path / "db")
    state = second.snapshot()
    assert len(state["plans"]) == 3
    assert state["plans"][0]["status"] == "approved"
    assert [a["event"] for a in state["audit"]] == ["proposed", "proposed", "proposed", "approved"]


@pytest.mark.parametrize("plan_id", [1, 2, 3])
def test_nothing_executes_without_approval(app, plan_id):
    queue = app.extensions["queue"]
    with pytest.raises(GateError, match="Cannot execute"):
        queue.transition(plan_id, "execute")
    plan = queue.snapshot()["plans"][plan_id - 1]
    assert plan["status"] == "proposed"
    assert plan["result"] is None
    assert queue.snapshot()["audit"][-1]["event"] == "blocked"
    with pytest.raises(LookupError):
        queue.invoice(plan_id)


@pytest.mark.parametrize("plan_id", [1, 2, 3])
def test_full_lifecycle_and_no_replay(app, plan_id):
    queue = app.extensions["queue"]
    queue.transition(plan_id, "approve")
    with pytest.raises(GateError):
        queue.transition(plan_id, "approve")
    queue.transition(plan_id, "execute")
    original = queue.snapshot()["plans"][plan_id - 1]
    with pytest.raises(GateError):
        queue.transition(plan_id, "execute")
    assert queue.snapshot()["plans"][plan_id - 1] == original
    events = [a["event"] for a in queue.snapshot()["audit"] if a["plan_id"] == plan_id]
    assert events == ["proposed", "approved", "blocked", "execution_started", "executed", "blocked"]


def test_simultaneous_execute_only_runs_once(app, monkeypatch):
    import gtm.gate

    calls = []
    real = gtm.gate.generate_invoice

    def generate(*args):
        calls.append(1)
        return real(*args)

    monkeypatch.setattr(gtm.gate, "generate_invoice", generate)
    queue = app.extensions["queue"]
    queue.transition(3, "approve")

    def execute(_):
        try:
            queue.transition(3, "execute")
            return "executed"
        except GateError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(execute, range(4)))
    assert results.count("executed") == 1
    assert len(calls) == 1


def test_failure_is_logged_and_requires_new_approval(app, monkeypatch):
    def fail(*args):
        raise RuntimeError("private exception details")

    monkeypatch.setattr("gtm.gate.generate_invoice", fail)
    queue = app.extensions["queue"]
    queue.transition(3, "approve")
    with pytest.raises(GateError, match="Execution failed"):
        queue.transition(3, "execute")
    state = queue.snapshot()
    assert state["plans"][2]["status"] == "failed"
    assert state["plans"][2]["result"] is None
    assert state["audit"][-1]["event"] == "failed"
    assert "private" not in str(state)
    with pytest.raises(LookupError):
        queue.invoice(3)
    with pytest.raises(GateError):
        queue.transition(3, "execute")


def test_snapshot_and_audit_are_immutable(app):
    queue = app.extensions["queue"]
    with closing(queue.connect()) as db, db:
        for statement in [
            "UPDATE plans SET payload='[]' WHERE id=1",
            "UPDATE audit SET event='approved' WHERE id=1",
            "DELETE FROM audit WHERE id=1",
        ]:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)


def test_unknown_inputs(app):
    queue = app.extensions["queue"]
    with pytest.raises(ValueError):
        queue.propose("shell")
    with pytest.raises(ValueError):
        queue.transition(1, "delete")
    with pytest.raises(LookupError):
        queue.transition(999, "execute")


def test_new_proposal_is_pending(app):
    queue = app.extensions["queue"]
    number = queue.propose("invoice")
    assert number == 4
    assert queue.snapshot()["plans"][-1]["status"] == "proposed"
    with pytest.raises(GateError):
        queue.transition(number, "execute")
