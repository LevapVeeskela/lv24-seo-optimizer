"""Offline topology retains the distinction between absent and unknown links."""

import hashlib
import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.crawl_export import export_observations
from lv24_seo.analysis.orphan_topology import MAX_BYTES, inspect_orphans
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.models import PageData

SITE = "https://example.com"


def page(path, links=(), **kw):
    url = SITE + path
    args = {
        "url": url,
        "final_url": url,
        "status": 200,
        "headers": {"Content-Type": "text/html"},
        "links": [SITE + target for target in links],
    }
    args.update(kw)
    return PageData(**args)


def run(tmp_path, data, root="/", *extra):
    manifest = tmp_path / "observations.json"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    return CliRunner().invoke(
        app,
        [
            "geo",
            "orphans",
            "--observations",
            str(manifest),
            "--root",
            SITE + root,
            "--strict",
            "--json",
            *extra,
        ],
    )


def resign(data):
    raw = {k: v for k, v in data.items() if k != "sha256"}
    data["sha256"] = hashlib.sha256(
        json.dumps(raw, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def test_complete_export_distinguishes_orphans_and_disconnected_cycle(tmp_path):
    data = export_observations(
        SITE,
        [
            page("/", ["/a", "/a#duplicate"]),
            page("/a"),
            page("/orphan", ["/orphan"]),
            page("/b", ["/c"]),
            page("/c", ["/b"]),
        ],
        [],
        crawl_incomplete=False,
    )
    result = run(tmp_path, data)
    assert result.exit_code == 0, result.output
    p = json.loads(result.stdout)
    rows = {r["url"]: r for r in p["data"]["pages"]}
    assert rows[SITE + "/"]["reachability"] == "root"
    assert rows[SITE + "/a"]["observed_inbound"] == 1
    assert rows[SITE + "/a"]["depth"] == 1
    assert rows[SITE + "/orphan"]["classification"] == "orphan_candidate"
    assert rows[SITE + "/b"]["classification"] == "disconnected_candidate"
    assert rows[SITE + "/c"]["classification"] == "disconnected_candidate"
    assert p["data"]["site_wide_complete"] is False
    assert p["data"]["coverage"]["negative_evidence_complete"] is True


def test_partial_export_preserves_positive_evidence_but_not_negative(tmp_path):
    data = export_observations(
        SITE,
        [page("/", ["/a"]), page("/a"), page("/maybe")],
        [SITE + "/unvisited"],
        crawl_incomplete=True,
    )
    result = run(tmp_path, data)
    assert result.exit_code == 5, result.output
    p = json.loads(result.stdout)
    rows = {r["url"]: r for r in p["data"]["pages"]}
    assert rows[SITE + "/a"]["reachability"] == "observed_reachable"
    assert rows[SITE + "/maybe"]["classification"] == "unknown"
    assert rows[SITE + "/unvisited"]["classification"] == "unknown"
    assert p["data"]["coverage"]["negative_evidence_complete"] is False


def test_unlisted_internal_target_invalidates_negative_evidence(tmp_path):
    data = export_observations(
        SITE, [page("/", ["/unlisted"]), page("/maybe")], [], crawl_incomplete=False
    )
    result = run(tmp_path, data)
    assert result.exit_code == 5
    p = json.loads(result.stdout)
    assert p["data"]["coverage"]["unlisted_internal_targets"] == 1
    assert p["data"]["counts"]["orphan_candidates"] == 0


def test_missing_root_never_falls_back(tmp_path):
    data = export_observations(SITE, [page("/a")], [], crawl_incomplete=False)
    result = run(tmp_path, data)
    assert result.exit_code == 5
    p = json.loads(result.stdout)
    assert p["data"]["coverage"]["root_observed"] is False
    assert p["data"]["pages"][0]["classification"] == "unknown"


@pytest.mark.parametrize("kind", ["hash", "count", "duplicate", "state", "origin"])
def test_invalid_export_fails_closed(tmp_path, kind):
    data = export_observations(SITE, [page("/")], [], crawl_incomplete=False)
    if kind == "hash":
        data["pages"][0]["links"].append(SITE + "/x")
    elif kind == "count":
        data["counts"]["unknown"] = 1
    elif kind == "duplicate":
        data["pages"].append(data["pages"][0])
        data["counts"]["exported"] = 2
    elif kind == "state":
        data["pages"][0]["state"] = "unobserved"
    else:
        data["pages"][0]["url"] = "https://elsewhere.example/"
    if kind != "hash":
        resign(data)
    result = run(tmp_path, data)
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["ok"] is False


def test_partial_heading_observation_retains_link_path_to_unvisited_target(tmp_path):
    data = export_observations(
        SITE,
        [page("/", ["/unvisited"], title="x" * 301), page("/maybe")],
        [SITE + "/unvisited"],
        crawl_incomplete=False,
    )
    result = run(tmp_path, data)
    assert result.exit_code == 5
    p = json.loads(result.stdout)["data"]
    rows = {r["url"]: r for r in p["pages"]}
    assert p["coverage"]["root_observed"] is True
    assert rows[SITE + "/unvisited"]["links_observed"] is False
    assert rows[SITE + "/unvisited"]["observed_inbound"] == 1
    assert rows[SITE + "/unvisited"]["reachability"] == "observed_reachable"
    assert rows[SITE + "/maybe"]["inbound_state"] == "unknown"
    assert p["counts"]["root"] == 1
    assert (
        sum(
            p["counts"][key]
            for key in (
                "root",
                "reachable",
                "orphan_candidates",
                "disconnected_candidates",
                "unknown",
            )
        )
        == p["counts"]["pages"]
    )


def test_cross_origin_links_and_query_variants(tmp_path):
    data = export_observations(
        SITE,
        [
            page("/", links=[]),
            page("/a?x=1"),
            page("/a?x=2"),
        ],
        [],
        crawl_incomplete=False,
    )
    data["pages"][0]["links"] = [SITE + "/a?x=1", "http://example.com/a?x=2"]
    resign(data)
    result = run(tmp_path, data)
    assert result.exit_code == 0
    p = json.loads(result.stdout)["data"]
    rows = {r["url"]: r for r in p["pages"]}
    assert p["counts"]["external_link_entries"] == 1
    assert rows[SITE + "/a?x=1"]["classification"] == "reachable"
    assert rows[SITE + "/a?x=2"]["classification"] == "orphan_candidate"
    assert run(tmp_path, data).stdout == result.stdout


def test_export_limits_and_invalid_root():
    empty = export_observations(SITE, [], [], crawl_incomplete=False)
    payload = inspect_orphans(json.dumps(empty).encode(), SITE + "/", strict=True)
    assert payload["meta"]["truncated"] is True
    assert payload["data"]["pages"] == []
    with pytest.raises(SeoError, match="origin"):
        inspect_orphans(json.dumps(empty).encode(), "https://other.example/")
    with pytest.raises(SeoError, match="2000000"):
        inspect_orphans(b" " * (MAX_BYTES + 1), SITE + "/")
    with pytest.raises(SeoError, match="invalid native"):
        inspect_orphans(b'{"profile":1,"profile":2}', SITE + "/")


def test_export_omissions_cannot_produce_negative_evidence(tmp_path):
    data = export_observations(
        SITE,
        [page("/"), page("/maybe")],
        [SITE + "/missing/" + str(i) for i in range(500)],
        crawl_incomplete=False,
    )
    result = run(tmp_path, data)
    assert result.exit_code == 5
    p = json.loads(result.stdout)["data"]
    assert p["coverage"]["omitted_observations"] == 2
    assert p["counts"]["orphan_candidates"] == 0
