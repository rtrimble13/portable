"""`pert summary` -- one page: returns beside the benchmark, risk, allocation. ADR 0052.

Thin twice over. The figures are the services' (:mod:`portable_core.services.summary`
calls the ones every command calls), and each section is laid out by the
command that owns it: `pert periods`, `pert risk` and `pert mwr` render their
own tables and notes here. So a row on this page is the row its command
prints, with the same labels, marks and notes.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Any

import typer

from portable_core.disclaimer import GIPS_DISCLAIMER, TAX_DISCLAIMER, WASH_SALES_NOT_DETECTED
from portable_core.domain.periods import years
from portable_core.domain.returns import BASES, Basis
from portable_core.errors import PortableError, UsageError
from portable_core.formatters import (
    Column,
    ColumnKind,
    CommandResult,
    OutputFormat,
    ReturnValue,
    Table,
)
from portable_core.formatters.numbers import money
from portable_core.services.allocation import DriftReport
from portable_core.services.periods import PeriodRow
from portable_core.services.summary import Level5, Summary, summary
from portable_pert import state
from portable_pert.commands import after_tax as after_tax_command
from portable_pert.commands import mwr as mwr_command
from portable_pert.commands import periods as periods_command
from portable_pert.commands import risk as risk_command
from portable_pert.commands.twr import BASIS_LABELS, ESTIMATE_HELP, estimate_limit

__all__ = ["summary_command"]

_DAY = timedelta(days=1)

LEVEL5_NOTE = (
    "Level 5: valued on unobservable inputs, or at zero for want of a market price "
    "(ADR 0028). Shown even at 0%, which is information, where a missing row is not "
    "(PORT-GIPS-H05)."
)
SUPPLEMENTAL_NOTE = (
    "Supplemental information (PORT-GIPS-H08): net of all costs deducts every cost, "
    "administrative ones included. It is not one of the return bases GIPS recognises, "
    "and is kept apart from them. `pert after-tax` gives the after-tax return over "
    "every period, with its taxes by kind and each year's disclosures."
)
PAGE_NOTE = (
    "Each section is what its own command gives on the same date: `pert periods`, "
    "`pert risk`, `pt allocation drift`, `pert mwr` and `pert after-tax`. Each note "
    "is printed once, under the first section that carries it."
)


def summary_command(
    basis: Annotated[
        str,
        typer.Option(
            "--basis",
            help="The returns section's basis: net_of_fees (the default), "
            "net_of_external_costs_only or gross_of_fees.",
        ),
    ] = str(Basis.NET_OF_FEES),
    risk_basis: Annotated[
        str,
        typer.Option(
            "--risk-basis",
            help="The risk section's basis: gross_of_fees (the default, PORT-GIPS-F04), "
            "net_of_external_costs_only, net_of_fees or net_of_all_costs.",
        ),
    ] = str(Basis.GROSS_OF_FEES),
    account: Annotated[
        str | None,
        typer.Option("--account", "-a", help="Refused: the summary is the portfolio's."),
    ] = None,
    estimate: Annotated[
        str | None, typer.Option("--estimate", metavar="MAX_SHARE", help=ESTIMATE_HELP)
    ] = None,
) -> None:
    """One page: returns beside the benchmark, risk, allocation, valuation, MWR.

    The portfolio's, as of --as-of. Returns are net-of-fees by default and risk
    gross-of-fees, each section naming its basis and its last day. One return
    per period: annualized over more than a year, otherwise cumulative. A section that
    cannot be computed keeps its place with its reason; only the returns
    section refuses the page. Each note is printed once. `table` and
    `markdown` give the page and `json` every section; `csv` is refused.
    """

    def action() -> CommandResult:
        limit = estimate_limit(estimate)
        ctx = state.with_portfolio()
        if account is not None:
            raise UsageError(
                "the summary is the portfolio's, and --account names one account",
                remedy=(
                    "An account has no benchmark and no allocation policy. `pert periods "
                    "--account` and `pert risk --account` give an account's figures."
                ),
                account=account,
            )
        if ctx.options.output_format is OutputFormat.CSV:
            raise UsageError(
                "the summary is several tables, and CSV holds one",
                remedy="Use --format json for every section, or each section's own command.",
            )
        shown = _basis(
            basis, "--basis", allowed=tuple(b for b in BASES if b is not Basis.NET_OF_ALL_COSTS)
        )
        risky = _basis(risk_basis, "--risk-basis", allowed=BASES)
        repos = ctx.require_portfolio()
        found = summary(
            repos,
            as_of=ctx.as_of,
            staleness_days=int(ctx.config.get("staleness_tolerance_days", 5)),
            risk_basis=risky,
            estimate=limit,
        )
        return _render(found, shown, portfolio=ctx.portfolio_name())

    state.dispatch(action)


def _basis(text: str, flag: str, *, allowed: tuple[Basis, ...]) -> Basis:
    try:
        chosen = Basis(text)
    except ValueError:
        chosen = None
    if chosen not in allowed:
        raise UsageError(
            f"{flag} must be one of {', '.join(str(b) for b in allowed)}, got {text!r}",
            value=text,
        )
    assert chosen is not None
    return chosen


# ── the page ─────────────────────────────────────────────────────────────────


def _render(found: Summary, shown: Basis, *, portfolio: str | None) -> CommandResult:
    periods = periods_command._render(found.periods, shown, portfolio=portfolio)
    sections: list[Table] = [_returns(periods.table, shown, found)]
    warnings: list[str] = list(periods.warnings)
    data: dict[str, Any] = {
        "as_of": found.as_of.isoformat(),
        "level": "portfolio",
        "returns": {"basis": str(shown), **periods.data},
    }

    if found.risk is not None:
        risk = risk_command._render(found.risk, portfolio=portfolio)
        assert risk.table is not None
        sections.append(risk.table)
        warnings.extend(risk.warnings)
        data["risk"] = risk_command._data(found.risk)
    else:
        sections.append(_refused("Risk", found.risk_refusal))
        data["risk"] = None
    data["risk_refusal"] = _error(found.risk_refusal)

    sections.append(_allocation(found))
    warnings.extend(found.allocation_warnings)
    data["allocation"] = _allocation_data(found.allocation)
    data["allocation_refusal"] = _error(found.allocation_refusal)

    sections.append(_valuation(found.level5))
    data["valuation"] = [
        {
            "label": entry.label,
            "on": entry.on.isoformat() if entry.on else None,
            "value": entry.value,
            "share": entry.share,
            "refusal": _error(entry.refusal),
        }
        for entry in found.level5
    ]

    sections.append(_money_weighted(found, shown))
    data["money_weighted"] = _money_weighted_data(found, shown)
    data["money_weighted_refusal"] = _error(found.mwr_refusal)

    supplemental, rows = _supplemental(found)
    sections.append(supplemental)
    data["supplemental"] = {"basis": str(Basis.NET_OF_ALL_COSTS), "rows": rows}
    data["after_tax"] = _after_tax_data(found)
    data["after_tax_refusal"] = _error(found.after_tax_refusal)

    deduplicated = _once(sections)
    data["notes"] = [note for table in deduplicated for note in table.footnotes]
    return CommandResult(
        command="summary",
        sections=tuple(deduplicated),
        notes=(PAGE_NOTE,),
        data=data,
        human_data=False,
        warnings=tuple(dict.fromkeys(warnings)),
        as_of=found.as_of,
        portfolio=portfolio,
        disclaimer=GIPS_DISCLAIMER,
        schema_ref="summary-1.3.json",
    )


def _once(sections: list[Table]) -> list[Table]:
    """Each note printed once, under the first section that carries it. ADR 0052 §5."""
    seen: set[str] = set()
    kept: list[Table] = []
    for table in sections:
        notes = tuple(note for note in table.footnotes if note not in seen)
        seen.update(notes)
        kept.append(
            Table(columns=table.columns, rows=table.rows, title=table.title, footnotes=notes)
        )
    return kept


def _error(error: PortableError | None) -> dict[str, Any] | None:
    return error.to_dict() if error is not None else None


def _refused(title: str, error: PortableError | None) -> Table:
    """A section that could not be computed keeps its place, with why. ADR 0052 §3."""
    message = error.message if error is not None else "not computed"
    code = f" ({error.code})" if error is not None else ""
    return Table(
        columns=(Column("reason", "Not shown", ColumnKind.TEXT),),
        rows=({"reason": f"{message}{code}"},),
        title=f"{title}: not shown",
        footnotes=(error.remedy,) if error is not None and error.remedy else (),
    )


# ── returns ──────────────────────────────────────────────────────────────────


def _returns(table: Table | None, shown: Basis, found: Summary) -> Table:
    """`pert periods`' rows, one return each: annualized from a year, cumulative under it."""
    assert table is not None
    rows = []
    for row in table.rows:
        annual = _longer_than_a_year(row.get("annualized"))
        rows.append(
            {
                "period": row["period"],
                "from": row["from"],
                "to": row["to"],
                "return": row["annualized"] if annual else row["cumulative"],
                "benchmark": row["benchmark_annualized"] if annual else row["benchmark"],
                "active": row["active_annualized"] if annual else row["active"],
                "ending_value": row["ending_value"],
                "accounts": row["accounts"],
            }
        )
    label = BASIS_LABELS[shown]
    return Table(
        columns=(
            Column("period", "Period", ColumnKind.TEXT),
            Column("from", "From", ColumnKind.DATE),
            Column("to", "To", ColumnKind.DATE),
            Column("return", f"{label}", ColumnKind.RETURN),
            Column("benchmark", "Benchmark", ColumnKind.RETURN),
            Column("active", "Active (arithmetic)", ColumnKind.RETURN),
            Column("ending_value", "Ending value", ColumnKind.MONEY),
            Column("accounts", "Accounts", ColumnKind.INTEGER),
        ),
        rows=tuple(rows),
        title=(
            f"Returns, {label.lower()}, through {found.as_of.isoformat()}: annualized over "
            "more than a year, otherwise cumulative"
        ),
        footnotes=table.footnotes,
    )


