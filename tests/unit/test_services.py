"""Offline contract tests for the integration service layer.

Every provider is replaced by a tiny object returning ``ProviderResult`` values, storage is a
real SQLite database in ``tmp_path``, and both the report builder and delivery seams are
monkeypatched. No network, clock-sensitive assertions or real credentials are involved.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest

from lv24_seo import services
from lv24_seo.analysis.finding_lifecycle import compare_finding_runs
from lv24_seo.analysis.page_policy import fingerprint
from lv24_seo.core.config import (
    CrawlConfig,
    EmailConfig,
    GscConfig,
    ProjectConfig,
    ProvidersConfig,
    ReportConfig,
    SeoConfig,
    StorageConfig,
    TelegramConfig,
    YandexMetrikaConfig,
    YandexWebmasterConfig,
)
from lv24_seo.core.errors import (
    AUTH_REQUIRED,
    INTERNAL,
    INVALID_INPUT,
    QUOTA_EXCEEDED,
    SeoError,
)
from lv24_seo.core.secrets import SecretStore
from lv24_seo.core.timeutil import utc_now
from lv24_seo.crawl.fetcher import RobotsPolicy
from lv24_seo.crawl.models import FetchResult
from lv24_seo.providers.base import NO_QUERY_PAGE_JOIN, ProviderResult
from lv24_seo.report.models import Report, ReportSection
from lv24_seo.services import SeoService
from lv24_seo.store import Store

PROPERTY = "sc-domain:example.com"
HOST_ID = "https:example.com:443"
COUNTER = "12345"
BASE_URL = "https://example.com/"

GSC_CURRENT = [
    {"query": "seo", "clicks": 10.0, "impressions": 100.0, "ctr": 0.1, "position": 3.0},
    {"query": "audit", "clicks": 5.0, "impressions": 50.0, "ctr": 0.1, "position": 5.0},
]
GSC_PREVIOUS = [
    {"query": "seo", "clicks": 8.0, "impressions": 150.0, "ctr": 0.053, "position": 6.0},
    {"query": "audit", "clicks": 2.0, "impressions": 50.0, "ctr": 0.04, "position": 7.0},
]


def _config(
    *,
    gsc_property: str = PROPERTY,
    host_id: str = HOST_ID,
    counter: str = COUNTER,
    base_url: str = BASE_URL,
    data_dir: Path | None = None,
    locale: str = "ru",
    title_max_length: int = 60,
    csp_allow_style_attr_inline: bool = False,
) -> SeoConfig:
    return SeoConfig(
        project=ProjectConfig(
            name="Example",
            base_url=base_url,
            default_property=PROPERTY,
        ),
        providers=ProvidersConfig(
            gsc=GscConfig(property=gsc_property) if gsc_property else None,
            yandex_webmaster=(YandexWebmasterConfig(host_id=host_id) if host_id else None),
            yandex_metrika=(YandexMetrikaConfig(counter=counter) if counter else None),
        ),
        report=ReportConfig(locale=locale),
        crawl=CrawlConfig(
            max_urls=50,
            title_max_length=title_max_length,
            csp_allow_style_attr_inline=csp_allow_style_attr_inline,
        ),
        storage=StorageConfig(data_dir=Path(data_dir or "data")),
    )


def _secrets(
    *,
    gsc: str | None = None,
    webmaster: str | None = None,
    metrika: str | None = None,
) -> SecretStore:
    env: dict[str, str] = {}
    if gsc is not None:
        env["LV24_SEO_GSC_TOKEN"] = gsc
    if webmaster is not None:
        env["LV24_SEO_YANDEX_WEBMASTER_TOKEN"] = webmaster
    if metrika is not None:
        env["LV24_SEO_YANDEX_METRIKA_TOKEN"] = metrika
    return SecretStore(env=env)


def _result(
    source: str,
    rows: Sequence[dict[str, Any]],
    *,
    property_id: str = PROPERTY,
    data_age_days: int = 2,
    truncated: bool = False,
    warnings: Sequence[str] = (),
    limitations: Sequence[str] = (),
) -> ProviderResult[dict[str, Any]]:
    return ProviderResult(
        source=source,
        property_id=property_id,
        fetched_at=utc_now(),
        data_age_days=data_age_days,
        rows=list(rows),
        total=len(rows),
        truncated=truncated,
        limitations=tuple(limitations),
        warnings=tuple(warnings),
    )


class FakeGscClient:
    """Return one canned response per call, cycling to the last response."""

    def __init__(self, responses: Sequence[Sequence[dict[str, Any]]]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def search_analytics(
        self,
        *,
        start_date: date,
        end_date: date,
        dimensions: Sequence[str] = ("query",),
        search_type: str = "web",
        row_limit: int = 25_000,
        max_rows: int = 50_000,
        filters: Sequence[dict[str, Any]] | None = None,
        filter_lists: Sequence[dict[str, Any]] | None = None,
        data_state: str | None = None,
        aggregation_type: str | None = None,
    ) -> ProviderResult[dict[str, Any]]:
        self.calls.append(
            {
                "start_date": start_date,
                "end_date": end_date,
                "dimensions": tuple(dimensions),
                "search_type": search_type,
                "row_limit": row_limit,
                "max_rows": max_rows,
                "filters": filters,
                "filter_lists": filter_lists,
                "data_state": data_state,
                "aggregation_type": aggregation_type,
            }
        )
        index = min(len(self.calls) - 1, len(self.responses) - 1)
        return _result("gsc", self.responses[index], property_id=PROPERTY)


class FakeWebmasterClient:
    def __init__(self) -> None:
        self.query_calls: list[dict[str, Any]] = []

    def popular_queries(
        self,
        host_id: str,
        *,
        limit: int = 500,
        order_by: str = "TOTAL_SHOWS",
        date_from: Any | None = None,
        date_to: Any | None = None,
    ) -> ProviderResult[dict[str, Any]]:
        self.query_calls.append(
            {
                "host_id": host_id,
                "limit": limit,
                "order_by": order_by,
                "date_from": date_from,
                "date_to": date_to,
            }
        )
        return _result(
            "yandex_webmaster",
            [{"query": "seo", "shows": 300.0, "clicks": 30.0, "position": 4.0}],
            property_id=host_id,
            data_age_days=4,
            limitations=(NO_QUERY_PAGE_JOIN,),
        )

    def summary(self, host_id: str) -> ProviderResult[dict[str, Any]]:
        return _result(
            "yandex_webmaster",
            [{"sqi": 12, "pages_in_search": 120}],
            property_id=host_id,
        )

    def indexing_history(self, host_id: str) -> ProviderResult[dict[str, Any]]:
        return _result(
            "yandex_webmaster",
            [{"date": "2026-11-08", "http_2xx": 100}],
            property_id=host_id,
        )

    def search_urls_events(self, host_id: str) -> ProviderResult[dict[str, Any]]:
        return _result(
            "yandex_webmaster",
            [{"date": "2026-11-08", "event": "entered"}],
            property_id=host_id,
        )

    def diagnostics(self, host_id: str) -> ProviderResult[dict[str, Any]]:
        return _result(
            "yandex_webmaster",
            [{"severity": "WARNING", "code": "SLOW", "state": "ACTIVE"}],
            property_id=host_id,
        )


class FakeWebmasterUrlEventsClient(FakeWebmasterClient):
    """A client whose event history carries per-URL samples plus one aggregate row."""

    def search_urls_events(self, host_id: str) -> ProviderResult[dict[str, Any]]:
        return _result(
            "yandex_webmaster",
            [
                {
                    "url": "https://example.com/a",
                    "event": "APPEARED_IN_SEARCH",
                    "event_date": "2026-11-08T10:00:00,000+0300",
                    "title": "Page A",
                },
                {"date": "2026-11-08", "event": "URL_ADDED", "count": 3},
            ],
            property_id=host_id,
        )


class FakeMetrikaClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def stat_data(
        self,
        *,
        counter: int | str,
        metrics: Sequence[str],
        date1: date,
        date2: date,
        dimensions: Sequence[str] = (),
        filters: str | None = None,
        sort: str | None = None,
        accuracy: str = "medium",
        limit: int = 100,
    ) -> ProviderResult[dict[str, Any]]:
        self.calls.append(
            {
                "counter": counter,
                "metrics": tuple(metrics),
                "date1": date1,
                "date2": date2,
                "dimensions": tuple(dimensions),
                "filters": filters,
                "sort": sort,
                "accuracy": accuracy,
                "limit": limit,
            }
        )
        index = len(self.calls) - 1
        visits = 120.0 if index % 2 == 0 else 90.0
        return _result(
            "yandex_metrika",
            [{"visits": visits, "users": visits - 20.0}],
            property_id=str(counter),
            data_age_days=1,
        )


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[Store]:
    instance = Store(tmp_path / "seo.db")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture()
def builder_capture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake_build_weekly(**kwargs: Any) -> Report:
        captured.update(kwargs)
        return Report(
            kind="weekly",
            property_id=str(kwargs["property_id"]),
            period_start=kwargs["period_start"].isoformat(),
            period_end=kwargs["period_end"].isoformat(),
            headline="built weekly",
            sections=[ReportSection(key="totals", title="Totals", summary="built", rows=[])],
            generated_at="2026-11-10T00:00:00+00:00",
        )

    monkeypatch.setattr(services, "_load_weekly_builder", lambda: fake_build_weekly)
    return captured


# -- discovery -------------------------------------------------------------------------------


def test_properties_reports_token_presence_but_never_the_value() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(gsc="super-secret-token"),
    )

    response = service.properties()

    assert response["ok"] is True
    entries = {entry["provider"]: entry for entry in response["data"]["providers"]}
    assert entries["gsc"]["token"] == "present"
    assert entries["gsc"]["token_present"] is True
    assert entries["gsc"]["ready"] is True
    assert entries["yandex_webmaster"]["token"] == "missing"
    assert entries["yandex_metrika"]["token"] == "missing"
    assert entries["yandex_metrika"]["ready"] is False
    assert entries["psi"]["requires_token"] is False
    assert response["meta"]["ready"] == ["gsc"]
    assert "yandex_webmaster: token missing" in response["warnings"]
    assert "yandex_metrika: token missing" in response["warnings"]
    assert "super-secret-token" not in json.dumps(response)


# -- GSC -------------------------------------------------------------------------------------


def test_gsc_query_returns_rows_meta_and_persists_metrics(store: Store) -> None:
    client = FakeGscClient([GSC_CURRENT])
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="token"),
        clients={"gsc": client},
    )

    response = service.gsc_query(start=date(2026, 11, 1), end=date(2026, 11, 7))

    assert response["ok"] is True
    assert response["data"]["rows"] == GSC_CURRENT
    assert response["meta"]["start"] == "2026-11-01"
    assert response["meta"]["end"] == "2026-11-07"
    assert response["meta"]["dimensions"] == ["query"]
    collection = response["meta"]["collection"]
    observed = store.get_gsc_collection(collection["collection_id"])
    assert observed is not None and observed["rows"] == GSC_CURRENT
    assert collection["legacy_projection"] is True
    assert response["meta"]["persisted"] == {"metrics": 4, "pages": 0}
    assert client.calls == [
        {
            "start_date": date(2026, 11, 1),
            "end_date": date(2026, 11, 7),
            "dimensions": ("query",),
            "search_type": "web",
            "row_limit": 100,
            "max_rows": 100,
            "filters": None,
            "filter_lists": None,
            "data_state": None,
            "aggregation_type": None,
        }
    ]

    persisted = store.get_metric_windows(PROPERTY, source="gsc")
    assert len(persisted) == 4
    assert {row["metric"] for row in persisted} == {"clicks", "impressions"}
    assert {row["scope"] for row in persisted} == {"query"}
    assert {row["key"] for row in persisted} == {"seo", "audit"}
    assert {row["start"] for row in persisted} == {"2026-11-01"}
    assert {row["end"] for row in persisted} == {"2026-11-07"}
    clicks = sum(row["value"] for row in persisted if row["metric"] == "clicks")
    assert clicks == 15.0
    assert store.list_pages(PROPERTY) == []


# A different request context returns rows with the same keys but different values: if the
# guard disappears, these overwrite the default series and the assertions below fail.
GSC_OTHER_CONTEXT = [
    {"query": "seo", "clicks": 1.0, "impressions": 11.0, "ctr": 0.09, "position": 3.0},
    {"query": "audit", "clicks": 2.0, "impressions": 22.0, "ctr": 0.09, "position": 5.0},
]


def _window_values(store: Store) -> dict[tuple[str, str, str], float]:
    return {
        (str(row["scope"]), str(row["key"]), str(row["metric"])): float(row["value"])
        for row in store.get_metric_windows(PROPERTY, source="gsc")
    }


def _daily_values(store: Store) -> dict[tuple[str, str, str], float]:
    return {
        (str(row["date"]), str(row["key"]), str(row["metric"])): float(row["value"])
        for row in store.get_metric_daily(PROPERTY, source="gsc")
    }


@pytest.mark.parametrize(
    ("kwargs", "_reason"),
    [
        ({"search_type": "image"}, "type=image"),
        ({"search_type": "video"}, "type=video"),
        (
            {"filters": [{"dimension": "device", "operator": "equals", "expression": "MOBILE"}]},
            "filters",
        ),
        ({"filter_lists": [{"dimension": "device", "expressions": ["MOBILE"]}]}, "filter_lists"),
        ({"data_state": "all"}, "dataState=all"),
        ({"data_state": "hourly_all"}, "dataState=hourly_all"),
        ({"aggregation": "bypage"}, "aggregationType=byPage"),
        ({"aggregation": "byproperty"}, "aggregationType=byProperty"),
    ],
)
def test_gsc_other_context_never_overwrites_window_history(
    store: Store, kwargs: dict[str, Any], _reason: str
) -> None:
    client = FakeGscClient([GSC_CURRENT, GSC_OTHER_CONTEXT])
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="token"),
        clients={"gsc": client},
    )
    start, end = date(2026, 11, 1), date(2026, 11, 7)
    assert service.gsc_query(start=start, end=end)["meta"]["persisted"] == {
        "metrics": 4,
        "pages": 0,
    }
    baseline = _window_values(store)
    assert baseline[("query", "seo", "clicks")] == 10.0
    assert baseline[("query", "audit", "clicks")] == 5.0

    response = service.gsc_query(start=start, end=end, **kwargs)

    assert response["ok"] is True
    # Both contexts are persisted as separate immutable observations.
    assert response["data"]["rows"] == GSC_OTHER_CONTEXT
    assert "persisted" not in response["meta"]
    collection = response["meta"]["collection"]
    assert collection["legacy_projection"] is False
    observed = store.get_gsc_collection(collection["collection_id"])
    assert observed is not None and observed["rows"] == GSC_OTHER_CONTEXT
    # The corruption check: different values under identical keys must not reach the store.
    assert _window_values(store) == baseline
    assert store.list_pages(PROPERTY) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"search_type": "image"},
        {"filters": [{"dimension": "device", "operator": "equals", "expression": "MOBILE"}]},
        {"data_state": "all"},
        {"aggregation": "bypage"},
    ],
)
def test_gsc_other_context_never_overwrites_daily_history(
    store: Store, kwargs: dict[str, Any]
) -> None:
    baseline_rows = [
        {"date": "2026-11-06", "clicks": 4.0, "impressions": 40.0},
        {"date": "2026-11-07", "clicks": 6.0, "impressions": 60.0},
    ]
    other_rows = [
        {"date": "2026-11-06", "clicks": 1.0, "impressions": 10.0},
        {"date": "2026-11-07", "clicks": 2.0, "impressions": 20.0},
    ]
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="token"),
        clients={"gsc": FakeGscClient([baseline_rows, other_rows])},
    )
    start, end = date(2026, 11, 6), date(2026, 11, 7)
    assert service.gsc_query(start=start, end=end, dimensions=("date",))["ok"] is True
    baseline = _daily_values(store)
    assert baseline[("2026-11-06", "", "clicks")] == 4.0
    assert baseline[("2026-11-07", "", "clicks")] == 6.0

    response = service.gsc_query(start=start, end=end, dimensions=("date",), **kwargs)

    assert response["meta"]["collection"]["legacy_projection"] is False
    observed = store.get_gsc_collection(response["meta"]["collection"]["collection_id"])
    assert observed is not None and observed["rows"] == other_rows
    assert _daily_values(store) == baseline


@pytest.mark.parametrize(
    "kwargs",
    [
        {"search_type": "web"},
        {"data_state": "final"},
        {"aggregation": "auto"},
        {"filters": []},
        {"filter_lists": []},
    ],
)
def test_gsc_documented_default_context_still_persists(
    store: Store, kwargs: dict[str, Any]
) -> None:
    # `type=web`, `dataState=final` and `aggregationType=auto` are the API defaults, so an
    # explicit request with them is the same dataset and must keep updating the series.
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="token"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_OTHER_CONTEXT])},
    )
    start, end = date(2026, 11, 1), date(2026, 11, 7)
    assert service.gsc_query(start=start, end=end)["ok"] is True

    response = service.gsc_query(start=start, end=end, **kwargs)

    assert response["meta"]["persisted"] == {"metrics": 4, "pages": 0}
    assert "persistence_skipped" not in response["meta"]
    values = _window_values(store)
    assert values[("query", "seo", "clicks")] == 1.0
    assert values[("query", "audit", "clicks")] == 2.0


def test_gsc_default_query_persists_again_after_a_skipped_context(store: Store) -> None:
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="token"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_OTHER_CONTEXT, GSC_PREVIOUS])},
    )
    start, end = date(2026, 11, 1), date(2026, 11, 7)
    service.gsc_query(start=start, end=end)
    skipped = service.gsc_query(start=start, end=end, search_type="image")
    response = service.gsc_query(start=start, end=end)

    assert skipped["meta"]["collection"]["legacy_projection"] is False
    assert response["meta"]["persisted"] == {"metrics": 4, "pages": 0}
    values = _window_values(store)
    assert values[("query", "seo", "clicks")] == 8.0
    assert values[("query", "audit", "clicks")] == 2.0


def test_gsc_query_persists_page_rows_as_unknown_status(store: Store) -> None:
    rows = [
        {
            "page": "https://example.com/seo",
            "clicks": 7.0,
            "impressions": 70.0,
            "ctr": 0.1,
            "position": 2.0,
        }
    ]
    client = FakeGscClient([rows])
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="token"),
        clients={"gsc": client},
    )

    response = service.gsc_query(
        start=date(2026, 11, 1),
        end=date(2026, 11, 7),
        dimensions=("page",),
        limit=10,
    )

    assert response["ok"] is True
    assert response["meta"]["persisted"] == {"metrics": 2, "pages": 1}
    pages = store.list_pages(PROPERTY)
    assert len(pages) == 1
    assert pages[0]["url"] == "https://example.com/seo"
    assert pages[0]["status"] == 0
    assert pages[0]["index_state"] == "gsc_search_analytics"
    metrics = store.get_metric_windows(PROPERTY, source="gsc", scope="page")
    assert {row["key"] for row in metrics} == {"https://example.com/seo"}


def test_gsc_query_with_date_dimension_persists_daily_not_windows(store: Store) -> None:
    rows = [
        {"date": "2026-11-06", "clicks": 4.0, "impressions": 40.0, "ctr": 0.1, "position": 3.0},
        {"date": "2026-11-07", "clicks": 6.0, "impressions": 60.0, "ctr": 0.1, "position": 4.0},
    ]
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="token"),
        clients={"gsc": FakeGscClient([rows])},
    )

    response = service.gsc_query(
        start=date(2026, 11, 6),
        end=date(2026, 11, 7),
        dimensions=("date",),
        limit=10,
    )

    assert response["ok"] is True
    daily = store.get_metric_daily(PROPERTY, source="gsc")
    assert [(row["date"], row["value"]) for row in daily if row["metric"] == "clicks"] == [
        ("2026-11-06", 4.0),
        ("2026-11-07", 6.0),
    ]
    assert store.get_metric_windows(PROPERTY, source="gsc") == []


def test_gsc_query_without_store_warns_but_returns_rows() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(gsc="token"),
        clients={"gsc": FakeGscClient([GSC_CURRENT])},
    )

    response = service.gsc_query(start=date(2026, 11, 1), end=date(2026, 11, 7))

    assert response["ok"] is True
    assert "store: not configured; rows were not stored" in response["warnings"]
    assert "persisted" not in response["meta"]


def test_gsc_query_missing_token_fails_with_warning() -> None:
    service = SeoService(_config(), secrets=_secrets())

    response = service.gsc_query(start=date(2026, 11, 1), end=date(2026, 11, 7))

    assert response["ok"] is False
    assert response["error"]["code"] == AUTH_REQUIRED
    assert "lv24-seo auth login --provider gsc" in response["error"]["next_action"]
    assert "gsc: token missing" in response["warnings"]


def test_gsc_query_client_override_needs_no_token() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(),
        clients={"gsc": FakeGscClient([GSC_CURRENT])},
    )

    response = service.gsc_query(start=date(2026, 11, 1), end=date(2026, 11, 7))

    assert response["ok"] is True
    assert response["data"]["rows"] == GSC_CURRENT


def test_gsc_query_rejects_reversed_dates_before_calling_the_client() -> None:
    client = FakeGscClient([GSC_CURRENT])
    service = SeoService(
        _config(),
        secrets=_secrets(gsc="token"),
        clients={"gsc": client},
    )

    response = service.gsc_query(start=date(2026, 11, 7), end=date(2026, 11, 1))

    assert response["ok"] is False
    assert response["error"]["code"] == INVALID_INPUT
    assert client.calls == []


class _QuotaClient:
    def search_analytics(self, **kwargs: Any) -> ProviderResult[dict[str, Any]]:
        raise SeoError(
            code=QUOTA_EXCEEDED,
            message="daily quota exceeded",
            retryable=True,
        )


def test_provider_seo_error_maps_to_fail() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(),
        clients={"gsc": _QuotaClient()},
    )

    response = service.gsc_query(start=date(2026, 11, 1), end=date(2026, 11, 7))

    assert response["ok"] is False
    assert response["error"]["code"] == QUOTA_EXCEEDED
    assert response["error"]["retryable"] is True


class _BoomClient:
    def search_analytics(self, **kwargs: Any) -> ProviderResult[dict[str, Any]]:
        raise RuntimeError("super-secret-token leaked")


def test_unexpected_exception_maps_to_internal_without_payload_details() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(),
        clients={"gsc": _BoomClient()},
    )

    response = service.gsc_query(start=date(2026, 11, 1), end=date(2026, 11, 7))

    assert response["ok"] is False
    assert response["error"]["code"] == INTERNAL
    assert "gsc_query" in response["error"]["message"]
    assert "super-secret-token leaked" not in json.dumps(response)


# -- Yandex ----------------------------------------------------------------------------------


def test_yandex_queries_passes_host_and_limit() -> None:
    client = FakeWebmasterClient()
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": client},
    )

    response = service.yandex_queries(limit=7)

    assert response["ok"] is True
    assert response["data"]["host_id"] == HOST_ID
    assert response["data"]["rows"][0]["query"] == "seo"
    assert response["meta"]["host_id"] == HOST_ID
    assert response["meta"]["limit"] == 7
    assert client.query_calls == [
        {
            "host_id": HOST_ID,
            "limit": 7,
            "order_by": "TOTAL_SHOWS",
            "date_from": None,
            "date_to": None,
        }
    ]


def test_yandex_indexing_combines_all_reads() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": FakeWebmasterClient()},
    )

    response = service.yandex_indexing()

    assert response["ok"] is True
    assert response["data"]["summary"] == [{"sqi": 12, "pages_in_search": 120}]
    assert response["data"]["history"][0]["http_2xx"] == 100
    assert response["data"]["events"][0]["event"] == "entered"
    assert response["data"]["problems"][0]["code"] == "SLOW"
    assert set(response["meta"]["calls"]) == {"summary", "history", "events", "problems"}


def test_yandex_indexing_stores_per_url_events_and_skips_aggregates(store: Store) -> None:
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": FakeWebmasterUrlEventsClient()},
    )

    response = service.yandex_indexing()

    assert response["ok"] is True
    assert response["meta"]["indexing_events"] == {
        "new": 1,
        "existing": 0,
        "skipped": 1,
        "truncated": 0,
    }
    [event] = store.list_indexing_events(property_id=PROPERTY)
    assert event["provider"] == "yandex_webmaster"
    assert event["url"] == "https://example.com/a"
    assert event["event"] == "indexed"
    assert event["event_date"] == "2026-11-08"
    assert event["detail"]["provider_event"] == "APPEARED_IN_SEARCH"
    assert event["detail"]["title"] == "Page A"
    assert any("without url/event/date" in item for item in response["meta"]["limitations"])


def test_yandex_indexing_does_not_invent_urls_from_aggregate_events(store: Store) -> None:
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": FakeWebmasterClient()},
    )

    response = service.yandex_indexing()

    assert response["ok"] is True
    assert store.list_indexing_events(property_id=PROPERTY) == []
    assert response["meta"]["indexing_events"]["skipped"] == 1
    assert any("no per-URL identity" in item for item in response["meta"]["limitations"])


def test_yandex_indexing_survives_an_indexing_event_write_failure(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError("storage exploded")

    monkeypatch.setattr(store, "upsert_indexing_event", boom)
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": FakeWebmasterUrlEventsClient()},
    )

    response = service.yandex_indexing()

    assert response["ok"] is True
    assert response["data"]["events"]
    assert any("could not be saved" in item for item in response["warnings"])
    assert store.list_indexing_events(property_id=PROPERTY) == []


def test_yandex_indexing_forwards_dates_to_both_histories() -> None:
    calls: list[tuple[str, date | None, date | None]] = []

    class DatedClient(FakeWebmasterClient):
        def indexing_history(
            self,
            host_id: str,
            *,
            date_from: date | None = None,
            date_to: date | None = None,
        ) -> ProviderResult[dict[str, Any]]:
            calls.append(("indexing_history", date_from, date_to))
            return super().indexing_history(host_id)

        def search_urls_events(
            self,
            host_id: str,
            *,
            date_from: date | None = None,
            date_to: date | None = None,
        ) -> ProviderResult[dict[str, Any]]:
            calls.append(("search_urls_events", date_from, date_to))
            return super().search_urls_events(host_id)

    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": DatedClient()},
    )
    start = date(2026, 10, 1)
    end = date(2026, 10, 2)

    response = service.yandex_indexing(date_from=start, date_to=end)

    assert response["ok"] is True
    assert calls == [
        ("indexing_history", start, end),
        ("search_urls_events", start, end),
    ]


def test_yandex_queries_missing_token_fails_with_warning() -> None:
    service = SeoService(_config(), secrets=_secrets())

    response = service.yandex_queries()

    assert response["ok"] is False
    assert response["error"]["code"] == AUTH_REQUIRED
    assert "yandex_webmaster: token missing" in response["warnings"]


class FakeYandexDepthClient:
    """Record the new Yandex read/write calls and return one canned row each."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def indexing_samples(self, host_id: str, *, limit: int, offset: int) -> ProviderResult[Any]:
        self._record("indexing_samples", host_id, limit=limit, offset=offset)
        return _result(
            "yandex_webmaster",
            [{"status": "OK", "http_code": 200, "url": "https://example.com/a"}],
            property_id=host_id,
            truncated=True,
        )

    def search_event_samples(self, host_id: str, *, limit: int, offset: int) -> ProviderResult[Any]:
        self._record("search_event_samples", host_id, limit=limit, offset=offset)
        return _result(
            "yandex_webmaster",
            [{"event": "APPEARED_IN_SEARCH", "url": "https://example.com/a"}],
            property_id=host_id,
        )

    def sitemaps(self, host_id: str, **kwargs: Any) -> ProviderResult[Any]:
        self._record("sitemaps", host_id, **kwargs)
        return _result(
            "yandex_webmaster",
            [{"sitemap_id": "abc", "sitemap_url": "https://example.com/sitemap.xml"}],
            property_id=host_id,
        )

    def sitemap(self, host_id: str, sitemap_id: str) -> ProviderResult[Any]:
        self._record("sitemap", host_id, sitemap_id)
        return _result(
            "yandex_webmaster",
            [{"sitemap_id": sitemap_id, "sitemap_url": "https://example.com/sitemap.xml"}],
            property_id=host_id,
        )

    def sqi_history(
        self, host_id: str, *, date_from: date | None = None, date_to: date | None = None
    ) -> ProviderResult[Any]:
        self._record("sqi_history", host_id, date_from=date_from, date_to=date_to)
        return _result(
            "yandex_webmaster",
            [{"date": "2026-11-01", "value": 42}],
            property_id=host_id,
        )

    def in_search_history(
        self, host_id: str, *, date_from: date | None = None, date_to: date | None = None
    ) -> ProviderResult[Any]:
        self._record("in_search_history", host_id, date_from=date_from, date_to=date_to)
        return _result(
            "yandex_webmaster",
            [{"date": "2026-11-01", "searchable": 6500}],
            property_id=host_id,
        )

    def all_queries_history(
        self, host_id: str, *, date_from: date | None = None, date_to: date | None = None
    ) -> ProviderResult[Any]:
        self._record("all_queries_history", host_id, date_from=date_from, date_to=date_to)
        return _result(
            "yandex_webmaster",
            [{"date": "2026-11-01", "shows": 100}],
            property_id=host_id,
        )

    def query_history(
        self,
        host_id: str,
        query_id: str,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> ProviderResult[Any]:
        self._record(
            "query_history",
            host_id,
            query_id,
            date_from=date_from,
            date_to=date_to,
        )
        return _result(
            "yandex_webmaster",
            [{"date": "2026-11-01", "shows": 100}],
            property_id=host_id,
        )

    def recrawl_queue(
        self,
        host_id: str,
        *,
        offset: int,
        limit: int,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> ProviderResult[Any]:
        self._record(
            "recrawl_queue",
            host_id,
            offset=offset,
            limit=limit,
            date_from=date_from,
            date_to=date_to,
        )
        return _result(
            "yandex_webmaster",
            [{"task_id": "task-1", "url": "https://example.com/a", "state": "DONE"}],
            property_id=host_id,
        )

    def recrawl_task(self, host_id: str, task_id: str) -> ProviderResult[Any]:
        self._record("recrawl_task", host_id, task_id)
        return _result(
            "yandex_webmaster",
            [{"task_id": task_id, "url": "https://example.com/a", "state": "DONE"}],
            property_id=host_id,
        )


def test_yandex_samples_routes_to_the_requested_kind() -> None:
    client = FakeYandexDepthClient()
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": client},
    )

    indexing = service.yandex_samples(kind="indexing", limit=5, offset=10)
    events = service.yandex_samples(kind="events", limit=5)

    assert indexing["ok"] is True
    assert indexing["data"]["kind"] == "indexing"
    assert indexing["meta"]["truncated"] is True
    assert indexing["meta"]["total"] == 1
    assert events["data"]["kind"] == "events"
    assert [call[0] for call in client.calls] == ["indexing_samples", "search_event_samples"]
    assert client.calls[0][2] == {"limit": 5, "offset": 10}


def test_yandex_samples_rejects_an_unknown_kind() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": FakeYandexDepthClient()},
    )

    response = service.yandex_samples(kind="other")

    assert response["ok"] is False
    assert response["error"]["code"] == INVALID_INPUT


