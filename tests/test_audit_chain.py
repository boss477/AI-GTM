import sqlite3
from contextlib import closing

import pytest

from gtm.__main__ import main
from gtm.gate import Queue


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("GTM_DATA_DIR", str(tmp_path))
    queue = Queue(tmp_path / "queue.sqlite3")
    queue.transition(1, "approve")
    return queue.path


def tamper(path, *statements):
    with closing(sqlite3.connect(path)) as db, db:
        for name in ("audit_no_update", "audit_no_delete", "chain_no_update", "chain_no_delete"):
            db.execute(f"DROP TRIGGER {name}")
        for statement in statements:
            db.execute(statement)


def test_verify_accepts_an_untouched_log(database, capsys):
    before = database.read_bytes()
    assert main(["verify"]) == 0
    head = capsys.readouterr().out.split()[-1]
    assert main(["verify", "--head", head]) == 0
    assert main(["verify", "--head", "0" * 64]) == 1
    assert database.read_bytes() == before  # verification never writes to the evidence


@pytest.mark.parametrize(
    "statement,row",
    [
        ("UPDATE audit SET detail='nothing to see' WHERE id=2", 2),
        ("DELETE FROM audit WHERE id=2", 3),
        ("DELETE FROM audit WHERE id=4", 4),
        ("DELETE FROM audit_chain WHERE audit_id=3", 3),
        ("INSERT INTO audit(plan_id,event,actor,detail) VALUES(2,'approved','x','')", 5),
    ],
)
def test_edits_break_the_chain(database, capsys, statement, row):
    tamper(database, statement)
    assert main(["verify"]) == 1
    assert f"row {row}" in capsys.readouterr().out


def test_truncating_the_tail_needs_a_saved_head(database, capsys):
    main(["verify"])
    head = capsys.readouterr().out.split()[-1]
    tamper(database, "DELETE FROM audit_chain WHERE audit_id=4", "DELETE FROM audit WHERE id=4")
    assert main(["verify"]) == 0  # the documented limit of a local chain
    assert main(["verify", "--head", head]) == 1


def test_verify_without_a_database(tmp_path, monkeypatch):
    monkeypatch.setenv("GTM_DATA_DIR", str(tmp_path / "none"))
    assert main(["verify"]) == 2


def test_default_command_serves_locally(tmp_path, monkeypatch):
    calls = []
    monkeypatch.delenv("GTM_HOST", raising=False)
    monkeypatch.setenv("GTM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("gtm.__main__.serve", lambda app, **options: calls.append(options))
    assert main([]) == 0
    assert calls[0]["host"] == "127.0.0.1"


@pytest.mark.parametrize("content", [b"not a database, just some text", b""])
def test_verify_reports_an_unreadable_file(tmp_path, monkeypatch, capsys, content):
    monkeypatch.setenv("GTM_DATA_DIR", str(tmp_path))
    (tmp_path / "queue.sqlite3").write_bytes(content)
    assert main(["verify"]) == 2
    assert "Cannot verify" in capsys.readouterr().out


def test_verify_reports_malformed_audit_values(database, capsys):
    tamper(database, "UPDATE audit SET detail=x'00ff' WHERE id=2")
    assert main(["verify"]) == 2
    assert "Cannot verify" in capsys.readouterr().out
