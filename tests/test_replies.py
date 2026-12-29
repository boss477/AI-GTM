import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest
from test_connectors import SCHEMAS, Composio
from test_connectors import SETTINGS as COMPOSIO

from gtm.app import create_app
from gtm.config import Settings
from gtm.connectors import McpError
from gtm.dispatch import Rejected
from gtm.gate import REPLY_BATCH, REPLY_WINDOW_SECONDS, GateError, NotFound, Queue
from gtm.inbox import ComposioInbox, Finding
from gtm.results import summarize

BUYER = "buyer@northstar.example"
SENDER = f"Asha <{BUYER.upper()}>"
LIVE = Settings(send_mode="live", recipient_allowlist=("*",), daily_send_cap=100)
NOW = 1_800_000_000.0


class Provider:
    def __init__(self):
        self.sent = []

    def send(self, message, key):
        self.sent.append(message)
        return {"id": "1"}


class Clock:
    time = NOW

    def __call__(self):
        return self.time


class Mailbox:
    """Answers per address: a finding, None or an exception."""

    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    def find(self, address, since):
        self.asked.append((address, since))
        answer = self.answers.get(address.partition("@")[0])
        if isinstance(answer, Exception):
            raise answer
        return answer


def build(tmp_path, inbox=None, settings=LIVE):
    provider, clock = Provider(), Clock()
    return Queue(tmp_path / "db", settings, provider, clock, inbox=inbox), provider, clock


def outreach(queue):
    plan_id = queue.propose("outreach")
    execute(queue, plan_id)
    return plan_id


def execute(queue, plan_id):
    queue.transition(plan_id, "approve")
    queue.transition(plan_id, "execute")


def send(queue, source, step=0, lead=0):
    plan_id = queue.propose_message(source, lead, step)
    execute(queue, plan_id)
    return plan_id


def trail(queue, plan_id):
    return [(a["event"], a["actor"]) for a in queue.snapshot()["audit"] if a["plan_id"] == plan_id]


# --- stopping -------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["replied", "meeting"])
@pytest.mark.parametrize("settings", [LIVE, Settings()])
def test_an_answer_stops_an_already_approved_follow_up(tmp_path, outcome, settings):
    queue, provider, _ = build(tmp_path, settings=settings)
    source = outreach(queue)
    first = send(queue, source)
    follow_up = queue.propose_message(source, 0, 1)
    queue.transition(follow_up, "approve")
    before = len(provider.sent)
    queue.record_outcome(first, outcome)
    assert queue.snapshot()["answered"] == [BUYER]
    with pytest.raises(GateError, match="already answered"):
        queue.transition(follow_up, "execute")
    assert len(provider.sent) == before
    assert trail(queue, follow_up)[-1][0] == "blocked"
    send(queue, source, lead=1)  # other people are unaffected


def test_resume_allows_follow_ups_until_the_next_answer(tmp_path):
    queue, provider, _ = build(tmp_path)
    source = outreach(queue)
    queue.record_outcome(send(queue, source), "replied")
    queue.resume_followups(BUYER.upper(), "live")
    with pytest.raises(NotFound):
        queue.resume_followups(BUYER, "live")
    second = send(queue, source, step=1)
    assert len(provider.sent) == 2
    queue.record_outcome(second, "meeting")
    with pytest.raises(GateError, match="already answered"):
        send(queue, source, step=2)


def test_practice_answers_do_not_stop_live_email(tmp_path):
    practice, _, _ = build(tmp_path, settings=Settings())
    practice.record_outcome(send(practice, outreach(practice)), "replied")
    queue, provider, _ = build(tmp_path)
    assert queue.snapshot()["answered"] == []
    send(queue, outreach(queue))
    assert len(provider.sent) == 1


def test_an_answer_does_not_stop_team_messages(tmp_path):
    settings = Settings(connectors=("gmail", "slack"), slack_channel="#sales")
    queue, _, _ = build(tmp_path, settings=settings)
    source = outreach(queue)
    queue.record_outcome(send(queue, source), "replied")
    execute(queue, queue.propose_message(source, 0, 0, "slack"))


