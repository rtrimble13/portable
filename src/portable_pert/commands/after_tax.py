"""`pert after-tax` -- the pre-liquidation after-tax return over every period. ADR 0053.

Thin: it resolves the date and the account, calls
:func:`portable_core.services.after_tax.after_tax_table`, and lays the rows
out. Every tax, its day and its rate, and every refusal, are decided in the
service. After-tax performance is outside the GIPS standards entirely; it
follows the USIPC After-Tax Performance Standards, and every figure here is
supplemental information (``PORT-GIPS-H08``).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Any, Final

import typer

from portable_core.disclaimer import GIPS_DISCLAIMER, TAX_DISCLAIMER, WASH_SALES_NOT_DETECTED
from portable_core.domain.periods import longer_than_a_year
from portable_core.domain.returns import Basis
from portable_core.errors import PortableError
from portable_core.formatters import Column, ColumnKind, CommandResult, ReturnValue, Table
from portable_core.services.after_tax import (
    AFTER_TAX_BASIS,
    AfterTaxRow,
    AfterTaxTable,
    Taxes,
    TaxKind,
    YearFigures,
    after_tax_table,
)
from portable_pert import state
from portable_pert.commands import periods as periods_command
from portable_pert.commands.twr import ESTIMATE_HELP, estimate_limit

__all__ = [
    "AFTER_TAX_LABEL",
    "LIQUIDATION_LABEL",
    "after_tax_command",
    "after_tax_value",
    "general_notes",
    "liquidation_value",
]

_DAY: Final = timedelta(days=1)
AFTER_TAX_LABEL: Final = "After-tax, pre-liquidation"
#: ReturnValue.basis for it: not one of the GIPS bases, so it cannot be read as one.
AFTER_TAX_BASIS_NAME: Final = "after_tax_pre_liquidation"
LIQUIDATION_LABEL: Final = "After-tax, mark-to-liquidation"
LIQUIDATION_BASIS_NAME: Final = "after_tax_mark_to_liquidation"

METHOD_NOTE: Final = (
    "After-tax, pre-liquidation: the net-of-fees time-weighted return with each "
    "period's realized taxes deducted, by the USIPC After-Tax Performance Standards' "
    "daily valuation and Modified Dietz methods (A.1.a), each tax in the period of "
    "its event (A.1.b). The after-tax returns shown are subject to the limitations "
    "of the specific calculation methodology applied."
)
SUPPLEMENTAL_NOTE: Final = (
    "Supplemental information (PORT-GIPS-H08): after-tax performance is outside the "
    "GIPS standards, which removed it at the 2010 edition, and follows the USIPC "
    "After-Tax Performance Standards (revised 2011)."
)
EVENTS_NOTE: Final = (
    "Taxed: realized gains and losses on the trade date, at the tax `pt tax` "
    "estimates, losses credited in full (A.1.h); dividends on the ex-date, qualified "
    "or ordinary as recorded, or where the row does not say, by the share its "
    "instrument declares qualified (ADR 0055); fund gain distributions by their term; "
    "bond interest "
    "as it accrues, less its declared exemption (A.1.c); interest on cash when "
    "credited, in full. Return of capital is not taxed: it reduces basis."
)
LIMITS_NOTE: Final = (
    "Not modelled: the capital-loss limitation and its carryforward, which the "
    "standard sets aside (A.1.h); bond premium amortization and discount accretion "
    "(B.1.c); foreign tax credits; the tax on a withdrawal from a sheltered account. "
    "Investment management fees are treated as not deductible. Dividends are taxed in "
    "full unless the instrument's tax character declares an exemption. No after-tax "
    "benchmark is shown beside these returns."
)


LIQUIDATION_EMBEDDED: Final = (
    "every open lot in a taxable account sold that day, through the sale path's own "
    "arithmetic, at the account's rate in force for the holding period the lot would then "
    "have, a loss credited in full (A.1.h)"
)
LIQUIDATION_FLOWS: Final = "cash at face; a month holding securities moved in kind is refused"
LIQUIDATION_WASH: Final = "none applied to the hypothetical sale"
LIQUIDATION_SHELTERED: Final = "liquidation value is market value: no tax is owed inside"
LIQUIDATION_NOTE: Final = (
    "After-tax, mark-to-liquidation, in addition to the pre-liquidation return (B.3.a): "
    "A.1.a's Modified Dietz formula with liquidation values in place of market values, "
    "taken from one month end to the next and linked. A liquidation value is the market "
    "value less the tax on "
    + LIQUIDATION_EMBEDDED
    + "; wash sales: "
    + LIQUIDATION_WASH
    + "; flows: "
    + LIQUIDATION_FLOWS
    + "; a tax-deferred or tax-exempt account's "
    + LIQUIDATION_SHELTERED
    + ". Month ends are enough for a figure shown in addition, "
    "and because it is measured monthly it differs from the daily pre-liquidation return "
    "by method as well as by the tax not yet realized. It can exceed the pre-liquidation "
    "return: the smaller liquidation value it is divided by can outweigh the larger tax."
)

DEVIATION_NOTE: Final = (
    "Three-year standard deviation (A.4.h): the sample deviation of 36 consecutive "
    "calendar-month returns, annualized by sqrt(12), over the months `pert risk` "
    "counts, each month taken after tax; a month whose after-tax return cannot be "
    "stated ends the run. Beside it, the same months net of fees before tax, and the "
    "benchmark's. The benchmark is the before-tax total-return index: no after-tax "
    "benchmark is computed. Every figure here is net of fees, the after-tax return's "
    "own basis, not `pert risk`'s gross-of-fees default."
)


def after_tax_command(
    end: Annotated[
        str | None, typer.Option("--to", help="The day every period ends. Default: --as-of.")
    ] = None,
    account: Annotated[
        str | None,
        typer.Option("--account", "-a", help="One account. Default: the whole portfolio."),
    ] = None,
    estimate: Annotated[
        str | None, typer.Option("--estimate", metavar="MAX_SHARE", help=ESTIMATE_HELP)
    ] = None,
) -> None:
    """The after-tax return over every period, pre-liquidation and mark-to-liquidation.

    The USIPC After-Tax Performance Standards' method: the net-of-fees
    time-weighted return with each period's realized taxes deducted, each on
    the day of its event, at the account's rate in force that day. Realized
    losses are credited in full. Tax-deferred and tax-exempt accounts owe
    nothing inside them. A period whose tax cannot be stated -- no rate
    schedule, a dividend of unknown character, interest whose exemption is
    not declared -- is empty with its reason, never zero.

    In addition, the mark-to-liquidation return: the same formula with each
    month end's value less the tax every open lot in a taxable account would
    owe if sold that day.

    Beside them, at each fiscal year end: unrealized gains as a share of value,
    the dollar-weighted tax rate on ordinary income, and, in a year of net
    realized losses, the benefit of harvesting them. Not tax advice.
    """

    def action() -> CommandResult:
        limit = estimate_limit(estimate)
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        through = state.resolve_date(end, ctx, what="--to")
        target = repos.accounts.resolve(account) if account else None
        table = after_tax_table(
            repos,
            through=through,
            account=target,
            staleness_days=int(ctx.config.get("staleness_tolerance_days", 5)),
            estimate=limit,
            liquidation=True,
        )
        return _render(table, portfolio=ctx.portfolio_name())

    state.dispatch(action)


# ── values ───────────────────────────────────────────────────────────────────


def after_tax_value(row: AfterTaxRow, *, annualized: bool) -> ReturnValue | None:
    """The row's after-tax return, cumulative or annualized, labelled supplemental."""
    if row.found is None or row.row.result is None:
        return None
    value = row.annualized if annualized else row.found.value
    if value is None:
        return None
    result = row.row.result
    return ReturnValue(
        value=value,
        method="twr",
        basis=AFTER_TAX_BASIS_NAME,
        period_start=result.start - _DAY,
        period_end=result.end,
        is_annualized=annualized,
        is_supplemental=True,
        is_estimated=result.is_estimated,
        label=AFTER_TAX_LABEL,
    )


