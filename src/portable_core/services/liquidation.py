"""Liquidation value: what the taxable accounts would owe if everything were sold. ADR 0053 §3.

The USIPC After-Tax Performance Standards' mark-to-liquidation return
substitutes, for each market value, its liquidation value (Appendix A, C.i):

    Liquidation Value = Fair Value - (Unrealized Gain) x (Capital Gains Tax Rate)

The embedded tax here is that second term. On a date, every open lot in a
taxable account is sold, all of it, through the sale path's own arithmetic,
never stored:

* the price, by :meth:`ValuationEngine.price_holding` and
  :meth:`Instrument.value_of`, refusing a missing or stale one
  (``PORT-GIPS-A09``, ADR 0041);
* the dispositions, by :meth:`LotEngine.select` under the account's default
  relief method (every lot is consumed whichever it is; the method decides
  only how an averaged holding's basis is spread) and :meth:`LotEngine.realize`,
  or :meth:`LotEngine.realize_cover` for a short lot, which is always
  short-term (ADR 0038);
* the tax, by :meth:`TaxEngine.estimate`, the rate in force that day for the
  holding period each lot would then have. A loss reduces it in full (A.1.h).

So the embedded tax and `pt tax` cannot disagree about a sale made that day.
The hypothetical sale applies no wash sale: nothing is bought back after it,
and what was bought before it would have to be judged lot by lot against a
sale that never happens. A sheltered account owes nothing inside it (§5): its
liquidation value is its market value.

A liquidation value is refused, never guessed, when a lot has no basis
(ADR 0017 §2b), an instrument has no market price (its zero is a convention,
not a sale price, ADR 0028), a price is missing or stale, or no rate schedule
is in force.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from portable_core.decimals import money_context, quantize_money
from portable_core.domain.enums import BasisSource, ReliefMethod
from portable_core.domain.models import (
    Account,
    Instrument,
    Lot,
    LotDisposition,
    TaxRateSchedule,
)
from portable_core.errors import PortableError, ValidationError
from portable_core.errors.kinds import E_AFTER_TAX_NOT_LIQUIDATED
from portable_core.persistence.repositories import Repositories
from portable_core.services.lots import LotEngine, lots_of_side
from portable_core.services.replay import over_dates
from portable_core.services.tax import TaxEngine
from portable_core.services.valuation import Holding, ValuationEngine

__all__ = ["EmbeddedTax", "embedded_taxes"]

_ZERO: Final = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class EmbeddedTax:
    """The tax every open lot in the taxable accounts would owe if sold on *on*."""

    on: date
    #: The unrealized gain those sales would realize. None when refused.
    gain: Decimal | None
    #: The tax on it, negative for a net loss. None when refused.
    tax: Decimal | None
    #: How many open lots were taken to liquidation.
    lots: int
    refusal: PortableError | None = None


def embedded_taxes(
    repos: Repositories,
    accounts: Sequence[Account],
    dates: Iterable[date],
    *,
    staleness_days: int,
) -> dict[date, EmbeddedTax]:
    """The embedded tax of *accounts* at the end of each of *dates*.

    One replay walks every date (ADR 0021): each is read from derived state as
    it stood that day. A date whose embedded tax cannot be stated carries its
    refusal; the others are unaffected.
    """
    wanted = sorted(set(dates))
    taxable = [a for a in accounts if a.is_taxable]
    if not taxable:
        return {on: EmbeddedTax(on, _ZERO, _ZERO, 0) for on in wanted}
    engine = ValuationEngine(staleness_tolerance_days=staleness_days)
    schedules = {a.account_id: repos.accounts.rate_schedules(a.account_id) for a in taxable}
    instruments = repos.instruments.all()

    def visit(on: date) -> EmbeddedTax:
        try:
            return _embedded(repos, taxable, instruments, schedules, engine, on)
        except PortableError as refusal:
            return EmbeddedTax(on, None, None, 0, refusal)

    walked = over_dates(repos, wanted, visit)
    return dict(zip(wanted, walked.results, strict=True))


def _embedded(
    repos: Repositories,
    taxable: Sequence[Account],
    instruments: Sequence[Instrument],
    schedules: dict[int, list[TaxRateSchedule]],
    engine: ValuationEngine,
    on: date,
) -> EmbeddedTax:
    gain = _ZERO
    tax = _ZERO
    count = 0
    estimator = TaxEngine()
    for account in taxable:
        for instrument in instruments:
            held = [
                lot
                for lot in repos.lots.open_lots(account.account_id, instrument.instrument_id)
                if lot.remaining_quantity > 0
            ]
            if not held:
                continue
            _check(account, instrument, held, on)
            price = repos.prices.newest_on_or_before(instrument.instrument_id, on)
            for short in (False, True):
                lots = lots_of_side(held, short=short)
                if not lots:
                    continue
                quantity = sum((lot.remaining_quantity for lot in lots), Decimal(0))
                # Refuses a missing or stale price, as a snapshot would.
                engine.price_holding(Holding(instrument, quantity), price, on)
                assert price is not None
                for sold in _sell(account, instrument, lots, quantity, price.price, on):
                    estimated = estimator.estimate(
                        sold, account, schedules[account.account_id]
                    ).estimated_tax
                    assert estimated is not None  # a taxable account's estimate
                    with money_context():
                        gain += sold.realized_gain
                        tax += estimated
                count += len(lots)
    return EmbeddedTax(on, gain, tax, count)


def _check(account: Account, instrument: Instrument, lots: Sequence[Lot], on: date) -> None:
    """Refuse what a liquidation value cannot honestly include."""
    if not instrument.has_market_price:
        raise ValidationError(
            f"{instrument.symbol} in {account.name} has no market price on "
            f"{on.isoformat()}: its zero is a valuation convention (ADR 0028), not what "
            "a sale would raise, so no liquidation value includes it",
            code=E_AFTER_TAX_NOT_LIQUIDATED,
            remedy="Mark-to-liquidation is shown where nothing unquoted is held in a "
            "taxable account; the pre-liquidation return is unaffected.",
            symbol=instrument.symbol,
            account=account.name,
            on=on.isoformat(),
        )
    if any(lot.basis_source is BasisSource.UNAVAILABLE for lot in lots):
        raise ValidationError(
            f"a lot of {instrument.symbol} in {account.name} has no basis on "
            f"{on.isoformat()}: it was seeded at cutover with a value, not a cost "
            "(ADR 0017 §2b), so the tax on selling it cannot be stated",
            code=E_AFTER_TAX_NOT_LIQUIDATED,
            remedy="Record the lot's basis (ADR 0017); the pre-liquidation return is "
            "unaffected.",
            symbol=instrument.symbol,
            account=account.name,
            on=on.isoformat(),
        )


def _sell(
    account: Account,
    instrument: Instrument,
    lots: list[Lot],
    quantity: Decimal,
    price: Decimal,
    on: date,
) -> list[LotDisposition]:
    """Every lot of one side sold, or covered, on *on* at *price*: never stored."""
    engine = LotEngine()
    method = account.default_relief_method
    selection = (
        {lot.lot_id: lot.remaining_quantity for lot in lots}
        if method is ReliefMethod.SPEC
        else None
    )
    plan = engine.select(lots, quantity, method, on, selection=selection)
    with money_context():
        amount = abs(quantize_money(instrument.value_of(quantity, price)))
    if lots[0].is_short:
        return engine.realize_cover(
            plan,
            txn_id=0,
            account_id=account.account_id,
            instrument_id=instrument.instrument_id,
            disposition_date=on,
            gross_cost=amount,
        )
    return engine.realize(
        plan,
        txn_id=0,
        account_id=account.account_id,
        instrument_id=instrument.instrument_id,
        disposition_date=on,
        gross_proceeds=amount,
    )
