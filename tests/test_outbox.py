import json
import sqlite3
from contextlib import closing

import pytest
from pydantic import ValidationError

from gtm.config import Settings
from gtm.dispatch import Rejected
from gtm.gate import STALE_DISPATCH_SECONDS, GateError, Queue, effect_key
from gtm.schemas import Message

LIVE = Settings(send_mode="live", recipient_allowlist=("@northstar.example",))


class Provider:
    def __init__(self, error=None, hook=None):
        self.sent, self.error, self.hook = [], error, hook

    def send(self, message, key):
        self.sent.append(message)
        if self.hook:
            self.hook()
        if self.error:
            raise self.error
        return {"id": "provider-1"}


class Clock:
    time = 1_000_000.0

    def __call__(self):
        return self.time


def approved(queue, kind="message"):
    plan_id = queue.propose(kind)
    queue.transition(plan_id, "approve")
    return plan_id


def plan(queue, plan_id):
    return next(p for p in queue.snapshot()["plans"] if p["id"] == plan_id)


def events(queue, plan_id):
    return [a["event"] for a in queue.snapshot()["audit"] if a["plan_id"] == plan_id]


def test_dry_run_never_reaches_the_dispatcher(tmp_path):
    provider = Provider()
    queue = Queue(tmp_path / "db", dispatcher=provider)
    plan_id = approved(queue)
    queue.transition(plan_id, "execute")
    assert provider.sent == []
    result = json.loads(plan(queue, plan_id)["result"])
    assert result["delivered"] is False
    assert result["would_send"]["recipient"] == "buyer@northstar.example"
    assert events(queue, plan_id) == ["proposed", "approved", "dispatch_intent", "executed"]


def test_live_send_commits_intent_first_and_holds_no_lock(tmp_path):
    seen = []

    def during_send():
        # Another writer can work, and the intent is already durable.
        seen.append(plan(queue, plan_id)["status"])
        queue.propose("hunter")

    provider = Provider(hook=during_send)
    queue = Queue(tmp_path / "db", LIVE, provider)
    plan_id = approved(queue)
    queue.transition(plan_id, "execute")
    assert seen == ["dispatching"]
    assert len(provider.sent) == 1
    assert json.loads(plan(queue, plan_id)["result"])["receipt"] == {"id": "provider-1"}
    with pytest.raises(GateError):
        queue.transition(plan_id, "execute")
    assert len(provider.sent) == 1


def test_unapproved_message_is_never_sent(tmp_path):
    provider = Provider()
    queue = Queue(tmp_path / "db", LIVE, provider)
    plan_id = queue.propose("message")
    with pytest.raises(GateError):
        queue.transition(plan_id, "execute")
    assert provider.sent == []


@pytest.mark.parametrize("delivered,status", [(True, "executed"), (False, "failed")])
def test_timeout_is_unknown_until_a_person_settles_it(tmp_path, delivered, status):
    provider = Provider(TimeoutError("private detail"))
    queue = Queue(tmp_path / "db", LIVE, provider)
    plan_id = approved(queue)
    with pytest.raises(GateError, match="Outcome unknown"):
        queue.transition(plan_id, "execute")
    assert plan(queue, plan_id)["status"] == "outcome_unknown"
    assert "private" not in str(queue.snapshot())
    with pytest.raises(GateError):
        queue.transition(plan_id, "execute")
    # An identical message may already be out, so a second plan cannot send it.
    twin = approved(queue)
    with pytest.raises(GateError, match="may have been sent"):
        queue.transition(twin, "execute")
    assert len(provider.sent) == 1
    queue.resolve(plan_id, delivered)
    assert plan(queue, plan_id)["status"] == status
    with pytest.raises(GateError):
        queue.resolve(plan_id, delivered)


def test_definite_rejection_fails_and_allows_a_new_plan(tmp_path):
    provider = Provider(Rejected("Provider refused the address"))
    queue = Queue(tmp_path / "db", LIVE, provider)
    plan_id = approved(queue)
    with pytest.raises(GateError, match="Provider refused"):
        queue.transition(plan_id, "execute")
    assert plan(queue, plan_id)["status"] == "failed"
    provider.error = None
    queue.transition(approved(queue), "execute")
    assert len(provider.sent) == 2


def test_live_without_a_connector_fails_closed(tmp_path):
    queue = Queue(tmp_path / "db", LIVE)
    with pytest.raises(GateError, match="No live connector"):
        queue.transition(approved(queue), "execute")


