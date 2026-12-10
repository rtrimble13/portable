"""`po propose --tax-aware`: the trades a tax-aware solve chooses, lot by lot. Issue #16.

ADR 0061 §5, as the owner settled it for #16. :mod:`.proposal` makes each
account's plan -- its value, its target in dollars, its cash, what ``--hold``
keeps -- and replays and checks whatever trades fill it. This module fills it
another way: from the solve in :mod:`portable_core.optimize.tax_aware`, which
weighs dollars off target against the tax each lot's sale would cost.

**Every input to the solve is the ledger's own arithmetic**, as
`pt lot candidates` computes it (ADR 0047): each lot sold alone and in full
by :meth:`LotEngine.realize` at the as-of price, its holding period on the
as-of date, and the rate :meth:`TaxEngine.rate_in_force` gives for it. A
lot's tax per unit is its gain per unit times that rate: zero in a sheltered
account, negative for a loss.

**What is excluded is decided here, before the solve, and listed:**

* a gain lot that turns long-term within ``--long-term-window`` days (the
  owner: forbidden, not penalised);
* a loss lot whose sale the ledger's last 30 days would wash
  (:func:`wash_sales.plan_matches`, the matcher's own look-back);
* a buy that would wash a loss the ledger realized in the last 30 days
  (:func:`wash_sales.losses_a_purchase_would_wash`).

A loss sale and a purchase of anything declared substantially identical, in
any account, are the solve's choice: one or the other, never both.

**Refused, not guessed:** an account or instrument under average cost, whose
lots cannot be designated; a taxable lot with no basis; a taxable account with
no rate schedule. Each can be kept out with ``--hold`` or ``--account``.

The solve designates every lot it sells (ADR 0036): specific identification,
chosen by the model. In a sheltered account no lot changes the tax, so one
quantity is chosen per holding and its lots are named oldest first.
"""

from __future__ import annotations

import decimal
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from portable_core.decimals import QUANTITY_PLACES, ZERO, money_context, quantize_money
from portable_core.domain.dates import days_between, holding_period, long_term_from
from portable_core.domain.enums import (
    AccountType,
    BasisSource,
    HoldingPeriod,
    ReliefMethod,
    TransactionType,
)
from portable_core.domain.models import Account, Instrument, Lot, TaxRateSchedule
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.tax_aware import (
    AccountTerms,
    LotTerm,
    TaxModel,
    TaxSolution,
    solve_tax_model,
)
from portable_core.persistence.repositories import Repositories
from portable_core.services.holdings import LineKind
from portable_core.services.lots import LotEngine, format_keyed_selection, lots_of_side
from portable_core.services.proposal import (
    Disagreement,
    Exclusion,
    ExclusionReason,
    HoldingCount,
    Limits,
    Plan,
    Replayed,
    Request,
    SmallHolding,
    TargetLine,
    TaxAware,
    TaxModelReport,
    Trade,
    cap,
    gross,
    tidy,
)
from portable_core.services.tax import TaxEngine
from portable_core.services.wash_sales import losses_a_purchase_would_wash, plan_matches

__all__ = [
    "TaxBook",
    "account_terms",
    "estimated_tax",
    "fill_buys",
    "fill_sales",
    "find_conflicts",
    "limits",
    "lot_terms",
    "make_trades",
]

_WHOLE = Decimal(1)
_BPS = Decimal("0.0001")


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


@dataclass(slots=True)
class BookLot:
    """One lot as the solve sees it, and what it was made from."""

    plan: Plan
    instrument: Instrument
    #: None for a sheltered account's holding, which is chosen as one quantity.
    lot: Lot | None
    term: LotTerm


@dataclass(slots=True)
class TaxBook:
    """Everything the model is built from, kept to turn its answer into trades."""

    lots: list[BookLot] = field(default_factory=list)
    accounts: list[AccountTerms] = field(default_factory=list)
    excluded_lots: list[Exclusion] = field(default_factory=list)
    excluded_buys: list[Exclusion] = field(default_factory=list)
    conflicts: dict[str, frozenset[str]] = field(default_factory=dict)
    unit_values: dict[str, Decimal] = field(default_factory=dict)


