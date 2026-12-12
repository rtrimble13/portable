"""Log utility (Kelly): the most mean monthly log growth over a scenario set. Issue #90.

Checked without the code under test:

* Cash and one asset that gains u with probability p and loses d otherwise
  have the closed-form Kelly fraction f* = p / d - q / u. Over five equally
  likely scenarios, three of +50% and two of -50%, f* = 0.4 exactly, and the
  growth is 0.6 ln 1.2 + 0.4 ln 0.8, which :func:`log_growth` gives in
  `Decimal`.
* On six correlated assets over 120 scenarios, the weights match scipy's
  SLSQP on the same objective with its exact gradient, no CVXPY, to 1e-6.
"""

from __future__ import annotations

from decimal import Decimal as D
from decimal import localcontext
from typing import Any

import cvxpy as cp
import numpy as np
import pytest
from scipy.optimize import minimize

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.estimate import Provenance, Scenarios
from portable_core.optimize.problem import (
    LOG_UTILITY_TOLERANCE,
    Objective,
    log_growth,
    optimize,
)
from portable_core.optimize.program import Program

pytestmark = pytest.mark.unit

TWO = ("CASH", "X")
SIX = tuple(f"A{i}" for i in range(6))


def _set(values: Any, assets: tuple[str, ...]) -> Scenarios:
    return Scenarios(
        assets=assets,
        values=values,
        provenance=Provenance(
            source="test", method="historical", parameters=(), months=(), input_hash="test"
        ),
    )


def _coin() -> Scenarios:
    return _set(np.array([[0.0, 0.5]] * 3 + [[0.0, -0.5]] * 2), TWO)


#: The coin's covariance: cash has none.
COIN_COVARIANCE = [[D(0), D(0)], [D(0), D("0.3")]]


def _six() -> tuple[Any, list[list[D]]]:
    """Six assets over 120 months, their sample means set exactly, held in part."""
    rng = np.random.default_rng(5)
    z = rng.normal(size=(120, 6))
    z -= z.mean(axis=0)
    values = z * np.linspace(0.04, 0.09, 6) + np.linspace(0.006, 0.012, 6)
    annual = np.cov(values, rowvar=False) * 12
    annual = (annual + annual.T) / 2
    return values, [[D(repr(float(v))) for v in row] for row in annual]


def test_the_coin_is_held_at_the_closed_form_fraction() -> None:
    found = optimize(TWO, COIN_COVARIANCE, objective=Objective.LOG_UTILITY, scenarios=_coin())
    # f* = p/d - q/u = 0.6/0.5 - 0.4/0.5 = 0.4, the rest in cash.
    assert abs(found.weight("X") - D("0.4")) <= D("1E-8")
    assert abs(found.weight("CASH") - D("0.6")) <= D("1E-8")
    assert found.objective is Objective.LOG_UTILITY
    assert dict(found.objective_parameters) == {"horizon": "monthly", "scenarios": "5"}
    assert found.solved is not None
    assert dict(found.solved.options)["tol_gap_abs"] == str(float(LOG_UTILITY_TOLERANCE))


def test_the_growth_is_computed_in_decimal() -> None:
    with localcontext(PORTABLE_CONTEXT):
        found = log_growth((D("0.6"), D("0.4")), _coin())
        # Three at 1 + 0.4 x 0.5 = 1.2, two at 1 - 0.4 x 0.5 = 0.8, over five.
        assert found == (3 * D("1.2").ln() + 2 * D("0.8").ln()) / 5
        assert abs(found - (D("0.6") * D("1.2").ln() + D("0.4") * D("0.8").ln())) < D("1E-30")


def test_the_weights_match_slsqp_on_six_assets() -> None:
    values, covariance = _six()
    found = optimize(
        SIX, covariance, objective=Objective.LOG_UTILITY, scenarios=_set(values, SIX)
    )

    def negative(x: Any) -> Any:
        return -np.mean(np.log1p(values @ x))

    def gradient(x: Any) -> Any:
        return -(values / (1 + values @ x)[:, None]).mean(axis=0)

    reference = minimize(
        negative,
        np.full(6, 1 / 6),
        jac=gradient,
        method="SLSQP",
        bounds=[(0, None)] * 6,
        constraints=[{"type": "eq", "fun": lambda x: x.sum() - 1}],
        options={"ftol": 1e-15, "maxiter": 1000},
    )
    assert reference.success
    held = sum(1 for w in reference.x if w > 1e-2)
    assert held == 3, "the oracle's portfolio should hold three of the six"
    ours = np.array([float(w) for w in found.weights])
    assert np.max(np.abs(ours - reference.x)) < 1e-6
    assert float(log_growth(found.weights, _set(values, SIX))) == pytest.approx(
        -reference.fun, abs=1e-12
    )


def test_no_scenarios_is_refused() -> None:
    with pytest.raises(ValidationError, match="measured over scenarios") as caught:
        optimize(TWO, COIN_COVARIANCE, objective=Objective.LOG_UTILITY)
    assert caught.value.code == E_OPT_INPUT


def test_a_risk_aversion_is_refused_no_fractional_kelly() -> None:
    with pytest.raises(ValidationError, match="takes no risk aversion") as caught:
        optimize(
            TWO,
            COIN_COVARIANCE,
            objective=Objective.LOG_UTILITY,
            scenarios=_coin(),
            risk_aversion=D(2),
        )
    assert caught.value.code == E_OPT_INPUT


def test_a_scenario_that_loses_the_whole_book_has_no_growth() -> None:
    ruin = _set(np.array([[0.0, 0.5], [0.0, -1.0]]), TWO)
    with pytest.raises(ValidationError, match="scenario 2 loses the whole book"):
        log_growth((D(0), D(1)), ruin)


def test_a_program_is_compiled_once() -> None:
    program = Program(objective=cp.Minimize(0), constraints={})
    assert program.problem() is program.problem()
