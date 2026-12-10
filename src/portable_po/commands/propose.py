"""`po propose` -- the trades that move a `.port` to a target, replayed before they are shown.

Thin: it reads the flags, opens the `.port` and the target `.bmk`, calls
:func:`portable_core.services.proposal.propose`, and lays the result out.
Every figure it reports -- cash, weights, realized gains, tax and wash sales
-- is the replay's, made through `pt`'s engines and rolled back. Nothing is
written: the `.port` is byte-identical afterwards (issue #15).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from portable_core.disclaimer import TAX_DISCLAIMER, WASH_SALES_NOT_DETECTED
from portable_core.domain.enums import ReliefMethod
from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate
from portable_core.optimize.tax_aware import TIE_BREAK
from portable_core.services import proposal as service
from portable_core.services.optimization_inputs import book_from_index
from portable_po import state
from portable_po.commands import _shared as shared

__all__ = [
    "NOT_MODELLED",
    "NOT_WRITTEN",
    "SCHEMA",
    "TAX_MODEL",
    "exclusion_json",
    "number",
    "propose_command",
    "realized_json",
    "trade_json",
]

SCHEMA = "po-propose-1.2.json"

#: Stated on every proposal, in every format.
NOT_WRITTEN = (
    "A proposal, not a record: po never writes the ledger. The trades were applied to "
    "the ledger in a rehearsal and rolled back; they are recorded when their fills are "
    "imported from the broker."
)
NOT_MODELLED = (
    "No commission or fee is modelled. Each trade is priced at the price its instrument "
    "is valued at on --as-of; a fill at another price moves every figure."
)
#: Stated on every tax-aware proposal: what the solve weighed, and what it could not.
TAX_MODEL = (
    "Tax-aware: the trades are the solve's, a mixed-integer linear program through HiGHS "
    "that weighs dollars off target, priced at --tax-per-dollar-moved, against each lot's "
    "tax: its gain times the rate in force for its holding period on --as-of, zero in a "
    "sheltered account. A loss counts as a negative tax at the lot's own rate; nothing "
    "nets it against gains, limits it, or carries it forward (ADR 0011). Risk and "
    "expected return enter only through the target."
)


def propose_command(
    target: Annotated[
        Path,
        typer.Option(
            "--target",
            help="The custom .bmk whose membership on --as-of is the target.",
        ),
    ],
    cash_weight: Annotated[
        str,
        typer.Option(
            "--cash-weight",
            help="The share of each account left in cash; the target is scaled to the rest.",
        ),
    ] = "0",
    tolerance: Annotated[
        str,
        typer.Option(
            "--tolerance",
            help=(
                "How far a replayed weight may differ from the proposal's own estimate. "
                f"Default {service.DEFAULT_TOLERANCE}, a basis point. Cash must agree "
                "to the cent."
            ),
        ),
    ] = str(service.DEFAULT_TOLERANCE),
    relief: Annotated[
        str | None,
        typer.Option(
            "--relief",
            help=(
                "The rule sales choose lots by in every account: fifo, lifo, hifo, lofo "
                "or avg. Default: each account's own. Required where an account's is spec."
            ),
        ),
    ] = None,
    hold: Annotated[
        list[str] | None,
        typer.Option(
            "--hold",
            help="Keep this instrument as it is, outside the proposal. Repeatable.",
        ),
    ] = None,
    account: Annotated[
        list[str] | None,
        typer.Option("--account", help="Propose for this account only. Repeatable."),
    ] = None,
    tax_aware: Annotated[
        bool,
        typer.Option(
            "--tax-aware",
            help=(
                "Choose the trades and the lots by a solve that weighs dollars off "
                "target against the tax each lot's sale costs, harvests losses, and "
                "excludes wash sales (issue #16). Needs --tax-per-dollar-moved."
            ),
        ),
    ] = False,
    tax_per_dollar_moved: Annotated[
        str | None,
        typer.Option(
            "--tax-per-dollar-moved",
            help=(
                "With --tax-aware, required: the tax worth paying to move one dollar to "
                "the target. 0.05 sells a lot only where its tax is under 5 cents a "
                "dollar sold."
            ),
        ),
    ] = None,
    long_term_window: Annotated[
        int | None,
        typer.Option(
            "--long-term-window",
            help=(
                "With --tax-aware: a gain lot that turns long-term within this many days "
                f"is not sold. Default {service.DEFAULT_LONG_TERM_WINDOW}; 0 turns it off."
            ),
        ),
    ] = None,
    cost_bps: Annotated[
        str | None,
        typer.Option(
            "--cost-bps",
            help=(
                "With --tax-aware: a cost per dollar traded, in basis points, weighed in "
                "the solve only. Default 0."
            ),
        ),
    ] = None,
    min_trade: shared.MinTradeOption = None,
    min_position: shared.MinPositionOption = None,
    max_holdings: shared.MaxHoldingsOption = None,
) -> None:
    """The trades that move each account of a .port to a target.

    The target is a custom .bmk's declared membership on --as-of, each
    security matched to an instrument of the .port by fafnir id, then by
    symbol. Each account moves to it on its own: its value, less what --hold
    keeps, less --cash-weight of it, is spread over the target's weights, in
    whole shares where the account holds whole shares. Cash is never pooled
    across accounts, and buys never spend more than an account has after its
    own sales.

    Sales designate their lots by lineage, as `pt sell --lots` takes them,
    chosen by --relief or the account's own rule; an account that relieves
    by specific identification is refused a sale unless --relief names one.

    With --tax-aware, a solve chooses the trades and the lots instead: it
    weighs dollars off target, at --tax-per-dollar-moved, against each lot's
    tax at the rate in force for its holding period, so a loss is harvested
    where it is worth more than the distance it leaves. A loss sale and a
    purchase of anything declared substantially identical, in any account,
    are never both proposed; a loss the ledger's last 30 days would wash is
    not sold, a buy that would wash a loss realized in them is not made, and a
    gain lot within --long-term-window days of long-term is kept. Each is
    listed. The tax the replay records must equal the sale path's estimate to
    the cent.

    With --tax-aware, --min-trade keeps each account's trade in an instrument
    at nothing or at least that many dollars, --min-position keeps each
    holding a trade touches at nothing or at least that many, and
    --max-holdings caps the instruments each account ends holding (issue #36).
    Each is checked again on the replay.

    Every trade is then applied to the ledger through pt's engines and rolled
    back. The cash, weights, realized gains, tax and wash sales reported are
    that replay's. Where the replay's cash differs from the proposal's own
    estimate by a cent, or a weight by more than --tolerance, nothing is shown
    and the difference is reported (exit 6). No commission is modelled.
    Nothing is written: po never writes the ledger.
    """

    def action() -> CommandResult:
        kind, _ = state.book_file()
        if kind != "port":
            raise UsageError(
                "a proposal trades a .port's holdings: name it with --port",
                remedy="po --port BOOK.port propose --target MODEL.bmk",
            )
        request = service.Request(
            cash_weight=number(cash_weight, "--cash-weight"),
            tolerance=number(tolerance, "--tolerance"),
            relief=shared.choice(ReliefMethod, relief, "--relief"),
            hold=frozenset(s.strip().upper() for s in hold or ()),
            accounts=tuple(account or ()),
            tax_aware=_tax_aware(
                tax_aware,
                tax_per_dollar_moved,
                long_term_window,
                cost_bps,
                limits=(min_trade, min_position, max_holdings),
            ),
        )
        on = state.as_of()
        model = book_from_index(state.open_index_file(target), on)
        ctx = state.open_portfolio()
        repos = ctx.require_portfolio()
        found = service.propose(
            repos,
            model,
            request,
            as_of=on,
            staleness_tolerance_days=int(ctx.config.get("staleness_tolerance_days", 5)),
        )
        return _render(found, target, ctx.portfolio_name() or "portfolio")

    state.dispatch(action)


def _tax_aware(
    wanted: bool,
    per_dollar: str | None,
    window: int | None,
    cost: str | None,
    *,
    limits: tuple[str | None, str | None, int | None] = (None, None, None),
) -> service.TaxAware | None:
    """``--tax-aware``'s parameters, refused where one is given without it."""
    min_trade, min_position, max_holdings = limits
    if not wanted:
        given = [
            flag
            for flag, value in (
                ("--tax-per-dollar-moved", per_dollar),
                ("--long-term-window", window),
                ("--cost-bps", cost),
                ("--min-trade", min_trade),
                ("--min-position", min_position),
                ("--max-holdings", max_holdings),
            )
            if value is not None
        ]
        if given:
            raise UsageError(
                f"{', '.join(given)} weigh(s) a tax-aware solve, and --tax-aware was not given",
                remedy="Add --tax-aware, or drop them.",
            )
        return None
    if per_dollar is None:
        raise UsageError(
            "--tax-aware needs --tax-per-dollar-moved: the tax worth paying to move one "
            "dollar to the target. It has no default.",
            remedy="For example --tax-per-dollar-moved 0.05: sell where tax is under 5 cents "
            "a dollar sold.",
        )
    return service.TaxAware(
        tax_per_dollar_moved=number(per_dollar, "--tax-per-dollar-moved"),
        long_term_window=service.DEFAULT_LONG_TERM_WINDOW if window is None else window,
        cost_bps=number(cost or "0", "--cost-bps"),
        min_trade=shared.number(min_trade, "--min-trade"),
        min_position=shared.number(min_position, "--min-position"),
        max_holdings=max_holdings,
    )


def number(text: str, flag: str) -> Any:
    found = shared.number(text, flag)
    assert found is not None
    return found


# ── JSON ─────────────────────────────────────────────────────────────────────


def trade_json(t: service.Trade) -> dict[str, Any]:
    return {
        "account": t.account,
        "side": str(t.side),
        "symbol": t.symbol,
        "quantity": t.quantity,
        "price": t.price,
        "price_date": t.price_date.isoformat(),
        "gross_amount": t.gross_amount,
        "relief_method": None if t.relief_method is None else str(t.relief_method),
        "lots": t.lots,
    }


def realized_json(r: service.Realized) -> dict[str, Any]:
    return {
        "account": r.account,
        "symbol": r.symbol,
        "lot_key": r.lot_key,
        "holding_period_start": r.holding_period_start.isoformat(),
        "quantity": r.quantity,
        "proceeds": r.proceeds,
        "cost_basis": r.cost_basis,
        "gain": r.gain,
        "holding_period": str(r.holding_period),
        "days_held": r.days_held,
        "wash_sale_disallowed": r.wash_sale_disallowed,
        "is_taxable": r.is_taxable,
        "estimated_tax": r.estimated_tax,
    }


def _account(a: service.AccountProposal) -> dict[str, Any]:
    return {
        "account": a.account.name,
        "account_type": str(a.account.account_type),
        "allows_fractional": a.account.allows_fractional,
        "relief_method": None if a.relief_method is None else str(a.relief_method),
        "market_value": a.market_value,
        "held": list(a.held),
        "held_value": a.held_value,
        "investable": a.investable,
        "cash_before": a.cash_before,
        "cash_after": a.cash_after,
        "estimated_cash_after": a.estimated.cash_after,
        "buys_capped_to_cash": a.capped,
        "trades": [trade_json(t) for t in a.trades],
        "weights": [
            {
                "asset": w.asset,
                "target": w.target,
                "estimated": w.estimated,
                "replayed": w.replayed,
                "residual": w.residual,
                "difference": w.difference,
            }
            for w in a.weights
        ],
        "realized": [realized_json(r) for r in a.realized],
        "distance_before": a.distance_before,
        "distance_after": a.distance_after,
        "replayed_tax": a.replayed_tax,
        "estimated_tax": a.estimated_tax,
        "model_tax": a.model_tax,
    }


def exclusion_json(e: service.Exclusion) -> dict[str, Any]:
    return {
        "reason": str(e.reason),
        "account": e.account,
        "symbol": e.symbol,
        "lot_key": e.lot_key,
        "detail": e.detail,
    }


def _tax_model(found: service.Proposal) -> dict[str, Any] | None:
    report, tax = found.tax_model, found.request.tax_aware
    if report is None or tax is None:
        return None
    return {
        "statement": TAX_MODEL,
        "objective": "tax_per_dollar_moved x dollars off target + tax + cost x dollars traded",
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
    }


def _data(found: service.Proposal, path: Path) -> dict[str, Any]:
    request = found.request
    return {
        "is_proposal": True,
        "statement": NOT_WRITTEN,
        "target": {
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
        "parameters": {
            "cash_weight": request.cash_weight,
            "tolerance": request.tolerance,
            "relief": None if request.relief is None else str(request.relief),
            "hold": sorted(request.hold),
            "accounts": list(request.accounts),
            "tax_aware": None
            if request.tax_aware is None
            else {
                "tax_per_dollar_moved": request.tax_aware.tax_per_dollar_moved,
                "long_term_window_days": request.tax_aware.long_term_window,
                "cost_bps": request.tax_aware.cost_bps,
            },
        },
        "lot_choice": "rule" if request.tax_aware is None else "solve",
        "tax_model": _tax_model(found),
        "limits": shared.limits_json(found.limits),
        "commissions_modelled": False,
        "accounts": [_account(a) for a in found.accounts],
        "skipped": [{"account": name, "reason": why} for name, why in found.skipped],
        "wash_sales": [
            {"account": w.account, "symbol": w.symbol, "message": w.message}
            for w in found.washes
        ],
        "check": {
            "cash": "agrees to the cent in every account",
            "tolerance": request.tolerance,
            "largest_weight_difference": found.largest_difference,
            "tax": None
            if found.tax_model is None
            else (
                "the replay's equals the sale path's estimate to the cent in every taxable "
                "account, and the model's is within a cent of it for each lot sold; no "
                "wash sale was found"
            ),
        },
        "tax_disclaimer": TAX_DISCLAIMER,
        "wash_sales_not_detected": list(WASH_SALES_NOT_DETECTED),
    }


# ── the page ─────────────────────────────────────────────────────────────────


def _notes(found: service.Proposal) -> list[str]:
    request = found.request
    notes = [NOT_WRITTEN]
    notes.append(
        f"Target: {found.target.name}'s membership on {found.as_of.isoformat()}, "
        + ", ".join(f"{t.asset} {rate(t.weight)}" for t in found.targets)
        + f"; each account invests all but {rate(request.cash_weight)} of what it does "
        "not hold out, and trades whole shares unless it holds fractions."
    )
    notes.append(
        "Replayed through pt's engines and rolled back: cash agrees with the proposal's "
        "own estimate to the cent in every account, and the largest weight difference is "
        f"{found.largest_difference} (tolerance {request.tolerance}). The figures shown "
        "are the replay's."
    )
    report, tax = found.tax_model, request.tax_aware
    if report is not None and tax is not None:
        notes.append(TAX_MODEL)
        notes.append(
            f"Weighed at {tax.tax_per_dollar_moved} of tax per dollar moved to the target, "
            f"{tax.cost_bps} bp a dollar traded, and a {tax.long_term_window}-day "
            "long-term window. " + shared.solver_note(report.solved)
        )
        if report.harvested:
            notes.append(
                f"Harvested: {', '.join(report.harvested)}; nothing substantially identical "
                "is bought in any account."
            )
        if report.deferred:
            notes.append(
                "Not harvested, so that a purchase could be made: "
                f"{', '.join(report.deferred)}."
            )
        notes.extend(
            f"Not sold: {e.account} {e.symbol} @{e.lot_key}, {e.detail}."
            for e in report.excluded_lots
        )
        notes.extend(f"Not bought: {e.symbol}, {e.detail}." for e in report.excluded_buys)
    notes.extend(shared.limits_notes(found.limits))
    for a in found.accounts:
        parts = []
        if a.relief_method is not None and report is not None:
            parts.append("sales designate the lots the solve chose")
        elif a.relief_method is not None:
            parts.append(f"sales choose lots by {a.relief_method}")
        if a.held:
            parts.append(f"{', '.join(a.held)} held as it is")
        if a.capped:
            parts.append("buys scaled down to the cash on hand after its sales")
        if parts:
            notes.append(f"{a.account.name}: {'; '.join(parts)}.")
    for name, why in found.skipped:
        notes.append(f"{name} left out: {why}.")
    for w in found.washes:
        notes.append(f"Wash sale, {w.account} {w.symbol}: {w.message}")
    notes.append(NOT_MODELLED)
    notes.append("Wash sales not detected: " + "; ".join(WASH_SALES_NOT_DETECTED) + ".")
    return notes


def _render(found: service.Proposal, path: Path, portfolio: str) -> CommandResult:
    trades = Table(
        title=f"Trades: {portfolio} to {found.target.name}, {found.as_of.isoformat()}",
        columns=(
            Column("account", "Account"),
            Column("side", "Side"),
            Column("symbol", "Symbol"),
            Column("quantity", "Quantity", ColumnKind.QUANTITY),
            Column("price", "Price", ColumnKind.PRICE),
            Column("gross_amount", "Amount", ColumnKind.MONEY),
            Column("lots", "Lots"),
        ),
        rows=tuple(
            {**trade_json(t), "lots": t.lots or ("average cost" if t.relief_method else None)}
            for t in found.trades
        ),
    )
    cash = Table(
        title="Cash by account (replayed)",
        columns=(
            Column("account", "Account"),
            Column("market_value", "Value", ColumnKind.MONEY),
            Column("held_value", "Held out", ColumnKind.MONEY),
            Column("investable", "Invested", ColumnKind.MONEY),
            Column("cash_before", "Cash before", ColumnKind.MONEY),
            Column("cash_after", "Cash after", ColumnKind.MONEY),
            Column("distance_before", "Off target before", ColumnKind.MONEY),
            Column("distance_after", "Off target after", ColumnKind.MONEY),
            Column("replayed_tax", "Est. tax", ColumnKind.MONEY),
        ),
        rows=tuple(
            {
                "account": a.account.name,
                "market_value": a.market_value,
                "held_value": a.held_value,
                "investable": a.investable,
                "cash_before": a.cash_before,
                "cash_after": a.cash_after,
                "distance_before": a.distance_before,
                "distance_after": a.distance_after,
                "replayed_tax": a.replayed_tax,
            }
            for a in found.accounts
        ),
    )
    weights = Table(
        title="Weights by account (replayed): the residual is what whole shares leave",
        columns=(
            Column("account", "Account"),
            Column("asset", "Asset"),
            Column("target", "Target", ColumnKind.RATE),
            Column("replayed", "After", ColumnKind.RATE),
            Column("residual", "Residual", ColumnKind.RATE),
        ),
        rows=tuple(
            {
                "account": a.account.name,
                "asset": w.asset,
                "target": w.target,
                "replayed": w.replayed,
                "residual": w.residual,
            }
            for a in found.accounts
            for w in a.weights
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
            Column("cost_basis", "Basis", ColumnKind.MONEY),
            Column("gain", "Gain", ColumnKind.MONEY),
            Column("wash_sale_disallowed", "Wash disallowed", ColumnKind.MONEY),
            Column("estimated_tax", "Est. tax", ColumnKind.MONEY),
        ),
        rows=tuple(realized_json(r) for r in found.realized),
    )
    return CommandResult(
        command="propose",
        table=trades,
        sections=(cash, weights, realized, *shared.limits_table(found.limits)),
        data=_data(found, path),
        warnings=found.warnings,
        as_of=found.as_of,
        portfolio=portfolio,
        disclaimer=TAX_DISCLAIMER,
        schema_ref=SCHEMA,
        human_data=False,
        notes=tuple(_notes(found)),
    )
