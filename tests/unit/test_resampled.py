"""Resampled mean-variance (Michaud). Issue #90, part 3b.

Checked without the code under test:

* The draws are reproduced with numpy's PCG64 and ``multivariate_normal``,
  each estimated by the sample mean and covariance, solved by scipy's SLSQP
  (no CVXPY), and averaged: the weights match to 1e-6.
* The same seed gives the same bytes, and another seed other weights.
* As each draw's history lengthens, the draws' estimates close on the stated
  ones: the average approaches mean-variance's weights, and the spread falls
  as one over the root of the length.
* The average holds every constraint, a cap and a CVaR limit included,
  checked row by row on the average itself.
"""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import numpy as np
import pytest
from scipy.optimize import minimize

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INFEASIBLE, E_OPT_INPUT
from portable_core.optimize.constraints import Box, CvarLimit
from portable_core.optimize.estimate import (
    CovarianceMethod,
    Provenance,
    Scenarios,
    covariance_of,
    ledoit_wolf,
)
from portable_core.optimize.problem import Objective, cvar_at, optimize
from portable_core.optimize.program import FEASIBILITY_TOLERANCE
from portable_core.optimize.resample import Resample, draws

pytestmark = pytest.mark.unit

ASSETS = ("A", "B", "C", "D")
MU = [D("0.05"), D("0.07"), D("0.09"), D("0.11")]
DELTA = D(3)


def _sigma() -> list[list[D]]:
    rng = np.random.default_rng(11)
    loading = rng.normal(size=(4, 4)) * 0.1
    matrix = loading @ loading.T + np.diag([0.01, 0.02, 0.03, 0.04])
    matrix = (matrix + matrix.T) / 2
    return [[D(repr(float(v))) for v in row] for row in matrix]


def _array(rows: Any) -> Any:
    return np.array([[float(v) for v in row] for row in rows])


def _weights(found: Any) -> Any:
    return np.array([float(w) for w in found.weights])


def _resampled(resample: Resample, constraints: Any = (), **extra: Any) -> Any:
    return optimize(
        ASSETS,
        _sigma(),
        constraints,
        objective=Objective.RESAMPLED_MEAN_VARIANCE,
        expected=MU,
        risk_aversion=DELTA,
        resample=resample,
        **extra,
    )


def _slsqp(mu: Any, sigma: Any) -> Any:
    found = minimize(
        lambda x: -(mu @ x - 1.5 * x @ sigma @ x),
        np.full(len(mu), 1 / len(mu)),
        jac=lambda x: -(mu - 3 * sigma @ x),
        method="SLSQP",
        bounds=[(0, None)] * len(mu),
        constraints=[{"type": "eq", "fun": lambda x: x.sum() - 1}],
        options={"ftol": 1e-15, "maxiter": 1000},
    )
    assert found.success
    return found.x


def test_the_average_matches_draws_solved_by_hand() -> None:
    resample = Resample(count=8, seed=42, observations=60, method=CovarianceMethod.SAMPLE)
    found = _resampled(resample)

    mu = np.array([float(m) for m in MU])
    sigma = _array(_sigma())
    rng = np.random.Generator(np.random.PCG64(42))
    solved = []
    for _ in range(8):
        x = rng.multivariate_normal(mu / 12, sigma / 12, size=60, method="eigh")
        solved.append(_slsqp(x.mean(axis=0) * 12, np.cov(x, rowvar=False) * 12))
    stacked = np.vstack(solved)
    assert np.max(np.abs(_weights(found) - stacked.mean(axis=0))) < 1e-6

    record = found.resampling
    assert record is not None
    spread = np.array([float(s) for s in record.spread])
    assert np.max(np.abs(spread - stacked.std(axis=0, ddof=1))) < 1e-6
    assert found.solved is None
    assert record.solver == "CLARABEL"
    assert record.iterations is not None
    assert record.iterations[0] <= record.iterations[1]
    assert record.max_violation <= FEASIBILITY_TOLERANCE
    assert record.average_violation <= FEASIBILITY_TOLERANCE


def test_the_parameters_are_recorded() -> None:
    resample = Resample(
        count=3,
        seed=7,
        observations=24,
        method=CovarianceMethod.EWMA,
        ewma_lambda=D("0.94"),
    )
    recorded = dict(_resampled(resample).objective_parameters)
    assert recorded == {
        "risk_aversion": "3",
        "resamples": "3",
        "seed": "7",
        "observations": "24",
        "covariance": "ewma",
        "generator": "PCG64",
        "lambda": "0.94",
    }


def test_a_seed_reproduces_the_result_and_another_moves_it() -> None:
    resample = Resample(count=20, seed=3, observations=36, method=CovarianceMethod.LEDOIT_WOLF)
    first, second = _resampled(resample), _resampled(resample)
    assert first.weights == second.weights
    assert first.resampling == second.resampling
    other = _resampled(
        Resample(count=20, seed=4, observations=36, method=CovarianceMethod.LEDOIT_WOLF)
    )
    assert other.weights != first.weights