def _longer_than_a_year(value: ReturnValue | None) -> bool:
    """Whether *value* is an annualized rate over more than one year.

    Over exactly one year the annualized rate is the cumulative return
    (ADR 0045 §5), so the row shows it as what it is: a year's return, not
    an annualized one. ADR 0052, as built.
    """
    if value is None:
        return False
    length = years(value.period_start, value.period_end)
    return (length.whole, length.days) != (1, 0)


# ── allocation ───────────────────────────────────────────────────────────────


def _allocation(found: Summary) -> Table:
    report = found.allocation
    if report is None:
        return _refused("Allocation", found.allocation_refusal)
    notes = []
    if report.unclassified:
        notes.append(
            "Unclassified, counted in the total and in no class: "
            + ", ".join(f"{u.symbol} ({u.account})" for u in report.unclassified)
            + "."
        )
    if report.unpoliced:
        notes.append("Held, with no target in the policy: " + ", ".join(report.unpoliced) + ".")
    if report.carried:
        notes.append(
            f"ESTIMATED: {len(report.carried)} holding(s) valued at a carried price (ADR 0044)."
        )
    outside = [c.asset_class for c in report.classes if c.status in ("above", "below")]
    notes.append(
        "Outside its band: " + ", ".join(outside) + "."
        if outside
        else "Every class with a target is inside its band."
    )
    return Table(
        columns=(
            Column("asset_class", "Class"),
            Column("target", "Target", ColumnKind.RATE),
            Column("band", "Band ±", ColumnKind.RATE),
            Column("weight", "Weight", ColumnKind.RATE),
            Column("difference", "Difference", ColumnKind.RATE),
            Column("status", "Status"),
        ),
        rows=tuple(
            {
                "asset_class": c.asset_class,
                "target": c.target,
                "band": c.band,
                "weight": c.weight,
                "difference": c.difference,
                "status": c.status,
            }
            for c in report.classes
        ),
        title=(
            f"Allocation on {report.as_of.isoformat()}, against the policy from "
            f"{report.policy.effective_from.isoformat()}, of {money(report.total)} at "
            "market value"
        ),
        footnotes=tuple(notes),
    )