def liquidation_value(row: AfterTaxRow, *, annualized: bool) -> ReturnValue | None:
    """The row's mark-to-liquidation return, cumulative or annualized, labelled supplemental."""
    if row.liquidation is None or row.row.result is None:
        return None
    value = row.liquidation_annualized if annualized else row.liquidation.value
    if value is None:
        return None
    result = row.row.result
    return ReturnValue(
        value=value,
        method="twr",
        basis=LIQUIDATION_BASIS_NAME,
        period_start=result.start - _DAY,
        period_end=result.end,
        is_annualized=annualized,
        is_supplemental=True,
        is_estimated=False,
        label=LIQUIDATION_LABEL,
    )


def _shown_liquidation(row: AfterTaxRow) -> ReturnValue | None:
    result = row.row.result
    if result is None:
        return None
    longer = longer_than_a_year(result.start - _DAY, result.end)
    return liquidation_value(row, annualized=longer and row.liquidation_annualized is not None)


def _shown(row: AfterTaxRow) -> tuple[ReturnValue | None, ReturnValue | None]:
    """One return per row, after tax and before: annualized only over more than a year."""
    result = row.row.result
    if result is None:
        return None, None
    longer = longer_than_a_year(result.start - _DAY, result.end)
    before_annual = next(
        (entry.value for entry in row.row.annualized if entry.basis is AFTER_TAX_BASIS), None
    )
    before = periods_command._value(
        row.row,
        AFTER_TAX_BASIS,
        before_annual
        if longer and before_annual is not None
        else result.return_for(Basis.NET_OF_FEES),
        annualized=longer and before_annual is not None,
    )
    return after_tax_value(row, annualized=longer and row.annualized is not None), before


