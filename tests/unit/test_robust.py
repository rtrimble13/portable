"""Robust mean-variance and the robust frontier. Issue #90, part 3b.

Checked without the code under test:

* kappa is sqrt of the chi-square quantile: 1.959964 at 0.95 with one degree
  of freedom (the normal's 97.5th percentile), and sqrt(-2 ln(1 - p)) with
  two, both in closed form.
* The worst expected return within the ellipsoid is mu'w - kappa
  sqrt(w' Omega w), attained at mu* = mu - kappa Omega w / sqrt(w' Omega w),
  which lies on the ellipsoid's boundary; and no mean drawn inside it gives
  less.
* The objective matches scipy's SLSQP on the same problem, no CVXPY, to
  1e-10, and the weights to 1e-4. A cone's objective is flat near its
  optimum, and Clarabel stops within 1e-8 of it and no closer (tightened,
  it reports its answer inaccurate), so the weights agree only to about the
  root of that: the same bound maximum diversification is held to
  (``test_risk_methods.py``).
* As Omega shrinks to nothing, robust mean-variance is mean-variance.
* Each point of the robust frontier holds its worst-case floor, its ends are
  the minimum-variance portfolio and the highest worst case, and variance
  rises along it.
"""

from __future__ import annotations

import math
from decimal import Decimal as D
from itertools import pairwise
from statistics import NormalDist
from typing import Any

import numpy as np
import pytest
from scipy.optimize import minimize

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.problem import Objective, Risk, frontier, optimize
from portable_core.optimize.robust import Uncertainty, kappa, worst_case

pytestmark = pytest.mark.unit

ASSETS = ("A", "B", "C", "D")
MU = [D("0.05"), D("0.07"), D("0.09"), D("0.11")]
DELTA = D(3)
#: How close the weights of two solves of a cone program agree (see above).
WEIGHTS_CLOSE = 1e-4
#: Omega as a historical mean's: Sigma over 60 months.
MONTHS = 60


def _sigma() -> list[list[D]]:
    rng = np.random.default_rng(11)
    loading = rng.normal(size=(4, 4)) * 0.1
    matrix = loading @ loading.T + np.diag([0.01, 0.02, 0.03, 0.04])
    matrix = (matrix + matrix.T) / 2
    return [[D(repr(float(v))) for v in row] for row in matrix]


def _omega(over: int = MONTHS) -> tuple[tuple[D, ...], ...]:
    return tuple(tuple(v / over for v in row) for row in _sigma())


def _array(rows: Any) -> Any:
    return np.array([[float(v) for v in row] for row in rows])


def _weights(found: Any) -> Any:
    return np.array([float(w) for w in found.weights])


def _robust(confidence: str = "0.95", omega: Any = None) -> Any:
    return optimize(
        ASSETS,
        _sigma(),
        objective=Objective.ROBUST_MEAN_VARIANCE,
        expected=MU,
        risk_aversion=DELTA,
        uncertainty=Uncertainty(_omega() if omega is None else omega, D(confidence)),
    )


def test_kappa_is_the_normal_quantile_with_one_degree_of_freedom() -> None:
    expected = NormalDist().inv_cdf(0.975)
    assert float(kappa(D("0.95"), 1)) == pytest.approx(expected, abs=1e-12)
    assert str(kappa(D("0.95"), 1)).startswith("1.95996398")


@pytest.mark.parametrize("p", ["0.5", "0.9", "0.95", "0.99"])
def test_kappa_with_two_degrees_of_freedom_is_closed_form(p: str) -> None:
    assert float(kappa(D(p), 2)) == pytest.approx(
        math.sqrt(-2 * math.log(1 - float(p))), abs=1e-12
    )


def test_kappa_rises_with_confidence_and_dof() -> None:
    assert kappa(D("0.9"), 4) < kappa(D("0.95"), 4) < kappa(D("0.99"), 4)
    assert kappa(D("0.95"), 1) < kappa(D("0.95"), 4)


def test_the_parameters_are_recorded() -> None:
    found = _robust()
    recorded = dict(found.objective_parameters)
    assert recorded["risk_aversion"] == "3"
    assert recorded["robust_confidence"] == "0.95"
    assert recorded["dof"] == "4"
    assert D(recorded["kappa"]) == kappa(D("0.95"), 4)