def test_yandex_sitemaps_lists_and_reads_one() -> None:
    client = FakeYandexDepthClient()
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": client},
    )

    listed = service.yandex_sitemaps(parent_id="root", limit=10, from_="abc")
    detail = service.yandex_sitemaps(sitemap_id="abc")

    assert listed["data"]["rows"][0]["sitemap_id"] == "abc"
    assert detail["meta"]["sitemap_id"] == "abc"
    assert client.calls[0] == (
        "sitemaps",
        (HOST_ID,),
        {"parent_id": "root", "from_": "abc", "limit": 10},
    )
    assert client.calls[1] == ("sitemap", (HOST_ID, "abc"), {})


def test_yandex_history_routes_all_four_kinds() -> None:
    client = FakeYandexDepthClient()
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": client},
    )
    start = date(2026, 11, 1)
    end = date(2026, 11, 2)

    for kind in ("sqi", "in-search", "queries"):
        response = service.yandex_history(kind=kind, date_from=start, date_to=end)
        assert response["ok"] is True
        assert response["data"]["kind"] == kind
    query = service.yandex_history(
        kind="query",
        query_id="a08b",
        date_from=start,
        date_to=end,
    )

    assert query["ok"] is True
    assert query["meta"]["query_id"] == "a08b"
    assert [call[0] for call in client.calls] == [
        "sqi_history",
        "in_search_history",
        "all_queries_history",
        "query_history",
    ]
    assert client.calls[3][1][1] == "a08b"


