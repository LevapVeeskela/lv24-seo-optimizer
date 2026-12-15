"""Cross-platform offline tests for the experimental replay supervisor."""

import hashlib
import io
import json
import struct
import time
from unittest.mock import Mock

import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.crawl import render_supervisor as rs
from lv24_seo.crawl.models import FetchResult
from lv24_seo.crawl.render_broker import ReplayBroker

ROOT = "https://example.com/"
BODY = b"<html>fixture</html>"


def broker():
    result = FetchResult(ROOT, 200, ROOT, {"Content-Type": "text/html"}, BODY)
    return ReplayBroker(ROOT, [(result, "document", hashlib.sha256(BODY).hexdigest())])


def test_unsupported_platform_never_launches(monkeypatch, tmp_path):
    monkeypatch.setattr(rs.platform, "system", lambda: "Windows")
    launch = Mock()
    monkeypatch.setattr(rs.subprocess, "Popen", launch)
    with pytest.raises(SeoError, match="requires Linux"):
        rs.render_replay(broker(), runtime=tmp_path)
    launch.assert_not_called()


def test_runtime_missing_never_launches(monkeypatch, tmp_path):
    monkeypatch.setattr(rs.platform, "system", lambda: "Linux")
    (tmp_path / "cgroup.controllers").touch()
    monkeypatch.setattr(rs, "_CGROUP_ROOT", tmp_path)
    launch = Mock()
    monkeypatch.setattr(rs.subprocess, "Popen", launch)
    with pytest.raises(SeoError, match="runtime incomplete"):
        rs.render_replay(broker(), runtime=tmp_path)
    launch.assert_not_called()


def test_scope_limits_and_empty(tmp_path):
    for name, value in {
        "memory.max": str(1024**3),
        "memory.swap.max": "0",
        "pids.max": "128",
        "cpu.max": "100000 100000",
        "cgroup.events": "populated 1",
    }.items():
        (tmp_path / name).write_text(value)
    rs._verify_limits(tmp_path)
    assert not rs._empty(tmp_path)
    (tmp_path / "cgroup.events").write_text("populated 0")
    assert rs._empty(tmp_path)
    (tmp_path / "memory.swap.max").write_text("max")
    with pytest.raises(SeoError, match="limits mismatch"):
        rs._verify_limits(tmp_path)
    (tmp_path / "cgroup.events").unlink()
    assert not rs._empty(tmp_path)
    assert rs._empty(tmp_path / "absent")
    assert not rs._empty(None)


@pytest.mark.parametrize("size", [0, 8193, 0xFFFFFFFF])
def test_bad_frame_length_does_not_read_payload(monkeypatch, size):
    read = Mock(return_value=struct.pack(">I", size))
    monkeypatch.setattr(rs, "_read_exact", read)
    with pytest.raises(SeoError, match="frame size"):
        rs._read_frame(io.BytesIO(), 8192, 0)
    assert read.call_count == 1


@pytest.mark.parametrize("raw", [b'{"version":true}', b'{"version":1,"version":1}', b"[]", b"{}"])
def test_invalid_protocol_object(raw):
    with pytest.raises(SeoError):
        rs._object(raw)


def test_deadline():
    with pytest.raises(SeoError, match="deadline"):
        rs._remaining(time.monotonic() - 1)


def test_fixed_argv_has_no_network_or_shell_fallback(tmp_path):
    argv = rs._argv(tmp_path, ROOT, "fixture.scope")
    assert argv[0] == "/usr/bin/systemd-run"
    assert argv[-3:] == ["/usr/bin/node", "/worker.mjs", ROOT]
    assert "--unshare-net" in argv and "--unshare-pid" in argv
    assert "--clearenv" in argv and "--die-with-parent" in argv
    assert "MemorySwapMax=0" in argv and "TimeoutStopSec=2s" in argv
    assert "--no-sandbox" not in argv and "--share-net" not in argv
    # `--dev /dev` creates a minimal device tmpfs inside bwrap; host /dev/dri
    # must never be bind-mounted into the replay sandbox.
    assert argv[argv.index("--dev") + 1] == "/dev"
    assert not any("/dev/dri" in arg for arg in argv)


def test_render_worker_declares_cpu_only_launch_flags():
    source = rs._WORKER.read_text(encoding="utf-8")
    assert "--disable-gpu" in source
    assert "--disable-gpu-compositing" in source
    assert "args: CPU_ONLY_LAUNCH_ARGS" in source