def _allocation_data(report: DriftReport | None) -> dict[str, Any] | None:
    if report is None:
        return None
    return {
        "as_of": report.as_of.isoformat(),
        "policy_effective_from": report.policy.effective_from.isoformat(),
        "total_market_value": report.total,
        "is_estimated": bool(report.carried),
        "classes": [
            {
                "asset_class": c.asset_class,
                "target": c.target,
                "band": c.band,
                "value": c.value,
                "weight": c.weight,
                "difference": c.difference,
                "status": c.status,
            }
            for c in report.classes
        ],
        "unclassified": [
            {"account": u.account, "symbol": u.symbol, "value": u.value, "weight": u.weight}
            for u in report.unclassified
        ],
    }


# ── valuation ────────────────────────────────────────────────────────────────


def _valuation(entries: tuple[Level5, ...]) -> Table:
    notes = [LEVEL5_NOTE]
    rows = []
    for entry in entries:
        label = entry.label
        if entry.refusal is not None:
            notes.append(f"{entry.label}: {entry.refusal.message}.")
            label += f" [{len(notes) - 1}]"
        rows.append(
            {"period": label, "on": entry.on, "value": entry.value, "share": entry.share}
        )
    return Table(
        columns=(
            Column("period", "Valued"),
            Column("on", "On", ColumnKind.DATE),
            Column("value", "Level-5 value", ColumnKind.MONEY),
            Column("share", "Share of the total", ColumnKind.RATE),
        ),
        rows=tuple(rows),
        title="Valuation: the share of value at level 5",
        footnotes=(
            notes[0],
            *(f"[{n}] {text}" for n, text in enumerate(notes[1:], 1)),
        ),
    )


