"""Atomic evidence-bound issue/task resolution with immutable receipts."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.page_policy import FindingCollector
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.html import parse_html
from lv24_seo.crawl.models import FetchResult, RuleContext
from lv24_seo.crawl.rules.rule_canonical_mismatch import RULE as CANONICAL
from lv24_seo.crawl.rules.rule_noindex_on_200 import RULE as NOINDEX
from lv24_seo.store import Store
from lv24_seo.store.db import migrate
from lv24_seo.store.finding_resolution import resolution_history, resolve_finding

URL = "https://example.com/a"
PROPERTY = "property"
RULE = "noindex-on-200"
DAY = datetime(2026, 12, 1, tzinfo=UTC)
HTML = b'<html><head><link rel="canonical" href="/a"></head><body></body></html>'
FAIL = HTML.replace(b"</head>", b'<meta name="robots" content="noindex"></head>')


def evidence(body, *, partial=False):
    headers = {"Content-Type": "text/html; charset=utf-8"}
    collector = FindingCollector(URL, user_agent="test-agent", respect_robots=True)
    page = parse_html(URL, body, status=200, final_url=URL, headers=headers)
    result = FetchResult(URL, 200, URL, headers=headers, body=body)
    ctx = RuleContext(pages=[page], site_url="https://example.com")
    collector.capture(page, result)
    ev, _ = collector.finish(
        [page], [*NOINDEX.run(ctx), *CANONICAL.run(ctx)], crawl_incomplete=partial
    )
    return ev


def record(store, body, offset, *, partial=False):
    when = DAY + timedelta(seconds=offset)
    return store.record_run(
        "crawl",
        PROPERTY,
        "ok",
        started_at=when,
        finished_at=when + timedelta(seconds=1),
        stats={
            "errors": 0,
            "blocked": 0,
            "truncated": partial,
            "finding_observations": evidence(body, partial=partial),
        },
    )


def fixture(
    tmp_path,
    *,
    partial=False,
    issue_state="open",
    task_state="in_progress",
    current=HTML,
    task_url=URL,
    intervening=False,
):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        a = record(store, FAIL, 0)
        store.upsert_issue(RULE, "high", PROPERTY, URL, seen_at=DAY + timedelta(seconds=1))
        issue = store.list_issues(PROPERTY, state=None)[0]["id"]
        store.set_issue_state(issue, issue_state)
        store.upsert_task(
            "crawl", PROPERTY, task_url, RULE, state=task_state, seen_at=DAY + timedelta(seconds=2)
        )
        task = store.list_tasks(property_id=PROPERTY, state=None)[0]["id"]
        if intervening:
            store.record_run("crawl", PROPERTY, "ok")
        b = record(store, current, 10, partial=partial)
    return db, a, b, issue, task


def states(db, issue, task):
    with Store(db) as store:
        return (
            store.conn.execute("SELECT state FROM issues WHERE id=?", (issue,)).fetchone()[0],
            store.conn.execute("SELECT state FROM tasks WHERE id=?", (task,)).fetchone()[0],
            store.conn.execute("SELECT count(*) FROM finding_resolution_events").fetchone()[0],
        )


def test_dry_run_atomic_apply_replay_and_history(tmp_path):
    db, a, b, issue, task = fixture(tmp_path)
    before = db.read_bytes()
    plan = resolve_finding(db, a, b, issue, task_id=task)["data"]
    assert plan["applied"] is False
    assert db.read_bytes() == before
    sha = plan["plan_sha256"]
    with pytest.raises(SeoError, match="allow-write"):
        resolve_finding(db, a, b, issue, task_id=task, expected_sha256=sha)
    with pytest.raises(SeoError, match="exact"):
        resolve_finding(db, a, b, issue, task_id=task, allow_write=True)
    with pytest.raises(SeoError, match="changed"):
        resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256="0" * 64)
    assert states(db, issue, task) == ("open", "in_progress", 0)
    applied = resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha)[
        "data"
    ]
    assert applied["applied"]
    assert states(db, issue, task) == ("fixed", "verified", 1)
    replay = resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha)[
        "data"
    ]
    assert replay["replayed"] and not replay["applied"]
    assert replay["applied_at"] == applied["applied_at"]
    history = resolution_history(db, issue)["data"]["receipts"]
    assert len(history) == 1 and history[0]["plan"] == plan["plan"]
    # A replay returns only the historic receipt, never re-fixes a regression.
    with Store(db) as store:
        store.upsert_issue(RULE, "high", PROPERTY, URL)
        store.upsert_task("crawl", PROPERTY, URL, RULE)
        store.record_run("crawl", PROPERTY, "ok")
    assert states(db, issue, task) == ("open", "open", 1)
    assert resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha)[
        "data"
    ]["replayed"]
    assert states(db, issue, task) == ("open", "open", 1)


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"partial": True}, "complete"),
        ({"current": FAIL}, "failure-to-pass"),
        ({"issue_state": "ignored"}, "must be open"),
        ({"issue_state": "accepted"}, "must be open"),
        ({"task_state": "dismissed"}, "selected task"),
        ({"task_state": "verified"}, "selected task"),
        ({"task_url": "https://example.com/other"}, "selected task"),
        ({"intervening": True}, "consecutive"),
    ],
)
def test_protected_or_incomplete_evidence(tmp_path, kwargs, reason):
    db, a, b, issue, task = fixture(tmp_path, **kwargs)
    before = db.read_bytes()
    with pytest.raises(SeoError, match=reason):
        resolve_finding(db, a, b, issue, task_id=task)
    assert db.read_bytes() == before


@pytest.mark.parametrize("kind", ["new_run", "issue_refresh", "task_refresh", "tamper"])
def test_stale_plan_rejected(tmp_path, kind):
    db, a, b, issue, task = fixture(tmp_path)
    sha = resolve_finding(db, a, b, issue, task_id=task)["data"]["plan_sha256"]
    with Store(db) as store:
        if kind == "new_run":
            store.record_run("crawl", PROPERTY, "ok")
        elif kind == "issue_refresh":
            store.upsert_issue(RULE, "high", PROPERTY, URL)
        elif kind == "task_refresh":
            store.update_task_state(task, "open")
        else:
            store.conn.execute("UPDATE runs SET stats_json='{}' WHERE id=?", (b,))
            store.conn.commit()
    with pytest.raises(SeoError):
        resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha)
    assert states(db, issue, task)[0] == "open"
    assert states(db, issue, task)[2] == 0


def test_atomic_rollback_on_receipt_insert_failure(tmp_path):
    db, a, b, issue, task = fixture(tmp_path)
    sha = resolve_finding(db, a, b, issue, task_id=task)["data"]["plan_sha256"]
    with Store(db) as store:
        store.conn.execute("""
            CREATE TRIGGER reject_receipt BEFORE INSERT ON finding_resolution_events
            BEGIN SELECT RAISE(ABORT,'synthetic failure'); END
        """)
        store.conn.commit()
    with pytest.raises(SeoError, match="persist"):
        resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha)
    assert states(db, issue, task) == ("open", "in_progress", 0)


def test_schema13_migration_preserves_existing_rows(tmp_path):
    db, a, b, issue, task = fixture(tmp_path)
    with Store(db) as store:
        saved = [tuple(row) for row in store.conn.execute("SELECT * FROM issues")]
        tasks = [tuple(row) for row in store.conn.execute("SELECT * FROM tasks")]
        runs = [tuple(row) for row in store.conn.execute("SELECT * FROM runs")]
        store.conn.execute("DROP TABLE finding_resolution_events")
        store.conn.execute("DELETE FROM schema_migrations WHERE version=13")
        store.conn.commit()
        before = db.read_bytes()
        with pytest.raises(SeoError, match="schema 13"):
            resolve_finding(db, a, b, issue, task_id=task)
        assert db.read_bytes() == before
        assert migrate(store.conn) == [13]
        assert migrate(store.conn) == []
        assert [tuple(row) for row in store.conn.execute("SELECT * FROM issues")] == saved
        assert [tuple(row) for row in store.conn.execute("SELECT * FROM tasks")] == tasks
        assert [tuple(row) for row in store.conn.execute("SELECT * FROM runs")] == runs
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_cli_preview_apply_without_task_and_history(tmp_path):
    db, a, b, issue, task = fixture(tmp_path)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    args = [
        "tasks",
        "resolve-finding",
        "--issue-id",
        str(issue),
        "--previous-run",
        str(a),
        "--current-run",
        str(b),
        "--config",
        str(cfg),
        "--json",
    ]
    before = db.read_bytes()
    preview = CliRunner().invoke(app, args)
    assert preview.exit_code == 0, preview.output
    assert db.read_bytes() == before
    digest = json.loads(preview.stdout)["data"]["plan_sha256"]
    result = CliRunner().invoke(app, [*args, "--allow-write", "--plan-sha256", digest])
    assert result.exit_code == 0, result.output
    assert states(db, issue, task) == ("fixed", "in_progress", 1)
    history = CliRunner().invoke(
        app, ["tasks", "finding-history", "--issue-id", str(issue), "--config", str(cfg), "--json"]
    )
    assert history.exit_code == 0, history.output
    assert len(json.loads(history.stdout)["data"]["receipts"]) == 1


def test_large_payload_and_corrupt_receipt_are_rejected(tmp_path):
    db, a, b, issue, task = fixture(tmp_path)
    with Store(db) as store:
        store.conn.execute("UPDATE tasks SET payload_json=? WHERE id=?", ("x" * 64001, task))
        store.conn.commit()
    with pytest.raises(SeoError, match="read limit"):
        resolve_finding(db, a, b, issue, task_id=task)
    plan = resolve_finding(db, a, b, issue)["data"]
    resolve_finding(db, a, b, issue, allow_write=True, expected_sha256=plan["plan_sha256"])
    with Store(db) as store:
        store.conn.execute("UPDATE finding_resolution_events SET plan_json='{}'")
        store.conn.commit()
    with pytest.raises(SeoError, match=r"profile|fingerprint"):
        resolution_history(db, issue)
    with Store(db) as store:
        store.conn.execute("UPDATE finding_resolution_events SET plan_json=?", ("x" * 64001,))
        store.conn.commit()
    with pytest.raises(SeoError, match="read limit"):
        resolution_history(db, issue)


@pytest.mark.parametrize("workers", [2, 4])
def test_concurrent_process_apply_exactly_once(tmp_path, workers):
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    db, a, b, issue, task = fixture(tmp_path)
    sha = resolve_finding(db, a, b, issue, task_id=task)["data"]["plan_sha256"]
    gate = tmp_path / "go"
    program = """