def _deviation_marks(year: YearFigures) -> list[str]:
    """Why a three-year figure is missing, once per distinct reason."""
    found = year.deviation
    marks: list[str] = []
    for what, refusal in (
        ("no three-year standard deviation", found.after_tax_refusal),
        ("no benchmark standard deviation", found.benchmark_refusal),
    ):
        if refusal is None or refusal.code == "PT-E-BENCHMARK-PORTFOLIO-ONLY":
            continue
        text = f"{year.label}, {what}: {refusal.message}."
        if all(refusal.message not in mark for mark in marks):
            marks.append(text)
    return marks


def _by_kind(row: AfterTaxRow) -> dict[str, Decimal]:
    found: dict[str, Decimal] = {}
    if row.found is not None:
        for event in row.found.events:
            found[str(event.kind)] = found.get(str(event.kind), Decimal(0)) + event.tax
    return {kind: found[kind] for kind in sorted(found)}


def _refusal(error: PortableError | None) -> dict[str, Any] | None:
    return error.to_dict() if error is not None else None


# ── notes ────────────────────────────────────────────────────────────────────


def general_notes(table: AfterTaxTable) -> list[str]:
    """What every reader of an after-tax figure needs, generated from the table."""
    notes = [SUPPLEMENTAL_NOTE, METHOD_NOTE, EVENTS_NOTE]
    if table.liquidation:
        notes.append(LIQUIDATION_NOTE)
    for account, schedules in table.rates:
        parts = [
            f"from {s.effective_from.isoformat()}: short-term {s.short_term_federal}, "
            f"long-term {s.long_term_federal}"
            + (f", qualified dividends {s.qualified_dividend}" if s.qualified_dividend else "")
            + f", state {s.state}, NIIT {s.niit}"
            for s in schedules
        ]
        notes.append(
            f"Rates for {account.name}: the owner's own effective-dated schedules, the "
            "anticipated tax rates of A.1.e, combined as federal + state + NIIT, "
            "each event at the schedule in force that day (A.1.f): "
            + "; ".join(parts)
            + f". Lot relief: {account.default_relief_method} by default, per trade "
            "where chosen (A.3.c)."
        )
    if not table.rates:
        notes.append("No account here is taxable: there is no tax to deduct.")
    if table.found.sheltered:
        notes.append(
            ", ".join(table.found.sheltered)
            + ": tax-deferred or tax-exempt, so no tax is deducted inside them, and the "
            "tax on a withdrawal is not modelled."
        )
    notes.extend(declared_notes(table.found))
    notes.append(LIMITS_NOTE)
    notes.append(TAX_DISCLAIMER)
    notes.append("Wash sales not detected: " + "; ".join(WASH_SALES_NOT_DETECTED) + ".")
    return notes


def declared_notes(found: Taxes) -> list[str]:
    """Which dividends were taxed by a declared character, not their row's (ADR 0055 §4).

    One line per share and source, naming every payer taxed by it, so a
    character the owner decided is never read as one the 1099-DIV stated.
    """
    groups: dict[tuple[Decimal, str], list[str]] = {}
    for symbol, character in found.declared:
        names = groups.setdefault((character.qualified_share, character.source), [])
        if symbol not in names:
            names.append(symbol)
    notes = []
    for (share, source), symbols in sorted(groups.items(), key=lambda g: (g[0][0], g[0][1])):
        if share == 0:
            described = "none of it qualified"
        elif share == 1:
            described = "all of it qualified"
        else:
            described = f"{share} of each dividend qualified"
        notes.append(
            "Dividends whose ledger row does not say whether they are qualified are "
            f"taxed by their instrument's declared character (ADR 0055): {described}, "
            f"from '{source}', for " + ", ".join(sorted(symbols)) + "."
        )
    return notes


