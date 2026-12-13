"""What `pert chart` draws that no other command reports yet. ADR 0066 §2.

Two things: the growth of 100 and the drawdown from the running peak, month by
month, and the monthly returns set out by fiscal year. Both are read from the
months `pert risk` measures (ADR 0051 §1) and the rows `pert periods` gives,
so a chart can be checked against the tables:

* the growth line ends at the since-inception return over the same days;
* its deepest drawdown is :func:`~portable_core.services.risk.max_drawdown`
  of the same series, the figure `pert risk` reports since inception.

Linking is geometric, in :data:`~portable_core.services.returns.RETURN_CONTEXT`.
Two track records are never linked (``PORT-GIPS-H06``): the growth is the
current record's.
"""

from __future__ import annotations

import decimal
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.domain.periods import PeriodKind
from portable_core.domain.returns import Basis
from portable_core.errors import PortableError, ValidationError
from portable_core.errors.kinds import E_RETURN_UNDEFINED
from portable_core.services.periods import PeriodRow, PeriodTable
from portable_core.services.returns import RETURN_CONTEXT
from portable_core.services.risk import Drawdown, Month, Periodicity, RiskReport, Series
from portable_core.services.risk import max_drawdown as _max_drawdown

__all__ = ["BASE", "GridRow", "Growth", "MonthCell", "growth", "monthly_grid"]

#: What the growth line starts from.
BASE: Final = Decimal(100)

_DAY: Final = timedelta(days=1)
_ONE: Final = Decimal(1)
_ZERO: Final = Decimal(0)


@dataclass(frozen=True, slots=True)
class Growth:
    """The current track record's growth of 100 and its drawdown, at month ends."""

    basis: Basis
    #: The record's first day, and the last month end measured.
    first: date
    last: date
    #: (date, level): from :data:`BASE` at the close before *first*.
    portfolio: tuple[tuple[date, Decimal], ...]
    #: (date, fall from the running peak): zero or below, a point per level.
    drawdown: tuple[tuple[date, Decimal], ...]
    #: The deepest fall, as `pert risk` finds it in the same series.
    worst: Drawdown
    #: The benchmark's growth over the same months, or None, with
    #: :attr:`benchmark_refusal` saying why.
    benchmark: tuple[tuple[date, Decimal], ...] | None
    benchmark_refusal: PortableError | None
    #: One per month: True where Cash (0%) stood beside all of it (ADR 0030).
    cash_default: tuple[bool, ...]
    #: The benchmarks drawn, by name, in order; Cash (0%) left out.
    benchmark_names: tuple[str, ...]
    #: Earlier track records, not drawn: never linked to this one.
    earlier_records: int
    is_estimated: bool

    @property
    def cumulative(self) -> Decimal:
        """The record's return to :attr:`last`: the last level over the base, less one."""
        with decimal.localcontext(RETURN_CONTEXT):
            return self.portfolio[-1][1] / BASE - _ONE


def growth(report: RiskReport, basis: Basis) -> Growth:
    """The growth of 100 over the current record's months, at *basis*.

    *report*'s months carry every basis, so one report serves the growth at
    net of fees and the drawdown at gross.

    Raises:
        PortableError: a month of the record has no return. A line across it
            would be a guess; the month's own refusal is raised, as `pert risk`
            refuses its since-inception drawdown.
        ValidationError: nothing was held at any month end.
    """
    held = [month for month in report.months if month.record is not None]
    if not held:
        raise ValidationError(
            f"nothing was held at any month end through {report.through.isoformat()}",
            code=E_RETURN_UNDEFINED,
            remedy="The growth of a portfolio starts at its first month end with a holding.",
        )
    current_record = max(month.record for month in held if month.record is not None)
    current = [month for month in held if month.record == current_record]
    for month in current:
        if month.result is None:
            assert month.refusal is not None
            raise month.refusal
    results = [month.result for month in current if month.result is not None]
    after = results[0].start - _DAY
    series = Series(
        Periodicity.MONTHLY,
        after,
        tuple((result.end, result.return_for(basis)) for result in results),
    )
    levels = _levels(after, series.points)
    drawdown: list[tuple[date, Decimal]] = []
    with decimal.localcontext(RETURN_CONTEXT):
        peak = BASE
        for on, level in levels:
            peak = max(peak, level)
            drawdown.append((on, level / peak - _ONE))
    benchmark, refusal = _benchmark(current)
    names: list[str] = []
    for month in current:
        assert month.benchmark is not None
        for segment in month.benchmark.segments:
            if not segment.is_default and segment.benchmark.name not in names:
                names.append(segment.benchmark.name)
    return Growth(
        basis=basis,
        first=results[0].start,
        last=results[-1].end,
        portfolio=levels,
        drawdown=tuple(drawdown),
        worst=_max_drawdown(series),
        benchmark=benchmark,
        benchmark_refusal=refusal,
        cash_default=tuple(_cash_default(month) for month in current),
        benchmark_names=tuple(names),
        earlier_records=current_record,
        is_estimated=any(result.is_estimated for result in results),
    )


