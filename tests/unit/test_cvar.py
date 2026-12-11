"""Minimum CVaR, a CVaR limit, and the mean-CVaR frontier. ADR 0061 §8; issue #90.

CVaR is checked three ways, none of them through the code under test:

* A fixed portfolio's CVaR over a fixed scenario set equals a hand
  computation in ``Decimal``, for a whole tail, a fractional one, and one
  smaller than a single scenario.
* Minimum CVaR matches skfolio's ``MeanRisk`` at the same confidence, and the
  same Rockafellar-Uryasev linear program written out by hand and solved by
  ``scipy.optimize.linprog`` (HiGHS, no CVXPY): CVaR to 1e-8 and weights to
  1e-6, the precision Clarabel and HiGHS stop at. On this scenario set the
  minimizer is unique, so the weights are compared as well as the value.
* A CVaR limit's recorded value is the exact CVaR of the weights found, never
  the program's upper bound on it.

Riskfolio-Lib, which issue #90 names beside skfolio, is not used: it would
bring some sixty packages into the development install, and the linear
program is checked independently without it (ADR 0061, as built: #90 part 2).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal as D
from decimal import localcontext
from typing import Any

import numpy as np
import pytest
from scipy.optimize import linprog

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INFEASIBLE, E_OPT_INPUT
from portable_core.optimize.blocks import cvar_of, tail
from portable_core.optimize.constraints import Box, CvarLimit
from portable_core.optimize.estimate import (
    History,
    Provenance,
    ScenarioMethod,
    Scenarios,
    scenarios,
)
from portable_core.optimize.problem import (
    Objective,
    Optimized,
    Risk,
    cvar_at,
    frontier,
    optimize,
)
from portable_core.services import tail_risk

pytestmark = pytest.mark.unit

ASSETS = tuple(f"A{i}" for i in range(6))
#: How close two solves of the same linear program agree on its value.
VALUE_CLOSE = 1e-8
#: How close they agree on the weights, where the minimizer is unique.
WEIGHTS_CLOSE = 1e-6
CONFIDENCES = ("0.9", "0.95", "0.975")


def _returns() -> Any:
    """Ten years of monthly returns on six correlated assets."""
    rng = np.random.default_rng(11)
    loading = rng.normal(size=(6, 6)) * 0.02
    covariance = loading @ loading.T + np.diag(rng.uniform(1e-4, 9e-4, 6))
    return rng.multivariate_normal(np.full(6, 0.005), covariance, size=120)


def _set(values: Any, assets: Sequence[str] = ASSETS) -> Scenarios:
    return Scenarios(
        assets=tuple(assets),
        values=values,
        provenance=Provenance(
            source="test", method="historical", parameters=(), months=(), input_hash="test"
        ),
    )


def _covariance(values: Any) -> list[list[D]]:
    """Annualized and exactly symmetric, from the upper triangle."""
    found = np.cov(values, rowvar=False) * 12
    size = found.shape[0]
    return [
        [D(repr(float(found[min(i, j), max(i, j)]))) for j in range(size)] for i in range(size)
    ]


def _floats(found: Optimized) -> Any:
    return np.array([float(w) for w in found.weights])


def _linprog(values: Any, confidence: D, floor: tuple[Any, float] | None = None) -> Any:
    """Minimum CVaR as the bare linear program: x = (w, zeta, u), long-only, fully invested.

    minimize zeta + sum(u) / k  subject to  u >= -R w - zeta,  u >= 0.
    """
    count, size = values.shape
    k = float((1 - confidence) * count)
    cost = np.concatenate([np.zeros(size), [1.0], np.full(count, 1 / k)])
    upper = np.hstack([-values, -np.ones((count, 1)), -np.eye(count)])
    bound = np.zeros(count)
    if floor is not None:
        mu, at_least = floor
        upper = np.vstack([upper, np.concatenate([-mu, [0.0], np.zeros(count)])])
        bound = np.append(bound, -at_least)
    equal = np.concatenate([np.ones(size), [0.0], np.zeros(count)])[None, :]
    bounds = [(0, None)] * size + [(None, None)] + [(0, None)] * count
    solved = linprog(
        cost, A_ub=upper, b_ub=bound, A_eq=equal, b_eq=[1.0], bounds=bounds, method="highs"
    )
    assert solved.status == 0, solved.message
    return solved


# ── a hand computation ───────────────────────────────────────────────────────

#: Ten months of three assets, in exact decimals.
TABLE = (
    (D("0.020"), D("-0.010"), D("0.005")),
    (D("-0.045"), D("0.012"), D("0.004")),
    (D("0.031"), D("-0.022"), D("0.003")),
    (D("-0.012"), D("-0.035"), D("0.006")),
    (D("0.008"), D("0.017"), D("0.002")),
    (D("-0.060"), D("0.025"), D("0.001")),
    (D("0.015"), D("0.009"), D("0.004")),
    (D("-0.003"), D("-0.041"), D("0.005")),
    (D("0.027"), D("0.006"), D("0.003")),
    (D("-0.018"), D("-0.004"), D("0.002")),
)
HELD = (D("0.5"), D("0.3"), D("0.2"))


def _hand_cvar(table: Sequence[Sequence[D]], weights: Sequence[D], confidence: D) -> D:
    """Sort the losses, worst first; the worst k count, the last one by its fraction."""
    with localcontext() as ctx:
        ctx.prec = 40
        losses = sorted(
            (-sum((r * w for r, w in zip(row, weights, strict=True)), D(0)) for row in table),
            reverse=True,
        )
        k = (1 - confidence) * len(table)
        whole = int(k)
        total = sum(losses[:whole], D(0))
        if k > whole:
            total += (k - whole) * losses[whole]
        return total / k


@pytest.mark.parametrize(
    ("confidence", "size"),
    [("0.8", "2.0"), ("0.75", "2.50"), ("0.95", "0.50")],
    ids=["whole tail", "fractional tail", "tail under one scenario"],
)
def test_cvar_of_a_fixed_portfolio_equals_a_hand_computation(
    confidence: str, size: str
) -> None:
    """Losses 0.0223 (month 6) and 0.0181 (month 2) are the worst two, then 0.0153 (month 4).

    At 0.8 the tail is those two, (0.0223 + 0.0181) / 2 = 0.0202; at 0.75 it
    adds half of the third, (0.0404 + 0.00765) / 2.5 = 0.01922; and at 0.95
    it is half of one scenario, which is the worst loss alone.
    """
    found = tail(D(confidence), len(TABLE))
    assert found.size == D(size)
    hand = _hand_cvar(TABLE, HELD, D(confidence))
    values = np.array([[float(r) for r in row] for row in TABLE])
    computed = cvar_of(np.array([float(w) for w in HELD]), values, found)
    assert abs(computed - float(hand)) <= 1e-15
    assert hand == {"0.8": D("0.0202"), "0.75": D("0.01922"), "0.95": D("0.0223")}[confidence]


@pytest.mark.parametrize(
    ("confidence", "cvar", "var"),
    [("0.8", "0.0202", "0.0153"), ("0.75", "0.01922", "0.0153"), ("0.95", "0.0223", "0.0223")],
)
def test_the_reported_cvar_and_var_are_the_hand_computation_in_decimal(
    confidence: str, cvar: str, var: str
) -> None:
    """VaR is the ceil(a T)-th smallest loss: the 8th of ten at 0.8 and at 0.75 (ceil 7.5),
    and the 10th, the worst, at 0.95. Exact: no tolerance."""
    values = np.array([[float(r) for r in row] for row in TABLE])
    assets = ("X", "Y", "Z")
    setting = tail_risk.setting(_set(values, assets), D(confidence))
    found = tail_risk.figures(dict(zip(assets, HELD, strict=True)), setting)
    assert (found.cvar, found.var) == (D(cvar), D(var))
    assert setting.under_one is (confidence == "0.95")


def test_the_default_confidence_is_stated_as_the_default() -> None:
    values = np.array([[float(r) for r in row] for row in TABLE])
    setting = tail_risk.setting(_set(values, ("X", "Y", "Z")), None)
    assert (setting.confidence, setting.confidence_default) == (D("0.95"), True)
    assert (
        tail_risk.setting(_set(values, ("X", "Y", "Z")), D("0.95")).confidence_default is False
    )


def test_a_fixed_portfolio_s_cvar_is_recorded_exactly_through_the_program() -> None:
    """Pinned by a box at exactly HELD, the limit's record is the hand computation."""
    values = np.array([[float(r) for r in row] for row in TABLE])
    assets = ("X", "Y", "Z")
    pinned = Box(
        lower=dict(zip(assets, HELD, strict=True)), upper=dict(zip(assets, HELD, strict=True))
    )
    limit = CvarLimit(cap=D("0.1"), confidence=D("0.75"))
    found = optimize(
        assets,
        _covariance(values),
        [pinned, limit],
        objective=Objective.MINIMUM_VARIANCE,
        scenarios=_set(values, assets),
        confidence=D("0.75"),
    )
    record = {c.name: c for c in found.constraints}["cvar"]
    (row,) = record.rows
    assert row.label == "cvar: monthly CVaR at 0.75 <= 0.1"
    assert abs(row.value - _hand_cvar(TABLE, HELD, D("0.75"))) <= D("1E-9")
    assert not record.active


