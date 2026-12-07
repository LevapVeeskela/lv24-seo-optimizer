"""Bound native HTTP response acquisition before content decoding expands it.

Only identity, gzip and deflate are negotiated. Raw transport chunks are
already allocated by the transport; this module bounds its own decoder
output, retained bytes, encoded bytes, and gzip member count.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable

import httpx

ACCEPT_ENCODING = "gzip, deflate"
_BLOCK = 65536
_MAX_GZIP_MEMBERS = 1024


class BodyReadError(Exception):
    """Stable reason, never includes response data."""


def read_bounded_body(
    response: httpx.Response,
    limit: int,
    checkpoint: Callable[[], None],
) -> bytes:
    """Read one response, with bounded output per zlib call and exact EOF checks."""
    checkpoint()
    if response.request.method == "HEAD" or response.status_code in (204, 304):
        return b""
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("", "identity", "gzip", "deflate"):
        raise BodyReadError("invalid_encoding")
    # Trusted injected transports may hand us an already-buffered response.
    # Its allocation predates this helper; still enforce the retained-byte cap.
    if response.is_stream_consumed:
        content = response.content
        if len(content) > limit:
            raise BodyReadError("too_large")
        checkpoint()
        return content

    compressed = encoding in ("gzip", "deflate")
    wire_limit = limit + _BLOCK if compressed else limit
    output = bytearray()
    wire = 0
    prefix = b""
    decoder = zlib.decompressobj(31) if encoding == "gzip" else None
    members = 1 if encoding == "gzip" else 0

    def append(data: bytes) -> None:
        if len(output) + len(data) > limit:
            raise BodyReadError("too_large")
        output.extend(data)

    try:
        for chunk in response.iter_raw():
            checkpoint()
            wire += len(chunk)
            if wire > wire_limit:
                raise BodyReadError("too_large")
            if not compressed:
                append(chunk)
                continue
            for offset in range(0, len(chunk), _BLOCK):
                checkpoint()
                pending = chunk[offset : offset + _BLOCK]
                if decoder is None:
                    # Buffer the first two bytes so split raw-deflate headers do
                    # not accidentally consume the first byte in zlib mode.
                    pending = prefix + pending
                    if len(pending) < 2:
                        prefix = pending
                        continue
                    cmf, flg = pending[0], pending[1]
                    wrapped = cmf & 15 == 8 and cmf >> 4 <= 7 and (cmf * 256 + flg) % 31 == 0
                    decoder = zlib.decompressobj(15 if wrapped else -15)
                    prefix = b""
                drain = False
                while pending or drain:
                    checkpoint()
                    if decoder.eof:
                        if not pending:
                            break
                        if encoding != "gzip" or members >= _MAX_GZIP_MEMBERS:
                            raise BodyReadError("invalid_encoding")
                        decoder = zlib.decompressobj(31)
                        members += 1
                    cap = min(_BLOCK, limit - len(output) + 1)
                    decoded = decoder.decompress(pending, cap)
                    append(decoded)
                    if decoder.eof:
                        pending = decoder.unused_data
                        drain = False
                    else:
                        pending = decoder.unconsumed_tail
                        drain = len(decoded) == cap
        checkpoint()
        if compressed and (decoder is None or not decoder.eof):
            raise BodyReadError("invalid_encoding")
    except zlib.error as exc:
        raise BodyReadError("invalid_encoding") from exc
    return bytes(output)
