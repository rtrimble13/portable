"""The benchmark a portfolio's returns are set beside, and its history (ADR 0030).

``PORT-GIPS-G02`` allows no silent omission: every return either has a
benchmark beside it or says why it has none. The owner decided the default:
**cash at 0%**, for every date no benchmark has been assigned to. It is
labelled as exactly that wherever it appears -- a return of zero in every
period, not a Treasury-bill or money-market series -- so that nobody reads a
column of zeros as a market having gone nowhere.

An assignment is a ``portfolio_benchmark`` row, effective-dated. Moving from
one benchmark to the next, the default included, is a benchmark change, and
``PORT-GIPS-G04`` requires its date and description to be disclosed.

ADR 0050, phase 3: a benchmark can be copied from a `.bmk` index
(:func:`import_index`), assigned from a date (:func:`assign`), and measured
over the days a portfolio's return covers (:func:`window_return`), linking
each benchmark in effect over its own days. The active return is the
portfolio's return less it (:func:`active_return`). An index is
theoretical: it is set beside the portfolio's returns, never linked onto
them (``PORT-GIPS-J04``).
"""

from __future__ import annotations

import decimal
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.domain.enums import BenchmarkReturnType, FlowLevel
from portable_core.domain.index import LevelRow, Methodology
from portable_core.domain.models import Benchmark
from portable_core.domain.periods import FiscalYearEnd, at_least_a_year
from portable_core.domain.returns import TimeWeightedReturn
from portable_core.errors import (
    DataUnavailableError,
    GipsRefusalError,
    PortableError,
    ValidationError,
)
from portable_core.errors.kinds import (
    E_BENCHMARK_ASSIGNMENT,
    E_BENCHMARK_LEVEL_MISSING,
    E_BENCHMARK_PORTFOLIO_ONLY,
    E_BENCHMARK_RESTATEMENT,
    E_GIPS_PRICE_ONLY_BENCHMARK,
)
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import index_construction
from portable_core.services.returns import RETURN_CONTEXT

__all__ = [
    "BMK_SOURCE",
    "CASH_ZERO",
    "Assignment",
    "BenchmarkReturn",
    "ImportReport",
    "LevelCache",
    "Levels",
    "Segment",
    "active_return",
    "assign",
    "beside",
    "disclosures",
    "history",
    "import_index",
    "in_effect",
    "level_on",
    "window_return",
]

_DAY: Final = timedelta(days=1)
_ONE: Final = Decimal(1)
_ZERO: Final = Decimal(0)

#: `benchmark.source` for a benchmark copied from a `.bmk` index. Each level
#: it brings is sourced ``bmk:<inputs hash>``.
BMK_SOURCE: Final = "bmk"

#: PORT-GIPS-G05: a periodicity disclosed, being less frequent than monthly.
_LESS_THAN_MONTHLY: Final = frozenset({"quarterly", "annual"})

#: The default. Not stored: it is what an unassigned date means, so a
#: portfolio created before this decision has it too. A return of zero is a
#: total return, trivially, so ``PORT-GIPS-G01`` has nothing to refuse.
CASH_ZERO: Final = Benchmark(
    benchmark_id=0,
    name="Cash (0%)",
    description=(
        "Cash earning nothing: a return of exactly zero in every period. Not a "
        "Treasury-bill or money-market series."
    ),
    return_type=BenchmarkReturnType.TOTAL_RETURN,
    periodicity="daily",
    source="portable:default",
)

_DEFAULT_REASON: Final = (
    "No benchmark has been assigned to this portfolio, so its returns are set beside "
    "cash at 0%, the default (ADR 0030). A return above it is the portfolio's own "
    "return, not a return over a market."
)


def _default_disclosure(first_assigned: date | None) -> str:
    """What the default says: that nothing is assigned, or only before the first assignment."""
    if first_assigned is None:
        return _DEFAULT_REASON
    return (
        f"Before {first_assigned.isoformat()}, no benchmark was assigned, and those days "
        "are set beside Cash (0%), a return of exactly zero, not a market's (ADR 0030)."
    )


@dataclass(frozen=True, slots=True)
class Assignment:
    """One benchmark, from one date until the next assignment."""

    #: ``None`` for the default: it applies from the first day.
    effective_from: date | None
    benchmark: Benchmark
    #: The disclosure: why this benchmark, or what changed and why.
    disclosure: str
    change_type: str | None = None

    @property
    def is_default(self) -> bool:
        return self.effective_from is None


