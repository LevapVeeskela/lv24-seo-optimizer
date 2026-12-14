"""Frozen W4 evidence must retain its original bytes after Git checkout."""

import hashlib
from pathlib import Path

import pytest

EVIDENCE = Path(__file__).resolve().parents[2] / "docs/research/2026-12-11-ann-1024"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("protocol-v2.json", "13a1272d32d25c23dcac015b04859f2eda07b83924aa617e4d325f02de53c3c2"),
        (
            "reproduce-resumable-v2.py.txt",
            "bab0a6069bd61771024edb18357af9fce25b970771848f11b401f7317f15187e",
        ),
        ("verify-final.py.txt", "a3fb51c0e36d1e11e02745329b82f2b26ad26e14cac6fc122d79d941323b7c30"),
    ],
)
def test_frozen_ann_evidence_bytes(name, expected):
    assert hashlib.sha256((EVIDENCE / name).read_bytes()).hexdigest() == expected
