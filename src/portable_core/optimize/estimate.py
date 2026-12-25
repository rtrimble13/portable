"""Estimation: covariance, expected returns and scenarios, with what each came from.

ADR 0061 §3, shared with `risky` (#21). The input is :class:`History`: each
asset's monthly total returns, as `Decimal`, over a stated window of month
ends. Its builder (:mod:`portable_core.services.optimization_inputs`) reads
them from a `.bmk`; nothing here reads a file.

* **Covariance** is the sample covariance, Ledoit-Wolf, OAS, or EWMA with its
  lambda stated, of the assets' own monthly returns, annualized by x12. A
  factor covariance is never estimated here (ADR 0058).
* **Expected returns** are historical, equilibrium (pi = delta x Sigma x w,
  with delta stated) or supplied. None is a default: the method is named.
* **Scenarios** for CVaR are the historical months, a block bootstrap of
  them, or Monte Carlo draws, each from a stated seed. They are monthly.

What is refused, never repaired: an asset with no history; a ragged history
with no policy stated for it; fewer observations than assets unless that is
accepted on purpose; a covariance that is not positive semi-definite. An
asset with less history than the window is **reported** on the result,
never dropped and never zero-filled.

Every result carries a :class:`Provenance`: the source, the months, the
method, its parameters and a SHA-256 of the input it was computed from.
"""

from __future__ import annotations

import enum
import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from importlib.metadata import version as _version
from typing import Any, Final

import numpy as np

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize import covariance as _cov
from portable_core.optimize.convert import Array, _float, to_covariance, to_vector

__all__ = [
    "PERIODS_PER_YEAR",
    "CovarianceEstimate",
    "CovarianceMethod",
    "Coverage",
    "ExpectedReturns",
    "Frequency",
    "History",
    "Provenance",
    "Ragged",
    "ReturnsMethod",
    "ScenarioMethod",
    "Scenarios",
    "bootstrap_rows",
    "covariance_of",
    "estimate_covariance",
    "expected_returns",
    "ledoit_wolf",
    "oas",
    "period_covariance",
    "scenarios",
]

#: Returns are monthly (the owner's choice, recorded in ADR 0061's as-built
#: section), so a covariance and a mean are annualized by x12.
PERIODS_PER_YEAR: Final = 12

#: How far a book's weights may sum from 1 and still give an equilibrium.
_WEIGHT_SUM_TOLERANCE: Final = Decimal("1E-10")


class CovarianceMethod(enum.StrEnum):
    """How a covariance is estimated from monthly returns."""

    #: Unbiased: deviations from the mean, divided by n - 1.
    SAMPLE = "sample"
    #: Ledoit and Wolf (2004), shrunk toward mu x I, as scikit-learn computes it.
    LEDOIT_WOLF = "ledoit_wolf"
    #: Chen, Wiesel, Eldar and Hero (2010), as scikit-learn computes it.
    OAS = "oas"
    #: Exponentially weighted, with its lambda stated.
    EWMA = "ewma"


class Ragged(enum.StrEnum):
    """What is done when the assets' histories are of unequal length."""

    #: Truncate every asset to the months all of them have.
    COMMON = "common"
    #: Each pair over the months both have: the sample covariance only, and
    #: refused if the result is not positive semi-definite.
    PAIRWISE = "pairwise"


class ReturnsMethod(enum.StrEnum):
    """Where expected returns come from. None is a default."""

    HISTORICAL = "historical"
    EQUILIBRIUM = "equilibrium"
    SUPPLIED = "supplied"
    #: The equilibrium updated by views: :func:`portable_core.optimize.black_litterman`.
    BLACK_LITTERMAN = "black_litterman"


class Frequency(enum.StrEnum):
    """How often a history's returns are measured (ADR 0067 §4)."""

    #: One return per calendar month, to its last session: `po`'s, and `risky vol`'s.
    MONTHLY = "monthly"
    #: One return per session of the `.bmk`'s calendar: `risky var` and `risky backtest`'s.
    DAILY = "daily"


class ScenarioMethod(enum.StrEnum):
    """How CVaR's scenarios are drawn."""

    HISTORICAL = "historical"
    BLOCK_BOOTSTRAP = "block_bootstrap"
    MONTE_CARLO = "monte_carlo"


def _refuse(message: str, *, remedy: str, **context: Any) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