def history(repos: Repositories) -> list[Assignment]:
    """The default, then every assignment in date order, each disclosing its change.

    Raises:
        ValidationError: two assignments take effect on the same date, so the
            benchmark on that date is ambiguous.
        GipsRefusalError: an assigned benchmark is price-only (``PORT-GIPS-G01``).
    """
    found = [Assignment(None, CASH_ZERO, _DEFAULT_REASON)]
    replaced = _replaced(repos)
    for (
        effective_from,
        benchmark,
        change_type,
        reason,
        row_id,
    ) in repos.benchmarks.assignments():
        if benchmark.return_type is BenchmarkReturnType.PRICE_ONLY:
            raise GipsRefusalError(
                f"{benchmark.name}, assigned from {effective_from.isoformat()}, is a "
                "price-only series",
                requirement="PORT-GIPS-G01",
                code=E_GIPS_PRICE_ONLY_BENCHMARK,
                remedy=(
                    "A price-only index understates its benchmark by roughly the "
                    "dividend yield every year. Assign its total-return series."
                ),
                benchmark=benchmark.name,
            )
        previous = found[-1]
        if previous.effective_from == effective_from:
            raise ValidationError(
                f"two benchmarks are assigned from {effective_from.isoformat()}: "
                f"{previous.benchmark.name} and {benchmark.name}",
                remedy=(
                    "One date takes one benchmark. Correct the wrong one on its date: "
                    "`pt benchmark assign ... --corrects` (ADR 0056)."
                ),
                effective_from=effective_from.isoformat(),
            )
        disclosure = (
            f"Benchmark changed on {effective_from.isoformat()} from "
            f"{previous.benchmark.name} to {benchmark.name} ({change_type}): {reason}"
        )
        if row_id in replaced:
            # ADR 0056 §3: a correction names what it replaced, so a report printed
            # before it, beside the old benchmark, is explained.
            name, recorded = replaced[row_id]
            disclosure = (
                f"{disclosure.rstrip('. ')}. It replaces {name}, assigned from the same "
                f"date on {recorded}."
            )
        found.append(Assignment(effective_from, benchmark, disclosure, change_type))
    if len(found) > 1:
        # Once a benchmark is assigned, "no benchmark has been assigned" is false:
        # the default covers only the days before the first assignment.
        found[0] = Assignment(None, CASH_ZERO, _default_disclosure(found[1].effective_from))
    return found


def _replaced(repos: Repositories) -> dict[int, tuple[str, str]]:
    """For each correcting row's id: the benchmark it replaced and the day that was recorded."""
    rows = repos.benchmarks.assignment_rows(include_corrected=True)
    by_id = {int(r["id"]): r for r in rows}
    return {
        int(r["corrected_by"]): (str(by_id[int(r["id"])]["name"]), str(r["created_at"])[:10])
        for r in rows
        if r["corrected_by"] is not None
    }


def replaced_assignments(repos: Repositories) -> list[dict[str, str]]:
    """Every assignment a later one replaced on its own date, for `pt benchmark show`."""
    rows = repos.benchmarks.assignment_rows(include_corrected=True)
    by_id = {int(r["id"]): r for r in rows}
    return [
        {
            "effective_from": str(r["effective_from"]),
            "benchmark": str(r["name"]),
            "recorded": str(r["created_at"])[:10],
            "replaced_by": str(by_id[int(r["corrected_by"])]["name"]),
            "replaced_on": str(by_id[int(r["corrected_by"])]["created_at"])[:10],
        }
        for r in rows
        if r["corrected_by"] is not None
    ]


def in_effect(repos: Repositories, on: date) -> Assignment:
    """The benchmark *on* falls under: the latest assignment on or before it."""
    current, *later = history(repos)
    for assignment in later:
        assert assignment.effective_from is not None
        if assignment.effective_from <= on:
            current = assignment
    return current


# ── a benchmark copied from a `.bmk` index ───────────────────────────────────


@dataclass(frozen=True, slots=True)
class ImportReport:
    """What one :func:`import_index` copied."""

    benchmark: Benchmark
    #: Whether the benchmark is new to the portfolio.
    created: bool
    #: ``bmk:<inputs hash>``: the source of every level this import wrote.
    source: str
    first: date
    last: date
    added: int
    restated: int
    unchanged: int
    #: The dates a composition is stored for, after the import.
    compositions: tuple[date, ...]