# ── in addition: the money-weighted return ───────────────────────────────────


def _money_weighted(found: Summary, shown: Basis) -> Table:
    result = found.mwr
    if result is None:
        return _refused("In addition: the money-weighted return", found.mwr_refusal)
    annual = {basis: mwr_command._twr_annualized(result, basis) for basis in BASES}
    twr_value: ReturnValue | None
    if result.is_annualized:
        value, _ = annual[shown]
        twr_value = (
            mwr_command._twr_value(result, shown, value, annual=True)
            if value is not None
            else None
        )
    else:
        twr_value = mwr_command._twr_value(
            result, shown, result.twr.return_for(shown), annual=False
        )
    return Table(
        columns=(
            Column("basis", "Basis"),
            Column("mwr", "Money-weighted", ColumnKind.RETURN),
            Column("twr", "Time-weighted, the same days", ColumnKind.RETURN),
        ),
        rows=(
            {
                "basis": BASIS_LABELS[shown],
                "mwr": mwr_command._mwr_value(result, shown),
                "twr": twr_value,
            },
        ),
        title=(
            f"In addition: the money-weighted return since inception, "
            f"{result.start.isoformat()} to {result.end.isoformat()}"
        ),
        footnotes=mwr_command._notes(result, annual),
    )


def _money_weighted_data(found: Summary, shown: Basis) -> dict[str, Any] | None:
    result = found.mwr
    if result is None:
        return None
    twr_annual, _ = mwr_command._twr_annualized(result, shown)
    return {
        "from": result.start.isoformat(),
        "to": result.end.isoformat(),
        "is_since_inception": result.since_inception,
        "is_annualized": result.is_annualized,
        "basis": str(shown),
        "mwr": mwr_command._mwr_value(result, shown),
        "twr": (
            mwr_command._twr_value(result, shown, twr_annual, annual=True)
            if result.is_annualized and twr_annual is not None
            else mwr_command._twr_value(
                result, shown, result.twr.return_for(shown), annual=False
            )
        ),
    }