def test_the_worst_case_is_attained_on_the_boundary() -> None:
    found = _robust()
    omega = _omega()
    radius = kappa(D("0.95"), 4)
    worst = worst_case(found.weights, MU, omega, radius)

    w = _weights(found)
    mu = np.array([float(m) for m in MU])
    o = _array(omega)
    spread = math.sqrt(w @ o @ w)
    attained = mu - float(radius) * (o @ w) / spread
    # On the boundary: (mu* - mu)' Omega^-1 (mu* - mu) = kappa^2.
    shift = attained - mu
    assert shift @ np.linalg.solve(o, shift) == pytest.approx(float(radius) ** 2, rel=1e-10)
    assert attained @ w == pytest.approx(float(worst), abs=1e-12)

    # No mean inside the ellipsoid gives less.
    rng = np.random.default_rng(3)
    root = np.linalg.cholesky(o)
    for _ in range(2000):
        u = rng.normal(size=4)
        u *= rng.uniform() ** 0.25 / np.linalg.norm(u)
        inside = mu + float(radius) * root @ u
        assert inside @ w >= float(worst) - 1e-12


def test_the_weights_match_slsqp() -> None:
    found = _robust()
    sigma = _array(_sigma())
    o = _array(_omega())
    mu = np.array([float(m) for m in MU])
    radius = float(kappa(D("0.95"), 4))

    def negative(x: Any) -> Any:
        return -(mu @ x - radius * math.sqrt(x @ o @ x) - 1.5 * x @ sigma @ x)

    def gradient(x: Any) -> Any:
        return -(mu - radius * (o @ x) / math.sqrt(x @ o @ x) - 3 * sigma @ x)

    reference = minimize(
        negative,
        np.full(4, 0.25),
        jac=gradient,
        method="SLSQP",
        bounds=[(0, None)] * 4,
        constraints=[{"type": "eq", "fun": lambda x: x.sum() - 1}],
        options={"ftol": 1e-15, "maxiter": 1000},
    )
    assert reference.success
    ours = _weights(found)
    assert -negative(ours) >= -reference.fun - 1e-10
    assert np.max(np.abs(ours - reference.x)) < WEIGHTS_CLOSE


def test_robustness_moves_weight_toward_minimum_variance() -> None:
    mean_variance = optimize(
        ASSETS, _sigma(), objective=Objective.MEAN_VARIANCE, expected=MU, risk_aversion=DELTA
    )
    robust = _robust()
    sigma = _array(_sigma())
    # Less of the highest-return asset, and less variance, than mean-variance.
    assert robust.weight("D") < mean_variance.weight("D")
    assert _weights(robust) @ sigma @ _weights(robust) < (
        _weights(mean_variance) @ sigma @ _weights(mean_variance)
    )


def test_no_uncertainty_at_all_is_mean_variance() -> None:
    mean_variance = optimize(
        ASSETS, _sigma(), objective=Objective.MEAN_VARIANCE, expected=MU, risk_aversion=DELTA
    )
    tiny = _omega(over=10**16)
    assert np.max(np.abs(_weights(_robust(omega=tiny)) - _weights(mean_variance))) < 1e-6


def test_a_book_with_cash_counts_only_uncertain_returns() -> None:
    sigma = [[D(0)] + [D(0)] * 4] + [[D(0), *row] for row in _sigma()]
    omega = tuple(tuple(v / MONTHS for v in row) for row in sigma)
    found = optimize(
        ("CASH", *ASSETS),
        sigma,
        objective=Objective.ROBUST_MEAN_VARIANCE,
        expected=[D("0.03"), *MU],
        risk_aversion=DELTA,
        uncertainty=Uncertainty(omega, D("0.95")),
    )
    assert dict(found.objective_parameters)["dof"] == "4"


@pytest.mark.parametrize(
    ("omega", "confidence", "match"),
    [
        (((D(1),),), "0.95", "4 assets and an uncertainty of 1"),
        (None, "1", "not strictly between 0 and 1"),
        (None, "0", "not strictly between 0 and 1"),
        (tuple((D(0),) * 4 for _ in range(4)), "0.95", "no expected return is uncertain"),
    ],
)
def test_a_bad_uncertainty_is_refused(omega: Any, confidence: str, match: str) -> None:
    with pytest.raises(ValidationError, match=match) as caught:
        _robust(confidence, omega)
    assert caught.value.code == E_OPT_INPUT


