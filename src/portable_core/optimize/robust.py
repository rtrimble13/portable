"""The uncertainty in expected returns, as an ellipsoid: robust mean-variance. Issue #90.

Robust mean-variance (#90, part 3b) does not take the expected returns mu at
their word. It takes the worst expected return within an ellipsoid around
them,

    { m : (m - mu)' Omega^-1 (m - mu) <= kappa^2 },

whose least value of m'w is mu'w - kappa sqrt(w' Omega w), and maximizes that
less the variance penalty. Omega is the covariance of the estimate of mu,
which the caller supplies with its source (the service gives Sigma / T for a
historical mean, and the posterior's own uncertainty for Black-Litterman);
no Omega is assumed here.

kappa is never a tuning number: it is read from a stated confidence p, as
the radius that holds the true mean with probability p when the estimate is
normal, sqrt(chi-square quantile at p), with one degree of freedom per asset
whose expected return is uncertain (Omega's diagonal positive). At p = 0.95
and one degree of freedom, kappa = 1.96.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import Any

import numpy as np
from scipy.stats import chi2

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.convert import Array, _float, to_covariance

__all__ = ["Ellipsoid", "Uncertainty", "ellipsoid", "kappa", "square_root", "worst_case"]


@dataclass(frozen=True, slots=True)
class Uncertainty:
    """Omega, the annualized covariance of the expected returns' estimate, and p."""

    #: One row and column per asset, in the book's order; exactly symmetric, PSD.
    matrix: tuple[tuple[Decimal, ...], ...]
    #: The probability that the ellipsoid holds the true mean.
    confidence: Decimal


@dataclass(frozen=True, slots=True, eq=False)
class Ellipsoid:
    """An uncertainty set ready for a solve: Omega's root, and its radius."""

    uncertainty: Uncertainty
    #: F with F'F = Omega, so ||F w|| = sqrt(w' Omega w).
    factor: Array = field(repr=False)
    kappa: Decimal
    #: The assets whose expected return is uncertain: chi-square's degrees of freedom.
    dof: int

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (
            ("robust_confidence", str(self.uncertainty.confidence)),
            ("kappa", str(self.kappa)),
            ("dof", str(self.dof)),
        )


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


def square_root(matrix: Array) -> Array:
    """The symmetric root S of a PSD *matrix*: S'S = S S = *matrix*.

    Eigenvalues below zero, which a matrix passed as PSD to a tolerance may
    carry, are read as zero: within that tolerance they are zero.
    """
    values, vectors = np.linalg.eigh(matrix)
    root: Array = (vectors * np.sqrt(np.clip(values, 0, None))) @ vectors.T
    return root


def kappa(confidence: Decimal, dof: int) -> Decimal:
    """sqrt of the chi-square quantile at *confidence* with *dof* degrees of freedom.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for a confidence not strictly
            between 0 and 1, or no degree of freedom.
    """
    if not Decimal(0) < confidence < Decimal(1):
        raise _refuse(
            f"a robust confidence of {confidence} is not strictly between 0 and 1",
            "State the probability that the ellipsoid holds the true mean, such as 0.95.",
        )
    if dof < 1:
        raise _refuse(
            "no expected return is uncertain: Omega's diagonal is zero",
            "Robust mean-variance guards against error in the expected returns; with "
            "none, it is mean-variance.",
        )
    quantile = chi2.ppf(_float(confidence, what="the robust confidence"), dof)
    radius = float(np.sqrt(quantile))  # no-float: allow -- kappa, read out once
    return Decimal(repr(radius))


def ellipsoid(uncertainty: Uncertainty, assets: int) -> Ellipsoid:
    """The uncertainty set of *uncertainty* over *assets* assets.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for an Omega that is not square,
            symmetric and PSD, or not one row per asset; or a confidence
            :func:`kappa` refuses.
    """
    omega = to_covariance(uncertainty.matrix, what="the uncertainty in expected returns")
    if omega.shape[0] != assets:
        raise _refuse(
            f"{assets} assets and an uncertainty of {omega.shape[0]}",
            "One row and column of Omega per asset, in the same order.",
        )
    dof = sum(1 for row, values in enumerate(uncertainty.matrix) if values[row] > 0)
    return Ellipsoid(
        uncertainty=uncertainty,
        factor=square_root(omega),
        kappa=kappa(uncertainty.confidence, dof),
        dof=dof,
    )


def worst_case(
    weights: Sequence[Decimal],
    expected: Sequence[Decimal],
    omega: Sequence[Sequence[Decimal]],
    radius: Decimal,
) -> Decimal:
    """mu'w - kappa sqrt(w' Omega w): the least expected return within the ellipsoid.

    In `Decimal`, from the reported weights. A quadratic form a hair below
    zero, which a matrix PSD to a tolerance allows, is read as zero.
    """
    with localcontext(PORTABLE_CONTEXT):
        mean = sum((w * m for w, m in zip(weights, expected, strict=True)), Decimal(0))
        form = sum(
            (
                wi * wj * omega[i][j]
                for i, wi in enumerate(weights)
                for j, wj in enumerate(weights)
            ),
            Decimal(0),
        )
        spread: Any = max(form, Decimal(0)).sqrt()
        found: Decimal = mean - radius * spread
        return found