def _rate(schedule: TaxRateSchedule, period: HoldingPeriod) -> Decimal:
    """What :meth:`TaxEngine.estimate` multiplies a gain by, for *period*."""
    federal = (
        schedule.short_term_federal
        if period is HoldingPeriod.SHORT
        else schedule.long_term_federal
    )
    with money_context():
        return federal + schedule.state + schedule.niit


def _averaged(repos: Repositories, account: Account, instrument: Instrument) -> str | None:
    """Why no lot of *instrument* in *account* can be designated, or None (ADR 0047 §6)."""
    if ReliefMethod.AVERAGE.value in repos.lots.methods_used_for(instrument.instrument_id):
        return f"{instrument.symbol} has been sold under average cost"
    if account.default_relief_method is ReliefMethod.AVERAGE:
        return f"{account.name}'s default relief method is average cost"
    return None


def _whole(plan: Plan, quantity: Decimal) -> Decimal:
    if plan.account.allows_fractional:
        return quantity
    return quantity.quantize(_WHOLE, rounding=decimal.ROUND_FLOOR)


def _gain(
    account: Account, instrument: Instrument, lot: Lot, price: Decimal, on: date
) -> Decimal:
    """The lot sold alone and in full on *on*: the sale path's gain (ADR 0047)."""
    engine = LotEngine()
    with money_context():
        proceeds = abs(quantize_money(instrument.value_of(lot.remaining_quantity, price)))
    plan = engine.select(
        [lot],
        lot.remaining_quantity,
        ReliefMethod.SPEC,
        on,
        selection={lot.lot_id: lot.remaining_quantity},
    )
    (disposition,) = engine.realize(
        plan,
        txn_id=0,
        account_id=account.account_id,
        instrument_id=instrument.instrument_id,
        disposition_date=on,
        gross_proceeds=proceeds,
    )
    return disposition.realized_gain


def _taxable_lots(
    repos: Repositories,
    book: TaxBook,
    plan: Plan,
    instrument: Instrument,
    lots: list[Lot],
    tax: TaxAware,
    on: date,
) -> None:
    account = plan.account
    schedule = TaxEngine().rate_in_force(
        repos.accounts.rate_schedules(account.account_id), on, account_name=account.name
    )
    price = plan.prices[instrument.instrument_id].price
    for lot in lots:
        if lot.basis_source is BasisSource.UNAVAILABLE:
            raise _refuse(
                f"{account.name} {instrument.symbol} lot @{lot.lot_key} has no basis, so "
                "no tax on its sale can be weighed",
                remedy=(
                    f"Keep {instrument.symbol} as it is with --hold {instrument.symbol}, or "
                    "record the lot's basis (ADR 0017)."
                ),
                account=account.name,
                lot=lot.lot_key,
            )
        gain = _gain(account, instrument, lot, price, on)
        period = holding_period(lot.holding_period_start, on)
        with money_context():
            per_unit = gain * _rate(schedule, period) / lot.remaining_quantity
        sellable = _whole(plan, lot.remaining_quantity)
        name = f"{account.name}/{instrument.symbol}/@{lot.lot_key}"
        first_long = long_term_from(lot.holding_period_start)
        waiting = days_between(on, first_long)
        if gain > 0 and period is HoldingPeriod.SHORT and waiting <= tax.long_term_window:
            sellable = ZERO
            book.excluded_lots.append(
                Exclusion(
                    reason=ExclusionReason.NEAR_LONG_TERM,
                    symbol=instrument.symbol,
                    account=account.name,
                    lot_key=lot.lot_key,
                    detail=(
                        f"a gain of {quantize_money(gain)} turns long-term on "
                        f"{first_long.isoformat()}, {waiting} day(s) away, within the "
                        f"{tax.long_term_window}-day window"
                    ),
                )
            )
        elif gain < 0:
            matches = plan_matches(
                repos,
                sold=lot,
                instrument_id=instrument.instrument_id,
                sale_date=on,
                quantity=lot.remaining_quantity,
                sold_here={lot.lot_id: lot.remaining_quantity},
            )
            if matches:
                sellable = ZERO
                bought = ", ".join(
                    f"@{m.lot.lot_key} ({m.lot.open_date.isoformat()})" for m in matches
                )
                book.excluded_lots.append(
                    Exclusion(
                        reason=ExclusionReason.WASHED_BY_LEDGER,
                        symbol=instrument.symbol,
                        account=account.name,
                        lot_key=lot.lot_key,
                        detail=(
                            f"a loss of {quantize_money(-gain)} that the purchase(s) "
                            f"{bought} in the last 30 days would wash"
                        ),
                    )
                )
        book.lots.append(
            BookLot(
                plan,
                instrument,
                lot,
                LotTerm(
                    name=name,
                    account=len(book.accounts),
                    asset=instrument.symbol,
                    sellable=sellable,
                    quantity=lot.remaining_quantity,
                    tax_per_unit=per_unit,
                    is_loss=gain < 0,
                ),
            )
        )