def _decimal(value: Any) -> Decimal:
    """A float the estimator computed, as the `Decimal` its repr reads as."""
    number = float(value)  # no-float: allow -- an estimate, read out once
    if not math.isfinite(number):
        raise _refuse(
            f"an estimate came out as {number!r}",
            remedy="The history holds a value no estimate can be computed from.",
        )
    return Decimal(0) if number == 0 else Decimal(repr(number))


# ── the input ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class History:
    """Each asset's total returns over a window of period ends: monthly, or daily.

    The periods are named :attr:`months` for `po`, whose histories are all
    monthly; a daily history's are sessions, and its :attr:`previous` is the
    session before the first, which the first return is measured from.
    :func:`estimate_covariance`, :func:`expected_returns` and
    :func:`scenarios` refuse a daily history, since each annualizes by x12
    (ADR 0067 §4); :func:`period_covariance` annualizes nothing, and reads either.

    An asset's returns are a subset of :attr:`months`: a month it has none for
    is one before its first close, and it is reported as short. An asset in
    :attr:`riskless` has no returns at all: its price never moves (cash), so
    its variance and every covariance with it are exactly zero, and its return
    is stated, never estimated.
    """

    #: Where the returns came from, as a reader would name it.
    source: str
    assets: tuple[str, ...]
    #: The month ends asked for, ascending.
    months: tuple[date, ...]
    returns: Mapping[str, Mapping[date, Decimal]]
    riskless: frozenset[str] = frozenset()
    frequency: Frequency = Frequency.MONTHLY
    #: The period end before the first: a daily history's first return starts there.
    previous: date | None = None

    def __post_init__(self) -> None:
        if len(set(self.assets)) != len(self.assets) or not self.assets:
            raise ValueError("a history names at least one asset, each once")
        if list(self.months) != sorted(set(self.months)):
            raise ValueError("a history's months are ascending and distinct")
        if self.previous is not None and self.months and self.previous >= self.months[0]:
            raise ValueError("a history's previous period end precedes its first")
        for asset in self.assets:
            if (asset in self.riskless) == (asset in self.returns):
                raise ValueError(f"{asset} is either riskless or has returns, not both")
            for month in self.returns.get(asset, {}):
                if month not in self.months:
                    raise ValueError(f"{asset} has a return for {month}, outside the window")

    @property
    def risky(self) -> tuple[str, ...]:
        return tuple(a for a in self.assets if a not in self.riskless)

    def observations(self, asset: str) -> int:
        return len(self.returns.get(asset, {}))

    def first_month(self, asset: str) -> date | None:
        held = self.returns.get(asset, {})
        return min(held) if held else None

    def digest(self) -> str:
        """A SHA-256 of everything an estimate reads: the input hash it records."""
        months = ",".join(m.isoformat() for m in self.months)
        lines = [f"source={self.source}", f"months={months}"]
        # A monthly history hashes as it did before daily ones existed, so
        # `po`'s recorded input hashes stand.
        if self.frequency is not Frequency.MONTHLY:
            previous = self.previous.isoformat() if self.previous else "none"
            lines.append(f"frequency={self.frequency}; previous={previous}")
        for asset in self.assets:
            if asset in self.riskless:
                lines.append(f"{asset}=riskless")
                continue
            held = self.returns[asset]
            lines.append(
                f"{asset}=" + ",".join(f"{m.isoformat()}:{held[m]}" for m in sorted(held))
            )
        return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


# ── what an estimate records ─────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Coverage:
    """How much history one asset has in the window."""

    asset: str
    observations: int
    #: None for a riskless asset, which has no returns to cover.
    first_month: date | None
    riskless: bool = False


@dataclass(frozen=True, slots=True)
class Provenance:
    """What an estimate came from. ADR 0061 §3."""

    source: str
    method: str
    #: Every parameter, as text, in a fixed order.
    parameters: tuple[tuple[str, str], ...]
    #: The month ends the estimate read.
    months: tuple[date, ...]
    input_hash: str

    @property
    def observations(self) -> int:
        return len(self.months)

    @property
    def first_month(self) -> date | None:
        return self.months[0] if self.months else None

    @property
    def last_month(self) -> date | None:
        return self.months[-1] if self.months else None

    def parameter(self, name: str) -> str | None:
        return dict(self.parameters).get(name)


@dataclass(frozen=True, slots=True)
class CovarianceEstimate:
    """A covariance, by asset, and what it came from.

    Annualized, or per period from :func:`period_covariance`: the
    provenance's ``annualization`` says which.
    """

    assets: tuple[str, ...]
    #: Exactly symmetric, positive semi-definite: :func:`to_covariance` passed it.
    matrix: tuple[tuple[Decimal, ...], ...]
    provenance: Provenance
    coverage: tuple[Coverage, ...]
    #: The assets with fewer months than the window: reported, not dropped.
    short: tuple[str, ...]

    def array(self) -> Array:
        return to_covariance(self.matrix, what="the covariance")


