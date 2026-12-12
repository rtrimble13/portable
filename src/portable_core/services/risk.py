"""Risk figures: the three-year standard deviation and drawdown. ADR 0051.

Every figure is computed for the portfolio and its benchmark by one function,
over one series of dates (``PORT-GIPS-F03``):

* **The monthly series** is `pert twr` over each calendar month, a window of
  one walk (ADR 0045 §1). Computed, never stored (ADR 0051, answer 1). A
  month counts toward a figure only if it is whole, measured, and in an
  unbroken run (§1).
* **The three-year standard deviation** is the sample deviation of 36
  consecutive counted months, x sqrt(12) (``PORT-GIPS-F01``), or null with why
  (``PORT-GIPS-F02``).
* **Maximum drawdown** is read at month ends by default, or at every
  valuation day (§5). Daily applies to drawdown only.

* **The Sharpe ratio** is sqrt(12) x the mean excess return over the sample
  deviation of the excess returns, over the same 36 months, against the
  risk-free index assigned (§3, §4). With none assigned, it is null.

Gross-of-fees by default (``PORT-GIPS-F04``).
"""

from __future__ import annotations

import decimal
import enum
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final

from portable_core.domain.dates import month_end
from portable_core.domain.enums import BenchmarkReturnType, FlowLevel
from portable_core.domain.models import Account, Benchmark
from portable_core.domain.periods import FiscalYearEnd, TrackRecord, shift_years
from portable_core.domain.returns import Basis, TimeWeightedReturn
from portable_core.errors import GipsRefusalError, PortableError, ValidationError
from portable_core.errors.kinds import (
    E_GIPS_RISK_PERIODICITY,
    E_RETURN_TOTAL_LOSS,
    E_RISK_BENCHMARK_DEFAULT,
    E_RISK_BETA_UNDEFINED,
    E_RISK_CALMAR_UNDEFINED,
    E_RISK_FREE_ASSIGNMENT,
    E_RISK_INFORMATION_RATIO_UNDEFINED,
    E_RISK_NO_DOWN_MONTHS,
    E_RISK_NO_RISK_FREE,
    E_RISK_NO_UP_MONTHS,
    E_RISK_SHARPE_UNDEFINED,
    E_RISK_SORTINO_UNDEFINED,
    E_RISK_TOO_FEW_MONTHS,
    E_RISK_TREYNOR_UNDEFINED,
)
from portable_core.persistence.repositories import Repositories
from portable_core.services import benchmarks, returns
from portable_core.services.benchmarks import BenchmarkReturn, LevelCache
from portable_core.services.periods import (
    INCEPTION,
    RESTART,
    TERMINATION,
    annualize,
    fiscal_year_end,
)
from portable_core.services.returns import RETURN_CONTEXT, Walk, track_records

__all__ = [
    "MONTHS",
    "Drawdown",
    "Month",
    "Periodicity",
    "Relative",
    "RiskFree",
    "RiskReport",
    "RiskRow",
    "Series",
    "Side",
    "active_returns",
    "annualized_deviation",
    "annualized_return",
    "annualized_sharpe",
    "assign_risk_free",
    "beta",
    "calmar",
    "capture",
    "downside_deviation",
    "information_ratio",
    "jensens_alpha",
    "m_squared",
    "max_drawdown",
    "risk_free_history",
    "risk_free_return",
    "risk_report",
    "sortino",
    "too_few_months",
    "tracking_error",
    "treynor",
]

#: The run a three-year figure is computed from (PORT-GIPS-F01).
MONTHS: Final = 36

_DAY: Final = timedelta(days=1)
_ONE: Final = Decimal(1)
_ZERO: Final = Decimal(0)
_TWELVE: Final = Decimal(12)


class Periodicity(enum.StrEnum):
    """How often a series is read: at month ends, or at every valuation day."""

    MONTHLY = "monthly"
    DAILY = "daily"


# ── a series, and the two figures over one ───────────────────────────────────


@dataclass(frozen=True, slots=True)
class Series:
    """Returns from the close of *after*, one per period, each ending on its date."""

    periodicity: Periodicity
    after: date
    points: tuple[tuple[date, Decimal], ...]

    @property
    def values(self) -> tuple[Decimal, ...]:
        return tuple(value for _, value in self.points)


def require_parity(portfolio: Series, benchmark: Series) -> None:
    """Refuse a portfolio and a benchmark series read at different dates. ``PORT-GIPS-F03``.

    A figure and its benchmark's must come from the same periodicity and the
    same periods. A mismatch is a mistake in the caller, so it raises rather
    than returning a figure that would be prohibited.
    """
    if portfolio.periodicity is not benchmark.periodicity or (
        portfolio.after,
        [on for on, _ in portfolio.points],
    ) != (benchmark.after, [on for on, _ in benchmark.points]):
        raise GipsRefusalError(
            f"a {portfolio.periodicity} portfolio series of {len(portfolio.points)} "
            f"period(s) set beside a {benchmark.periodicity} benchmark series of "
            f"{len(benchmark.points)}",
            requirement="PORT-GIPS-F03",
            code=E_GIPS_RISK_PERIODICITY,
            remedy=(
                "A risk figure and its benchmark's are computed from the same "
                "periodicity over the same periods, or not at all."
            ),
        )


def annualized_deviation(values: Sequence[Decimal]) -> Decimal:
    """The sample standard deviation of monthly *values*, x sqrt(12). ``PORT-GIPS-F01``.

    Divided by n - 1 (ADR 0051, answer 2). Computed in
    :data:`RETURN_CONTEXT`: ``Decimal.sqrt`` is correctly rounded, so the
    bytes are defined.
    """
    if len(values) < 2:
        raise ValueError("a sample deviation needs two values or more")
    with decimal.localcontext(RETURN_CONTEXT):
        count = Decimal(len(values))
        mean = sum(values, _ZERO) / count
        variance = sum(((value - mean) ** 2 for value in values), _ZERO) / (count - 1)
        deviation = variance.sqrt() * _TWELVE.sqrt()
    # Exactly zero, as Cash (0%) gives, is written 0, not 0E-33.
    return deviation if deviation else _ZERO


