"""The arithmetic of ADR 0051: the deviation, drawdown, Sharpe, and series parity.

The figures over a real walk are the integration tests'
(`tests/integration/test_pert_risk_cli.py`). These hold the functions they
are made from to references computed another way: `statistics.stdev`, which
works in exact fractions over `Decimal`s, and drawdowns worked by hand.
"""

from __future__ import annotations

import statistics
from datetime import date
from decimal import Decimal as D
from decimal import localcontext

import pytest

from portable_core.domain.dates import month_end
from portable_core.domain.enums import BenchmarkReturnType
from portable_core.domain.models import Benchmark
from portable_core.errors import GipsRefusalError, ValidationError
from portable_core.persistence.repositories import Repositories
from portable_core.services.benchmarks import in_effect
from portable_core.services.returns import RETURN_CONTEXT
from portable_core.services.risk import (
    Periodicity,
    Series,
    active_returns,
    annualized_deviation,
    annualized_sharpe,
    assign_risk_free,
    capture,
    information_ratio,
    max_drawdown,
    require_parity,
    risk_free_history,
    risk_free_return,
    tracking_error,
)

pytestmark = pytest.mark.unit

AFTER = date(2024, 12, 31)


def _series(*values: str, periodicity: Periodicity = Periodicity.MONTHLY) -> Series:
    ends = [date(2025, month, 28) for month in range(1, len(values) + 1)]
    return Series(periodicity, AFTER, tuple(zip(ends, (D(v) for v in values), strict=True)))


# ── the deviation ────────────────────────────────────────────────────────────────────────


@pytest.mark.gips
def test_port_gips_f01_stddev_is_the_sample_deviation_times_root_12() -> None:
    """Divided by n - 1 (ADR 0051, answer 2), against statistics.stdev."""
    values = [D(f"0.0{(i * 7) % 9}") - D("0.04") for i in range(36)]
    with localcontext(RETURN_CONTEXT):
        reference = statistics.stdev(values) * D(12).sqrt()
    assert abs(annualized_deviation(values) - reference) < D("1e-30")


def test_the_sample_deviation_is_not_the_population_deviation() -> None:
    """Over 36 months the two differ by sqrt(36/35): the choice is visible."""
    values = [D("0.01"), D("-0.02"), D("0.03")] * 12
    with localcontext(RETURN_CONTEXT):
        population = statistics.pstdev(values) * D(12).sqrt()
        ratio = annualized_deviation(values) / population
        assert abs(ratio - (D(36) / D(35)).sqrt()) < D("1e-30")


def test_a_constant_series_deviates_by_exactly_zero() -> None:
    """Cash (0%) every month: 0, written as 0."""
    found = annualized_deviation([D(0)] * 36)
    assert found == 0
    assert str(found) == "0"


# ── drawdown ─────────────────────────────────────────────────────────────────


def test_a_drawdown_by_hand_with_its_peak_trough_and_recovery() -> None:
    """Wealth 1.1, 0.88, 0.924, 1.1088: from 1.1 to 0.88 is -20%, recovered at 1.1088."""
    found = max_drawdown(_series("0.1", "-0.2", "0.05", "0.2"))

    assert found.depth == D("-0.2")
    assert (found.peak, found.trough, found.recovery) == (
        date(2025, 1, 28),
        date(2025, 2, 28),
        date(2025, 4, 28),
    )
    assert found.points == 4


def test_an_unrecovered_drawdown_has_no_recovery_date() -> None:
    found = max_drawdown(_series("0.1", "-0.2", "0.05"))
    assert found.recovery is None
    assert found.trough == date(2025, 2, 28)


def test_a_fall_from_the_first_close_peaks_at_the_start() -> None:
    """The index starts at 1 at the close before the first period, a peak like any other."""
    found = max_drawdown(_series("-0.1", "0.2"))
    assert (found.depth, found.peak, found.trough, found.recovery) == (
        D("-0.1"),
        AFTER,
        date(2025, 1, 28),
        date(2025, 2, 28),
    )


def test_no_fall_is_a_zero_drawdown_with_no_dates() -> None:
    found = max_drawdown(_series("0.01", "0", "0.02"))
    assert found.depth == 0
    assert (found.peak, found.trough, found.recovery) == (None, None, None)


def test_the_deepest_fall_wins_not_the_latest() -> None:
    """-10% then recovered, then -5%: the first is reported."""
    found = max_drawdown(_series("-0.1", "0.2", "-0.05"))
    assert found.depth == D("-0.1")


# ── parity ───────────────────────────────────────────────────────────────────


@pytest.mark.gips
def test_risk_measure_periodicity_parity() -> None:
    """PORT-GIPS-F03: a portfolio and a benchmark series at different periodicities."""
    monthly = _series("0.01", "0.02")
    daily = _series("0.01", "0.02", periodicity=Periodicity.DAILY)
    with pytest.raises(GipsRefusalError) as refused:
        require_parity(monthly, daily)
    assert refused.value.code == "PT-E-GIPS-RISK-PERIODICITY"


