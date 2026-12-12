"""Managed foreground crawl CLI and real synthetic acquisition."""

import json
import time
from dataclasses import replace

import httpx
import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.core.config import load_config
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.job_executor import crawl_request, run_crawl_job
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobLedger

BASE = "https://example.com/"


def workspace(tmp_path):
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[storage]\ndata_dir = "."\n[project]\nbase_url = "https://example.com/"\n',
        encoding="utf-8",
    )
    db = tmp_path / "seo.sqlite3"
    with Store(db):
        pass
    return cfg, db


def cli(cfg, *args, code=0):
    result = CliRunner().invoke(app, ["job", *args, "--config", str(cfg), "--json"])
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def test_queue_status_cancel_and_identity_guard(tmp_path, monkeypatch):
    cfg, db = workspace(tmp_path)

    def forbidden(**kwargs):
        pytest.fail("unexpected network acquisition")

    monkeypatch.setattr("lv24_seo.services.Fetcher", forbidden)
    a = cli(cfg, "start", "--max-urls", "5")["data"]
    b = cli(cfg, "start", "--max-urls", "5")["data"]
    assert a["created"] and not b["created"] and a["job"] == b["job"]
    assert not a["network_started"]
    job = a["job"]
    jid = str(job["id"])
    before = db.read_bytes()
    assert cli(cfg, "status", jid)["data"]["job"] == job
    assert db.read_bytes() == before
    assert not cli(cfg, "run", jid, "--max-urls", "5", code=2)["ok"]
    assert not cli(cfg, "run", jid, "--max-urls", "6", "--allow-network", code=2)["ok"]
    cfg.write_text(cfg.read_text() + '[crawl]\nuser_agent = "other"\n', encoding="utf-8")
    assert not cli(cfg, "run", jid, "--max-urls", "5", "--allow-network", code=2)["ok"]
    assert cli(cfg, "status", jid)["data"]["job"]["state"] == "queued"
    assert cli(cfg, "cancel", jid)["data"]["job"]["state"] == "cancelled"


@pytest.mark.parametrize("stop,lost_finish", [(False, False), (True, False), (False, True)])
def test_actual_crawl_job_with_separate_connection_cancel(tmp_path, monkeypatch, stop, lost_finish):
    cfg, db = workspace(tmp_path)
    job = cli(cfg, "start", "--max-urls", "5")["data"]["job"]
    jid = str(job["id"])
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(404, text="missing")
        if req.url.path == "/":
            if stop:
                with Store(db) as store:
                    assert JobLedger(store.conn).cancel(job["id"])["state"] == "cancel_requested"
                time.sleep(0.3)
            return httpx.Response(
                200, headers={"Content-Type": "text/html"}, text="<html><title>Home</title></html>"
            )
        pytest.fail("unexpected synthetic request")

    fetcher = Fetcher(transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"])
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **kwargs: fetcher)
    if lost_finish:

        def lost(*args, **kwargs):
            raise RuntimeError("synthetic loss after commit")

        monkeypatch.setattr(JobLedger, "finish", lost)
        config = load_config(cfg)
        with pytest.raises(RuntimeError, match="loss after commit"):
            run_crawl_job(config, job["id"], crawl_request(config, BASE, 5))
        with Store(db) as store:
            ledger = JobLedger(store.conn)
            held, created = ledger.enqueue(job["request_sha256"])
            assert not created and held["state"] == "running"
            run = store.conn.execute("SELECT id,stats_json FROM runs").fetchone()
            assert held["result_run_id"] == run["id"]
            assert held["progress"]["phase"] == "persisting"
            assert held["progress"]["http_requests"] == 3
            assert json.loads(run["stats_json"])["finding_observations"]
            assert calls == ["/robots.txt", "/sitemap.xml", "/"]
        return
    result = cli(cfg, "run", jid, "--max-urls", "5", "--allow-network", code=5 if stop else 0)
    assert result["ok"]
    receipt = result["meta"]["job"]
    assert receipt["state"] == ("cancelled" if stop else "succeeded")
    assert (
        receipt["cancel_requested_at"] is not None
        if stop
        else receipt["cancel_requested_at"] is None
    )
    assert receipt["result_run_id"] == result["meta"]["finding_run_id"]
    assert receipt["progress"]["phase"] == "persisting"
    assert receipt["progress"]["http_requests"] == result["data"]["summary"]["request_count"] == 3
    assert receipt["progress"]["observed_pages"] == result["data"]["summary"]["urls"]
    assert cli(cfg, "status", jid)["data"]["job"] == receipt
    assert calls == ["/robots.txt", "/sitemap.xml", "/"]
    with Store(db) as store:
        row = store.conn.execute("SELECT status,stats_json FROM runs").fetchone()
        assert row is not None
        if stop:
            assert row[0] == "partial" and json.loads(row[1])["cancelled"]


def test_forged_request_does_not_claim(tmp_path):
    cfg, db = workspace(tmp_path)
    config = load_config(cfg)
    request = crawl_request(config, BASE, 3)
    with Store(db) as store:
        job, _ = JobLedger(store.conn).enqueue(request.digest)
    with pytest.raises(SeoError, match="identity"):
        run_crawl_job(config, job["id"], replace(request, max_urls=4))
    with Store(db) as store:
        assert JobLedger(store.conn).status(job["id"])["state"] == "queued"


def test_unexpected_executor_exception_holds_claim(tmp_path, monkeypatch):
    cfg, db = workspace(tmp_path)
    config = load_config(cfg)
    request = crawl_request(config, BASE, 3)
    with Store(db) as store:
        job, _ = JobLedger(store.conn).enqueue(request.digest)

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic worker loss")

    monkeypatch.setattr("lv24_seo.job_executor.SeoService.crawl_and_store", broken)
    with pytest.raises(RuntimeError, match="synthetic"):
        run_crawl_job(config, job["id"], request)
    with Store(db) as store:
        held, created = JobLedger(store.conn).enqueue(request.digest)
        assert not created and held["state"] == "running"


def test_jobs_refuse_future_schema_and_robots_bypass(tmp_path):
    cfg, db = workspace(tmp_path)
    cfg.write_text(cfg.read_text() + "[crawl]\nrespect_robots = false\n", encoding="utf-8")
    assert not cli(cfg, "start", code=2)["ok"]
    with Store(db) as store:
        job, _ = JobLedger(store.conn).enqueue("a" * 64)
        store.conn.execute("INSERT INTO schema_migrations VALUES (999,'future','future')")
        store.conn.commit()
    before = db.read_bytes()
    assert not cli(cfg, "status", str(job["id"]), code=2)["ok"]
    assert db.read_bytes() == before


def test_list_cursor_is_read_only_and_bounded(tmp_path):
    cfg, db = workspace(tmp_path)
    ids = [cli(cfg, "start", "--max-urls", str(n))["data"]["job"]["id"] for n in (1, 2, 3)]
    before = db.read_bytes()
    first = cli(cfg, "list", "--limit", "2")
    assert first["meta"]["total"] == 3 and first["meta"]["truncated"]
    assert [j["id"] for j in first["data"]["jobs"]] == ids[1:][::-1]
    second = cli(cfg, "list", "--limit", "2", "--before-id", str(first["data"]["next_before_id"]))
    assert not second["meta"]["truncated"] and [j["id"] for j in second["data"]["jobs"]] == ids[:1]
    assert db.read_bytes() == before