@dataclass(frozen=True, slots=True)
class Drawdown:
    """The largest fall from a running peak to a later trough, and when it recovered."""

    #: Zero or below: the trough over the peak, less one.
    depth: Decimal
    #: None when there was no fall at all.
    peak: date | None
    trough: date | None
    #: The first close back at the peak. None when not recovered.
    recovery: date | None
    periodicity: Periodicity
    #: The periods it was read over.
    points: int


def max_drawdown(series: Series) -> Drawdown:
    """The maximum drawdown of *series*'s cumulative return index. ADR 0051 §5.

    The index starts at 1 at the close of ``series.after``, which is a peak
    like any other. The deepest fall wins; of equal falls, the first.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        wealth = _ONE
        peak_value, peak_on = _ONE, series.after
        worst = _ZERO
        worst_peak: date | None = None
        worst_trough: date | None = None
        for on, value in series.points:
            wealth *= _ONE + value
            if wealth >= peak_value:
                peak_value, peak_on = wealth, on
                continue
            fall = wealth / peak_value - _ONE
            if fall < worst:
                worst, worst_peak, worst_trough = fall, peak_on, on
        recovery: date | None = None
        if worst_trough is not None:
            assert worst_peak is not None
            wealth, height = _ONE, None
            for on, value in series.points:
                wealth *= _ONE + value
                if on == worst_peak:
                    height = wealth
                if on > worst_trough and wealth >= (height if height is not None else _ONE):
                    recovery = on
                    break
    return Drawdown(
        worst, worst_peak, worst_trough, recovery, series.periodicity, len(series.points)
    )


def annualized_sharpe(excess: Sequence[Decimal]) -> Decimal:
    """sqrt(12) x the mean of monthly *excess* returns over their sample deviation. ADR 0051 §4.

    The deviation of the excess returns, as Sharpe defined the ex-post ratio
    (1994), not of the portfolio's own (answer 1 to the open questions).

    Raises:
        ValidationError: the excess returns do not vary, so no ratio is defined.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        count = Decimal(len(excess))
        mean = sum(excess, _ZERO) / count
        variance = sum(((value - mean) ** 2 for value in excess), _ZERO) / (count - 1)
        if not variance:
            raise ValidationError(
                "the excess returns are the same every month, so no Sharpe ratio is defined",
                code=E_RISK_SHARPE_UNDEFINED,
                remedy="A ratio over a deviation of zero would be infinite, or 0/0.",
            )
        return _TWELVE.sqrt() * mean / variance.sqrt()


# ── relative to the benchmark (ADR 0054) ─────────────────────────────────────


def active_returns(portfolio: Series, benchmark: Series) -> tuple[Decimal, ...]:
    """Each period's portfolio return less the benchmark's, arithmetic. ADR 0054 §1.

    ADR 0050's active return, period by period. The two series must be read
    at the same dates (``PORT-GIPS-F03``).
    """
    require_parity(portfolio, benchmark)
    with decimal.localcontext(RETURN_CONTEXT):
        return tuple(
            mine - theirs
            for mine, theirs in zip(portfolio.values, benchmark.values, strict=True)
        )


def tracking_error(portfolio: Series, benchmark: Series) -> Decimal:
    """The sample deviation of the monthly active returns, x sqrt(12). ADR 0054 §2.

    Through :func:`annualized_deviation`, the standard deviation's own
    function, so the method is the same by construction (``PORT-GIPS-F03``).
    """
    return annualized_deviation(active_returns(portfolio, benchmark))


def information_ratio(portfolio: Series, benchmark: Series) -> tuple[Decimal, Decimal]:
    """The annualized active return, and it over the tracking error. ADR 0054 §3.

    The numerator is ADR 0050's: each side's return over the series linked,
    annualized by anniversary, and the difference of the two rates.

    Raises:
        GipsRefusalError: the series is under a year (``PORT-GIPS-B07``).
        ValidationError: the tracking error is zero, so no ratio is defined.
    """
    error = tracking_error(portfolio, benchmark)
    through = portfolio.points[-1][0]
    with decimal.localcontext(RETURN_CONTEXT):
        mine = annualize(_linked(portfolio.values), after=portfolio.after, through=through)
        theirs = annualize(_linked(benchmark.values), after=benchmark.after, through=through)
        active = mine - theirs
        if not error:
            raise ValidationError(
                "the active return is the same every month, so the tracking error is "
                "zero and no information ratio is defined",
                code=E_RISK_INFORMATION_RATIO_UNDEFINED,
                remedy="A ratio over a deviation of zero would be infinite, or 0/0.",
            )
        return active, active / error


def capture(portfolio: Series, benchmark: Series, *, up: bool) -> tuple[Decimal, int]:
    """Up or down capture, and the number of months it is over. ADR 0054 §4.

    Morningstar's definition: over the months the benchmark rose (or fell),
    each side's geometric mean monthly return annualized,
    ``(product of (1 + r))^(12/n) - 1``, and the portfolio's over the
    benchmark's. A month the benchmark was exactly flat is in neither set.

    Raises:
        ValidationError: the benchmark had no month of the kind, or a side
            lost everything over them.
    """
    require_parity(portfolio, benchmark)
    pairs = [
        (mine, theirs)
        for mine, theirs in zip(portfolio.values, benchmark.values, strict=True)
        if (theirs > 0 if up else theirs < 0)
    ]
    if not pairs:
        kind = "rose" if up else "fell"
        raise ValidationError(
            f"the benchmark {kind} in none of the {len(benchmark.points)} months, so "
            f"{'up' if up else 'down'} capture has nothing to measure",
            code=E_RISK_NO_UP_MONTHS if up else E_RISK_NO_DOWN_MONTHS,
            remedy="A capture ratio over no months is undefined, not 0.",
            months=len(benchmark.points),
        )
    with decimal.localcontext(RETURN_CONTEXT):
        mine = _annualized_mean([value for value, _ in pairs])
        theirs = _annualized_mean([value for _, value in pairs])
        return mine / theirs, len(pairs)


# ── risk-adjusted figures (ADR 0065) ─────────────────────────────────────────


def _mean(values: Sequence[Decimal]) -> Decimal:
    with decimal.localcontext(RETURN_CONTEXT):
        return sum(values, _ZERO) / Decimal(len(values))