def import_index(
    repos: Repositories,
    index: IndexRepositories,
    *,
    year_end: FiscalYearEnd,
    restate_reason: str | None = None,
) -> ImportReport:
    """Copy *index*'s total-return levels and annual compositions into the portfolio.

    ADR 0050, phase 3, decision 1. The benchmark is named as the index is,
    and is created on the first import. Each later import adds the days that
    are new. A level already copied that the index now gives differently is
    refused, unless *restate_reason* is given: then it is replaced, and the
    old level, the new one and the reason are logged. A level the portfolio
    holds that the index no longer has is refused either way, since nothing
    removes one.

    Only the total-return level is copied. The price level is never a
    benchmark (``PORT-GIPS-G01``). The composition is the index's weights at
    its last session on or before each fiscal year end it spans
    (``PORT-GIPS-G03``).

    Raises:
        DataUnavailableError: the index is not built, or not from its current
            inputs.
        ValidationError: the name belongs to a benchmark not copied from a
            `.bmk`, or the import would change what is stored and no reason
            is given.
    """
    build = index_construction.current_build(index)
    meta = index.index_meta()
    rows = index.levels()
    source = f"{BMK_SOURCE}:{build.inputs_hash}"
    existing = repos.benchmarks.by_name(meta.index_name)
    if existing is not None and existing.source != BMK_SOURCE:
        raise ValidationError(
            f"the portfolio's benchmark {meta.index_name!r} was not copied from a .bmk "
            "index, and an import does not overwrite it",
            code=E_BENCHMARK_RESTATEMENT,
            remedy="Rename the index (`bmk init --name`) or import it into a new portfolio.",
            benchmark=meta.index_name,
        )
    created = existing is None
    if existing is None:
        benchmark_id = repos.benchmarks.add(
            Benchmark(
                benchmark_id=0,
                name=meta.index_name,
                description=meta.description,
                return_type=BenchmarkReturnType.TOTAL_RETURN,
                periodicity="daily",
                # A `bmk` index reinvests each dividend whole (ADR 0050).
                is_net_of_withholding=False,
                rebalance_rule=_rule(index.methodologies(), rows[-1].level_date),
                source=BMK_SOURCE,
            )
        )
        stored: dict[date, tuple[Decimal, str]] = {}
    else:
        benchmark_id = existing.benchmark_id
        stored = repos.benchmarks.levels(benchmark_id)

    given = {row.level_date: row.total_return_level for row in rows}
    lost = sorted(set(stored) - set(given))
    if lost:
        raise ValidationError(
            f"the portfolio holds {len(lost)} level(s) of {meta.index_name!r} that the "
            f"index no longer has, the first on {lost[0].isoformat()}",
            code=E_BENCHMARK_RESTATEMENT,
            remedy=(
                "Nothing removes a benchmark level. Rebuild the index over the days "
                "already copied, or import it under a new name."
            ),
            benchmark=meta.index_name,
            dates=[day.isoformat() for day in lost[:10]],
        )
    changed = [day for day, level in given.items() if day in stored and stored[day][0] != level]
    old_weights = repos.benchmarks.composition(benchmark_id)
    new_weights = {on: _weights(index, on) for on in _year_closes(rows, year_end)}
    recomposed = [
        on for on, weights in new_weights.items()
        if on in old_weights and old_weights[on] != weights
    ]  # fmt: skip
    if (changed or recomposed) and restate_reason is None:
        first = min([*changed, *recomposed])
        raise ValidationError(
            f"the index gives {len(changed)} level(s) and {len(recomposed)} "
            f"composition(s) of {meta.index_name!r} differently from those already "
            f"copied, the first on {first.isoformat()}",
            code=E_BENCHMARK_RESTATEMENT,
            remedy=(
                "A benchmark return already reported would move. If the index was "
                "rebuilt on purpose, import again with --restate REASON: each level "
                "restated is logged with it."
            ),
            benchmark=meta.index_name,
            dates=[day.isoformat() for day in sorted(changed)[:10]],
            compositions=[day.isoformat() for day in sorted(recomposed)],
        )

    added = 0
    for day in sorted(given):
        if day not in stored:
            repos.benchmarks.put_level(benchmark_id, day, given[day], source=source)
            added += 1
    for day in sorted(changed):
        assert restate_reason is not None
        repos.benchmarks.log_level_restatement(
            benchmark_id, day, stored[day], (given[day], source), restate_reason
        )
        repos.benchmarks.put_level(benchmark_id, day, given[day], source=source, replace=True)
    for on, weights in sorted(new_weights.items()):
        if on not in old_weights or on in recomposed:
            repos.benchmarks.put_composition(benchmark_id, on, weights, source=source)

    benchmark = repos.benchmarks.by_name(meta.index_name)
    assert benchmark is not None
    return ImportReport(
        benchmark=benchmark,
        created=created,
        source=source,
        first=rows[0].level_date,
        last=rows[-1].level_date,
        added=added,
        restated=len(changed),
        unchanged=len(given) - added - len(changed),
        compositions=tuple(sorted(repos.benchmarks.composition(benchmark_id))),
    )


