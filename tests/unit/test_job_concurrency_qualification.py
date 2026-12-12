"""Bounded managed-job concurrency and actual executor crash qualification."""

import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from lv24_seo.core.config import load_config
from lv24_seo.core.errors import SeoError
from lv24_seo.job_executor import crawl_request
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobLedger
from lv24_seo.store.worker_guard import new_worker_guard


def test_repeated_contention_keeps_one_owner_and_one_terminal_per_identity(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db):
        pass
    workers, rounds = 12, 8
    barrier = Barrier(workers)

    def compete():
        result = []
        with Store(db) as store:
            ledger = JobLedger(store.conn)
            for step in range(rounds):
                digest = hashlib.sha256(str(step).encode()).hexdigest()
                barrier.wait(timeout=30)
                job, created = ledger.enqueue(digest)
                barrier.wait(timeout=30)
                claim = None
                with new_worker_guard(db, job["id"]) as guard:
                    try:
                        claim = ledger.claim(job["id"], guard=guard)
                    except SeoError as exc:
                        assert "not queued" in str(exc)
                    barrier.wait(timeout=30)
                    if claim is not None:
                        ledger.record_progress(claim, "acquiring", 1, 3)
                        ledger.finish(claim, outcome="succeeded")
                    barrier.wait(timeout=30)
                    assert ledger.status(job["id"])["state"] == "succeeded"
                result.append((job["id"], created, claim is not None))
        return result

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(lambda _: compete(), range(workers)))
    for step in range(rounds):
        group = [worker[step] for worker in outcomes]
        assert len({r[0] for r in group}) == 1
        assert sum(r[1] for r in group) == sum(r[2] for r in group) == 1
    with Store(db) as store:
        assert store.conn.execute("SELECT count(*) FROM execution_jobs").fetchone()[0] == rounds
        assert (
            store.conn.execute("SELECT count(*) FROM execution_job_guards").fetchone()[0] == rounds
        )
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert store.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_actual_executor_process_loss_after_commit_retains_run(tmp_path):
    db = tmp_path / "seo.sqlite3"
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[storage]\ndata_dir="."\n[project]\nbase_url="https://example.com/"\n',
        encoding="utf-8",
    )
    config = load_config(cfg)
    request = crawl_request(config, "https://example.com/", 5)
    with Store(db) as store:
        job, _ = JobLedger(store.conn).enqueue(request.digest)
    script = """
import os, sys
from pathlib import Path
from unittest.mock import patch
import httpx
from lv24_seo.core.config import load_config
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.job_executor import crawl_request,run_crawl_job
from lv24_seo.store.job_ledger import JobLedger
def handler(req):
    if req.url.path=="/robots.txt":
        return httpx.Response(200,text="User-agent: *\\nDisallow:\\n")
    if req.url.path=="/sitemap.xml":
        return httpx.Response(404,text="missing")
    assert req.url.path=="/"
    return httpx.Response(200,headers={"Content-Type":"text/html"},
                          text="<html><title>Home</title></html>")
cfg=load_config(Path(sys.argv[1]))
with patch("lv24_seo.services.Fetcher",lambda **kw:Fetcher(
    transport=httpx.MockTransport(handler),resolver=lambda _:["93.184.215.14"])):
    with patch.object(JobLedger,"finish",lambda *a,**kw:os._exit(73)):
        run_crawl_job(cfg,int(sys.argv[2]),crawl_request(cfg,"https://example.com/",5))
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, str(cfg), str(job["id"])],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 73, proc.stderr
    with Store(db) as store:
        ledger = JobLedger(store.conn)
        held = ledger.status(job["id"])
        assert held["state"] == "running"
        assert held["progress"]["http_requests"] == 3
        run = store.conn.execute("SELECT id,stats_json FROM runs").fetchone()
        assert held["result_run_id"] == run["id"]
        assert json.loads(run["stats_json"])["finding_observations"]
        assert not ledger.enqueue(request.digest)[1]
        # Advance only the injected clock, not the stored lease or production time.
        later = JobLedger(store.conn, clock=lambda: held["lease_until"] + 1)
        receipt = later.reconcile_failed(job["id"], request.digest)
        assert receipt["job"]["state"] == "failed"
        assert receipt["job"]["result_run_id"] == run["id"]
        assert not receipt["replay_started"]
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert (
            later.inspect_recovery(job["id"])["reconciliation"]["evidence"]
            == "local_lifetime_guard"
        )
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
