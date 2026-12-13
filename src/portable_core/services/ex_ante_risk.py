"""The ex-ante volatility of a book, from its assets' own history, in ``Decimal``. ADR 0067.

`risky vol` measures the book as it stands -- a `.port`'s holdings at
``--as-of``, or a custom `.bmk`'s declared weights -- over its securities'
monthly total returns, through the covariance `po` estimates from the same
files (#21). It is not `pert`'s three-year standard deviation, which is ex
post, from the portfolio's own 36 monthly returns (``PORT-GIPS-F01``). Every
figure here is theoretical supplemental information, never linked to a track
record (``PORT-GIPS-H08``, ``I11``, ``J04``).

Every figure is ``Decimal`` arithmetic on the ``Decimal`` covariance
(ADR 0067 §3): the variance ``w' Sigma w``, its square root, each asset's
contribution ``w_i (Sigma w)_i / sigma``, which sum to sigma, and each
correlation ``Sigma_ij / sqrt(Sigma_ii Sigma_jj)``.

What is refused, never estimated (ADR 0067 §5, §7):

* a sample of fewer than :data:`MIN_OBSERVATIONS` periods;
* an option in the book, which a linear weight misstates (#22, #24).
"""

from __future__ import annotations

import decimal
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.domain.book import Book
from portable_core.domain.enums import InstrumentType
from portable_core.errors import ValidationError
from portable_core.errors.kinds import (
    E_INVARIANT_BROKEN,
    E_RISKY_SHORT_SAMPLE,
    E_RISKY_UNSUPPORTED_INSTRUMENT,
)
from portable_core.optimize.estimate import (
    PERIODS_PER_YEAR,
    CovarianceEstimate,
    CovarianceMethod,
    Ragged,
    estimate_covariance,
)
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services.optimization_inputs import DEFAULT_MONTHS, history_for

__all__ = [
    "FREQUENCY",
    "MIN_OBSERVATIONS",
    "THEORETICAL",
    "AssetRisk",
    "Hashes",
    "Request",
    "VolatilityReport",
    "check_instruments",
    "measure",
    "variance",
    "volatility",
]

#: The fewest periods any volatility is estimated from (ADR 0067 §7).
MIN_OBSERVATIONS: Final = 24

#: `risky vol`'s periodicity in this release; daily joins with VaR (ADR 0067 §9).
FREQUENCY: Final = "monthly"

#: The statement every `risky` output carries first (ADR 0067 §1).
THEORETICAL: Final = (
    "Theoretical, ex ante: the book as it stands on its date, measured over its "
    "securities' own history, not over any period it was held (PORT-GIPS-I11). "
    "Supplemental information, never linked to a track record (PORT-GIPS-J04), and "
    "not the ex-post three-year standard deviation `pert risk` reports (PORT-GIPS-F01)."
)

#: Refused instrument types, each with the issue that will measure it.
_UNSUPPORTED: Final = {InstrumentType.OPTION: "#24"}


def _short(observations: int, what: str) -> ValidationError:
    return ValidationError(
        f"{observations} monthly observation(s) for {what}: fewer than the "
        f"{MIN_OBSERVATIONS} any volatility is estimated from",
        code=E_RISKY_SHORT_SAMPLE,
        remedy=(
            f"A window of at least {MIN_OBSERVATIONS} months (--months), over a .bmk "
            "whose history reaches back that far. A shorter window is a different "
            "estimator, not a less certain one (ADR 0067 §7)."
        ),
        observations=observations,
        minimum=MIN_OBSERVATIONS,
    )


# ── the request and the result ───────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Request:
    """How the covariance is estimated: no method is a default here (ADR 0061, #14)."""

    covariance: CovarianceMethod
    months: int = DEFAULT_MONTHS
    ragged: Ragged | None = None
    ewma_lambda: Decimal | None = None
    allow_fewer_observations: bool = False

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (
            ("frequency", FREQUENCY),
            ("covariance", str(self.covariance)),
            ("months", str(self.months)),
            ("ragged", "none" if self.ragged is None else str(self.ragged)),
            ("ewma_lambda", "none" if self.ewma_lambda is None else str(self.ewma_lambda)),
            ("allow_fewer_observations", str(self.allow_fewer_observations).lower()),
        )


