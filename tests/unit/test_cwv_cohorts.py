"""CWV cohort comparisons require actual non-overlapping collection windows."""

from datetime import date

from lv24_seo.analysis.cwv import build_cwv
from lv24_seo.analysis.cwv_cohorts import (
    MIRROR_PREFIX,
    PERIOD_ACCURACY,
    collection_period,
    select_stored_rows,
)

OLD = ("2026-09-01", "2026-09-28")
NEW = ("2026-10-01", "2026-10-28")
OVERLAP = ("2026-09-21", "2026-10-18")
SHIFTED = ("2026-10-02", "2026-10-29")
START = date(2026, 10, 20)
END = date(2026, 11, 5)


def window(url, period, value, *, source="crux", accuracy=PERIOD_ACCURACY):
    return {
        "key": url,
        "metric": "LCP",
        "scope": "phone",
        "source": source,
        "accuracy": accuracy,
        "start": period[0],
        "end": period[1],
        "value": value,
    }


def daily(url, value, *, accuracy=None):
    row = window(url, NEW, value, accuracy=accuracy)
    row.pop("start")
    row.pop("end")
    row["date"] = "2026-11-02"
    return row


def test_exact_matched_cohort_excludes_new_unmatched_slow_page():
    a, b = "https://example.com/blog/1", "https://example.com/blog/2"
    rows = select_stored_rows(
        [daily(a, 2000, accuracy=MIRROR_PREFIX + ":".join(NEW)), daily(b, 6000)],
        [window(a, OLD, 2200), window(a, NEW, 2000), window(a, OVERLAP, 300)],
        start=START,
        end=END,
    )
    metric = build_cwv(rows).templates[0].metrics[0]
    assert metric.p75 == 6000
    assert metric.comparison_p75 == 2000
    assert metric.previous_p75 == 2200
    assert metric.compared == 1
    assert metric.to_dict()["unmatched"] == 1
    assert not metric.regressed
    assert metric.comparison_period == {
        "current_start": NEW[0],
        "current_end": NEW[1],
        "previous_start": OLD[0],
        "previous_end": OLD[1],
        "overlap_days": 0,
        "source": "crux",
    }


def test_only_overlapping_or_untrusted_windows_never_establish_baseline():
    url = "https://example.com/blog/1"
    rows = select_stored_rows(
        [daily(url, 3000, accuracy=MIRROR_PREFIX + ":".join(NEW))],
        [
            window(url, NEW, 3000),
            window(url, OVERLAP, 2000),
            window(url, OLD, 1000, source="psi"),
            window(url, OLD, 1000, accuracy=None),
        ],
        start=START,
        end=END,
    )
    assert "previous_p75" not in rows[0]


def test_daily_without_period_and_mismatched_mirror_do_not_pair():
    url = "https://example.com/blog/1"
    windows = [window(url, OLD, 1000), window(url, NEW, 2000)]
    for row in (daily(url, 3000), daily(url, 3000, accuracy=MIRROR_PREFIX + ":".join(NEW))):
        selected = select_stored_rows([row], windows, start=START, end=END)
        assert selected[0]["p75"] == 3000
        assert "previous_p75" not in selected[0]


def test_template_uses_one_largest_cohort_not_mixed_periods():
    a, b, c = ("https://example.com/blog/" + str(i) for i in range(3))
    rows = select_stored_rows(
        [],
        [
            window(a, OLD, 1000),
            window(a, NEW, 2000),
            window(b, OLD, 1100),
            window(b, NEW, 2100),
            window(c, OLD, 999),
            window(c, SHIFTED, 5000),
        ],
        start=START,
        end=END,
    )
    metric = build_cwv(rows).templates[0].metrics[0]
    assert metric.compared == 2
    assert metric.previous_p75 == 1100
    assert metric.comparison_p75 == 2100
    assert metric.p75 == 5000
    assert metric.regressed


def test_period_validation_rejects_missing_reversed_and_non_28_day_bounds():
    assert collection_period(*NEW) == NEW
    assert collection_period(None, NEW[1]) is None
    assert collection_period(NEW[1], NEW[0]) is None
    assert collection_period("2026-10-01", "2026-10-27") is None
    assert collection_period("20261001", NEW[1]) is None