def test_yandex_history_requires_a_query_id_for_query_kind() -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": FakeYandexDepthClient()},
    )

    response = service.yandex_history(kind="query")

    assert response["ok"] is False
    assert response["error"]["code"] == INVALID_INPUT


def test_yandex_queue_reads_a_page_or_one_task() -> None:
    client = FakeYandexDepthClient()
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": client},
    )

    queue = service.yandex_queue(limit=25, offset=5)
    task = service.yandex_queue(task_id="task-1")

    assert queue["data"]["rows"][0]["task_id"] == "task-1"
    assert task["meta"]["task_id"] == "task-1"
    assert client.calls[0] == (
        "recrawl_queue",
        (HOST_ID,),
        {"offset": 5, "limit": 25, "date_from": None, "date_to": None},
    )
    assert client.calls[1] == ("recrawl_task", (HOST_ID, "task-1"), {})


class FakeRecrawlClient:
    def __init__(self, *, quota: int, reject_url: str = "") -> None:
        self.quota = quota
        self.reject_url = reject_url
        self.enqueued: list[str] = []

    def recrawl_quota(self, host_id: str) -> ProviderResult[Any]:
        return _result(
            "yandex_webmaster",
            [{"daily_quota": 150, "quota_remainder": self.quota}],
            property_id=host_id,
        )

    def recrawl_enqueue(self, host_id: str, url: str) -> ProviderResult[Any]:
        self.enqueued.append(url)
        if url == self.reject_url:
            raise SeoError(
                code=QUOTA_EXCEEDED,
                message="quota",
                detail={"daily_quota": 150, "exceeded_until": "2026-11-18T00:00:00"},
            )
        return _result(
            "yandex_webmaster",
            [{"url": url, "status": "queued", "task_id": f"task-{len(self.enqueued)}"}],
            property_id=host_id,
        )


