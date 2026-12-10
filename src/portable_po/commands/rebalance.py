"""`po rebalance` -- one tax-aware solve across every account to a portfolio-level target.

Thin: it reads the flags, opens the `.port` and, for a `.bmk` target, the
index, calls :func:`portable_core.services.rebalance.rebalance`, and lays the
result out. The target is the allocation policy in force on ``--as-of`` or a
custom `.bmk`'s membership; every figure reported is the replay's, made
through `pt`'s engines and rolled back. Nothing is written (issue #36).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer

from portable_core.disclaimer import TAX_DISCLAIMER, WASH_SALES_NOT_DETECTED
from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate
from portable_core.optimize.tax_aware import TIE_BREAK
from portable_core.services import rebalance as service
from portable_core.services.optimization_inputs import book_from_index
from portable_core.services.proposal import (
    DEFAULT_LONG_TERM_WINDOW,
    DEFAULT_TOLERANCE,
    TaxAware,
)
from portable_po import state
from portable_po.commands import _shared as shared
from portable_po.commands.propose import (
    NOT_MODELLED,
    NOT_WRITTEN,
    TAX_MODEL,
    exclusion_json,
    number,
    realized_json,
    trade_json,
)

__all__ = ["SCHEMA", "rebalance_command"]

SCHEMA = "po-rebalance-1.2.json"

#: Stated on every rebalance: what the bands and the cash mean.
BANDS = (
    "A class inside its band before the trades is never sold, and is bought only up to "
    "its target. A class outside it is moved toward its target as far as the tax is "
    "worth, and may end still outside. Cash is what is left: each account keeps its own, "
    "and nothing is transferred between accounts."
)

#: Stated wherever asset location is weighed: what its drag is, and is not.
LOCATION = (
    "Drag is the tax a dollar held is expected to owe on its distributions in a year: "
    "its trailing twelve months' distributions per share over its price today, each kind "
    "at the rate the account's schedule in force sets for it, zero in a sheltered "
    "account. It is an estimate: next year's distributions are not last year's. Cash's "
    "interest is not counted."
)


def rebalance_command(
    to: Annotated[
        str,
        typer.Option(
            "--to",
            help=(
                "The target: `policy`, the allocation policy in force on --as-of, or a "
                "custom .bmk whose membership on --as-of is the target."
            ),
        ),
    ],
    tax_per_dollar_moved: Annotated[
        str | None,
        typer.Option(
            "--tax-per-dollar-moved",
            help=(
                "Required: the tax worth paying to move one dollar to the target. 0.05 "
                "sells a lot only where its tax is under 5 cents a dollar moved."
            ),
        ),
    ] = None,
    vehicle: Annotated[
        list[str] | None,
        typer.Option(
            "--vehicle",
            help=(
                "With --to policy: what a class is bought through, CLASS=SYMBOL in every "
                "account or ACCOUNT:CLASS=SYMBOL in one. Repeatable. An underweight class "
                "with none is refused."
            ),
        ),
    ] = None,
    band: Annotated[
        str | None,
        typer.Option(
            "--band",
            help=(
                "With a .bmk target: every class's band, absolute, in weight. Default 0. "
                "The policy states its own."
            ),
        ),
    ] = None,
    cash_weight: Annotated[
        str,
        typer.Option(
            "--cash-weight",
            help="With a .bmk target: the share of the portfolio left in cash.",
        ),
    ] = "0",
    no_sales: Annotated[
        bool,
        typer.Option(
            "--no-sales",
            help=(
                "Sell nothing: invest the cash the accounts hold, a contribution, in what "
                "is underweight."
            ),
        ),
    ] = False,
    raise_: Annotated[
        list[str] | None,
        typer.Option(
            "--raise",
            help=(
                "ACCOUNT=AMOUNT: leave that much more cash in the account, for a "
                "withdrawal; the target is the portfolio less it. Repeatable."
            ),
        ),
    ] = None,
    long_term_window: Annotated[
        int,
        typer.Option(
            "--long-term-window",
            help=(
                "A gain lot that turns long-term within this many days is not sold. "
                f"Default {DEFAULT_LONG_TERM_WINDOW}; 0 turns it off."
            ),
        ),
    ] = DEFAULT_LONG_TERM_WINDOW,
    cost_bps: Annotated[
        str,
        typer.Option(
            "--cost-bps",
            help="A cost per dollar traded, in basis points, weighed in the solve only.",
        ),
    ] = "0",
    tolerance: Annotated[
        str,
        typer.Option(
            "--tolerance",
            help=(
                "How far a replayed weight, by account or by class, may differ from the "
                f"proposal's own estimate. Default {DEFAULT_TOLERANCE}. Cash must agree "
                "to the cent."
            ),
        ),
    ] = str(DEFAULT_TOLERANCE),
    hold: Annotated[
        list[str] | None,
        typer.Option(
            "--hold",
            help="Keep this instrument as it is: counted, never traded. Repeatable.",
        ),
    ] = None,
    location_years: Annotated[
        str | None,
        typer.Option(
            "--location-years",
            help=(
                "Asset location: weigh this many years of each holding's drag, the tax "
                "its trailing distributions would owe where it is held, against the tax "
                "of moving it. No default: without it, where a holding sits is not weighed."
            ),
        ),
    ] = None,
    relocate: Annotated[
        bool,
        typer.Option(
            "--relocate",
            help=(
                "With --location-years: a class inside its band may be sold in one "
                "account and bought in another, its weight held, where the drag saved "
                "beats the tax."
            ),
        ),
    ] = False,
    distributions: Annotated[
        Path | None,
        typer.Option(
            "--distributions",
            help=(
                "With --location-years: a .bmk whose stored dividends give a holding's "
                "trailing year where the ledger cannot. Default: a .bmk target itself."
            ),
        ),
    ] = None,
    account: Annotated[
        list[str] | None,
        typer.Option(
            "--account",
            help=(
                "Trade this account; the others are counted toward the target and not "
                "traded. Repeatable. Default: every open invested account."
            ),
        ),
    ] = None,
    min_trade: shared.MinTradeOption = None,
    min_position: shared.MinPositionOption = None,
    max_holdings: shared.MaxHoldingsOption = None,
) -> None:
    """The trades that move a whole .port to its allocation policy, or to a .bmk.

    One solve across every account that trades, each keeping its own cash:
    nothing is transferred. It weighs dollars off the target, at
    --tax-per-dollar-moved, against each lot's tax, so a sale is made where
    it costs least, a sheltered account's before a taxable one's, and a
    large short-term gain is not realized to correct a small drift.

    A class inside its band before the trades is never sold, and is bought
    only up to its target. A class outside it is moved toward its target as
    far as the tax is worth, and may end still outside. --no-sales invests a
    contribution without selling; --raise leaves cash for a withdrawal.

    --location-years N weighs N years of each holding's drag where it is
    held: its trailing twelve months' distributions, by character, at each
    taxable account's rate, zero in a sheltered one. A holding with no
    complete trailing year, in the ledger or a .bmk, is refused. --relocate
    lets a class inside its band move between accounts for its drag.

    --min-trade keeps each account's trade in an instrument at nothing or at
    least that many dollars, --min-position keeps each holding a trade
    touches at nothing or at least that many, and --max-holdings caps the
    instruments each account ends holding. Each is checked again on the
    replay.

    #16's exclusions hold: a gain lot within --long-term-window days of
    long-term is kept, a loss sale and a purchase of anything substantially
    identical are never both made, and neither is a sale or a purchase the
    ledger's last 30 days would wash. Every trade is applied to the ledger
    through pt's engines and rolled back; the figures reported are that
    replay's, and must agree with the proposal's own estimate (exit 6
    otherwise). No commission is modelled. Nothing is written.
    """

    def action() -> CommandResult:
        kind, _ = state.book_file()
        if kind != "port":
            raise UsageError(
                "a rebalance trades a .port's holdings: name it with --port",
                remedy="po --port BOOK.port rebalance --to policy --tax-per-dollar-moved 0.05",
            )
        if tax_per_dollar_moved is None:
            raise UsageError(
                "po rebalance needs --tax-per-dollar-moved: the tax worth paying to move one "
                "dollar to the target. It has no default.",
                remedy="For example --tax-per-dollar-moved 0.05: sell where tax is under 5 "
                "cents a dollar moved.",
            )
        request = service.RebalanceRequest(
            tax=TaxAware(
                tax_per_dollar_moved=number(tax_per_dollar_moved, "--tax-per-dollar-moved"),
                long_term_window=long_term_window,
                cost_bps=number(cost_bps, "--cost-bps"),
                min_trade=shared.number(min_trade, "--min-trade"),
                min_position=shared.number(min_position, "--min-position"),
                max_holdings=max_holdings,
            ),
            vehicles=tuple(_vehicle(v) for v in vehicle or ()),
            band=None if band is None else number(band, "--band"),
            cash_weight=number(cash_weight, "--cash-weight"),
            accounts=tuple(account or ()),
            hold=frozenset(s.strip().upper() for s in hold or ()),
            no_sales=no_sales,
            raises=tuple(_raise(r) for r in raise_ or ()),
            tolerance=number(tolerance, "--tolerance"),
            location_years=(
                None if location_years is None else number(location_years, "--location-years")
            ),
            relocate=relocate,
        )
        if distributions is not None and location_years is None:
            raise UsageError(
                "--distributions gives trailing distributions for asset location, and no "
                "--location-years asks for it",
                remedy="Give --location-years N, or drop --distributions.",
            )
        on = state.as_of()
        path = None if to == service.POLICY else Path(to)
        index = None if path is None else state.open_index_file(path)
        model = None if index is None else book_from_index(index, on)
        source = index if distributions is None else state.open_index_file(distributions)
        ctx = state.open_portfolio()
        repos = ctx.require_portfolio()
        found = service.rebalance(
            repos,
            model,
            request,
            as_of=on,
            staleness_tolerance_days=int(ctx.config.get("staleness_tolerance_days", 5)),
            distributions=source if location_years is not None else None,
        )
        return _render(found, path, ctx.portfolio_name() or "portfolio")

    state.dispatch(action)


def _vehicle(text: str) -> service.Vehicle:
    """``CLASS=SYMBOL`` or ``ACCOUNT:CLASS=SYMBOL``."""
    left, sep, symbol = text.partition("=")
    if not sep or not left.strip() or not symbol.strip():
        raise UsageError(
            f"--vehicle {text!r}: expected CLASS=SYMBOL or ACCOUNT:CLASS=SYMBOL",
            remedy="For example --vehicle bonds=BND, or --vehicle IRA:bonds=BND.",
        )
    account, colon, asset_class = left.partition(":")
    if not colon:
        account, asset_class = "", left
    return service.Vehicle(
        asset_class=asset_class.strip(),
        symbol=symbol.strip().upper(),
        account=account.strip() or None,
    )


def _raise(text: str) -> service.Raise:
    """``ACCOUNT=AMOUNT``."""
    account, sep, amount = text.rpartition("=")
    if not sep or not account.strip():
        raise UsageError(
            f"--raise {text!r}: expected ACCOUNT=AMOUNT",
            remedy="For example --raise Brokerage=25000.",
        )
    return service.Raise(account=account.strip(), amount=number(amount, "--raise"))


# ── JSON ─────────────────────────────────────────────────────────────────────


def _account(a: Any, raised: dict[str, Decimal]) -> dict[str, Any]:
    return {
        "account": a.account.name,
        "account_type": str(a.account.account_type),
        "allows_fractional": a.account.allows_fractional,
        "relief_method": None if a.relief_method is None else str(a.relief_method),
        "market_value": a.market_value,
        "held": list(a.held),
        "held_value": a.held_value,
        "cash_before": a.cash_before,
        "cash_after": a.cash_after,
        "estimated_cash_after": a.estimated.cash_after,
        "raised": raised.get(a.account.name),
        "buys_capped_to_cash": a.capped,
        "trades": [trade_json(t) for t in a.trades],
        "weights": [
            {
                "asset": w.asset,
                "estimated": w.estimated,
                "replayed": w.replayed,
                "difference": w.difference,
            }
            for w in a.weights
        ],
        "realized": [realized_json(r) for r in a.realized],
        "replayed_tax": a.replayed_tax,
        "estimated_tax": a.estimated_tax,
        "model_tax": a.model_tax,
    }


def _class(c: service.ClassLine) -> dict[str, Any]:
    return {
        "asset_class": c.asset_class,
        "target": c.target,
        "band": c.band,
        "value_before": c.value_before,
        "weight_before": c.weight_before,
        "status_before": c.status_before,
        "inside_band_before": c.most_bought is not None,
        "most_bought": c.most_bought,
        "vehicles": list(c.vehicles),
        "estimated_weight": c.estimated_weight,
        "value_after": c.value_after,
        "weight_after": c.weight_after,
        "status_after": c.status_after,
        "difference": c.difference,
    }


def _target(found: service.Rebalance, path: Path | None) -> dict[str, Any]:
    policy = found.policy
    return {
        "kind": "policy" if found.target is None else "index",
        "policy": None
        if policy is None
        else {
            "policy_id": policy.policy_id,
            "effective_from": policy.effective_from.isoformat(),
        },
        "index": None
        if found.target is None
        else {
            "file": str(path),
            "index_name": found.target.name,
            "as_of": found.target.as_of.isoformat(),
            "members": [
                {
                    "asset": t.asset,
                    "weight": t.weight,
                    "symbol": t.instrument.symbol,
                    "matched_by": t.matched_by,
                }
                for t in found.targets
            ],
        },
    }


def _data(found: service.Rebalance, path: Path | None) -> dict[str, Any]:
    request, report = found.request, found.tax_model
    raised = {r.account: r.amount for r in request.raises}
    return {
        "is_proposal": True,
        "statement": NOT_WRITTEN,
        "target": _target(found, path),
        "parameters": {
            "tax_per_dollar_moved": request.tax.tax_per_dollar_moved,
            "long_term_window_days": request.tax.long_term_window,
            "cost_bps": request.tax.cost_bps,
            "vehicles": [
                {"asset_class": v.asset_class, "symbol": v.symbol, "account": v.account}
                for v in request.vehicles
            ],
            "band": request.band,
            "cash_weight": request.cash_weight,
            "accounts": list(request.accounts),
            "hold": sorted(request.hold),
            "no_sales": request.no_sales,
            "raises": [{"account": r.account, "amount": r.amount} for r in request.raises],
            "tolerance": request.tolerance,
            "location_years": request.location_years,
            "relocate": request.relocate,
        },
        "bands": BANDS,
        "portfolio": {
            "total_before": found.total_before,
            "raised": found.raised,
            "total_after": found.total_after,
            "distance_before": found.distance_before,
            "distance_after": found.distance_after,
        },
        "classes": [_class(c) for c in found.classes],
        "location": _location(found.location),
        "limits": shared.limits_json(found.limits),
        "tax_model": {
            "statement": TAX_MODEL,
            "objective": "tax_per_dollar_moved x dollars off target + tax + location_years x "
            "drag + cost x dollars traded",
            "tie_break_per_dollar_traded": TIE_BREAK,
            "loss_treatment": "a negative tax at the lot's own rate; not netted, limited or "
            "carried forward",
            "objective_value": report.objective,
            "model_tax": report.model_tax,
            "model_distance": report.model_distance,
            "harvested": list(report.harvested),
            "deferred": list(report.deferred),
            "excluded_lots": [exclusion_json(e) for e in report.excluded_lots],
            "excluded_buys": [exclusion_json(e) for e in report.excluded_buys],
            **shared.solve_json(report.solved),
        },
        "commissions_modelled": False,
        "accounts": [_account(a, raised) for a in found.accounts],
        "counted": [{"account": name, "reason": why} for name, why in found.counted],
        "wash_sales": [
            {"account": w.account, "symbol": w.symbol, "message": w.message}
            for w in found.washes
        ],
        "check": {
            "cash": "agrees to the cent in every account",
            "tolerance": request.tolerance,
            "largest_weight_difference": found.largest_difference,
            "tax": (
                "the replay's equals the sale path's estimate to the cent in every taxable "
                "account, and the model's is within a cent of it for each lot sold; no "
                "wash sale was found"
            ),
        },
        "tax_disclaimer": TAX_DISCLAIMER,
        "wash_sales_not_detected": list(WASH_SALES_NOT_DETECTED),
    }


def _location(found: service.Location | None) -> dict[str, Any] | None:
    if found is None:
        return None
    return {
        "statement": LOCATION,
        "years": found.years,
        "relocate": found.relocate,
        "yields": [
            {
                "symbol": y.instrument.symbol,
                "source": y.source,
                "account": y.account,
                "after": y.after.isoformat(),
                "through": y.through.isoformat(),
                "price": y.price,
                "yield": y.total,
                "by_kind": {str(kind): part for kind, part in y.by_kind().items()},
                "distributions": [
                    {
                        "ex_date": d.ex_date.isoformat(),
                        "kind": str(d.kind),
                        "per_share": d.per_share,
                        "source": d.source,
                    }
                    for d in y.distributions
                ],
            }
            for y in found.yields
        ],
        "drags": [
            {
                "account": d.account,
                "symbol": d.symbol,
                "per_year": d.per_year,
                "parts": [
                    {"kind": str(kind), "yield": part, "rate": rate_}
                    for kind, part, rate_ in d.parts
                ],
            }
            for d in found.drags
        ],
        "holdings": [_location_line(line) for line in found.lines],
        "drag_before": found.drag_before,
        "drag_after": found.drag_after,
        "model_drag": found.model_drag,
    }


def _location_line(line: service.LocationLine) -> dict[str, Any]:
    return {
        "account": line.account,
        "symbol": line.symbol,
        "per_year": line.per_year,
        "value_before": line.value_before,
        "value_after": line.value_after,
        "drag_before": line.drag_before,
        "drag_after": line.drag_after,
    }


# ── the page ─────────────────────────────────────────────────────────────────


def _notes(found: service.Rebalance) -> list[str]:
    request, report = found.request, found.tax_model
    notes = [NOT_WRITTEN]
    if found.policy is not None:
        notes.append(
            f"Target: the allocation policy in force on {found.as_of.isoformat()}, "
            f"effective from {found.policy.effective_from.isoformat()}."
        )
    elif found.target is not None:
        notes.append(
            f"Target: {found.target.name}'s membership on {found.as_of.isoformat()}, each "
            f"member a class of its own, {rate(request.cash_weight)} in cash, every band "
            f"{rate(request.band or Decimal(0))}."
        )
    notes.append(BANDS)
    notes.append(
        f"Off target: {found.distance_before} before, {found.distance_after} after, of "
        f"{found.total_before}"
        + (f", after raising {found.raised}" if found.raised else "")
        + "."
    )
    notes.append(TAX_MODEL)
    notes.append(
        f"Weighed at {request.tax.tax_per_dollar_moved} of tax per dollar moved, "
        f"{request.tax.cost_bps} bp a dollar traded, and a {request.tax.long_term_window}-"
        "day long-term window. " + shared.solver_note(report.solved)
    )
    if request.no_sales:
        notes.append("--no-sales: nothing is sold; only cash is invested.")
    notes.extend(shared.limits_notes(found.limits))
    if found.location is not None:
        where = found.location
        notes.append(LOCATION)
        notes.append(
            f"Asset location: {where.years} years of drag weighed; drag "
            f"{where.drag_before} a year before, {where.drag_after} after, in the taxable "
            "accounts. "
            + (
                "--relocate: a class inside its band may move between accounts, its weight "
                "held."
                if where.relocate
                else "Bands hold: location steers only the trades the rebalance makes."
            )
        )
        notes.extend(
            f"Trailing year of {y.instrument.symbol}: {rate(y.total)}, from "
            + (f"the ledger ({y.account})" if y.account else y.source)
            + f", {y.after.isoformat()} to {y.through.isoformat()}."
            for y in where.yields
        )
    notes.append(
        "Replayed through pt's engines and rolled back: cash agrees with the proposal's "
        "own estimate to the cent in every account, and the largest weight difference, by "
        f"account or by class, is {found.largest_difference} (tolerance "
        f"{request.tolerance}). The figures shown are the replay's."
    )
    if report.harvested:
        notes.append(
            f"Harvested: {', '.join(report.harvested)}; nothing substantially identical is "
            "bought in any account."
        )
    if report.deferred:
        notes.append(
            f"Not harvested, so that a purchase could be made: {', '.join(report.deferred)}."
        )
    notes.extend(
        f"Not sold: {e.account} {e.symbol}"
        + (f" @{e.lot_key}" if e.lot_key else "")
        + f", {e.detail}."
        for e in report.excluded_lots
    )
    notes.extend(f"Not bought: {e.symbol}, {e.detail}." for e in report.excluded_buys)
    for c in found.classes:
        if c.status_after != service.INSIDE:
            notes.append(
                f"{c.asset_class} ends {c.status_after} its band: {rate(c.weight_after)} "
                f"against {rate(c.target)} ± {rate(c.band)}."
            )
    for name, why in found.counted:
        notes.append(f"{name} counted, not traded: {why}.")
    for w in found.washes:
        notes.append(f"Wash sale, {w.account} {w.symbol}: {w.message}")
    notes.append(NOT_MODELLED)
    notes.append("Wash sales not detected: " + "; ".join(WASH_SALES_NOT_DETECTED) + ".")
    return notes


def _render(found: service.Rebalance, path: Path | None, portfolio: str) -> CommandResult:
    name = "its policy" if found.target is None else found.target.name
    trades = Table(
        title=f"Trades: {portfolio} to {name}, {found.as_of.isoformat()}",
        columns=(
            Column("account", "Account"),
            Column("side", "Side"),
            Column("symbol", "Symbol"),
            Column("quantity", "Quantity", ColumnKind.QUANTITY),
            Column("price", "Price", ColumnKind.PRICE),
            Column("gross_amount", "Amount", ColumnKind.MONEY),
            Column("lots", "Lots"),
        ),
        rows=tuple(trade_json(t) for t in found.trades),
    )
    classes = Table(
        title="Classes (replayed)",
        columns=(
            Column("asset_class", "Class"),
            Column("target", "Target", ColumnKind.RATE),
            Column("band", "Band", ColumnKind.RATE),
            Column("weight_before", "Before", ColumnKind.RATE),
            Column("status_before", "Was"),
            Column("weight_after", "After", ColumnKind.RATE),
            Column("status_after", "Is"),
        ),
        rows=tuple(_class(c) for c in found.classes),
    )
    cash = Table(
        title="Cash by account (replayed)",
        columns=(
            Column("account", "Account"),
            Column("market_value", "Value", ColumnKind.MONEY),
            Column("cash_before", "Cash before", ColumnKind.MONEY),
            Column("cash_after", "Cash after", ColumnKind.MONEY),
            Column("raised", "Raised", ColumnKind.MONEY),
            Column("replayed_tax", "Est. tax", ColumnKind.MONEY),
        ),
        rows=tuple(
            {
                "account": a.account.name,
                "market_value": a.market_value,
                "cash_before": a.cash_before,
                "cash_after": a.cash_after,
                "raised": next(
                    (r.amount for r in found.request.raises if r.account == a.account.name),
                    None,
                ),
                "replayed_tax": a.replayed_tax,
            }
            for a in found.accounts
        ),
    )
    realized = Table(
        title="Lots sold (replayed)",
        columns=(
            Column("account", "Account"),
            Column("symbol", "Symbol"),
            Column("lot_key", "Lot"),
            Column("holding_period", "Term"),
            Column("quantity", "Quantity", ColumnKind.QUANTITY),
            Column("proceeds", "Proceeds", ColumnKind.MONEY),
            Column("gain", "Gain", ColumnKind.MONEY),
            Column("estimated_tax", "Est. tax", ColumnKind.MONEY),
        ),
        rows=tuple(realized_json(r) for a in found.accounts for r in a.realized),
    )
    sections: tuple[Table, ...] = (classes, cash, realized)
    if found.location is not None:
        sections = (
            classes,
            Table(
                title="Drag by taxable holding, a year (replayed)",
                columns=(
                    Column("account", "Account"),
                    Column("symbol", "Symbol"),
                    Column("per_year", "Drag", ColumnKind.RATE),
                    Column("value_before", "Before", ColumnKind.MONEY),
                    Column("drag_before", "Drag before", ColumnKind.MONEY),
                    Column("value_after", "After", ColumnKind.MONEY),
                    Column("drag_after", "Drag after", ColumnKind.MONEY),
                ),
                rows=tuple(_location_line(line) for line in found.location.lines),
            ),
            cash,
            realized,
        )
    return CommandResult(
        command="rebalance",
        table=trades,
        sections=(*sections, *shared.limits_table(found.limits)),
        data=_data(found, path),
        warnings=found.warnings,
        as_of=found.as_of,
        portfolio=portfolio,
        disclaimer=TAX_DISCLAIMER,
        schema_ref=SCHEMA,
        human_data=False,
        notes=tuple(_notes(found)),
    )
