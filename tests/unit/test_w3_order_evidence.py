"""Contract tests for committed W3 input-order evidence (no production change)."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ORDER_RESULT = ROOT / "docs" / "research" / "2026-12-15-order-variation" / "result.json"
EXACT_RESULT = ROOT / "docs" / "research" / "2026-12-14-exact-bound" / "result.json"


def test_order_evidence_is_scoped_and_matches_exact_fixed_order():
    data = json.loads(ORDER_RESULT.read_text(encoding="utf-8"))
    exact = {
        (cell["groups"], cell["shock"]): cell
        for cell in json.loads(EXACT_RESULT.read_text(encoding="utf-8"))
    }
    assert data["seed"] == 20261215011
    assert data["engine_version"] == "0.18.1"
    assert data["calls"] == 12 * 4 * (21 + 5) == 1248
    assert len(data["result"]) == 8
    cells = {(cell["groups"], cell["shock"]): cell for cell in data["result"]}
    assert set(cells) == set(exact)
    for key, cell in cells.items():
        samples = cell["samples"]
        assert len(samples) == 12
        assert cell["fixed_order"] == [
            exact[key]["exact_nominal"],
            exact[key]["exact_guarded"],
        ]
        assert cell["different_coverage_orders"] == 0
        assert all(guarded >= nominal for nominal, guarded in samples)
        assert cell["nominal_range"] == [
            min(sample[0] for sample in samples),
            max(sample[0] for sample in samples),
        ]
        assert cell["guarded_range"] == [
            min(sample[1] for sample in samples),
            max(sample[1] for sample in samples),
        ]


def test_order_evidence_records_endpoint_variation_without_general_coverage_claim():
    data = json.loads(ORDER_RESULT.read_text(encoding="utf-8"))
    variants = {
        (cell["groups"], cell["shock"]): cell["endpoint_variants"] for cell in data["result"]
    }
    assert [variants[(20, shock)] for shock in (-3, 0, 3, 5)] == [30, 31, 29, 28]
    assert [variants[(4, shock)] for shock in (-3, 0, 3, 5)] == [8, 8, 8, 7]
    assert all(cell["different_coverage_orders"] == 0 for cell in data["result"])

    readme = (ORDER_RESULT.parent / "README.md").read_text(encoding="utf-8")
    assert "not a general" in readme
    assert "not a causal claim" in readme
    assert "+5 cells violate" in readme