def _levels(
    after: date, points: tuple[tuple[date, Decimal], ...]
) -> tuple[tuple[date, Decimal], ...]:
    levels = [(after, BASE)]
    with decimal.localcontext(RETURN_CONTEXT):
        for on, value in points:
            levels.append((on, levels[-1][1] * (_ONE + value)))
    return tuple(levels)


def _benchmark(
    months: list[Month],
) -> tuple[tuple[tuple[date, Decimal], ...] | None, PortableError | None]:
    """The benchmark's levels over *months*, or the latest month's reason it has none."""
    for month in reversed(months):
        assert month.benchmark is not None
        if month.benchmark.value is None:
            return None, month.benchmark.refusal
    first = months[0].benchmark
    assert first is not None
    points: list[tuple[date, Decimal]] = []
    for month in months:
        found = month.benchmark
        assert found is not None and found.value is not None
        points.append((found.through, found.value))
    return _levels(first.after, tuple(points)), None


def _cash_default(month: Month) -> bool:
    found = month.benchmark
    return (
        found is not None
        and bool(found.segments)
        and all(segment.is_default for segment in found.segments)
    )


# ── the months by fiscal year ───────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MonthCell:
    """One month's return, or why it has none."""

    first: date
    value: Decimal | None
    #: As `pert risk` marks a month: inception, restart, termination.
    partial: tuple[str, ...]
    refusal: PortableError | None
    is_estimated: bool


@dataclass(frozen=True, slots=True)
class GridRow:
    """A fiscal year, or the year to date, and its months in fiscal order."""

    row: PeriodRow
    #: Twelve slots from the first month of the fiscal year. None where
    #: nothing was held, or past the last month end measured.
    months: tuple[MonthCell | None, ...]


def monthly_grid(report: RiskReport, table: PeriodTable, basis: Basis) -> tuple[GridRow, ...]:
    """Every month `pert risk` measured, under the `pert periods` row whose year holds it.

    The rows are the fiscal years, oldest first, then the year to date when
    a month end falls after the last of them. Each row's own figure is the
    row's, not a product of its cells: a month's cell and a year's figure are
    each the command's.
    """
    rows: list[PeriodRow] = list(table.fiscal_years)
    year_to_date = next(
        (row for row in table.summary if row.window.kind is PeriodKind.YEAR_TO_DATE), None
    )
    last_year = rows[-1].window.through if rows else None
    if year_to_date is not None and (last_year is None or report.through > last_year):
        rows.append(year_to_date)
    opening = table.fiscal_year_end.month % 12 + 1
    grid: list[GridRow] = []
    for row in rows:
        slots: list[MonthCell | None] = [None] * 12
        for month in report.months:
            if (
                month.record is None
                or not row.window.first <= month.first <= row.window.through
            ):
                continue
            slot = (month.first.month - opening) % 12
            slots[slot] = MonthCell(
                first=month.first,
                value=month.result.return_for(basis) if month.result is not None else None,
                partial=month.partial,
                refusal=month.refusal,
                is_estimated=month.result is not None and month.result.is_estimated,
            )
        if any(slot is not None for slot in slots):
            grid.append(GridRow(row, tuple(slots)))
    return tuple(grid)