@dataclass(frozen=True, slots=True)
class AssetRisk:
    """One asset's weight, volatility and part of the book's."""

    asset: str
    weight: Decimal
    riskless: bool
    #: Annualized, x sqrt(12). Exactly zero for cash, which has no variance.
    volatility: Decimal
    #: ``w_i (Sigma w)_i / sigma``, annualized; the contributions sum to sigma.
    #: None when the book has no variance, so there is nothing to share.
    contribution: Decimal | None
    #: ``contribution / sigma``: the asset's share of the book's risk.
    share: Decimal | None


@dataclass(frozen=True, slots=True)
class Hashes:
    book: str
    history: str
    parameters: str


@dataclass(frozen=True, slots=True)
class VolatilityReport:
    book: Book
    covariance: CovarianceEstimate
    request: Request
    #: The book's variance and volatility, annualized (x12, x sqrt(12)).
    variance: Decimal
    volatility: Decimal
    #: The book's volatility over one month, never annualized.
    volatility_monthly: Decimal
    assets: tuple[AssetRisk, ...]
    #: The assets with variance, in the book's order, and their correlations.
    #: Cash has none: a correlation with a constant is undefined, not zero.
    correlated: tuple[str, ...]
    correlation: tuple[tuple[Decimal, ...], ...]
    hashes: Hashes
    #: The fewest observations any asset's variance was estimated from.
    observations: int
    warnings: tuple[str, ...] = ()


# ── the arithmetic ───────────────────────────────────────────────────────────


def variance(weights: Mapping[str, Decimal], covariance: CovarianceEstimate) -> Decimal:
    """``w' Sigma w`` over *covariance*'s assets, in ``Decimal``. `po` reads it too."""
    assets = covariance.assets
    with decimal.localcontext(PORTABLE_CONTEXT):
        total = Decimal(0)
        for i, a in enumerate(assets):
            for j, b in enumerate(assets):
                total += weights[a] * weights[b] * covariance.matrix[i][j]
        return total


def _observations(covariance: CovarianceEstimate) -> int:
    """The fewest months any asset's variance read: the window, or pairwise each one's."""
    if covariance.provenance.parameter("ragged") == str(Ragged.PAIRWISE):
        return min(c.observations for c in covariance.coverage if not c.riskless)
    return covariance.provenance.observations