def test_the_tail_is_worked_out_in_decimal() -> None:
    """0.95 of 100 scenarios leaves exactly 5, not 5.000000000000004."""
    found = tail(D("0.95"), 100)
    assert (found.size, found.whole, found.fraction) == (D("5.00"), 5, D(0))
    found = tail(D("0.95"), 30)
    assert (found.size, found.whole, found.fraction) == (D("1.50"), 1, D("0.50"))


@pytest.mark.parametrize("confidence", ["0", "1", "1.2", "-0.05"])
def test_a_confidence_outside_the_open_interval_is_refused(confidence: str) -> None:
    with pytest.raises(ValidationError) as refused:
        tail(D(confidence), 100)
    assert refused.value.code == E_OPT_INPUT
    assert "strictly between 0 and 1" in refused.value.message


def test_no_scenarios_is_refused() -> None:
    with pytest.raises(ValidationError) as refused:
        tail(D("0.95"), 0)
    assert refused.value.code == E_OPT_INPUT


# ── minimum CVaR, against two oracles ────────────────────────────────────────


@pytest.mark.parametrize("confidence", CONFIDENCES)
def test_minimum_cvar_matches_the_linear_program_solved_by_highs(confidence: str) -> None:
    values = _returns()
    found = optimize(
        ASSETS,
        _covariance(values),
        objective=Objective.MINIMUM_CVAR,
        scenarios=_set(values),
        confidence=D(confidence),
    )
    oracle = _linprog(values, D(confidence))
    assert abs(cvar_at(found, _set(values), D(confidence)) - oracle.fun) <= VALUE_CLOSE
    assert np.max(np.abs(_floats(found) - oracle.x[:6])) <= WEIGHTS_CLOSE
    assert found.objective is Objective.MINIMUM_CVAR
    assert found.objective_parameters == (("confidence", confidence), ("horizon", "monthly"))


