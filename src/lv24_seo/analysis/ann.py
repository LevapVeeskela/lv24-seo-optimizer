"""Experimental deterministic sign-sketch candidate index.

The index can use trusted persistent signatures or build them in memory.
It is not a calibrated or promoted replacement for exact cosine ranking.
"""

from __future__ import annotations

from collections.abc import Sequence

from lv24_seo.analysis.clusters import _invalid


def _signature(vector: Sequence[float]) -> int:
    # One bit per coordinate; bit order is identical for corpus and query.
    return int("0" + "".join("1" if value >= 0 else "0" for value in vector), 2)


class SignSketchIndex:
    def __init__(
        self, rows: Sequence[tuple[str, list[float]]], *, signatures: Sequence[int] | None = None
    ) -> None:
        if not 1 <= len(rows) <= 1024:
            raise _invalid("ANN index requires 1..1024 verified vectors")
        self.dimensions = len(rows[0][1])
        if not 2 <= self.dimensions <= 1024:
            raise _invalid("invalid ANN dimensions")
        if len({ident for ident, _ in rows}) != len(rows) or any(
            len(v) != self.dimensions for _, v in rows
        ):
            raise _invalid("duplicate ANN identity or mismatched dimensions")
        # Caller has already validated normalization, finite values and artifact identity.
        if signatures is not None and (
            len(signatures) != len(rows)
            or any(
                type(sig) is not int or sig < 0 or sig.bit_length() > self.dimensions
                for sig in signatures
            )
        ):
            raise _invalid("invalid ANN signature inventory")
        self._rows = [
            (ident, tuple(v), _signature(v) if signatures is None else signatures[i])
            for i, (ident, v) in enumerate(rows)
        ]

    def rank(self, query: Sequence[float], candidates: int) -> list[str]:
        if (
            len(query) != self.dimensions
            or type(candidates) is not int
            or not 1 <= candidates <= 1024
        ):
            raise _invalid("invalid ANN query dimensions or candidate budget")
        signature = _signature(query)
        shortlist = sorted(self._rows, key=lambda row: ((row[2] ^ signature).bit_count(), row[0]))[
            :candidates
        ]
        return [
            ident
            for _, ident in sorted(
                (
                    (sum(a * b for a, b in zip(query, v, strict=True)), ident)
                    for ident, v, _ in shortlist
                ),
                key=lambda row: (-row[0], row[1]),
            )
        ]
