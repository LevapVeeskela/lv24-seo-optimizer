"""Bounded offline IPC framing, not a browser or OS sandbox."""

from __future__ import annotations

import base64
import json
import struct
from typing import Any, BinaryIO

from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.render_broker import MAX_REQUESTS, MAX_RESOURCE_BYTES, ReplayBroker

MAX_REQUEST_FRAME = 8192
MAX_RESPONSE_FRAME = 4 * ((MAX_RESOURCE_BYTES + 2) // 3) + 4096
_KEYS = {"version", "id", "method", "url", "resource_type", "main_frame", "navigation"}


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise _invalid("duplicate IPC key")
        value[key] = item
    return value


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            raise _invalid("truncated IPC frame")
        data.extend(chunk)
    return bytes(data)


def read_request(stream: BinaryIO) -> dict[str, Any]:
    size = struct.unpack(">I", _read_exact(stream, 4))[0]
    if not 1 <= size <= MAX_REQUEST_FRAME:
        raise _invalid("invalid IPC request length")
    try:
        value = json.loads(
            _read_exact(stream, size).decode("utf-8"), object_pairs_hook=_unique_pairs
        )
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise _invalid("malformed IPC request") from exc
    if not isinstance(value, dict) or set(value) != _KEYS:
        raise _invalid("invalid IPC request schema")
    if (
        type(value["version"]) is not int
        or value["version"] != 1
        or type(value["id"]) is not int
        or not 1 <= value["id"] <= MAX_REQUESTS
        or any(type(value[k]) is not str for k in ("method", "url", "resource_type"))
        or any(type(value[k]) is not bool for k in ("main_frame", "navigation"))
        or not 1 <= len(value["url"]) <= 4096
        or len(value["method"]) > 16
        or len(value["resource_type"]) > 32
    ):
        raise _invalid("invalid IPC request fields")
    return value


class ReplaySession:
    """Sequential channel; invalid framing or ordering permanently closes it."""

    def __init__(self, broker: ReplayBroker) -> None:
        self._broker = broker
        self._next_id = 1
        self._failed = False
        self._document_seen = False

    @property
    def incomplete(self) -> bool:
        return self._failed or self._broker.incomplete or not self._document_seen

    def exchange(self, stream: BinaryIO) -> bytes:
        if self._failed:
            raise _invalid("IPC session closed")
        try:
            request = read_request(stream)
            if request["id"] != self._next_id:
                raise _invalid("unexpected IPC request id")
            self._next_id += 1
            decision = self._broker.decide(
                method=request["method"],
                url=request["url"],
                resource_type=request["resource_type"],
                main_frame=request["main_frame"],
                navigation=request["navigation"],
            )
            response = decision.response
            if response is not None and request["navigation"]:
                self._document_seen = True
            value = {
                "version": 1,
                "id": request["id"],
                "reason": decision.reason,
                "response": None
                if response is None
                else {
                    "headers": response.headers(),
                    "body_base64": base64.b64encode(response.body).decode("ascii"),
                },
            }
            payload = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("ascii")
            if len(payload) > MAX_RESPONSE_FRAME:
                raise _invalid("invalid IPC response length")
            return struct.pack(">I", len(payload)) + payload
        except (SeoError, OSError):
            self._failed = True
            raise