def beta(portfolio_excess: Sequence[Decimal], benchmark_excess: Sequence[Decimal]) -> Decimal:
    """The least-squares slope of the portfolio's monthly excess returns on the benchmark's.

    ADR 0065 §2: the CAPM regression, each side less the same month's
    risk-free return, over the row's 36 months, so both sides share one
    periodicity and one method (``PORT-GIPS-F03``). The benchmark's beta on
    itself is exactly 1.

    Raises:
        ValidationError: the benchmark's excess returns do not vary.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        mine, theirs = _mean(portfolio_excess), _mean(benchmark_excess)
        spread = sum(((b - theirs) ** 2 for b in benchmark_excess), _ZERO)
        if not spread:
            raise ValidationError(
                "the benchmark's excess return is the same every month, so no beta is defined",
                code=E_RISK_BETA_UNDEFINED,
                remedy="A slope over a regressor that does not vary is 0/0.",
            )
        moved = sum(
            (
                (p - mine) * (b - theirs)
                for p, b in zip(portfolio_excess, benchmark_excess, strict=True)
            ),
            _ZERO,
        )
        return moved / spread


def jensens_alpha(
    portfolio_excess: Sequence[Decimal], benchmark_excess: Sequence[Decimal], slope: Decimal
) -> Decimal:
    """The regression's intercept, annualized x 12: arithmetic, as the Sharpe ratio's mean is.

    ADR 0065 §2. ``12 x (mean portfolio excess - beta x mean benchmark excess)``.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        return _TWELVE * (_mean(portfolio_excess) - slope * _mean(benchmark_excess))


def treynor(excess: Sequence[Decimal], slope: Decimal) -> Decimal:
    """The mean monthly excess return x 12, over beta. ADR 0065 §3.

    Raises:
        ValidationError: beta is zero or below. A negative beta turns the
            ratio's ranking upside down, so it is refused, not shown.
    """
    if slope <= 0:
        raise ValidationError(
            f"beta is {slope}, and a Treynor ratio over a beta of zero or below ranks nothing",
            code=E_RISK_TREYNOR_UNDEFINED,
            remedy=(
                "Treynor's ratio is reward per unit of market risk; with no market risk, "
                "or the opposite of it, there is no such unit."
            ),
            beta=str(slope),
        )
    with decimal.localcontext(RETURN_CONTEXT):
        return _TWELVE * _mean(excess) / slope


def m_squared(
    portfolio_excess: Sequence[Decimal],
    benchmark_excess: Sequence[Decimal],
    rates: Sequence[Decimal],
) -> tuple[Decimal, Decimal]:
    """Modigliani's M², and the benchmark's own figure by the same formula. ADR 0065 §4.

    The portfolio's return levered or delevered to the benchmark's risk:
    the mean risk-free return x 12, plus the portfolio's Sharpe ratio times
    the benchmark's risk. The risk is the deviation the Sharpe ratio divides
    by, the sample deviation of the excess returns x sqrt(12), so the
    benchmark's own M² is its mean monthly return x 12 and the difference of
    the two is ``(Sharpe - benchmark Sharpe) x benchmark risk``. Arithmetic
    and annualized, like the Sharpe ratio's mean; not a compounded return.

    Raises:
        ValidationError: the portfolio's Sharpe ratio is undefined.
    """
    ratio = annualized_sharpe(portfolio_excess)
    risk = annualized_deviation(benchmark_excess)
    with decimal.localcontext(RETURN_CONTEXT):
        riskless = _TWELVE * _mean(rates)
        return riskless + ratio * risk, riskless + _TWELVE * _mean(benchmark_excess)


def downside_deviation(excess: Sequence[Decimal]) -> Decimal:
    """Each month's shortfall below the risk-free return, as a deviation. ADR 0065 §5.

    ``sqrt(sum of min(e, 0)^2 / n) x sqrt(12)``, over every month of the
    row, n of them, as Sortino and Price define the target semideviation:
    a month at or above the rate counts as no shortfall, not as a missing
    month.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        shortfall = sum((min(value, _ZERO) ** 2 for value in excess), _ZERO)
        deviation = (shortfall / Decimal(len(excess))).sqrt() * _TWELVE.sqrt()
    return deviation if deviation else _ZERO


def sortino(excess: Sequence[Decimal]) -> tuple[Decimal, Decimal]:
    """The downside deviation, and the mean excess return x 12 over it. ADR 0065 §5.

    The numerator is the Sharpe ratio's, so the two differ only in what
    counts as risk.

    Raises:
        ValidationError: no month fell below the risk-free return.
    """
    deviation = downside_deviation(excess)
    if not deviation:
        raise ValidationError(
            f"no month of the {len(excess)} fell below the risk-free return, so the "
            "downside deviation is zero and no Sortino ratio is defined",
            code=E_RISK_SORTINO_UNDEFINED,
            remedy="A ratio over a deviation of zero would be infinite.",
            months=len(excess),
        )
    with decimal.localcontext(RETURN_CONTEXT):
        return deviation, _TWELVE * _mean(excess) / deviation


def annualized_return(series: Series) -> Decimal:
    """The series' returns linked, annualized by anniversary (``PORT-GIPS-B07``)."""
    with decimal.localcontext(RETURN_CONTEXT):
        return annualize(
            _linked(series.values), after=series.after, through=series.points[-1][0]
        )


def calmar(rate: Decimal, drawdown: Drawdown) -> Decimal:
    """The annualized return over the maximum drawdown's size. ADR 0065 §6.

    Over the same months as the drawdown, at its periodicity.

    Raises:
        ValidationError: there was no fall from a peak.
    """
    if not drawdown.depth:
        raise ValidationError(
            f"the cumulative return never fell from a peak over the {drawdown.points} "
            f"{drawdown.periodicity} periods, so no Calmar ratio is defined",
            code=E_RISK_CALMAR_UNDEFINED,
            remedy="A ratio over a drawdown of zero would be infinite.",
        )
    with decimal.localcontext(RETURN_CONTEXT):
        return rate / -drawdown.depth


def _linked(values: Sequence[Decimal]) -> Decimal:
    """Through :func:`returns.link`, the one linker and its ``PORT-GIPS-J04`` guard."""
    return returns.link(values)


def _annualized_mean(values: Sequence[Decimal]) -> Decimal:
    """``exp(ln(product of (1 + r)) x 12 / n) - 1``, through correctly rounded ln and exp."""
    with decimal.localcontext(RETURN_CONTEXT):
        growth = _ONE + _linked(values)
        if growth <= 0:
            raise ValidationError(
                f"a return of {growth - _ONE} over {len(values)} month(s) is a loss of "
                "everything, and has no geometric mean",
                code=E_RETURN_TOTAL_LOSS,
                remedy="Nothing is clamped or estimated.",
            )
        return (growth.ln() * _TWELVE / Decimal(len(values))).exp() - _ONE