def test_recrawl_request_caps_the_list_to_the_remaining_quota() -> None:
    client = FakeRecrawlClient(quota=1)
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": client},
    )

    response = service.recrawl_request(
        urls=["https://example.com/a", "https://example.com/b", "https://example.com/c"]
    )

    assert response["ok"] is True
    assert response["data"]["queued"] == 1
    assert response["data"]["not_attempted"] == [
        "https://example.com/b",
        "https://example.com/c",
    ]
    assert response["meta"]["truncated"] is True
    assert client.enqueued == ["https://example.com/a"]


def test_recrawl_request_reports_a_429_and_keeps_earlier_tasks() -> None:
    client = FakeRecrawlClient(quota=10, reject_url="https://example.com/b")
    service = SeoService(
        _config(),
        secrets=_secrets(webmaster="token"),
        clients={"yandex_webmaster": client},
    )

    response = service.recrawl_request(
        urls=["https://example.com/a", "https://example.com/b", "https://example.com/c"]
    )

    assert response["ok"] is True
    assert response["data"]["queued"] == 1
    assert response["data"]["quota"]["daily_quota"] == 150
    assert response["data"]["not_attempted"] == [
        "https://example.com/b",
        "https://example.com/c",
    ]
    assert response["meta"]["truncated"] is True
    assert client.enqueued == ["https://example.com/a", "https://example.com/b"]


# -- weekly report ---------------------------------------------------------------------------


def test_weekly_report_rejects_an_unbounded_window() -> None:
    service = SeoService(_config(), secrets=_secrets())

    stats = service.stats(days=1_000_000)
    weekly = service.weekly_report(days=1_000_000)

    assert stats["ok"] is False
    assert stats["error"]["code"] == INVALID_INPUT
    assert "3660" in stats["error"]["message"]
    assert weekly["ok"] is False
    assert weekly["error"]["code"] == INVALID_INPUT
    assert "3660" in weekly["error"]["message"]