def test_a_crm_outcome_does_not_undo_a_resume(tmp_path):
    settings = Settings(connectors=("gmail", "hubspot"))
    queue, _, _ = build(tmp_path, settings=settings)
    source = outreach(queue)
    queue.record_outcome(send(queue, source), "replied")
    contact = queue.propose_message(source, 0, 0, "hubspot")
    execute(queue, contact)
    queue.resume_followups(BUYER, "dry_run")
    queue.record_outcome(contact, "replied")
    send(queue, source, step=1)


# --- checking the inbox ---------------------------------------------------------------


def test_check_records_answers_and_bounces(tmp_path):
    inbox = Mailbox()
    queue, _, clock = build(tmp_path, inbox)
    source = outreach(queue)
    first = send(queue, source)
    clock.time += 4 * 86400
    second = send(queue, source, step=1)
    other = send(queue, source, lead=1)
    people = {json.loads(p["payload"])["recipient"] for p in queue.snapshot()["plans"][-1:]}
    name = people.pop().partition("@")[0]
    inbox.answers = {"buyer": Finding("replied", NOW + 60), name: Finding("bounced", None)}
    found = queue.check_replies()
    assert found == {"checked": 2, "replied": 1, "bounced": 1, "failed": 0, "not_checked": 0}
    # The answer arrived before the second email, so the first one gets the credit.
    outcomes = {(o["plan_id"], o["outcome"]) for o in queue.snapshot()["outcomes"]}
    assert outcomes == {(first, "replied"), (other, "bounced")}
    assert trail(queue, first)[-1] == ("outcome_detected", "demo engine")
    assert trail(queue, other)[-1] == ("auto_suppressed", "demo engine")
    assert (second, "replied") not in outcomes
    assert queue.snapshot()["suppressions"][0]["reason"] == "bounced"
    assert queue.snapshot()["audit_chain"]["valid"]
    assert queue.check_replies()["checked"] == 0  # both are settled


def test_an_old_bounce_does_not_suppress_again(tmp_path):
    inbox = Mailbox(buyer=Finding("bounced", NOW + 60))
    queue, _, clock = build(tmp_path, inbox)
    source = outreach(queue)
    send(queue, source)
    clock.time += 3600
    queue.check_replies()
    queue.unsuppress(BUYER)
    second = send(queue, source, step=1)
    assert queue.snapshot()["suppressions"] == []
    inbox.answers["buyer"] = Finding("bounced", clock.time + 60)
    queue.check_replies()
    assert ("auto_suppressed", "demo engine") in trail(queue, second)


def test_follow_up_checks_the_inbox_first(tmp_path):
    inbox = Mailbox()
    queue, provider, clock = build(tmp_path, inbox)
    source = outreach(queue)
    send(queue, source)
    assert inbox.asked == []  # nobody can have answered a first email
    clock.time += 86400
    send(queue, source, step=1)
    assert inbox.asked == [(BUYER, NOW)]
    inbox.answers["buyer"] = Finding("replied", clock.time + 1)
    clock.time += 86400
    with pytest.raises(GateError, match="already answered"):
        send(queue, source, step=2)
    assert len(provider.sent) == 2
    queue.resume_followups(BUYER, "live")
    inbox.answers["buyer"] = None
    third = queue.propose_message(source, 0, 2)
    execute(queue, third)
    assert inbox.asked[-1] == (BUYER, clock.time)  # only newer mail counts after resuming


@pytest.mark.parametrize("error", [Rejected("tool is off"), McpError("odd"), TimeoutError()])
def test_follow_up_is_not_sent_when_the_check_fails(tmp_path, error):
    inbox = Mailbox(buyer=error)
    queue, provider, _ = build(tmp_path, inbox)
    source = outreach(queue)
    send(queue, source)
    follow_up = queue.propose_message(source, 0, 1)
    with pytest.raises(GateError, match="was not sent"):
        execute(queue, follow_up)
    assert len(provider.sent) == 1
    assert trail(queue, follow_up)[-1][0] == "blocked"
    inbox.answers = {}
    queue.transition(follow_up, "execute")  # the approval still stands
    assert len(provider.sent) == 2