# ── the risk-free rate ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RiskFree:
    """The portfolio's risk-free rate from one date, until the next assignment."""

    effective_from: date
    series: Benchmark
    reason: str


def risk_free_history(repos: Repositories) -> list[RiskFree]:
    """Every risk-free assignment, in date order. ADR 0051 §3."""
    return [
        RiskFree(effective_from, series, reason)
        for effective_from, series, reason in repos.benchmarks.risk_free_assignments()
    ]


def assign_risk_free(
    repos: Repositories, name: str, *, effective_from: date, reason: str
) -> RiskFree:
    """Make the imported series *name* the risk-free rate from *effective_from*. ADR 0051 §3.

    Raises:
        ValidationError: the portfolio holds no series *name*; it is price-only,
            when a T-bill fund's distributions are nearly the whole of its
            return; it has no level before *effective_from*; the reason is
            empty; or another rate takes effect that day.
    """
    series = repos.benchmarks.by_name(name)

    def refuse(message: str, remedy: str) -> ValidationError:
        return ValidationError(message, code=E_RISK_FREE_ASSIGNMENT, remedy=remedy, series=name)

    if series is None:
        raise refuse(
            f"the portfolio holds no series {name!r}",
            "Build the rate's index with `bmk` and copy it in with `pt benchmark import`.",
        )
    if series.return_type is BenchmarkReturnType.PRICE_ONLY:
        raise refuse(
            f"{name} is a price-only series",
            "A T-bill fund's return is nearly all distributions. The rate is its total "
            "return, every distribution reinvested.",
        )
    if not reason.strip():
        raise refuse(
            "a risk-free rate needs a reason",
            "It is disclosed beside every Sharpe ratio (PORT-GIPS-F05). Give --reason.",
        )
    levels = sorted(repos.benchmarks.levels(series.benchmark_id))
    if not levels or levels[0] >= effective_from:
        raise refuse(
            f"{name} has no level before {effective_from.isoformat()}, so it has no "
            "return over the first day it would cover",
            f"Its levels begin on {levels[0].isoformat()}: assign it from a later day."
            if levels
            else "Import its levels first: `pt benchmark import FILE.bmk`.",
        )
    if any(rf.effective_from == effective_from for rf in risk_free_history(repos)):
        raise refuse(
            f"a risk-free rate is already assigned from {effective_from.isoformat()}",
            "One date takes one rate.",
        )
    repos.benchmarks.assign_risk_free(series.benchmark_id, effective_from, reason=reason)
    return RiskFree(effective_from, series, reason)


def risk_free_return(
    repos: Repositories,
    *,
    after: date,
    through: date,
    history: Sequence[RiskFree],
    cache: LevelCache | None = None,
) -> BenchmarkReturn:
    """The rate's return from the close of *after* to the close of *through*.

    Read and linked as a benchmark is (ADR 0050, phase 3, decisions 3 and 4).
    Days before the first assignment have no rate, and the window has none:
    there is no default (ADR 0051 §3).
    """
    if not history or after + _DAY < history[0].effective_from:
        refusal = ValidationError(
            (
                "no risk-free rate is assigned"
                if not history
                else f"no risk-free rate is assigned before "
                f"{history[0].effective_from.isoformat()}"
            )
            + f", and the period runs from {(after + _DAY).isoformat()}",
            code=E_RISK_NO_RISK_FREE,
            remedy=(
                "A Sharpe ratio is never computed over an assumed 0%. Build a T-bill "
                "index with `bmk`, `pt benchmark import` it, and `pt risk-free assign` it."
            ),
        )
        return BenchmarkReturn(after, through, None, (), refusal)
    assignments = [
        benchmarks.Assignment(rf.effective_from, rf.series, rf.reason) for rf in history
    ]
    return benchmarks.window_return(
        repos, after=after, through=through, assignments=assignments, cache=cache
    )


# ── the months ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Month:
    """One calendar month of the walk: its return, or why it has none."""

    first: date
    last: date
    #: The track record it measures, by index; None when it holds none.
    record: int | None
    result: TimeWeightedReturn | None
    refusal: PortableError | None
    #: As `pert periods` marks a row (ADR 0045): inception, restart, termination.
    partial: tuple[str, ...]
    benchmark: BenchmarkReturn | None

    @property
    def counts(self) -> bool:
        """Whether it is one of a three-year figure's 36. ADR 0051 §1."""
        return self.result is not None and not self.partial

    @property
    def why_not(self) -> str:
        """Why it does not count, in a clause."""
        if self.record is None:
            return "nothing was held"
        if self.refusal is not None:
            return self.refusal.message
        if self.partial:
            return "it is partial: the track record " + " and ".join(
                _PARTIAL[reason] for reason in self.partial
            )
        return "it counts"


_PARTIAL: Final = {
    INCEPTION: "began inside it",
    RESTART: "began again inside it",
    TERMINATION: "ended inside it",
}


def _months(
    walked: Walk,
    records: Sequence[TrackRecord],
    *,
    estimate: Decimal | None,
    assignments: Sequence[benchmarks.Assignment],
    cache: LevelCache,
) -> Iterator[Month]:
    """Every calendar month from the walk's first day to its last, which is a month end."""
    first = (walked.anchor + _DAY).replace(day=1)
    while first <= walked.through:
        last = month_end(first)
        yield _month(walked, records, first, last, estimate, assignments, cache)
        first = last + _DAY


def _month(
    walked: Walk,
    records: Sequence[TrackRecord],
    first: date,
    last: date,
    estimate: Decimal | None,
    assignments: Sequence[benchmarks.Assignment],
    cache: LevelCache,
) -> Month:
    overlapping = [
        index
        for index, record in enumerate(records)
        if record.inception <= last
        and (record.termination is None or record.termination >= first)
    ]
    if not overlapping:
        return Month(first, last, None, None, None, (), None)
    # Measured over the latest record it holds. Two records are never linked
    # (ADR 0045 §4), so a month holding a restart is partial either way.
    index = overlapping[-1]
    record = records[index]
    start = max(first, record.inception)
    end = min(last, record.termination) if record.termination is not None else last
    partial: list[str] = []
    if start > first or len(overlapping) > 1:
        partial.append(RESTART if index > 0 else INCEPTION)
    if end < last:
        partial.append(TERMINATION)
    try:
        result = returns.window(walked, start=start, end=end, estimate=estimate)
    except PortableError as refusal:
        return Month(first, last, index, None, refusal, tuple(partial), None)
    beside = benchmarks.beside(walked.repos, result, assignments=assignments, cache=cache)
    return Month(first, last, index, result, None, tuple(partial), beside)


