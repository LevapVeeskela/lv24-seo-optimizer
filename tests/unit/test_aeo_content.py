"""Offline structural evidence; no quality score or citation claim."""

import hashlib
import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.aeo import MAX_BYTES, MAX_DEPTH, inspect_content, inspect_content_file
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError


def test_literal_sibling_pairs_and_citation_markup():
    html = (
        "<main><h2>What is <em>SEO</em>?</h2><p>An answer.</p>"
        "<h3>Как это работает?</h3>\n<!-- comment --><p>Описание.</p>"
        "<h4>为什么\uff1f</h4><p>答案。</p>"
        "<ul><li>One</li></ul><table><tr><th>One</th></tr></table>"
        '<cite>Source</cite><blockquote cite="https://example.com">Quote</blockquote>'
        '<a role="doc-noteref" href="#fn1">1</a><a rel="author" href="/author">A</a></main>'
    )
    result = inspect_content(html, strict=True)
    signals = result["data"]["signals"]
    assert signals == {
        "headings": 3,
        "question_headings": 3,
        "adjacent_paragraphs": 3,
        "lists": 1,
        "tables": 1,
        "cite_elements": 1,
        "blockquote_elements": 1,
        "blockquote_cite_attributes": 1,
        "footnote_reference_links": 1,
        "author_links": 1,
    }
    assert result["data"]["answer_samples"] == [
        {"heading_ordinal": 1, "answer_characters": 10},
        {"heading_ordinal": 2, "answer_characters": 9},
        {"heading_ordinal": 3, "answer_characters": 3},
    ]
    assert result["meta"]["request_count"] == 0
    assert envelope_exit_code(result) == 0
    assert "An answer." not in json.dumps(result)


def test_not_adjacent_and_hidden_do_not_count():
    html = (
        "<nav><h2>Navigation?</h2><p>Ignored.</p></nav>"
        "<div hidden><h2>Hidden?</h2><p>Ignored.</p></div>"
        "<main><h2>One?</h2><div><p>Not sibling.</p></div>"
        "<h2>Two?</h2>Intervening text<p>Not adjacent.</p>"
        '<h2>Three?</h2><p aria-hidden="true">Hidden.</p><p>Not adjacent.</p>'
        '<h2>Four?</h2><img src="x"><p>Not adjacent.</p>'
        "<h2>Statement</h2><p>Not question.</p>"
        '<script>var a = "<h2>Script?</h2>";</script>'
        "<template><cite>Hidden source</cite></template></main>"
    )
    result = inspect_content(html)
    assert result["data"]["signals"]["headings"] == 5
    assert result["data"]["signals"]["question_headings"] == 4
    assert result["data"]["signals"]["adjacent_paragraphs"] == 0
    assert result["data"]["signals"]["cite_elements"] == 0


@pytest.mark.parametrize(
    "html",
    [
        "<main><h2>Question?</h2><p>Unclosed",
        "<main><h2>Question?</h2><p>Text</main>",
        "<div>" * MAX_DEPTH + "</div>" * MAX_DEPTH,
        "<p><h2>Malformed?</h2></p>",
    ],
)
def test_unknown_not_empty_on_malformed_or_depth_limit(html):
    result = inspect_content(html, strict=True)
    assert result["data"]["state"] == "unknown"
    assert result["data"]["signals"] is None
    assert result["data"]["answer_samples"] == []
    assert result["meta"]["total"] is None
    assert envelope_exit_code(result) == 5


def test_samples_bounded_counts_retained():
    result = inspect_content("<h2>Question?</h2><p>Answer</p>" * 51, strict=True)
    assert result["data"]["signals"]["adjacent_paragraphs"] == 51
    assert len(result["data"]["answer_samples"]) == 50
    assert result["meta"]["total"] == 51
    assert envelope_exit_code(result) == 5


def test_file_bound_utf8_and_fingerprint(tmp_path):
    path = tmp_path / "fixture.html"
    raw = b"\xef\xbb\xbf<h2>Question?</h2><p>Answer</p>"
    path.write_bytes(raw)
    result = inspect_content_file(path)
    assert result["meta"]["source_sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["meta"]["source_bytes"] == len(raw)
    assert result["data"]["signals"]["adjacent_paragraphs"] == 1
    for invalid in (b"\xff", b"x" * (MAX_BYTES + 1)):
        path.write_bytes(invalid)
        with pytest.raises(SeoError):
            inspect_content_file(path)
    with pytest.raises(SeoError):
        inspect_content_file(tmp_path)


def test_cli_envelope_and_strict(tmp_path):
    path = tmp_path / "fixture.html"
    path.write_text("<h2>Question?</h2><p>Answer</p>", encoding="utf-8")
    runner = CliRunner()
    args = ["geo", "content", "--file", str(path), "--json", "--strict"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"]["signals"]["adjacent_paragraphs"] == 1
    path.write_text("<p>unclosed", encoding="utf-8")
    result = runner.invoke(app, args)
    assert result.exit_code == 5
    assert json.loads(result.stdout)["data"]["signals"] is None


def test_url_observation_and_policy(monkeypatch):
    import httpx

    from lv24_seo.analysis.aeo import inspect_content_url
    from lv24_seo.crawl.fetcher import Fetcher

    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow: /private",
                headers={"content-type": "text/plain"},
            )
        assert request.url.path == "/article"
        return httpx.Response(
            200,
            content=b"<h2>Question?</h2><p>Answer</p>",
            headers={"content-type": "text/html; charset=UTF-8"},
        )

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.216.34"]
    ) as fetcher:
        result = inspect_content_url("https://example.com/article", fetcher=fetcher, strict=True)
        assert result["meta"]["request_count"] == 2
        assert result["meta"]["source"] == "http_html"
        assert result["data"]["signals"]["adjacent_paragraphs"] == 1
        assert envelope_exit_code(result) == 0
        requests.clear()
        result = inspect_content_url("https://example.com/private", fetcher=fetcher, strict=True)
        assert requests == ["/robots.txt"]
        assert result["data"]["reason"] == "robots_disallowed"
        assert envelope_exit_code(result) == 5


@pytest.mark.parametrize(
    "kind", ["cross_origin", "private", "unknown_robots", "non_html", "encoding"]
)
def test_url_unknown_never_claims_empty(kind):
    import httpx

    from lv24_seo.analysis.aeo import inspect_content_url
    from lv24_seo.crawl.fetcher import Fetcher

    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(503 if kind == "unknown_robots" else 404)
        if kind == "cross_origin":
            return httpx.Response(302, headers={"location": "https://other.example/secret"})
        if kind == "non_html":
            return httpx.Response(200, text="hello", headers={"content-type": "text/plain"})
        if kind == "encoding":
            return httpx.Response(200, content=b"\xff", headers={"content-type": "text/html"})
        pytest.fail("unexpected request")

    with Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _: ["127.0.0.1" if kind == "private" else "93.184.216.34"],
    ) as fetcher:
        result = inspect_content_url("https://example.com/article", fetcher=fetcher, strict=True)
    assert result["data"]["signals"] is None
    assert envelope_exit_code(result) == 5
    assert requests == (
        []
        if kind == "private"
        else ["/robots.txt"]
        if kind == "unknown_robots"
        else ["/robots.txt", "/article"]
    )


def test_cli_source_selection():
    runner = CliRunner()
    for args in ([], ["--file", "fixture.html", "--url", "https://example.com"]):
        result = runner.invoke(app, ["geo", "content", "--json", *args])
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"]["code"] == "INVALID_INPUT"