def _rule(methodologies: Sequence[Methodology], last: date) -> str:
    """The methodology in effect on *last*, as `benchmark.rebalance_rule` states it."""
    current = [m for m in methodologies if m.effective_from <= last][-1]
    rule = str(current.rebalance_rule)
    if current.drift_band is not None:
        rule += f":{current.drift_band}"
    return f"{current.weighting}-weighted, {rule}"


def _year_closes(rows: Sequence[LevelRow], year_end: FiscalYearEnd) -> list[date]:
    """The index's last session on or before each fiscal year end its levels span."""
    days = [row.level_date for row in rows]
    found: list[date] = []
    for year in range(days[0].year, days[-1].year + 1):
        end = year_end.in_year(year)
        if days[0] <= end <= days[-1]:
            found.append(days[bisect_right(days, end) - 1])
    return found


def _weights(index: IndexRepositories, on: date) -> dict[str, Decimal]:
    _, holdings = index_construction.composition(index, on)
    return {holding.security.symbol: holding.weight for holding in holdings}


# ── assignment ───────────────────────────────────────────────────────────────


def assign(
    repos: Repositories,
    name: str,
    *,
    effective_from: date,
    change_type: str,
    reason: str,
    corrects: bool = False,
) -> Assignment:
    """Make the benchmark *name* the portfolio's from *effective_from*. ``PORT-GIPS-G04``.

    The first day it covers is *effective_from*, so its return starts from the
    close before. A benchmark must have a level on or before that close.

    With *corrects*, it replaces the assignment in force from exactly
    *effective_from*, which is kept and no longer read (ADR 0056). That rewrites
    history, so it must be retroactive, and it is disclosed naming what it
    replaced.

    Raises:
        ValidationError: the portfolio holds no benchmark *name*, it has no
            level before *effective_from*, *change_type* is not prospective or
            retroactive, the reason is empty, or another assignment takes
            effect on that date.
        GipsRefusalError: the benchmark is price-only (``PORT-GIPS-G01``).
    """
    benchmark = repos.benchmarks.by_name(name)
    if benchmark is None:
        known = sorted(b.name for b in repos.benchmarks.all())
        raise ValidationError(
            f"the portfolio holds no benchmark {name!r}",
            code=E_BENCHMARK_ASSIGNMENT,
            remedy=(
                "`pt benchmark import FILE.bmk` copies one in. `pt benchmark show` lists them."
            ),
            benchmark=name,
            known=known,
        )
    if benchmark.return_type is BenchmarkReturnType.PRICE_ONLY:
        raise GipsRefusalError(
            f"{name} is a price-only series",
            requirement="PORT-GIPS-G01",
            code=E_GIPS_PRICE_ONLY_BENCHMARK,
            remedy=(
                "A price-only index understates its benchmark by roughly the dividend "
                "yield every year. Assign its total-return series."
            ),
            benchmark=name,
        )
    if change_type not in ("prospective", "retroactive"):
        raise ValidationError(
            f"a benchmark change is prospective or retroactive, not {change_type!r}",
            code=E_BENCHMARK_ASSIGNMENT,
            remedy=(
                "Prospective: from now on. Retroactive: replacing a benchmark already "
                "shown for past periods. The type decides how long it is disclosed."
            ),
            change_type=change_type,
        )
    if not reason.strip():
        raise ValidationError(
            "a benchmark change needs a reason",
            code=E_BENCHMARK_ASSIGNMENT,
            remedy="PORT-GIPS-G04 requires its description to be disclosed. Give --reason.",
        )
    levels = sorted(repos.benchmarks.levels(benchmark.benchmark_id))
    if not levels or levels[0] >= effective_from:
        raise ValidationError(
            f"{name} has no level before {effective_from.isoformat()}, so it has no "
            "return over the first day it would cover",
            code=E_BENCHMARK_ASSIGNMENT,
            remedy=(
                f"Its levels begin on {levels[0].isoformat()}: assign it from a later day."
                if levels
                else "Import its levels first: `pt benchmark import FILE.bmk`."
            ),
            benchmark=name,
            first_level=levels[0].isoformat() if levels else None,
        )
    same_day = [
        row
        for row in repos.benchmarks.assignment_rows()
        if row["effective_from"] == effective_from.isoformat()
    ]
    if same_day and not corrects:
        raise ValidationError(
            f"{same_day[0]['name']} is already assigned from {effective_from.isoformat()}",
            code=E_BENCHMARK_ASSIGNMENT,
            remedy=(
                "One date takes one benchmark. To replace it over the days it covers, "
                "pass --corrects with --change-type retroactive (ADR 0056); it is kept, "
                "and the change is disclosed naming it."
            ),
            effective_from=effective_from.isoformat(),
        )
    if corrects:
        if not same_day:
            raise ValidationError(
                f"nothing is assigned from {effective_from.isoformat()} to correct",
                code=E_BENCHMARK_ASSIGNMENT,
                remedy="Without --corrects, it is assigned from that date.",
                effective_from=effective_from.isoformat(),
            )
        if change_type != "retroactive":
            raise ValidationError(
                "a correction replaces a benchmark over days already reported, so it is "
                f"retroactive, not {change_type}",
                code=E_BENCHMARK_ASSIGNMENT,
                remedy="Pass --change-type retroactive.",
                change_type=change_type,
            )
        if same_day[0]["name"] == benchmark.name:
            raise ValidationError(
                f"{benchmark.name} is already the benchmark from {effective_from.isoformat()}",
                code=E_BENCHMARK_ASSIGNMENT,
                remedy="There is nothing to correct.",
                effective_from=effective_from.isoformat(),
            )
    repos.benchmarks.assign(
        benchmark.benchmark_id,
        effective_from,
        change_type=change_type,
        change_reason=reason,
        corrects_id=int(same_day[0]["id"]) if corrects else None,
    )
    return next(a for a in history(repos) if a.effective_from == effective_from)