# ── the table ────────────────────────────────────────────────────────────────


def _render(table: AfterTaxTable, *, portfolio: str | None) -> CommandResult:
    marks: list[str] = []

    def mark(text: str) -> str:
        marks.append(text)
        return f" [{len(marks)}]"

    rows = []
    for row in table.rows:
        result = row.row.result
        label = row.row.window.label
        if row.refusal is not None:
            label += mark(f"{row.row.window.label}: {row.refusal.message}.")
        elif row.liquidation_refusal is not None:
            label += mark(
                f"{row.row.window.label}, mark-to-liquidation: "
                f"{row.liquidation_refusal.message}."
            )
        after, before = _shown(row)
        rows.append(
            {
                "period": label,
                "from": result.start if result else row.row.window.first,
                "to": result.end if result else row.row.window.through,
                "after_tax": after,
                "liquidation": _shown_liquidation(row),
                "before_tax": before,
                "taxes": row.found.realized_taxes if row.found else None,
                "ending_value": row.row.ending_value,
            }
        )
    years = Table(
        columns=(
            Column("year", "Year"),
            Column("unrealized", "Unrealized gains, taxable", ColumnKind.MONEY),
            Column("share", "Share of value", ColumnKind.RATE),
            Column("ordinary", "Tax rate on ordinary income", ColumnKind.RATE),
            Column("harvesting", "Tax-loss harvesting benefit", ColumnKind.RATE),
            Column("deviation", "Std dev, 3 yr, after tax", ColumnKind.RATE),
            Column("before_deviation", "Std dev, before tax", ColumnKind.RATE),
            Column("benchmark_deviation", "Benchmark std dev", ColumnKind.RATE),
        ),
        rows=tuple(
            {
                "year": y.label
                + (
                    mark(f"{y.label}: {y.unrealized_refusal.message}.")
                    if y.unrealized_refusal
                    else ""
                )
                + "".join(mark(text) for text in _deviation_marks(y)),
                "unrealized": y.unrealized_gains,
                "share": y.unrealized_share,
                "ordinary": y.ordinary_income_rate,
                "harvesting": y.harvesting_benefit,
                "deviation": y.deviation.after_tax,
                "before_deviation": y.deviation.before_tax,
                "benchmark_deviation": y.deviation.benchmark,
            }
            for y in table.years
        ),
        title="At each fiscal year end",
        footnotes=(
            "Unrealized gains in taxable accounts as a share of the value (A.4.e); the "
            "dollar-weighted tax rate on interest and non-qualified dividends (A.4.f); "
            "and, in a year whose realized losses exceed its realized gains, the tax "
            "value of the net losses over the average of the beginning and ending "
            "values (B.3.b). Empty where a figure does not apply, never zero.",
            DEVIATION_NOTE,
            *table.benchmark_disclosures,
        ),
    )
    scope = table.periods.account or "portfolio"
    return CommandResult(
        command="after-tax",
        table=Table(
            columns=(
                Column("period", "Period", ColumnKind.TEXT),
                Column("from", "From", ColumnKind.DATE),
                Column("to", "To", ColumnKind.DATE),
                Column("after_tax", AFTER_TAX_LABEL, ColumnKind.RETURN),
                Column("liquidation", LIQUIDATION_LABEL, ColumnKind.RETURN),
                Column("before_tax", "Net-of-fees, before tax", ColumnKind.RETURN),
                Column("taxes", "Realized taxes", ColumnKind.MONEY),
                Column("ending_value", "Ending value", ColumnKind.MONEY),
            ),
            rows=tuple(rows),
            title=(
                f"After-tax returns (supplemental), {scope}, through "
                f"{table.periods.through.isoformat()}: annualized over more than a "
                "year, otherwise cumulative"
            ),
            footnotes=(*general_notes(table), *(f"[{n}] {t}" for n, t in enumerate(marks, 1))),
        ),
        sections=(years,),
        data=_data(table),
        human_data=False,
        warnings=tuple(
            f"{row.row.window.label}: {row.refusal.code}: {row.refusal.message}"
            for row in table.rows
            if row.refusal is not None and row.row.result is not None
        ),
        as_of=table.periods.through,
        portfolio=portfolio,
        disclaimer=GIPS_DISCLAIMER,
        schema_ref="after-tax-1.2.json",
    )


# ── JSON ─────────────────────────────────────────────────────────────────────


