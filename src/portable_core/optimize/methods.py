"""Risk parity, HRP and maximum diversification. ADR 0061 §4; issue #90, part 1.

Each works on the risky assets alone: the assets with variance, in the order
given. What is held apart (cash, at its weight) is the caller's.

* :func:`risk_parity` is Spinu's convex form: minimize ``y'Σy / 2 - b' log y``
  over ``y > 0``; the weights are ``y / sum(y)``, and at the optimum each
  asset's share of the variance is its budget ``b``. It is exact only for a
  fully invested, long-only book, which is why a constraints file is refused
  for it upstream.
* :func:`hrp` is López de Prado's hierarchical risk parity, an algorithm
  rather than a program: correlation distance ``sqrt((1 - rho) / 2)``, scipy's
  agglomerative clustering with a stated linkage, the leaves in the tree's
  order, and recursive bisection of that list into halves, each half weighted
  by the inverse of its inverse-variance portfolio's variance. Every step is
  deterministic for a given covariance and asset order.
* :func:`maximum_diversification` maximizes ``sd'w / sqrt(w'Σw)``, the
  diversification ratio, by Dinkelbach's method: each step maximizes
  ``sd'w - t sqrt(w'Σw)`` for the ratio ``t`` the last step reached, a convex
  program under any constraint set, until a step gains nothing. The caller
  solves each step under its own rows.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

import cvxpy as cp
import numpy as np
from cvxpy.atoms.affine.wraps import psd_wrap
from cvxpy.atoms.elementwise.log import log
from cvxpy.atoms.norm import norm
from cvxpy.atoms.quad_form import quad_form
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.spatial.distance import squareform

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT, E_OPT_UNCONVERGED
from portable_core.optimize.convert import Array
from portable_core.optimize.program import Program, Solved, solve

__all__ = [
    "DINKELBACH_TOLERANCE",
    "MAX_DINKELBACH_STEPS",
    "Linkage",
    "Ratio",
    "diversification_ratio",
    "hrp",
    "maximum_diversification",
    "risk_parity",
]

#: Dinkelbach stops when a step raises the ratio by less than this share of it.
DINKELBACH_TOLERANCE: Final = 1e-10  # no-float: allow -- the solver's stopping rule
#: A step count no well-posed problem reaches: Dinkelbach converges superlinearly.
MAX_DINKELBACH_STEPS: Final = 50
#: Risk parity's optimality condition holds to this share of its largest term.
RISK_PARITY_TOLERANCE: Final = 1e-13  # no-float: allow -- the solver's stopping rule
#: Newton's steps from the interior-point solve: quadratic, so a handful.
RISK_PARITY_NEWTON_STEPS: Final = 20


#: Each risky asset's risk budget, in the solver's arithmetic: positive, summing to 1.
Budgets = Sequence[float]  # no-float: allow -- the solver's budgets


class Linkage(enum.StrEnum):
    """How HRP's clustering joins two clusters: scipy's method of that name."""

    #: The nearest pair: López de Prado's original, the default (the owner).
    SINGLE = "single"
    COMPLETE = "complete"
    AVERAGE = "average"
    WARD = "ward"


def _refuse(message: str, remedy: str) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy)


def _budgets(budgets: Budgets | None, count: int) -> Array:
    if budgets is None:
        equal: Array = np.full(count, 1.0 / count)  # no-float: allow -- equal budgets
        return equal
    found = np.asarray(budgets, dtype=float)  # no-float: allow -- the solver's budgets
    if found.shape != (count,) or not np.all(found > 0):
        raise _refuse(
            f"{found.size} risk budgets for {count} risky assets, or one not positive",
            "One positive budget per risky asset.",
        )
    return found


def risk_parity(sigma: Array, budgets: Budgets | None = None) -> tuple[Array, Solved]:
    """Each asset's share of the variance equal to its budget (equal without one).

    *sigma* is the risky assets' covariance, positive definite enough that
    each has variance. Returns the weights, summing to 1, and the solve.
    """
    count = sigma.shape[0]
    b = _budgets(budgets, count)
    y = cp.Variable(count, name="y")
    goal = cp.Minimize(quad_form(y, psd_wrap(sigma)) / 2 - b @ log(y))
    solved = solve(Program(goal, {"y positive": y >= 0}))
    assert y.value is not None
    solution = np.asarray(y.value, dtype=float)  # no-float: allow -- read from the solver
    found = _polished(sigma, b, solution)
    weights: Array = found / found.sum()
    return weights, solved


def _polished(sigma: Array, b: Array, y: Array) -> Array:
    """Newton's method on Spinu's optimality condition ``Σy = b / y``, from the solve.

    An interior-point solve leaves the risk contributions equal to about 1e-5;
    the objective is strictly convex on ``y > 0``, so Newton from there
    converges quadratically, and a step is halved until ``y`` stays positive.
    """
    for _ in range(RISK_PARITY_NEWTON_STEPS):
        gradient = sigma @ y - b / y
        if np.max(np.abs(gradient)) <= RISK_PARITY_TOLERANCE * np.max(np.abs(b / y)):
            return y
        hessian = sigma + np.diag(b / y**2)
        direction = np.linalg.solve(hessian, gradient)
        step = 1.0  # no-float: allow -- Newton's step length
        while np.any(y - step * direction <= 0):
            step /= 2
        y = y - step * direction
    gradient = sigma @ y - b / y
    if np.max(np.abs(gradient)) > RISK_PARITY_TOLERANCE * np.max(np.abs(b / y)):
        raise ValidationError(
            "risk parity's risk contributions did not settle on their budgets",
            code=E_OPT_UNCONVERGED,
            remedy="Nothing is reported from weights whose risks are not yet at budget; "
            "report it.",
        )
    return y


def _cluster_variance(
    sigma: Array, members: Sequence[int]
) -> float:  # no-float: allow -- HRP's arithmetic
    block = sigma[np.ix_(members, members)]
    inverse = 1.0 / np.diag(block)  # no-float: allow -- inverse variances
    w = inverse / inverse.sum()
    return float(w @ block @ w)  # no-float: allow -- HRP's arithmetic


def hrp(sigma: Array, method: Linkage) -> tuple[Array, tuple[int, ...]]:
    """Hierarchical risk parity; returns the weights and the leaves' order.

    A single asset takes everything; two or more are clustered.
    """
    count = sigma.shape[0]
    if count == 1:
        return np.ones(1), (0,)
    deviation = np.sqrt(np.diag(sigma))
    ratio = sigma / np.outer(deviation, deviation)
    correlation = np.clip(ratio, -1.0, 1.0)  # no-float: allow -- a correlation's bounds
    halved = (1.0 - correlation) / 2.0  # no-float: allow -- correlation distance
    distance = np.sqrt(np.clip(halved, 0.0, None))  # no-float: allow -- rounding below 0
    np.fill_diagonal(distance, 0.0)  # no-float: allow -- an asset's distance to itself
    tree = linkage(squareform(distance, checks=False), method=str(method))
    order = tuple(int(i) for i in leaves_list(tree))
    weights = np.ones(count)
    pending: list[list[int]] = [list(order)]
    while pending:
        cluster = pending.pop(0)
        if len(cluster) < 2:
            continue
        half = len(cluster) // 2
        left, right = cluster[:half], cluster[half:]
        v_left = _cluster_variance(sigma, left)
        v_right = _cluster_variance(sigma, right)
        alpha = 1.0 - v_left / (v_left + v_right)  # no-float: allow -- HRP's split
        weights[left] *= alpha
        weights[right] *= 1.0 - alpha  # no-float: allow -- HRP's split
        pending.extend([left, right])
    return weights, order


@dataclass(frozen=True, slots=True)
class Ratio:
    """Maximum diversification's answer: the last step's solve, and how many steps."""

    solved: Solved
    steps: int
    ratio: float  # no-float: allow -- the solver's ratio, reported in Decimal upstream


def diversification_ratio(w: Array, sigma: Array) -> float:  # no-float: allow -- the ratio
    """``sd'w / sqrt(w'Σw)``, *sd* the deviations: one for one asset, more as risks offset."""
    spread = float(np.sqrt(np.diag(sigma)) @ w)  # no-float: allow -- the ratio's numerator
    risk = float(np.sqrt(w @ sigma @ w))  # no-float: allow -- the ratio's denominator
    return spread / risk


def maximum_diversification(
    sigma: Array,
    w: Any,
    step: Callable[[Any], Solved],
) -> Ratio:
    """The weights *w* that maximize the diversification ratio over *sigma*.

    *step* solves ``Maximize(goal)`` under the caller's rows and returns the
    solve, leaving the point in *w*. Assets without variance must already be
    held fixed by those rows: they add nothing to either side of the ratio.
    """
    deviation = np.sqrt(np.diag(sigma))
    values, vectors = np.linalg.eigh(sigma)
    roots = np.sqrt(np.clip(values, 0.0, None))  # no-float: allow -- Σ's square root
    root = np.diag(roots) @ vectors.T
    t = 0.0  # no-float: allow -- Dinkelbach starts from the ratio of nothing
    for steps in range(1, MAX_DINKELBACH_STEPS + 1):
        solved = step(cp.Maximize(deviation @ w - t * norm(root @ w, 2)))
        assert w.value is not None
        found = np.asarray(w.value, dtype=float)  # no-float: allow -- read from the solver
        reached = diversification_ratio(found, sigma)
        if reached - t <= DINKELBACH_TOLERANCE * reached:
            return Ratio(solved=solved, steps=steps, ratio=reached)
        t = reached
    raise ValidationError(
        f"maximum diversification did not settle in {MAX_DINKELBACH_STEPS} steps",
        code=E_OPT_UNCONVERGED,
        remedy="Nothing is reported from a ratio that is still rising; report it.",
    )


def as_decimal(value: float) -> Decimal:  # no-float: allow -- a figure read to be reported
    """A float figure, to the 1e-10 boundary weights are reported at."""
    return Decimal(repr(value)).quantize(Decimal("1E-10"))
