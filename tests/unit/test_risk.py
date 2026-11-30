"""The arithmetic of ADR 0051: the deviation, drawdown, and the parity between two series.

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

from portable_core.errors import GipsRefusalError
from portable_core.services.returns import RETURN_CONTEXT
from portable_core.services.risk import (
    Periodicity,
    Series,
    annualized_deviation,
    max_drawdown,
    require_parity,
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