def protocol_setup(
    monkeypatch, tmp_path, *, ready_patch=None, result_patch=None, html=BODY, include_request=True
):
    proc = Mock()
    proc.stdin = Mock()
    proc.stdout = Mock()
    proc.wait.return_value = 0
    ready = {
        "version": 1,
        "kind": "ready",
        "browser": rs._BROWSER,
        "netns": "net:[2]",
        "pidns": "pid:[2]",
    }
    ready.update(ready_patch or {})
    req = {
        "version": 1,
        "id": 1,
        "method": "GET",
        "url": ROOT,
        "resource_type": "document",
        "main_frame": True,
        "navigation": True,
    }
    result = {
        "version": 1,
        "kind": "result",
        "bytes": len(html),
        "sha256": hashlib.sha256(html).hexdigest(),
    }
    result.update(result_patch or {})
    frames = [
        json.dumps(x).encode()
        for x in ([ready, req, result] if include_request else [ready, result])
    ] + [html]
    reader = Mock(side_effect=frames)
    writer = Mock()
    verify = Mock()
    monkeypatch.setattr(rs.os, "set_blocking", Mock(), raising=False)
    monkeypatch.setattr(
        rs.os, "readlink", lambda path: "net:[1]" if str(path).endswith("net") else "pid:[1]"
    )
    monkeypatch.setattr(rs.os, "read", Mock(return_value=b""))
    monkeypatch.setattr(rs.select, "select", lambda *args: ([proc.stdout], [], []))
    monkeypatch.setattr(rs, "_read_frame", reader)
    monkeypatch.setattr(rs, "_write", writer)
    monkeypatch.setattr(rs, "_scope_path", lambda *args: tmp_path)
    monkeypatch.setattr(rs, "_verify_limits", verify)
    monkeypatch.setattr(rs, "_empty", lambda *args: True)
    return proc, writer, verify


def test_protocol_capture_is_not_complete(monkeypatch, tmp_path):
    proc, writer, verify = protocol_setup(monkeypatch, tmp_path)
    scope = []
    capture = rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, scope)
    assert capture.html == BODY
    assert capture.complete is False
    assert scope == [tmp_path]
    assert writer.call_count == 2
    verify.assert_called_once_with(tmp_path)


def test_no_release_before_verified_scope(monkeypatch, tmp_path):
    proc, writer, verify = protocol_setup(monkeypatch, tmp_path)
    verify.side_effect = SeoError(code="INVALID_INPUT", message="limits mismatch")
    with pytest.raises(SeoError, match="limits mismatch"):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [])
    writer.assert_not_called()


def test_wrong_namespace_rejected_before_ack(monkeypatch, tmp_path):
    proc, writer, _ = protocol_setup(monkeypatch, tmp_path, ready_patch={"netns": "net:[1]"})
    with pytest.raises(SeoError, match="readiness rejected"):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [])
    writer.assert_not_called()


@pytest.mark.parametrize(
    "patch", [{"bytes": True}, {"bytes": 500001}, {"sha256": "0" * 64}, {"extra": 1}]
)
def test_invalid_result_is_not_capture(monkeypatch, tmp_path, patch):
    proc, _, _ = protocol_setup(monkeypatch, tmp_path, result_patch=patch)
    with pytest.raises(SeoError):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [])


def test_explicit_acquisition_wrapper_checks_platform_before_fetch(monkeypatch, tmp_path):
    from lv24_seo.crawl import render_acquire

    fetch = Mock()
    monkeypatch.setattr(render_acquire, "acquire_replay", fetch)
    monkeypatch.setattr(rs.platform, "system", lambda: "Windows")
    with pytest.raises(SeoError, match="requires Linux"):
        rs.acquire_and_render_replay(ROOT, [(ROOT, "document")], runtime=tmp_path)
    fetch.assert_not_called()


def test_explicit_acquisition_wrapper_passes_broker_and_cancellation(monkeypatch, tmp_path):
    from lv24_seo.crawl import render_acquire
    from lv24_seo.crawl.cancellation import CrawlCancellation

    expected = broker()
    capture = rs.ReplayCapture(BODY, hashlib.sha256(BODY).hexdigest(), rs._BROWSER)
    fetch = Mock(return_value=expected)
    render = Mock(return_value=capture)
    monkeypatch.setattr(render_acquire, "acquire_replay", fetch)
    monkeypatch.setattr(rs, "render_replay", render)
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    token = CrawlCancellation()
    items = [(ROOT, "document")]
    assert (
        rs.acquire_and_render_replay(ROOT, items, runtime=tmp_path, cancellation=token) == capture
    )
    fetch.assert_called_once_with(ROOT, items, cancellation=token)
    render.assert_called_once_with(expected, runtime=tmp_path, cancellation=token)
    token.cancel()
    with pytest.raises(SeoError, match="cancelled before acquisition"):
        rs.acquire_and_render_replay(ROOT, items, runtime=tmp_path, cancellation=token)
    assert fetch.call_count == 1