def test_long_draws_close_on_mean_variance() -> None:
    mean_variance = optimize(
        ASSETS, _sigma(), objective=Objective.MEAN_VARIANCE, expected=MU, risk_aversion=DELTA
    )
    short = _resampled(
        Resample(count=10, seed=1, observations=100, method=CovarianceMethod.SAMPLE)
    )
    long = _resampled(
        Resample(count=10, seed=1, observations=1_000_000, method=CovarianceMethod.SAMPLE)
    )
    assert np.max(np.abs(_weights(long) - _weights(mean_variance))) < 0.01
    assert long.resampling is not None and short.resampling is not None
    # Ten thousand times the months: about a hundredth of the spread.
    ratio = max(float(s) for s in long.resampling.spread) / max(
        float(s) for s in short.resampling.spread
    )
    assert 0.003 < ratio < 0.03


def test_the_average_holds_a_cap_and_a_cvar_limit() -> None:
    rng = np.random.default_rng(9)
    values = rng.multivariate_normal(
        np.full(4, 0.006), _array(_sigma()) / 12, size=120, method="eigh"
    )
    scenarios = Scenarios(
        assets=ASSETS,
        values=values,
        provenance=Provenance(
            source="test", method="historical", parameters=(), months=(), input_hash="test"
        ),
    )
    cap = D("0.35")
    limit = D("0.09")
    found = _resampled(
        Resample(count=15, seed=5, observations=60, method=CovarianceMethod.SAMPLE),
        [
            Box(default_upper=cap),
            CvarLimit(cap=limit, confidence=D("0.95")),
        ],
        scenarios=scenarios,
    )
    assert max(found.weights) <= cap + FEASIBILITY_TOLERANCE
    assert abs(sum(found.weights) - 1) <= D("1E-9")
    assert cvar_at(found, scenarios, D("0.95")) <= float(limit) + 1e-7
    recorded = {c.name: c for c in found.constraints}
    (row,) = recorded["cvar"].rows
    assert row.value <= limit + FEASIBILITY_TOLERANCE
    # The CVaR recorded is the average's own, exactly, not any draw's bound.
    assert float(row.value) == pytest.approx(cvar_at(found, scenarios, D("0.95")), abs=1e-9)


def test_cash_keeps_its_return_and_no_variance_in_every_draw() -> None:
    sigma = np.zeros((3, 3))
    sigma[1:, 1:] = _array(_sigma())[:2, :2]
    mu = np.array([0.03, 0.05, 0.07])
    resample = Resample(count=4, seed=2, observations=12, method=CovarianceMethod.SAMPLE)
    for drawn_mu, drawn_sigma in draws(mu, sigma, resample):
        assert drawn_mu[0] == 0.03
        assert not drawn_sigma[0].any()
        assert not drawn_sigma[:, 0].any()
        assert drawn_mu[1] != 0.05


def test_a_draw_is_estimated_as_the_history_was() -> None:
    x = np.random.default_rng(0).normal(size=(40, 3)) * 0.05
    assert np.array_equal(covariance_of(x, CovarianceMethod.LEDOIT_WOLF), ledoit_wolf(x)[0])
    assert np.array_equal(
        covariance_of(x, CovarianceMethod.SAMPLE), np.cov(x, rowvar=False, ddof=1)
    )


@pytest.mark.parametrize(
    ("resample", "match"),
    [
        (Resample(1, 0, 60, CovarianceMethod.SAMPLE), "1 resamples"),
        (Resample(10_001, 0, 60, CovarianceMethod.SAMPLE), "10001 resamples"),
        (Resample(5, -1, 60, CovarianceMethod.SAMPLE), "a seed of -1"),
        (Resample(5, 0, 1, CovarianceMethod.SAMPLE), "estimate nothing"),
        (Resample(5, 0, 60, CovarianceMethod.EWMA), "lambda is stated with EWMA"),
        (Resample(5, 0, 60, CovarianceMethod.SAMPLE, D("0.9")), "lambda is stated with EWMA"),
    ],
)
def test_a_bad_resample_is_refused(resample: Resample, match: str) -> None:
    with pytest.raises(ValidationError, match=match) as caught:
        _resampled(resample)
    assert caught.value.code == E_OPT_INPUT


def test_resampling_needs_its_draws_and_nothing_else_takes_them() -> None:
    with pytest.raises(ValidationError, match="neither was given"):
        optimize(
            ASSETS,
            _sigma(),
            objective=Objective.RESAMPLED_MEAN_VARIANCE,
            expected=MU,
            risk_aversion=DELTA,
        )
    with pytest.raises(ValidationError, match="resampled mean-variance's"):
        optimize(
            ASSETS,
            _sigma(),
            objective=Objective.MEAN_VARIANCE,
            expected=MU,
            risk_aversion=DELTA,
            resample=Resample(5, 0, 60, CovarianceMethod.SAMPLE),
        )
    with pytest.raises(ValidationError, match="needs expected returns and a risk aversion"):
        optimize(
            ASSETS,
            _sigma(),
            objective=Objective.RESAMPLED_MEAN_VARIANCE,
            resample=Resample(5, 0, 60, CovarianceMethod.SAMPLE),
        )


def test_constraints_that_conflict_are_diagnosed_not_drawn_around() -> None:
    with pytest.raises(ValidationError, match="cannot all hold") as caught:
        _resampled(
            Resample(5, 0, 60, CovarianceMethod.SAMPLE),
            [Box(default_upper=D("0.2"))],
        )
    assert caught.value.code == E_OPT_INFEASIBLE