def _sheltered_holding(
    book: TaxBook, plan: Plan, instrument: Instrument, lots: list[Lot]
) -> None:
    held = sum((lot.remaining_quantity for lot in lots), ZERO)
    book.lots.append(
        BookLot(
            plan,
            instrument,
            None,
            LotTerm(
                name=f"{plan.account.name}/{instrument.symbol}",
                account=len(book.accounts),
                asset=instrument.symbol,
                sellable=_whole(plan, held),
                quantity=held,
                tax_per_unit=ZERO,
                is_loss=False,
            ),
        )
    )


def lot_terms(repos: Repositories, book: TaxBook, plan: Plan, tax: TaxAware, on: date) -> None:
    """What may be sold of each holding of *plan*'s account, lot by lot where taxed.

    Its terms are indexed as the next account :func:`account_terms` adds.
    """
    account = plan.account
    held = set(plan.held)
    for key in sorted(plan.quantities, key=lambda k: (plan.instruments[k].symbol, k)):
        instrument = plan.instruments[key]
        if instrument.symbol in held or plan.quantities[key] == 0:
            continue
        book.unit_values[instrument.symbol] = instrument.value_of(
            _WHOLE, plan.prices[key].price
        )
        why = _averaged(repos, account, instrument)
        if why is not None:
            raise _refuse(
                f"{why}: a tax-aware proposal designates the lots it sells, and "
                f"{account.name}'s {instrument.symbol} has none that can be named",
                remedy=(
                    f"Keep it as it is with --hold {instrument.symbol}, or leave "
                    f"{account.name} out with --account."
                ),
                account=account.name,
                symbol=instrument.symbol,
            )
        lots = lots_of_side(repos.lots.open_lots(account.account_id, key), short=False)
        if account.account_type is AccountType.TAXABLE:
            _taxable_lots(repos, book, plan, instrument, lots, tax, on)
        else:
            _sheltered_holding(book, plan, instrument, lots)