@pytest.mark.parametrize("confidence", CONFIDENCES)
def test_minimum_cvar_matches_skfolio(confidence: str) -> None:
    from skfolio import RiskMeasure
    from skfolio.optimization import MeanRisk, ObjectiveFunction

    values = _returns()
    found = optimize(
        ASSETS,
        _covariance(values),
        objective=Objective.MINIMUM_CVAR,
        scenarios=_set(values),
        confidence=D(confidence),
    )
    model = MeanRisk(
        risk_measure=RiskMeasure.CVAR,
        objective_function=ObjectiveFunction.MINIMIZE_RISK,
        cvar_beta=float(confidence),
    ).fit(values)
    theirs = cvar_of(model.weights_, values, tail(D(confidence), values.shape[0]))
    ours = cvar_at(found, _set(values), D(confidence))
    assert abs(ours - theirs) <= VALUE_CLOSE
    assert np.max(np.abs(_floats(found) - model.weights_)) <= WEIGHTS_CLOSE


def test_minimum_cvar_has_no_more_cvar_than_minimum_variance() -> None:
    values = _returns()
    covariance = _covariance(values)
    least = optimize(
        ASSETS,
        covariance,
        objective=Objective.MINIMUM_CVAR,
        scenarios=_set(values),
        confidence=D("0.95"),
    )
    variance = optimize(ASSETS, covariance, objective=Objective.MINIMUM_VARIANCE)
    assert cvar_at(least, _set(values), D("0.95")) <= cvar_at(variance, _set(values), D("0.95"))