def row_data(row: AfterTaxRow, *, liquidation: bool = False) -> dict[str, Any]:
    """One row as `after-tax-1.0` states it; with *liquidation*, as 1.2 does."""
    result = row.row.result
    found = {
        "label": row.row.window.label,
        "kind": str(row.row.window.kind),
        "requested": {
            "from": row.row.window.first.isoformat(),
            "to": row.row.window.through.isoformat(),
        },
        "start": result.start.isoformat() if result else None,
        "end": result.end.isoformat() if result else None,
        "after_tax": {
            "cumulative": after_tax_value(row, annualized=False),
            "annualized": after_tax_value(row, annualized=True),
        }
        if row.found is not None
        else None,
        "before_tax_cumulative": (
            periods_command._value(
                row.row, AFTER_TAX_BASIS, result.return_for(AFTER_TAX_BASIS), annualized=False
            )
            if result is not None
            else None
        ),
        "realized_taxes": row.found.realized_taxes if row.found else None,
        "taxes_by_kind": _by_kind(row) if row.found else None,
        "ending_value": row.row.ending_value,
        "refusal": _refusal(row.refusal),
    }
    if liquidation:
        found["mark_to_liquidation"] = (
            {
                "cumulative": liquidation_value(row, annualized=False),
                "annualized": liquidation_value(row, annualized=True),
            }
            if row.liquidation is not None
            else None
        )
        found["mark_to_liquidation_refusal"] = _refusal(row.liquidation_refusal)
    return found


def _data(table: AfterTaxTable) -> dict[str, Any]:
    return {
        "level": str(table.periods.level),
        "account": table.periods.account,
        "through": table.periods.through.isoformat(),
        "method": "pre_liquidation",
        "standard": "USIPC After-Tax Performance Standards (revised 2011)",
        "before_tax_basis": str(AFTER_TAX_BASIS),
        "rate_combination": "federal + state + niit",
        "tax_kinds": [str(kind) for kind in TaxKind],
        "summary": [row_data(row, liquidation=table.liquidation) for row in table.summary],
        "fiscal_years": [
            row_data(row, liquidation=table.liquidation) for row in table.fiscal_years
        ],
        "years": [
            {
                "label": y.label,
                "year_end": y.year_end.isoformat(),
                "unrealized_gains": y.unrealized_gains,
                "unrealized_share": y.unrealized_share,
                "unrealized_refusal": _refusal(y.unrealized_refusal),
                "ordinary_income_rate": y.ordinary_income_rate,
                "harvesting_benefit": y.harvesting_benefit,
                "deviation": {
                    "after_tax": y.deviation.after_tax,
                    "after_tax_refusal": _refusal(y.deviation.after_tax_refusal),
                    "before_tax": y.deviation.before_tax,
                    "before_tax_refusal": _refusal(y.deviation.before_tax_refusal),
                    "benchmark": y.deviation.benchmark,
                    "benchmark_refusal": _refusal(y.deviation.benchmark_refusal),
                    "months": y.deviation.months,
                    "is_estimated": y.deviation.is_estimated,
                },
            }
            for y in table.years
        ],
        "rates": [
            {
                "account": account.name,
                "relief_method": str(account.default_relief_method),
                "schedules": [
                    {
                        "effective_from": s.effective_from.isoformat(),
                        "short_term_federal": s.short_term_federal,
                        "long_term_federal": s.long_term_federal,
                        "qualified_dividend": s.qualified_dividend,
                        "state": s.state,
                        "niit": s.niit,
                    }
                    for s in schedules
                ],
            }
            for account, schedules in table.rates
        ],
        "sheltered_accounts": list(table.found.sheltered),
        "deviation": {
            "statistic": "sample",
            "periodicity": "monthly",
            "months": 36,
            "annualized_by": "sqrt(12)",
            "basis": str(AFTER_TAX_BASIS),
            "benchmark": "the before-tax total-return index; no after-tax benchmark",
        },
        "benchmark_disclosures": list(table.benchmark_disclosures),
        "mark_to_liquidation": {
            "valuation": "month_end",
            "formula": "modified_dietz_linked",
            "embedded_tax": LIQUIDATION_EMBEDDED,
            "flows": LIQUIDATION_FLOWS,
            "wash_sales": LIQUIDATION_WASH,
            "sheltered": LIQUIDATION_SHELTERED,
            "basis": str(AFTER_TAX_BASIS),
        },
        "notes": general_notes(table),
        "tax_disclaimer": TAX_DISCLAIMER,
        "wash_sales_not_detected": list(WASH_SALES_NOT_DETECTED),
    }
