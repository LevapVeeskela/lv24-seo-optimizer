"""Hermetic adversarial body/elapsed budgets; no network."""

from __future__ import annotations

import gzip
import tracemalloc
import zlib

import httpx
import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.core.http import HttpClient
from lv24_seo.crawl.fetcher import Fetcher

URL = "https://example.com/"


@pytest.mark.parametrize("kind", ["provider", "crawl"])
def test_expansion_is_stopped_before_large_decoder_allocation(kind):
    packed = gzip.compress(b"x" * (8 * 1024 * 1024))
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(packed)
        )
    )
    client = (
        HttpClient(transport=transport, max_response_bytes=65536)
        if kind == "provider"
        else Fetcher(transport=transport, resolver=lambda _: ["93.184.215.14"], max_bytes=65536)
    )
    with client:
        tracemalloc.start()
        try:
            if kind == "provider":
                with pytest.raises(SeoError, match="byte budget"):
                    client.get_json(URL)
            else:
                assert client.fetch(URL).error == "too_large"
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert peak < 2 * 1024 * 1024, peak


@pytest.mark.parametrize("kind", ["provider", "crawl"])
@pytest.mark.parametrize("encoding", ["gzip", "deflate", "raw-deflate", "gzip-members"])
def test_stream_decoding_preserves_exact_body(kind, encoding):
    raw = b'{"ok":true}'
    if encoding == "gzip-members":
        packed = gzip.compress(raw[:5]) + gzip.compress(raw[5:])
        header = "gzip"
    elif encoding == "gzip":
        packed = gzip.compress(raw)
        header = "gzip"
    else:
        compressor = zlib.compressobj(wbits=-15 if encoding == "raw-deflate" else 15)
        packed = compressor.compress(raw) + compressor.flush()
        header = "deflate"

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            for i in range(len(packed)):
                yield packed[i : i + 1]

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"Content-Encoding": header}, stream=Body())
    )
    if kind == "provider":
        with HttpClient(transport=transport, max_response_bytes=len(raw)) as client:
            assert client.request("GET", URL).content == raw
    else:
        with Fetcher(
            transport=transport, resolver=lambda _: ["93.184.215.14"], max_bytes=len(raw)
        ) as client:
            assert client.fetch(URL).body == raw


@pytest.mark.parametrize("kind", ["provider", "crawl"])
@pytest.mark.parametrize(
    "encoding,packed",
    [
        ("gzip", gzip.compress(b"ok")[:-4]),
        ("gzip", gzip.compress(b"ok") + b"junk"),
        ("br", b"unknown"),
        ("gzip, deflate", b"unknown"),
    ],
)
def test_invalid_or_unsupported_encoding_fails_closed(kind, encoding, packed):
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200, headers={"Content-Encoding": encoding}, stream=httpx.ByteStream(packed)
        )
    )
    if kind == "provider":
        with HttpClient(transport=transport) as client, pytest.raises(SeoError, match="encoding"):
            client.request("GET", URL)
    else:
        with Fetcher(transport=transport, resolver=lambda _: ["93.184.215.14"]) as client:
            result = client.fetch(URL)
            assert result.error == "invalid_encoding" and result.body == b""


def test_crawl_elapsed_budget_across_redirect_and_body():
    now = [0.0]
    calls = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            yield b"start"
            now[0] = 6.0
            yield b"late"
            pytest.fail("read beyond deadline")

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/":
            now[0] = 2.0
            return httpx.Response(302, headers={"Location": "/next"})
        return httpx.Response(200, stream=Body())

    with Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _: ["93.184.215.14"],
        max_elapsed_seconds=5,
        clock=lambda: now[0],
    ) as client:
        result = client.fetch(URL)
        assert result.error == "response_deadline_exhausted" and result.body == b""
    assert calls == ["/", "/next"]


@pytest.mark.parametrize("status", [204, 304])
def test_bodyless_response_does_not_require_gzip_member(status):
    def handler(req):
        return httpx.Response(
            status, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"")
        )

    with HttpClient(transport=httpx.MockTransport(handler)) as client:
        assert client.request("GET", URL).content == b""


def test_head_response_may_advertise_encoding_without_body():
    with HttpClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"")
            )
        )
    ) as client:
        assert client.request("HEAD", URL).content == b""


def test_crawl_deadline_after_dns_prevents_request():
    now = [0.0]

    def resolver(_):
        now[0] = 6.0
        return ["93.184.215.14"]

    with Fetcher(
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request")),
        resolver=resolver,
        clock=lambda: now[0],
        max_elapsed_seconds=5,
    ) as f:
        assert f.fetch(URL).error == "response_deadline_exhausted"
        assert f.request_count == 0


def test_crawl_deadline_does_not_start_over_budget_pacing():
    with Fetcher(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text="ok")),
        resolver=lambda _: ["93.184.215.14"],
        max_elapsed_seconds=2,
        sleep=lambda _: pytest.fail("unexpected wait"),
    ) as f:
        assert f.fetch(URL).status == 200
        f.politeness_delay = 10.0
        assert f.fetch(URL).error == "response_deadline_exhausted"
        assert f.request_count == 1


def test_crawl_terminal_throttle_when_retry_would_cross_deadline():
    with Fetcher(
        transport=httpx.MockTransport(lambda _: httpx.Response(429, headers={"Retry-After": "10"})),
        resolver=lambda _: ["93.184.215.14"],
        max_elapsed_seconds=2,
        sleep=lambda _: pytest.fail("unexpected wait"),
    ) as f:
        assert f.fetch(URL).status == 429
        assert f.rate_limit_deferred and f.request_count == 1


def test_wire_budget_and_member_cap():
    packed = gzip.compress(b"") * 4000
    with (
        HttpClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(packed)
                )
            ),
            max_response_bytes=16,
        ) as client,
        pytest.raises(SeoError, match="byte budget"),
    ):
        client.request("GET", URL)
    with (
        HttpClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    headers={"Content-Encoding": "gzip"},
                    stream=httpx.ByteStream(gzip.compress(b"") * 1025),
                )
            ),
            max_response_bytes=16,
        ) as client,
        pytest.raises(SeoError, match="encoding"),
    ):
        client.request("GET", URL)
