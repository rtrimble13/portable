"""The VaR backtest's statistics, in ``Decimal``. ADR 0067 §6; issue #22.

Each test is checked against a hand-worked series, against the textbook
formula in floats written out here, and against scipy's chi-squared tail,
which is computed by nothing `portable` ships.
"""

from __future__ import annotations

import math
from decimal import Decimal
from itertools import pairwise

import pytest
from scipy.stats import chi2

from portable_core.errors import ValidationError
from portable_core.services import distributions, var_backtest
from portable_core.services.distributions import chi_squared_tail
from portable_core.services.var_backtest import (
    christoffersen,
    conditional_coverage,
    kupiec,
    transitions,
)

D = Decimal
FIVE = D("0.05")


def _f(value: Decimal | None) -> float:
    assert value is not None
    return float(value)


def _xlnp(n: int, p: float) -> float:
    return 0.0 if n == 0 else n * math.log(p)


def _kupiec(n: int, x: int, a: float) -> float:
    p = 1 - a
    return -2 * (_xlnp(n - x, 1 - p) + _xlnp(x, p)) + 2 * (
        _xlnp(n - x, 1 - x / n) + _xlnp(x, x / n)
    )


def _independence(hits: list[bool]) -> float:
    pairs = list(pairwise(hits))
    n00 = pairs.count((False, False))
    n01 = pairs.count((False, True))
    n10 = pairs.count((True, False))
    n11 = pairs.count((True, True))
    p0, p1 = n01 / (n00 + n01), n11 / (n10 + n11)
    p = (n01 + n11) / len(pairs)
    return -2 * (_xlnp(n00 + n10, 1 - p) + _xlnp(n01 + n11, p)) + 2 * (
        _xlnp(n00, 1 - p0) + _xlnp(n01, p0) + _xlnp(n10, 1 - p1) + _xlnp(n11, p1)
    )


#: Hand-worked: 20 periods, exceptions at 3, 4, 11 and 17. Of the 19 pairs,
#: three enter an exception (2-3, 10-11, 16-17), one stays in one (3-4),
#: three leave one (4-5, 11-12, 17-18), and the other twelve stay out.
SERIES = [i in (3, 4, 11, 17) for i in range(20)]


def test_kupiec_and_christoffersen_against_known_series() -> None:
    """#22: both tests against the formula in floats and scipy's chi-squared tail."""
    counts = transitions(SERIES)
    assert (counts.n00, counts.n01, counts.n10, counts.n11) == (12, 3, 3, 1)
    found = kupiec(20, 4, D("0.95"), FIVE)
    expected = _kupiec(20, 4, 0.95)
    assert _f(found.statistic) == pytest.approx(expected, rel=1e-13)
    assert _f(found.p_value) == pytest.approx(chi2.sf(expected, 1), rel=1e-12)
    assert found.rejected is bool(chi2.sf(expected, 1) < 0.05)

    independence = christoffersen(SERIES, FIVE)
    assert _f(independence.statistic) == pytest.approx(_independence(SERIES), rel=1e-13)
    assert _f(independence.p_value) == pytest.approx(
        chi2.sf(_independence(SERIES), 1), rel=1e-12
    )

    both = conditional_coverage(SERIES, D("0.95"), FIVE)
    total = expected + _independence(SERIES)
    assert _f(both.statistic) == pytest.approx(total, rel=1e-13)
    assert _f(both.p_value) == pytest.approx(chi2.sf(total, 2), rel=1e-12)
    assert both.degrees == 2


def test_an_exception_rate_equal_to_its_expectation_has_no_evidence_against_it() -> None:
    """Five in a hundred at 95%: the ratio is exactly zero and the p-value exactly one."""
    found = kupiec(100, 5, D("0.95"), FIVE)
    assert found.statistic == 0
    assert found.p_value == 1
    assert found.rejected is False


def test_no_exceptions_and_all_exceptions_have_closed_forms() -> None:
    """0 ln 0 = 0: -2 N ln(a) with none, -2 N ln(1 - a) with every period an exception."""
    none = kupiec(250, 0, D("0.99"), FIVE)
    assert _f(none.statistic) == pytest.approx(-2 * 250 * math.log(0.99), rel=1e-14)
    every = kupiec(10, 10, D("0.95"), FIVE)
    assert _f(every.statistic) == pytest.approx(-2 * 10 * math.log(0.05), rel=1e-14)
    assert every.rejected is True


@pytest.mark.parametrize(
    ("hits", "reason"),
    [
        ([False] * 50, "no period follows an exception"),
        ([False] * 49 + [True], "no period follows an exception"),
        ([True] * 50, "no period follows one without an exception"),
    ],
)
def test_independence_is_null_with_its_reason_where_undefined(
    hits: list[bool], reason: str
) -> None:
    found = christoffersen(hits, FIVE)
    assert (found.statistic, found.p_value, found.rejected) == (None, None, None)
    assert found.reason is not None and reason in found.reason
    both = conditional_coverage(hits, D("0.95"), FIVE)
    assert both.statistic is None and both.reason == found.reason


@pytest.mark.parametrize(
    "statistic", ["0", "1E-8", "0.5", "1", "3.841458820694124", "10", "50", "72", "73", "200"]
)
def test_the_chi_squared_tail_against_scipy(statistic: str) -> None:
    x = float(statistic)
    assert float(chi_squared_tail(D(statistic), 1)) == pytest.approx(chi2.sf(x, 1), rel=5e-14)
    assert float(chi_squared_tail(D(statistic), 2)) == pytest.approx(chi2.sf(x, 2), rel=5e-14)


def test_the_series_and_the_continued_fraction_agree_where_they_meet() -> None:
    """Below 6 the error function is a series, above it a continued fraction."""
    for z in ("4", "5", "5.99"):
        series = distributions._erfc(D(z))
        fraction = distributions._erfc_fraction(D(z))
        assert abs(series / fraction - 1) < D("1E-40")


def test_too_few_expected_exceptions_are_refused() -> None:
    """ADR 0067 §7: 250 periods at 99% expect 2.5, and are refused; 500 are tested."""
    var_backtest._require_exceptions(D("0.99"), 500)
    with pytest.raises(ValidationError) as caught:
        var_backtest._require_exceptions(D("0.99"), 250)
    assert caught.value.code == "PT-E-RISKY-SHORT-SAMPLE"
    assert caught.value.context["minimum_periods"] == 500