@dataclass(frozen=True, slots=True)
class ExpectedReturns:
    """Annualized expected returns, by asset, and what they came from."""

    assets: tuple[str, ...]
    values: tuple[Decimal, ...]
    provenance: Provenance

    def of(self, asset: str) -> Decimal:
        return self.values[self.assets.index(asset)]


@dataclass(frozen=True, slots=True, eq=False)
class Scenarios:
    """Monthly return scenarios: one row per scenario, one column per asset."""

    assets: tuple[str, ...]
    values: Array = field(repr=False)
    provenance: Provenance


# ── the window ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Window:
    months: tuple[date, ...]
    short: tuple[str, ...]
    coverage: tuple[Coverage, ...]
    ragged: Ragged | None


def _window(history: History, ragged: Ragged | None) -> _Window:
    """The months an estimate reads, under the ragged policy stated."""
    _require_monthly(history)
    return _covered(history, ragged)


def _require_monthly(history: History) -> None:
    if history.frequency is not Frequency.MONTHLY:
        raise _refuse(
            f"a {history.frequency} history: every estimate here is monthly, annualized x12",
            remedy="Read a monthly history for a covariance, a mean or scenarios.",
        )


def _covered(history: History, ragged: Ragged | None) -> _Window:
    """:func:`_window`, at either frequency."""
    coverage = tuple(
        Coverage(
            asset=a,
            observations=history.observations(a),
            first_month=history.first_month(a),
            riskless=a in history.riskless,
        )
        for a in history.assets
    )
    risky = history.risky
    if not risky:
        raise _refuse(
            "every asset is riskless: there is nothing to estimate",
            remedy="A book of cash alone has no covariance to estimate.",
        )
    empty = [a for a in risky if history.observations(a) == 0]
    if empty:
        raise _refuse(
            f"{', '.join(empty)} {'has' if len(empty) == 1 else 'have'} no monthly return "
            f"in the {len(history.months)} months to {history.months[-1].isoformat()}",
            remedy=(
                "An asset with no history cannot be estimated, and is never given zeros. "
                "Hold it in a .bmk refreshed over the window, or leave it out of the book."
            ),
            assets=empty,
        )
    short = tuple(a for a in risky if history.observations(a) < len(history.months))
    if not short:
        return _Window(history.months, (), coverage, ragged)
    if ragged is None:
        described = ", ".join(f"{a} ({history.observations(a)})" for a in short)
        raise _refuse(
            f"the history is ragged: of {len(history.months)} months, {described} have fewer",
            remedy=(
                "State a policy: `common` truncates every asset to the months all of them "
                "have; `pairwise` estimates each pair over the months both have."
            ),
            short=list(short),
            window=len(history.months),
        )
    if ragged is Ragged.PAIRWISE:
        return _Window(history.months, short, coverage, ragged)
    common = tuple(m for m in history.months if all(m in history.returns[a] for a in risky))
    return _Window(common, short, coverage, ragged)


def _matrix(history: History, assets: Sequence[str], months: Sequence[date]) -> Array:
    return np.array(
        [
            [
                _float(history.returns[a][m], what=f"{a}'s return for {m.isoformat()}")
                for a in assets
            ]
            for m in months
        ],
        dtype=np.float64,  # no-float: allow -- the estimator's own array type
    )


def _enough(
    observations: int, assets: int, *, allow_fewer: bool | None, unit: str = "month"
) -> None:
    """Refuse a sample smaller than its assets; None where accepting it is not offered."""
    if observations < 2:
        raise _refuse(
            f"{observations} {unit}(s) are not enough to estimate anything",
            remedy="A covariance needs at least two observations: a longer window.",
            observations=observations,
        )
    if observations < assets and not allow_fewer:
        raise _refuse(
            f"{observations} {unit}s for {assets} assets: fewer observations than assets",
            remedy="A longer window or fewer assets."
            + (
                ""
                if allow_fewer is None
                else " To estimate from them anyway, accept it on purpose: the result "
                "states that it was."
            ),
            observations=observations,
            assets=assets,
        )


# ── the estimators, on demeaned monthly returns ──────────────────────────────


def _centered(x: Array) -> Array:
    return x - x.mean(axis=0)


