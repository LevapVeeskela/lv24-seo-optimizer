"""Experimental deterministic sign-sketch candidate index.

The index is transient; build cost must be included in one-shot CLI timing.
It is not a calibrated or promoted replacement for exact cosine ranking.
"""

from __future__ import annotations

from collections.abc import Sequence

from lv24_seo.analysis.clusters import _invalid


def _signature(vector: Sequence[float]) -> int:
    # Each coordinate contributes one bit (stored in a byte for cheap packing).
    return int.from_bytes(bytes(value >= 0 for value in vector), "little")


class SignSketchIndex:
    def __init__(self, rows: Sequence[tuple[str, list[float]]]) -> None:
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
        self._rows = [(ident, tuple(v), _signature(v)) for ident, v in rows]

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