def test_a_seeded_scenario_set_gives_the_same_weights_twice() -> None:
    """Drawn from a stated seed, the scenarios and so the solve are the same each time."""
    months = tuple(date(2015 + (m // 12), m % 12 + 1, 28) for m in range(60))
    values = _returns()[:60]
    history = History(
        source="test",
        assets=ASSETS,
        months=months,
        returns={
            a: {m: D(repr(float(values[t, i]))) for t, m in enumerate(months)}
            for i, a in enumerate(ASSETS)
        },
    )

    def solve() -> Optimized:
        drawn = scenarios(
            history, ScenarioMethod.BLOCK_BOOTSTRAP, count=240, block_length=3, seed=20261211
        )
        return optimize(
            ASSETS,
            _covariance(values),
            objective=Objective.MINIMUM_CVAR,
            scenarios=drawn,
            confidence=D("0.95"),
        )

    first, second = solve(), solve()
    assert first.weights == second.weights
    assert first.constraints == second.constraints


# ── the CVaR limit ───────────────────────────────────────────────────────────


def _bounds(values: Any) -> tuple[float, float]:
    """The least CVaR any long-only portfolio has, and minimum variance's CVaR."""
    covariance = _covariance(values)
    least = optimize(
        ASSETS,
        covariance,
        objective=Objective.MINIMUM_CVAR,
        scenarios=_set(values),
        confidence=D("0.95"),
    )
    variance = optimize(ASSETS, covariance, objective=Objective.MINIMUM_VARIANCE)
    return cvar_at(least, _set(values), D("0.95")), cvar_at(variance, _set(values), D("0.95"))


def test_a_binding_cvar_limit_holds_and_is_recorded_active() -> None:
    values = _returns()
    lowest, at_variance = _bounds(values)
    assert lowest < at_variance
    cap = D(repr(round((lowest + at_variance) / 2, 6)))
    found = optimize(
        ASSETS,
        _covariance(values),
        [CvarLimit(cap=cap, confidence=D("0.95"))],
        objective=Objective.MINIMUM_VARIANCE,
        scenarios=_set(values),
        confidence=D("0.95"),
    )
    record = {c.name: c for c in found.constraints}["cvar"]
    assert record.kind == "cvar"
    assert record.parameters == (
        ("cap", str(cap)),
        ("confidence", "0.95"),
        ("horizon", "monthly"),
    )
    assert record.active
    # The record reads the solver's weights, cvar_at the reported ones, which
    # differ in the last places the weights are reported to.
    exact = cvar_at(found, _set(values), D("0.95"))
    assert exact <= float(cap) + VALUE_CLOSE
    assert abs(record.rows[0].value - D(repr(exact))) <= D("1E-9")


def test_a_loose_cvar_limit_records_the_exact_cvar_and_changes_nothing() -> None:
    """Under a cap that does not bind, the program's own CVaR variable may sit anywhere
    up to the cap; the record reads the CVaR of the weights instead."""
    values = _returns()
    covariance = _covariance(values)
    _, at_variance = _bounds(values)
    loose = optimize(
        ASSETS,
        covariance,
        [CvarLimit(cap=D("0.5"), confidence=D("0.95"))],
        objective=Objective.MINIMUM_VARIANCE,
        scenarios=_set(values),
        confidence=D("0.95"),
    )
    plain = optimize(ASSETS, covariance, objective=Objective.MINIMUM_VARIANCE)
    assert np.max(np.abs(_floats(loose) - _floats(plain))) <= WEIGHTS_CLOSE
    record = {c.name: c for c in loose.constraints}["cvar"]
    assert not record.active
    assert abs(float(record.rows[0].value) - at_variance) <= VALUE_CLOSE


def test_a_cvar_limit_below_the_least_attainable_is_diagnosed() -> None:
    values = _returns()
    lowest, _ = _bounds(values)
    cap = D(repr(round(lowest / 2, 6)))
    with pytest.raises(ValidationError) as refused:
        optimize(
            ASSETS,
            _covariance(values),
            [CvarLimit(cap=cap, confidence=D("0.95"))],
            objective=Objective.MINIMUM_VARIANCE,
            scenarios=_set(values),
            confidence=D("0.95"),
        )
    error = refused.value
    assert error.code == E_OPT_INFEASIBLE
    assert "cvar" in error.context["conflict"]
    assert f"cvar: monthly CVaR at 0.95 <= {cap}" in error.context["rows"]


# ── refusals ─────────────────────────────────────────────────────────────────


def test_a_method_that_needs_scenarios_refuses_without_them() -> None:
    """Minimum CVaR, a CVaR limit and the CVaR frontier each refuse, and none falls back
    to a normal approximation from the covariance."""
    values = _returns()
    covariance = _covariance(values)
    with pytest.raises(ValidationError) as refused:
        optimize(ASSETS, covariance, objective=Objective.MINIMUM_CVAR, confidence=D("0.95"))
    assert refused.value.code == E_OPT_INPUT
    assert "measured over scenarios, and none were given" in refused.value.message
    assert "never approximated from a covariance" in (refused.value.remedy or "")

    with pytest.raises(ValidationError) as refused:
        optimize(
            ASSETS,
            covariance,
            [CvarLimit(cap=D("0.05"), confidence=D("0.95"))],
            objective=Objective.MINIMUM_VARIANCE,
        )
    assert refused.value.code == E_OPT_INPUT
    assert "caps CVaR, which is measured over scenarios" in refused.value.message

    with pytest.raises(ValidationError) as refused:
        frontier(
            ASSETS,
            covariance,
            expected=[D("0.06")] * 6,
            points=3,
            risk=Risk.CVAR,
            confidence=D("0.95"),
        )
    assert refused.value.code == E_OPT_INPUT
    assert "measured over scenarios" in refused.value.message


def test_minimum_cvar_refuses_without_a_confidence() -> None:
    values = _returns()
    with pytest.raises(ValidationError) as refused:
        optimize(
            ASSETS,
            _covariance(values),
            objective=Objective.MINIMUM_CVAR,
            scenarios=_set(values),
        )
    assert refused.value.code == E_OPT_INPUT
    assert "confidence" in refused.value.message


def test_scenarios_of_other_assets_are_refused() -> None:
    values = _returns()
    with pytest.raises(ValidationError) as refused:
        optimize(
            ASSETS,
            _covariance(values),
            objective=Objective.MINIMUM_CVAR,
            scenarios=_set(values, tuple(reversed(ASSETS))),
            confidence=D("0.95"),
        )
    assert refused.value.code == E_OPT_INPUT


# ── the mean-CVaR frontier ───────────────────────────────────────────────────


def test_the_cvar_frontier_matches_the_linear_program_at_each_point() -> None:
    """Each point is the least CVaR at its expected return floor, solved again by HiGHS."""
    values = _returns()
    expected = [D("0.04"), D("0.05"), D("0.06"), D("0.07"), D("0.08"), D("0.09")]
    mu = np.array([float(e) for e in expected])
    found = frontier(
        ASSETS,
        _covariance(values),
        expected=expected,
        points=5,
        risk=Risk.CVAR,
        scenarios=_set(values),
        confidence=D("0.95"),
    )
    assert len(found.points) == 5
    least = optimize(
        ASSETS,
        _covariance(values),
        objective=Objective.MINIMUM_CVAR,
        scenarios=_set(values),
        confidence=D("0.95"),
    )
    at_least = sum((w * e for w, e in zip(least.weights, expected, strict=True)), D(0))
    assert abs(found.lowest - at_least) <= D("1E-6")
    risks = []
    for point in found.points:
        result = point.optimized
        assert result.objective is Objective.MINIMUM_CVAR
        assert result.objective_parameters == (
            ("confidence", "0.95"),
            ("horizon", "monthly"),
            ("expected_return_at_least", str(point.floor)),
        )
        oracle = _linprog(values, D("0.95"), floor=(mu, float(point.floor)))
        exact = cvar_at(result, _set(values), D("0.95"))
        assert abs(exact - oracle.fun) <= VALUE_CLOSE
        risks.append(exact)
    assert risks == sorted(risks)
    assert abs(risks[0] - cvar_at(least, _set(values), D("0.95"))) <= VALUE_CLOSE