def test_an_asymmetric_omega_is_refused() -> None:
    omega = [list(row) for row in _omega()]
    omega[0][1] += D("1E-9")
    with pytest.raises(ValidationError, match="not symmetric"):
        _robust(omega=tuple(tuple(row) for row in omega))


def test_robust_needs_its_uncertainty_and_nothing_else_takes_one() -> None:
    with pytest.raises(ValidationError, match="needs the uncertainty"):
        optimize(
            ASSETS,
            _sigma(),
            objective=Objective.ROBUST_MEAN_VARIANCE,
            expected=MU,
            risk_aversion=DELTA,
        )
    with pytest.raises(ValidationError, match="robust mean-variance's"):
        optimize(
            ASSETS,
            _sigma(),
            objective=Objective.MEAN_VARIANCE,
            expected=MU,
            risk_aversion=DELTA,
            uncertainty=Uncertainty(_omega(), D("0.95")),
        )


# ── the robust frontier ──────────────────────────────────────────────────────


def _frontier(points: int = 7) -> Any:
    return frontier(
        ASSETS,
        _sigma(),
        expected=MU,
        points=points,
        risk=Risk.ROBUST,
        uncertainty=Uncertainty(_omega(), D("0.95")),
    )


def test_each_point_holds_its_worst_case_floor() -> None:
    drawn = _frontier()
    radius = kappa(D("0.95"), 4)
    for point in drawn.points:
        recorded = dict(point.optimized.objective_parameters)
        assert D(recorded["worst_case_expected_return_at_least"]) == point.floor
        assert "expected_return_at_least" not in recorded
        reached = worst_case(point.optimized.weights, MU, _omega(), radius)
        assert reached >= point.floor - D("1E-8")


def test_the_ends_are_minimum_variance_and_the_highest_worst_case() -> None:
    drawn = _frontier()
    least = optimize(ASSETS, _sigma(), objective=Objective.MINIMUM_VARIANCE)
    bottom = drawn.points[0].optimized
    assert np.max(np.abs(_weights(bottom) - _weights(least))) < 1e-6
    radius = kappa(D("0.95"), 4)
    assert drawn.lowest == worst_case(bottom.weights, MU, _omega(), radius)

    top = drawn.points[-1].optimized
    assert drawn.highest == worst_case(top.weights, MU, _omega(), radius)
    assert dict(top.findings)["solved_as"] == "the highest worst-case expected return"
    o = _array(_omega())
    mu = np.array([float(m) for m in MU])
    reference = minimize(
        lambda x: -(mu @ x - float(radius) * math.sqrt(x @ o @ x)),
        np.full(4, 0.25),
        method="SLSQP",
        bounds=[(0, None)] * 4,
        constraints=[{"type": "eq", "fun": lambda x: x.sum() - 1}],
        options={"ftol": 1e-15, "maxiter": 1000},
    )
    assert float(drawn.highest) == pytest.approx(-reference.fun, abs=1e-8)


def test_variance_rises_along_the_frontier() -> None:
    drawn = _frontier()
    sigma = _array(_sigma())
    variances = [_weights(p.optimized) @ sigma @ _weights(p.optimized) for p in drawn.points]
    assert all(b >= a - 1e-10 for a, b in pairwise(variances))
    floors = [p.floor for p in drawn.points]
    assert floors == sorted(floors)
    assert floors[0] == drawn.lowest
    assert floors[-1] == drawn.highest


def test_the_robust_frontier_needs_its_uncertainty_and_only_it_takes_one() -> None:
    with pytest.raises(ValidationError, match="needs the uncertainty"):
        frontier(ASSETS, _sigma(), expected=MU, points=3, risk=Risk.ROBUST)
    with pytest.raises(ValidationError, match="the robust frontier's"):
        frontier(
            ASSETS,
            _sigma(),
            expected=MU,
            points=3,
            uncertainty=Uncertainty(_omega(), D("0.95")),
        )
