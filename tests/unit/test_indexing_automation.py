"""Offline tests for the quota-aware indexing engine (no provider writes)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lv24_seo import indexing as indexing_module
from lv24_seo.core.config import (
    BingConfig,
    GscConfig,
    IndexingConfig,
    ProjectConfig,
    ProvidersConfig,
    SeoConfig,
    YandexWebmasterConfig,
)
from lv24_seo.core.errors import WRITE_DISABLED, SeoError
from lv24_seo.core.timeutil import utc_now
from lv24_seo.indexing import (
    BING_NO_PER_URL_INDEX_STATUS,
    GSC_INDEXED_COUNT_DEPRECATED,
    INDEXNOW_NO_STATUS_API,
    NO_PER_URL_INDEX_COUNT,
    SITE_SCAN_NO_API,
    WRITE_SECRET_MISSING,
    YANDEX_NO_PER_URL_INDEX_STATUS,
    IndexingEngine,
    IndexingTarget,
    Queue,
    QueueItem,
    build_queue,
    gsc_index_status,
    plan_provider,
)
from lv24_seo.providers.base import ProviderResult
from lv24_seo.store import Store

SITE = "https://example.com"
HOST_ID = "https:example.com:443"
PROPERTY = "sc-domain:example.com"
URL_A = "https://example.com/a"
URL_B = "https://example.com/b"
URL_C = "https://example.com/c"
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)


def _result(source: str, rows: list[dict[str, Any]], **kwargs: Any) -> ProviderResult:
    return ProviderResult(
        source=source,
        property_id=kwargs.pop("property_id", SITE),
        fetched_at=utc_now(),
        data_age_days=0,
        rows=rows,
        **kwargs,
    )


class FakeBing:
    def __init__(
        self,
        *,
        daily: int = 10,
        monthly: int = 100,
        crawled: dict[str, str | None] | None = None,
        fail: bool = False,
    ) -> None:
        self.daily = daily
        self.monthly = monthly
        self.crawled = crawled or {}
        self.fail = fail
        self.submit_calls: list[list[str]] = []
        self.url_info_calls: list[str] = []

    def submission_quota(self) -> ProviderResult:
        return _result(
            "bing",
            [{"daily_remaining": self.daily, "monthly_remaining": self.monthly, "raw": {}}],
            limitations=(
                "quota_monthly_can_bind_first",
                "quota_monthly_reset_undocumented",
            ),
        )

    def url_info(self, url: str) -> ProviderResult:
        self.url_info_calls.append(url)
        return _result(
            "bing",
            [
                {
                    "url": url,
                    "http_status": 200,
                    "last_crawled_date": self.crawled.get(url),
                    "discovery_date": None,
                }
            ],
        )

    def submit_url_batches(self, urls: list[str], *, batch_size: int = 500) -> ProviderResult:
        self.submit_calls.append(list(urls))
        if self.fail:
            raise SeoError(code="UPSTREAM_UNAVAILABLE", message="bing is down")
        return _result(
            "bing",
            [
                {
                    "accepted": len(urls),
                    "submitted": len(urls),
                    "batches": 1,
                    "batch_size": batch_size,
                    "duplicates_removed": 0,
                }
            ],
            limitations=("submit_idempotency_undocumented",),
        )


class FakeGsc:
    def __init__(self, verdicts: dict[str, str] | None = None, indexed_total: int = 0) -> None:
        self.verdicts = verdicts or {}
        self.indexed_total = indexed_total
        self.inspect_calls: list[str] = []

    def inspect_url(self, url: str, *, language_code: str = "en-US") -> ProviderResult:
        self.inspect_calls.append(url)
        verdict = self.verdicts.get(url, "PASS")
        coverage = {
            "PASS": "Submitted and indexed",
            "NEUTRAL": "Crawled - currently not indexed",
            "FAIL": "Excluded",
        }.get(verdict, "Unknown")
        return _result(
            "gsc",
            [
                {
                    "url": url,
                    "verdict": verdict,
                    "coverage_state": coverage,
                    "indexing_state": "INDEXING_ALLOWED",
                    "last_crawl_time": "2026-11-15T00:00:00+00:00",
                }
            ],
            limitations=("one_url_per_call",),
        )

    def list_sitemaps(self) -> ProviderResult:
        return _result(
            "gsc",
            [
                {
                    "path": "https://example.com/sitemap.xml",
                    "contents": [
                        {"type": "web", "submitted": 10, "indexed": self.indexed_total},
                    ],
                }
            ],
            limitations=("sitemap_indexed_count_deprecated",),
        )


class FakeYandex:
    def __init__(self, *, remainder: int = 10, fail_urls: set[str] | None = None) -> None:
        self.remainder = remainder
        self.fail_urls = fail_urls or set()
        self.enqueue_calls: list[str] = []

    def recrawl_quota(self, host_id: str) -> ProviderResult:
        return _result(
            "yandex_webmaster",
            [{"daily_quota": 10, "quota_remainder": self.remainder, "raw": {}}],
            property_id=host_id,
        )

    def recrawl_enqueue(self, host_id: str, url: str) -> ProviderResult:
        self.enqueue_calls.append(url)
        if url in self.fail_urls:
            raise SeoError(code="UPSTREAM_UNAVAILABLE", message="temporary failure")
        return _result(
            "yandex_webmaster",
            [{"url": url, "status": "queued", "task_id": "task-1"}],
            property_id=host_id,
            limitations=("one_url_per_call",),
        )


def _config(**indexing: Any) -> SeoConfig:
    values: dict[str, Any] = {"enabled": True}
    values.update(indexing)
    return SeoConfig(
        project=ProjectConfig(name="Example", base_url=SITE),
        providers=ProvidersConfig(
            gsc=GscConfig(property=PROPERTY),
            yandex_webmaster=YandexWebmasterConfig(host_id=HOST_ID),
            bing=BingConfig(
                site=SITE,
                indexnow_key="abc12345",
                indexnow_key_location="https://example.com/abc12345.txt",
            ),
        ),
        indexing=IndexingConfig(**values),
    )


def _targets() -> list[IndexingTarget]:
    return [
        IndexingTarget("bing", SITE, "bing"),
        IndexingTarget("yandex", HOST_ID, "yandex_webmaster"),
        IndexingTarget("gsc", PROPERTY, "gsc"),
        IndexingTarget("indexnow", "example.com"),
    ]


def _engine(
    store: Store,
    clients: dict[str, object],
    *,
    config: SeoConfig | None = None,
    allow_write: bool = True,
    force: bool = False,
    max_submit: int | None = None,
    max_inspect: int | None = None,
    secret: str = "unit-test-write-secret",
) -> IndexingEngine:
    def client_for(name: str) -> object:
        if name in clients:
            return clients[name]
        return clients["yandex" if name == "yandex_webmaster" else name]

    return IndexingEngine(
        config=config or _config(),
        store=store,
        targets=_targets(),
        client_for=client_for,
        allow_write=allow_write,
        force=force,
        max_submit=max_submit,
        max_inspect=max_inspect,
        write_secret=secret,
    )


def _queue(*urls: str, lastmod: datetime | None = None) -> Queue:
    return Queue(
        items=[QueueItem(url, lastmod) for url in urls],
        total=len(urls),
    )


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    instance = Store(tmp_path / "seo.db")
    try:
        yield instance
    finally:
        instance.close()


def test_build_queue_reads_sitemap_lastmod_and_filters_off_host() -> None:
    body = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://example.com/a</loc><lastmod>2026-11-10</lastmod></url>"
        b"<url><loc>https://example.com/b</loc></url>"
        b"<url><loc>https://other.example/c</loc></url>"
        b"</urlset>"
    )

    from lv24_seo.crawl.models import FetchResult

    def fetch(url: str) -> FetchResult:
        return FetchResult(url=url, status=200, final_url=url, body=body)

    queue = build_queue(_config(), fetch=fetch)

    assert [item.url for item in queue.items] == [URL_A, URL_B]
    assert queue.items[0].lastmod == datetime(2026, 11, 10, tzinfo=UTC)
    assert queue.off_host == 0
    assert "sitemap_errors" in queue.limitations
    assert queue.sitemap_url == "https://example.com/sitemap.xml"


def test_plan_priority_is_never_submitted_then_lastmod_then_stale_check() -> None:
    states = {
        URL_A: {},
        URL_B: {
            "last_submitted_at": "2026-11-01T00:00:00+00:00",
            "last_checked_at": "2026-11-16T00:00:00+00:00",
        },
        URL_C: {
            "last_submitted_at": "2026-11-01T00:00:00+00:00",
            "last_checked_at": "2026-10-01T00:00:00+00:00",
        },
    }
    queue = [
        QueueItem(URL_B),
        QueueItem(URL_C),
        QueueItem(URL_A),
        QueueItem("https://example.com/d", datetime(2026, 11, 5, tzinfo=UTC)),
    ]
    plan = plan_provider(
        "bing",
        SITE,
        queue,
        states,
        config=_config().indexing,
        now=NOW,
        force=False,
        quota_before=None,
        quota_remaining=2,
        max_submit=10,
    )

    # A is never submitted; D has a lastmod newer than its submission; C is stale-check;
    # B was checked recently and is not due. C and B are skipped as submissions; B is also
    # skipped as a check.
    assert plan.submit == [URL_A, "https://example.com/d"]
    assert plan.skipped == 2
    assert plan.not_attempted == 0


def test_gsc_index_status_mapping_is_explicit() -> None:
    assert gsc_index_status("PASS", "Submitted and indexed") == "indexed"
    assert gsc_index_status(None, "Submitted and indexed") == "indexed"
    assert gsc_index_status("NEUTRAL", "Crawled - currently not indexed") == "not_indexed"
    assert gsc_index_status("FAIL", "Excluded") == "not_indexed"
    assert gsc_index_status("VERDICT_UNSPECIFIED", "Unknown") == "unknown"


def test_bing_checks_submitted_url_then_submits_with_quota_cap(store: Store) -> None:
    bing = FakeBing(daily=10, crawled={URL_B: "2026-11-15T00:00:00+00:00"})
    store.upsert_indexing_state(
        "bing",
        SITE,
        URL_B,
        last_submitted_at="2026-11-01T00:00:00+00:00",
        submit_status="accepted",
    )
    engine = _engine(store, {"bing": bing}, max_submit=1)

    result = engine.run(_queue(URL_A, URL_B), provider="bing")

    assert bing.url_info_calls == [URL_B]
    assert bing.submit_calls == [[URL_A]]
    outcome = result["providers"]["bing"]
    assert outcome["submitted"] == 1
    assert outcome["checked"] == 1
    assert outcome["status"] == "applied"
    assert store.get_indexing_state("bing", SITE, URL_A)["submit_status"] == "accepted"
    assert store.get_indexing_state("bing", SITE, URL_B)["index_status"] == "crawled"


def test_bing_unknown_crawl_stays_unknown_and_no_per_url_count(store: Store) -> None:
    bing = FakeBing(crawled={})
    store.upsert_indexing_state("bing", SITE, URL_A, last_submitted_at="2026-11-01T00:00:00+00:00")
    engine = _engine(store, {"bing": bing}, allow_write=False)

    engine.run(_queue(URL_A), provider="bing")
    status = engine.status(provider="bing", live=True)

    assert store.get_indexing_state("bing", SITE, URL_A)["index_status"] == "unknown"
    entry = status["providers"]["bing"]
    assert entry["indexed_total"] is None
    assert NO_PER_URL_INDEX_COUNT in entry["limitations"]
    assert SITE_SCAN_NO_API in entry["limitations"]
    assert BING_NO_PER_URL_INDEX_STATUS in entry["limitations"]
    assert entry["quota"]["reset"] is None
    assert "bing_quota_reset_undocumented" in status["limitations"]


def test_gsc_checks_and_deprecated_sitemap_aggregate(store: Store) -> None:
    gsc = FakeGsc(verdicts={URL_A: "PASS", URL_B: "NEUTRAL", URL_C: "FAIL"}, indexed_total=12)
    engine = _engine(store, {"gsc": gsc}, allow_write=False, max_inspect=3)

    engine.run(_queue(URL_A, URL_B, URL_C), provider="gsc")
    status = engine.status(provider="gsc", live=True)

    assert gsc.inspect_calls == [URL_A, URL_B, URL_C]
    assert store.get_indexing_state("gsc", PROPERTY, URL_A)["index_status"] == "indexed"
    assert store.get_indexing_state("gsc", PROPERTY, URL_B)["index_status"] == "not_indexed"
    assert store.get_indexing_state("gsc", PROPERTY, URL_C)["index_status"] == "not_indexed"
    entry = status["providers"]["gsc"]
    assert entry["inspected"] == 3
    assert entry["indexed"] == 1
    assert entry["not_indexed"] == 2
    assert entry["indexed_total"] == 12
    assert entry["indexed_total_source"] == "gsc_sitemaps_contents"
    assert GSC_INDEXED_COUNT_DEPRECATED in status["limitations"]


def test_status_reports_write_secret_presence_without_the_value(store: Store) -> None:
    engine = _engine(store, {"bing": FakeBing()}, allow_write=False, secret="")
    status = engine.status(provider="bing", live=False)

    assert status["write_secret_present"] is False
    assert WRITE_SECRET_MISSING in status["limitations"]
    assert "unit-test-write-secret" not in str(status)


def test_empty_bing_quota_is_quota_exhausted_not_success(store: Store) -> None:
    bing = FakeBing(daily=0, monthly=100)
    engine = _engine(store, {"bing": bing})

    result = engine.run(_queue(URL_A, URL_B), provider="bing")

    outcome = result["providers"]["bing"]
    assert bing.submit_calls == []
    assert outcome["submitted"] == 0
    assert outcome["planned"] == 0
    assert outcome["not_attempted"] == 2
    assert outcome["status"] == "quota_exhausted"
    assert "quota_exhausted" in outcome["limitations"]


def test_yandex_stops_after_first_ambiguous_failure(store: Store) -> None:
    yandex = FakeYandex(remainder=10, fail_urls={URL_A})
    engine = _engine(store, {"yandex": yandex})
    outcome = engine.run(_queue(URL_A, URL_B), provider="yandex")["providers"]["yandex"]
    assert yandex.enqueue_calls == [URL_A]
    assert outcome["submitted"] == 0
    assert outcome["errors"] == 1
    assert outcome["not_attempted"] == 1
    assert outcome["status"] == "error"
    assert store.get_indexing_state("yandex", HOST_ID, URL_A)["submit_status"] == "error"
    assert store.get_indexing_state("yandex", HOST_ID, URL_B)["submit_status"] != "accepted"
    attempt = store.list_indexing_attempts()[0]["id"]
    assert [row["status"] for row in store.list_indexing_attempt_items(attempt)] == [
        "unknown_outcome",
        "planned",
    ]
    assert YANDEX_NO_PER_URL_INDEX_STATUS in outcome["limitations"]
    assert NO_PER_URL_INDEX_COUNT in outcome["limitations"]


def test_idempotency_skips_submitted_url_and_force_resubmits(store: Store) -> None:
    store.upsert_indexing_state(
        "bing",
        SITE,
        URL_A,
        last_submitted_at="2026-11-10T00:00:00+00:00",
        submit_status="accepted",
    )
    bing = FakeBing()
    engine = _engine(store, {"bing": bing}, force=False)

    first = engine.run(_queue(URL_A), provider="bing")
    assert first["providers"]["bing"]["skipped"] == 1
    assert bing.submit_calls == []

    forced = _engine(store, {"bing": bing}, force=True)
    second = forced.run(_queue(URL_A), provider="bing")
    assert second["providers"]["bing"]["submitted"] == 1
    assert bing.submit_calls == [[URL_A]]


def test_yandex_quota_remainder_caps_submissions(store: Store) -> None:
    yandex = FakeYandex(remainder=1)
    engine = _engine(store, {"yandex": yandex}, max_submit=10)

    result = engine.run(_queue(URL_A, URL_B), provider="yandex")

    outcome = result["providers"]["yandex"]
    assert yandex.enqueue_calls == [URL_A]
    assert outcome["submitted"] == 1
    assert outcome["not_attempted"] == 1


def test_bing_monthly_quota_can_bind_before_daily(store: Store) -> None:
    bing = FakeBing(daily=100, monthly=1)
    engine = _engine(store, {"bing": bing}, max_submit=10)

    result = engine.run(_queue(URL_A, URL_B), provider="bing")

    assert bing.submit_calls == [[URL_A]]
    assert result["providers"]["bing"]["submitted"] == 1
    assert result["providers"]["bing"]["not_attempted"] == 1


def test_gsc_local_inspection_cap(store: Store) -> None:
    gsc = FakeGsc(verdicts={URL_A: "PASS", URL_B: "PASS"})
    config = _config(gsc_inspect_daily_limit=1)
    engine = _engine(store, {"gsc": gsc}, config=config, allow_write=False, max_inspect=10)

    result = engine.run(_queue(URL_A, URL_B), provider="gsc")

    assert gsc.inspect_calls == [URL_A]
    outcome = result["providers"]["gsc"]
    assert outcome["checked"] == 1
    assert outcome["not_attempted"] == 1
    assert store.get_quota_usage("gsc", PROPERTY, utc_now().date(), "inspect") == 1


def test_indexnow_local_daily_cap_and_no_status_api(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_indexnow(**kwargs: Any) -> ProviderResult:
        calls.append(list(kwargs["urls"]))
        return _result("indexnow", [{"submitted": len(kwargs["urls"]), "status": "accepted"}])

    monkeypatch.setattr(indexing_module, "indexnow_submit", fake_indexnow)
    config = _config(indexnow_daily_limit=1)
    engine = _engine(store, {}, config=config)

    result = engine.run(_queue(URL_A, URL_B), provider="indexnow")

    outcome = result["providers"]["indexnow"]
    assert calls == [[URL_A]]
    assert outcome["submitted"] == 1
    assert outcome["not_attempted"] == 1
    assert INDEXNOW_NO_STATUS_API in outcome["limitations"]
    assert NO_PER_URL_INDEX_COUNT in outcome["limitations"]
    assert store.get_quota_usage("indexnow", "example.com", utc_now().date(), "submit") == 1


def test_run_records_one_history_row_per_provider(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        indexing_module,
        "indexnow_submit",
        lambda **kwargs: _result(
            "indexnow", [{"submitted": len(kwargs["urls"]), "status": "accepted"}]
        ),
    )
    engine = _engine(
        store,
        {"bing": FakeBing(), "yandex": FakeYandex(), "gsc": FakeGsc()},
        max_submit=1,
        max_inspect=1,
    )

    engine.run(_queue(URL_A), provider="all")

    runs = store.list_indexing_runs(limit=10)
    assert {run["provider"] for run in runs} == {"bing", "yandex", "gsc", "indexnow"}
    assert all(run["finished_at"] for run in runs)


def test_replan_hash_change_stops_the_write(store: Store) -> None:
    class ShrinkingBing(FakeBing):
        def __init__(self) -> None:
            super().__init__(daily=10)
            self.quota_calls = 0

        def submission_quota(self) -> ProviderResult:
            self.quota_calls += 1
            self.daily = 10 if self.quota_calls == 1 else 0
            return super().submission_quota()

    bing = ShrinkingBing()
    engine = _engine(store, {"bing": bing})

    result = engine.run(_queue(URL_A), provider="bing")

    outcome = result["providers"]["bing"]
    assert bing.submit_calls == []
    assert outcome["submitted"] == 0
    assert outcome["status"] == "error"
    assert "CONFIRM_REQUIRED" in outcome["limitations"]
    assert store.get_indexing_state("bing", SITE, URL_A)["submit_status"] == "error"


def test_missing_write_secret_refuses_apply(store: Store) -> None:
    engine = _engine(store, {"bing": FakeBing()}, secret="")

    with pytest.raises(SeoError) as excinfo:
        engine.run(_queue(URL_A), provider="bing")

    assert excinfo.value.code == WRITE_DISABLED


class _ClosableFakeYandex(FakeYandex):
    """Raises like httpx after ``close``; reproduces the cached-client bug."""

    def __init__(self, *, remainder: int = 10) -> None:
        super().__init__(remainder=remainder)
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def recrawl_quota(self, host_id: str) -> ProviderResult:
        if self.closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        return super().recrawl_quota(host_id)


def test_service_cached_client_is_not_closed_between_indexing_phases(store: Store) -> None:
    from lv24_seo.services import SeoService

    fake = _ClosableFakeYandex(remainder=7)
    service = SeoService(_config(), store=store, clients={"yandex_webmaster": fake})
    engine = service._indexing_engine(warnings=[])
    target = engine._select_targets("yandex")[0]

    first = engine._quota_before(target)
    second = engine._quota_before(target)

    assert first[1] == 7
    assert second[1] == 7
    assert fake.closed is False


def test_same_day_changed_batch_refuses_conflicting_key(store: Store) -> None:
    bing = FakeBing()
    engine = _engine(store, {"bing": bing})
    assert engine.run(_queue(URL_A), provider="bing")["providers"]["bing"]["submitted"] == 1
    changed = engine.run(_queue(URL_B), provider="bing")["providers"]["bing"]
    assert changed["submitted"] == 0
    assert changed["errors"] == 1
    assert "INVALID_INPUT" in changed["limitations"]
    assert bing.submit_calls == [[URL_A]]


def test_force_does_not_bypass_uncertain_batch(store: Store) -> None:
    bing = FakeBing(fail=True)
    engine = _engine(store, {"bing": bing})
    assert engine.run(_queue(URL_A), provider="bing")["providers"]["bing"]["errors"] == 1
    bing.fail = False
    forced = _engine(store, {"bing": bing}, force=True)
    outcome = forced.run(_queue(URL_B), provider="bing")["providers"]["bing"]
    assert outcome["submitted"] == 0
    assert "WRITE_OUTCOME_UNKNOWN" in outcome["limitations"]
    assert bing.submit_calls == [[URL_A]]


def test_yandex_partial_batch_retains_ambiguity(store: Store) -> None:
    yandex = FakeYandex(fail_urls={URL_B})
    outcome = _engine(store, {"yandex": yandex}).run(
        _queue(URL_A, URL_B, URL_C), provider="yandex"
    )["providers"]["yandex"]
    assert outcome["submitted"] == 1
    assert outcome["not_attempted"] == 1
    attempt = store.list_indexing_attempts()[0]["id"]
    assert [row["status"] for row in store.list_indexing_attempt_items(attempt)] == [
        "accepted",
        "unknown_outcome",
        "planned",
    ]
    assert "WRITE_OUTCOME_UNKNOWN" in outcome["limitations"]
    assert store.get_indexing_state("yandex", HOST_ID, URL_A)["submit_status"] == "accepted"
    assert (
        store.conn.execute("SELECT status FROM sends WHERE channel='write'").fetchone()[0]
        == "unknown_outcome"
    )
    forced = _engine(store, {"yandex": yandex}, force=True)
    assert forced.run(_queue(URL_C), provider="yandex")["providers"]["yandex"]["submitted"] == 0
    assert yandex.enqueue_calls == [URL_A, URL_B]


def test_failed_gsc_inspection_consumes_local_budget(store: Store) -> None:
    class FailingGsc(FakeGsc):
        def inspect_url(self, url: str, *, language_code: str = "en-US") -> ProviderResult:
            self.inspect_calls.append(url)
            raise SeoError(code="UPSTREAM_UNAVAILABLE", message="response lost")

    gsc = FailingGsc()
    config = _config(gsc_inspect_daily_limit=1)
    engine = _engine(store, {"gsc": gsc}, config=config, allow_write=False)
    result = engine.run(_queue(URL_A), provider="gsc")
    assert result["providers"]["gsc"]["errors"] == 1
    assert store.get_quota_usage("gsc", PROPERTY, utc_now().date(), "inspect") == 1
    engine.run(_queue(URL_B), provider="gsc")
    assert gsc.inspect_calls == [URL_A]


def test_failed_indexnow_submission_consumes_local_budget(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_indexnow(**kwargs: Any) -> ProviderResult:
        calls.append(list(kwargs["urls"]))
        raise SeoError(code="UPSTREAM_UNAVAILABLE", message="response lost")

    monkeypatch.setattr(indexing_module, "indexnow_submit", fake_indexnow)
    config = _config(indexnow_daily_limit=1)
    engine = _engine(store, {}, config=config)
    outcome = engine.run(_queue(URL_A), provider="indexnow")["providers"]["indexnow"]
    assert outcome["errors"] == 1
    assert outcome["submitted"] == 0
    assert outcome["quota_after"]["used"] == 1
    assert outcome["quota_after"]["accounting"] == "reserved_logical_attempts"
    assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
    engine.run(_queue(URL_B), provider="indexnow")
    assert calls == [[URL_A]]


def test_yandex_quota_stop_records_attempted_url_and_planned_tail(store: Store) -> None:
    class QuotaStops(FakeYandex):
        def recrawl_enqueue(self, host_id: str, url: str) -> ProviderResult:
            if url == URL_B:
                self.enqueue_calls.append(url)
                raise SeoError(code="QUOTA_EXCEEDED", message="quota exhausted")
            return super().recrawl_enqueue(host_id, url)

    yandex = QuotaStops()
    outcome = _engine(store, {"yandex": yandex}).run(
        _queue(URL_A, URL_B, URL_C), provider="yandex"
    )["providers"]["yandex"]
    assert yandex.enqueue_calls == [URL_A, URL_B]
    assert outcome["submitted"] == 1
    assert outcome["errors"] == 1
    assert outcome["not_attempted"] == 1
    attempt = store.list_indexing_attempts()[0]["id"]
    assert [row["status"] for row in store.list_indexing_attempt_items(attempt)] == [
        "accepted",
        "unknown_outcome",
        "planned",
    ]
    assert store.list_provider_writes()[0]["status"] == "unknown_outcome"


def test_yandex_storage_failure_after_provider_success_retains_intent(store: Store) -> None:
    # The external callback succeeds but the projection write cannot commit. The item
    # receipt and projection must roll back together; an earlier receipt stays durable.
    store.conn.execute(
        """CREATE TRIGGER injected BEFORE UPDATE ON indexing_state
           WHEN NEW.url = 'https://example.com/b' AND NEW.submit_status = 'accepted'
           BEGIN SELECT RAISE(ABORT, 'injected'); END"""
    )
    store.conn.commit()
    yandex = FakeYandex()
    outcome = _engine(store, {"yandex": yandex}).run(
        _queue(URL_A, URL_B, URL_C), provider="yandex"
    )["providers"]["yandex"]
    assert yandex.enqueue_calls == [URL_A, URL_B]
    assert outcome["submitted"] == 1
    assert outcome["errors"] == 1
    assert outcome["not_attempted"] == 1
    assert outcome["detail"]["write_outcome"] == "unknown_outcome"
    attempt = store.list_indexing_attempts()[0]["id"]
    items = store.list_indexing_attempt_items(attempt)
    assert [row["status"] for row in items] == ["accepted", "dispatching", "planned"]
    assert items[0]["task_id"] == "task-1"
    assert items[1]["task_id"] is None
    assert store.get_indexing_state("yandex", HOST_ID, URL_A)["submit_status"] == "accepted"
    assert store.get_indexing_state("yandex", HOST_ID, URL_B)["submit_status"] != "accepted"
    assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
    forced = _engine(store, {"yandex": yandex}, force=True)
    blocked = forced.run(_queue(URL_C), provider="yandex")["providers"]["yandex"]
    assert "WRITE_OUTCOME_UNKNOWN" in blocked["limitations"]
    forced.run(_queue(URL_A, URL_C), provider="yandex")
    assert yandex.enqueue_calls == [URL_A, URL_B]
    assert store.get_indexing_state("yandex", HOST_ID, URL_A)["submit_status"] == "accepted"


def test_yandex_malformed_receipt_never_becomes_accepted(store: Store) -> None:
    class MissingReceipt(FakeYandex):
        def recrawl_enqueue(self, host_id: str, url: str) -> ProviderResult:
            self.enqueue_calls.append(url)
            return _result(
                "yandex_webmaster", [{"url": url, "status": "queued"}], property_id=host_id
            )

    fake = MissingReceipt()
    outcome = _engine(store, {"yandex": fake}).run(_queue(URL_A), provider="yandex")["providers"][
        "yandex"
    ]
    assert outcome["submitted"] == 0
    assert outcome["errors"] == 1
    attempt = store.list_indexing_attempts()[0]["id"]
    assert store.list_indexing_attempt_items(attempt)[0]["status"] == "unknown_outcome"
    assert store.list_provider_writes()[0]["status"] == "unknown_outcome"


def test_bing_second_chunk_failure_preserves_durable_prefix_and_tail(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(indexing_module, "BING_BATCH_LIMIT", 1)

    class SecondFails(FakeBing):
        def submit_url_batches(self, urls: list[str], *, batch_size: int = 500) -> ProviderResult:
            if urls == [URL_B]:
                self.submit_calls.append(list(urls))
                raise SeoError(code="UPSTREAM_UNAVAILABLE", message="response lost")
            return super().submit_url_batches(urls, batch_size=batch_size)

    bing = SecondFails()
    outcome = _engine(store, {"bing": bing}).run(_queue(URL_A, URL_B, URL_C), provider="bing")[
        "providers"
    ]["bing"]
    assert bing.submit_calls == [[URL_A], [URL_B]]
    assert outcome["submitted"] == 1
    assert outcome["errors"] == 1
    assert outcome["not_attempted"] == 1
    assert store.get_indexing_state("bing", SITE, URL_A)["submit_status"] == "accepted"
    attempt = store.list_indexing_attempts()[0]["id"]
    assert [row["status"] for row in store.list_indexing_attempt_items(attempt)] == [
        "accepted",
        "unknown_outcome",
        "planned",
    ]
    assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
    _engine(store, {"bing": bing}, force=True).run(_queue(URL_C), provider="bing")
    assert bing.submit_calls == [[URL_A], [URL_B]]


def test_indexnow_projection_failure_rolls_back_receipt(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_submit(**kwargs: Any) -> ProviderResult:
        calls.append(list(kwargs["urls"]))
        return _result("indexnow", [{"submitted": len(kwargs["urls"]), "status": "accepted"}])

    monkeypatch.setattr(indexing_module, "indexnow_submit", fake_submit)
    store.conn.execute(
        """CREATE TRIGGER injected BEFORE UPDATE ON indexing_state
           WHEN NEW.url = 'https://example.com/b' AND NEW.submit_status = 'accepted'
           BEGIN SELECT RAISE(ABORT, 'injected'); END"""
    )
    store.conn.commit()
    outcome = _engine(store, {}).run(_queue(URL_A, URL_B), provider="indexnow")["providers"][
        "indexnow"
    ]
    assert calls == [[URL_A, URL_B]]
    assert outcome["submitted"] == 0
    attempt = store.list_indexing_attempts()[0]["id"]
    assert [row["status"] for row in store.list_indexing_attempt_items(attempt)] == [
        "dispatching",
        "dispatching",
    ]
    assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
    assert store.get_indexing_state("indexnow", "example.com", URL_A)["submit_status"] != "accepted"
    assert store.get_quota_usage("indexnow", "example.com", utc_now().date(), "submit") == 2


@pytest.mark.parametrize(
    "provider,target,kind",
    [
        ("bing", SITE, "bing_submit"),
        ("yandex", HOST_ID, "recrawl"),
        ("indexnow", "example.com", "indexnow"),
    ],
)
def test_resume_sealed_remainder_through_real_engine_path(
    store: Store, monkeypatch: pytest.MonkeyPatch, provider: str, target: str, kind: str
) -> None:
    # Synthetic mixed journal; the executor must only see the remaining URLs.
    urls = [URL_A, URL_C, URL_B]
    assert store.claim_provider_write(kind, target, "old", "digest", attempt_urls=urls) == "claimed"
    source = store.active_indexing_attempt(kind, target, "old", "digest")
    if provider == "yandex":
        store.begin_indexing_dispatch(source, 0, URL_A)
        store.finish_indexing_dispatch(source, 0, URL_A, "accepted", task_id="old-receipt")
    else:
        store.begin_indexing_batch_dispatch(source, 0, urls[:1])
        store.finish_indexing_batch_dispatch(source, 0, urls[:1], accepted=True)
    preview = store.preview_indexing_settlement(source)
    store.settle_indexing_attempt(
        source,
        expected_snapshot_hash=preview["snapshot_hash"],
        evidence_ref="synthetic-audit",
        workers_stopped=True,
    )
    bing, yandex = FakeBing(), FakeYandex()
    calls: list[list[str]] = []

    def submit(**kwargs: Any) -> ProviderResult:
        calls.append(list(kwargs["urls"]))
        return _result(
            "indexnow", [{"submitted": len(kwargs["urls"]), "status": "accepted_pending"}]
        )

    monkeypatch.setattr(indexing_module, "indexnow_submit", submit)
    engine = _engine(store, {"bing": bing, "yandex": yandex})
    reviewed = engine.resume_attempt(source)
    assert reviewed["status"] == "dry_run"
    assert reviewed["plan"]["payload"]["urls"] == urls[1:]
    assert not bing.submit_calls and not yandex.enqueue_calls and not calls
    with pytest.raises(SeoError):
        engine.resume_attempt(source, confirm_token="invalid")
    assert store.get_indexing_recovery_handoff(source) is None
    result = engine.resume_attempt(source, confirm_token=reviewed["confirm_token"])
    assert result["status"] == "applied", result
    assert result["result"]["submitted"] == 2
    assert result["handoff"] is not None
    child = result["handoff"]["successor_attempt_id"]
    assert [row["url"] for row in store.list_indexing_attempt_items(child)] == urls[1:]
    assert [row["status"] for row in store.list_indexing_attempt_items(child)] == [
        "accepted",
        "accepted",
    ]
    if provider == "bing":
        assert bing.submit_calls == [urls[1:]]
    elif provider == "yandex":
        assert yandex.enqueue_calls == urls[1:]
    else:
        assert calls == [urls[1:]]
        assert store.get_quota_usage("indexnow", target, utc_now().date(), "submit") == 2
    assert (
        engine.resume_attempt(source, confirm_token=reviewed["confirm_token"])["status"]
        == "skipped"
    )
    assert store.list_provider_writes() == []


def test_resume_refuses_shrinking_provider_quota_before_handoff(store: Store) -> None:
    assert (
        store.claim_provider_write(
            "recrawl", HOST_ID, "old", "digest", attempt_urls=[URL_A, URL_B, URL_C]
        )
        == "claimed"
    )
    source = store.active_indexing_attempt("recrawl", HOST_ID, "old", "digest")
    store.begin_indexing_dispatch(source, 0, URL_A)
    store.finish_indexing_dispatch(source, 0, URL_A, "accepted", task_id="receipt")
    preview = store.preview_indexing_settlement(source)
    store.settle_indexing_attempt(
        source,
        expected_snapshot_hash=preview["snapshot_hash"],
        evidence_ref="audit",
        workers_stopped=True,
    )
    yandex = FakeYandex(remainder=1)
    engine = _engine(store, {"yandex": yandex})
    token = engine.resume_attempt(source)["confirm_token"]
    with pytest.raises(SeoError) as caught:
        engine.resume_attempt(source, confirm_token=token)
    assert caught.value.code == "CONFIRM_REQUIRED"
    assert yandex.enqueue_calls == []
    assert store.get_indexing_recovery_handoff(source) is None
    assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
    with pytest.raises(SeoError) as caught:
        _engine(store, {"yandex": yandex}, allow_write=False).resume_attempt(
            source, confirm_token=token
        )
    assert caught.value.code == WRITE_DISABLED
    assert yandex.enqueue_calls == []


def test_resume_yandex_failure_keeps_successor_held(store: Store) -> None:
    assert (
        store.claim_provider_write(
            "recrawl", HOST_ID, "old", "digest", attempt_urls=[URL_A, URL_B, URL_C]
        )
        == "claimed"
    )
    source = store.active_indexing_attempt("recrawl", HOST_ID, "old", "digest")
    store.begin_indexing_dispatch(source, 0, URL_A)
    store.finish_indexing_dispatch(source, 0, URL_A, "accepted", task_id="receipt")
    preview = store.preview_indexing_settlement(source)
    store.settle_indexing_attempt(
        source,
        expected_snapshot_hash=preview["snapshot_hash"],
        evidence_ref="audit",
        workers_stopped=True,
    )
    yandex = FakeYandex(fail_urls={URL_B})
    engine = _engine(store, {"yandex": yandex})
    token = engine.resume_attempt(source)["confirm_token"]
    result = engine.resume_attempt(source, confirm_token=token)
    assert result["status"] == "error"
    assert yandex.enqueue_calls == [URL_B]
    child = result["handoff"]["successor_attempt_id"]
    assert [row["status"] for row in store.list_indexing_attempt_items(child)] == [
        "unknown_outcome",
        "planned",
    ]
    with pytest.raises(SeoError) as caught:
        engine.resume_attempt(source, confirm_token=token)
    assert caught.value.code == "WRITE_OUTCOME_UNKNOWN"
    assert yandex.enqueue_calls == [URL_B]


def test_linked_no_effect_successor_keeps_hold_and_can_resume_again(store: Store) -> None:
    assert (
        store.claim_provider_write(
            "recrawl", HOST_ID, "old", "digest", attempt_urls=[URL_A, URL_B, URL_C]
        )
        == "claimed"
    )
    root = store.active_indexing_attempt("recrawl", HOST_ID, "old", "digest")
    store.begin_indexing_dispatch(root, 0, URL_A)
    store.finish_indexing_dispatch(root, 0, URL_A, "accepted", task_id="receipt")
    preview = store.preview_indexing_settlement(root)
    store.settle_indexing_attempt(
        root,
        expected_snapshot_hash=preview["snapshot_hash"],
        evidence_ref="audit",
        workers_stopped=True,
    )
    yandex = FakeYandex(fail_urls={URL_B})
    engine = _engine(store, {"yandex": yandex})
    result = engine.resume_attempt(root, confirm_token=engine.resume_attempt(root)["confirm_token"])
    child = result["handoff"]["successor_attempt_id"]
    claim = store.list_provider_writes()[0]
    with pytest.raises(ValueError, match="linked recovery"):
        store.reconcile_provider_write(
            claim["kind"],
            claim["property_id"],
            claim["period"],
            claim["content_hash"],
            expected_claimed_at=claim["sent_at"],
            expected_status=claim["status"],
            resolution="confirmed_not_applied",
            evidence_ref="audit",
            workers_stopped=True,
        )
    parent = store.get_indexing_attempt(child)
    assert parent is not None
    item = store.list_indexing_attempt_items(child)[0]
    store.reconcile_indexing_item(
        child,
        0,
        URL_B,
        expected_claimed_at=parent["claimed_at"],
        expected_status=item["status"],
        expected_started_at=item["started_at"],
        expected_finished_at=item["finished_at"],
        resolution="confirmed_not_applied",
        evidence_ref="provider-audit",
        workers_stopped=True,
    )
    preview = store.preview_indexing_settlement(child)
    sealed = store.settle_indexing_attempt(
        child,
        expected_snapshot_hash=preview["snapshot_hash"],
        evidence_ref="audit",
        workers_stopped=True,
    )
    assert sealed["outcome"] == "all_no_effect"
    assert sealed["hold_retained"] is True
    assert store.claim_provider_write("recrawl", HOST_ID, "force", "new") == "unknown_outcome"
    yandex.fail_urls.clear()
    retry = engine.resume_attempt(child)
    assert retry["plan"]["payload"]["urls"] == [URL_B, URL_C]
    success = engine.resume_attempt(child, confirm_token=retry["confirm_token"])
    assert success["status"] == "applied"
    grandchild = success["handoff"]["successor_attempt_id"]
    assert store.get_indexing_recovery_predecessor(grandchild)["source_attempt_id"] == child
    assert yandex.enqueue_calls == [URL_B, URL_B, URL_C]
    assert store.list_provider_writes() == []
    assert store.list_indexing_attempt_items(root)[0]["status"] == "accepted"


def test_unlinked_no_effect_cannot_use_recovery_gate(store: Store) -> None:
    assert (
        store.claim_provider_write("recrawl", HOST_ID, "old", "digest", attempt_urls=[URL_A])
        == "claimed"
    )
    source = store.active_indexing_attempt("recrawl", HOST_ID, "old", "digest")
    preview = store.preview_indexing_settlement(source)
    sealed = store.settle_indexing_attempt(
        source,
        expected_snapshot_hash=preview["snapshot_hash"],
        evidence_ref="audit",
        workers_stopped=True,
    )
    assert sealed["outcome"] == "all_no_effect"
    assert sealed["hold_retained"] is False
    with pytest.raises(SeoError):
        _engine(store, {"yandex": FakeYandex()}).resume_attempt(source)
