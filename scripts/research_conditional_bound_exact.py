"""Exact binomial oracle for a synthetic conditional-bound diagnostic (offline)."""

import json
from fractions import Fraction
from math import comb

from lv24_seo.analysis.experiments import _interval

N = 20
BOUND = 3


def pmf(k: int, n: int, p: Fraction) -> Fraction:
    return comb(n, k) * p**k * (1 - p) ** (n - k)


def quantile(k: int, alpha: Fraction) -> Fraction:
    """Ideal percentile bootstrap of a sample with k +4 and N-k -4 values."""
    cumulative = Fraction(0)
    for j in range(N + 1):
        cumulative += pmf(j, N, Fraction(k, N))
        if cumulative >= alpha:
            return Fraction(8 * j, N) - 4
    raise AssertionError("invalid quantile")


def calculate() -> list[dict]:
    results = []
    for groups in (20, 4):
        for shock in (-3, 0, 3, 5):
            raw = guarded = fixed_raw = fixed_guarded = Fraction(0)
            max_error = 0.0
            for j in range(groups + 1):
                k = j * (N // groups)
                weight = pmf(j, groups, Fraction(1, 2))
                lo = quantile(k, Fraction(1, 40)) + shock
                hi = quantile(k, Fraction(39, 40)) + shock
                values = [-4.0 + shock] * (N - k) + [4.0 + shock] * k
                a, b = _interval(values)
                max_error = max(max_error, abs(a - float(lo)), abs(b - float(hi)))
                raw += weight * (lo <= 0 <= hi)
                guarded += weight * (lo - BOUND <= 0 <= hi + BOUND)
                fixed_raw += weight * (a <= 0 <= b)
                fixed_guarded += weight * (a - BOUND <= 0 <= b + BOUND)
            assert guarded >= raw and fixed_guarded >= fixed_raw
            results.append(
                {
                    "groups": groups,
                    "shock": shock,
                    "exact_nominal": float(raw),
                    "exact_guarded": float(guarded),
                    "fixed_order_production_nominal": float(fixed_raw),
                    "fixed_order_production_guarded": float(fixed_guarded),
                    "max_endpoint_difference": max_error,
                }
            )
    return results


if __name__ == "__main__":
    print(json.dumps(calculate(), indent=2))