def ledoit_wolf(x: Array) -> tuple[Array, Decimal]:
    """Ledoit-Wolf shrinkage of *x*'s covariance toward mu x I, and its intensity.

    scikit-learn's ``ledoit_wolf`` with ``assume_centered=False``, written out:
    the empirical covariance divides by n, and the intensity is capped at 1.
    """
    n, p = x.shape
    xc = _centered(x)
    emp = xc.T @ xc / n
    mu = np.trace(emp) / p
    x2 = xc**2
    beta_ = np.sum(x2.T @ x2) / n
    delta_ = np.sum((xc.T @ xc) ** 2) / n**2
    beta = (beta_ - delta_) / (p * n)
    delta = (delta_ - 2 * mu * np.trace(emp) + p * mu**2) / p
    beta = min(beta, delta)
    shrinkage = 0 if beta == 0 else beta / delta
    shrunk = (1 - shrinkage) * emp
    shrunk.flat[:: p + 1] += shrinkage * mu
    return shrunk, _decimal(shrinkage)


def oas(x: Array) -> tuple[Array, Decimal]:
    """Oracle approximating shrinkage of *x*'s covariance toward mu x I, and its intensity.

    scikit-learn's ``oas`` (1.3 and later) with ``assume_centered=False``.
    """
    n, p = x.shape
    xc = _centered(x)
    emp = xc.T @ xc / n
    alpha = np.mean(emp**2)
    mu = np.trace(emp) / p
    mu_squared = mu**2
    numerator = alpha + mu_squared
    denominator = (n + 1) * (alpha - mu_squared / p)
    shrinkage = 1 if denominator == 0 else min(numerator / denominator, 1)
    shrunk = (1 - shrinkage) * emp
    shrunk.flat[:: p + 1] += shrinkage * mu
    return shrunk, _decimal(shrinkage)


def _ewma(x: Array, lam: Decimal) -> Array:
    """Weights lambda^(n-1-t), summing to 1; deviations from the weighted mean."""
    n = x.shape[0]
    decay = _float(lam, what="lambda")
    w = decay ** np.arange(n - 1, -1, -1, dtype=np.float64)  # no-float: allow -- weights
    w = w / w.sum()
    mean = w @ x
    dev = x - mean
    return (dev * w[:, None]).T @ dev


def _monthly(
    x: Array, method: CovarianceMethod, ewma_lambda: Decimal | None
) -> tuple[Array, tuple[tuple[str, str], ...]]:
    """*x*'s monthly covariance by *method*, and what the method found on the way."""
    if method is CovarianceMethod.SAMPLE:
        return np.atleast_2d(np.cov(x, rowvar=False, ddof=1)), ()
    if method is CovarianceMethod.LEDOIT_WOLF:
        monthly, shrinkage = ledoit_wolf(x)
        return monthly, (("shrinkage", str(shrinkage)),)
    if method is CovarianceMethod.OAS:
        monthly, shrinkage = oas(x)
        return monthly, (("shrinkage", str(shrinkage)),)
    if ewma_lambda is None:
        raise _refuse("EWMA has no default lambda", remedy="State it, between 0 and 1.")
    return _ewma(x, ewma_lambda), (("lambda", str(ewma_lambda)),)


def _decimal_rows(
    history: History, assets: Sequence[str], months: Sequence[date]
) -> tuple[tuple[Decimal, ...], ...]:
    return tuple(tuple(history.returns[a][m] for a in assets) for m in months)


def _monthly_decimal(
    rows: Sequence[Sequence[Decimal]], method: CovarianceMethod, ewma_lambda: Decimal | None
) -> tuple[_cov.Matrix, tuple[tuple[str, str], ...]]:
    """*rows*' monthly covariance by *method*, in Decimal (ADR 0067 §3)."""
    if method is CovarianceMethod.SAMPLE:
        return _cov.sample(rows), ()
    if method is CovarianceMethod.LEDOIT_WOLF:
        matrix, shrinkage = _cov.ledoit_wolf(rows)
        return matrix, (("shrinkage", str(shrinkage)),)
    if method is CovarianceMethod.OAS:
        matrix, shrinkage = _cov.oas(rows)
        return matrix, (("shrinkage", str(shrinkage)),)
    if ewma_lambda is None:
        raise _refuse("EWMA has no default lambda", remedy="State it, between 0 and 1.")
    return _cov.ewma(rows, ewma_lambda), (("lambda", str(ewma_lambda)),)