def account_terms(
    repos: Repositories,
    book: TaxBook,
    plan: Plan,
    buyable: Sequence[Instrument],
    targets: Mapping[str, Decimal],
    *,
    cash_floor: Decimal,
    on: date,
) -> None:
    """*plan*'s account as the model sees it: its cash, what it may buy, its targets.

    *targets* are in dollars, empty where a portfolio's groups are the target;
    *cash_floor* is the least its cash may be left at. A buy that would wash a
    loss the ledger realized in the last 30 days is bounded at zero, and listed.
    """
    account = plan.account
    with money_context():
        total = plan.market_value
        receivable = sum(
            (
                line.market_value
                for line in plan.lines
                if line.in_total
                and line.kind is LineKind.ACCRUED_DIVIDEND
                and line.market_value is not None
            ),
            ZERO,
        )
        reach = total + abs(plan.cash_before)
    bounds: dict[str, Decimal] = {}
    for instrument in buyable:
        unit = instrument.value_of(_WHOLE, plan.prices[instrument.instrument_id].price)
        book.unit_values[instrument.symbol] = unit
        with money_context():
            most = (reach / unit).quantize(_WHOLE, rounding=decimal.ROUND_CEILING)
        washed = losses_a_purchase_would_wash(repos, instrument.instrument_id, on)
        if washed:
            most = ZERO
            if not any(e.symbol == instrument.symbol for e in book.excluded_buys):
                book.excluded_buys.append(
                    Exclusion(
                        reason=ExclusionReason.WOULD_WASH_LEDGER_LOSS,
                        symbol=instrument.symbol,
                        account=None,
                        lot_key=None,
                        detail=(
                            "a purchase would wash the loss(es) realized on "
                            + ", ".join(
                                sorted({d.disposition_date.isoformat() for d in washed})
                            )
                            + " in the last 30 days"
                        ),
                    )
                )
        bounds[instrument.symbol] = most
    book.accounts.append(
        AccountTerms(
            name=account.name,
            whole=not account.allows_fractional,
            cash=plan.cash_before,
            receivable=receivable,
            cash_floor=cash_floor,
            targets=targets,
            buyable=bounds,
            fixed_holdings=len(_held_out(plan)),
        )
    )


def _held_out(plan: Plan) -> set[str]:
    """What *plan*'s account holds and ``--hold`` keeps out of the model."""
    held = set(plan.held)
    return {
        plan.instruments[key].symbol
        for key, quantity in plan.quantities.items()
        if quantity != 0 and plan.instruments[key].symbol in held
    }


def _account(
    repos: Repositories,
    book: TaxBook,
    plan: Plan,
    targets: Sequence[TargetLine],
    tax: TaxAware,
    on: date,
) -> None:
    """One account moved to the target on its own, as `po propose --tax-aware` does."""
    lot_terms(repos, book, plan, tax, on)
    held = set(plan.held)
    with money_context():
        dollars = {
            asset: weight * plan.market_value
            for asset, weight in plan.targets.items()
            if asset not in held
        }
    account_terms(
        repos,
        book,
        plan,
        [t.instrument for t in targets],
        dollars,
        cash_floor=min(plan.cash_before, ZERO),
        on=on,
    )


def find_conflicts(repos: Repositories, book: TaxBook, buyable: Sequence[Instrument]) -> None:
    """Each loss asset, and the assets to be bought that a loss sale of it would wash."""
    by_id = {i.instrument_id: i.symbol for i in buyable}
    for entry in book.lots:
        term = entry.term
        if not term.is_loss or term.sellable <= 0 or term.asset in book.conflicts:
            continue
        identical = {entry.instrument.instrument_id} | repos.equivalences.equivalents_of(
            entry.instrument.instrument_id
        )
        washers = frozenset(by_id[i] for i in identical if i in by_id)
        if washers:
            book.conflicts[term.asset] = washers


def fill_sales(repos: Repositories, book: TaxBook, solution: TaxSolution) -> None:
    """Each account's sales, one per instrument, its lots designated by lineage."""
    chosen: dict[tuple[int, int], dict[str, Decimal]] = {}
    plans: dict[tuple[int, int], tuple[Plan, Instrument]] = {}
    for entry in book.lots:
        sold = solution.sold.get(entry.term.name)
        if sold is None:
            continue
        key = (entry.plan.account.account_id, entry.instrument.instrument_id)
        plans[key] = (entry.plan, entry.instrument)
        picks = chosen.setdefault(key, {})
        if entry.lot is not None:
            picks[entry.lot.lot_key] = sold
            continue
        # A sheltered holding: no lot changes the tax, so the oldest go first.
        remaining = sold
        lots = lots_of_side(
            repos.lots.open_lots(entry.plan.account.account_id, entry.instrument.instrument_id),
            short=False,
        )
        for lot in sorted(lots, key=lambda x: (x.holding_period_start, x.open_date, x.lot_key)):
            if remaining <= 0:
                break
            take = min(remaining, lot.remaining_quantity)
            picks[lot.lot_key] = take
            remaining -= take
    for key in sorted(plans, key=lambda k: (plans[k][0].account.name, plans[k][1].symbol)):
        plan, instrument = plans[key]
        picks = {k: tidy(q) for k, q in chosen[key].items()}
        quantity = tidy(sum(picks.values(), ZERO))
        price = plan.prices[instrument.instrument_id]
        plan.sells.append(
            Trade(
                account=plan.account.name,
                side=TransactionType.SELL,
                symbol=instrument.symbol,
                quantity=quantity,
                price=price.price,
                price_date=price.price_date,
                gross_amount=gross(instrument, quantity, price.price),
                relief_method=ReliefMethod.SPEC,
                lots=format_keyed_selection(picks),
            )
        )
        plan.relief_method = ReliefMethod.SPEC