# ── a benchmark's return over a window ───────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Levels:
    """One benchmark's levels, read once and sorted once, for many reads."""

    days: tuple[date, ...]
    by_day: dict[date, Decimal]

    @classmethod
    def of(cls, levels: dict[date, Decimal]) -> Levels:
        return cls(tuple(sorted(levels)), levels)


#: Each benchmark's levels, by `benchmark_id`, for a caller that reads one
#: benchmark at many dates. A cache, read within one command: nothing writes
#: a level while it is held.
LevelCache = dict[int, Levels]


def level_on(
    benchmark: Benchmark, levels: dict[date, Decimal] | Levels, on: date
) -> tuple[date, Decimal]:
    """*benchmark*'s level at the close of *on*. ADR 0050, phase 3, decision 3.

    A daily series is read at its last level on or before *on*, inside the
    span its levels cover: an index does not move on a day its market is
    shut. A series less frequent than daily is read only on an exact date.

    Raises:
        DataUnavailableError: there is no such level.
    """
    read = levels if isinstance(levels, Levels) else Levels.of(levels)
    days, by_day = read.days, read.by_day
    if benchmark.periodicity == "daily":
        if days and days[0] <= on <= days[-1]:
            found = days[bisect_right(days, on) - 1]
            return found, by_day[found]
        why = (
            "it has no levels"
            if not days
            else f"its levels cover {days[0].isoformat()} to {days[-1].isoformat()}"
        )
        remedy = (
            "Extend the index (`bmk refresh`, `bmk build`) and import it again, or "
            "measure a period its levels cover."
        )
    else:
        if on in by_day:
            return on, by_day[on]
        why = f"its levels are {benchmark.periodicity}, and none is dated then"
        remedy = (
            f"A {benchmark.periodicity} series is read only on the dates it has a level. "
            "Nothing is interpolated."
        )
    raise DataUnavailableError(
        f"{benchmark.name} has no level at the close of {on.isoformat()}: {why}",
        code=E_BENCHMARK_LEVEL_MISSING,
        remedy=remedy,
        benchmark=benchmark.name,
        on=on.isoformat(),
    )