def _pairwise_decimal(history: History, assets: Sequence[str]) -> _cov.Matrix:
    p = len(assets)
    out = [[Decimal(0)] * p for _ in range(p)]
    for i, a in enumerate(assets):
        for j in range(i, p):
            b = assets[j]
            both = sorted(set(history.returns[a]) & set(history.returns[b]))
            if len(both) < 2:
                raise _refuse(
                    f"{a} and {b} share {len(both)} month(s): no covariance between them",
                    remedy="Pairwise estimation needs two months in common for every pair.",
                    assets=[a, b],
                )
            out[i][j] = out[j][i] = _cov.sample_pair(
                [history.returns[a][m] for m in both], [history.returns[b][m] for m in both]
            )
    return tuple(tuple(row) for row in out)


def covariance_of(
    x: Array, method: CovarianceMethod, ewma_lambda: Decimal | None = None
) -> Array:
    """The monthly covariance of the returns *x* (one row a month), by *method*.

    The numpy form of what :func:`estimate_covariance` computes in Decimal
    (:mod:`portable_core.optimize.covariance`), for returns that are floats
    from a generator and not a :class:`History`: resampling's draws (#90,
    part 3b). A test holds the two forms together.
    """
    return _monthly(x, method, ewma_lambda)[0]


def _require_lambda(method: CovarianceMethod, ewma_lambda: Decimal | None) -> None:
    if (method is CovarianceMethod.EWMA) != (ewma_lambda is not None):
        raise _refuse(
            "a lambda is stated with EWMA, and only then",
            remedy="EWMA has no default lambda: state it, between 0 and 1.",
            method=str(method),
        )
    if ewma_lambda is not None and not Decimal(0) < ewma_lambda < Decimal(1):
        raise _refuse(
            f"a lambda of {ewma_lambda} is not between 0 and 1",
            remedy="State a decay between 0 and 1, exclusive.",
        )


def period_covariance(
    history: History, method: CovarianceMethod, *, ewma_lambda: Decimal | None = None
) -> CovarianceEstimate:
    """The covariance of *history*'s assets over one of its periods, never annualized.

    The estimator :func:`estimate_covariance` annualizes, at either
    frequency, for `risky`'s one-period VaR (ADR 0067 §4, §5): a monthly
    history's, x12, is that function's. Every asset has a return in every
    period, or the history is refused as ragged.
    """
    _require_lambda(method, ewma_lambda)
    window = _covered(history, None)
    risky = history.risky
    _enough(
        len(window.months),
        len(risky),
        allow_fewer=None,
        unit="month" if history.frequency is Frequency.MONTHLY else "session",
    )
    matrix, found = _monthly_decimal(
        _decimal_rows(history, risky, window.months), method, ewma_lambda
    )
    return _covariance_result(
        history,
        method,
        window,
        matrix,
        parameters=(
            ("frequency", str(history.frequency)),
            ("annualization", "none"),
            *found,
            ("arithmetic", "decimal"),
        ),
        periods_per_year=1,
    )


def _covariance_result(
    history: History,
    method: CovarianceMethod,
    window: _Window,
    period: _cov.Matrix,
    *,
    parameters: tuple[tuple[str, str], ...],
    periods_per_year: int,
) -> CovarianceEstimate:
    """*period*, over the assets with variance, x *periods_per_year*, over every asset."""
    # Computed in Decimal (ADR 0067 §3), the upper triangle mirrored, so the
    # matrix is exactly symmetric and the same bytes on every CPU.
    where = {a: i for i, a in enumerate(history.risky)}
    with localcontext(PORTABLE_CONTEXT):
        rows = tuple(
            tuple(
                period[where[a]][where[b]] * periods_per_year
                if a in where and b in where
                else Decimal(0)
                for b in history.assets
            )
            for a in history.assets
        )
    estimate = CovarianceEstimate(
        assets=history.assets,
        matrix=rows,
        provenance=Provenance(
            source=history.source,
            method=str(method),
            parameters=parameters,
            months=window.months,
            input_hash=history.digest(),
        ),
        coverage=window.coverage,
        short=window.short,
    )
    estimate.array()  # Refused here if it is not positive semi-definite.
    return estimate


