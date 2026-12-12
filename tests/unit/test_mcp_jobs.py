"""Actual MCP SDK and managed crawler lifecycle with synthetic transport."""

from __future__ import annotations

import asyncio
import json
import time
from threading import Event

import httpx
import pytest

from lv24_seo.composition import Workspace
from lv24_seo.core.config import ProjectConfig, SeoConfig, StorageConfig
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.job_control import job_status
from lv24_seo.mcp.server import close_workspaces, create_server
from lv24_seo.services import SeoService
from lv24_seo.store import Store


def call(server, name, **args):
    result = asyncio.run(server.call_tool(name, args))
    return json.loads(result.content[0].text)


@pytest.fixture
def managed(tmp_path, monkeypatch):
    close_workspaces()
    cfg = SeoConfig(
        project=ProjectConfig(base_url="https://example.com/"),
        storage=StorageConfig(data_dir=tmp_path),
    )
    db = tmp_path / "seo.sqlite3"
    store = Store(db)
    workspace = Workspace(cfg, SeoService(cfg, store=store), store)
    monkeypatch.setattr("lv24_seo.composition.open_workspace", lambda: workspace)
    server = create_server()
    try:
        yield server, cfg, db
    finally:
        close_workspaces()


def test_control_plane_guard_and_pagination(managed, monkeypatch):
    server, cfg, db = managed

    def forbidden(**kwargs):
        pytest.fail("unexpected network acquisition")

    monkeypatch.setattr("lv24_seo.services.Fetcher", forbidden)
    assert call(server, "seo_job_start")["error"]["code"] == "WRITE_DISABLED"
    a = call(server, "seo_job_start", max_urls=5, allow_local_write=True)["data"]
    b = call(server, "seo_job_start", max_urls=5, allow_local_write=True)["data"]
    assert a["created"] and not b["created"] and not a["network_started"]
    jid = a["job"]["id"]
    assert call(server, "seo_job_run", job_id=jid)["error"]["code"] == "WRITE_DISABLED"
    bad = call(server, "seo_job_run", job_id=jid, max_urls=6, allow_network=True)
    assert bad["error"]["code"] == "INVALID_INPUT"
    before = db.read_bytes()
    assert call(server, "seo_job_status", job_id=jid)["data"]["job"] == a["job"]
    assert call(server, "seo_job_list")["data"]["jobs"] == [a["job"]]
    assert db.read_bytes() == before
    assert call(server, "seo_job_cancel", job_id=jid)["error"]["code"] == "WRITE_DISABLED"
    assert (
        call(server, "seo_job_cancel", job_id=jid, allow_local_write=True)["data"]["job"]["state"]
        == "cancelled"
    )
    assert job_status(cfg, jid)["state"] == "cancelled"


@pytest.mark.parametrize("shutdown", [False, True])
def test_mcp_worker_busy_cancel_and_shutdown(managed, monkeypatch, shutdown):
    server, cfg, db = managed
    entered, release = Event(), Event()
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(404, text="missing")
        if req.url.path == "/":
            entered.set()
            assert release.wait(10)
            time.sleep(0.3)
            return httpx.Response(
                200, headers={"Content-Type": "text/html"}, text="<html><title>Home</title></html>"
            )
        pytest.fail("unexpected acquisition")

    def fetcher(**kwargs):
        return Fetcher(transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"])

    monkeypatch.setattr("lv24_seo.services.Fetcher", fetcher)
    first = call(server, "seo_job_start", max_urls=5, allow_local_write=True)["data"]["job"]
    other = call(server, "seo_job_start", max_urls=6, allow_local_write=True)["data"]["job"]
    jid = first["id"]
    try:
        launched = call(server, "seo_job_run", job_id=jid, max_urls=5, allow_network=True)
        assert launched["data"]["accepted"] and not launched["data"]["completion_confirmed"]
        assert entered.wait(10)
        active = call(server, "seo_job_status", job_id=jid)["data"]["job"]
        assert active["state"] == "running" and active["progress"]["phase"] == "acquiring"
        busy = call(server, "seo_job_run", job_id=other["id"], max_urls=6, allow_network=True)
        assert busy["error"]["code"] == "UPSTREAM_UNAVAILABLE"
        if shutdown:
            # release the bounded synthetic transport while close joins the worker.
            release.set()
            close_workspaces()
        else:
            receipt = call(server, "seo_job_cancel", job_id=jid, allow_local_write=True)["data"][
                "job"
            ]
            assert receipt["state"] == "cancel_requested"
            release.set()
            deadline = time.monotonic() + 10
            while job_status(cfg, jid)["state"] not in ("cancelled", "failed", "succeeded"):
                assert time.monotonic() < deadline
                time.sleep(0.05)
        final = job_status(cfg, jid)
        assert final["state"] == "cancelled"
        assert final["progress"]["phase"] == "persisting"
        assert final["progress"]["http_requests"] == 3
        assert job_status(cfg, other["id"])["state"] == "queued"
        assert calls == ["/robots.txt", "/sitemap.xml", "/"]
        with Store(db) as store:
            row = store.conn.execute("SELECT id,status FROM runs").fetchone()
            assert row["status"] == "partial"
            assert job_status(cfg, jid)["result_run_id"] == row["id"]
    finally:
        release.set()


def test_no_runner_for_embedded_service():
    server = create_server(SeoService(SeoConfig()))
    assert call(server, "seo_job_list")["error"]["code"] == "UPSTREAM_UNAVAILABLE"


def test_guarded_recovery_via_mcp(managed, monkeypatch):
    from lv24_seo.store.job_ledger import JobLedger
    from lv24_seo.store.worker_guard import new_worker_guard

    server, _cfg, db = managed

    def forbidden(**kwargs):
        pytest.fail("unexpected network")

    monkeypatch.setattr("lv24_seo.services.Fetcher", forbidden)
    job = call(server, "seo_job_start", allow_local_write=True)["data"]["job"]
    jid, digest = job["id"], job["request_sha256"]
    args = {"job_id": jid, "request_sha256": digest}
    with new_worker_guard(db, jid) as guard, Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        claim = ledger.claim(jid, lease_seconds=1, guard=guard)
        with store.atomic():
            run = store.record_run("crawl", "synthetic", "partial")
            ledger.attach_run_in_transaction(claim, run)
        before = db.read_bytes()
        inspect = call(server, "seo_job_recover_inspect", job_id=jid)
        assert inspect["data"]["disposition"] == "expired_with_committed_run"
        assert not inspect["data"]["replay_authorized"]
        assert db.read_bytes() == before
        assert call(server, "seo_job_recover_failed", **args)["error"]["code"] == "WRITE_DISABLED"
        assert (
            call(server, "seo_job_recover_failed", **args, allow_local_write=True)["error"]["code"]
            == "WRITE_DISABLED"
        )
        blocked = call(
            server,
            "seo_job_recover_failed",
            **args,
            allow_local_write=True,
            confirm_local_interrupted=True,
        )
        assert blocked["error"]["code"] == "INVALID_INPUT"
        assert ledger.status(jid)["state"] == "running"
    done = call(
        server,
        "seo_job_recover_failed",
        **args,
        allow_local_write=True,
        confirm_local_interrupted=True,
    )["data"]
    assert done["job"]["state"] == "failed" and done["job"]["result_run_id"] == run
    assert not done["replay_started"]
    inspected = call(server, "seo_job_recover_inspect", job_id=jid)["data"]
    assert inspected["reconciliation"]["evidence"] == "local_lifetime_guard"
    assert not inspected["replay_authorized"]
