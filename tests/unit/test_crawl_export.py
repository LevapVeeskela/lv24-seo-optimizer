"""Crawler exports only bounded current observations; unavailable rows remain null."""

from lv24_seo.analysis.crawl_export import export_observations
from lv24_seo.crawl.models import PageData

SITE = "https://example.com"


def page(path, **kwargs):
    url = SITE + path
    defaults = {
        "url": url,
        "final_url": url,
        "status": 200,
        "headers": {"Content-Type": "text/html; charset=utf-8"},
    }
    defaults.update(kwargs)
    return PageData(**defaults)


def test_current_observations_and_unvisited_sitemap():
    result = export_observations(
        SITE,
        [
            page(
                "/",
                title="Home",
                headings=[{"level": 2, "text": "Technical SEO"}],
                links=[SITE + "/a#x", SITE + "/a#y"],
            ),
            page("/blocked", error="robots_blocked", status=0),
            page("/redirect", final_url=SITE + "/a"),
            page("/a"),
        ],
        [SITE + "/unvisited"],
        crawl_incomplete=True,
    )
    rows = {row["url"]: row for row in result["pages"]}
    assert rows[SITE + "/"]["headings"] == ["Home", "Technical SEO"]
    assert rows[SITE + "/"]["links"] == [SITE + "/a"]
    assert rows[SITE + "/a"]["headings"] == []
    for path in ("/blocked", "/redirect", "/unvisited"):
        assert rows[SITE + path]["headings"] is None
        assert rows[SITE + path]["links"] is None
    assert result["counts"]["unknown"] == 3
    assert result["truncated"] is True
    assert len(result["sha256"]) == 64


def test_caps_and_duplicate_identity():
    result = export_observations(
        SITE,
        [
            page("/a", title="x" * 301),
            page("/b", links=[SITE + "/" + str(i) for i in range(1001)]),
            page("/c"),
            page("/c#fragment"),
            page("/d", headers={"Content-Type": "application/json"}),
        ],
        [],
        crawl_incomplete=False,
    )
    rows = {row["url"]: row for row in result["pages"]}
    assert rows[SITE + "/a"]["headings"] is None
    assert rows[SITE + "/b"]["links"] is None
    assert rows[SITE + "/c"]["state"] == "duplicate_observation"
    assert rows[SITE + "/d"]["headings"] is None
    assert result["counts"]["unknown"] == 4


def test_page_cap():
    result = export_observations(
        SITE, [], [SITE + "/" + str(i) for i in range(501)], crawl_incomplete=False
    )
    assert result["counts"] == {"exported": 500, "unknown": 500, "omitted": 1}
    assert result["truncated"] is True
