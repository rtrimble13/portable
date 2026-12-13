"""`pert chart` -- the report's figures drawn as SVG. ADR 0066.

Thin, as every command is. The figures are the services' own: the periods
`pert periods` gives, the months `pert risk` measures, the drift
`pt allocation drift` reports, and the growth of 100 linked from those months
(:mod:`portable_core.services.charts`). This module maps each onto one of the
generic forms of :mod:`portable_core.formatters.charts`, writes the SVG, and
reports what it wrote. A chart that cannot be drawn writes no file and keeps
its place with its reason.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer

from portable_core.disclaimer import GIPS_DISCLAIMER
from portable_core.domain.periods import PeriodKind, longer_than_a_year
from portable_core.domain.returns import BASES, Basis
from portable_core.errors import PortableError, PortfolioFileError, UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table
from portable_core.formatters.charts import (
    Bar,
    BarChart,
    BarGroup,
    BulletChart,
    BulletRow,
    Chart,
    Frame,
    HeatCell,
    Heatmap,
    HeatRow,
    Line,
    LineChart,
    Marker,
    Scale,
    percent,
    render,
)
from portable_core.persistence.repositories import Repositories
from portable_core.services import allocation
from portable_core.services.allocation import DriftReport
from portable_core.services.charts import BASE, GridRow, Growth, growth, monthly_grid
from portable_core.services.periods import PeriodRow, PeriodTable, period_table
from portable_core.services.risk import RiskReport, risk_report
from portable_pert import state
from portable_pert.commands.twr import BASIS_LABELS

__all__ = ["KINDS", "chart_command"]

#: Every chart, in the order a report sets them out.
KINDS = ("growth", "drawdown", "trailing", "calendar", "monthly", "allocation")
#: What an account is drawn with: its own figures, in absolute terms.
ACCOUNT_KINDS = KINDS[:-1]

_DAY = timedelta(days=1)
_SHORT = {
    PeriodKind.MONTH_TO_DATE: "MTD",
    PeriodKind.QUARTER_TO_DATE: "QTD",
    PeriodKind.YEAR_TO_DATE: "YTD",
    PeriodKind.SINCE_INCEPTION: "Inception",
}
_PARTIAL_MARK = "◦"
_CASH_MARK = "†"
_CASH_NOTE = (
    f"{_CASH_MARK} Cash (0%): no benchmark was assigned over these days, so the "
    "return is set beside exactly zero, not a market's (ADR 0030)."
)
_ACCOUNT_NOTE = (
    "No benchmark: a benchmark is assigned to the portfolio, not to an account, so an "
    "account is shown in absolute terms (ADR 0050)."
)
_ROUNDING_NOTE = (
    "Figures are rounded for the chart, to one decimal place or two under 1%; the "
    "table, and --format json, carry them in full."
)


def chart_command(
    out_dir: Annotated[
        Path,
        typer.Option(
            "--out-dir", "-o", help="The folder each chart is written to, as KIND.svg."
        ),
    ],
    kinds: Annotated[
        list[str] | None,
        typer.Option(
            "--chart",
            "-c",
            help=(
                "A chart to draw, repeatable: growth, drawdown, trailing, calendar, "
                "monthly or allocation. Default: every one (no allocation for an account)."
            ),
        ),
    ] = None,
    basis: Annotated[
        str,
        typer.Option(
            "--basis",
            help="The returns' basis: net_of_fees (the default), "
            "net_of_external_costs_only, gross_of_fees or net_of_all_costs.",
        ),
    ] = str(Basis.NET_OF_FEES),
    risk_basis: Annotated[
        str,
        typer.Option(
            "--risk-basis",
            help="The drawdown's basis: gross_of_fees (the default, PORT-GIPS-F04), "
            "net_of_external_costs_only, net_of_fees or net_of_all_costs.",
        ),
    ] = str(Basis.GROSS_OF_FEES),
    account: Annotated[
        str | None,
        typer.Option("--account", "-a", help="One account. Default: the whole portfolio."),
    ] = None,
) -> None:
    """Draw the report's charts as SVG files, from the figures pert reports.

    Growth of 100 beside the benchmark, the drawdown from the running peak,
    trailing and fiscal-year returns beside the benchmark, the monthly returns
    by fiscal year, and the allocation against policy. Each is written to
    --out-dir as KIND.svg; stdout lists them, and --format json carries each
    one's plotted values and checksum.

    A period pert refuses is drawn hatched and marked "Refused", never as
    zero. A chart that cannot be drawn at all writes no file and is listed
    with its reason; the command fails only when every chart asked for is
    refused. Nothing is estimated.
    """

    def action() -> CommandResult:
        chosen = _kinds(kinds, account)
        shown = _basis(basis, "--basis")
        risky = _basis(risk_basis, "--risk-basis")
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        target = repos.accounts.resolve(account) if account else None
        staleness = int(ctx.config.get("staleness_tolerance_days", 5))
        inputs = _Inputs(repos, ctx.as_of, target, staleness, risky)
        drawn = [_draw(kind, inputs, shown, risky, account) for kind in chosen]
        if all(item.refusal is not None for item in drawn):
            first = drawn[0].refusal
            assert first is not None
            raise first
        _write(out_dir, drawn)
        return _result(drawn, out_dir, shown, risky, account, ctx.as_of, ctx.portfolio_name())

    state.dispatch(action)


def _kinds(asked: list[str] | None, account: str | None) -> tuple[str, ...]:
    if not asked:
        return ACCOUNT_KINDS if account else KINDS
    unknown = [kind for kind in asked if kind not in KINDS]
    if unknown:
        raise UsageError(
            f"--chart must be one of {', '.join(KINDS)}, got {', '.join(map(repr, unknown))}",
            value=unknown[0],
        )
    if account and "allocation" in asked:
        raise UsageError(
            "the allocation policy is the portfolio's, so allocation is not drawn for an "
            "account",
            remedy="Leave out --account, or leave out --chart allocation.",
        )
    return tuple(dict.fromkeys(asked))


def _basis(text: str, flag: str) -> Basis:
    try:
        return Basis(text)
    except ValueError:
        raise UsageError(
            f"{flag} must be one of {', '.join(str(b) for b in BASES)}, got {text!r}",
            value=text,
        ) from None


# ── the services, each read once ────────────────────────────────────────────


class _Inputs:
    """The reports the charts read, each computed when first asked for."""

    def __init__(
        self,
        repos: Repositories,
        as_of: date,
        account: Any,
        staleness: int,
        risk_basis: Basis,
    ) -> None:
        self.repos, self.as_of, self.account = repos, as_of, account
        self.staleness, self.risk_basis = staleness, risk_basis
        self._cache: dict[str, Any] = {}

    def _once(self, key: str, make: Callable[[], Any]) -> Any:
        if key not in self._cache:
            try:
                self._cache[key] = make()
            except PortableError as refusal:
                self._cache[key] = refusal
        found = self._cache[key]
        if isinstance(found, PortableError):
            raise found
        return found

    def periods(self) -> PeriodTable:
        table: PeriodTable = self._once(
            "periods",
            lambda: period_table(
                self.repos,
                through=self.as_of,
                account=self.account,
                staleness_days=self.staleness,
            ),
        )
        return table

    def risk(self) -> RiskReport:
        report: RiskReport = self._once(
            "risk",
            lambda: risk_report(
                self.repos,
                as_of=self.as_of,
                account=self.account,
                staleness_days=self.staleness,
                basis=self.risk_basis,
            ),
        )
        return report

    def drift(self) -> tuple[DriftReport, tuple[str, ...]]:
        found: tuple[DriftReport, tuple[str, ...]] = self._once(
            "drift",
            lambda: allocation.drift(
                self.repos, self.as_of, staleness_tolerance_days=self.staleness
            ),
        )
        return found


@dataclass(frozen=True, slots=True)
class _Drawn:
    kind: str
    title: str
    chart: Chart | None
    data: dict[str, Any] | None
    refusal: PortableError | None
    svg: str | None = None


_TITLES = {
    "growth": "Growth of 100",
    "drawdown": "Drawdown from peak",
    "trailing": "Trailing returns",
    "calendar": "Fiscal-year returns",
    "monthly": "Monthly returns",
    "allocation": "Allocation against policy",
}


def _draw(
    kind: str, inputs: _Inputs, basis: Basis, risk_basis: Basis, account: str | None
) -> _Drawn:
    title = _TITLES[kind] + (f", {account}" if account else "")
    try:
        match kind:
            case "growth":
                chart, data = _growth(title, growth(inputs.risk(), basis))
            case "drawdown":
                chart, data = _drawdown(title, growth(inputs.risk(), risk_basis))
            case "trailing":
                table = inputs.periods()
                chart, data = _bars(title, table, table.summary, basis, account, trailing=True)
            case "calendar":
                table = inputs.periods()
                chart, data = _bars(
                    title, table, table.fiscal_years, basis, account, trailing=False
                )
            case "monthly":
                table = inputs.periods()
                chart, data = _monthly(
                    title, table, monthly_grid(inputs.risk(), table, basis), basis
                )
            case _:
                report, _warnings = inputs.drift()
                chart, data = _allocation(title, report)
    except PortableError as refusal:
        return _Drawn(kind, title, None, None, refusal)
    return _Drawn(kind, title, chart, data, None, render(chart))


def _label(basis: Basis) -> str:
    return BASIS_LABELS[basis].lower()


def _source(text: str) -> str:
    return f"Source: {text}"


# ── growth and drawdown ─────────────────────────────────────────────────────


def _growth(title: str, found: Growth) -> tuple[Chart, dict[str, Any]]:
    first, last = found.first.isoformat(), found.last.isoformat()
    lines = [Line("Portfolio", found.portfolio, slot=0)]
    notes: list[str] = []
    if found.benchmark is not None:
        lines.append(Line("Benchmark", found.benchmark, found.cash_default, slot=1))
        if found.benchmark_names:
            notes.append(f"Benchmark: {', then '.join(found.benchmark_names)}, total return.")
        if any(found.cash_default):
            notes.append(_CASH_NOTE + " It is drawn dotted.")
    elif found.benchmark_refusal is not None:
        if found.benchmark_refusal.code == "PT-E-BENCHMARK-PORTFOLIO-ONLY":
            notes.append(_ACCOUNT_NOTE)
        else:
            notes.append(f"No benchmark line: {found.benchmark_refusal.message}.")
    if found.first.day != 1:
        notes.append(
            f"The first month is partial: the track record began on {first} (PORT-GIPS-H02)."
        )
    if found.earlier_records:
        notes.append(
            "An earlier track record is not drawn: two records are never linked "
            "(PORT-GIPS-H06). This one began on " + first + "."
        )
    notes.append(
        _source(
            f"pert risk's months, linked geometrically; the last point is pert periods' "
            f"return over the same days, {percent(found.cumulative, signed=True)} "
            "cumulative, not annualized."
        )
    )
    chart = LineChart(
        frame=Frame(
            title=title,
            subtitle=(
                f"Time-weighted, {_label(found.basis)}, at month ends, {first} to {last}"
                + (" · benchmark total return" if found.benchmark is not None else "")
            ),
            notes=tuple(notes),
            description=(
                f"The growth of {BASE} invested at the close before {first}, "
                f"time-weighted at {_label(found.basis)}, to {last}"
                + (", beside the benchmark's." if found.benchmark is not None else ".")
            ),
        ),
        lines=tuple(lines),
        scale=Scale.LEVEL,
        baseline=BASE,
        stand_in_label=f"Benchmark: Cash (0%) {_CASH_MARK}"
        if any(found.cash_default)
        else None,
    )
    benchmark = dict(found.benchmark) if found.benchmark is not None else {}
    points = [
        {
            "date": on.isoformat(),
            "portfolio": level,
            "benchmark": benchmark.get(on),
            "cash_default": None if index == 0 else found.cash_default[index - 1],
        }
        for index, (on, level) in enumerate(found.portfolio)
    ]
    return chart, {
        "basis": str(found.basis),
        "first": first,
        "last": last,
        "base": BASE,
        "cumulative": found.cumulative,
        "points": points,
        "benchmark_names": list(found.benchmark_names),
        "benchmark_refusal": _refusal(found.benchmark_refusal),
        "earlier_records": found.earlier_records,
    }


def _drawdown(title: str, found: Growth) -> tuple[Chart, dict[str, Any]]:
    first, last = found.first.isoformat(), found.last.isoformat()
    worst = found.worst
    marker = None
    notes: list[str] = []
    if worst.trough is not None and worst.peak is not None:
        marker = Marker(worst.trough, worst.depth, f"Deepest {percent(worst.depth)}")
        recovered = (
            f"recovered on {worst.recovery.isoformat()}"
            if worst.recovery is not None
            else "not recovered"
        )
        notes.append(
            f"Deepest fall: {percent(worst.depth)}, from the {worst.peak.isoformat()} peak to "
            f"the {worst.trough.isoformat()} trough, {recovered}. This is pert risk's "
            f"since-inception maximum drawdown at {_label(found.basis)}."
        )
    else:
        notes.append("No fall from a peak at any month end.")
    if found.earlier_records:
        notes.append(
            "An earlier track record is not drawn: two records are never linked "
            "(PORT-GIPS-H06)."
        )
    notes.append(_source("pert risk's months, at month-end closes."))
    chart = LineChart(
        frame=Frame(
            title=title,
            subtitle=(
                f"Fall from the running peak, time-weighted, {_label(found.basis)}, at "
                f"month ends, {first} to {last}"
            ),
            notes=tuple(notes),
            description=(
                f"The fall of the portfolio's growth from its running peak at each month "
                f"end, {first} to {last}, at {_label(found.basis)}."
            ),
        ),
        lines=(Line("Portfolio", found.drawdown, slot=0),),
        scale=Scale.PERCENT,
        baseline=Decimal(0),
        area=True,
        end_labels=False,
        marker=marker,
    )
    return chart, {
        "basis": str(found.basis),
        "first": first,
        "last": last,
        "points": [{"date": on.isoformat(), "drawdown": value} for on, value in found.drawdown],
        "deepest": {
            "depth": worst.depth,
            "peak": worst.peak.isoformat() if worst.peak else None,
            "trough": worst.trough.isoformat() if worst.trough else None,
            "recovery": worst.recovery.isoformat() if worst.recovery else None,
        },
    }


# ── periods ─────────────────────────────────────────────────────────────────


def _cash(row: PeriodRow) -> bool:
    found = row.benchmark
    return found is not None and any(segment.is_default for segment in found.segments)


def _short(row: PeriodRow) -> str:
    window = row.window
    if window.kind in _SHORT:
        return _SHORT[window.kind]
    if window.kind is PeriodKind.TRAILING:
        return f"{window.years} yr"
    return window.label


def _bars(
    title: str,
    table: PeriodTable,
    rows: tuple[PeriodRow, ...],
    basis: Basis,
    account: str | None,
    *,
    trailing: bool,
) -> tuple[Chart, dict[str, Any]]:
    if all(row.result is None for row in rows):
        refusal = rows[0].refusal if rows else None
        assert refusal is not None
        raise refusal
    # The benchmark is the portfolio's (ADR 0050): an account is drawn alone.
    portfolio_only = account is not None
    series = ("Portfolio",) if portfolio_only else ("Portfolio", "Benchmark")
    groups: list[BarGroup] = []
    data: list[dict[str, Any]] = []
    refused: list[str] = []
    partial: list[str] = []
    cash: list[str] = []
    missing: list[str] = []
    for row in rows:
        label = _short(row)
        result = row.result
        if result is None:
            assert row.refusal is not None
            refused.append(f"{row.window.label}: refused, {row.refusal.message}.")
            groups.append(
                BarGroup(label, None, tuple(Bar(None) for _ in series), refused="Refused")
            )
            data.append(_group_data(row, None, None, False, row.refusal))
            continue
        annual = next(entry for entry in row.annualized if entry.basis is basis)
        annualized = (
            trailing
            and annual.value is not None
            and longer_than_a_year(result.start - _DAY, result.end)
        )
        value = annual.value if annualized else result.return_for(basis)
        assert value is not None
        bench = None
        if row.benchmark is not None and row.benchmark.value is not None:
            if annualized:
                found = row.benchmark_annualized
                bench = found.value if found is not None else None
            else:
                bench = row.benchmark.value
        elif not portfolio_only and row.benchmark is not None and row.benchmark.refusal:
            missing.append(
                f"{row.window.label}: no benchmark, {row.benchmark.refusal.message}."
            )
        if row.partial:
            label += f" {_PARTIAL_MARK}"
            partial.append(
                f"{row.window.label} is partial, {result.start.isoformat()} to "
                f"{result.end.isoformat()} (PORT-GIPS-H02)."
            )
        if not portfolio_only and _cash(row):
            label += f" {_CASH_MARK}"
            cash.append(row.window.label)
        bars = (Bar(value),) if portfolio_only else (Bar(value), Bar(bench))
        groups.append(BarGroup(label, "annualized" if annualized else None, bars))
        data.append(_group_data(row, value, bench, annualized, None))
    notes: list[str] = []
    if partial:
        notes.append(f"{_PARTIAL_MARK} " + " ".join(partial))
    if cash:
        notes.append(_CASH_NOTE + f" Marked: {', '.join(cash)}.")
    if portfolio_only:
        notes.append(_ACCOUNT_NOTE)
    notes.extend(refused)
    notes.extend(missing)
    notes.append(_ROUNDING_NOTE)
    notes.append(_source("pert periods."))
    if trailing:
        subtitle = (
            f"Time-weighted, {_label(basis)}, to {table.through.isoformat()} · longer than a "
            "year annualized, a year or less cumulative"
        )
    else:
        subtitle = (
            f"Time-weighted, {_label(basis)}, each fiscal year ending "
            f"{table.fiscal_year_end}, cumulative"
        )
    chart = BarChart(
        frame=Frame(
            title=title,
            subtitle=subtitle,
            notes=tuple(notes),
            description=(
                ("Trailing" if trailing else "Fiscal-year")
                + f" time-weighted returns at {_label(basis)}"
                + ("." if portfolio_only else ", beside the benchmark's.")
            ),
        ),
        series=series,
        groups=tuple(groups),
    )
    return chart, {"basis": str(basis), "groups": data}


def _group_data(
    row: PeriodRow,
    value: Any,
    bench: Any,
    annualized: bool,
    refusal: PortableError | None,
) -> dict[str, Any]:
    result = row.result
    return {
        "label": row.window.label,
        "from": result.start.isoformat()
        if result is not None
        else row.window.first.isoformat(),
        "to": result.end.isoformat() if result is not None else row.window.through.isoformat(),
        "portfolio": value,
        "benchmark": bench,
        "is_annualized": annualized,
        "partial": list(row.partial),
        "cash_default": _cash(row),
        "refusal": _refusal(refusal),
    }


# ── the months ──────────────────────────────────────────────────────────────


def _monthly(
    title: str, table: PeriodTable, grid: tuple[GridRow, ...], basis: Basis
) -> tuple[Chart, dict[str, Any]]:
    opening = table.fiscal_year_end.month % 12 + 1
    columns = tuple(
        date(2000, (opening - 1 + index) % 12 + 1, 1).strftime("%b") for index in range(12)
    )
    rows: list[HeatRow] = []
    data: list[dict[str, Any]] = []
    reasons: dict[str, str] = {}
    year_notes: list[str] = []
    partial = False
    for found in grid:
        row = found.row
        cells: list[HeatCell | None] = []
        cell_data: list[dict[str, Any] | None] = []
        for cell in found.months:
            if cell is None:
                cells.append(None)
                cell_data.append(None)
                continue
            mark = _PARTIAL_MARK if cell.partial else ""
            partial = partial or bool(cell.partial)
            if cell.value is None and cell.refusal is not None:
                reasons.setdefault(cell.refusal.message, f"{cell.first:%B %Y}")
            cells.append(HeatCell(cell.value, mark, refused=cell.value is None))
            cell_data.append(
                {
                    "month": f"{cell.first:%Y-%m}",
                    "return": cell.value,
                    "partial": list(cell.partial),
                    "refusal": _refusal(cell.refusal),
                }
            )
        year = row.result.return_for(basis) if row.result is not None else None
        if row.refusal is not None:
            year_notes.append(
                f"{row.window.label}: no return for the year, {row.refusal.message}."
            )
        label = row.window.label
        if row.window.kind is PeriodKind.YEAR_TO_DATE:
            label = "YTD"
        total_mark = _PARTIAL_MARK if row.partial else ""
        rows.append(
            HeatRow(
                label,
                tuple(cells),
                HeatCell(year, total_mark, refused=year is None),
            )
        )
        data.append(
            {
                "label": row.window.label,
                "year_return": year,
                "year_refusal": _refusal(row.refusal),
                "months": cell_data,
            }
        )
    notes: list[str] = []
    if partial:
        notes.append(f"{_PARTIAL_MARK} Partial: the track record began or ended inside it.")
    for message, month in reasons.items():
        notes.append(f"Hatched, from {month}: no return, {message}.")
    notes.extend(year_notes)
    notes.append(
        "The year's column is pert periods' return for the fiscal year, or the year to "
        f"date to {table.through.isoformat()}, cumulative; it is not recomputed from the "
        "cells."
    )
    notes.append(_ROUNDING_NOTE)
    notes.append(_source("pert risk's months and pert periods."))
    chart = Heatmap(
        frame=Frame(
            title=title,
            subtitle=(
                f"Time-weighted, {_label(basis)}, by fiscal year ending "
                f"{table.fiscal_year_end} · blue a gain, red a loss"
            ),
            notes=tuple(notes),
            description=(
                f"Each calendar month's time-weighted return at {_label(basis)}, by fiscal "
                "year, with the year's own return."
            ),
        ),
        columns=columns,
        total_header="Year",
        rows=tuple(rows),
    )
    return chart, {"basis": str(basis), "columns": list(columns), "rows": data}


# ── allocation ──────────────────────────────────────────────────────────────

_STATUS = {
    "inside": "inside its band",
    "above": "above its band",
    "below": "below its band",
    "no_target": "no target",
}


def _allocation(title: str, report: DriftReport) -> tuple[Chart, dict[str, Any]]:
    rows = tuple(
        BulletRow(
            label=found.asset_class.replace("_", " "),
            value=found.weight,
            target=found.target,
            band=found.band,
            status=_STATUS.get(found.status, found.status),
            alert=found.status in ("above", "below"),
        )
        for found in report.classes
    )
    notes = [
        "Bands are absolute, either side of the target; a weight exactly on an edge is "
        "inside. The status is pt allocation drift's."
    ]
    if report.unclassified:
        names = ", ".join(sorted({item.symbol for item in report.unclassified}))
        notes.append(f"Unclassified, and counted in the total: {names}.")
    if report.unpoliced:
        notes.append(f"Held with no target in the policy: {', '.join(report.unpoliced)}.")
    notes.append(_ROUNDING_NOTE)
    notes.append(_source("pt allocation drift."))
    chart = BulletChart(
        frame=Frame(
            title=title,
            subtitle=(
                f"Market-value weights on {report.as_of.isoformat()}, against the policy from "
                f"{report.policy.effective_from.isoformat()} · band shaded, target marked"
            ),
            notes=tuple(notes),
            description=(
                "Each asset class's weight of the portfolio's market value against its "
                f"policy target and band, on {report.as_of.isoformat()}."
            ),
        ),
        rows=rows,
    )
    return chart, {
        "as_of": report.as_of.isoformat(),
        "policy_from": report.policy.effective_from.isoformat(),
        "rows": [
            {
                "asset_class": found.asset_class,
                "weight": found.weight,
                "target": found.target,
                "band": found.band,
                "status": found.status,
            }
            for found in report.classes
        ],
    }


# ── writing and reporting ───────────────────────────────────────────────────


def _refusal(error: PortableError | None) -> dict[str, Any] | None:
    return error.to_dict() if error is not None else None


def _write(out_dir: Path, drawn: list[_Drawn]) -> None:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for item in drawn:
            if item.svg is not None:
                (out_dir / f"{item.kind}.svg").write_text(
                    item.svg, encoding="utf-8", newline="\n"
                )
    except OSError as failure:
        raise PortfolioFileError(
            f"cannot write the charts to {str(out_dir)!r}: {failure.strerror or failure}",
            remedy="Name a folder you can write to with --out-dir.",
            path=str(out_dir),
        ) from None


def _result(
    drawn: list[_Drawn],
    out_dir: Path,
    basis: Basis,
    risk_basis: Basis,
    account: str | None,
    as_of: date,
    portfolio: str | None,
) -> CommandResult:
    charts: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for item in drawn:
        path = str(out_dir / f"{item.kind}.svg") if item.svg is not None else None
        encoded = item.svg.encode("utf-8") if item.svg is not None else None
        charts.append(
            {
                "kind": item.kind,
                "title": item.title,
                "file": path,
                "sha256": hashlib.sha256(encoded).hexdigest() if encoded else None,
                "bytes": len(encoded) if encoded else None,
                "refusal": _refusal(item.refusal),
                "data": item.data,
            }
        )
        rows.append(
            {
                "chart": item.kind,
                "title": item.title,
                "file": path,
                "refusal": (
                    f"{item.refusal.code}: {item.refusal.message}"
                    if item.refusal is not None
                    else None
                ),
            }
        )
    scope = account or "portfolio"
    return CommandResult(
        command="chart",
        table=Table(
            columns=(
                Column("chart", "Chart", ColumnKind.TEXT),
                Column("title", "Title", ColumnKind.TEXT),
                Column("file", "File", ColumnKind.TEXT),
                Column("refusal", "Not drawn", ColumnKind.TEXT),
            ),
            rows=tuple(rows),
            title=f"Charts, {scope}, as of {as_of.isoformat()}",
            footnotes=(
                f"Returns at {_label(basis)}; the drawdown at {_label(risk_basis)} "
                "(PORT-GIPS-F04).",
                "Each chart's plotted values, in full precision, are in --format json.",
            ),
        ),
        data={
            "level": "account" if account else "portfolio",
            "account": account,
            "basis": str(basis),
            "risk_basis": str(risk_basis),
            "out_dir": str(out_dir),
            "charts": charts,
        },
        warnings=tuple(
            f"{item.kind} not drawn: {item.refusal.message}"
            for item in drawn
            if item.refusal is not None
        ),
        as_of=as_of,
        portfolio=portfolio,
        disclaimer=GIPS_DISCLAIMER,
        schema_ref="chart-1.0.json",
        human_data=False,
    )