@pytest.mark.parametrize("write", [False, True])
def test_ipc_poll_cancellation(monkeypatch, write):
    from lv24_seo.crawl.cancellation import CrawlCancellation

    token = CrawlCancellation()

    def wait(*args):
        assert 0 < args[-1] <= 0.05
        token.cancel()
        return ([], [], [])

    monkeypatch.setattr(rs.select, "select", wait)
    with pytest.raises(SeoError, match="cancelled"):
        rs._wait_ready(io.BytesIO(), time.monotonic() + 3, token, write=write)


def test_cancellation_before_ack(monkeypatch, tmp_path):
    from lv24_seo.crawl.cancellation import CrawlCancellation

    token = CrawlCancellation()
    proc, writer, verify = protocol_setup(monkeypatch, tmp_path)
    verify.side_effect = lambda *_: token.cancel()
    with pytest.raises(SeoError, match="cancelled"):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [], token)
    writer.assert_not_called()


def test_cancelled_worker_still_cleans_exact_scope(monkeypatch, tmp_path):
    from lv24_seo.crawl.cancellation import CrawlCancellation

    token = CrawlCancellation()
    proc = Mock()
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(rs.subprocess, "Popen", Mock(return_value=proc))
    clean = Mock(return_value=True)
    monkeypatch.setattr(rs, "_cleanup", clean)

    def protocol(proc, broker, unit, deadline, scope, cancellation):
        assert cancellation is token
        scope.append(tmp_path)
        token.cancel()
        rs._remaining(deadline, token)

    monkeypatch.setattr(rs, "_protocol", protocol)
    with pytest.raises(SeoError, match="cancelled"):
        rs.render_replay(broker(), runtime=tmp_path, cancellation=token)
    assert clean.call_count == 1
    assert clean.call_args.args[0] is proc and clean.call_args.args[2] == tmp_path
    proc.stdin.close.assert_called_once()
    proc.stdout.close.assert_called_once()
    clean.return_value = False
    token = CrawlCancellation()
    with pytest.raises(SeoError, match="cleanup not verified"):
        rs.render_replay(broker(), runtime=tmp_path, cancellation=token)


def test_cancel_during_cleanup_discards_success(monkeypatch, tmp_path):
    from lv24_seo.crawl.cancellation import CrawlCancellation

    token = CrawlCancellation()
    proc = Mock()
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(rs.subprocess, "Popen", Mock(return_value=proc))

    def protocol(proc, broker, unit, deadline, scope, cancellation):
        scope.append(tmp_path)
        return rs.ReplayCapture(BODY, hashlib.sha256(BODY).hexdigest(), rs._BROWSER)

    def cleanup(*args):
        token.cancel()
        return True

    monkeypatch.setattr(rs, "_protocol", protocol)
    monkeypatch.setattr(rs, "_cleanup", cleanup)
    with pytest.raises(SeoError, match="cancelled"):
        rs.render_replay(broker(), runtime=tmp_path, cancellation=token)


@pytest.mark.parametrize(
    "patch",
    [
        {"netns": "net:["},
        {"netns": "net:[not-a-number]"},
        {"pidns": "pid:[2]trailing"},
        {"pidns": "pid:[0]"},
    ],
)
def test_malformed_namespace_rejected_before_ack(monkeypatch, tmp_path, patch):
    proc, writer, verify = protocol_setup(monkeypatch, tmp_path, ready_patch=patch)
    with pytest.raises(SeoError, match="readiness rejected"):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [])
    writer.assert_not_called()
    verify.assert_not_called()


def test_result_without_approved_document_rejected(monkeypatch, tmp_path):
    proc, _, _ = protocol_setup(monkeypatch, tmp_path, include_request=False)
    with pytest.raises(SeoError, match="incomplete session"):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [])


def test_trailing_bytes_reject_capture(monkeypatch, tmp_path):
    proc, _, _ = protocol_setup(monkeypatch, tmp_path)
    rs.os.read.return_value = b"x"
    with pytest.raises(SeoError, match="trailing data"):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [])


def test_nonzero_worker_exit_rejects_capture(monkeypatch, tmp_path):
    proc, _, _ = protocol_setup(monkeypatch, tmp_path)
    proc.wait.return_value = 1
    with pytest.raises(SeoError, match="worker failed"):
        rs._protocol(proc, broker(), "fixture.scope", time.monotonic() + 3, [])