def test_parity_also_needs_the_same_periods() -> None:
    with pytest.raises(GipsRefusalError):
        require_parity(_series("0.01", "0.02"), _series("0.01", "0.02", "0.03"))
    require_parity(_series("0.01", "0.02"), _series("0.03", "-0.01"))


# ── the Sharpe ratio (phase 2) ───────────────────────────────────────────────


def test_the_sharpe_ratio_is_root_12_times_mean_over_sample_deviation_of_excess() -> None:
    """ADR 0051 §4: the deviation of the excess returns (Sharpe 1994), sample."""
    excess = [D("0.01"), D("-0.005"), D("0.02"), D("0.003")] * 9
    with localcontext(RETURN_CONTEXT):
        reference = D(12).sqrt() * statistics.mean(excess) / statistics.stdev(excess)
    assert abs(annualized_sharpe(excess) - reference) < D("1e-30")


def test_excess_returns_that_never_vary_have_no_ratio() -> None:
    with pytest.raises(ValidationError) as refused:
        annualized_sharpe([D("0.001")] * 36)
    assert refused.value.code == "PT-E-RISK-SHARPE-UNDEFINED"


def _series_in(
    repos: Repositories, name: str, levels: dict[str, str], **fields: object
) -> None:
    benchmark_id = repos.benchmarks.add(
        Benchmark(
            benchmark_id=0,
            name=name,
            description=f"{name}, a T-bill fund",
            return_type=BenchmarkReturnType(str(fields.get("return_type", "total_return"))),
        )
    )
    for day, level in levels.items():
        repos.benchmarks.put_level(
            benchmark_id, date.fromisoformat(day), D(level), source="test"
        )


RATE = {"2024-12-31": "100", "2025-01-31": "100.4", "2025-02-28": "100.75"}


def test_a_risk_free_assignment_is_refused_when_it_cannot_stand(repos: Repositories) -> None:
    _series_in(repos, "Bills TR", RATE)
    _series_in(repos, "Bills price", RATE, return_type="price_only")

    def refused(name: str, on: date, reason: str = "cash alternative") -> str:
        with pytest.raises(ValidationError) as caught:
            assign_risk_free(repos, name, effective_from=on, reason=reason)
        assert caught.value.code == "PT-E-RISK-FREE-ASSIGNMENT"
        return caught.value.message

    assert "no series 'Nope'" in refused("Nope", date(2025, 1, 1))
    assert "price-only" in refused("Bills price", date(2025, 1, 1))
    assert "needs a reason" in refused("Bills TR", date(2025, 1, 1), reason=" ")
    assert "no level before 2024-12-31" in refused("Bills TR", date(2024, 12, 31))

    made = assign_risk_free(repos, "Bills TR", effective_from=date(2025, 1, 1), reason="x")
    assert made.series.name == "Bills TR"
    assert "already assigned" in refused("Bills TR", date(2025, 1, 1))
    # It is the risk-free rate, not the benchmark.
    assert in_effect(repos, date(2025, 2, 28)).is_default


def test_the_rate_over_a_month_is_read_from_its_levels(repos: Repositories) -> None:
    _series_in(repos, "Bills TR", RATE)
    assign_risk_free(repos, "Bills TR", effective_from=date(2025, 1, 1), reason="x")
    history = risk_free_history(repos)

    found = risk_free_return(
        repos, after=date(2025, 1, 31), through=date(2025, 2, 28), history=history
    )
    with localcontext(RETURN_CONTEXT):
        assert found.value == D("100.75") / D("100.4") - 1


def test_days_before_any_rate_have_none_never_zero(repos: Repositories) -> None:
    """ADR 0051 §3: no default. A month before the first assignment has no rate."""
    found = risk_free_return(
        repos, after=date(2024, 11, 30), through=date(2024, 12, 31), history=[]
    )
    assert found.value is None
    assert found.refusal is not None
    assert found.refusal.code == "PT-E-RISK-NO-RISK-FREE"

    _series_in(repos, "Bills TR", RATE)
    assign_risk_free(repos, "Bills TR", effective_from=date(2025, 1, 1), reason="x")
    early = risk_free_return(
        repos,
        after=date(2024, 11, 30),
        through=date(2024, 12, 31),
        history=risk_free_history(repos),
    )
    assert early.value is None
    assert "before 2025-01-01" in early.refusal.message  # type: ignore[union-attr]


# ── relative to the benchmark (ADR 0054) ─────────────────────────────────────