def test_paused_and_dry_run_never_touch_the_inbox(tmp_path):
    inbox = Mailbox()
    queue, _, _ = build(tmp_path, inbox)
    source = outreach(queue)
    send(queue, source)
    queue.set_paused(True)
    with pytest.raises(GateError, match="Kill switch"):
        send(queue, source, step=1)
    dry, _, _ = build(tmp_path, inbox, Settings())
    dry.set_paused(False)
    send(dry, source, step=1)
    assert inbox.asked == []


def seed(queue, count, age=0.0):
    """Record live emails to many people without drafting each one."""
    with closing(sqlite3.connect(queue.path)) as db, db:
        for n in range(count):
            message = {"connector": "gmail", "recipient": f"p{n}@x.example", "subject": "s"}
            row = db.execute(
                "INSERT INTO plans(kind,title,payload,status) VALUES('message','t',?,'executed')",
                (json.dumps({**message, "mode": "live"}),),
            )
            db.execute(
                "INSERT INTO outbox VALUES(?,'message','k','live','sent',?)",
                (row.lastrowid, NOW - age),
            )


def test_large_checks_are_split_and_continue_where_they_stopped(tmp_path):
    inbox = Mailbox(p0=McpError("odd"))
    queue, _, clock = build(tmp_path, inbox)
    seed(queue, REPLY_BATCH + 5)
    first = queue.check_replies()
    assert (first["checked"], first["failed"], first["not_checked"]) == (REPLY_BATCH - 1, 1, 5)
    clock.time += 1
    queue.check_replies()
    assert len({address for address, _ in inbox.asked}) == REPLY_BATCH + 5


def test_an_unreachable_inbox_stops_the_check(tmp_path):
    inbox = Mailbox(p0=TimeoutError())
    queue, _, _ = build(tmp_path, inbox)
    seed(queue, 3)
    with pytest.raises(GateError, match="TimeoutError"):
        queue.check_replies()
    assert len(inbox.asked) == 1


def test_people_left_over_after_a_failure_are_counted(tmp_path):
    inbox = Mailbox(p1=TimeoutError())
    queue, _, _ = build(tmp_path, inbox)
    seed(queue, 4)
    found = queue.check_replies()
    assert (found["checked"], found["failed"], found["not_checked"]) == (1, 1, 2)


def test_old_email_is_not_checked(tmp_path):
    queue, _, _ = build(tmp_path, Mailbox())
    seed(queue, 1, REPLY_WINDOW_SECONDS + 1)
    assert queue.check_replies()["checked"] == 0


# --- reading Gmail through Composio ---------------------------------------------------

FETCH = {"properties": {"query": {"type": "string"}, "max_results": {"type": "integer"}}}


def mail(sender=SENDER, subject="Re: hello", **more):
    return {"sender": sender, "subject": subject, "messageText": "private", **more}


def find(messages, schema=FETCH, address=BUYER, reply=None):
    """Give each search its own result: first answers, then bounces."""
    server = Composio(schemas={**SCHEMAS, "GMAIL_FETCH_EMAILS": schema})
    pages = iter(messages)

    def transport(method, url, headers, body):
        if json.loads(body)["method"] == "tools/call":
            server.reply = reply or {"successful": True, "data": {"messages": next(pages)}}
        return server(method, url, headers, body)

    return ComposioInbox(COMPOSIO, transport).find(address, NOW + 0.5), server


def test_finds_the_first_answer():
    late = datetime.fromtimestamp(NOW + 90, timezone.utc).isoformat().replace("+00:00", "Z")
    mails = [mail(messageTimestamp=late), mail(internalDate=str(int(NOW + 60) * 1000)), mail()]
    finding, server = find([mails])
    assert finding == Finding("replied", NOW + 60)
    assert server.sent() == [
        {
            "name": "GMAIL_FETCH_EMAILS",
            "arguments": {
                "query": f'from:"{BUYER}" after:{int(NOW)} -in:sent',
                "max_results": 25,
            },
        }
    ]


@pytest.mark.parametrize(
    "ignored",
    [
        mail("buyer@northstar.example.evil.example"),
        mail(subject="Automatic reply: hello"),
        mail(subject="Out of office"),
        mail(subject="Re: Fwd: Automatic reply: hello"),
    ],
)
def test_other_senders_and_automatic_replies_are_not_answers(ignored):
    assert find([[ignored], []])[0] is None


