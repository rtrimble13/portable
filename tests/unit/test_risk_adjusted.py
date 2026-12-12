"""Beta, Jensen's alpha, Treynor, M², Sortino and Calmar (ADR 0065).

Each figure is checked against a reference that is not the code under test:
exact fractions for the arithmetic, ``scipy.stats.linregress`` for the
regression, and the textbook form of M² where the risk-free rate is constant.
Floating point appears only in the references, compared to a stated tolerance.
"""

from __future__ import annotations

import math
import statistics
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest
from scipy import stats

from portable_core.domain.dates import month_end
from portable_core.errors import GipsRefusalError, ValidationError
from portable_core.services.risk import (
    Periodicity,
    Series,
    annualized_deviation,
    annualized_return,
    annualized_sharpe,
    beta,
    calmar,
    downside_deviation,
    jensens_alpha,
    m_squared,
    max_drawdown,
    sortino,
    treynor,
)

#: Twelve months of a portfolio, its benchmark and a varying risk-free rate.
PORTFOLIO = [
    "0.021", "-0.013", "0.034", "0.008", "-0.027", "0.015",
    "0.011", "-0.004", "0.029", "-0.018", "0.006", "0.017",
]  # fmt: skip
BENCHMARK = [
    "0.018", "-0.010", "0.025", "0.012", "-0.031", "0.009",
    "0.014", "-0.007", "0.022", "-0.012", "0.004", "0.013",
]  # fmt: skip
RATES = [
    "0.0030", "0.0031", "0.0032", "0.0033", "0.0034", "0.0035",
    "0.0036", "0.0037", "0.0038", "0.0039", "0.0040", "0.0041",
]  # fmt: skip


def _decimals(values: list[str]) -> list[Decimal]:
    return [Decimal(v) for v in values]


def _excess(values: list[str]) -> list[Decimal]:
    return [Decimal(v) - Decimal(r) for v, r in zip(values, RATES, strict=True)]


def _fractions(values: list[Decimal]) -> list[Fraction]:
    return [Fraction(v) for v in values]


def _close(found: Decimal, expected: Fraction | float, tolerance: str = "1E-28") -> None:
    assert abs(Fraction(found) - Fraction(expected)) <= Fraction(Decimal(tolerance))


def _beta_by_hand(mine: list[Fraction], theirs: list[Fraction]) -> Fraction:
    zero = Fraction(0)
    p_bar = sum(mine, zero) / len(mine)
    b_bar = sum(theirs, zero) / len(theirs)
    moved = sum(((p - p_bar) * (b - b_bar) for p, b in zip(mine, theirs, strict=True)), zero)
    return moved / sum(((b - b_bar) * (b - b_bar) for b in theirs), zero)


def test_beta_is_the_least_squares_slope_of_excess_returns() -> None:
    mine, theirs = _excess(PORTFOLIO), _excess(BENCHMARK)
    found = beta(mine, theirs)
    _close(found, _beta_by_hand(_fractions(mine), _fractions(theirs)))
    fit = stats.linregress(
        [float(b) for b in theirs], [float(p) for p in mine]
    )  # no-float: allow -- the reference regression
    assert abs(float(found) - fit.slope) < 1e-12  # no-float: allow -- reference comparison


def test_the_benchmarks_beta_on_itself_is_exactly_one() -> None:
    theirs = _excess(BENCHMARK)
    assert beta(theirs, theirs) == 1


def test_jensens_alpha_is_the_intercept_times_twelve() -> None:
    mine, theirs = _excess(PORTFOLIO), _excess(BENCHMARK)
    slope = beta(mine, theirs)
    found = jensens_alpha(mine, theirs, slope)
    p, b = _fractions(mine), _fractions(theirs)
    exact = 12 * (sum(p) / len(p) - _beta_by_hand(p, b) * sum(b) / len(b))
    _close(found, exact, "1E-27")
    fit = stats.linregress(
        [float(x) for x in b], [float(x) for x in p]
    )  # no-float: allow -- the reference regression
    assert (
        abs(float(found) - 12 * fit.intercept) < 1e-12
    )  # no-float: allow -- reference comparison


def test_a_benchmark_that_does_not_vary_has_no_beta() -> None:
    flat = [Decimal("0.001")] * 12
    with pytest.raises(ValidationError) as refused:
        beta(_excess(PORTFOLIO), flat)
    assert refused.value.code == "PT-E-RISK-BETA-UNDEFINED"


def test_treynor_is_the_annual_mean_excess_over_beta() -> None:
    mine, theirs = _excess(PORTFOLIO), _excess(BENCHMARK)
    slope = beta(mine, theirs)
    p = _fractions(mine)
    _close(treynor(mine, slope), 12 * (sum(p) / len(p)) / Fraction(slope), "1E-27")


@pytest.mark.parametrize("slope", [Decimal(0), Decimal("-0.4")])
def test_treynor_over_a_beta_of_zero_or_below_is_refused(slope: Decimal) -> None:
    with pytest.raises(ValidationError) as refused:
        treynor(_excess(PORTFOLIO), slope)
    assert refused.value.code == "PT-E-RISK-TREYNOR-UNDEFINED"


