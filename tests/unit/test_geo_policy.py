import httpx
import pytest

from lv24_seo.analysis.geo import AGENTS, inspect_geo
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.fetcher import Fetcher


def run(robots, llms=None):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        assert request.headers["user-agent"].startswith("lv24-seo/")
        if request.url.path == "/robots.txt":
            return robots
        assert request.url.path == "/llms.txt" and llms is not None
        return llms

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.216.34"]
    ) as fetcher:
        result = inspect_geo("https://example.com", fetcher=fetcher, strict=True)
    return result, paths


def response(status, text="", mime="text/plain"):
    return httpx.Response(status, text=text, headers={"content-type": mime})


def test_observed():
    result, paths = run(
        response(
            200,
            "User-agent: GPTBot\nDisallow: /\nAllow: /llms.txt\n"
            "User-agent: *\nDisallow: /private\n",
        ),
        response(200, "# Example\n## Docs\n- [Guide](https://example.com/guide)\n"),
    )
    assert paths == ["/robots.txt", "/llms.txt"]
    data = result["data"]
    assert len(data["agents"]) == len(AGENTS)
    gpt = next(row for row in data["agents"] if row["agent"] == "GPTBot")
    assert gpt["paths"] == {"/": "disallowed", "/llms.txt": "allowed", "/sitemap.xml": "disallowed"}
    assert data["llms_txt"]["heading_present"] is True
    assert data["llms_txt"]["list_link_count"] == 1
    assert envelope_exit_code(result) == 0


@pytest.mark.parametrize(
    "robots",
    [
        response(503),
        response(403),
        response(200, "<html>challenge</html>", "text/html"),
        response(200, "access denied"),
        httpx.Response(200, content=b"\xff", headers={"content-type": "text/plain"}),
        httpx.Response(302, headers={"location": "https://other.example/robots.txt"}),
    ],
)
def test_unknown(robots):
    result, paths = run(robots)
    assert paths == ["/robots.txt"]
    assert all(v == "unknown" for row in result["data"]["agents"] for v in row["paths"].values())
    assert result["data"]["llms_txt"]["state"] == "not_attempted"
    assert envelope_exit_code(result) == 5


@pytest.mark.parametrize("rule", ["Disallow: /llms.txt", "Crawl-delay: 600"])
def test_respect_own_policy(rule):
    result, paths = run(response(200, f"User-agent: *\n{rule}"))
    assert paths == ["/robots.txt"]
    assert result["data"]["llms_txt"]["state"] == "not_attempted"


def test_absent():
    result, paths = run(response(404), response(404))
    assert paths == ["/robots.txt", "/llms.txt"]
    assert result["data"]["robots"]["state"] == "absent"
    assert result["data"]["llms_txt"]["state"] == "absent"
    assert envelope_exit_code(result) == 0


@pytest.mark.parametrize(
    "site", ["https://example.com/path", "file:///tmp/x", "https://user:pass@example.com"]
)
def test_origin_only(site):
    with pytest.raises(SeoError):
        inspect_geo(site)


def test_private_origin_never_reaches_transport():
    def handler(request):
        pytest.fail("private address must never reach HTTP transport")

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=lambda _: ["127.0.0.1"]
    ) as fetcher:
        result = inspect_geo("http://example.test", fetcher=fetcher, strict=True)
    assert result["meta"]["request_count"] == 0
    assert result["meta"]["data_age_days"] is None
    assert result["data"]["robots"]["state"] == "unknown"
    assert result["data"]["llms_txt"]["state"] == "not_attempted"


def test_cli_envelope_and_strict_exit(monkeypatch):
    import json

    from typer.testing import CliRunner

    from lv24_seo.cli import geo_cmd, main

    result, _ = run(response(403))
    monkeypatch.setattr(geo_cmd, "inspect_geo", lambda site, strict: result)
    call = CliRunner().invoke(
        main.app, ["geo", "policy", "--site", "https://example.com", "--strict", "--json"]
    )
    assert call.exit_code == 5
    assert json.loads(call.stdout) == result