def test_crash_during_dispatch_is_recovered_as_unknown(tmp_path):
    class Crash(BaseException):
        pass

    clock = Clock()
    queue = Queue(tmp_path / "db", LIVE, Provider(Crash()), clock)
    plan_id = approved(queue)
    with pytest.raises(Crash):
        queue.transition(plan_id, "execute")
    assert plan(queue, plan_id)["status"] == "dispatching"
    Queue(tmp_path / "db", LIVE, now=clock)  # too recent: another process may still be sending
    assert plan(queue, plan_id)["status"] == "dispatching"
    clock.time += STALE_DISPATCH_SECONDS + 1
    Queue(tmp_path / "db", LIVE, now=clock)
    assert plan(queue, plan_id)["status"] == "outcome_unknown"


def test_result_after_settlement_does_not_overwrite_the_reviewer(tmp_path):
    clock = Clock()

    def settle_early():
        clock.time += STALE_DISPATCH_SECONDS + 1
        queue.recover()
        queue.resolve(plan_id, False)

    queue = Queue(tmp_path / "db", LIVE, Provider(hook=settle_early), clock)
    plan_id = approved(queue)
    queue.transition(plan_id, "execute")
    assert plan(queue, plan_id)["status"] == "failed"
    assert events(queue, plan_id)[-1] == "late_result"


def test_approval_expires(tmp_path):
    clock = Clock()
    queue = Queue(tmp_path / "db", Settings(approval_ttl_minutes=5), now=clock)
    plan_id = approved(queue, "hunter")
    clock.time += 301
    with pytest.raises(GateError, match="expired"):
        queue.transition(plan_id, "execute")
    assert plan(queue, plan_id)["status"] == "expired"
    assert plan(queue, plan_id)["result"] is None


@pytest.mark.parametrize("change", ["payload", "approval"])
def test_approval_is_bound_to_the_exact_input(tmp_path, change):
    queue = Queue(tmp_path / "db")
    queue.transition(1, "approve")
    with closing(queue.connect()) as db, db:  # someone with file access edits the database
        if change == "payload":
            db.execute("DROP TRIGGER plan_immutable")
            db.execute("UPDATE plans SET payload='[]' WHERE id=1")
        else:
            db.execute("DELETE FROM approvals")
    with pytest.raises(GateError, match="propose a new plan"):
        queue.transition(1, "execute")
    assert plan(queue, 1)["status"] == "expired"


def test_kill_switch_stops_sends_but_keeps_the_approval(tmp_path):
    provider = Provider()
    queue = Queue(tmp_path / "db", LIVE, provider)
    plan_id = approved(queue)
    queue.set_paused(True)
    with pytest.raises(GateError, match="Kill switch"):
        queue.transition(plan_id, "execute")
    assert plan(queue, plan_id)["status"] == "approved"
    assert provider.sent == []
    queue.set_paused(False)
    queue.transition(plan_id, "execute")
    assert len(provider.sent) == 1
    environment = Queue(tmp_path / "db", Settings(paused=True))
    environment.set_paused(False)  # the dashboard cannot override the environment
    with pytest.raises(GateError, match="Kill switch"):
        environment.transition(approved(environment), "execute")


@pytest.mark.parametrize("address", ["BUYER@northstar.example", "@northstar.example"])
def test_suppression_applies_after_approval(tmp_path, address):
    queue = Queue(tmp_path / "db")
    plan_id = approved(queue)
    queue.suppress(address, "opted out")
    with pytest.raises(GateError, match="suppression"):
        queue.transition(plan_id, "execute")
    queue.unsuppress(address)
    queue.transition(plan_id, "execute")
    with pytest.raises(LookupError):
        queue.unsuppress(address)


def test_live_recipient_must_be_allowlisted(tmp_path):
    for allowlist, allowed in [((), False), (("@other.example",), False), (("*",), True)]:
        provider = Provider()
        settings = Settings(send_mode="live", recipient_allowlist=allowlist)
        queue = Queue(tmp_path / str(allowlist), settings, provider)
        plan_id = approved(queue)
        if allowed:
            queue.transition(plan_id, "execute")
        else:
            with pytest.raises(GateError, match="ALLOWLIST"):
                queue.transition(plan_id, "execute")
        assert len(provider.sent) == int(allowed)


def test_daily_cap_rolls_over(tmp_path):
    clock = Clock()
    queue = Queue(tmp_path / "db", Settings(daily_send_cap=1), now=clock)
    queue.transition(approved(queue), "execute")
    second = approved(queue)
    with pytest.raises(GateError, match="cap of 1"):
        queue.transition(second, "execute")
    clock.time += 86401
    queue.transition(approved(queue), "execute")


def test_dry_run_approval_cannot_become_a_live_send(tmp_path):
    plan_id = approved(Queue(tmp_path / "db"))
    provider = Provider()
    with pytest.raises(GateError, match="Approved for dry_run"):
        Queue(tmp_path / "db", LIVE, provider).transition(plan_id, "execute")
    assert provider.sent == []