def estimate_covariance(
    history: History,
    method: CovarianceMethod,
    *,
    ragged: Ragged | None = None,
    ewma_lambda: Decimal | None = None,
    allow_fewer_observations: bool = False,
) -> CovarianceEstimate:
    """The annualized covariance of *history*'s assets, by *method*. ADR 0061 §3."""
    _require_lambda(method, ewma_lambda)
    if ragged is Ragged.PAIRWISE and method is not CovarianceMethod.SAMPLE:
        raise _refuse(
            f"a pairwise history has no {method} estimate: shrinkage and decay need one "
            "window for every asset",
            remedy="Use `common` with this method, or the sample covariance pairwise.",
        )
    window = _window(history, ragged)
    risky = history.risky
    observations = (
        min(history.observations(a) for a in risky)
        if window.ragged is Ragged.PAIRWISE
        else len(window.months)
    )
    _enough(observations, len(risky), allow_fewer=allow_fewer_observations)

    parameters: list[tuple[str, str]] = [
        ("frequency", "monthly"),
        ("annualization", str(PERIODS_PER_YEAR)),
        ("ragged", str(window.ragged) if window.short else "none"),
        ("fewer_observations_than_assets", str(observations < len(risky)).lower()),
    ]
    if window.ragged is Ragged.PAIRWISE:
        monthly = _pairwise_decimal(history, risky)
    else:
        monthly, found = _monthly_decimal(
            _decimal_rows(history, risky, window.months), method, ewma_lambda
        )
        parameters.extend(found)
    parameters.append(("arithmetic", "decimal"))

    return _covariance_result(
        history,
        method,
        window,
        monthly,
        parameters=tuple(parameters),
        periods_per_year=PERIODS_PER_YEAR,
    )


# ── expected returns ─────────────────────────────────────────────────────────


def _riskless_rate(history: History, rate: Decimal | None, *, what: str) -> None:
    if history.riskless and rate is None:
        named = ", ".join(sorted(history.riskless))
        raise _refuse(
            f"{named} {'is' if len(history.riskless) == 1 else 'are'} riskless, and {what} "
            "needs its return stated",
            remedy=(
                "Cash's price never moves, so its return is its interest, which no price "
                "history holds. State the yearly rate it earns."
            ),
        )


def expected_returns(
    history: History,
    method: ReturnsMethod,
    *,
    ragged: Ragged | None = None,
    riskless_return: Decimal | None = None,
    covariance: CovarianceEstimate | None = None,
    weights: Mapping[str, Decimal] | None = None,
    risk_aversion: Decimal | None = None,
    supplied: Mapping[str, Decimal] | None = None,
    supplied_source: str | None = None,
) -> ExpectedReturns:
    """Annualized expected returns of *history*'s assets, by *method*, which has no default.

    * ``historical``: x12 the arithmetic mean of the months the covariance
      would read, under the same ragged policy; *riskless_return* for cash.
    * ``equilibrium``: pi = delta x Sigma x w, from *covariance* and the
      market or benchmark *weights*, with delta stated. Excess of the
      riskless rate, so cash's is exactly 0.
    * ``supplied``: one value per asset, with where they came from.
    """
    if method is ReturnsMethod.HISTORICAL:
        return _historical(history, ragged, riskless_return)
    if method is ReturnsMethod.EQUILIBRIUM:
        return _equilibrium(history, covariance, weights, risk_aversion)
    if method is ReturnsMethod.BLACK_LITTERMAN:
        raise _refuse(
            "Black-Litterman returns are estimated from views, not here",
            remedy="Estimate them with optimize.black_litterman.black_litterman.",
        )
    return _supplied(history, supplied, supplied_source)


def _historical(
    history: History, ragged: Ragged | None, riskless_return: Decimal | None
) -> ExpectedReturns:
    _riskless_rate(history, riskless_return, what="a historical mean")
    window = _window(history, ragged)
    values: list[Decimal] = []
    with localcontext(PORTABLE_CONTEXT):
        for asset in history.assets:
            if asset in history.riskless:
                assert riskless_return is not None
                values.append(riskless_return)
                continue
            held = history.returns[asset]
            months = sorted(held) if window.ragged is Ragged.PAIRWISE else window.months
            if len(months) < 1:
                raise _refuse(f"{asset} has no month in the window", remedy="A longer window.")
            mean = sum((held[m] for m in months), Decimal(0)) / len(months)
            values.append(mean * PERIODS_PER_YEAR)
    parameters = [
        ("frequency", "monthly"),
        ("annualization", str(PERIODS_PER_YEAR)),
        ("mean", "arithmetic"),
        ("ragged", str(window.ragged) if window.short else "none"),
    ]
    if history.riskless:
        parameters.append(("riskless_return", str(riskless_return)))
    return ExpectedReturns(
        assets=history.assets,
        values=tuple(values),
        provenance=Provenance(
            source=history.source,
            method=str(ReturnsMethod.HISTORICAL),
            parameters=tuple(parameters),
            months=window.months,
            input_hash=history.digest(),
        ),
    )