@pytest.mark.parametrize(
    ("sender", "subject", "bounced"),
    [
        ("mailer-daemon@googlemail.com", "Delivery Status Notification (Failure)", True),
        ("postmaster@x.example", "Undeliverable: hello", True),
        ("mailer-daemon@googlemail.com", "Delivery Status Notification (Delay)", False),
        ("mailer-daemon@x.example", "Delayed: delivery failed temporarily", False),
        ("friend@x.example", "Delivery failed", False),
    ],
)
def test_bounces(sender, subject, bounced):
    finding, _ = find([[], [mail(sender, subject, messageTimestamp="soon")]])
    assert finding == (Finding("bounced", None) if bounced else None)


@pytest.mark.parametrize(
    "data",
    [{}, {"messages": "none"}, {"messages": [{"subject": "x"}]}, {"messages": [{"sender": BUYER}]}],
)
def test_an_unexpected_format_is_an_error(data):
    with pytest.raises(McpError):
        find([], reply={"successful": True, "data": data})


def test_gmail_leaves_out_an_empty_list():
    assert find([], reply={"successful": True, "data": {"resultSizeEstimate": 0}})[0] is None


@pytest.mark.parametrize(
    "schema",
    [{}, {"properties": {"q": {}}}, {"properties": {"query": {}}, "required": ["user"]}],
)
def test_changed_tool_inputs_are_refused(schema):
    with pytest.raises(Rejected, match="changed"):
        find([], schema)


def test_unusual_addresses_are_not_put_in_a_search():
    with pytest.raises(Rejected, match="safely"):
        find([], address='a"or:b@x.example')


def test_composio_connects_the_inbox(tmp_path):
    queue = Queue(tmp_path / "db", COMPOSIO, transport=Composio())
    assert queue.results()["inbox_connected"]


# --- results --------------------------------------------------------------------------


def test_summary_counts_by_place_in_the_sequence():
    def email(plan_id, recipient, *outcomes):
        return {"plan_id": plan_id, "recipient": recipient, "outcomes": set(outcomes)}

    result = summarize(
        [email(1, "a@x.example"), email(2, "b@x.example", "bounced")]
        + [email(3, "A@x.example", "meeting", "replied")]
    )
    assert [m["plan_id"] for m in result["messages"]] == [3, 2, 1]
    assert result["messages"][0]["outcomes"] == ["replied", "meeting"]
    assert (result["total"]["sent"], result["total"]["answered"]) == (3, 1)
    rows = [(r["position"], r["sent"], r["answered"]) for r in result["by_position"]]
    assert rows == [(1, 2, 0), (2, 1, 1)]


def test_results_keep_dry_runs_apart(tmp_path):
    queue, _, _ = build(tmp_path, settings=Settings())
    queue.record_outcome(send(queue, outreach(queue)), "replied")
    results = queue.results()
    assert results["live"]["total"]["sent"] == 0
    assert results["dry_run"]["total"]["answered"] == 1
    assert results["answered"] == {"live": [], "dry_run": [BUYER]}


def test_routes(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    page = client.get("/results")
    assert b"Which messages get replies" in page.data
    with client.session_transaction() as session:
        headers = {"X-CSRF-Token": session["csrf"]}

    def post(url, **options):
        return client.post(url, headers=headers, **options)

    queue = app.extensions["queue"]
    queue.record_outcome(send(queue, outreach(queue)), "replied")
    assert client.get("/api/results").json["dry_run"]["total"]["answered"] == 1
    assert "No inbox" in post("/api/replies/check").json["error"]
    assert post("/api/replies/check", data="x").status_code == 400
    assert client.post("/api/replies/check").status_code == 403
    queue.inbox = Mailbox()
    assert post("/api/replies/check").json["checked"] == 0
    body = {"address": BUYER, "mode": "dry_run"}
    assert post("/api/followups/resume", json=body).status_code == 200
    assert post("/api/followups/resume", json=body).status_code == 404
    assert post("/api/followups/resume", json={"address": BUYER}).status_code == 400