import json,sys,time
from pathlib import Path
from lv24_seo.store.finding_resolution import resolve_finding
db,a,b,issue,task,sha,gate,ready=sys.argv[1:]
Path(ready).touch()
deadline=time.monotonic()+15
while not Path(gate).exists():
    if time.monotonic()>=deadline:
        raise RuntimeError("gate timeout")
    time.sleep(.01)
p=resolve_finding(Path(db),int(a),int(b),int(issue),task_id=int(task),
                  allow_write=True,expected_sha256=sha)["data"]
print(json.dumps({k:p[k] for k in ("applied","replayed","plan_sha256","applied_at")}),flush=True)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    procs = []
    try:
        for i in range(workers):
            ready = tmp_path / f"ready-{i}"
            procs.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        program,
                        str(db),
                        str(a),
                        str(b),
                        str(issue),
                        str(task),
                        sha,
                        str(gate),
                        str(ready),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                )
            )
        deadline = time.monotonic() + 15
        while not all((tmp_path / f"ready-{i}").is_file() for i in range(workers)):
            assert all(p.poll() is None for p in procs), "worker exited before gate"
            assert time.monotonic() < deadline, "workers did not reach gate"
            time.sleep(0.01)
        gate.touch()
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=15)
            assert proc.returncode == 0, err
            results.append(json.loads(out))
        assert sum(r["applied"] for r in results) == 1
        assert sum(r["replayed"] for r in results) == workers - 1
        assert all(r["plan_sha256"] == sha for r in results)
        assert len({r["applied_at"] for r in results}) == 1
        assert states(db, issue, task) == ("fixed", "verified", 1)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)