def _equilibrium(
    history: History,
    covariance: CovarianceEstimate | None,
    weights: Mapping[str, Decimal] | None,
    risk_aversion: Decimal | None,
) -> ExpectedReturns:
    if covariance is None or weights is None or risk_aversion is None:
        raise _refuse(
            "an equilibrium return needs a covariance, the weights and a risk aversion",
            remedy=(
                "pi = delta x Sigma x w: estimate Sigma, give the market or benchmark "
                "weights, and state delta. delta has no default."
            ),
        )
    if covariance.assets != history.assets:
        raise _refuse(
            "the covariance is of other assets than the history's",
            remedy="Estimate the covariance from the same history.",
        )
    if risk_aversion <= 0:
        raise _refuse(
            f"a risk aversion of {risk_aversion} is not positive",
            remedy="delta is the market's price of variance: a positive number.",
        )
    if set(weights) != set(history.assets):
        missing = sorted(set(history.assets) - set(weights))
        extra = sorted(set(weights) - set(history.assets))
        raise _refuse(
            "the weights are not one per asset",
            remedy="Give a weight for every asset of the history, and for no other.",
            missing=missing,
            extra=extra,
        )
    with localcontext(PORTABLE_CONTEXT):
        total = sum(weights.values(), Decimal(0))
        if abs(total - 1) > _WEIGHT_SUM_TOLERANCE:
            raise _refuse(
                f"the weights sum to {total}, not 1",
                remedy="Market or benchmark weights are shares of a whole.",
                total=str(total),
            )
        w = [weights[a] for a in history.assets]
        values = tuple(
            risk_aversion * sum((c * wj for c, wj in zip(row, w, strict=True)), Decimal(0))
            for row in covariance.matrix
        )
    weights_text = ",".join(f"{a}:{weights[a]}" for a in history.assets)
    digest = hashlib.sha256(
        f"{covariance.provenance.input_hash}\n{covariance.provenance.method}\n"
        f"{covariance.provenance.parameters}\n{weights_text}\n{risk_aversion}".encode()
    ).hexdigest()
    return ExpectedReturns(
        assets=history.assets,
        values=values,
        provenance=Provenance(
            source=history.source,
            method=str(ReturnsMethod.EQUILIBRIUM),
            parameters=(
                ("risk_aversion", str(risk_aversion)),
                ("covariance", covariance.provenance.method),
                ("covariance_input_hash", covariance.provenance.input_hash),
                ("excess_of", "the riskless rate"),
            ),
            months=covariance.provenance.months,
            input_hash=digest,
        ),
    )


def _supplied(
    history: History, supplied: Mapping[str, Decimal] | None, source: str | None
) -> ExpectedReturns:
    if supplied is None or not source:
        raise _refuse(
            "supplied returns are given with where they came from",
            remedy="One yearly return per asset, and the file or source they were read from.",
        )
    if set(supplied) != set(history.assets):
        raise _refuse(
            "the supplied returns are not one per asset",
            remedy="Give a return for every asset of the book, and for no other.",
            missing=sorted(set(history.assets) - set(supplied)),
            extra=sorted(set(supplied) - set(history.assets)),
        )
    text = "\n".join(f"{a}:{supplied[a]}" for a in history.assets)
    return ExpectedReturns(
        assets=history.assets,
        values=tuple(supplied[a] for a in history.assets),
        provenance=Provenance(
            source=source,
            method=str(ReturnsMethod.SUPPLIED),
            parameters=(),
            months=(),
            input_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        ),
    )


# ── scenarios ────────────────────────────────────────────────────────────────


def _count_and_seed(count: int | None, seed: int | None) -> tuple[int, int]:
    if count is None or count < 1:
        raise _refuse(
            "a drawn scenario set states how many scenarios",
            remedy="Give a count of one or more.",
        )
    if seed is None or seed < 0:
        raise _refuse(
            "a drawn scenario set states its seed",
            remedy="Give a seed, a whole number of zero or more: one seed, the same draws.",
        )
    return count, seed


