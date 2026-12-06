"""Building blocks: small, tested pieces a method is composed from. ADR 0061 §4.

Each returns CVXPY expressions or constraints. Phase 1 starts with what a
minimum-variance portfolio needs, and methods (#90) add the rest here, one
tested block at a time. Constraints are specs in
:mod:`portable_core.optimize.constraints` (#17).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import cvxpy as cp
import numpy as np
from cvxpy.atoms.affine.sum import sum as total_of
from cvxpy.atoms.affine.wraps import psd_wrap
from cvxpy.atoms.quad_form import quad_form

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.convert import Array, to_covariance, weights_from
from portable_core.optimize.program import Program, Solved, solve

__all__ = [
    "Allocation",
    "budget",
    "long_only",
    "minimum_variance",
    "normalized",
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
