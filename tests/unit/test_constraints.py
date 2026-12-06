"""Constraints are hard, recorded, and an infeasible set is diagnosed. Issue #17, ADR 0061 §4.

Three assets with a covariance written out:

    A  20% volatility    B  30%    C  15%

Left alone, minimum variance puts most of the weight in C. Each test then
constrains it and checks the returned weights against the constraint
directly, in `Decimal`, with nothing but the solver's tolerance to spare.
"""

from __future__ import annotations

from decimal import Decimal as D
from decimal import localcontext

import numpy as np
import pytest

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INFEASIBLE, E_OPT_INPUT
from portable_core.optimize.constraints import (
    Box,
    Budget,
    Group,
    NoTradeBand,
    TrackingError,
    Turnover,
)
from portable_core.optimize.problem import Objective, Optimized, optimize

pytestmark = pytest.mark.unit

ASSETS = ("A", "B", "C")
COV = [
    [D("0.04"), D("0.006"), D("0.002")],
    [D("0.006"), D("0.09"), D("0.01")],
    [D("0.002"), D("0.01"), D("0.0225")],
]
MU = [D("0.06"), D("0.09"), D("0.04")]
#: The solver's tolerance, plus the 1e-10 rounding of every weight.
SLACK = D("1E-7")
MIN_VAR = Objective.MINIMUM_VARIANCE


def _total(result: Optimized) -> D:
    with localcontext() as ctx:
        ctx.prec = 40
        return sum(result.weights, D(0))


def _te(result: Optimized, benchmark: dict[str, D]) -> float:
    active = np.array([float(result.weight(a) - benchmark[a]) for a in ASSETS])
    sigma = np.array([[float(v) for v in row] for row in COV])
    return float(np.sqrt(active @ sigma @ active))


# ── each constraint holds ────────────────────────────────────────────────────


def test_the_default_set_is_fully_invested_and_long_only() -> None:
    result = optimize(ASSETS, COV, objective=MIN_VAR)
    assert abs(_total(result) - 1) <= SLACK
    assert all(w >= -SLACK for w in result.weights)
    assert [(c.name, c.default) for c in result.constraints] == [
        ("budget", True),
        ("box", True),
    ]


def test_box_caps_hold() -> None:
    unconstrained = optimize(ASSETS, COV, objective=MIN_VAR)
    assert unconstrained.weight("C") > D("0.5")
    result = optimize(ASSETS, COV, [Box(default_upper=D("0.4"))], objective=MIN_VAR)
    assert all(w <= D("0.4") + SLACK for w in result.weights)
    assert "box" in result.active


def test_dollar_neutral_budget_holds() -> None:
    result = optimize(
        ASSETS,
        COV,
        [Budget(total=D(0)), Box(default_lower=D("-0.5"), default_upper=D("0.5"))],
        objective=Objective.MEAN_VARIANCE,
        expected=MU,
        risk_aversion=D(3),
    )
    assert abs(_total(result)) <= SLACK
    assert all(D("-0.5") - SLACK <= w <= D("0.5") + SLACK for w in result.weights)


def test_group_cap_is_hard() -> None:
    """C alone would take most of the book; A and C together are capped at 0.5."""
    group = Group("A and C", {"A": D(1), "C": D(1)}, upper=D("0.5"))
    result = optimize(ASSETS, COV, [group], objective=MIN_VAR)
    assert result.weight("A") + result.weight("C") <= D("0.5") + SLACK
    assert "A and C" in result.active


def test_a_group_member_counts_at_its_share() -> None:
    group = Group("half of C", {"C": D("0.5")}, upper=D("0.2"))
    result = optimize(ASSETS, COV, [group], objective=MIN_VAR)
    assert result.weight("C") / 2 <= D("0.2") + SLACK


def test_turnover_cap_holds_and_rotation_is_reported() -> None:
    current = {"A": D("0.5"), "B": D("0.5"), "C": D(0)}
    result = optimize(ASSETS, COV, [Turnover(cap=D("0.1"))], objective=MIN_VAR, current=current)
    assert result.turnover is not None
    assert result.turnover.one_way <= D("0.1") + SLACK
    with localcontext() as ctx:
        ctx.prec = 40
        by_hand = sum((abs(result.weight(a) - current[a]) for a in ASSETS), D(0)) / 2
    assert result.turnover.one_way == by_hand
    assert "turnover" in result.active


def test_turnover_counts_cash_and_rotation_does_not() -> None:
    """Deploying cash into A is turnover, and no rotation between securities."""
    current = {"A": D("0.2"), "B": D("0.2"), "C": D("0.6")}
    band = NoTradeBand(
        width=D(0), targets={"A": D("0.4"), "B": D("0.2"), "C": D("0.4")}, source="test"
    )
    result = optimize(
        ASSETS, COV, [band], objective=MIN_VAR, current=current, cash=frozenset({"C"})
    )
    assert result.turnover is not None
    assert abs(result.turnover.one_way - D("0.2")) <= SLACK
    assert abs(result.turnover.bought - D("0.2")) <= SLACK
    assert result.turnover.sold <= SLACK
    assert result.turnover.rotation <= SLACK


