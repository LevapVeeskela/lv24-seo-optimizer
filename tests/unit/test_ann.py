"""Deterministic bounded sign-sketch candidate ranking."""

import random

import pytest

from lv24_seo.analysis.ann import SignSketchIndex
from lv24_seo.core.errors import SeoError


def test_full_budget_is_exact_and_ties_are_stable():
    rng = random.Random(17)
    rows = [(str(i), [rng.uniform(-1, 1) for _ in range(32)]) for i in range(128)]
    query = rows[0][1]
    expected = [
        ident
        for ident, _ in sorted(
            rows, key=lambda row: (-sum(a * b for a, b in zip(query, row[1], strict=True)), row[0])
        )
    ]
    assert SignSketchIndex(rows).rank(query, 128) == expected
    assert SignSketchIndex(list(reversed(rows))).rank(query, 32) == SignSketchIndex(rows).rank(
        query, 32
    )
    assert SignSketchIndex([("b", [1.0, 0.0]), ("a", [1.0, 0.0])]).rank([1.0, 0.0], 1) == ["a"]


def test_invalid_index_and_query():
    for rows in (
        [],
        [("a", [1.0])],
        [("a", [1.0, 0.0]), ("a", [0.0, 1.0])],
        [("a", [1.0, 0.0]), ("b", [0.0, 1.0, 0.0])],
    ):
        with pytest.raises(SeoError):
            SignSketchIndex(rows)
    index = SignSketchIndex([("a", [1.0, 0.0])])
    for q, k in (([1.0], 1), ([1.0, 0.0], 0), ([1.0, 0.0], 1025), ([1.0, 0.0], True)):
        with pytest.raises(SeoError):
            index.rank(q, k)