def test_m_squared_at_a_constant_rate_is_the_textbook_form() -> None:
    """r_f + Sharpe x benchmark sigma when the rate is constant: the CFA curriculum's form."""
    rate = Decimal("0.0035")
    mine = [Decimal(v) - rate for v in PORTFOLIO]
    theirs = [Decimal(v) - rate for v in BENCHMARK]
    found, own = m_squared(mine, theirs, [rate] * 12)
    sharpe = float(annualized_sharpe(mine))  # no-float: allow -- the reference arithmetic
    sigma_b = statistics.stdev(float(v) for v in BENCHMARK) * math.sqrt(
        12
    )  # no-float: allow -- reference
    assert (
        abs(float(found) - (12 * float(rate) + sharpe * sigma_b)) < 1e-12
    )  # no-float: allow -- reference comparison
    _close(own, 12 * sum(Fraction(Decimal(v)) for v in BENCHMARK) / 12, "1E-28")


def test_m_squared_less_the_benchmarks_is_the_sharpe_gap_times_its_risk() -> None:
    mine, theirs = _excess(PORTFOLIO), _excess(BENCHMARK)
    found, own = m_squared(mine, theirs, _decimals(RATES))
    gap = (annualized_sharpe(mine) - annualized_sharpe(theirs)) * annualized_deviation(theirs)
    _close(found - own, Fraction(gap), "1E-28")
    # The benchmark's own M² is its own mean monthly return x 12, arithmetic.
    _close(own, sum(_fractions(_decimals(BENCHMARK))), "1E-28")


def test_downside_deviation_counts_every_month_and_only_shortfalls() -> None:
    excess = _excess(PORTFOLIO)
    shortfall = sum(min(e, Fraction(0)) ** 2 for e in _fractions(excess)) / len(excess)
    expected = math.sqrt(float(shortfall) * 12)  # no-float: allow -- the reference arithmetic
    assert (
        abs(float(downside_deviation(excess)) - expected) < 1e-15
    )  # no-float: allow -- reference comparison
    # Squared, the deviation is exact to the context's precision.
    _close(downside_deviation(excess) ** 2, shortfall * 12, "1E-30")


def test_sortino_shares_the_sharpe_ratios_numerator() -> None:
    excess = _excess(PORTFOLIO)
    deviation, ratio = sortino(excess)
    e = _fractions(excess)
    _close(ratio, 12 * (sum(e) / len(e)) / Fraction(deviation), "1E-27")
    assert deviation == downside_deviation(excess)


def test_no_shortfall_refuses_the_sortino_ratio_and_not_the_deviation() -> None:
    above = [Decimal("0.01"), Decimal("0.02"), Decimal(0)]
    assert downside_deviation(above) == 0
    with pytest.raises(ValidationError) as refused:
        sortino(above)
    assert refused.value.code == "PT-E-RISK-SORTINO-UNDEFINED"


def _series(values: list[str], months: int = 36) -> Series:
    """*values* repeated over *months* month ends from February 2022."""
    points = [
        (
            month_end(date(2022 + (1 + i) // 12, (1 + i) % 12 + 1, 1)),
            Decimal(values[i % len(values)]),
        )
        for i in range(months)
    ]
    return Series(Periodicity.MONTHLY, date(2022, 1, 31), tuple(points))


def test_calmar_is_the_annualized_return_over_the_drawdowns_size() -> None:
    series = _series(PORTFOLIO)
    drawdown = max_drawdown(series)
    rate = annualized_return(series)
    growth = math.prod(1 + float(v) for _, v in series.points)  # no-float: allow -- reference
    assert (
        abs(float(rate) - (growth ** (1 / 3) - 1)) < 1e-12
    )  # no-float: allow -- reference comparison
    _close(calmar(rate, drawdown), Fraction(rate) / -Fraction(drawdown.depth), "1E-28")


def test_no_drawdown_refuses_the_calmar_ratio() -> None:
    series = _series(["0.01"])
    with pytest.raises(ValidationError) as refused:
        calmar(annualized_return(series), max_drawdown(series))
    assert refused.value.code == "PT-E-RISK-CALMAR-UNDEFINED"


def test_the_report_wiring_computes_each_capm_figure_from_excess_returns() -> None:
    """The private path `pert risk` takes, on a benchmark that varies (ADR 0065 §7)."""
    from portable_core.services.risk import _capm

    mine, theirs = _series(PORTFOLIO), _series(BENCHMARK)
    rates = [Decimal(RATES[i % 12]) for i in range(36)]
    found = _capm(mine, theirs, rates, None)
    p = [v - r for v, r in zip(mine.values, rates, strict=True)]
    b = [v - r for v, r in zip(theirs.values, rates, strict=True)]
    slope = beta(p, b)
    assert found["beta"] == slope
    assert found["jensens_alpha"] == jensens_alpha(p, b, slope)
    assert found["treynor"] == treynor(p, slope)
    assert (found["m_squared"], found["benchmark_m_squared"]) == m_squared(p, b, rates)
    assert not any(key.endswith("_refusal") for key in found)


@pytest.mark.gips
def test_port_gips_f03_beta_across_periodicities_is_refused() -> None:
    """A monthly portfolio set beside a daily benchmark gives no beta at all."""
    from portable_core.services.risk import _capm

    mine = _series(PORTFOLIO)
    daily = Series(Periodicity.DAILY, mine.after, mine.points)
    with pytest.raises(GipsRefusalError) as refused:
        _capm(mine, daily, [Decimal("0.003")] * 36, None)
    assert refused.value.code == "PT-E-GIPS-RISK-PERIODICITY"