def test_rejected_plan_is_final(tmp_path):
    queue = Queue(tmp_path / "db")
    queue.reject(1, "weak signal")
    for action in ("approve", "execute"):
        with pytest.raises(GateError):
            queue.transition(1, action)
    with pytest.raises(GateError):
        queue.reject(1, "again")


def test_message_schema_is_strict(tmp_path):
    queue = Queue(tmp_path / "db")
    valid = json.loads(plan(queue, queue.propose("message"))["payload"])
    assert Message.model_validate(valid)
    for change in (
        {"recipient": "a@b.example\nBcc: c@d.example"},
        {"extra": 1},
        {"mode": "LIVE"},
        {"subject": "x" * 301},
        {"body": ""},
        {"connector": "shell"},
    ):
        with pytest.raises(ValidationError):
            Message.model_validate({**valid, **change})


def test_settings_from_environment():
    assert Settings.from_env({}) == Settings()
    settings = Settings.from_env(
        {
            "GTM_SEND_MODE": "live",
            "GTM_KILL_SWITCH": "1",
            "GTM_DAILY_SEND_CAP": "3",
            "GTM_RECIPIENT_ALLOWLIST": " A@b.example, @c.example ",
            "GTM_APPROVAL_TTL_MINUTES": "9",
        }
    )
    assert settings == Settings(
        send_mode="live",
        paused=True,
        daily_send_cap=3,
        recipient_allowlist=("a@b.example", "@c.example"),
        approval_ttl_minutes=9,
    )
    for bad in ({"GTM_SEND_MODE": "yes"}, {"GTM_DAILY_SEND_CAP": "-1"}):
        with pytest.raises(ValueError):
            Settings.from_env(bad)


def test_database_from_version_0_2_is_upgraded(tmp_path):
    with closing(sqlite3.connect(tmp_path / "db")) as db, db:
        db.executescript("""
            CREATE TABLE plans (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
                payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'proposed',
                result TEXT, pdf BLOB);
            CREATE TABLE audit (id INTEGER PRIMARY KEY, plan_id INTEGER NOT NULL REFERENCES
                plans(id), event TEXT NOT NULL, actor TEXT NOT NULL, detail TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT 'then');
            INSERT INTO plans(kind,title,payload,status) VALUES('hunter','t','[]','approved');
            INSERT INTO audit(plan_id,event,actor,detail) VALUES(1,'approved','x','y');
        """)
    queue = Queue(tmp_path / "db")
    state = queue.snapshot()
    assert len(state["plans"]) == 1
    assert state["audit_chain"]["valid"]
    # An approval from before digests existed does not count.
    with pytest.raises(GateError, match="not bound"):
        queue.transition(1, "execute")


def test_worker_that_wakes_after_settlement_sends_nothing(tmp_path, monkeypatch):
    clock, provider = Clock(), Provider()
    queue = Queue(tmp_path / "db", LIVE, provider, clock)
    plan_id = approved(queue)
    claim = queue._claim

    def slow_claim(number):  # the worker is suspended between saving the intent and sending
        clock.time += STALE_DISPATCH_SECONDS + 1
        queue.recover()
        queue.resolve(plan_id, False)
        return claim(number)

    monkeypatch.setattr(queue, "_claim", slow_claim)
    with pytest.raises(GateError, match="nothing was sent"):
        queue.transition(plan_id, "execute")
    assert provider.sent == []


def test_crashed_dry_run_is_failed_not_unknown(tmp_path, monkeypatch):
    clock = Clock()
    queue = Queue(tmp_path / "db", now=clock)
    plan_id = approved(queue)
    monkeypatch.setattr(queue, "_execute_outbox", lambda *args: None)
    queue.transition(plan_id, "execute")
    clock.time += STALE_DISPATCH_SECONDS + 1
    queue.recover()
    assert plan(queue, plan_id)["status"] == "failed"


def test_address_case_does_not_hide_a_duplicate():
    message = dict.fromkeys(("connector", "tool", "account", "mode", "subject", "body"), "x")
    keys = {
        effect_key("message", {**message, "recipient": r}) for r in ("a@b.example", "A@B.example")
    }
    assert len(keys) == 1


@pytest.mark.parametrize("value,paused", [("off", False), (" False ", False), ("yes", True)])
def test_kill_switch_words(value, paused):
    assert Settings.from_env({"GTM_KILL_SWITCH": value}).paused is paused


@pytest.mark.parametrize(
    "env",
    [
        {"GTM_ENRICHMENT_BUDGET_USD": "nan"},
        {"GTM_LOOKUP_COST_USD": "-1"},
        {"GTM_MODEL_BASE_URL": "https://m.example"},
    ],
)
def test_unsafe_settings_stop_startup(env):
    with pytest.raises(ValueError):
        Settings.from_env(env)