# ── a row ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Side:
    """The portfolio's figures, or the benchmark's, over one row."""

    deviation: Decimal | None
    deviation_refusal: PortableError | None
    drawdown: Drawdown | None
    drawdown_refusal: PortableError | None
    sharpe: Decimal | None = None
    sharpe_refusal: PortableError | None = None
    #: The shortfall below the risk-free return, as a deviation (ADR 0065 §5).
    downside_deviation: Decimal | None = None
    downside_deviation_refusal: PortableError | None = None
    sortino: Decimal | None = None
    sortino_refusal: PortableError | None = None
    #: The row's return annualized: the Calmar ratio's numerator (ADR 0065 §6).
    annualized_return: Decimal | None = None
    calmar: Decimal | None = None
    calmar_refusal: PortableError | None = None

    @classmethod
    def refused(cls, why: PortableError | None) -> Side:
        return cls(
            None, why, None, why, None, why,
            downside_deviation_refusal=why, sortino_refusal=why, calmar_refusal=why,
        )  # fmt: skip


@dataclass(frozen=True, slots=True)
class Relative:
    """The portfolio against its benchmark over one row's months. ADR 0054.

    Each figure is a value or its reason, never both and never neither.
    """

    tracking_error: Decimal | None
    tracking_error_refusal: PortableError | None
    #: The information ratio's numerator: the difference of the annualized rates.
    active_annualized: Decimal | None
    information_ratio: Decimal | None
    information_ratio_refusal: PortableError | None
    up_capture: Decimal | None
    up_capture_refusal: PortableError | None
    down_capture: Decimal | None
    down_capture_refusal: PortableError | None
    #: How the months split by the benchmark's sign; None when not counted.
    up_months: int | None
    down_months: int | None
    flat_months: int | None
    #: The CAPM figures, over excess returns (ADR 0065 §2 to §4).
    beta: Decimal | None = None
    beta_refusal: PortableError | None = None
    jensens_alpha: Decimal | None = None
    jensens_alpha_refusal: PortableError | None = None
    treynor: Decimal | None = None
    treynor_refusal: PortableError | None = None
    m_squared: Decimal | None = None
    m_squared_refusal: PortableError | None = None
    #: The benchmark's own M², its mean monthly return x 12, beside the portfolio's.
    benchmark_m_squared: Decimal | None = None

    @classmethod
    def refused(cls, why: PortableError | None) -> Relative:
        return cls(
            None, why, None, None, why, None, why, None, why, None, None, None,
            beta_refusal=why, jensens_alpha_refusal=why, treynor_refusal=why,
            m_squared_refusal=why,
        )  # fmt: skip


@dataclass(frozen=True, slots=True)
class RiskRow:
    """The figures as of one month end, over the 36 months to it."""

    label: str
    as_of: date
    is_annual: bool
    #: The first day of the 36 months, whether or not they all counted.
    first: date
    #: The run of counted months ending at *as_of*, up to 36.
    months_counted: int
    #: Every figure over a carried price is marked (ADR 0044 §3).
    is_estimated: bool
    portfolio: Side
    benchmark: Side
    #: PORT-GIPS-F02's disclosure, when it applies.
    disclosure: str | None
    #: The portfolio against the benchmark (ADR 0054).
    relative: Relative


@dataclass(frozen=True, slots=True)
class SinceInception:
    """Drawdown over the current track record, to the latest month end."""

    first: date
    last: date
    is_estimated: bool
    portfolio: Drawdown | None
    portfolio_refusal: PortableError | None
    benchmark: Drawdown | None
    benchmark_refusal: PortableError | None


@dataclass(frozen=True, slots=True)
class RiskReport:
    level: FlowLevel
    account: str | None
    #: The latest month end on or before --as-of.
    through: date
    basis: Basis
    drawdown_periodicity: Periodicity
    fiscal_year_end: FiscalYearEnd
    months: tuple[Month, ...]
    rows: tuple[RiskRow, ...]
    since_inception: SinceInception | None
    #: What must be said about the benchmarks the figures used (ADR 0050).
    benchmark_disclosures: tuple[str, ...]
    #: Each risk-free rate a Sharpe ratio was computed over (PORT-GIPS-F05).
    risk_free: tuple[RiskFree, ...] = ()
    #: Each of them named in full, as the report must name it.
    risk_free_disclosures: tuple[str, ...] = ()


def risk_report(
    repos: Repositories,
    *,
    as_of: date,
    account: Account | None = None,
    staleness_days: int,
    basis: Basis = Basis.GROSS_OF_FEES,
    drawdown: Periodicity = Periodicity.MONTHLY,
    estimate: Decimal | None = None,
) -> RiskReport:
    """The risk figures as of each fiscal year end, and the latest month end. ADR 0051.

    Raises:
        ValidationError: no month end on or before *as_of* holds anything, or
            the fiscal year end is not a month end (ADR 0045 §2).
    """
    fiscal = fiscal_year_end(repos)
    through = as_of if month_end(as_of) == as_of else as_of.replace(day=1) - _DAY
    try:
        walked = returns.walk(
            repos, through=through, account=account, staleness_days=staleness_days
        )
    except ValueError:
        # The last month end before --as-of is before anything was held.
        raise too_few_months(
            f"nothing was held at the close of {through.isoformat()}, the last month "
            f"end on or before {as_of.isoformat()}",
            as_of=as_of.isoformat(),
            counted=0,
        ) from None
    records = track_records(walked)
    assignments = benchmarks.history(repos)
    cache: LevelCache = {}
    months = tuple(
        _months(walked, records, estimate=estimate, assignments=assignments, cache=cache)
    )
    risk_free = risk_free_history(repos)
    context = _Context(
        walked,
        records,
        months,
        basis,
        drawdown,
        estimate,
        assignments,
        cache,
        fiscal,
        risk_free,
    )
    rows = tuple(
        context.row(label, end, annual) for label, end, annual in _ends(fiscal, months)
    )
    since = context.since_inception()
    shown = [
        month.benchmark
        for month in months
        if month.benchmark is not None and month.result is not None
    ]
    measured = [month.result for month in months if month.result is not None]
    earliest = min((row.first for row in rows), default=through)
    # The rates in force over any row, each until the next takes over.
    in_force = tuple(
        rf
        for index, rf in enumerate(risk_free)
        if rf.effective_from <= through
        and (index + 1 == len(risk_free) or risk_free[index + 1].effective_from > earliest)
    )
    return RiskReport(
        level=walked.level,
        account=account.name if account is not None else None,
        through=through,
        basis=basis,
        drawdown_periodicity=drawdown,
        fiscal_year_end=fiscal,
        months=months,
        rows=rows,
        since_inception=since,
        benchmark_disclosures=(
            benchmarks.disclosures(
                repos,
                shown,
                first=min(result.start for result in measured),
                last=max(result.end for result in measured),
                as_of=through,
                assignments=assignments,
            )
            if measured
            else ()
        ),
        risk_free=in_force,
        risk_free_disclosures=_risk_free_notes(repos, in_force),
    )