@dataclass(frozen=True, slots=True)
class Segment:
    """One benchmark's return over the days of a window it was in effect for."""

    benchmark: Benchmark
    #: The first and last days it covers.
    first: date
    last: date
    #: The levels read, each with the date it is dated: none for Cash (0%).
    start: tuple[date, Decimal] | None
    end: tuple[date, Decimal] | None
    value: Decimal

    @property
    def is_default(self) -> bool:
        return self.benchmark is CASH_ZERO


@dataclass(frozen=True, slots=True)
class BenchmarkReturn:
    """The benchmark's return from the close of *after* to the close of *through*."""

    after: date
    through: date
    #: Linked across :attr:`segments`. None when one has no level: then
    #: :attr:`refusal` says why.
    value: Decimal | None
    segments: tuple[Segment, ...]
    refusal: PortableError | None

    @property
    def label(self) -> str:
        """The benchmark's name, or each one's in order when it changed."""
        names: list[str] = []
        for segment in self.segments:
            if not names or names[-1] != segment.benchmark.name:
                names.append(segment.benchmark.name)
        return " then ".join(names)


def window_return(
    repos: Repositories,
    *,
    after: date,
    through: date,
    assignments: Sequence[Assignment] | None = None,
    cache: LevelCache | None = None,
) -> BenchmarkReturn:
    """The benchmark's cumulative return from the close of *after* to the close of *through*.

    ADR 0050, phase 3, decision 4: each benchmark in effect is measured over
    its own days, and the returns are linked geometrically. Days with none
    assigned are measured at ``Cash (0%)``, a return of exactly zero.
    Prospective and retroactive assignments are alike here.

    A benchmark with no level at a boundary leaves the whole window without
    a return, and says why (``PORT-GIPS-G02``). Nothing is carried or
    interpolated.

    *cache* keeps each benchmark's levels between calls, for a caller that
    measures many windows: a daily drawdown reads one at every valuation day.
    """
    if through <= after:
        raise ValueError(f"a window ends ({through}) after it starts ({after})")
    found = list(assignments) if assignments is not None else history(repos)
    segments: list[Segment] = []
    with decimal.localcontext(RETURN_CONTEXT):
        for index, current in enumerate(found):
            begins: date = current.effective_from or date.min + _DAY
            following = found[index + 1].effective_from if index + 1 < len(found) else None
            ends: date = following - _DAY if following is not None else date.max
            first, last = max(begins, after + _DAY), min(ends, through)
            if first > last:
                continue
            if current.is_default:
                segments.append(Segment(CASH_ZERO, first, last, None, None, _ZERO))
                continue
            levels = _levels(repos, current.benchmark.benchmark_id, cache)
            try:
                start = level_on(current.benchmark, levels, first - _DAY)
                end = level_on(current.benchmark, levels, last)
            except PortableError as refusal:
                return BenchmarkReturn(after, through, None, tuple(segments), refusal)
            segments.append(
                Segment(current.benchmark, first, last, start, end, end[1] / start[1] - _ONE)
            )
        growth = _ONE
        for segment in segments:
            growth *= _ONE + segment.value
        return BenchmarkReturn(after, through, growth - _ONE, tuple(segments), None)


def _levels(repos: Repositories, benchmark_id: int, cache: LevelCache | None) -> Levels:
    if cache is not None and benchmark_id in cache:
        return cache[benchmark_id]
    read = Levels.of(
        {day: level for day, (level, _) in repos.benchmarks.levels(benchmark_id).items()}
    )
    if cache is not None:
        cache[benchmark_id] = read
    return read