def test_builder_type_error_is_not_hidden_and_persists_no_snapshot(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_builder(**kwargs: Any) -> Report:
        raise TypeError("real builder bug")

    monkeypatch.setattr(services, "_load_weekly_builder", lambda: broken_builder)
    service = SeoService(_config(), store=store, secrets=_secrets())

    response = service.weekly_report()

    assert response["ok"] is False
    assert response["error"]["code"] == INTERNAL
    assert store.list_snapshot_periods("weekly", PROPERTY) == []


def test_builder_signature_mismatch_uses_the_fallback_report(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def old_builder(property_id: str, period_start: Any) -> Report:  # pragma: no cover
        raise AssertionError("incompatible builder must not run")

    monkeypatch.setattr(services, "_load_weekly_builder", lambda: old_builder)
    service = SeoService(_config(), store=store, secrets=_secrets())

    response = service.weekly_report()

    assert response["ok"] is True
    assert any("signature mismatch" in warning for warning in response["warnings"])
    assert len(store.list_snapshot_periods("weekly", PROPERTY)) == 1


def test_metric_key_keeps_pipe_values_distinct() -> None:
    from lv24_seo.services import _metric_key

    dimensions = ("query", "page")

    first = _metric_key({"query": "a|b", "page": "c"}, dimensions)
    second = _metric_key({"query": "a", "page": "b|c"}, dimensions)

    assert first != second


def test_weekly_report_calls_builder_and_saves_snapshot(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    metrika = FakeMetrikaClient()
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc", webmaster="webmaster", metrika="metrika"),
        clients={
            "gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS]),
            "yandex_webmaster": FakeWebmasterClient(),
            "yandex_metrika": metrika,
        },
    )

    response = service.weekly_report(days=7, lag_days=2, send=False)

    assert response["ok"] is True
    assert response["data"]["kind"] == "weekly"
    assert response["data"]["headline"] == "built weekly"
    assert response["meta"]["sent"] is False
    assert response["meta"]["locale"] == "ru"
    assert response["meta"]["sources"] == [
        "gsc",
        "yandex_metrika",
        "yandex_webmaster",
    ]
    assert response["meta"]["data_age_days"] == 4
    assert "delivery:" not in " ".join(response["warnings"])

    assert builder_capture["current"]["clicks"] == 15.0
    assert builder_capture["current"]["impressions"] == 150.0
    assert builder_capture["previous"]["clicks"] > 0.0
    assert "yandex_rows" in builder_capture
    assert "metrika_rows" in builder_capture
    assert "gsc_rows" in builder_capture
    assert "gsc_previous_rows" in builder_capture
    assert "issues" in builder_capture
    # Canonical source ids: collector keys must reach the builder sections.
    assert builder_capture["yandex_rows"] == [
        {"query": "seo", "shows": 300.0, "clicks": 30.0, "position": 4.0}
    ]
    assert builder_capture["metrika_rows"] == [{"visits": 120.0, "users": 100.0}]
    assert response["meta"]["sources_failed"] == []
    assert response["meta"]["complete"] is True
    start = builder_capture["period_start"]
    end = builder_capture["period_end"]
    assert (end - start) == timedelta(days=6)
    assert len(metrika.calls) == 4
    assert [call["filters"] for call in metrika.calls] == [
        "ym:s:lastTrafficSource=='organic'",
        "ym:s:lastTrafficSource=='organic'",
        None,
        None,
    ]

    period = response["meta"]["period"]
    stored = store.load_snapshot("weekly", PROPERTY, f"{period['start']}..{period['end']}")
    assert stored == response["data"]


def test_weekly_report_passes_stored_digest_evidence(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    store.upsert_issue(
        "noindex-on-200",
        "high",
        PROPERTY,
        "https://example.com/a",
        seen_at=utc_now() - timedelta(days=4),
    )
    store.upsert_page(PROPERTY, "https://example.com/a", status=200, index_state="noindex")
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    evidence = builder_capture["digest_evidence"]
    assert evidence["issue_changes"][0]["rule_id"] == "noindex-on-200"
    assert evidence["issue_changes"][0]["state"] == "open"
    assert evidence["issue_changes"][0]["first_seen"]
    assert evidence["pages"][0]["index_state"] == "noindex"
    # No stored indexing event in the window: the input stays absent, not faked as empty.
    assert "indexing_events" not in evidence


def test_weekly_report_passes_stored_indexing_events(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    event_day = (utc_now() - timedelta(days=4)).date().isoformat()
    store.upsert_indexing_event(
        "yandex_webmaster",
        PROPERTY,
        "https://example.com/a",
        "noindex_added",
        event_day,
        detail={"status": "excluded"},
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    [event] = builder_capture["digest_evidence"]["indexing_events"]
    assert event["url"] == "https://example.com/a"
    assert event["event"] == "noindex_added"
    assert event["event_date"] == event_day


def test_weekly_report_passes_stored_cwv_rows(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    day = (utc_now() - timedelta(days=4)).date()
    store.upsert_metric_daily(
        PROPERTY,
        "crux",
        day,
        scope="phone",
        key="https://example.com/blog/1",
        metric="lcp",
        value=3000.0,
    )
    store.upsert_metric_daily(
        PROPERTY,
        "crux",
        day,
        scope="phone",
        key="https://example.com/blog/2",
        metric="cls",
        value=0.08,
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    rows = builder_capture["cwv_rows"]
    assert {row["url"] for row in rows} == {
        "https://example.com/blog/1",
        "https://example.com/blog/2",
    }
    assert {row["device"] for row in rows} == {"phone"}
    assert builder_capture["cwv_limit"] == 5


def test_weekly_report_uses_the_latest_cwv_observation_per_url(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    old = (utc_now() - timedelta(days=6)).date()
    new = (utc_now() - timedelta(days=3)).date()
    for day, value in ((old, 5000.0), (new, 3000.0)):
        store.upsert_metric_daily(
            PROPERTY,
            "crux",
            day,
            scope="phone",
            key="https://example.com/blog/1",
            metric="lcp",
            value=value,
        )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    [row] = [item for item in builder_capture["cwv_rows"] if item["metric"] == "lcp"]
    assert row["p75"] == 3000.0
    assert row["date"] == new.isoformat()


def test_weekly_report_renders_the_cwv_section_with_the_real_builder(store: Store) -> None:
    store.upsert_metric_daily(
        PROPERTY,
        "crux",
        (utc_now() - timedelta(days=4)).date(),
        scope="phone",
        key="https://example.com/blog/1",
        metric="lcp",
        value=3000.0,
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    sections = {section["key"]: section for section in response["data"]["sections"]}
    assert "cwv" in sections
    assert sections["cwv"]["rows"][0]["template"] == "/blog/{id}"
    assert "cwv_p75_worst_page" in response["data"]["limitations"]


def test_weekly_report_omits_cwv_without_url_device_rows(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    store.upsert_metric_daily(
        PROPERTY,
        "crux",
        (utc_now() - timedelta(days=4)).date(),
        scope="origin",
        key="https://example.com",
        metric="lcp",
        value=3000.0,
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert "cwv_rows" not in builder_capture


def test_weekly_report_only_passes_events_inside_the_compared_windows(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    inside = (utc_now() - timedelta(days=4)).date().isoformat()
    store.upsert_indexing_event(
        "yandex_webmaster", PROPERTY, "https://example.com/inside", "indexed", inside
    )
    store.upsert_indexing_event(
        "yandex_webmaster",
        PROPERTY,
        "https://example.com/old",
        "indexed",
        (utc_now() - timedelta(days=40)).date().isoformat(),
    )
    store.upsert_indexing_event(
        "yandex_webmaster",
        PROPERTY,
        "https://example.com/future",
        "indexed",
        (utc_now() + timedelta(days=2)).date().isoformat(),
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    events = builder_capture["digest_evidence"]["indexing_events"]
    assert [event["url"] for event in events] == ["https://example.com/inside"]


def test_weekly_report_caps_indexing_events_and_says_so(
    store: Store,
    builder_capture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(services, "_DIGEST_EVIDENCE_LIMIT", 2)
    for offset in (4, 5, 6):
        store.upsert_indexing_event(
            "yandex_webmaster",
            PROPERTY,
            f"https://example.com/{offset}",
            "noindex_added",
            (utc_now() - timedelta(days=offset)).date().isoformat(),
        )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert len(builder_capture["digest_evidence"]["indexing_events"]) == 2
    assert any(
        limitation.startswith("digest evidence capped at 2 issues")
        for limitation in response["data"]["limitations"]
    )


def test_weekly_report_counts_a_malformed_event_instead_of_guessing(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        store,
        "list_indexing_events",
        lambda **_kwargs: [{"url": None, "event": "noindex_added", "event_date": None}],
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert "digest_evidence_malformed" in response["data"]["limitations"]
    digest = {section["key"]: section for section in response["data"]["sections"]}["digest"]
    assert all(row["cause"] == "unexplained" for row in digest["rows"])


def test_weekly_report_attributes_a_change_to_a_stored_indexing_event(
    store: Store,
) -> None:
    store.upsert_indexing_event(
        "yandex_webmaster",
        PROPERTY,
        "https://example.com/a",
        "noindex_added",
        (utc_now() - timedelta(days=4)).date().isoformat(),
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    digest = {section["key"]: section for section in response["data"]["sections"]}["digest"]
    explained = [row for row in digest["rows"] if row["cause"] == "indexing_event"]
    assert explained
    assert explained[0]["evidence"][0]["reason"] == "noindex_added"
    assert explained[0]["evidence"][0]["kind"] == "indexing_event"


def test_weekly_report_omits_digest_evidence_without_stored_rows(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert "digest_evidence" not in builder_capture
    assert "cwv_rows" not in builder_capture


def test_weekly_report_omits_digest_evidence_without_a_comparison(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    store.upsert_issue(
        "noindex-on-200",
        "high",
        PROPERTY,
        "https://example.com/a",
        seen_at=utc_now() - timedelta(days=4),
    )
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, []])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert "digest_evidence" not in builder_capture
    assert "cwv_rows" not in builder_capture


def test_weekly_report_renders_the_digest_section_with_the_real_builder(
    store: Store,
) -> None:
    store.upsert_issue(
        "noindex-on-200",
        "high",
        PROPERTY,
        "https://example.com/a",
        seen_at=utc_now() - timedelta(days=4),
    )
    store.upsert_page(PROPERTY, "https://example.com/a", status=200, index_state="noindex")
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    sections = {section["key"]: section for section in response["data"]["sections"]}
    assert "digest" in sections
    digest = sections["digest"]
    assert digest["rows"]
    assert any(row["cause"] == "new_crawl_issue" for row in digest["rows"])
    assert digest["total"] >= len(digest["rows"])


def test_weekly_report_skips_engines_with_missing_tokens(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert "yandex_webmaster: token missing" in response["warnings"]
    assert "yandex_metrika: token missing" in response["warnings"]
    assert response["meta"]["sources"] == ["gsc"]
    assert set(builder_capture["current"]) == {"clicks", "impressions", "ctr", "position"}
    assert builder_capture["previous"]["clicks"] == 10.0


def test_weekly_report_passes_current_totals_without_a_previous_window(
    store: Store,
    builder_capture: dict[str, Any],
) -> None:
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, []])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert response["meta"]["complete"] is False
    assert "gsc" in response["meta"]["sources_incomplete"]
    assert "headline delta unavailable" in " ".join(response["meta"]["limitations"])
    # Real current totals reach the builder; the previous side stays empty so
    # the builder emits current-only rows instead of a zero baseline.
    assert builder_capture["current"]["clicks"] == 15.0
    assert builder_capture["current"]["impressions"] == 150.0
    assert builder_capture["previous"] == {}


def test_weekly_report_fallback_without_previous_has_no_invented_baseline(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> list[object]:
        raise AssertionError("compute_delta must not run with a missing side")

    monkeypatch.setattr(services, "_load_weekly_builder", lambda: None)
    monkeypatch.setattr(services, "compute_delta", forbidden)
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, []])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    sections = {section["key"]: section for section in response["data"]["sections"]}
    assert sections["gsc"]["summary"] == "Comparison unavailable: no previous GSC window"
    rows = {row["metric"]: row for row in sections["gsc"]["rows"]}
    assert rows["clicks"]["current"] == 15.0
    for row in rows.values():
        assert row["previous"] is None
        assert row["abs_delta"] is None
        assert row["pct_delta"] is None
        assert row["significant"] is False
        assert row["direction"] == "flat"
        assert row["good"] is None
    assert "0.0%" not in sections["gsc"]["summary"]


def test_weekly_report_falls_back_when_builders_are_missing(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(services, "_load_weekly_builder", lambda: None)
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert any("report builders: unavailable" in warning for warning in response["warnings"])
    assert response["data"]["kind"] == "weekly"
    assert response["data"]["sections"]
    assert response["data"]["headline"]


def test_weekly_report_send_false_does_not_touch_delivery(
    store: Store,
    builder_capture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(self: SeoService, report: object, warnings: list[str]) -> bool:
        raise AssertionError("delivery must not be called when send=False")

    monkeypatch.setattr(SeoService, "_deliver_report", forbidden)
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report(send=False)

    assert response["ok"] is True
    assert response["meta"]["sent"] is False
    assert "delivery:" not in " ".join(response["warnings"])


def test_weekly_report_send_true_without_delivery_warns(
    store: Store,
    builder_capture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report(send=True)

    assert response["ok"] is True
    assert response["meta"]["sent"] is False
    assert "delivery: no channel configured" in response["warnings"]


def test_weekly_report_send_true_delivers_when_available(
    store: Store,
    builder_capture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivered: list[object] = []

    def fake_deliver_report(self: SeoService, report: object, warnings: list[str]) -> bool:
        delivered.append(report)
        return True

    monkeypatch.setattr(SeoService, "_deliver_report", fake_deliver_report)
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report(send=True)

    assert response["ok"] is True
    assert response["meta"]["sent"] is True
    assert len(delivered) == 1
    assert "delivery:" not in " ".join(response["warnings"])


def test_weekly_report_without_store_warns_and_returns_report(
    builder_capture: dict[str, Any],
) -> None:
    service = SeoService(
        _config(),
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert "store: not configured; snapshot was not saved" in response["warnings"]
    assert "snapshot_hash" not in response["meta"]


def test_weekly_report_meta_keeps_zh_locale(builder_capture: dict[str, Any]) -> None:
    service = SeoService(
        _config(locale="zh"),
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )

    response = service.weekly_report()

    assert response["ok"] is True
    assert response["meta"]["locale"] == "zh"
    assert response["data"]["kind"] == "weekly"


def test_deliver_report_passes_locale_to_channels(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lv24_seo.report import delivery

    config = _config(locale="zh")
    config.report.email = EmailConfig(
        enabled=True,
        to=["owner@example.com"],
        email_from="seo@example.com",
        smtp_host="smtp.example.com",
    )
    config.report.telegram = TelegramConfig(enabled=True, chat_id="123")
    captured: dict[str, Any] = {}

    def fake_deliver(report: Report, **kwargs: Any) -> list[Any]:
        captured.update(kwargs)
        return []

    monkeypatch.setattr(delivery, "deliver", fake_deliver)
    service = SeoService(config, store=store, secrets=_secrets())
    warnings: list[str] = []

    sent = service._deliver_report(_report_for_delivery(), warnings)

    assert sent is False
    assert warnings == []
    assert captured["locale"] == "zh"
    assert captured["email"].locale == "zh"
    assert captured["telegram"].locale == "zh"


def _report_for_delivery() -> Report:
    return Report(
        kind="weekly",
        property_id=PROPERTY,
        period_start="2026-11-01",
        period_end="2026-11-07",
        headline="clicks +12%",
        sections=[ReportSection(key="gsc", title="GSC", summary="", rows=[])],
        generated_at="2026-11-10T00:00:00+00:00",
    )


# -- crawl -----------------------------------------------------------------------------------

ROOT_HTML = b"""\
<html><head>
<title>Home</title>
<link rel="canonical" href="https://example.com/">
<meta name="robots" content="noindex">
</head><body><a href="/about">About</a></body></html>
"""

ABOUT_HTML = b"""\
<html><head>
<title>About</title>
<link rel="canonical" href="https://example.com/about">
</head><body>About us</body></html>
"""


class FakeFetcher:
    instances: ClassVar[list[FakeFetcher]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.closed = False
        FakeFetcher.instances.append(self)

    def fetch_robots(self, base_url: str) -> RobotsPolicy:
        return RobotsPolicy(disallow=[], allow=[], sitemaps=[])

    def fetch(self, url: str) -> FetchResult:
        if url == BASE_URL:
            return FetchResult(
                url=url,
                status=200,
                final_url=url,
                headers={"Content-Type": "text/html; charset=utf-8"},
                body=ROOT_HTML,
            )
        if url == "https://example.com/about":
            return FetchResult(
                url=url,
                status=200,
                final_url=url,
                headers={"Content-Type": "text/html; charset=utf-8"},
                body=ABOUT_HTML,
            )
        return FetchResult(url=url, status=404, final_url=url, error=None)

    def close(self) -> None:
        self.closed = True


def test_crawl_and_store_persists_pages_issues_and_run(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeFetcher.instances.clear()
    monkeypatch.setattr(services, "Fetcher", FakeFetcher)
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(),
    )

    response = service.crawl_and_store(start_url=BASE_URL, max_urls=5)

    assert response["ok"] is True
    assert response["data"]["summary"]["urls"] == 2
    assert response["data"]["summary"]["fetched"] == 2
    assert response["data"]["graph"]["nodes"] == 2
    assert response["data"]["graph"]["edges"] == 1
    rule_ids = {issue["rule_id"] for issue in response["data"]["issues"]}
    assert "noindex-on-200" in rule_ids
    assert response["meta"]["pages_stored"] == 2
    assert response["meta"]["issues_stored"] == len(response["data"]["issues"])
    coverage = response["data"]["sitemap_coverage"]
    assert set(coverage) >= {"buckets", "counts", "complete", "limitations", "truncated"}
    if coverage["sitemap_urls"] == 0:
        assert coverage["complete"] is False
        assert "empty, not clean" in coverage["limitations"][0]

    pages = store.list_pages(PROPERTY)
    assert {page["url"] for page in pages} == {
        "https://example.com/",
        "https://example.com/about",
    }
    stored_issues = store.list_issues(PROPERTY)
    assert any(issue["rule_id"] == "noindex-on-200" for issue in stored_issues)
    runs = store.conn.execute("SELECT kind, status FROM runs").fetchall()
    assert [(row["kind"], row["status"]) for row in runs] == [("crawl", "ok")]
    assert FakeFetcher.instances[0].closed is True


def test_crawl_observations_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "Fetcher", FakeFetcher)
    service = SeoService(_config(), secrets=_secrets())
    normal = service.crawl_and_store(start_url=BASE_URL, max_urls=5)
    assert "observations" not in normal["data"]
    exported = service.crawl_and_store(start_url=BASE_URL, max_urls=5, include_observations=True)
    evidence = exported["data"]["observations"]
    assert evidence["profile"] == "crawl_observations_v1"
    rows = {row["url"]: row for row in evidence["pages"]}
    assert rows[BASE_URL]["headings"] == ["Home"]
    assert rows[BASE_URL]["links"] == ["https://example.com/about"]


def test_crawl_and_store_requires_a_start_url() -> None:
    service = SeoService(
        _config(base_url=""),
        secrets=_secrets(),
    )

    response = service.crawl_and_store()

    assert response["ok"] is False
    assert response["error"]["code"] == INVALID_INPUT


def test_crawl_and_store_without_store_still_returns_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(services, "Fetcher", FakeFetcher)
    service = SeoService(_config(), secrets=_secrets())

    response = service.crawl_and_store(start_url=BASE_URL, max_urls=2)

    assert response["ok"] is True
    assert response["meta"]["pages_stored"] == 0
    assert "store: not configured; crawl results were not persisted" in response["warnings"]


def test_crawl_title_length_uses_configured_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    title = "x" * 65
    body = f"<html><head><title>{title}</title></head><body>Page</body></html>".encode()

    class LongTitleFetcher(FakeFetcher):
        def fetch(self, url: str) -> FetchResult:
            return FetchResult(
                url=url,
                status=200,
                final_url=url,
                headers={"Content-Type": "text/html; charset=utf-8"},
                body=body,
            )

    monkeypatch.setattr(services, "Fetcher", LongTitleFetcher)

    def title_length_issues(title_max_length: int) -> list[dict[str, Any]]:
        service = SeoService(
            _config(title_max_length=title_max_length),
            secrets=_secrets(),
        )
        response = service.crawl_and_store(start_url=BASE_URL, max_urls=1)
        assert response["ok"] is True
        return [issue for issue in response["data"]["issues"] if issue["rule_id"] == "title-length"]

    assert title_length_issues(70) == []
    assert [issue["detail"]["length"] for issue in title_length_issues(60)] == [65]


def test_crawl_csp_style_attr_exception_reaches_the_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csp = "default-src 'self'; style-src 'self' 'nonce-abc'; style-src-attr 'unsafe-inline'"
    headers = {
        "Content-Type": "text/html; charset=utf-8",
        "Strict-Transport-Security": "max-age=31536000",
        "Content-Security-Policy": csp,
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "geolocation=()",
    }
    body = b"<html><head><title>Page</title></head><body>Page</body></html>"

    class CspFetcher(FakeFetcher):
        def fetch(self, url: str) -> FetchResult:
            return FetchResult(
                url=url,
                status=200,
                final_url=url,
                headers=headers,
                body=body,
            )

    monkeypatch.setattr(services, "Fetcher", CspFetcher)

    def csp_issues(allow_style_attr_inline: bool) -> list[dict[str, Any]]:
        service = SeoService(
            _config(csp_allow_style_attr_inline=allow_style_attr_inline),
            secrets=_secrets(),
        )
        response = service.crawl_and_store(start_url=BASE_URL, max_urls=1)
        assert response["ok"] is True
        return [
            issue
            for issue in response["data"]["issues"]
            if issue["rule_id"] == "security-headers"
            and issue["detail"]["header"] == "content-security-policy"
        ]

    assert [issue["detail"]["status"] for issue in csp_issues(False)] == ["weak"]
    assert csp_issues(True) == []


def test_combined_meta_total_is_unknown_unless_every_dataset_reports_one() -> None:
    from lv24_seo.services import _combined_result_meta

    def result(total: int | None) -> ProviderResult[dict[str, Any]]:
        return ProviderResult(
            source="gsc",
            property_id="sc-domain:example.com",
            fetched_at=utc_now(),
            data_age_days=2,
            rows=[],
            total=total,
        )

    assert _combined_result_meta([result(None), result(None)], source="gsc")["total"] is None
    assert _combined_result_meta([result(5), result(None)], source="gsc")["total"] is None
    assert _combined_result_meta([result(5), result(0)], source="gsc")["total"] == 5
    assert _combined_result_meta([], source="gsc")["total"] is None


@pytest.mark.parametrize("count", [0, 200, 201, 215])
def test_weekly_issue_coverage_distinguishes_cap_from_observed(store: Store, count: int) -> None:
    with store.atomic():
        for i in range(count):
            store.upsert_issue("test-rule", "high", PROPERTY, f"https://example.com/{i}")
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )
    response = service.weekly_report()
    assert response["ok"]
    capped = count > 200
    assert response["meta"]["issues_coverage"] == {
        "status": "capped" if capped else "observed",
        "observed": min(count, 200),
        "minimum_total": min(count, 201),
    }
    issues = next(s for s in response["data"]["sections"] if s["key"] == "issues")
    assert sum(row["count"] for row in issues["rows"]) == min(count, 200)
    if capped:
        assert response["meta"]["truncated"]
        assert not response["meta"]["complete"]
        assert issues["truncated"]
        assert issues["summary"].startswith("At least 201")
        assert any(
            "severity counts are incomplete" in limit for limit in response["data"]["limitations"]
        )
    elif count == 0:
        assert "crawl coverage is not established" in issues["summary"]
    else:
        assert not issues.get("truncated")


def test_weekly_issue_read_failure_is_unavailable_not_clean(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("injected issue read failure")

    monkeypatch.setattr(store, "list_issues", fail)
    service = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    )
    response = service.weekly_report()
    assert response["ok"]
    assert not response["meta"]["complete"]
    assert response["meta"]["issues_coverage"] == {
        "status": "unavailable",
        "observed": None,
        "minimum_total": None,
    }
    issues = next(s for s in response["data"]["sections"] if s["key"] == "issues")
    assert issues["rows"] == []
    assert issues["summary"] == "Stored issue evidence unavailable"
    assert any("stored issues unavailable" in limit for limit in response["data"]["limitations"])


def test_weekly_gsc_snapshot_links_four_exact_observations(store: Store) -> None:
    client = FakeGscClient([GSC_CURRENT, GSC_PREVIOUS, GSC_CURRENT, GSC_PREVIOUS])
    service = SeoService(
        _config(), store=store, secrets=_secrets(gsc="gsc"), clients={"gsc": client}
    )
    response = service.weekly_report()
    assert response["ok"]
    evidence = response["data"]["gsc_evidence"]
    assert evidence == response["meta"]["gsc_evidence"]
    assert [entry["role"] for entry in evidence] == [
        "headline_current",
        "headline_previous",
        "query_page_current",
        "query_page_previous",
    ]
    assert len({entry["collection_id"] for entry in evidence}) == 4
    assert evidence[0]["dataset_id"] == evidence[1]["dataset_id"]
    assert evidence[2]["dataset_id"] == evidence[3]["dataset_id"]
    assert evidence[0]["dataset_id"] != evidence[2]["dataset_id"]
    for entry, call in zip(evidence, client.calls, strict=True):
        assert entry["status"] == "stored"
        observed = store.get_gsc_collection(entry["collection_id"])
        assert observed is not None
        assert observed["dataset_id"] == entry["dataset_id"]
        assert observed["start"] == call["start_date"].isoformat()
        assert observed["end"] == call["end_date"].isoformat()
        assert observed["metadata"]["requested_dimensions"] == list(call["dimensions"])
        assert observed["metadata"]["row_cap"] == call["max_rows"]
        assert observed["coverage"] == "provider_limited"
        assert observed["rows"] == client.responses[client.calls.index(call)]
    period = response["meta"]["period"]
    assert (
        store.load_snapshot("weekly", PROPERTY, f"{period['start']}..{period['end']}")
        == response["data"]
    )
    assert store.conn.execute("SELECT COUNT(*) FROM metric_daily").fetchone()[0] == 0
    assert store.conn.execute("SELECT COUNT(*) FROM metric_windows").fetchone()[0] == 0


@pytest.mark.parametrize("failed_index", [0, 1, 2, 3])
def test_weekly_gsc_partial_failure_retains_prior_observations(
    store: Store, monkeypatch: pytest.MonkeyPatch, failed_index: int
) -> None:
    client = FakeGscClient([GSC_CURRENT, GSC_PREVIOUS, GSC_CURRENT, GSC_PREVIOUS])
    original = client.search_analytics

    def fail_at(**kwargs: Any) -> Any:
        if len(client.calls) == failed_index:
            raise SeoError(code=QUOTA_EXCEEDED, message="injected failure")
        return original(**kwargs)

    monkeypatch.setattr(client, "search_analytics", fail_at)
    response = SeoService(
        _config(), store=store, secrets=_secrets(gsc="gsc"), clients={"gsc": client}
    ).weekly_report()
    assert response["ok"]
    evidence = response["data"]["gsc_evidence"]
    assert [row["status"] for row in evidence] == (
        ["stored"] * failed_index + ["failed"] + ["not_attempted"] * (3 - failed_index)
    )
    assert "gsc" in response["meta"]["sources_failed"]
    assert not response["meta"]["complete"]
    assert store.conn.execute("SELECT COUNT(*) FROM gsc_collections").fetchone()[0] == failed_index
    assert all("collection_id" not in row for row in evidence[failed_index:])


def test_weekly_gsc_storage_failure_is_not_a_fake_collection(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**kwargs: Any) -> str:
        raise RuntimeError("injected storage failure")

    monkeypatch.setattr(store, "record_gsc_collection", fail)
    response = SeoService(
        _config(),
        store=store,
        secrets=_secrets(gsc="gsc"),
        clients={"gsc": FakeGscClient([GSC_CURRENT, GSC_PREVIOUS])},
    ).weekly_report()
    assert response["ok"]
    assert not response["meta"]["complete"]
    assert len(response["data"]["gsc_evidence"]) == 4
    assert all(
        row["status"] == "unavailable" and "collection_id" not in row
        for row in response["data"]["gsc_evidence"]
    )
    assert (
        "gsc: one or more observed collections could not be persisted"
        in response["data"]["limitations"]
    )


def test_weekly_service_refuses_delivery_without_durable_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lv24_seo.report import delivery

    config = _config()
    config.report.telegram = TelegramConfig(enabled=True, chat_id="123")
    monkeypatch.setattr(
        delivery, "deliver", lambda *_args, **_kwargs: pytest.fail("unsafe delivery")
    )
    warnings: list[str] = []
    assert not SeoService(config, secrets=_secrets())._deliver_report(
        _report_for_delivery(), warnings
    )
    assert warnings == ["delivery: durable workspace ledger unavailable; report not sent"]


def _technical_policy_file(tmp_path, *, indexability="noindex", target=None):
    path = tmp_path / "policy.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "origin": "https://example.com",
                "pages": [
                    {
                        "url": BASE_URL,
                        "expected_indexability": indexability,
                        "canonical_behavior": "target" if target else "any",
                        "canonical_target": target,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_crawl_policy_suppresses_only_matching_observed_findings(tmp_path, store, monkeypatch):
    class IntentionalFetcher(FakeFetcher):
        def fetch(self, url):
            result = super().fetch(url)
            if url == BASE_URL:
                result.body = ROOT_HTML.replace(
                    b'href="https://example.com/"', b'href="https://example.com/about"'
                )
            return result

    monkeypatch.setattr(services, "Fetcher", IntentionalFetcher)
    service = SeoService(_config(), store=store, secrets=_secrets())
    normal = service.crawl_and_store(max_urls=5)
    assert normal["ok"]
    assert "finding_observations" not in normal["data"]
    rules = {r["rule_id"] for r in normal["data"]["issues"]}
    assert {"noindex-on-200", "canonical-mismatch"} <= rules
    historical = {
        row["id"]: row["state"]
        for row in store.list_issues(PROPERTY, state=None)
        if row["rule_id"] in {"noindex-on-200", "canonical-mismatch"}
    }
    policy = _technical_policy_file(tmp_path, target=BASE_URL + "about")
    current = service.crawl_and_store(max_urls=5, page_policy=policy)
    assert current["ok"], current
    assert not (
        {"noindex-on-200", "canonical-mismatch"} & {r["rule_id"] for r in current["data"]["issues"]}
    )
    evidence = current["data"]["finding_observations"]
    assert evidence["scope_complete"] is True
    assert evidence["rows"][0]["observations"] == {
        "noindex-on-200": "suppressed",
        "canonical-mismatch": "suppressed",
    }
    assert evidence["rows"][0]["policy_checks"] == {
        "indexability": "observed",
        "canonical": "observed",
    }
    saved = store.conn.execute(
        "SELECT stats_json FROM runs WHERE id = ?", (current["meta"]["finding_run_id"],)
    ).fetchone()
    assert json.loads(saved[0])["finding_observations"] == evidence
    assert historical == {
        row["id"]: row["state"]
        for row in store.list_issues(PROPERTY, state=None)
        if row["id"] in historical
    }


def test_crawl_policy_does_not_suppress_ambiguous_html_or_mismatch(tmp_path, store, monkeypatch):
    class AmbiguousFetcher(FakeFetcher):
        def fetch(self, url):
            result = super().fetch(url)
            if url == BASE_URL:
                result.body = ROOT_HTML.replace(b"</body></html>", b"")
            return result

    monkeypatch.setattr(services, "Fetcher", AmbiguousFetcher)
    service = SeoService(_config(), store=store, secrets=_secrets())
    result = service.crawl_and_store(max_urls=5, page_policy=_technical_policy_file(tmp_path))
    assert result["ok"], result
    assert any(r["rule_id"] == "noindex-on-200" for r in result["data"]["issues"])
    evidence = result["data"]["finding_observations"]
    assert evidence["scope_complete"] is False
    assert evidence["rows"][0]["policy_checks"]["indexability"] == "unknown"
    assert evidence["rows"][0]["observations"]["noindex-on-200"] == "not_evaluated"
    assert result["meta"]["truncated"]


def test_crawl_finding_lifecycle_real_runs(tmp_path, store, monkeypatch):
    monkeypatch.setattr(services, "Fetcher", FakeFetcher)
    service = SeoService(_config(), store=store, secrets=_secrets())
    first = service.crawl_and_store(max_urls=5, include_finding_observations=True)
    assert first["ok"], first
    assert first["data"]["finding_observations"]["scope_complete"] is True
    a = first["meta"]["finding_run_id"]

    class FixedFetcher(FakeFetcher):
        def fetch(self, url):
            result = super().fetch(url)
            if url == BASE_URL:
                result.body = ROOT_HTML.replace(b'content="noindex"', b'content="index"')
            return result

    monkeypatch.setattr(services, "Fetcher", FixedFetcher)
    partial = service.crawl_and_store(max_urls=1, include_finding_observations=True)
    assert partial["ok"], partial
    b = partial["meta"]["finding_run_id"]
    assert partial["data"]["finding_observations"]["scope_complete"] is False
    db = tmp_path / "seo.db"
    before = compare_finding_runs(db, a, b, strict=True)
    assert before["data"]["counts"]["not_observed"] == 1
    assert before["data"]["counts"]["resolved"] == 0
    assert before["meta"]["truncated"]

    fixed = service.crawl_and_store(max_urls=5, include_finding_observations=True)
    assert fixed["ok"], fixed
    c = fixed["meta"]["finding_run_id"]
    assert fixed["data"]["finding_observations"]["scope_complete"] is True
    after = compare_finding_runs(db, a, c, strict=True)
    assert after["data"]["counts"]["resolved"] == 1
    assert not after["meta"]["truncated"]
    assert compare_finding_runs(db, a, c, strict=True) == after
    # This is a projection; no issue state is closed by a read operation.
    assert any(
        r["rule_id"] == "noindex-on-200" and r["state"] == "open"
        for r in store.list_issues(PROPERTY, state=None)
    )

    monkeypatch.setattr(services, "Fetcher", FakeFetcher)
    again = service.crawl_and_store(max_urls=5, include_finding_observations=True)
    d = again["meta"]["finding_run_id"]
    assert compare_finding_runs(db, c, d)["data"]["counts"]["regressed"] == 1
    assert compare_finding_runs(db, a, d)["data"]["counts"]["still_present"] == 1

    # A changed policy cannot retrospectively resolve an observed finding.
    scoped = service.crawl_and_store(max_urls=5, page_policy=_technical_policy_file(tmp_path))
    with pytest.raises(SeoError, match="same scope and policy"):
        compare_finding_runs(db, d, scoped["meta"]["finding_run_id"])

    # A digest-consistent but contradictory observation is also rejected.
    saved = store.conn.execute("SELECT stats_json FROM runs WHERE id = ?", (c,)).fetchone()
    stats = json.loads(saved[0])
    ev = stats["finding_observations"]
    ev["rows"][0]["noindex"] = True
    ev["sha256"] = fingerprint({k: v for k, v in ev.items() if k != "sha256"})
    store.conn.execute("UPDATE runs SET stats_json = ? WHERE id = ?", (json.dumps(stats), c))
    store.conn.commit()
    with pytest.raises(SeoError, match="cannot read valid stored"):
        compare_finding_runs(db, a, c)


def test_invalid_policy_rejected_before_fetch(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid policy must not construct a fetcher")

    monkeypatch.setattr(services, "Fetcher", forbidden)
    path = tmp_path / "bad.json"
    path.write_text(
        '{"version":1,"origin":"https://elsewhere.example","pages":[]}', encoding="utf-8"
    )
    result = SeoService(_config(), secrets=_secrets()).crawl_and_store(page_policy=path)
    assert result["ok"] is False
    assert result["error"]["code"] == INVALID_INPUT