def _risk_free_notes(repos: Repositories, rates: Sequence[RiskFree]) -> tuple[str, ...]:
    """Each rate named in full, as ``PORT-GIPS-F05`` requires: never "the risk-free rate"."""
    if not rates:
        return (
            "No risk-free rate is assigned, so no Sharpe ratio is shown: it is never "
            "computed over an assumed 0% (ADR 0051). `pt risk-free assign` assigns one.",
        )
    notes = []
    for rf in rates:
        sources = sorted(
            {source for _, source in repos.benchmarks.levels(rf.series.benchmark_id).values()}
        )
        text = (
            f"Risk-free rate from {rf.effective_from.isoformat()}: {rf.series.name}: "
            f"{rf.series.description.rstrip('. ')}."
        )
        if rf.series.source == benchmarks.BMK_SOURCE:
            text += (
                " A total-return index built by `bmk`, every distribution reinvested. A "
                "fund's return is net of its expenses, so the rate is understated by them "
                "and every Sharpe ratio over it overstated."
            )
        text += f" Levels from {', '.join(sources)}. Assigned: {rf.reason}"
        notes.append(text)
    return tuple(notes)


def _ends(fiscal: FiscalYearEnd, months: Sequence[Month]) -> Iterator[tuple[str, date, bool]]:
    """Each fiscal year end the months reach, then the latest month end. ADR 0051 §2."""
    first, last = months[0].last, months[-1].last
    for year in range(first.year, last.year + 1):
        end = fiscal.in_year(year)
        if first <= end <= last:
            yield (str(year) if fiscal.month == 12 else f"FY{year}"), end, True
    if last != fiscal.in_year(last.year):
        yield "Latest month end", last, False