def fill_buys(book: TaxBook, plans: Sequence[Plan], solution: TaxSolution) -> None:
    for (index, symbol), quantity in sorted(
        solution.bought.items(), key=lambda kv: (book.accounts[kv[0][0]].name, kv[0][1])
    ):
        plan = plans[index]
        instrument = next(i for i in plan.instruments.values() if i.symbol == symbol)
        price = plan.prices[instrument.instrument_id]
        q = tidy(quantity)
        plan.buys.append(
            Trade(
                account=plan.account.name,
                side=TransactionType.BUY,
                symbol=symbol,
                quantity=q,
                price=price.price,
                price_date=price.price_date,
                gross_amount=gross(instrument, q, price.price),
            )
        )


def estimated_tax(repos: Repositories, plan: Plan, on: date) -> Decimal | None:
    """The tax on *plan*'s sales by the sale path's arithmetic, unstored (ADR 0047).

    Each sale's designated lots relieved by :meth:`LotEngine.select` and
    realized at its gross amount, each disposition estimated by
    :meth:`TaxEngine.estimate`: what the replay should record, to the cent.
    None in a sheltered account.
    """
    account = plan.account
    if account.account_type is not AccountType.TAXABLE:
        return None
    engine, estimator = LotEngine(), TaxEngine()
    schedules = repos.accounts.rate_schedules(account.account_id)
    total = ZERO
    for sale in plan.sells:
        instrument = next(i for i in plan.instruments.values() if i.symbol == sale.symbol)
        lots = lots_of_side(
            repos.lots.open_lots(account.account_id, instrument.instrument_id), short=False
        )
        by_key = {lot.lot_key: lot for lot in lots}
        assert sale.lots is not None
        selection: dict[int, Decimal] = {}
        for part in sale.lots.split(";"):
            key, quantity = part.removeprefix("@").rsplit(":", 1)
            selection[by_key[key].lot_id] = Decimal(quantity)
        relief = engine.select(lots, sale.quantity, ReliefMethod.SPEC, on, selection=selection)
        for disposition in engine.realize(
            relief,
            txn_id=0,
            account_id=account.account_id,
            instrument_id=instrument.instrument_id,
            disposition_date=on,
            gross_proceeds=sale.gross_amount,
        ):
            gain = estimator.estimate(disposition, account, schedules)
            assert gain.estimated_tax is not None
            with money_context():
                total += gain.estimated_tax
    return total