def bootstrap_rows(periods: int, count: int, block_length: int, seed: int) -> tuple[int, ...]:
    """The *count* periods, by position, a block bootstrap of *periods* draws from *seed*.

    Runs of *block_length* consecutive periods, each starting anywhere a
    whole run fits, the last cut short. `po`'s scenarios and `risky`'s are
    these rows.
    """
    if not 1 <= block_length <= periods:
        raise ValueError(f"a block of {block_length} from {periods} periods")
    rng = np.random.Generator(np.random.PCG64(seed))
    blocks = -(-count // block_length)
    starts = rng.integers(0, periods - block_length + 1, size=blocks).tolist()
    return tuple(s + k for s in starts for k in range(block_length))[:count]


def scenarios(
    history: History,
    method: ScenarioMethod,
    *,
    ragged: Ragged | None = None,
    riskless_return: Decimal | None = None,
    count: int | None = None,
    block_length: int | None = None,
    seed: int | None = None,
    expected: ExpectedReturns | None = None,
    covariance: CovarianceEstimate | None = None,
) -> Scenarios:
    """Monthly return scenarios for CVaR, by *method*. ADR 0061 §3.

    * ``historical``: the months themselves, under ``common`` if ragged.
    * ``block_bootstrap``: *count* months, drawn as runs of *block_length*
      consecutive months from a stated *seed*.
    * ``monte_carlo``: *count* draws from the normal distribution with the
      monthly mean and covariance (the annual ones / 12), from a stated *seed*.

    A riskless asset's monthly return is *riskless_return* / 12, every row.
    """
    numpy_version = ("numpy", _version("numpy"))
    if method is ScenarioMethod.MONTE_CARLO:
        if expected is None or covariance is None:
            raise _refuse(
                "Monte Carlo scenarios are drawn from an expected return and a covariance",
                remedy="Estimate both from the history first.",
            )
        if expected.assets != history.assets or covariance.assets != history.assets:
            raise _refuse(
                "the expected returns or the covariance are of other assets",
                remedy="Estimate both from the same history.",
            )
        draws, chosen = _count_and_seed(count, seed)
        mean = to_vector(expected.values, what="an expected return") / PERIODS_PER_YEAR
        cov = covariance.array() / PERIODS_PER_YEAR
        rng = np.random.Generator(np.random.PCG64(chosen))
        values = rng.multivariate_normal(mean, cov, size=draws, method="eigh")
        digest = hashlib.sha256(
            f"{expected.provenance.input_hash}\n{covariance.provenance.input_hash}".encode()
        ).hexdigest()
        return Scenarios(
            assets=history.assets,
            values=values,
            provenance=Provenance(
                source=history.source,
                method=str(method),
                parameters=(
                    ("count", str(draws)),
                    ("seed", str(chosen)),
                    ("generator", "PCG64"),
                    ("distribution", "multivariate normal"),
                    ("expected", expected.provenance.method),
                    ("covariance", covariance.provenance.method),
                    numpy_version,
                ),
                months=covariance.provenance.months,
                input_hash=digest,
            ),
        )

    if ragged is Ragged.PAIRWISE:
        raise _refuse(
            "a scenario is every asset in one month: a pairwise history has none",
            remedy="Use `common` for scenarios.",
        )
    _riskless_rate(history, riskless_return, what="a scenario")
    window = _window(history, ragged)
    risky = history.risky
    observed = _matrix(history, risky, window.months)
    columns = []
    for asset in history.assets:
        if asset in history.riskless:
            assert riskless_return is not None
            monthly = _float(riskless_return, what="the riskless return") / PERIODS_PER_YEAR
            columns.append(np.full(len(window.months), monthly))
        else:
            columns.append(observed[:, risky.index(asset)])
    base = np.column_stack(columns)
    parameters: list[tuple[str, str]] = [("frequency", "monthly")]
    if history.riskless:
        parameters.append(("riskless_return", str(riskless_return)))
    if method is ScenarioMethod.HISTORICAL:
        values = base
    else:
        draws, chosen = _count_and_seed(count, seed)
        n = base.shape[0]
        if block_length is None or not 1 <= block_length <= n:
            raise _refuse(
                f"a block length of {block_length} is not between 1 and the {n} months",
                remedy="State the block length: consecutive months drawn together.",
            )
        rows = bootstrap_rows(n, draws, block_length, chosen)
        values = base[list(rows)]
        parameters += [
            ("count", str(draws)),
            ("block_length", str(block_length)),
            ("seed", str(chosen)),
            ("generator", "PCG64"),
        ]
    parameters.append(numpy_version)
    return Scenarios(
        assets=history.assets,
        values=values,
        provenance=Provenance(
            source=history.source,
            method=str(method),
            parameters=tuple(parameters),
            months=window.months,
            input_hash=history.digest(),
        ),
    )
