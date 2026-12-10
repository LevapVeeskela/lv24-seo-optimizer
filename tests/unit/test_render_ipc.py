"""Offline IPC frame and session validation."""

import hashlib
import io
import json
import struct

import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.models import FetchResult
from lv24_seo.crawl.render_broker import ReplayBroker
from lv24_seo.crawl.render_ipc import MAX_REQUEST_FRAME, ReplaySession

ROOT = "https://example.com/"
BODY = b"<html>fixture</html>"


def session():
    result = FetchResult(ROOT, 200, ROOT, {"Content-Type": "text/html"}, BODY)
    return ReplaySession(
        ReplayBroker(ROOT, [(result, "document", hashlib.sha256(BODY).hexdigest())])
    )


def frame(raw):
    return io.BytesIO(struct.pack(">I", len(raw)) + raw)


def request(**changes):
    data = {
        "version": 1,
        "id": 1,
        "method": "GET",
        "url": ROOT,
        "resource_type": "document",
        "main_frame": True,
        "navigation": True,
    }
    data.update(changes)
    return frame(json.dumps(data).encode())


def unpack(data):
    assert struct.unpack(">I", data[:4])[0] == len(data) - 4
    return json.loads(data[4:])


def test_round_trip_and_refusal():
    s = session()
    assert s.incomplete
    response = unpack(s.exchange(request()))
    assert response["id"] == 1
    assert response["reason"] == "approved"
    assert response["response"]["body_base64"] == "PGh0bWw+Zml4dHVyZTwvaHRtbD4="
    assert not s.incomplete
    denied = unpack(s.exchange(request(id=2, url=ROOT + "unknown")))
    assert denied["response"] is None
    assert s.incomplete


@pytest.mark.parametrize(
    "changes",
    [
        {"id": True},
        {"id": 2},
        {"version": True},
        {"extra": 1},
        {"navigation": 1},
        {"method": []},
        {"url": "x" * 4097},
    ],
)
def test_bad_request_poisoned(changes):
    s = session()
    with pytest.raises(SeoError):
        s.exchange(request(**changes))
    assert s.incomplete
    with pytest.raises(SeoError):
        s.exchange(request())


@pytest.mark.parametrize("raw", [b"", b"\x00", b"[]", b'{"id":1,"id":2}', b"\xff", b"[" * 1500])
def test_malformed_frames(raw):
    s = session()
    with pytest.raises(SeoError):
        s.exchange(frame(raw))
    assert s.incomplete


def test_oversized_prefix_does_not_read_payload():
    s = session()
    stream = io.BytesIO(struct.pack(">I", MAX_REQUEST_FRAME + 1) + b"sentinel")
    with pytest.raises(SeoError):
        s.exchange(stream)
    assert stream.tell() == 4


def test_truncated_frame_and_duplicate_id():
    s = session()
    s.exchange(request())
    with pytest.raises(SeoError):
        s.exchange(request())
    assert s.incomplete
    with pytest.raises(SeoError):
        session().exchange(io.BytesIO(struct.pack(">I", 32) + b"short"))


def test_io_failure_poisoned():
    class Broken(io.BytesIO):
        def read(self, size=-1):
            raise OSError("synthetic transport failure")

    s = session()
    with pytest.raises(OSError):
        s.exchange(Broken())
    assert s.incomplete
    with pytest.raises(SeoError):
        s.exchange(request())


def test_request_count_bound_and_maximum_body():
    from lv24_seo.crawl.render_broker import MAX_REQUESTS, MAX_RESOURCE_BYTES
    from lv24_seo.crawl.render_ipc import MAX_RESPONSE_FRAME

    body = b"x" * MAX_RESOURCE_BYTES
    result = FetchResult(ROOT, 200, ROOT, {"Content-Type": "text/html"}, body)
    s = ReplaySession(ReplayBroker(ROOT, [(result, "document", hashlib.sha256(body).hexdigest())]))
    raw = s.exchange(request())
    assert len(raw) - 4 <= MAX_RESPONSE_FRAME
    assert len(unpack(raw)["response"]["body_base64"]) == 4 * ((len(body) + 2) // 3)
    for i in range(2, MAX_REQUESTS + 1):
        s.exchange(request(id=i, url=ROOT + "unknown"))
    with pytest.raises(SeoError):
        s.exchange(request(id=MAX_REQUESTS + 1))
    assert s.incomplete
