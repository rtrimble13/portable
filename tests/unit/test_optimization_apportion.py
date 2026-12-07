"""A target's weights stated to a precision by largest remainder. Issue #18, ADR 0061 §7.

What `po optimize --write-to` writes into a custom `.bmk`: weights that sum
to exactly 1, as `index_definition.reconstitute` requires, each within one
step of the precision of the solver's.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from portable_core.decimals import money_context
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.services.optimization_writeback import (
    DEFAULT_PRECISION,
    apportion,
    check_precision,
)


def _written(weights: dict[str, D], precision: D = DEFAULT_PRECISION) -> dict[str, D]:
    return {a.asset: a.written for a in apportion(weights, precision).lines}


def test_written_weights_sum_to_exactly_one_and_ties_go_by_name() -> None:
    with money_context():
        third = D(1) / 3
    written = _written({"CHAR": third, "ALFA": third, "BRAV": third})
    assert written == {"ALFA": D("0.3334"), "BRAV": D("0.3333"), "CHAR": D("0.3333")}
    assert sum(written.values()) == 1


def test_each_written_weight_is_within_one_step_of_the_solvers() -> None:
    weights = {"A": D("0.4123456789"), "B": D("0.3376543211"), "C": D("0.25")}
    shares = apportion(weights, D("0.001"))
    assert sum(a.written for a in shares.lines) == 1
    for a in shares.lines:
        assert abs(a.move) < D("0.001")
        assert a.move == a.written - a.solved
    assert shares.largest_move == max(abs(a.move) for a in shares.lines)


def test_a_weight_that_rounds_to_nothing_leaves_the_membership() -> None:
    shares = apportion({"A": D("0.99996"), "B": D("0.00004")})
    assert [a.asset for a in shares.kept] == ["A"]
    assert shares.kept[0].written == 1
    assert shares.dropped == ("B",)
    assert shares.largest_move == D("0.00004")


def test_a_weight_at_the_solvers_noise_is_not_reported_dropped() -> None:
    """1e-10 is zero within the solver's feasibility tolerance: nothing was held."""
    shares = apportion({"A": D("0.9999999999"), "B": D("1E-10")})
    assert [a.asset for a in shares.kept] == ["A"]
    assert shares.dropped == ()


def test_a_weight_just_below_zero_is_zero() -> None:
    shares = apportion({"A": D("1.0000000001"), "B": D("-1E-10")})
    assert {a.asset: a.written for a in shares.lines} == {"A": D("1.0000"), "B": D("0.0000")}


def test_a_short_is_refused_not_clipped() -> None:
    with pytest.raises(ValidationError, match="sells B short") as refused:
        apportion({"A": D("1.1"), "B": D("-0.1")})
    assert refused.value.code == E_OPT_INPUT


def test_weights_that_do_not_sum_to_one_are_refused() -> None:
    with pytest.raises(ValidationError, match="not 1 within") as refused:
        apportion({"A": D("0.5"), "B": D("0.4")})
    assert refused.value.code == E_OPT_INPUT


@pytest.mark.parametrize("precision", ["0.01", "0.0001", "1E-10"])
def test_a_power_of_ten_from_a_percent_to_the_solvers_quantum_is_a_precision(
    precision: str,
) -> None:
    check_precision(D(precision))


@pytest.mark.parametrize("precision", ["0.0005", "0.1", "1", "1E-11", "-0.001", "0", "NaN"])
def test_any_other_precision_is_refused(precision: str) -> None:
    with pytest.raises(ValidationError, match="not a power of ten") as refused:
        check_precision(D(precision))
    assert refused.value.code == E_OPT_INPUT