def make_trades(
    repos: Repositories,
    plans: Sequence[Plan],
    targets: Sequence[TargetLine],
    request: Request,
    on: date,
) -> TaxModelReport:
    """Fill each plan's sales and buys from the tax-aware solve, and say how."""
    tax = request.tax_aware
    assert tax is not None
    book = TaxBook()
    for plan in plans:
        _account(repos, book, plan, targets, tax, on)
    find_conflicts(repos, book, [t.instrument for t in targets])
    with money_context():
        scale = sum((p.market_value for p in plans), ZERO)
    model = TaxModel(
        accounts=tuple(book.accounts),
        lots=tuple(entry.term for entry in book.lots),
        unit_values=book.unit_values,
        conflicts=book.conflicts,
        tax_per_dollar_moved=tax.tax_per_dollar_moved,
        cost_per_dollar=tax.cost_bps * _BPS,
        scale=scale,
        min_trade=tax.min_trade,
        min_position=tax.min_position,
        max_holdings=tax.max_holdings,
    )
    solution = solve_tax_model(model)
    fill_sales(repos, book, solution)
    fill_buys(book, plans, solution)
    model_tax: dict[int, Decimal] = {}
    lots_sold: dict[int, int] = {}
    for entry in book.lots:
        key = entry.plan.account.account_id
        sold = solution.sold.get(entry.term.name, ZERO)
        with money_context():
            model_tax[key] = model_tax.get(key, ZERO) + sold * entry.term.tax_per_unit
        if sold > 0:
            lots_sold[key] = lots_sold.get(key, 0) + 1
    for plan in plans:
        places = QUANTITY_PLACES if plan.account.allows_fractional else _WHOLE
        cap(plan, places, floor=min(plan.cash_before, ZERO))
    return TaxModelReport(
        solved=solution.solved,
        objective=solution.objective,
        model_tax=quantize_money(solution.tax),
        model_distance=quantize_money(solution.distance),
        harvested=tuple(sorted(solution.harvested)),
        deferred=tuple(sorted(solution.deferred)),
        excluded_lots=tuple(book.excluded_lots),
        excluded_buys=tuple(book.excluded_buys),
        account_model_tax={k: quantize_money(v) for k, v in model_tax.items()},
        lots_sold=lots_sold,
    )


def _units_after(plan: Plan) -> dict[str, Decimal]:
    """Each symbol *plan*'s account holds after its trades, in units."""
    units: dict[str, Decimal] = {}
    for key, quantity in plan.quantities.items():
        symbol = plan.instruments[key].symbol
        units[symbol] = units.get(symbol, ZERO) + quantity
    for trade in plan.trades:
        sign = 1 if trade.side is TransactionType.BUY else -1
        units[trade.symbol] = units.get(trade.symbol, ZERO) + sign * trade.quantity
    return units


def limits(
    plans: Sequence[Plan], replayed: Replayed, tax: TaxAware
) -> tuple[Limits, list[Disagreement]]:
    """The integer limits, checked in `Decimal` on the replayed trades. Issue #36.

    The solve held every trade and holding to them in floating point, with a
    margin for rounding; a breach here means the replay and the solve part,
    and is returned as a disagreement for :func:`~portable_core.services.proposal.check`.
    """
    broken: list[Disagreement] = []
    counts: list[HoldingCount] = []
    untouched: list[SmallHolding] = []
    for plan in plans:
        name = plan.account.name
        values = replayed.values[plan.account.account_id]
        traded: dict[str, Decimal] = {}
        for trade in plan.trades:
            with money_context():
                traded[trade.symbol] = traded.get(trade.symbol, ZERO) + trade.gross_amount
        before = {plan.instruments[key].symbol for key, q in plan.quantities.items() if q != 0}
        after = {symbol for symbol, units in _units_after(plan).items() if units != 0}
        counts.append(HoldingCount(name, len(before), len(after)))
        if tax.max_holdings is not None and len(after) > tax.max_holdings:
            broken.append(
                Disagreement(
                    name,
                    "holdings, at most --max-holdings",
                    Decimal(tax.max_holdings),
                    Decimal(len(after)),
                )
            )
        for symbol in sorted(traded):
            if tax.min_trade is not None and traded[symbol] < tax.min_trade:
                broken.append(
                    Disagreement(
                        name,
                        f"{symbol} traded, at least --min-trade",
                        tax.min_trade,
                        traded[symbol],
                    )
                )
        if tax.min_position is None:
            continue
        for symbol in sorted(after):
            value = values.get(symbol, ZERO)
            if value >= tax.min_position:
                continue
            if symbol in traded:
                broken.append(
                    Disagreement(
                        name,
                        f"{symbol} after its trades, nothing or at least --min-position",
                        tax.min_position,
                        value,
                    )
                )
            else:
                untouched.append(SmallHolding(name, symbol, value))
    return (
        Limits(
            min_trade=tax.min_trade,
            min_position=tax.min_position,
            max_holdings=tax.max_holdings,
            holdings=tuple(counts),
            untouched=tuple(untouched),
        ),
        broken,
    )