def _months(values: list[D]) -> Series:
    """Monthly closes from January 2023, after the close of 2022-12-31."""
    ends = []
    first = date(2023, 1, 1)
    for _ in values:
        ends.append(month_end(first))
        first = date(first.year + first.month // 12, first.month % 12 + 1, 1)
    return Series(
        Periodicity.MONTHLY, date(2022, 12, 31), tuple(zip(ends, values, strict=True))
    )


_PORTFOLIO = [D(f"0.0{(i * 7) % 9}") - D("0.035") for i in range(36)]
_BENCHMARK = [D(f"0.0{(i * 5) % 8}") - D("0.03") for i in range(36)]


@pytest.mark.gips
def test_port_gips_f03_tracking_error_is_the_deviation_of_active_returns() -> None:
    """The sample deviation of portfolio less benchmark, x sqrt(12): statistics.stdev."""
    portfolio, benchmark = _months(_PORTFOLIO), _months(_BENCHMARK)
    with localcontext(RETURN_CONTEXT):
        active = [p - b for p, b in zip(_PORTFOLIO, _BENCHMARK, strict=True)]
        reference = statistics.stdev(active) * D(12).sqrt()
    assert list(active_returns(portfolio, benchmark)) == active
    assert abs(tracking_error(portfolio, benchmark) - reference) < D("1e-30")


def test_the_information_ratio_is_the_annualized_active_return_over_tracking_error() -> None:
    """Thirty-six months from 2022-12-31 are exactly three years: each side's cube root.

    The reference is computed in binary floating point, which the code never
    uses, so it is an independent check to a tolerance, not a copy.
    """
    portfolio, benchmark = _months(_PORTFOLIO), _months(_BENCHMARK)

    def annual(values: list[D]) -> float:
        growth = 1.0
        for value in values:
            growth *= 1 + float(value)
        return float(growth ** (1 / 3) - 1)

    active, ratio = information_ratio(portfolio, benchmark)
    expected = annual(_PORTFOLIO) - annual(_BENCHMARK)
    assert abs(float(active) - expected) < 1e-12
    assert abs(float(ratio) - expected / float(tracking_error(portfolio, benchmark))) < 1e-10


def test_an_active_return_that_never_varies_has_no_information_ratio() -> None:
    portfolio = _months([value + D("0.001") for value in _BENCHMARK])
    with pytest.raises(ValidationError) as refused:
        information_ratio(portfolio, _months(_BENCHMARK))
    assert refused.value.code == "PT-E-RISK-INFORMATION-RATIO-UNDEFINED"


def test_capture_by_hand_with_a_flat_month_in_neither_set() -> None:
    """Morningstar's: the annualized geometric mean over the months, portfolio over benchmark.

    Up months are the first, fourth and sixth (3 of them, so ^(12/3) = ^4);
    down months the second and fifth (^6); the third is flat and in neither.
    Integer powers, so the reference is exact arithmetic done another way.
    """
    benchmark = _series("0.02", "-0.01", "0", "0.03", "-0.02", "0.01")
    portfolio = _series("0.01", "-0.02", "0.005", "0.02", "-0.01", "0.015")
    with localcontext(RETURN_CONTEXT):
        up = ((D("1.01") * D("1.02") * D("1.015")) ** 4 - 1) / (
            (D("1.02") * D("1.03") * D("1.01")) ** 4 - 1
        )
        down = ((D("0.98") * D("0.99")) ** 6 - 1) / ((D("0.99") * D("0.98")) ** 6 - 1)
    up_found, up_months = capture(portfolio, benchmark, up=True)
    down_found, down_months = capture(portfolio, benchmark, up=False)
    assert (up_months, down_months) == (3, 2)
    assert abs(up_found - up) < D("1e-28")
    assert abs(down_found - down) < D("1e-28")
    assert abs(down_found - 1) < D("1e-28")  # the same two falls, in another order


def test_capture_over_no_months_of_its_kind_is_refused_not_zero() -> None:
    rising = _series("0.01", "0.02", "0")
    with pytest.raises(ValidationError) as refused:
        capture(_series("0.02", "-0.01", "0.01"), rising, up=False)
    assert refused.value.code == "PT-E-RISK-NO-DOWN-MONTHS"
    with pytest.raises(ValidationError) as refused:
        capture(_series("0.02", "-0.01", "0.01"), _series("0", "0", "0"), up=True)
    assert refused.value.code == "PT-E-RISK-NO-UP-MONTHS"


@pytest.mark.gips
def test_relative_figures_refuse_a_periodicity_mismatch() -> None:
    """PORT-GIPS-F03: the portfolio and benchmark legs at one periodicity, or nothing."""
    monthly = _series("0.01", "0.02")
    daily = _series("0.01", "0.02", periodicity=Periodicity.DAILY)
    for figure in (
        lambda: tracking_error(monthly, daily),
        lambda: capture(monthly, daily, up=True),
        lambda: information_ratio(monthly, daily),
    ):
        with pytest.raises(GipsRefusalError):
            figure()