def test_tracking_error_cap_holds() -> None:
    benchmark = {"A": D("0.4"), "B": D("0.4"), "C": D("0.2")}
    free = optimize(ASSETS, COV, objective=MIN_VAR)
    assert _te(free, benchmark) > 0.05
    result = optimize(
        ASSETS,
        COV,
        [TrackingError(cap=D("0.05"), benchmark=benchmark, source="test")],
        objective=MIN_VAR,
    )
    assert _te(result, benchmark) <= 0.05 + 1e-7
    assert "tracking_error" in result.active


def test_mean_variance_matches_its_closed_form() -> None:
    """With the budget alone: w = (1/delta) S^-1 (mu - lambda 1), lambda chosen so sum w = 1."""
    sigma = np.array([[float(v) for v in row] for row in COV])
    mu = np.array([float(v) for v in MU])
    inverse = np.linalg.inv(sigma)
    ones = np.ones(3)
    delta = 3.0
    lam = (ones @ inverse @ mu - delta) / (ones @ inverse @ ones)
    closed = inverse @ (mu - lam * ones) / delta
    result = optimize(
        ASSETS,
        COV,
        [Box(default_lower=None)],
        objective=Objective.MEAN_VARIANCE,
        expected=MU,
        risk_aversion=D(3),
    )
    assert np.max(np.abs(np.array([float(w) for w in result.weights]) - closed)) < 1e-6


# ── the no-trade band ────────────────────────────────────────────────────────


def test_no_trade_band_reports_achieved_not_target() -> None:
    """A is within 0.05 of its target and is held; B and C are outside and end in the band."""
    current = {"A": D("0.32"), "B": D("0.10"), "C": D("0.58")}
    targets = {"A": D("0.30"), "B": D("0.30"), "C": D("0.40")}
    band = NoTradeBand(width=D("0.05"), targets=targets, source="model")
    result = optimize(ASSETS, COV, [band], objective=MIN_VAR, current=current)
    lines = {line.asset: line for line in result.bands}
    assert lines["A"].held
    assert abs(lines["A"].achieved - D("0.32")) <= SLACK
    assert lines["A"].achieved != lines["A"].target
    assert abs(lines["A"].distance - D("0.02")) <= SLACK
    for asset in ("B", "C"):
        line = lines[asset]
        assert not line.held
        assert line.achieved == result.weight(asset)
        assert abs(line.achieved - line.target) <= D("0.05") + SLACK
        assert line.target == targets[asset]


def test_a_band_needs_a_target_for_every_asset() -> None:
    band = NoTradeBand(width=D("0.05"), targets={"A": D(1)}, source="model")
    with pytest.raises(ValidationError, match="one value per asset"):
        optimize(ASSETS, COV, [band], objective=MIN_VAR, current=dict.fromkeys(ASSETS, D(0)))


# ── infeasibility and the record ─────────────────────────────────────────────


def test_infeasible_constraints_are_diagnosed_not_defaulted() -> None:
    """A and B each at least 0.2, and together at most 0.3: the box and the group conflict.

    The budget plays no part, and is not named."""
    box = Box(lower={"A": D("0.2"), "B": D("0.2")})
    group = Group("A and B", {"A": D(1), "B": D(1)}, upper=D("0.3"))
    with pytest.raises(ValidationError) as refused:
        optimize(ASSETS, COV, [box, group], objective=MIN_VAR)
    error = refused.value
    assert error.code == E_OPT_INFEASIBLE
    assert error.context["conflict"] == ["box", "A and B"]
    assert error.context["rows"] == ["box: A >= 0.2", "box: B >= 0.2", "A and B: weight <= 0.3"]
    assert "box and A and B conflict" in error.message
    assert error.context["slack"]  # how far the rows would have to give


def test_constraints_recorded_on_result() -> None:
    group = Group("A and C", {"A": D(1), "C": D(1)}, upper=D("0.5"))
    turnover = Turnover(cap=D("0.9"))
    current = {"A": D("0.2"), "B": D("0.3"), "C": D("0.5")}
    result = optimize(ASSETS, COV, [group, turnover], objective=MIN_VAR, current=current)
    records = {c.name: c for c in result.constraints}
    assert list(records) == ["budget", "box", "A and C", "turnover"]
    assert records["budget"].default and records["box"].default
    assert not records["A and C"].default
    assert ("upper", "0.5") in records["A and C"].parameters
    assert ("member.C", "1") in records["A and C"].parameters
    assert records["A and C"].active
    assert not records["turnover"].active
    (row,) = records["A and C"].rows
    assert row.label == "A and C: weight <= 0.5"
    assert row.bound == D("0.5")
    assert abs(row.value - D("0.5")) <= SLACK
    assert result.active == ("budget", "A and C")


def test_an_unknown_asset_is_refused() -> None:
    with pytest.raises(ValidationError) as refused:
        optimize(ASSETS, COV, [Group("x", {"Z": D(1)}, upper=D("0.1"))], objective=MIN_VAR)
    assert refused.value.code == E_OPT_INPUT


def test_two_constraints_with_one_name_are_refused() -> None:
    with pytest.raises(ValidationError, match="names more than one"):
        optimize(
            ASSETS,
            COV,
            [Turnover(cap=D("0.1")), Turnover(cap=D("0.2"))],
            objective=MIN_VAR,
            current=dict.fromkeys(ASSETS, D(1) / 3),
        )


def test_mean_variance_has_no_default_risk_aversion() -> None:
    with pytest.raises(ValidationError, match="risk aversion"):
        optimize(ASSETS, COV, objective=Objective.MEAN_VARIANCE, expected=MU)
