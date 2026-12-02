"""Reporting: holdings, pnl, tax, activity, cash-flows, reconcile, policy, benchmark."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import typer

from portable_core.decimals import from_text, money_context, quantize_money
from portable_core.disclaimer import BOND_TAX_NOT_COMPUTED, TAX_DISCLAIMER
from portable_core.domain.enums import BasisSource, FlowLevel, TransactionType, WashSaleStatus
from portable_core.domain.import_records import ClosedLotRecord
from portable_core.domain.models import RealizedGain, ReturnPolicy, WashSale
from portable_core.errors import GipsRefusalError, ReconciliationBreakError, ValidationError
from portable_core.errors.kinds import E_GIPS_NO_FLOW_POLICY, E_RECONCILE_BREAK
from portable_core.formatters import Column, ColumnKind, CommandResult, Table
from portable_core.importers import TabularAdapter
from portable_core.importers.source import REALIZED
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.schema import bmk as bmk_schema
from portable_core.services import (
    allocation,
    benchmarks,
    cash_flow,
    periods,
    restatement,
    risk,
    wash_sales,
)
from portable_core.services import holdings as holdings_service
from portable_core.services.reconciliation import (
    ExternalHolding,
    RealizedTieLine,
    ReconciliationService,
)
from portable_core.services.replay import effective_ledger, state_on
from portable_core.services.tax import TaxEngine, TaxSummary
from portable_core.services.valuation import PriceStatus, ValuationEngine
from portable_pt import state
from portable_pt.commands._shared import dispatch, money_arg, price_line_row, resolve_date

policy_app = typer.Typer(help="Return policy thresholds.", no_args_is_help=True)
benchmark_app = typer.Typer(help="The benchmark returns are set beside.", no_args_is_help=True)
risk_free_app = typer.Typer(
    help="The risk-free rate a Sharpe ratio is computed over (ADR 0051).", no_args_is_help=True
)

ZERO = Decimal("0.00")


# ── holdings ─────────────────────────────────────────────────────────────────


def holdings(
    account: Annotated[str | None, typer.Option("--account", "-a")] = None,
    by: Annotated[
        str,
        typer.Option("--by", help="account | position | instrument | sector | asset-class"),
    ] = "instrument",
) -> None:
    """What the portfolio holds, as of --as-of, valued as `pt mark` values it.

    Accrued interest and declared dividends are part of market value, each on
    its own line, so the total is the market value of a snapshot. A holding
    that cannot be valued leaves no total and no weight, rather than a total
    of the rest.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        accounts = [repos.accounts.resolve(account)] if account else repos.accounts.all()
        # The staleness rule `pt value` applies (PORT-GIPS-A09): a price older
        # than the tolerance values nothing, and is not carried forward.
        tolerance = int(ctx.config.get("staleness_tolerance_days", 5))
        view, replay_warnings = holdings_service.holdings_on(
            repos, accounts, ctx.as_of, staleness_tolerance_days=tolerance
        )
        if by in ("asset-class", "asset_class"):
            rows = _by_class(repos, view, ctx.as_of)
        else:
            rows = [_holding_row(view, line, None) for line in view.lines]
        rows = _group_holdings(rows, by, view)

        stale = sorted(
            {
                (gap.symbol, gap.price_date, gap.days_old)
                for gap in view.unvalued
                if gap.price_date is not None and gap.days_old is not None
            }
        )
        warnings = [
            *(_unvalued_warning(gap, ctx.as_of, tolerance) for gap in view.unvalued),
            *replay_warnings,
        ]
        footnotes = [
            "Cash is included: it is always in the return unless an account is "
            "explicitly designated operating cash (PORT-GIPS-A07).",
            "Accrued interest and declared dividends are part of market value "
            "(PORT-GIPS-A06), each on its own line, so the total is what `pt mark` "
            "values the accounts at.",
            "A missing price renders as null, never as zero. So does one older than "
            f"the {tolerance}-day staleness tolerance: it is not carried forward.",
        ]
        if not view.is_complete:
            footnotes.append(
                "Not every holding could be valued, so there is no total and no "
                "weight: a weight over the rest would overstate every other holding. "
                f"What could be valued comes to {view.valued_market_value:,}."
            )
        for name, amount in view.excluded_cash:
            footnotes.append(
                f"{name} holds operating cash ({amount:,}): shown, and not in the "
                "total or any weight (PORT-GIPS-A07)."
            )

        return CommandResult(
            command="holdings",
            table=Table(
                columns=_holdings_columns(by),
                rows=tuple(rows),
                title=f"Holdings as of {ctx.as_of.isoformat()}",
                footnotes=tuple(footnotes),
            ),
            data={
                # Null unless every line could be valued: a total of the rest is
                # not the portfolio's (invariant 10).
                "total_market_value": view.total_market_value,
                "valued_market_value": view.valued_market_value,
                "is_complete": view.is_complete,
                "unvalued": [
                    {"account": gap.account, "symbol": gap.symbol, "code": gap.code}
                    for gap in sorted(view.unvalued, key=lambda g: (g.account, g.symbol))
                ],
                "excluded_operating_cash": [
                    {"account": name, "amount": amount} for name, amount in view.excluded_cash
                ],
                "grouped_by": by,
                "stale_instruments": [
                    {"symbol": symbol, "price_date": on.isoformat(), "days_old": age}
                    for symbol, on, age in stale
                ],
                "staleness_tolerance_days": tolerance,
            },
            warnings=tuple(warnings),
            schema_ref="holdings-2.0.json",
            as_of=ctx.as_of,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


def _by_class(
    repos: Repositories, view: holdings_service.HoldingsView, on: date
) -> list[dict[str, object]]:
    """One row per line and class, for `--by asset-class` (ADR 0048 §6).

    The classification in force on --as-of, as `pt allocation drift` reads
    it: a holding split across classes puts each class its weight of the
    holding's market value, cost and unrealized P&L, and a declared dividend
    is under cash. An instrument no classification covers is grouped as
    "(unclassified)", so the groups still sum to the total.
    """
    rows: list[dict[str, object]] = []
    with money_context():
        for line in view.lines:
            shares = allocation.classes_of(repos, line, on)
            if shares is None:
                rows.append(_holding_row(view, line, None))
                continue
            for share in shares:
                row = _holding_row(view, line, share.asset_class)
                for field in ("market_value", "cost_basis", "unrealized"):
                    value = row[field]
                    if isinstance(value, Decimal):
                        row[field] = value * share.weight
                rows.append(row)
    return rows


def _holding_row(
    view: holdings_service.HoldingsView,
    line: holdings_service.HoldingLine,
    #: The class this row is grouped under, for `--by asset-class` alone.
    asset_class: str | None,
) -> dict[str, object]:
    instrument = line.instrument
    is_cash = line.kind in {holdings_service.LineKind.CASH, holdings_service.LineKind.MARGIN}
    return {
        "account": line.account.name,
        "position_id": line.position_id,
        "symbol": "CASH" if is_cash else (instrument.symbol if instrument else "INCOME"),
        "sector": instrument.sector if instrument else None,
        "asset_class": asset_class,
        "role": line.role,
        "quantity": line.quantity,
        "price": line.price.price if line.price else None,
        "price_date": line.price.price_date.isoformat() if line.price else None,
        "market_value": line.market_value,
        "cost_basis": line.cost_basis,
        "unrealized": line.unrealized,
        "weight": view.weight(line.market_value, in_total=line.in_total),
        # Not a column: what grouping needs to weigh a group as the lines are.
        "_in_total": line.in_total,
    }


def _unvalued_warning(gap: holdings_service.Unvalued, as_of: date, tolerance: int) -> str:
    if gap.price_date is not None and gap.days_old is not None:
        return (
            f"{gap.symbol}: the newest price is {gap.days_old} days old "
            f"({gap.price_date.isoformat()}), beyond the {tolerance}-day staleness "
            "tolerance; market value shown as null, not carried forward."
        )
    if gap.code == "PT-E-PRICE-MISSING":
        return (
            f"{gap.symbol}: no price on or before {as_of.isoformat()}; market value "
            "shown as null, not as zero."
        )
    return f"{gap.symbol} in {gap.account}: {gap.message}; its accrued interest is null."


def _holdings_columns(by: str) -> tuple[Column, ...]:
    """Columns that match the grouping.

    A grouped row has no single quantity, price, or role, so those columns are
    dropped rather than rendered empty -- an em dash in every cell of a column
    invites the reader to wonder what is missing, when the answer is that the
    question does not apply.
    """
    money = (
        Column("market_value", "Market Value", ColumnKind.MONEY),
        Column("cost_basis", "Cost", ColumnKind.MONEY),
        Column("unrealized", "Unrealized", ColumnKind.MONEY),
        Column("weight", "Weight", ColumnKind.RATE),
    )
    if by == "instrument":
        return (
            Column("account", "Account"),
            Column("symbol", "Symbol"),
            Column("role", "Role"),
            Column("quantity", "Qty", ColumnKind.QUANTITY),
            Column("price", "Price", ColumnKind.PRICE),
            # How old the price is: one beyond the staleness tolerance values
            # nothing, and its market value is null (PORT-GIPS-A09).
            Column("price_date", "Priced", ColumnKind.DATE),
            *money,
        )
    headers = {
        "account": "Account",
        "position": "Position",
        "sector": "Sector",
        "asset-class": "Asset Class",
        "asset_class": "Asset Class",
    }
    return (
        Column("symbol", headers.get(by, by.title())),
        Column("holdings", "Holdings", ColumnKind.INTEGER),
        *money,
    )


def _group_holdings(
    rows: list[dict[str, object]], by: str, view: holdings_service.HoldingsView
) -> list[dict[str, object]]:
    """Aggregate holdings by the requested dimension.

    `--by instrument` (the default) is the ungrouped view, one row per leg.
    Anything else sums market value, cost and unrealized P&L into one row per
    group, and blanks the fields that stop meaning anything once summed: a
    group has no single quantity or price, and rendering the first member's is
    worse than rendering nothing. A group holding a line that cannot be valued
    has no market value: the sum of the rest is not the group's.
    """
    keys = {
        "instrument": None,
        "account": "account",
        "position": "position_id",
        "sector": "sector",
        "asset-class": "asset_class",
        "asset_class": "asset_class",
    }
    if by not in keys:
        raise ValidationError(
            f"unknown grouping {by!r}",
            remedy="Choose one of: account, position, instrument, sector, asset-class.",
            value=by,
            choices=sorted(set(keys)),
        )

    key = keys[by]
    if key is None:
        return sorted(rows, key=lambda r: (str(r["account"]), str(r["symbol"])))

    grouped: dict[str, dict[str, object]] = {}
    unvalued: set[str] = set()
    weighed: dict[str, Decimal] = {}
    with money_context():
        for row in rows:
            # An ungrouped attribute is "(unclassified)", not blank: a holding
            # with no sector is a real holding and dropping it would make the
            # totals disagree with `--by instrument`.
            label = str(row.get(key) or "(unclassified)")
            bucket = grouped.setdefault(
                label,
                {
                    by: label,
                    "account": label if key == "account" else None,
                    "symbol": label,
                    "role": None,
                    "quantity": None,
                    "price": None,
                    "market_value": ZERO,
                    "cost_basis": ZERO,
                    "unrealized": ZERO,
                    "weight": None,
                    "holdings": 0,
                },
            )
            count = bucket["holdings"]
            bucket["holdings"] = (count if isinstance(count, int) else 0) + 1
            value = row.get("market_value")
            if not isinstance(value, Decimal):
                unvalued.add(label)
            elif row.get("_in_total"):
                weighed[label] = weighed.get(label, ZERO) + value
            for field in ("market_value", "cost_basis", "unrealized"):
                member = row.get(field)
                running = bucket[field]
                if isinstance(member, Decimal) and isinstance(running, Decimal):
                    bucket[field] = running + member

        for label, bucket in grouped.items():
            if label in unvalued:
                bucket["market_value"] = None
                bucket["unrealized"] = None
            bucket["weight"] = view.weight(
                weighed.get(label, ZERO) if label not in unvalued else None
            )

    return sorted(grouped.values(), key=lambda r: str(r["symbol"]))


# ── pnl ──────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _PnlFigures:
    """What `pt pnl` reads from derived state, as of --as-of."""

    rows: list[dict[str, object]]
    realized: Decimal
    unrealized: Decimal
    estimated_tax: Decimal
    unpriced: list[str]
    #: Held, with a price older than the staleness tolerance, so excluded from
    #: unrealized as an unpriced holding is: (symbol, price date, days old).
    stale: list[tuple[str, date, int]]
    #: Dispositions excluded from every total for want of a derivable basis
    #: (ADR 0017 §2b).
    unreportable: int
    approximate_basis: Decimal


def pnl(
    account: Annotated[str | None, typer.Option("--account", "-a")] = None,
    year: Annotated[int | None, typer.Option("--year")] = None,
    net_of_tax: Annotated[
        bool, typer.Option("--net-of-tax", help="Deduct the estimated tax liability.")
    ] = False,
) -> None:
    """Realized and unrealized P&L.

    Realized gain is exact. The tax estimate deducted by --net-of-tax is not --
    see `pt tax` and docs/tax-methodology.md for what it does and does not
    model.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        account_id = repos.accounts.resolve(account).account_id if account else None
        # The staleness rule `pt value` applies (PORT-GIPS-A09): a price older
        # than the tolerance is not a value, and carrying it forward is a
        # plausible, wrong unrealized figure.
        tolerance = int(ctx.config.get("staleness_tolerance_days", 5))
        engine = ValuationEngine(staleness_tolerance_days=tolerance)

        def read() -> _PnlFigures:
            # Realized through --as-of and unrealized on it, from the state at
            # the end of that date rather than today's (ADR 0021).
            gains = repos.lots.realized_gains(tax_year=year, account_id=account_id)

            rows: list[dict[str, object]] = []
            # ADR 0017 §2b, the same rule `pt tax` applies: a disposition whose lot
            # carries no derivable basis contributes no realized gain here either.
            # Its stored figure is the change since an arbitrary date, and summing
            # it into a P&L total is the same wrong number under a different
            # heading.
            unreportable_pnl = [g for g in gains if g.basis_source is BasisSource.UNAVAILABLE]
            reportable = [g for g in gains if g.basis_source is not BasisSource.UNAVAILABLE]
            approximate_basis = ZERO
            with money_context():
                realized = ZERO
                estimated_tax = ZERO
                for gain in reportable:
                    instrument = repos.instruments.get(gain.instrument_id)
                    # ADR 0037. A loss deferred into a replacement's basis is
                    # in that lot's unrealized P&L now; counting it here too
                    # would count it twice. A loss lost to a sheltered
                    # replacement stays realized: it is a real loss.
                    deferred = sum(
                        (
                            w.disallowed
                            for w in repos.wash_sales.for_disposition(gain.disposition_id)
                            if w.status is WashSaleStatus.DEFERRED
                        ),
                        ZERO,
                    )
                    pnl_gain = gain.gain + deferred
                    realized += pnl_gain
                    estimated_tax += gain.estimated_tax or ZERO
                    if gain.basis_source is not BasisSource.DERIVED:
                        approximate_basis += gain.cost_basis
                    rows.append(
                        {
                            "date": gain.disposition_date.isoformat(),
                            "symbol": instrument.symbol if instrument else None,
                            "holding_period": str(gain.holding_period),
                            "proceeds": gain.proceeds,
                            "cost_basis": gain.cost_basis,
                            "gain": pnl_gain,
                            "wash_sale_deferred": deferred,
                            "basis_from": str(gain.basis_source),
                            "estimated_tax": gain.estimated_tax,
                            "net_of_tax": TaxEngine.net_of_tax(pnl_gain, gain.estimated_tax),
                        }
                    )

                unrealized = ZERO
                unpriced: list[str] = []
                stale: list[tuple[str, date, int]] = []
                accounts = (
                    [repos.accounts.resolve(account)] if account else repos.accounts.all()
                )
                for target in accounts:
                    for position in repos.positions.all(
                        account_id=target.account_id, open_only=True
                    ):
                        for leg in position.legs:
                            instrument = repos.instruments.get(leg.instrument_id)
                            if instrument is None or leg.quantity == 0:
                                continue
                            price = repos.prices.newest_on_or_before(
                                instrument.instrument_id, ctx.as_of
                            )
                            status = engine.price_status(price, ctx.as_of)
                            if price is None or status is PriceStatus.MISSING:
                                unpriced.append(instrument.symbol)
                                continue
                            if status is PriceStatus.STALE:
                                age = (ctx.as_of - price.price_date).days
                                stale.append((instrument.symbol, price.price_date, age))
                                continue
                            lots = repos.lots.by_leg(leg.leg_id)
                            basis = sum((lot.adjusted_cost_basis for lot in lots), ZERO)
                            # ADR 0038: signed as `pt holdings` signs them.
                            if leg.sign < 0:
                                basis = ZERO - basis
                            unrealized += (
                                instrument.value_of(leg.signed_quantity, price.price) - basis
                            )
            return _PnlFigures(
                rows=rows,
                realized=realized,
                unrealized=unrealized,
                estimated_tax=estimated_tax,
                unpriced=unpriced,
                stale=stale,
                unreportable=len(unreportable_pnl),
                approximate_basis=approximate_basis,
            )

        as_of_state = state_on(repos, ctx.as_of, read)
        figures = as_of_state.results[0]
        rows = figures.rows

        return CommandResult(
            command="pnl",
            table=Table(
                columns=(
                    Column("date", "Date", ColumnKind.DATE),
                    Column("symbol", "Symbol"),
                    Column("holding_period", "Holding"),
                    Column("proceeds", "Proceeds", ColumnKind.MONEY),
                    Column("cost_basis", "Basis", ColumnKind.MONEY),
                    Column("gain", "Realized", ColumnKind.MONEY),
                    Column("basis_from", "Basis from"),
                    Column("estimated_tax", "Est. Tax", ColumnKind.MONEY),
                    Column("net_of_tax", "Net of Tax", ColumnKind.MONEY),
                ),
                rows=tuple(rows),
                title="Realized gains",
                footnotes=(
                    (
                        "Only 'derived' basis is this portfolio's own arithmetic; "
                        "the other rungs came from a custodian or a reconstruction "
                        "(ADR 0017).",
                    )
                    if any(r["basis_from"] != "derived" for r in rows)
                    else ()
                ),
            ),
            data={
                "realized": quantize_money(figures.realized),
                "unrealized": quantize_money(figures.unrealized),
                "estimated_tax": quantize_money(figures.estimated_tax),
                "realized_net_of_tax": (
                    quantize_money(figures.realized - figures.estimated_tax)
                    if net_of_tax
                    else None
                ),
                # Held, and excluded from unrealized: no price at all, or only
                # one older than the staleness tolerance. Neither is a zero.
                "unpriced_instruments": sorted(set(figures.unpriced)),
                "stale_instruments": [
                    {"symbol": symbol, "price_date": on.isoformat(), "days_old": age}
                    for symbol, on, age in sorted(set(figures.stale))
                ],
                "staleness_tolerance_days": tolerance,
                # ADR 0017 §3, carried as envelope fields for the same reason
                # `pt tax` carries them: a consumer must not be able to take the
                # totals without the qualification attached.
                "is_complete": not figures.unreportable,
                "approximate_basis": quantize_money(figures.approximate_basis),
                "excluded_dispositions": figures.unreportable,
            },
            warnings=(
                *(
                    (
                        f"{len(set(figures.unpriced))} instrument(s) could not be priced; "
                        "unrealized P&L excludes them rather than treating them as zero.",
                    )
                    if figures.unpriced
                    else ()
                ),
                *(
                    f"{symbol}: the newest price is {age} days old ({on.isoformat()}), "
                    f"beyond the {tolerance}-day staleness tolerance; unrealized P&L "
                    "excludes it rather than carrying a stale price forward."
                    for symbol, on, age in sorted(set(figures.stale))
                ),
                *(
                    (
                        f"{figures.unreportable} disposition(s) are excluded from "
                        "realized P&L: no cost basis for them can be derived from the "
                        "available evidence, so the difference between proceeds and "
                        "the seeded value is not a gain (ADR 0017).",
                    )
                    if figures.unreportable
                    else ()
                ),
                *as_of_state.warnings,
            ),
            as_of=ctx.as_of,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


# ── tax ──────────────────────────────────────────────────────────────────────


def tax(
    year: Annotated[int | None, typer.Option("--year")] = None,
    account: Annotated[str | None, typer.Option("--account", "-a")] = None,
) -> None:
    """Realized gains by holding period, with estimated liability.

    Schedule-D-shaped. **This is an estimate and not tax advice.** Wash sales
    are applied across every account in the portfolio, IRAs included, for the
    same instrument and instruments declared substantially identical (ADR
    0037). What the report does not detect travels with the output in every
    format and cannot be suppressed.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        tax_year = year or ctx.as_of.year
        account_id = repos.accounts.resolve(account).account_id if account else None
        gains = repos.lots.realized_gains(tax_year=tax_year, account_id=account_id)

        engine = TaxEngine()
        sheltered = tuple(a.name for a in repos.accounts.all() if not a.is_taxable)
        washes = tuple(
            w
            for w in repos.wash_sales.all(sale_year=tax_year)
            if account_id is None or w.account_id == account_id
        )
        summary = engine.summarise(
            gains, tax_year, non_taxable_accounts=sheltered, wash_sales=washes
        )

        excluded_ids = {d.disposition_id for d in summary.unreportable}
        held_bonds = _bonds_held(repos, gains, tax_year)

        def _name(gain: RealizedGain) -> tuple[str | None, str | None]:
            instrument = repos.instruments.get(gain.instrument_id)
            target = repos.accounts.get(gain.account_id)
            return (target.name if target else None, instrument.symbol if instrument else None)

        rows: list[dict[str, object]] = []
        for gain in gains:
            if gain.disposition_id in excluded_ids:
                # Reported below, in its own table, without a gain. Including it
                # here would put the number on the page next to figures that
                # were summed, and a number on a page gets read (ADR 0017 §2b).
                continue
            account_name, symbol = _name(gain)
            rows.append(
                {
                    "date": gain.disposition_date.isoformat(),
                    "account": account_name,
                    "symbol": symbol,
                    "holding_period": str(gain.holding_period),
                    "proceeds": gain.proceeds,
                    "cost_basis": gain.cost_basis,
                    "gain": gain.gain,
                    # ADR 0037: Form 8949's adjustment, code W, and the result.
                    "wash_sale_disallowed": gain.wash_sale_disallowed,
                    "allowed_gain": gain.allowed_gain,
                    "basis_from": str(gain.basis_source),
                    "federal_rate": gain.federal_rate,
                    "state_rate": gain.state_rate,
                    "niit_rate": gain.niit_rate,
                    "estimated_tax": gain.estimated_tax,
                    "taxable": gain.is_taxable,
                }
            )

        by_disposition = {g.disposition_id: g for g in gains}
        unreportable_rows = [
            {
                "date": item.disposition_date.isoformat(),
                "account": _name(by_disposition[item.disposition_id])[0],
                "symbol": _name(by_disposition[item.disposition_id])[1],
                "holding_period": str(item.holding_period),
                "proceeds": item.proceeds,
                # Explicitly absent. A zero here would be read as a figure, and
                # the whole point is that no figure is supportable.
                "cost_basis": None,
                "gain": None,
            }
            for item in summary.unreportable
        ]

        return CommandResult(
            command="tax",
            table=Table(
                columns=(
                    Column("date", "Date", ColumnKind.DATE),
                    Column("account", "Account"),
                    Column("symbol", "Symbol"),
                    Column("holding_period", "Holding"),
                    Column("proceeds", "Proceeds", ColumnKind.MONEY),
                    Column("cost_basis", "Basis", ColumnKind.MONEY),
                    Column("gain", "Gain/Loss", ColumnKind.MONEY),
                    Column("wash_sale_disallowed", "Wash (W)", ColumnKind.MONEY),
                    Column("allowed_gain", "Allowed", ColumnKind.MONEY),
                    Column("basis_from", "Basis from"),
                    Column("federal_rate", "Fed", ColumnKind.RATE),
                    Column("state_rate", "State", ColumnKind.RATE),
                    Column("niit_rate", "NIIT", ColumnKind.RATE),
                    Column("estimated_tax", "Est. Tax", ColumnKind.MONEY),
                ),
                rows=tuple(rows),
                title=f"Realized gains, {tax_year}",
                footnotes=(
                    *_tax_notes(summary),
                    *(
                        (
                            "Bonds held ("
                            + ", ".join(held_bonds)
                            + "): NOT computed -- "
                            + "; ".join(BOND_TAX_NOT_COMPUTED)
                            + ".",
                        )
                        if held_bonds
                        else ()
                    ),
                ),
            ),
            data={
                "tax_year": tax_year,
                "short_term_gain": summary.short_term_gain,
                "long_term_gain": summary.long_term_gain,
                "short_term_tax": summary.short_term_tax,
                "long_term_tax": summary.long_term_tax,
                "total_gain": summary.total_gain,
                "total_estimated_tax": summary.total_tax,
                "proceeds": summary.proceeds,
                "cost_basis": summary.cost_basis,
                "dispositions": summary.disposition_count,
                "sheltered_accounts": list(summary.non_taxable_accounts),
                # ADR 0037. An envelope field, like the disclaimer: a consumer
                # cannot take the totals without what they do not cover.
                "wash_sales": {
                    "detected": list(summary.wash_sales_detected),
                    "not_detected": list(summary.wash_sales_not_detected),
                    "disallowed": summary.wash_sale_disallowed,
                    "permanently_disallowed": summary.wash_sale_permanent,
                    "manual": [_manual_row(repos, w) for w in summary.wash_sales_manual],
                },
                # ADR 0017 §3. Envelope fields, not rendered strings: a
                # consumer reading --format json must not be able to take the
                # totals without the qualification attached to them.
                "is_complete": summary.is_complete,
                "approximate_basis": summary.approximate_basis,
                "approximate_basis_share": summary.approximate_basis_share,
                "basis_provenance": [
                    {
                        "basis_source": str(p.basis_source),
                        "dispositions": p.disposition_count,
                        "proceeds": p.proceeds,
                        "cost_basis": p.cost_basis,
                        "gain": p.gain,
                    }
                    for p in summary.basis_provenance
                ],
                "unreportable": unreportable_rows,
                # ADR 0041 §4. Null when no bond was held in the year; a list
                # of what is not computed for them when one was.
                "bonds": (
                    {"held": list(held_bonds), "not_computed": list(BOND_TAX_NOT_COMPUTED)}
                    if held_bonds
                    else None
                ),
            },
            disclaimer=TAX_DISCLAIMER,
            as_of=ctx.as_of,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


def wash_candidates(
    year: Annotated[int | None, typer.Option("--year")] = None,
    instrument_type: Annotated[
        str | None,
        typer.Option("--type", help="Only candidates of this instrument type, for reading."),
    ] = None,
) -> None:
    """Acquisitions in a loss's wash-sale window that are not matched automatically.

    ADR 0037, decision 8. For each loss realized in the year, across every
    account: every acquisition of a different instrument, every option on the
    same underlying, and every lot transferred in or seeded with a custodian's
    basis. **Proposed, never applied.** A pair that is substantially identical
    is declared with `pt instrument equivalent`. Complete unless --type narrows
    it, because asset class is optional free text and would hide what has none.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        tax_year = year or ctx.as_of.year
        rows: list[dict[str, object]] = []
        for candidate in wash_sales.candidates(repos, year=tax_year):
            instrument = repos.instruments.get(candidate.lot.instrument_id)
            if instrument_type and (
                instrument is None or str(instrument.instrument_type) != instrument_type
            ):
                continue
            sold = repos.instruments.get(candidate.disposition.instrument_id)
            loss_account = repos.accounts.get(candidate.disposition.account_id)
            lot_account = repos.accounts.get(candidate.lot.account_id)
            rows.append(
                {
                    "sale_date": candidate.disposition.disposition_date.isoformat(),
                    "account": loss_account.name if loss_account else None,
                    "symbol": sold.symbol if sold else None,
                    "loss": -candidate.disposition.realized_gain,
                    "unmatched": candidate.unmatched,
                    "acquired": candidate.lot.open_date.isoformat(),
                    "candidate_account": lot_account.name if lot_account else None,
                    "candidate": instrument.symbol if instrument else None,
                    "type": str(instrument.instrument_type) if instrument else None,
                    "quantity": candidate.lot.original_quantity,
                    "lot_key": candidate.lot.lot_key,
                    "reason": str(candidate.reason),
                }
            )
        return CommandResult(
            command="tax wash-candidates",
            table=Table(
                columns=(
                    Column("sale_date", "Sold", ColumnKind.DATE),
                    Column("account", "Account"),
                    Column("symbol", "Symbol"),
                    Column("loss", "Loss", ColumnKind.MONEY),
                    Column("acquired", "Acquired", ColumnKind.DATE),
                    Column("candidate_account", "In"),
                    Column("candidate", "Candidate"),
                    Column("type", "Type"),
                    Column("quantity", "Qty", ColumnKind.QUANTITY),
                    Column("reason", "Why it is listed"),
                ),
                rows=tuple(rows),
                title=f"Wash-sale candidates, {tax_year}",
                footnotes=(
                    "Proposed, never applied. Declare a substantially identical pair "
                    "with `pt instrument equivalent A B --reason ...`.",
                ),
            ),
            data={"tax_year": tax_year, "candidates": len(rows)},
            disclaimer=TAX_DISCLAIMER,
            as_of=ctx.as_of,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


# ── activity ─────────────────────────────────────────────────────────────────


def activity(
    start: Annotated[str | None, typer.Option("--from")] = None,
    end: Annotated[str | None, typer.Option("--to")] = None,
    txn_type: Annotated[str | None, typer.Option("--type")] = None,
    account: Annotated[str | None, typer.Option("--account", "-a")] = None,
) -> None:
    """Ledger activity over a period."""

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        last = resolve_date(end, ctx, what="--to")
        first = resolve_date(start, ctx, what="--from") if start else date(last.year, 1, 1)
        account_id = repos.accounts.resolve(account).account_id if account else None

        transactions = [
            t
            for t in repos.transactions.in_ledger_order(until=last, account_id=account_id)
            if t.trade_date >= first and (txn_type is None or str(t.txn_type) == txn_type)
        ]

        rows = []
        for t in transactions:
            instrument = repos.instruments.get(t.instrument_id) if t.instrument_id else None
            target = repos.accounts.get(t.account_id)
            rows.append(
                {
                    "txn_id": t.txn_id,
                    "date": t.trade_date.isoformat(),
                    "account": target.name if target else None,
                    "type": str(t.txn_type),
                    "symbol": instrument.symbol if instrument else None,
                    "quantity": t.quantity,
                    "price": t.price,
                    "cash": t.net_cash_effect,
                    "fees": t.fees + t.commissions,
                    "note": t.note,
                }
            )

        return CommandResult(
            command="activity",
            table=Table(
                columns=(
                    Column("txn_id", "Id", ColumnKind.INTEGER),
                    Column("date", "Date", ColumnKind.DATE),
                    Column("account", "Account"),
                    Column("type", "Type"),
                    Column("symbol", "Symbol"),
                    Column("quantity", "Qty", ColumnKind.QUANTITY),
                    Column("price", "Price", ColumnKind.PRICE),
                    Column("cash", "Cash", ColumnKind.MONEY),
                    Column("fees", "Fees", ColumnKind.MONEY),
                    Column("note", "Note"),
                ),
                rows=tuple(rows),
                title=f"Activity {first.isoformat()} to {last.isoformat()}",
            ),
            data={"count": len(rows), "from": first.isoformat(), "to": last.isoformat()},
            as_of=ctx.as_of,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


# ── cash flows ───────────────────────────────────────────────────────────────


def cash_flows(
    start: Annotated[str | None, typer.Option("--from")] = None,
    end: Annotated[str | None, typer.Option("--to")] = None,
    external_only: Annotated[
        bool,
        typer.Option(
            "--external-only",
            help="Only external flows. Income is excluded; transfers net at portfolio level.",
        ),
    ] = False,
    level: Annotated[str, typer.Option("--level", help="account | portfolio")] = "portfolio",
) -> None:
    """The cash-flow series `pert` will consume.

    **The level is the whole point.** An inter-account transfer is an external
    flow at *account* level and is **not** one at *portfolio* level, because it
    nets to zero. Income -- dividends, coupons, reinvestments, return of capital
    -- is never an external flow at either level.

    The classification comes from one service function and is not re-derived
    here (ADR 0007). The full matrix is PORT-GIPS-B02.

    The series is the corrected ledger, the same rows snapshots take their
    flows from: a reversed entry and its reversal are netted out, wherever the
    reversal falls (ADR 0021).
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        try:
            flow_level = FlowLevel(level)
        except ValueError as exc:
            raise ValidationError(
                f"unknown level {level!r}",
                remedy="Choose account or portfolio. The answer differs between them.",
                value=level,
            ) from exc

        last = resolve_date(end, ctx, what="--to")
        first = resolve_date(start, ctx, what="--from") if start else date(last.year, 1, 1)

        rows: list[dict[str, object]] = []
        with money_context():
            total = ZERO
            # The corrected ledger, as snapshots read it (ADR 0021): a reversal
            # and the entry it reverses are netted out over the WHOLE ledger,
            # so neither is a flow -- even when the reversal falls after --to.
            # The two series the return engine reads then cannot disagree in
            # timing. `pt activity` still lists both rows.
            for txn in effective_ledger(repos.transactions.in_ledger_order()):
                if not first <= txn.trade_date <= last:
                    continue
                # At account level a transfer is two flows, one per side
                # (ADR 0007). At portfolio level it is none, so one row stating
                # that is enough.
                sides = [txn.account_id]
                if (
                    flow_level is FlowLevel.ACCOUNT
                    and txn.txn_type is TransactionType.TRANSFER
                    and txn.counter_account_id is not None
                ):
                    sides.append(txn.counter_account_id)

                for side in sides:
                    classified = cash_flow.classify_for_account(txn, side, flow_level)
                    if external_only and not classified.is_external:
                        continue

                    target = repos.accounts.get(side)
                    total += classified.amount
                    rows.append(
                        {
                            "date": classified.flow_date.isoformat(),
                            "txn_id": txn.txn_id,
                            "account": target.name if target else None,
                            "type": str(txn.txn_type),
                            "classification": str(classified.classification),
                            "amount": classified.amount,
                            "in_kind": classified.is_in_kind,
                        }
                    )

        return CommandResult(
            command="cash-flows",
            table=Table(
                columns=(
                    Column("date", "Date", ColumnKind.DATE),
                    Column("txn_id", "Txn", ColumnKind.INTEGER),
                    Column("account", "Account"),
                    Column("type", "Type"),
                    Column("classification", "Classification"),
                    Column("amount", "Amount", ColumnKind.MONEY),
                ),
                rows=tuple(rows),
                title=f"Cash flows at {flow_level} level",
                footnotes=(
                    "Income is never an external cash flow, at any level.",
                    "A reversed entry and its reversal are netted out and not listed; "
                    "`pt activity` shows both.",
                    "An inter-account transfer is external at account level and NOT "
                    "at portfolio level -- it nets to zero (PORT-GIPS-B02).",
                ),
            ),
            data={
                "level": str(flow_level),
                "external_only": external_only,
                "net_external_flow": quantize_money(total),
                "from": first.isoformat(),
                "to": last.isoformat(),
            },
            as_of=ctx.as_of,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


# ── reconcile ────────────────────────────────────────────────────────────────


def reconcile(
    against: Annotated[
        Path | None,
        typer.Option("--against", help="The custodian's position statement, CSV."),
    ] = None,
    realized: Annotated[
        Path | None,
        typer.Option(
            "--realized",
            help=(
                "An adapter directory whose realized document (the custodian's lot-level "
                "gain report) to tie every disposition to, per sale."
            ),
        ),
    ] = None,
    account: Annotated[
        str | None,
        typer.Option("--account", "-a", help="Reconcile one account. Default: all of them."),
    ] = None,
    cash: Annotated[
        str | None,
        typer.Option(
            "--cash",
            help=(
                "The custodian's cash for --account, where the file does not carry it. "
                "Include any sweep or money-market balance (ADR 0013)."
            ),
        ),
    ] = None,
    tolerance: Annotated[
        str, typer.Option("--tolerance", help="Absolute, per line, for quantities and money.")
    ] = "0.01",
    record: Annotated[
        bool,
        typer.Option(
            "--record",
            help=(
                "Store the statement's priced lines as anchors for `pt price check` "
                "(ADR 0031). Needs an explicit --as-of: the statement's date."
            ),
        ),
    ] = False,
) -> None:
    """Compare holdings, cash and prices against a custodian's statement, per account.

    **The file:** one row per line of the statement. `quantity` plus one of
    `symbol`, `cusip` or `isin`. Optionally `account` -- required once more than
    one account is being reconciled -- and `cash`, marking a row as the cash
    line or a sweep vehicle, whose amount is taken from `market_value` when
    present.

    **The date** is `--as-of`: holdings and cash are compared as they stood at
    the end of it (ADR 0021), so a year-end statement reconciles against that
    year-end.

    **Prices:** a position line with a `market_value` is also checked against
    the price valuation would use on that date, to the cent a unit (ADR 0031).
    `--record` stores those lines, so that `pt price check` can re-check them
    whenever prices change and an unresolved one blocks returns from its date.

    Cash is compared, not only quantities. It is the only check that catches a
    sign error, a dropped row, or a double-counted transfer: the failures that
    leave every share count right and the money wrong.

    Cash equivalents are folded into cash before comparing, because a custodian
    reports its sweep as a position and `portable` holds it as cash (ADR 0013).

    **`--realized`** ties realized gains as well, per sale: every disposition's
    proceeds, basis and gain against the lots the custodian's own report
    closed on the same day for the same instrument in the same account. Per
    sale because a year that ties can hide two sales wrong by offsetting
    amounts. A disposition of a lot whose basis is `unavailable` is shown as
    unreportable, not a break; a disposition the report lacks that realized
    nothing (a sweep redemption) is shown, not a break. Either flag alone is
    a complete run; both together count breaks from both.

    A break beyond tolerance exits **6** -- a distinct code, because a
    reconciliation break is not a bug in portable and not a bad argument: it
    means the book and the custodian disagree, which needs a person.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        limit = money_arg(tolerance, what="--tolerance")
        if against is None and realized is None:
            raise ValidationError(
                "nothing to reconcile against",
                remedy=(
                    "Give --against <statement.csv> for positions and cash, --realized "
                    "<adapter-dir> for realized gains, or both."
                ),
            )

        if record and (against is None or state.current_options().as_of is None):
            raise ValidationError(
                "--record stores a statement's lines under its date, so it needs "
                "--against and an explicit --as-of",
                remedy=(
                    "Give the statement and its date: `pt reconcile --against "
                    "STATEMENT.csv --as-of YYYY-MM-DD --record`. A defaulted date would "
                    "file a year-end statement under today."
                ),
            )

        if against is not None and not against.is_file():
            raise ValidationError(
                f"statement not found: {against}",
                remedy="Point --against at a CSV with quantity and an identifier column.",
                path=str(against),
            )

        targets = [repos.accounts.resolve(account)] if account else list(repos.accounts.all())
        if not targets:
            raise ValidationError(
                "the portfolio has no accounts to reconcile",
                remedy="Add one with `pt account add`.",
            )

        overrides: dict[str, Decimal] = {}
        if cash is not None:
            if account is None:
                raise ValidationError(
                    "--cash names one account's cash, so it needs --account",
                    remedy=(
                        "Reconcile one account at a time with --account, or put the cash "
                        "in the file as a row marked `cash`."
                    ),
                )
            overrides[targets[0].name] = money_arg(cash, what="--cash")

        service = ReconciliationService(repos)
        breaks: list[str] = []
        warnings_out: list[str] = []
        data: dict[str, object] = {
            "tolerance": limit,
            "accounts": [target.name for target in targets],
        }
        table: Table | None = None

        if against is not None:
            external = _read_statement(against)
            on = ctx.as_of
            staleness = int(ctx.config.get("staleness_tolerance_days", 5))
            if record:
                with ctx.write():
                    recorded, changed = service.record(
                        external, targets, on, source=against.name
                    )
                data["recorded"] = recorded
                data["recorded_changed"] = changed
            as_of_state = state_on(
                repos,
                on,
                lambda: service.reconcile(
                    external, targets, tolerance=limit, cash_override=overrides, on=on
                ),
            )
            outcome = as_of_state.results[0]
            priced = service.prices(external, targets, on, staleness_days=staleness)
            table = Table(
                columns=(
                    Column("account", "Account"),
                    Column("kind", "Kind"),
                    Column("identifier", "Identifier"),
                    Column("portable", "portable", ColumnKind.QUANTITY),
                    Column("custodian", "Custodian", ColumnKind.QUANTITY),
                    Column("difference", "Difference", ColumnKind.QUANTITY),
                    Column("break", "Break", ColumnKind.BOOL),
                ),
                rows=(
                    *(
                        {
                            "account": line.account,
                            "kind": line.kind,
                            "identifier": line.identifier,
                            "portable": line.ours,
                            "custodian": line.theirs,
                            "difference": line.difference,
                            "break": line.is_break,
                        }
                        for line in outcome.lines
                    ),
                    *(
                        {
                            "account": line.account,
                            "kind": f"price ({line.status})",
                            "identifier": line.symbol,
                            "portable": line.price,
                            "custodian": line.stated_price,
                            "difference": (
                                line.price - line.stated_price
                                if line.price is not None and line.stated_price is not None
                                else None
                            ),
                            "break": line.is_unresolved,
                        }
                        for line in priced
                    ),
                ),
                title=f"Reconciliation against {against.name} as of {on.isoformat()}",
                footnotes=tuple(
                    f"{line.account} {line.symbol}: {line.status} -- {line.note}"
                    for line in priced
                    if line.note
                ),
            )
            data["as_of"] = on.isoformat()
            data["breaks"] = len(outcome.breaks) + sum(1 for x in priced if x.is_unresolved)
            data["lines"] = len(outcome.lines)
            data["prices"] = [price_line_row(line) for line in priced]
            warnings_out.extend(as_of_state.warnings)
            breaks.extend(
                f"{line.account} {line.kind} {line.identifier}: "
                f"portable {line.ours} vs custodian {line.theirs}"
                for line in outcome.breaks
            )
            breaks.extend(line.describe() for line in priced if line.is_unresolved)

        if realized is not None:
            tie = service.tie_realized(_read_closed_lots(realized), targets, tolerance=limit)
            tie_rows = tuple(
                {
                    "account": line.account,
                    "disposed": line.disposed,
                    "identifier": line.identifier,
                    "portable_gain": line.ours_gain,
                    "custodian_gain": line.theirs_gain,
                    "portable_basis": line.ours_basis,
                    "custodian_basis": line.theirs_basis,
                    "difference": line.difference,
                    "compared": line.compared,
                    "status": line.status,
                    # ADR 0037: why a break is a deferral the custodian cannot see.
                    "note": line.note,
                }
                for line in tie.lines
            )
            tie_table = Table(
                columns=(
                    Column("account", "Account"),
                    Column("disposed", "Disposed", ColumnKind.DATE),
                    Column("identifier", "Identifier"),
                    Column("portable_gain", "portable gain", ColumnKind.MONEY),
                    Column("custodian_gain", "Custodian gain", ColumnKind.MONEY),
                    Column("difference", "Difference", ColumnKind.MONEY),
                    Column("compared", "On"),
                    Column("status", "Status"),
                    Column("note", "Note"),
                ),
                rows=tie_rows,
                title=f"Realized gains against {realized.name}, per sale",
                footnotes=(
                    "unreportable: a relieved lot carries unavailable basis (ADR 0017); "
                    "no gain to compare.",
                    "portable_only: a disposition the report lacks that realized "
                    "nothing, such as a sweep redemption.",
                ),
            )
            statuses = dict.fromkeys(("tied", "break", "unreportable", "portable_only"), 0)
            for line in tie.lines:
                statuses[line.status] += 1
            data["realized"] = {
                "sales": len(tie.lines),
                **statuses,
                "lines": [dict(row) for row in tie_rows],
            }
            breaks.extend(_describe_tie_break(line) for line in tie.breaks)
            table = table or tie_table

        result = CommandResult(
            command="reconcile",
            table=table,
            data=data,
            warnings=tuple(warnings_out),
            portfolio=ctx.portfolio_name(),
        )

        if breaks:
            raise ReconciliationBreakError(
                f"{len(breaks)} reconciliation break(s) beyond a tolerance of {limit}",
                code=E_RECONCILE_BREAK,
                remedy=(
                    "Compare the ledger with the custodian's activity for the period. "
                    "A missing transaction is the usual cause; correct it with a new "
                    "entry rather than by editing history. A cash break with clean "
                    "quantities usually means a sign convention or a transfer counted "
                    "twice. A realized break with the lots agreeing is a basis the "
                    "custodian adjusted without a row -- a distribution reclassified as "
                    "return of capital is the usual one -- and is yours to record. A "
                    "price break is a price from the wrong day or instrument: load the "
                    "right one, or, where the custodian's figure is the exception, "
                    "accept the difference with `pt price accept` and a reason."
                ),
                breaks=breaks,
            )
        return result

    dispatch(action)


_TRUE = frozenset({"1", "true", "yes", "y", "t"})


def _describe_tie_break(line: RealizedTieLine) -> str:
    head = f"{line.account} {line.identifier} sold {line.disposed.isoformat()}: "
    tail = f" ({line.note})" if line.note else ""
    if line.theirs_basis is None:
        return head + f"not in the custodian's report, portable gain {line.ours_gain}"
    if line.compared == "gain":
        return head + f"portable gain {line.ours_gain} vs custodian {line.theirs_gain}" + tail
    return head + f"portable basis {line.ours_basis} vs custodian {line.theirs_basis}" + tail


def _read_closed_lots(adapter: Path) -> tuple[ClosedLotRecord, ...]:
    """The custodian's lot report, read through its adapter.

    Through the adapter and not from a bare CSV, because the report names
    instruments the way the custodian does and the adapter's crosswalk is
    the one place that mapping lives. An adapter with no realized document
    is refused: there is nothing to tie to, and an empty tie would read as
    agreement.
    """
    if not adapter.is_dir():
        raise ValidationError(
            f"adapter directory not found: {adapter}",
            remedy="Point --realized at an adapter directory declaring `[documents.realized]`.",
            path=str(adapter),
        )
    loaded = TabularAdapter.load(adapter)
    if REALIZED not in loaded.spec.documents:
        raise ValidationError(
            f"the adapter at {adapter} declares no realized document",
            remedy=(
                "Add `[documents.realized]` to its source.toml (docs/broker-import.md §2) "
                "and point it at the custodian's lot-level gain report."
            ),
            path=str(adapter),
        )
    return loaded.read().closed_lots


def _read_statement(path: Path) -> list[ExternalHolding]:
    """Parse a custodian statement into canonical lines.

    Deliberately forgiving about *which* identifier a custodian uses and strict
    about there being one: a row `portable` cannot identify is a row it cannot
    reconcile, and reporting it as absent would read as agreement.
    """
    rows: list[ExternalHolding] = []
    reader = csv.DictReader(path.read_text(encoding="utf-8").splitlines())
    for line_number, row in enumerate(reader, start=2):
        cleaned = {
            (key or "").strip().lower(): (value or "").strip() for key, value in row.items()
        }
        identifier = cleaned.get("symbol") or cleaned.get("cusip") or cleaned.get("isin") or ""
        is_cash = cleaned.get("cash", "").lower() in _TRUE
        if not identifier and not is_cash:
            raise ValidationError(
                f"{path}:{line_number}: no symbol, cusip or isin",
                remedy=(
                    "Every line needs an identifier, or a `cash` column marking it as the "
                    "cash line. A line that cannot be identified cannot be reconciled."
                ),
                path=str(path),
                line=line_number,
            )

        # A statement's cash row carries a value and no share count.
        raw = (cleaned.get("market_value") if is_cash else "") or cleaned.get("quantity", "")
        stated_value = None if is_cash else (cleaned.get("market_value") or None)
        if not raw:
            raise ValidationError(
                f"{path}:{line_number}: no quantity" + (" or market_value" if is_cash else ""),
                remedy="Each line needs an amount to compare against.",
                path=str(path),
                line=line_number,
            )
        try:
            amount = from_text(raw.replace(",", "").replace("$", ""))
        except ValueError as exc:
            raise ValidationError(
                f"{path}:{line_number}: {raw!r} is not a decimal",
                remedy="Amounts are plain decimals; strip any currency formatting.",
                path=str(path),
                line=line_number,
            ) from exc

        market_value = None
        if stated_value is not None:
            try:
                market_value = from_text(stated_value.replace(",", "").replace("$", ""))
            except ValueError as exc:
                raise ValidationError(
                    f"{path}:{line_number}: market_value {stated_value!r} is not a decimal",
                    remedy="Amounts are plain decimals; strip any currency formatting.",
                    path=str(path),
                    line=line_number,
                ) from exc

        rows.append(
            ExternalHolding(
                account=cleaned.get("account") or None,
                identifier=identifier.upper() or "CASH",
                amount=amount,
                is_cash_equivalent=is_cash,
                market_value=market_value,
            )
        )
    return rows


# ── policy ───────────────────────────────────────────────────────────────────


@policy_app.command(name="set")
def set_policy(
    effective_from: Annotated[str, typer.Option("--effective-from")],
    large_flow_pct: Annotated[
        str | None,
        typer.Option("--large-flow-pct", help="As a fraction, e.g. 0.10 for 10%."),
    ] = None,
    large_flow_amount: Annotated[
        str | None, typer.Option("--large-flow-amount", help="A currency amount.")
    ] = None,
    materiality_bps: Annotated[str | None, typer.Option("--materiality-bps")] = None,
    note: Annotated[str | None, typer.Option("--note")] = None,
    restate: Annotated[
        bool,
        typer.Option(
            "--restate",
            help="Record a policy that changes stored snapshots, and restate them.",
        ),
    ] = False,
    corrects: Annotated[
        bool,
        typer.Option(
            "--corrects",
            help="Replace the policy entered wrongly on this date; it is kept as history.",
        ),
    ] = False,
) -> None:
    """Set the effective-dated return policy.

    GIPS defines "large cash flow" and requires the entity to define the
    *amount* -- it supplies no number (PORT-GIPS-B03). Until a policy exists,
    `pert` refuses to compute returns rather than defaulting to zero, because
    a defaulted threshold produces a plausible number that is wrong.

    Effective-dated, like tax rates, so a policy change never restates history
    by accident: one that changes a stored snapshot is refused with
    PT-E-RESTATES-HISTORY, and `--restate` records it and restates them,
    keeping the prices they recorded (ADR 0025).

    A policy is never edited. One entered wrongly is replaced on its own date
    with `--corrects`; the wrong one is kept, marked as corrected, and no longer
    read. A correction that changes a stored snapshot still needs `--restate`.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()

        if (large_flow_pct is None) == (large_flow_amount is None):
            raise ValidationError(
                "specify exactly one of --large-flow-pct or --large-flow-amount",
                remedy=(
                    "GIPS requires the amount to be defined either as a percentage of "
                    "assets or as a currency value -- one or the other, not both and "
                    "not neither."
                ),
            )

        policy = ReturnPolicy(
            policy_id=0,
            effective_from=resolve_date(effective_from, ctx, what="--effective-from"),
            large_flow_basis="percent" if large_flow_pct else "amount",
            large_flow_value=money_arg(
                large_flow_pct or large_flow_amount, what="--large-flow"
            ),
            materiality_return_bps=(
                money_arg(materiality_bps, what="--materiality-bps")
                if materiality_bps
                else None
            ),
            note=note,
        )

        payload = {
            "effective_from": policy.effective_from.isoformat(),
            "large_flow_basis": policy.large_flow_basis,
            "large_flow_value": policy.large_flow_value,
            "materiality_return_bps": policy.materiality_return_bps,
        }
        with ctx.write():
            recorded = restatement.record_policy(
                repos, policy, restate=restate, corrects=corrects
            )

        return CommandResult(
            command="policy set",
            data={
                **payload,
                "policy_id": recorded.row_id,
                "corrects": corrects,
                "restated": bool(recorded.restated),
            },
            warnings=recorded.restated,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


@policy_app.command(name="show")
def show_policy() -> None:
    """The effective return policy, and its history.

    Refuses with PT-E-GIPS-NO-FLOW-POLICY when none is in force -- a missing
    policy is an error, not a zero (PORT-GIPS-B03).
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        policies = repos.policies.all(include_corrected=True)
        corrected_by = {
            p.corrects_policy_id: p.policy_id
            for p in policies
            if p.corrects_policy_id is not None
        }
        in_force = repos.policies.in_force(ctx.as_of)

        if in_force is None:
            raise GipsRefusalError(
                f"no return policy in force on {ctx.as_of.isoformat()}",
                requirement="PORT-GIPS-B03",
                code=E_GIPS_NO_FLOW_POLICY,
                remedy=(
                    "Set one with `pt policy set --large-flow-pct 0.10 "
                    "--effective-from YYYY-MM-DD`. GIPS requires the entity to define "
                    "the large-cash-flow threshold and supplies no number; portable "
                    "will not default it to zero."
                ),
                as_of=ctx.as_of.isoformat(),
                known_policies=[
                    p.effective_from.isoformat()
                    for p in policies
                    if p.policy_id not in corrected_by
                ],
            )

        return CommandResult(
            command="policy show",
            table=Table(
                columns=(
                    Column("effective_from", "Effective From", ColumnKind.DATE),
                    Column("large_flow_basis", "Large Flow Basis"),
                    Column("large_flow_value", "Large Flow", ColumnKind.RATE),
                    Column("significant_flow_value", "Significant Flow", ColumnKind.RATE),
                    Column("materiality_return_bps", "Materiality (bps)", ColumnKind.MONEY),
                    Column("risk_measure_basis", "Risk Basis"),
                    Column("policy_id", "Id", ColumnKind.INTEGER),
                    Column("corrected_by", "Corrected By", ColumnKind.INTEGER),
                ),
                rows=tuple(
                    {
                        "effective_from": p.effective_from.isoformat(),
                        "large_flow_basis": p.large_flow_basis,
                        "large_flow_value": p.large_flow_value,
                        "significant_flow_value": p.significant_flow_value,
                        "materiality_return_bps": p.materiality_return_bps,
                        "risk_measure_basis": p.risk_measure_basis,
                        "policy_id": p.policy_id,
                        "corrected_by": corrected_by.get(p.policy_id),
                    }
                    for p in policies
                ),
                title="Return policy history",
                footnotes=(
                    "Large and significant cash flows are DIFFERENT thresholds for "
                    "different purposes: large triggers revaluation and a sub-period "
                    "return; significant triggers temporary removal from a composite "
                    "(PORT-GIPS-B03, E09).",
                    "Because portable values daily, the large-flow threshold is "
                    "informational: the sub-period requirement is already satisfied.",
                    *(
                        (
                            "A policy with a Corrected By id was entered wrongly and is "
                            "never read; the policy with that id replaced it on the same "
                            "date (ADR 0025).",
                        )
                        if corrected_by
                        else ()
                    ),
                ),
            ),
            data={
                "in_force_from": in_force.effective_from.isoformat(),
                "large_flow_basis": in_force.large_flow_basis,
                "large_flow_value": in_force.large_flow_value,
                "as_of": ctx.as_of.isoformat(),
            },
            as_of=ctx.as_of,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


def _manual_row(repos: Repositories, wash: WashSale) -> dict[str, object]:
    """A wash-sale pairing reported for manual handling, as `pt tax` lists it."""
    account = repos.accounts.get(wash.account_id)
    disposition = repos.lots.disposition(wash.disposition_id)
    instrument = (
        repos.instruments.get(disposition.instrument_id) if disposition is not None else None
    )
    return {
        "sale_date": wash.sale_date.isoformat(),
        "account": account.name if account else None,
        "symbol": instrument.symbol if instrument else None,
        "sold_lot": wash.sold_lot_key,
        "replacement_lot": wash.replacement_lot_key,
        "replacement_date": wash.replacement_date.isoformat(),
        "quantity": wash.quantity,
        "disallowed": wash.disallowed,
    }


def _bonds_held(
    repos: Repositories, gains: Sequence[RealizedGain], tax_year: int
) -> tuple[str, ...]:
    """The bonds disposed of, or held at any point, in *tax_year*. ADR 0041 §4."""
    bonds = {i.instrument_id: i.symbol for i in repos.instruments.all() if i.bond is not None}
    if not bonds:
        return ()
    first, last = date(tax_year, 1, 1), date(tax_year, 12, 31)
    held = {g.instrument_id for g in gains if g.instrument_id in bonds}
    for lot in repos.lots.acquired_between(set(bonds), date.min, last):
        if lot.closed_date is None or lot.closed_date >= first:
            held.add(lot.instrument_id)
    return tuple(sorted(bonds[i] for i in held))


def _tax_notes(summary: TaxSummary) -> tuple[str, ...]:
    """What the reader has to know before using any figure above.

    ADR 0017 §3. A report in which every basis is exact and one in which a
    sixth of it is reconstructed must not look identical, because the reader's
    next action differs.
    """
    notes = [
        "Rate components are shown separately so the effective rate is "
        "explainable rather than a magic number.",
        "A blank estimated tax means the account is sheltered -- inapplicable, not zero.",
    ]
    share = summary.approximate_basis_share
    if share:
        notes.append(
            f"{share:.1%} of the reported cost basis did not come from this "
            f"portfolio's own ledger. The 'Basis from' column says which rung "
            f"each disposition rests on; only 'derived' is portable's own "
            f"arithmetic."
        )
    if summary.unreportable:
        notes.append(
            f"INCOMPLETE: {len(summary.unreportable)} disposition(s) are excluded "
            f"from every total above, because no cost basis for them can be "
            f"derived from the available evidence. They are listed separately "
            f"with proceeds only — a gain measured from an arbitrary date is not "
            f"a gain. For those years the custodian's 1099-B is the authority."
        )
    if summary.wash_sale_disallowed:
        notes.append(
            f"Wash sales disallowed {summary.wash_sale_disallowed} of losses (ADR 0037)"
            + (
                f", of which {summary.wash_sale_permanent} is lost for good to a "
                "replacement in a sheltered account"
                if summary.wash_sale_permanent
                else ""
            )
            + ". The totals are the allowed gains."
        )
    if summary.wash_sales_manual:
        notes.append(
            f"INCOMPLETE: {len(summary.wash_sales_manual)} wash-sale pairing(s) are "
            "reported for manual handling: the replacement was disposed of before "
            "the loss sale, and the loss stays in the totals as allowed."
        )
    notes.append("Wash sales NOT detected: " + "; ".join(summary.wash_sales_not_detected) + ".")
    return tuple(notes)


@benchmark_app.command(name="show")
def show_benchmark() -> None:
    """The benchmark in effect, and its history (ADR 0030).

    With none assigned it is Cash (0%), the owner's default: a return of zero
    in every period, labelled as such. Each change of benchmark carries its
    date and reason, which PORT-GIPS-G04 requires to be disclosed.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        timeline = benchmarks.history(repos)
        current = benchmarks.in_effect(repos, ctx.as_of)
        replaced = benchmarks.replaced_assignments(repos)
        return CommandResult(
            command="benchmark show",
            table=Table(
                columns=(
                    Column("effective_from", "Effective From", ColumnKind.DATE),
                    Column("benchmark", "Benchmark"),
                    Column("return_type", "Return Type"),
                    Column("default", "Default", ColumnKind.BOOL),
                    Column("change_type", "Change"),
                ),
                rows=tuple(
                    {
                        "effective_from": (
                            a.effective_from.isoformat() if a.effective_from else None
                        ),
                        "benchmark": a.benchmark.name,
                        "return_type": str(a.benchmark.return_type),
                        "default": a.is_default,
                        "change_type": a.change_type,
                    }
                    for a in timeline
                ),
                title="Benchmark history",
                footnotes=tuple(a.disclosure for a in timeline)
                + tuple(
                    f"Replaced: {r['benchmark']}, assigned from {r['effective_from']} on "
                    f"{r['recorded']}, was replaced by {r['replaced_by']} on "
                    f"{r['replaced_on']} and is no longer read (ADR 0056)."
                    for r in replaced
                ),
            ),
            data={
                "as_of": ctx.as_of.isoformat(),
                "in_effect": current.benchmark.name,
                "description": current.benchmark.description,
                "is_default": current.is_default,
                "disclosures": [a.disclosure for a in timeline],
                "replaced": replaced,
            },
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


@benchmark_app.command(name="import")
def import_benchmark(
    index_file: Annotated[Path, typer.Argument(help="The .bmk index to copy from.")],
    restate: Annotated[
        str | None,
        typer.Option(
            "--restate",
            metavar="REASON",
            help="Replace levels already copied that the index now gives differently, "
            "and log each with this reason.",
        ),
    ] = None,
) -> None:
    """Copy a .bmk index's total-return levels and composition into the portfolio.

    ADR 0050, phase 3. The benchmark is named as the index is, and each level
    is sourced from the index file's inputs hash, so the portfolio stays
    self-contained. Run again, it adds the days that are new. A level already
    copied that the index gives differently is refused, with
    PT-E-BENCHMARK-RESTATEMENT, unless `--restate REASON`. The index must be
    built from its current inputs (`bmk build`). The index file is only read.

    Importing makes a benchmark available; `pt benchmark assign` makes it the
    portfolio's.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        year_end = periods.fiscal_year_end(repos)
        con = open_index(index_file, read_only=True)
        try:
            bmk_schema.check_openable(con, index_file)
            index = IndexRepositories(con)
            with ctx.write():
                report = benchmarks.import_index(
                    repos, index, year_end=year_end, restate_reason=restate
                )
        finally:
            con.close()
        verb = "Imported" if report.created else "Refreshed"
        return CommandResult(
            command="benchmark import",
            table=Table(
                columns=(Column("field", "Field"), Column("value", "Value")),
                rows=tuple(
                    {"field": field, "value": value}
                    for field, value in (
                        ("Benchmark", report.benchmark.name),
                        ("Levels", f"{report.first.isoformat()} to {report.last.isoformat()}"),
                        ("Added", str(report.added)),
                        ("Restated", str(report.restated)),
                        ("Unchanged", str(report.unchanged)),
                        (
                            "Compositions",
                            ", ".join(day.isoformat() for day in report.compositions) or "none",
                        ),
                        ("Source", report.source),
                    )
                ),
                title=f"{verb} {report.benchmark.name} from {index_file.name}",
                footnotes=(
                    "Total-return levels only: the price level is never a benchmark "
                    "(PORT-GIPS-G01).",
                ),
            ),
            data={
                "benchmark": report.benchmark.name,
                "created": report.created,
                "source": report.source,
                "first": report.first.isoformat(),
                "last": report.last.isoformat(),
                "added": report.added,
                "restated": report.restated,
                "unchanged": report.unchanged,
                "compositions": [day.isoformat() for day in report.compositions],
                "restate_reason": restate,
            },
            warnings=(
                (f"{report.restated} level(s) restated: {restate}",) if report.restated else ()
            ),
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


@benchmark_app.command(name="assign")
def assign_benchmark(
    name: Annotated[
        str, typer.Argument(help="The benchmark, as `pt benchmark show` names it.")
    ],
    effective_from: Annotated[str, typer.Option("--effective-from", help="Its first day.")],
    change_type: Annotated[
        str,
        typer.Option(
            "--change-type",
            help="prospective (from now on) or retroactive (replacing one already shown).",
        ),
    ],
    reason: Annotated[str, typer.Option("--reason", help="Why, as it will be disclosed.")],
    corrects: Annotated[
        bool,
        typer.Option(
            "--corrects",
            help="Replace the assignment in force from this exact date; it is kept "
            "as history. Retroactive only (ADR 0056).",
        ),
    ] = False,
) -> None:
    """Make a benchmark the portfolio's from a date (PORT-GIPS-G04).

    The change is disclosed with its date and reason: a prospective one while
    a report holds returns from before it, a retroactive one for a year from
    when it is recorded and while a report covers its date. The benchmark
    needs a level on or before the close before its first day. Before any
    assignment, the benchmark is Cash (0%) (ADR 0030).

    One date takes one benchmark. --corrects replaces the one already assigned
    from that date over every day it covered: it is kept, no longer read, and
    the change is disclosed naming it (ADR 0056).
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        first = resolve_date(effective_from, ctx, what="--effective-from")
        with ctx.write():
            made = benchmarks.assign(
                repos,
                name,
                effective_from=first,
                change_type=change_type,
                reason=reason,
                corrects=corrects,
            )
        return CommandResult(
            command="benchmark assign",
            data={
                "benchmark": made.benchmark.name,
                "effective_from": first.isoformat(),
                "change_type": made.change_type,
                "disclosure": made.disclosure,
            },
            warnings=(made.disclosure,),
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


@risk_free_app.command(name="assign")
def assign_risk_free(
    name: Annotated[str, typer.Argument(help="The series, as `pt benchmark import` named it.")],
    effective_from: Annotated[str, typer.Option("--effective-from", help="Its first day.")],
    reason: Annotated[str, typer.Option("--reason", help="Why, as it will be disclosed.")],
) -> None:
    """Make an imported index the portfolio's risk-free rate from a date (ADR 0051).

    The rate is a total-return index built by `bmk`, typically a T-bill fund
    held alone, copied in with `pt benchmark import`. It is named in full
    beside every Sharpe ratio (PORT-GIPS-F05). It needs a level on or before
    the close before its first day. Assigning it does not make it the
    benchmark. With no rate assigned, `pert risk` shows no Sharpe ratio.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        first = resolve_date(effective_from, ctx, what="--effective-from")
        with ctx.write():
            made = risk.assign_risk_free(repos, name, effective_from=first, reason=reason)
        return CommandResult(
            command="risk-free assign",
            data={
                "series": made.series.name,
                "effective_from": made.effective_from.isoformat(),
                "reason": made.reason,
            },
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


@risk_free_app.command(name="show")
def show_risk_free() -> None:
    """The risk-free rate in effect, and its history (ADR 0051)."""

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        timeline = risk.risk_free_history(repos)
        current = [rf for rf in timeline if rf.effective_from <= ctx.as_of]
        return CommandResult(
            command="risk-free show",
            table=Table(
                columns=(
                    Column("effective_from", "Effective From", ColumnKind.DATE),
                    Column("series", "Series"),
                    Column("reason", "Reason"),
                ),
                rows=tuple(
                    {
                        "effective_from": rf.effective_from.isoformat(),
                        "series": rf.series.name,
                        "reason": rf.reason,
                    }
                    for rf in timeline
                ),
                title="Risk-free rate history",
                footnotes=(
                    ()
                    if timeline
                    else (
                        "No risk-free rate is assigned, so `pert risk` shows no Sharpe "
                        "ratio. It is never computed over an assumed 0%.",
                    )
                ),
            ),
            data={
                "as_of": ctx.as_of.isoformat(),
                "in_effect": current[-1].series.name if current else None,
            },
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)
