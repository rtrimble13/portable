"""Building blocks: small, tested pieces a method is composed from. ADR 0061 §4.

Each returns CVXPY expressions or constraints. Phase 1 starts with what a
minimum-variance portfolio needs, and methods (#90) add the rest here, one
tested block at a time. Constraints are specs in
:mod:`portable_core.optimize.constraints` (#17).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Any

import cvxpy as cp
import numpy as np
from cvxpy.atoms.affine.sum import sum as total_of
from cvxpy.atoms.affine.wraps import psd_wrap
from cvxpy.atoms.quad_form import quad_form

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.convert import Array, to_covariance, weights_from
from portable_core.optimize.program import Program, Solved, solve

__all__ = [
    "Allocation",
    "Cvar",
    "Tail",
    "budget",
    "cvar",
    "cvar_of",
    "long_only",
    "minimum_variance",
    "normalized",
    "tail",
    "variance",
    "weights",
]


@dataclass(frozen=True, slots=True)
class Allocation:
    """Weights, as `Decimal` at the 1e-10 boundary, and what produced them."""

    weights: tuple[Decimal, ...]
    solved: Solved


def weights(count: int) -> Any:
    """One weight per asset."""
    return cp.Variable(count, name="w")


def budget(w: Any, total: int = 1) -> Any:
    """The weights sum to *total*: fully invested at 1."""
    return total_of(w) == total


def long_only(w: Any) -> Any:
    """No weight below zero."""
    return w >= 0


def variance(w: Any, covariance: Array) -> Any:
    """The portfolio's variance, w'Σw. *covariance* has been checked PSD (convert)."""
    return quad_form(w, psd_wrap(covariance))


def normalized(covariance: Array) -> Array:
    """*covariance* over its mean diagonal: the same minimizer, at a scale a solver suits.

    Monthly variances near 1e-4 sit close to a solver's absolute tolerances,
    which then stop it short of the optimum. Dividing by a positive constant
    changes no argmin. A covariance with a zero diagonal is refused: every
    portfolio would have zero variance, and no minimum would be meaningful.
    """
    scale = np.mean(np.diag(covariance))
    if not scale > 0:
        raise ValidationError(
            "the covariance has no variance on its diagonal",
            code=E_OPT_INPUT,
            remedy="A risk model in which nothing varies cannot rank portfolios by risk.",
        )
    normalized_matrix: Array = covariance / scale
    return normalized_matrix


def minimum_variance(
    covariance: Sequence[Sequence[Decimal]], *, long_only_weights: bool = True
) -> Allocation:
    """The fully invested portfolio of least variance.

    Without the long-only constraint it has the closed form w = Σ⁻¹1 / 1'Σ⁻¹1,
    which the tests hold it to.
    """
    sigma = normalized(to_covariance(covariance))
    w = weights(sigma.shape[0])
    constraints: dict[str, Any] = {"budget": budget(w)}
    if long_only_weights:
        constraints["long only"] = long_only(w)
    program = Program(cp.Minimize(variance(w, sigma)), constraints)
    solved = solve(program)
    return Allocation(weights_from(w.value), solved)


# ── expected shortfall (#90, part 2) ────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Tail:
    """How many scenarios a confidence level leaves in the tail: k = (1 - alpha) x T.

    ``whole`` worst losses count fully and the next one counts by
    ``fraction``. Worked out in ``Decimal``, so 0.95 of 100 scenarios leaves
    exactly 5, never 5.000000000000004.
    """

    confidence: Decimal
    scenarios: int
    size: Decimal
    whole: int
    fraction: Decimal


def tail(confidence: Decimal, scenarios: int) -> Tail:
    """The tail at *confidence* over *scenarios* equally likely scenarios.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for a confidence not strictly
            between 0 and 1, or no scenarios.
    """
    if not Decimal(0) < confidence < Decimal(1):
        raise ValidationError(
            f"a confidence of {confidence} is not strictly between 0 and 1",
            code=E_OPT_INPUT,
            remedy="State CVaR's confidence as a fraction: 95% is 0.95.",
        )
    if scenarios < 1:
        raise ValidationError(
            "CVaR is measured over scenarios, and there are none",
            code=E_OPT_INPUT,
            remedy="Name a scenario set with at least one scenario.",
        )
    with localcontext(PORTABLE_CONTEXT):
        size = (1 - confidence) * scenarios
        whole = int(size.to_integral_value(rounding=ROUND_FLOOR))
        fraction = size - whole
    return Tail(confidence, scenarios, size, whole, fraction)


@dataclass(frozen=True, slots=True, eq=False)
class Cvar:
    """Rockafellar-Uryasev CVaR of the losses ``-R w``: an expression and what makes it one.

    ``expression`` is ``zeta + sum(u) / k`` with ``u >= -R w - zeta`` and
    ``u >= 0``. Minimized, it is the CVaR exactly and ``zeta`` a VaR; held
    under a limit, the solver may leave ``u`` and ``zeta`` loose, so the
    value of ``expression`` is then only an upper bound. Read the CVaR of a
    solution with :func:`cvar_of`, never from ``expression``.
    """

    expression: Any
    constraints: tuple[Any, ...]
    returns: Array = field(repr=False)
    tail: Tail


def cvar(w: Any, returns: Array, confidence: Decimal) -> Cvar:
    """The CVaR at *confidence* of the portfolio *w* over the scenario rows of *returns*."""
    if returns.ndim != 2 or returns.shape[1] != w.shape[0] or not np.all(np.isfinite(returns)):
        raise ValidationError(
            f"a scenario set of shape {returns.shape} for {w.shape[0]} assets",
            code=E_OPT_INPUT,
            remedy="One finite return per asset in every scenario, in the assets' order.",
        )
    found = tail(confidence, returns.shape[0])
    zeta = cp.Variable(name="value_at_risk")
    excess = cp.Variable(returns.shape[0], nonneg=True, name="excess_loss")
    size = float(found.size)  # no-float: allow -- the solver's tail size
    return Cvar(
        expression=zeta + total_of(excess) / size,
        constraints=(excess >= -(returns @ w) - zeta,),
        returns=returns,
        tail=found,
    )


def cvar_of(
    weights_found: Array, returns: Array, found: Tail
) -> float:  # no-float: allow -- read
    """The CVaR of fixed weights, exactly: the worst k losses' mean, the last one in part."""
    losses = np.sort(-(returns @ weights_found))[::-1]
    whole = float(np.sum(losses[: found.whole]))  # no-float: allow -- the tail's sum
    if found.fraction > 0:
        part = float(found.fraction)  # no-float: allow -- the tail's fraction
        whole += part * float(losses[found.whole])  # no-float: allow -- the tail's sum
    return whole / float(found.size)  # no-float: allow -- the tail's mean
