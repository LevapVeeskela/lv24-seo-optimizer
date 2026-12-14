"""Experimental Linux-only restricted replay supervisor.

No live acquisition occurs here. The runtime directory is an explicitly trusted
installation, not arbitrary downloaded code. No platform fallback is permitted.
Captured DOM is not proof of complete rendering or search engine indexability.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import platform
import re
import select
import struct
import subprocess
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.render_binding import CrawlReplayBinding
from lv24_seo.crawl.render_broker import MAX_REQUESTS, MAX_RESOURCE_BYTES, ReplayBroker
from lv24_seo.crawl.render_ipc import MAX_REQUEST_FRAME, ReplaySession, _unique_pairs

_BROWSER = "159.0.8154.6"
_MEMORY = 1024**3
_TASKS = 128
_WALL_SECONDS = 25.0
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_SYSTEMCTL = "/usr/bin/systemctl"
_WORKER = Path(__file__).with_name("render_worker.mjs")


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


@dataclass(frozen=True, slots=True)
class ReplayCapture:
    html: bytes
    sha256: str
    browser_version: str
    complete: bool = False


def _remaining(deadline: float, cancellation: CrawlCancellation | None = None) -> float:
    if cancellation is not None and cancellation.requested:
        raise _invalid("isolated replay cancelled")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _invalid("isolated replay wall-clock deadline")
    return remaining


def _wait_ready(
    pipe: IO[bytes], deadline: float, cancellation: CrawlCancellation | None, *, write: bool = False
) -> None:
    while True:
        timeout = _remaining(deadline, cancellation)
        if cancellation is not None:
            timeout = min(timeout, 0.05)
        readable, writable, _ = select.select(
            [] if write else [pipe], [pipe] if write else [], [], timeout
        )
        _remaining(deadline, cancellation)
        if writable if write else readable:
            return


def _read_exact(
    pipe: IO[bytes], size: int, deadline: float, cancellation: CrawlCancellation | None = None
) -> bytes:
    data = bytearray()
    while len(data) < size:
        _wait_ready(pipe, deadline, cancellation)
        try:
            chunk = os.read(pipe.fileno(), size - len(data))
        except BlockingIOError:
            continue
        if not chunk:
            raise _invalid("isolated replay worker closed IPC")
        data.extend(chunk)
    return bytes(data)


def _read_frame(
    pipe: IO[bytes], limit: int, deadline: float, cancellation: CrawlCancellation | None = None
) -> bytes:
    size = struct.unpack(">I", _read_exact(pipe, 4, deadline, cancellation))[0]
    if not 1 <= size <= limit:
        raise _invalid("isolated replay frame size")
    return _read_exact(pipe, size, deadline, cancellation)


def _write(
    pipe: IO[bytes], data: bytes, deadline: float, cancellation: CrawlCancellation | None = None
) -> None:
    view = memoryview(data)
    while view:
        _wait_ready(pipe, deadline, cancellation, write=True)
        try:
            written = os.write(pipe.fileno(), view[:4096])
        except BlockingIOError:
            continue
        if written <= 0:
            raise _invalid("isolated replay IPC write failed")
        view = view[written:]


def _object(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        raise _invalid("isolated replay invalid message")
    return value


def _scope_path(unit: str, deadline: float) -> Path:
    result = subprocess.run(  # noqa: S603
        [_SYSTEMCTL, "--user", "show", "--property=ControlGroup", "--value", unit],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=min(3.0, _remaining(deadline)),
        check=True,
        text=True,
    )
    name = result.stdout.strip()
    if not name.startswith("/") or Path(name).name != unit:
        raise _invalid("isolated replay scope unavailable")
    path = (_CGROUP_ROOT / name.lstrip("/")).resolve()
    if not path.is_relative_to(_CGROUP_ROOT):
        raise _invalid("isolated replay invalid cgroup")
    return path


def _verify_limits(path: Path) -> None:
    memory = (path / "memory.max").read_text().strip()
    swap = (path / "memory.swap.max").read_text().strip()
    tasks = (path / "pids.max").read_text().strip()
    quota, period = (path / "cpu.max").read_text().split()
    if (
        memory != str(_MEMORY)
        or swap != "0"
        or tasks != str(_TASKS)
        or quota != period
        or not quota.isdigit()
    ):
        raise _invalid("isolated replay cgroup limits mismatch")


def _empty(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        return "populated 0" in (path / "cgroup.events").read_text().splitlines()
    except FileNotFoundError:
        return not path.exists()


def _cleanup(proc: subprocess.Popen[bytes], unit: str, path: Path | None) -> bool:
    # Stop the exact transient scope, not unrelated browser processes.
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # noqa: S603
            [_SYSTEMCTL, "--user", "stop", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        return False
    deadline = time.monotonic() + 3
    while path is not None and not _empty(path) and time.monotonic() < deadline:
        time.sleep(0.025)
    return _empty(path)


def _argv(runtime: Path, root: str, unit: str) -> list[str]:
    return [
        "/usr/bin/systemd-run",
        "--user",
        "--scope",
        "--quiet",
        "--unit=" + unit,
        "-p",
        "MemoryMax=1G",
        "-p",
        "MemorySwapMax=0",
        "-p",
        "TasksMax=128",
        "-p",
        "CPUQuota=100%",
        "-p",
        "TimeoutStopSec=2s",
        "/usr/bin/bwrap",
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind",
        "/lib",
        "/lib",
        "--ro-bind",
        "/lib64",
        "/lib64",
        "--ro-bind",
        "/etc/fonts",
        "/etc/fonts",
        "--ro-bind",
        "/etc/ld.so.cache",
        "/etc/ld.so.cache",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",  # noqa: S108 - private sandbox tmpfs
        "--dir",
        "/runtime",
        "--ro-bind",
        str(runtime / "package.json"),
        "/runtime/package.json",
        "--ro-bind",
        str(runtime / "node_modules"),
        "/runtime/node_modules",
        "--ro-bind",
        str(runtime / "browsers"),
        "/runtime/browsers",
        "--ro-bind",
        str(_WORKER),
        "/worker.mjs",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
        "--setenv",
        "HOME",
        "/tmp",  # noqa: S108 - private sandbox tmpfs
        "--setenv",
        "PLAYWRIGHT_BROWSERS_PATH",
        "/runtime/browsers",
        "--chdir",
        "/tmp",  # noqa: S108 - private sandbox tmpfs
        "/usr/bin/node",
        "/worker.mjs",
        root,
    ]


def _protocol(
    proc: subprocess.Popen[bytes],
    broker: ReplayBroker,
    unit: str,
    deadline: float,
    scope: list[Path],
    cancellation: CrawlCancellation | None = None,
) -> ReplayCapture:
    if proc.stdin is None or proc.stdout is None:
        raise _invalid("isolated replay IPC unavailable")
    set_blocking = getattr(os, "set_blocking", None)
    if not callable(set_blocking):
        raise _invalid("nonblocking IPC unavailable")
    set_blocking(proc.stdin.fileno(), False)
    set_blocking(proc.stdout.fileno(), False)
    ready = _object(_read_frame(proc.stdout, MAX_REQUEST_FRAME, deadline, cancellation))
    if (
        set(ready) != {"version", "kind", "browser", "netns", "pidns"}
        or ready["kind"] != "ready"
        or ready["browser"] != _BROWSER
        or not isinstance(ready["netns"], str)
        or re.fullmatch(r"net:\[[1-9][0-9]*\]", ready["netns"]) is None
        or not isinstance(ready["pidns"], str)
        or re.fullmatch(r"pid:\[[1-9][0-9]*\]", ready["pidns"]) is None
        or ready["netns"] == os.readlink("/proc/self/ns/net")
        or ready["pidns"] == os.readlink("/proc/self/ns/pid")
    ):
        raise _invalid("isolated replay readiness rejected")
    path = _scope_path(unit, deadline)
    scope.append(path)
    _verify_limits(path)
    _remaining(deadline, cancellation)
    ack = b'{"version":1,"kind":"start"}'
    _write(proc.stdin, struct.pack(">I", len(ack)) + ack, deadline, cancellation)
    session = ReplaySession(broker)
    for _ in range(MAX_REQUESTS + 1):
        raw = _read_frame(proc.stdout, MAX_REQUEST_FRAME, deadline, cancellation)
        message = _object(raw)
        if message.get("kind") == "result":
            if (
                set(message) != {"version", "kind", "bytes", "sha256"}
                or type(message["bytes"]) is not int
                or not 1 <= message["bytes"] <= MAX_RESOURCE_BYTES
                or not isinstance(message["sha256"], str)
            ):
                raise _invalid("isolated replay result schema")
            html = _read_frame(proc.stdout, MAX_RESOURCE_BYTES, deadline, cancellation)
            digest = hashlib.sha256(html).hexdigest()
            if len(html) != message["bytes"] or digest != message["sha256"] or session.incomplete:
                raise _invalid("isolated replay result identity or incomplete session")
            html.decode("utf-8")
            while True:
                timeout = _remaining(deadline, cancellation)
                try:
                    code = proc.wait(timeout=min(timeout, 0.05) if cancellation else timeout)
                    break
                except subprocess.TimeoutExpired:
                    continue
            if code != 0:
                raise _invalid("isolated replay worker failed")
            while True:
                _wait_ready(proc.stdout, deadline, cancellation)
                try:
                    trailing = os.read(proc.stdout.fileno(), 1)
                    break
                except BlockingIOError:
                    continue
            if trailing:
                raise _invalid("isolated replay trailing data")
            while not _empty(path):
                time.sleep(min(0.025, _remaining(deadline, cancellation)))
            _remaining(deadline, cancellation)
            return ReplayCapture(html, digest, _BROWSER)
        response = session.exchange(io.BytesIO(struct.pack(">I", len(raw)) + raw))
        _write(proc.stdin, response, deadline, cancellation)
    raise _invalid("isolated replay request budget")


def _validated_runtime(runtime: Path) -> Path:
    if platform.system() != "Linux" or not _CGROUP_ROOT.joinpath("cgroup.controllers").is_file():
        raise _invalid("isolated replay requires Linux cgroup v2 and user systemd")
    if runtime.is_symlink() or not runtime.is_dir():
        raise _invalid("isolated replay runtime missing")
    runtime = runtime.resolve()
    if (
        any((runtime / name).is_symlink() for name in ("package.json", "node_modules", "browsers"))
        or not (runtime / "package.json").is_file()
        or not (runtime / "node_modules/playwright/package.json").is_file()
        or not (runtime / "browsers").is_dir()
        or not _WORKER.is_file()
    ):
        raise _invalid("isolated replay trusted runtime incomplete")
    for executable in ("/usr/bin/systemd-run", _SYSTEMCTL, "/usr/bin/bwrap", "/usr/bin/node"):
        if not Path(executable).is_file() or not os.access(executable, os.X_OK):
            raise _invalid("isolated replay launcher unavailable")
    return runtime


def render_replay(
    broker: ReplayBroker, *, runtime: Path, cancellation: CrawlCancellation | None = None
) -> ReplayCapture:
    """Experimental explicit replay only; fail closed on unsupported environments."""
    runtime = _validated_runtime(runtime)
    unit = "lv24-seo-replay-" + uuid.uuid4().hex + ".scope"
    deadline = time.monotonic() + _WALL_SECONDS
    scope: list[Path] = []
    _remaining(deadline, cancellation)
    try:
        proc = subprocess.Popen(  # noqa: S603
            _argv(runtime, broker.root, unit),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            close_fds=True,
        )
    except OSError as exc:
        raise _invalid("isolated replay launcher unavailable") from exc
    try:
        try:
            capture = _protocol(proc, broker, unit, deadline, scope, cancellation)
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
            raise _invalid("isolated replay failed") from exc
    finally:
        if not scope:
            with contextlib.suppress(SeoError, OSError, ValueError, subprocess.SubprocessError):
                scope.append(_scope_path(unit, time.monotonic() + 3))
        cleaned = _cleanup(proc, unit, scope[0] if scope else None)
        if proc.stdin is not None:
            proc.stdin.close()
        if proc.stdout is not None:
            proc.stdout.close()
        if not cleaned:
            raise _invalid("isolated replay scope cleanup not verified")
    if cancellation is not None and cancellation.requested:
        raise _invalid("isolated replay cancelled")
    return capture


def acquire_and_render_replay(
    root: str,
    resources: Sequence[tuple[str, str]],
    *,
    runtime: Path,
    cancellation: CrawlCancellation | None = None,
) -> ReplayCapture:
    """Explicit trusted caller only; no automatic crawler or CLI activation.

    Acquisition uses the existing public-only Fetcher and cancellation token.
    After launch the same token is polled during IPC and worker exit.
    Cancellation never skips verified scope cleanup.
    """
    runtime = _validated_runtime(runtime)
    if cancellation is not None and cancellation.requested:
        raise _invalid("isolated replay cancelled before acquisition")
    from lv24_seo.crawl.render_acquire import acquire_replay

    broker = acquire_replay(root, resources, cancellation=cancellation)
    if cancellation is not None and cancellation.requested:
        raise _invalid("isolated replay cancelled before launch")
    return render_replay(broker, runtime=runtime, cancellation=cancellation)


def inspect_replay(
    root: str,
    resources: Sequence[tuple[str, str]],
    *,
    runtime: Path,
    cancellation: CrawlCancellation,
    strict: bool = False,
) -> dict[str, Any]:
    """Explicit read-only markup diagnostic from an isolated partial capture."""
    from lv24_seo.crawl.render_acquire import acquire_replay_with_receipt

    runtime = _validated_runtime(runtime)
    if cancellation.requested:
        raise _invalid("isolated replay cancelled before acquisition")
    broker, count = acquire_replay_with_receipt(root, resources, cancellation=cancellation)
    return _inspect_broker(
        broker,
        runtime=runtime,
        cancellation=cancellation,
        resource_count=len(resources),
        request_count=count,
        strict=strict,
    )


def inspect_offline_replay(
    manifest: Path,
    manifest_sha256: str,
    *,
    runtime: Path,
    cancellation: CrawlCancellation,
    strict: bool = False,
    binding: CrawlReplayBinding | None = None,
) -> dict[str, Any]:
    """No parent HTTP acquisition; exact local bundle identity required."""
    from lv24_seo.crawl.render_bundle import load_bundle

    runtime = _validated_runtime(runtime)
    broker, count = load_bundle(manifest, manifest_sha256, cancellation=cancellation)
    receipt = binding.verify(broker) if binding is not None else None
    report = _inspect_broker(
        broker,
        runtime=runtime,
        cancellation=cancellation,
        resource_count=count,
        request_count=0,
        strict=strict,
        manifest_sha256=manifest_sha256,
    )
    if binding is not None:
        if binding.verify(broker) != receipt:
            raise _invalid("stored crawl evidence changed during replay")
        if cancellation.requested:
            raise _invalid("isolated replay cancelled before bound report")
        report["data"]["crawl_binding"] = receipt
        report["meta"]["limitations"].append(
            "Only the root HTML matches a stored crawl observation; subresource provenance "
            "and capture time remain unverified. No findings or crawl record changed."
        )
    return report


def _inspect_broker(
    broker: ReplayBroker,
    *,
    runtime: Path,
    cancellation: CrawlCancellation,
    resource_count: int,
    request_count: int,
    strict: bool,
    manifest_sha256: str | None = None,
) -> dict[str, Any]:
    from lv24_seo.crawl.render_check import compare_rendered

    if cancellation.requested:
        raise _invalid("isolated replay cancelled before launch")
    capture = render_replay(broker, runtime=runtime, cancellation=cancellation)
    raw = broker.root_html
    data = compare_rendered(
        raw,
        capture.html,
        url=broker.root,
        raw_sha256=hashlib.sha256(raw).hexdigest(),
        rendered_sha256=capture.sha256,
    )["data"]
    if cancellation.requested:
        raise _invalid("isolated replay cancelled before report")
    return partial(
        {
            **data,
            "profile": "isolated_offline_replay_v1"
            if manifest_sha256 is not None
            else "isolated_render_replay_v1",
            **({"manifest_sha256": manifest_sha256} if manifest_sha256 is not None else {}),
            "browser_version": capture.browser_version,
            "resource_count": resource_count,
            "indexability_verified": False,
            "rendering_verified": False,
            "execution_authorized": False,
        },
        meta={
            "request_count": request_count,
            "request_budget": 0 if manifest_sha256 is not None else resource_count + 1,
            "complete": False,
            "truncated": True,
            "total": None,
            "data_age_days": None,
        },
        limitations=[
            (
                "Caller-supplied same-origin resource bytes; capture provenance and robots "
                "policy unverified. No parent HTTP acquisition."
                if manifest_sha256 is not None
                else "Only approved same-origin document, script and stylesheet bytes are acquired."
            ),
            "Restricted replay is not a live page or search engine render; always partial.",
            "Blocked resources, runtime and asynchronous changes may affect the DOM.",
            "Markup signals do not verify visibility, computed style, headers or indexability.",
            "No crawl findings, storage writes or automated decisions.",
        ],
        strict=strict,
    )