@dataclass(frozen=True, slots=True)
class _Context:
    walked: Walk
    records: Sequence[TrackRecord]
    months: Sequence[Month]
    basis: Basis
    drawdown: Periodicity
    estimate: Decimal | None
    assignments: Sequence[benchmarks.Assignment]
    cache: LevelCache
    fiscal: FiscalYearEnd
    risk_free: Sequence[RiskFree]

    def row(self, label: str, end: date, annual: bool) -> RiskRow:
        stop = next(i for i, month in enumerate(self.months) if month.last == end)
        window = self.months[max(0, stop - MONTHS + 1) : stop + 1]
        first = shift_years(end, -3) + _DAY
        run: list[Month] = []
        for month in reversed(window):
            if not month.counts:
                break
            run.append(month)
        run.reverse()
        if len(run) < MONTHS:
            why = self._too_few(end, window, run)
            refused = Side.refused(why)
            return RiskRow(
                label, end, annual, first, len(run), False, refused, refused,
                self._f02(end, why), Relative.refused(why),
            )  # fmt: skip
        portfolio = self._monthly(run)
        benchmark, missing = self._benchmark_monthly(run)
        estimated = any(month.result is not None and month.result.is_estimated for month in run)
        if benchmark is not None:
            require_parity(portfolio, benchmark)
        portfolio_drawdown, portfolio_dd_refusal, bench_dd, bench_dd_refusal = self._drawdowns(
            portfolio, benchmark, missing, first, end
        )
        rates, rates_refusal = self._rates(run)
        mine = self._adjusted(portfolio, rates, rates_refusal, portfolio_drawdown)
        theirs = (
            self._adjusted(benchmark, rates, rates_refusal, bench_dd)
            if benchmark is not None
            else _Adjusted.refused(missing)
        )
        return RiskRow(
            label=label,
            as_of=end,
            is_annual=annual,
            first=first,
            months_counted=len(run),
            is_estimated=estimated,
            portfolio=Side(
                annualized_deviation(portfolio.values),
                None,
                portfolio_drawdown,
                portfolio_dd_refusal,
                **mine.figures(portfolio_dd_refusal),
            ),
            benchmark=Side(
                annualized_deviation(benchmark.values) if benchmark is not None else None,
                missing,
                bench_dd,
                bench_dd_refusal,
                **theirs.figures(bench_dd_refusal),
            ),
            disclosure=None,
            relative=self._relative(
                run, portfolio, benchmark, missing, rates=rates, rates_refusal=rates_refusal
            ),
        )

    def since_inception(self) -> SinceInception | None:
        current = [m for m in self.months if m.record == len(self.records) - 1]
        if not self.records or not current:
            return None
        record = self.records[-1]
        last = current[-1].last
        if record.termination is not None:
            last = min(last, record.termination)
        refused = [month for month in current if month.result is None]
        if refused:
            why = refused[0].refusal or too_few_months(
                f"{refused[0].first:%B %Y} has no return: {refused[0].why_not}"
            )
            return SinceInception(record.inception, last, False, None, why, None, why)
        portfolio = self._monthly(current)
        benchmark, missing = self._benchmark_monthly(current)
        estimated = any(m.result is not None and m.result.is_estimated for m in current)
        drawdowns = self._drawdowns(portfolio, benchmark, missing, record.inception, last)
        return SinceInception(record.inception, last, estimated, *drawdowns)

    # ── relative to the benchmark ───────────────────────────────────────────

    def _relative(
        self,
        run: Sequence[Month],
        portfolio: Series,
        benchmark: Series | None,
        missing: PortableError | None,
        *,
        rates: Sequence[Decimal] | None,
        rates_refusal: PortableError | None,
    ) -> Relative:
        """ADR 0054: refused outright unless every month has a real benchmark beside it."""
        if benchmark is None:
            return Relative.refused(missing)
        at_cash = [
            month
            for month in run
            if month.benchmark is not None
            and any(segment.is_default for segment in month.benchmark.segments)
        ]
        if at_cash:
            last_cash = max(
                segment.last
                for month in at_cash
                for segment in month.benchmark.segments  # type: ignore[union-attr]
                if segment.is_default
            )
            # When a real benchmark took over, from the assignment history, not
            # from the row's own months, which may end before it.
            began = next(
                (
                    a.effective_from
                    for a in self.assignments
                    if a.effective_from is not None and a.effective_from > last_cash
                ),
                None,
            )
            since = (
                f"none was assigned until {began.isoformat()}"
                if began is not None
                else f"none has been assigned after {last_cash.isoformat()}"
            )
            return Relative.refused(
                ValidationError(
                    f"{at_cash[0].first:%B %Y} and {len(at_cash) - 1} later month(s) are "
                    f"set beside Cash (0%), not a benchmark: {since}",
                    code=E_RISK_BENCHMARK_DEFAULT,
                    remedy=(
                        "Against 0%, the tracking error is the portfolio's own volatility "
                        "and capture divides by zero. Each is shown once a benchmark has "
                        "stood beside all 36 months, or when one is assigned from earlier "
                        "with `pt benchmark assign`."
                    ),
                    months=len(at_cash),
                    first=at_cash[0].first.isoformat(),
                    benchmark_from=began.isoformat() if began is not None else None,
                )
            )
        values = benchmark.values
        error = tracking_error(portfolio, benchmark)
        try:
            active, ratio = information_ratio(portfolio, benchmark)
            ratio_refusal: PortableError | None = None
        except PortableError as refusal:
            active, ratio, ratio_refusal = None, None, refusal
        up = self._capture(portfolio, benchmark, up=True)
        down = self._capture(portfolio, benchmark, up=False)
        capm = _capm(portfolio, benchmark, rates, rates_refusal)
        return Relative(
            tracking_error=error,
            tracking_error_refusal=None,
            active_annualized=active,
            information_ratio=ratio,
            information_ratio_refusal=ratio_refusal,
            up_capture=up[0],
            up_capture_refusal=up[1],
            down_capture=down[0],
            down_capture_refusal=down[1],
            up_months=sum(1 for value in values if value > 0),
            down_months=sum(1 for value in values if value < 0),
            flat_months=sum(1 for value in values if not value),
            **capm,
        )

    @staticmethod
    def _capture(
        portfolio: Series, benchmark: Series, *, up: bool
    ) -> tuple[Decimal | None, PortableError | None]:
        try:
            return capture(portfolio, benchmark, up=up)[0], None
        except PortableError as refusal:
            return None, refusal

    # ── the Sharpe ratio ────────────────────────────────────────────────────

    def _rates(self, run: Sequence[Month]) -> tuple[list[Decimal] | None, PortableError | None]:
        """Each month's risk-free return, read once for every figure over it (F03, F05)."""
        rates: list[Decimal] = []
        for month in run:
            assert month.result is not None
            rate = risk_free_return(
                self.walked.repos,
                after=month.result.start - _DAY,
                through=month.result.end,
                history=self.risk_free,
                cache=self.cache,
            )
            if rate.value is None:
                assert rate.refusal is not None
                return None, rate.refusal
            rates.append(rate.value)
        return rates, None

    @staticmethod
    def _adjusted(
        series: Series,
        rates: Sequence[Decimal] | None,
        rates_refusal: PortableError | None,
        drawdown: Drawdown | None,
    ) -> _Adjusted:
        """One side's Sharpe, Sortino and Calmar, by the function the other side's use.

        ``PORT-GIPS-F03``: the portfolio and the benchmark go through this
        same code over the same months and the same rates.
        """
        found = _Adjusted()
        found.annualized_return = annualized_return(series)
        if drawdown is not None:
            try:
                found.calmar = calmar(found.annualized_return, drawdown)
            except PortableError as refusal:
                found.calmar_refusal = refusal
        if rates is None:
            found.sharpe_refusal = found.sortino_refusal = rates_refusal
            return found
        excess = _excess(series, rates)
        try:
            found.sharpe = annualized_sharpe(excess)
        except PortableError as refusal:
            found.sharpe_refusal = refusal
        found.downside_deviation = downside_deviation(excess)
        try:
            found.sortino = sortino(excess)[1]
        except PortableError as refusal:
            found.sortino_refusal = refusal
        return found

    # ── the series ──────────────────────────────────────────────────────────

    def _monthly(self, months: Sequence[Month]) -> Series:
        assert all(month.result is not None for month in months)
        return Series(
            Periodicity.MONTHLY,
            months[0].result.start - _DAY,  # type: ignore[union-attr]
            tuple(
                (month.result.end, month.result.return_for(self.basis))  # type: ignore[union-attr]
                for month in months
            ),
        )

    def _benchmark_monthly(
        self, months: Sequence[Month]
    ) -> tuple[Series | None, PortableError | None]:
        """The benchmark over the same months, or the latest month's reason it has none."""
        for month in reversed(months):
            assert month.benchmark is not None
            if month.benchmark.value is None:
                return None, month.benchmark.refusal
        return (
            Series(
                Periodicity.MONTHLY,
                months[0].benchmark.after,  # type: ignore[union-attr]
                tuple(
                    (month.benchmark.through, month.benchmark.value)  # type: ignore[union-attr,misc]
                    for month in months
                ),
            ),
            None,
        )

    def _drawdowns(
        self,
        portfolio: Series,
        benchmark: Series | None,
        missing: PortableError | None,
        first: date,
        last: date,
    ) -> tuple[Drawdown | None, PortableError | None, Drawdown | None, PortableError | None]:
        if self.drawdown is Periodicity.MONTHLY:
            if benchmark is not None:
                require_parity(portfolio, benchmark)
            return (
                max_drawdown(portfolio),
                None,
                max_drawdown(benchmark) if benchmark is not None else None,
                missing,
            )
        # Daily: every valuation day of one window over the same days.
        try:
            result = returns.window(self.walked, start=first, end=last, estimate=self.estimate)
        except PortableError as refusal:
            return None, refusal, None, refusal
        daily = Series(
            Periodicity.DAILY,
            result.start - _DAY,
            tuple((sub.through, sub.return_for(self.basis)) for sub in result.subperiods),
        )
        points: list[tuple[date, Decimal]] = []
        for sub in result.subperiods:
            measured = self._benchmark_between(sub.after, sub.through, result)
            if measured.value is None:
                return max_drawdown(daily), None, None, measured.refusal
            points.append((sub.through, measured.value))
        bench = Series(Periodicity.DAILY, daily.after, tuple(points))
        require_parity(daily, bench)
        return max_drawdown(daily), None, max_drawdown(bench), None

    def _benchmark_between(
        self, after: date, through: date, result: TimeWeightedReturn
    ) -> BenchmarkReturn:
        if result.level is FlowLevel.ACCOUNT:
            return benchmarks.beside(self.walked.repos, result, assignments=self.assignments)
        return benchmarks.window_return(
            self.walked.repos,
            after=after,
            through=through,
            assignments=self.assignments,
            cache=self.cache,
        )

    # ── why there is no figure ──────────────────────────────────────────────

    def _too_few(
        self, end: date, window: Sequence[Month], run: Sequence[Month]
    ) -> ValidationError:
        counted = len(run)
        if counted < len(window):
            breaking = window[len(window) - counted - 1]
            why = f"{breaking.first:%B %Y} does not count: {breaking.why_not}"
        else:
            why = f"the months begin in {window[0].first:%B %Y}"
        return too_few_months(
            f"{counted} consecutive month(s) to {end.isoformat()} count, not {MONTHS}: {why}",
            as_of=end.isoformat(),
            counted=counted,
        )

    def _f02(self, end: date, why: PortableError) -> str | None:
        """PORT-GIPS-F02: disclosed where the record holds three annual periods or more.

        An annual period is a fiscal year the record holds a day of, ending by
        *end*: a record begun on 2021-01-04 holds three by 2023-12-31. Read
        that way, the disclosure is made more often, never less.
        """
        held = [r for r in self.records if r.inception <= end]
        if not held:
            return None
        record = held[-1]
        year_ends = [
            self.fiscal.in_year(year)
            for year in range(record.inception.year, end.year + 1)
            if record.inception <= self.fiscal.in_year(year) <= end
        ]
        if len(year_ends) < 3:
            return None
        return (
            "The three-year annualized ex-post standard deviation as of "
            f"{end.isoformat()} is not presented because 36 monthly returns are not "
            f"available: {why.message}."
        )


