"""Resampled mean-variance (Michaud): the draws, and what is recorded of them. Issue #90.

Mean-variance takes its estimates at their word, and its answer moves far
on a small change in them. Resampling (#90, part 3b) draws *count* histories
of the stated length from a normal with the estimated mean and covariance,
estimates each one exactly as the history was (the sample mean, and the
same covariance method), solves mean-variance on each under the same
constraints, and averages the weights. Every constraint set `po` builds is
convex, so the average of feasible weights is feasible; it is checked
again all the same.

Nothing is drawn without a stated count and seed, and the generator is
PCG64, so a run is reproduced exactly. Each weight's spread across the draws
is reported beside the average: how far the estimates leave it unsettled.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

import numpy as np

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.convert import Array
from portable_core.optimize.estimate import PERIODS_PER_YEAR, CovarianceMethod, covariance_of

__all__ = ["RESAMPLES", "Resample", "Resampling", "draws"]

#: The fewest and most draws a resampling takes: two for a spread at all.
RESAMPLES: Final = (2, 10_000)


@dataclass(frozen=True, slots=True)
class Resample:
    """What a resampling is asked for: none of it has a default."""

    count: int
    seed: int
    #: The months each draw holds: the history's length.
    observations: int
    method: CovarianceMethod
    ewma_lambda: Decimal | None = None

    def parameters(self) -> tuple[tuple[str, str], ...]:
        found = [
            ("resamples", str(self.count)),
            ("seed", str(self.seed)),
            ("observations", str(self.observations)),
            ("covariance", str(self.method)),
            ("generator", "PCG64"),
        ]
        if self.ewma_lambda is not None:
            found.append(("lambda", str(self.ewma_lambda)))
        return tuple(found)


@dataclass(frozen=True, slots=True)
class Resampling:
    """What the draws found: the spread of each weight, and how they were solved."""

    resample: Resample
    #: Each weight's standard deviation across the draws (n - 1), in asset order.
    spread: tuple[Decimal, ...]
    solver: str
    solver_version: str
    modeller: str
    #: The fewest and most iterations any draw's solve took; None where unreported.
    iterations: tuple[int, int] | None
    #: The largest violation found on any draw's solution.
    max_violation: Decimal
    #: The largest violation found on the average, re-evaluated row by row.
    average_violation: Decimal


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


def _checked(resample: Resample) -> None:
    fewest, most = RESAMPLES
    if not fewest <= resample.count <= most:
        raise _refuse(
            f"{resample.count} resamples",
            f"Between {fewest} and {most}: a spread needs two draws at least.",
        )
    if resample.seed < 0:
        raise _refuse(f"a seed of {resample.seed}", "A seed is a nonnegative integer.")
    if resample.observations < 2:
        raise _refuse(
            f"draws of {resample.observations} month(s) estimate nothing",
            "Each draw holds as many months as the history: two at least.",
        )
    if (resample.method is CovarianceMethod.EWMA) != (resample.ewma_lambda is not None):
        raise _refuse(
            "a lambda is stated with EWMA, and only then",
            "Each draw is estimated as the history was: state EWMA's lambda.",
        )


def draws(mu: Array, sigma: Array, resample: Resample) -> Iterator[tuple[Array, Array]]:
    """Each draw's annualized expected returns and covariance, in turn.

    *mu* and *sigma* are annualized. An asset with no variance in *sigma*
    (cash) is not drawn: it keeps its expected return and no variance in
    every draw. The others' monthly returns are drawn from a normal with
    mean mu / 12 and covariance sigma / 12, and estimated by the sample mean
    and *resample*'s covariance method, annualized by x12.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for a count, seed or length
            out of range.
    """
    _checked(resample)
    risky = [i for i in range(sigma.shape[0]) if sigma[i, i] > 0]
    if not risky:
        raise _refuse(
            "every asset is riskless: nothing to draw", "Hold an asset with variance."
        )
    mean = mu[risky] / PERIODS_PER_YEAR
    cov = sigma[np.ix_(risky, risky)] / PERIODS_PER_YEAR
    rng = np.random.Generator(np.random.PCG64(resample.seed))
    lam = resample.ewma_lambda
    for _ in range(resample.count):
        x = rng.multivariate_normal(mean, cov, size=resample.observations, method="eigh")
        drawn_mu = mu.copy()
        drawn_mu[risky] = x.mean(axis=0) * PERIODS_PER_YEAR
        monthly = np.atleast_2d(covariance_of(x, resample.method, lam))
        annual = monthly * PERIODS_PER_YEAR
        drawn_sigma = np.zeros_like(sigma)
        drawn_sigma[np.ix_(risky, risky)] = (annual + annual.T) / 2
        yield drawn_mu, drawn_sigma
