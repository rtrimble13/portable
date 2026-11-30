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

Gross-of-fees by default (``PORT-GIPS-F04``). The Sharpe ratio is phase 2.
"""

from __future__ import annotations

import decimal
import enum
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.domain.dates import month_end
from portable_core.domain.enums import FlowLevel
from portable_core.domain.models import Account
from portable_core.domain.periods import FiscalYearEnd, TrackRecord, shift_years
from portable_core.domain.returns import Basis, TimeWeightedReturn
from portable_core.errors import GipsRefusalError, PortableError, ValidationError
from portable_core.errors.kinds import E_GIPS_RISK_PERIODICITY, E_RISK_TOO_FEW_MONTHS
from portable_core.persistence.repositories import Repositories
from portable_core.services import benchmarks, returns
from portable_core.services.benchmarks import BenchmarkReturn, LevelCache
from portable_core.services.periods import INCEPTION, RESTART, TERMINATION, fiscal_year_end
from portable_core.services.returns import RETURN_CONTEXT, Walk, track_records

__all__ = [
    "MONTHS",
    "Drawdown",
    "Month",
    "Periodicity",
    "RiskReport",
    "RiskRow",
    "Series",
    "Side",
    "annualized_deviation",
    "max_drawdown",
    "risk_report",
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
        raise _too_few_error(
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
    context = _Context(
        walked, records, months, basis, drawdown, estimate, assignments, cache, fiscal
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
    )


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
            refused = Side(None, why, None, why)
            return RiskRow(
                label, end, annual, first, len(run), False, refused, refused,
                self._f02(end, why),
            )  # fmt: skip
        portfolio = self._monthly(run)
        benchmark, missing = self._benchmark_monthly(run)
        estimated = any(month.result is not None and month.result.is_estimated for month in run)
        if benchmark is not None:
            require_parity(portfolio, benchmark)
        portfolio_drawdown, portfolio_dd_refusal, bench_dd, bench_dd_refusal = self._drawdowns(
            portfolio, benchmark, missing, first, end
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
            ),
            benchmark=Side(
                annualized_deviation(benchmark.values) if benchmark is not None else None,
                missing,
                bench_dd,
                bench_dd_refusal,
            ),
            disclosure=None,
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
            why = refused[0].refusal or _too_few_error(
                f"{refused[0].first:%B %Y} has no return: {refused[0].why_not}"
            )
            return SinceInception(record.inception, last, False, None, why, None, why)
        portfolio = self._monthly(current)
        benchmark, missing = self._benchmark_monthly(current)
        estimated = any(m.result is not None and m.result.is_estimated for m in current)
        drawdowns = self._drawdowns(portfolio, benchmark, missing, record.inception, last)
        return SinceInception(record.inception, last, estimated, *drawdowns)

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
        return _too_few_error(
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


def _too_few_error(message: str, **context: object) -> ValidationError:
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