def volatility(
    book: Book, covariance: CovarianceEstimate, request: Request
) -> VolatilityReport:
    """The book's ex-ante volatility, each asset's, their contributions and correlations.

    Raises:
        ValidationError: ``PT-E-RISKY-SHORT-SAMPLE`` below :data:`MIN_OBSERVATIONS`.
    """
    observations = _observations(covariance)
    if observations < MIN_OBSERVATIONS:
        raise _short(observations, f"{book.name} on {book.as_of.isoformat()}")
    weights = {label: book.weights.get(label, Decimal(0)) for label in covariance.assets}
    matrix = covariance.matrix
    assets = covariance.assets
    riskless = {c.asset for c in covariance.coverage if c.riskless}
    with decimal.localcontext(PORTABLE_CONTEXT):
        total = variance(weights, covariance)
        if total < 0:
            raise ValidationError(
                f"the book's variance is {total}, below zero",
                code=E_INVARIANT_BROKEN,
                remedy="A covariance that passed the positive semi-definite check cannot "
                "give this; report it.",
            )
        sigma = total.sqrt()
        monthly = (total / PERIODS_PER_YEAR).sqrt()
        rows = []
        for i, a in enumerate(assets):
            marginal = sum(
                (matrix[i][j] * weights[b] for j, b in enumerate(assets)), Decimal(0)
            )
            # Cash's covariances are exactly zero: its part is zero, written as one.
            part = Decimal(0) if a in riskless else weights[a] * marginal
            rows.append(
                AssetRisk(
                    asset=a,
                    weight=weights[a],
                    riskless=a in riskless,
                    volatility=matrix[i][i].sqrt(),
                    contribution=None if sigma == 0 else part / sigma,
                    share=None if total == 0 else part / total,
                )
            )
        correlated = tuple(a for a in assets if a not in riskless)
        where = {a: assets.index(a) for a in correlated}
        roots = {a: matrix[where[a]][where[a]].sqrt() for a in correlated}
        correlation = tuple(
            tuple(
                Decimal(1) if a == b else matrix[where[a]][where[b]] / (roots[a] * roots[b])
                for b in correlated
            )
            for a in correlated
        )
    warnings = []
    if covariance.short:
        warnings.append(
            f"{', '.join(covariance.short)} {'has' if len(covariance.short) == 1 else 'have'} "
            f"fewer months than the window of {len(covariance.provenance.months)}; the "
            f"{covariance.provenance.parameter('ragged')} policy was applied."
        )
    if covariance.provenance.parameter("fewer_observations_than_assets") == "true":
        warnings.append(
            "The covariance was estimated from fewer months than assets, accepted on "
            "purpose: it is singular, and some allocation has no variance under it."
        )
    return VolatilityReport(
        book=book,
        covariance=covariance,
        request=request,
        variance=total,
        volatility=sigma,
        volatility_monthly=monthly,
        assets=tuple(rows),
        correlated=correlated,
        correlation=correlation,
        hashes=Hashes(
            book=book.digest(),
            history=covariance.provenance.input_hash,
            parameters=_sha256("\n".join(f"{k}={v}" for k, v in request.parameters())),
        ),
        observations=observations,
        warnings=tuple(warnings),
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── what the book holds ──────────────────────────────────────────────────────


def check_instruments(book: Book, repos: Repositories) -> None:
    """Refuse a `.port` book holding an instrument a linear weight would misstate.

    An option's loss is not its weight times anything: it is revalued under
    each scenario, or refused (#22). Phase 1 refuses it (ADR 0067 §5).

    Raises:
        ValidationError: ``PT-E-RISKY-UNSUPPORTED-INSTRUMENT``.
    """
    refused: list[tuple[str, InstrumentType]] = []
    for line in book.lines:
        if line.instrument_id is None:
            continue
        instrument = repos.instruments.get(line.instrument_id)
        if instrument is not None and instrument.instrument_type in _UNSUPPORTED:
            refused.append((line.label, instrument.instrument_type))
    if refused:
        kinds = sorted({str(kind) for _, kind in refused})
        issues = sorted({_UNSUPPORTED[kind] for _, kind in refused})
        raise ValidationError(
            f"{book.name} holds {', '.join(label for label, _ in refused)} "
            f"({', '.join(kinds)}): a weight on an option misstates its risk in exactly "
            "the tail that matters, so it is not measured as one",
            code=E_RISKY_UNSUPPORTED_INSTRUMENT,
            remedy=(
                f"Options are revalued under every scenario in a later release "
                f"({', '.join(issues)}). Until then, measure a book without them: a custom "
                ".bmk of the other holdings' weights."
            ),
            instruments=[label for label, _ in refused],
        )


def measure(
    book: Book,
    history_index: IndexRepositories,
    request: Request,
    *,
    through: date | None = None,
) -> VolatilityReport:
    """Read the history, estimate the covariance as `po` does, and measure the book."""
    on = through or book.as_of
    history = history_for(book, history_index, through=on, months=request.months)
    covariance = estimate_covariance(
        history,
        request.covariance,
        ragged=request.ragged,
        ewma_lambda=request.ewma_lambda,
        allow_fewer_observations=request.allow_fewer_observations,
    )
    return volatility(book, covariance, request)