# ── supplemental information ─────────────────────────────────────────────────


def _supplemental_rows(found: Summary) -> list[PeriodRow]:
    """Since inception and the latest fiscal year: the rows the section shows."""
    return [
        row
        for row in (found.since_inception, found.latest_fiscal_year)
        if row is not None and row.result is not None
    ]


def _supplemental(found: Summary) -> tuple[Table, list[dict[str, Any]]]:
    """Net of all costs and after tax, since inception and the latest fiscal year.

    ADR 0052 §2, and ADR 0053 for the after-tax column: `pert after-tax`'s
    figure for the same row, or a mark and why there is none.
    """
    basis = Basis.NET_OF_ALL_COSTS
    rows: list[dict[str, Any]] = []
    marks: list[str] = []
    for row in _supplemental_rows(found):
        assert row.result is not None
        annual = next(entry for entry in row.annualized if entry.basis is basis)
        annualized = (
            periods_command._value(row, basis, annual.value, annualized=True)
            if annual.value is not None
            else None
        )
        value = (
            annualized
            if _longer_than_a_year(annualized)
            else periods_command._value(
                row, basis, row.result.return_for(basis), annualized=False
            )
        )
        label = row.window.label
        taxed = found.after_tax_of(row)
        after_tax: ReturnValue | None = None
        taxes = None
        if taxed is not None and taxed.found is not None:
            after_tax, _ = after_tax_command._shown(taxed)
            taxes = taxed.found.realized_taxes
        else:
            refusal = taxed.refusal if taxed is not None else found.after_tax_refusal
            if refusal is not None:
                marks.append(f"After tax, {label}: {refusal.message} ({refusal.code}).")
                label += f" [{len(marks)}]"
        rows.append(
            {
                "period": label,
                "from": row.result.start,
                "to": row.result.end,
                "return": value,
                "after_tax": after_tax,
                "taxes": taxes,
            }
        )
    notes: list[str] = [SUPPLEMENTAL_NOTE]
    if found.after_tax is not None:
        notes.extend(after_tax_command.general_notes(found.after_tax))
    notes.extend(f"[{n}] {text}" for n, text in enumerate(marks, 1))
    table = Table(
        columns=(
            Column("period", "Period", ColumnKind.TEXT),
            Column("from", "From", ColumnKind.DATE),
            Column("to", "To", ColumnKind.DATE),
            Column("return", "Net of all costs", ColumnKind.RETURN),
            Column("after_tax", after_tax_command.AFTER_TAX_LABEL, ColumnKind.RETURN),
            Column("taxes", "Realized taxes", ColumnKind.MONEY),
        ),
        rows=tuple(rows),
        title="Supplemental information",
        footnotes=tuple(notes),
    )
    data = [
        {
            "label": r["period"].split(" [")[0],
            "from": r["from"].isoformat(),
            "to": r["to"].isoformat(),
            "return": r["return"],
        }
        for r in rows
    ]
    return table, data


def _after_tax_data(found: Summary) -> dict[str, Any] | None:
    """`pert after-tax`'s rows for the section's periods, in its JSON form. ADR 0053."""
    if found.after_tax is None:
        return None
    rows = []
    for row in _supplemental_rows(found):
        taxed = found.after_tax_of(row)
        if taxed is None:
            continue
        shown, _ = after_tax_command._shown(taxed)
        rows.append({"shown": shown, "row": after_tax_command.row_data(taxed)})
    return {
        "method": "pre_liquidation",
        "standard": "USIPC After-Tax Performance Standards (revised 2011)",
        "before_tax_basis": str(Basis.NET_OF_FEES),
        "rows": rows,
        "sheltered_accounts": list(found.after_tax.found.sheltered),
        "tax_disclaimer": TAX_DISCLAIMER,
        "wash_sales_not_detected": list(WASH_SALES_NOT_DETECTED),
    }