def beside(
    repos: Repositories,
    result: TimeWeightedReturn,
    *,
    assignments: Sequence[Assignment] | None = None,
    cache: LevelCache | None = None,
) -> BenchmarkReturn:
    """The benchmark's return over exactly the days *result* covers.

    From the close before its first day to the close of its last, as the
    portfolio's own return is measured. An account's return has none, and
    says why: a benchmark is assigned to the portfolio (``PORT-GIPS-G02``).
    """
    after = result.start - _DAY
    if result.level is FlowLevel.ACCOUNT:
        return BenchmarkReturn(
            after,
            result.end,
            None,
            (),
            ValidationError(
                f"{result.account}'s return is set beside no benchmark: a benchmark is "
                "assigned to the portfolio, not to an account",
                code=E_BENCHMARK_PORTFOLIO_ONLY,
                remedy="Measure the portfolio, without --account, to see its benchmark.",
                account=result.account,
            ),
        )
    return window_return(
        repos, after=after, through=result.end, assignments=assignments, cache=cache
    )


def active_return(portfolio: Decimal, benchmark: Decimal) -> Decimal:
    """The portfolio's return less the benchmark's: arithmetic. ADR 0050, phase 3, decision 5.

    Annualized, it is the difference of the two annualized returns, for a
    period of a year or more only (``PORT-GIPS-B07``): the caller annualizes
    each and passes them here.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        return portfolio - benchmark


# ── what a report discloses about its benchmark ──────────────────────────────


def disclosures(
    repos: Repositories,
    shown: Iterable[BenchmarkReturn],
    *,
    first: date,
    last: date,
    as_of: date,
    assignments: Sequence[Assignment] | None = None,
) -> tuple[str, ...]:
    """What a report covering *first* to *last*, as of *as_of*, must say about its benchmarks.

    ``PORT-GIPS-G02``: why Cash (0%), wherever it stands in. ``PORT-GIPS-G05``:
    each benchmark's description, its periodicity if less frequent than
    monthly, and whether it is net of withholding taxes. ``PORT-GIPS-G04``,
    ADR 0050, phase 3, decision 6: each change, for as long as it must be.

    * A prospective change is disclosed while the report holds returns from
      before it: it takes effect after *first* and by *last*.
    * A retroactive change is disclosed while the report holds days it
      rewrote, on or after its effective date, and either less than a year
      has passed since it was recorded, or the report also covers its
      effective date. The year is counted to *as_of*, never to the clock.
    """
    found = list(assignments) if assignments is not None else history(repos)
    benchmarks: dict[str, Benchmark] = {}
    for result in shown:
        for segment in result.segments:
            benchmarks.setdefault(segment.benchmark.name, segment.benchmark)
    if not benchmarks:
        # Nothing was measured beside a benchmark: each result says why.
        return ()
    notes: list[str] = []
    # The default first: it is what the earliest days are set beside.
    for benchmark in sorted(benchmarks.values(), key=lambda b: b is not CASH_ZERO):
        if benchmark is CASH_ZERO:
            first_assigned: date | None = found[1].effective_from if len(found) > 1 else None
            notes.append(_default_disclosure(first_assigned))
            continue
        text = f"{benchmark.name}: {benchmark.description.rstrip('. ')}"
        if benchmark.source == BMK_SOURCE:
            text += (
                f". A custom index built by `bmk`, {benchmark.rebalance_rule}, total "
                "return with every dividend reinvested at its ex-date close"
            )
        notes.append(text + ".")
        if benchmark.periodicity in _LESS_THAN_MONTHLY:
            notes.append(
                f"{benchmark.name}'s returns are calculated {benchmark.periodicity}, "
                "less frequently than monthly."
            )
        if benchmark.is_net_of_withholding is None:
            notes.append(f"Whether {benchmark.name} is net of withholding taxes is not known.")
        else:
            net = "net" if benchmark.is_net_of_withholding else "gross"
            notes.append(f"{benchmark.name} is {net} of withholding taxes.")

    recorded = {
        (str(row["effective_from"]), str(row["name"])): date.fromisoformat(
            str(row["created_at"])[:10]
        )
        for row in repos.benchmarks.assignment_rows()
    }
    for change in found[1:]:
        effective = change.effective_from
        assert effective is not None
        if change.change_type == "retroactive":
            on = recorded[(effective.isoformat(), change.benchmark.name)]
            within_a_year = not at_least_a_year(on, as_of)
            if effective <= last and (within_a_year or first <= effective):
                notes.append(
                    f"{change.disclosure} Recorded on {on.isoformat()}, retroactively."
                )
        elif first < effective <= last:
            notes.append(change.disclosure)
    return tuple(notes)