@pytest.mark.parametrize("phase", ["after_issue", "after_task", "after_receipt", "after_commit"])
def test_crash_injection_real_process_recovery(tmp_path, phase):
    import os
    import subprocess
    import sys
    from pathlib import Path

    db, a, b, issue, task = fixture(tmp_path)
    sha = resolve_finding(db, a, b, issue, task_id=task)["data"]["plan_sha256"]
    # Instrument the actual SQLite connection in a disposable child. os._exit
    # bypasses finally blocks and normal connection closing, unlike exceptions.
    program = """
import os,sqlite3,sys
from pathlib import Path
from lv24_seo.store.finding_resolution import resolve_finding
db,a,b,issue,task,sha,phase=sys.argv[1:]
original=sqlite3.connect
class CrashConnection(sqlite3.Connection):
    def execute(self,sql,parameters=()):
        cursor=super().execute(sql,parameters)
        if ((phase=="after_issue" and sql.startswith("UPDATE issues SET state='fixed'")) or
            (phase=="after_task" and sql.startswith("UPDATE tasks SET state='verified'")) or
            (phase=="after_receipt" and sql.startswith("INSERT INTO finding_resolution_events"))):
            os._exit(73)
        return cursor
    def commit(self):
        super().commit()
        if phase=="after_commit":
            os._exit(73)
def connect(*args,**kwargs):
    return original(*args,**kwargs,factory=CrashConnection)
sqlite3.connect=connect
resolve_finding(Path(db),int(a),int(b),int(issue),task_id=int(task),
                allow_write=True,expected_sha256=sha)
raise RuntimeError("injection point not reached")
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    result = subprocess.run(
        [sys.executable, "-c", program, str(db), str(a), str(b), str(issue), str(task), sha, phase],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert result.returncode == 73, result.stderr
    committed = phase == "after_commit"
    assert states(db, issue, task) == (
        ("fixed", "verified", 1) if committed else ("open", "in_progress", 0)
    )
    with Store(db) as store:
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # Same confirmed plan after process loss either applies once or replays the
    # durable receipt, without creating a duplicate transition.
    p = resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha)[
        "data"
    ]
    assert p["applied"] is (not committed) and p["replayed"] is committed
    assert states(db, issue, task) == ("fixed", "verified", 1)


def test_schema13_backup_restore_preserves_receipt_and_replay(tmp_path, monkeypatch):
    from lv24_seo.core.backup import create_backup, restore_to_directory

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    db, a, b, issue, task = fixture(workspace)
    sha = resolve_finding(db, a, b, issue, task_id=task)["data"]["plan_sha256"]
    resolve_finding(db, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha)
    expected = resolution_history(db, issue)["data"]
    config = workspace / "seo.toml"
    config.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    # Keep config discovery and environment fully isolated.
    monkeypatch.chdir(workspace)
    source = db.read_bytes()
    archived = create_backup(out_dir=tmp_path, config_path=config, env={}, now=DAY)
    restored = restore_to_directory(
        archive_path=archived.archive_path, directory=tmp_path / "restored"
    )
    from lv24_seo.store.db import SCHEMA_VERSION

    assert restored.schema_version == SCHEMA_VERSION
    assert restored.quick_check == "ok"
    target = restored.database_path
    assert target is not None
    assert resolution_history(target, issue)["data"] == expected
    assert states(target, issue, task) == ("fixed", "verified", 1)
    replay = resolve_finding(
        target, a, b, issue, task_id=task, allow_write=True, expected_sha256=sha
    )["data"]
    assert replay["replayed"] and not replay["applied"]
    assert states(target, issue, task) == ("fixed", "verified", 1)
    assert db.read_bytes() == source