@dataclass(slots=True)
class _Adjusted:
    """One side's risk-adjusted figures, gathered before they are frozen into a Side."""

    sharpe: Decimal | None = None
    sharpe_refusal: PortableError | None = None
    downside_deviation: Decimal | None = None
    sortino: Decimal | None = None
    sortino_refusal: PortableError | None = None
    annualized_return: Decimal | None = None
    calmar: Decimal | None = None
    calmar_refusal: PortableError | None = None

    @classmethod
    def refused(cls, why: PortableError | None) -> _Adjusted:
        return cls(sharpe_refusal=why, sortino_refusal=why, calmar_refusal=why)

    def figures(self, drawdown_refusal: PortableError | None) -> dict[str, Any]:
        """Side's fields from ``sharpe`` on, each a value or its reason."""
        calmar_refusal = self.calmar_refusal
        if self.calmar is None and calmar_refusal is None:
            calmar_refusal = drawdown_refusal
        return {
            "sharpe": self.sharpe,
            "sharpe_refusal": self.sharpe_refusal,
            "downside_deviation": self.downside_deviation,
            "downside_deviation_refusal": (
                None if self.downside_deviation is not None else self.sortino_refusal
            ),
            "sortino": self.sortino,
            "sortino_refusal": self.sortino_refusal,
            "annualized_return": self.annualized_return,
            "calmar": self.calmar,
            "calmar_refusal": calmar_refusal,
        }


def _excess(series: Series, rates: Sequence[Decimal]) -> list[Decimal]:
    with decimal.localcontext(RETURN_CONTEXT):
        return [value - rate for value, rate in zip(series.values, rates, strict=True)]


def _capm(
    portfolio: Series,
    benchmark: Series,
    rates: Sequence[Decimal] | None,
    rates_refusal: PortableError | None,
) -> dict[str, Any]:
    """Beta, Jensen's alpha, Treynor and M², each a value or its reason. ADR 0065 §2 to §4.

    Raises:
        GipsRefusalError: the two series are read at different dates
            (``PORT-GIPS-F03``); a beta across periodicities is prohibited.
    """
    require_parity(portfolio, benchmark)
    if rates is None:
        return {
            "beta_refusal": rates_refusal,
            "jensens_alpha_refusal": rates_refusal,
            "treynor_refusal": rates_refusal,
            "m_squared_refusal": rates_refusal,
        }
    mine, theirs = _excess(portfolio, rates), _excess(benchmark, rates)
    found: dict[str, Any] = {}
    try:
        slope = beta(mine, theirs)
    except PortableError as refusal:
        found["beta_refusal"] = found["jensens_alpha_refusal"] = refusal
        found["treynor_refusal"] = refusal
    else:
        found["beta"] = slope
        found["jensens_alpha"] = jensens_alpha(mine, theirs, slope)
        try:
            found["treynor"] = treynor(mine, slope)
        except PortableError as refusal:
            found["treynor_refusal"] = refusal
    try:
        found["m_squared"], found["benchmark_m_squared"] = m_squared(mine, theirs, rates)
    except PortableError as refusal:
        found["m_squared_refusal"] = refusal
    return found


def too_few_months(message: str, **context: object) -> ValidationError:
    """PT-E-RISK-TOO-FEW-MONTHS: fewer than 36 counted months, and why."""
    return ValidationError(
        message,
        code=E_RISK_TOO_FEW_MONTHS,
        remedy=(
            "A three-year figure is computed from 36 consecutive whole, measured "
            "calendar months (PORT-GIPS-F01). A partial month, an unmeasured one, or "
            "an estimate without --estimate ends the run. Nothing is shortened or "
            "filled in."
        ),
        **context,
    )
