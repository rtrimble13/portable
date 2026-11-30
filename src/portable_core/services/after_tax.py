"""After-tax performance: the pre-liquidation return the USIPC standards require. ADR 0053.

The return is the before-tax time-weighted return with each sub-period's
realized taxes deducted from its numerator: the USIPC After-Tax Performance
Standards' own daily valuation and Modified Dietz formulas (A.1.a),
``(End - Start - Flows - Realized Taxes) / capital``, on the exact gain and
capital the before-tax return was divided from (:class:`BasisMeasure`). It is
computed at net-of-fees, what the owner keeps (§6), and it is supplemental
information under the GIPS-based standard (``PORT-GIPS-H08``).

What is taxed, at what rate and when, is ADR 0053 §2:

* **A realized gain or loss**, on its trade date, at the tax `pt tax`
  estimates for it: the account's rate in force that day, a loss credited in
  full (A.1.h), wash sales as ADR 0037 decides.
* **A dividend or fund gain distribution**, on its ex-date (B.1.e), at the
  qualified-dividend, ordinary, or long- or short-term rate its kind takes.
* **Interest on cash**, when it is credited, at the ordinary rate.
* **Interest on an instrument** is refused until its tax character is
  declared (§4): a Treasury's coupons owe no state tax, a municipal bond's no
  federal, and nothing in a rate schedule says which.

Rates are combined as `pt tax` combines them, federal + state + NIIT, from
the schedule in force on the event's day (A.1.f). A sheltered account owes
no tax inside it (§5).
"""

from __future__ import annotations

import decimal
import enum
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.decimals import money_context, quantize_money
from portable_core.domain.enums import AccountType, InstrumentType, TransactionType
from portable_core.domain.models import Account, TaxRateSchedule, Transaction
from portable_core.domain.returns import Basis, BasisMeasure, TimeWeightedReturn
from portable_core.errors import PortableError, ValidationError
from portable_core.errors.kinds import (
    E_AFTER_TAX_DIVIDEND_UNDECLARED,
    E_AFTER_TAX_INTEREST_UNDECLARED,
)
from portable_core.persistence.repositories import Repositories
from portable_core.services.replay import effective_ledger
from portable_core.services.returns import RETURN_CONTEXT
from portable_core.services.tax import TaxEngine

__all__ = [
    "AFTER_TAX_BASIS",
    "AfterTaxReturn",
    "TaxEvent",
    "TaxKind",
    "TaxProblem",
    "Taxes",
    "after_tax",
    "deduct",
    "ordinary_income_rate",
    "taxes",
]

_ONE: Final = Decimal(1)
_ZERO: Final = Decimal(0)
_DAY: Final = timedelta(days=1)

#: The before-tax basis the after-tax return deducts its taxes from (§6).
AFTER_TAX_BASIS: Final = Basis.NET_OF_FEES


class TaxKind(enum.StrEnum):
    """What a tax is on, which decides its rate (ADR 0053 §2)."""

    REALIZED_GAIN = "realized_gain"
    QUALIFIED_DIVIDEND = "qualified_dividend"
    ORDINARY_DIVIDEND = "ordinary_dividend"
    LONG_TERM_DISTRIBUTION = "long_term_distribution"
    SHORT_TERM_DISTRIBUTION = "short_term_distribution"
    CASH_INTEREST = "cash_interest"

    @property
    def is_ordinary_income(self) -> bool:
        """Interest and non-qualified dividends: what A.4.f's rate is weighted over."""
        return self in (TaxKind.ORDINARY_DIVIDEND, TaxKind.CASH_INTEREST)


@dataclass(frozen=True, slots=True)
class TaxEvent:
    """One taxable event: its day, what it was on, and the tax at the rate in force."""

    on: date
    account_id: int
    kind: TaxKind
    #: The gain, or the income, the tax is on. Negative for a loss.
    amount: Decimal
    rate: Decimal
    tax: Decimal
    #: Where it came from: ``txn 12`` or ``disposition 4``.
    source: str


@dataclass(frozen=True, slots=True)
class TaxProblem:
    """Why no after-tax return can cover the days *first* to *last*. ADR 0053 §4."""

    first: date
    #: None: from *first* on, for every later day.
    last: date | None
    refusal: PortableError

    def covers(self, after: date, through: date) -> bool:
        """Whether the days from the end of *after* to the end of *through* include it."""
        return self.first <= through and (self.last is None or self.last > after)


@dataclass(frozen=True, slots=True)
class Taxes:
    """Every taxable event of a level, and what refuses an after-tax return over its days."""

    events: tuple[TaxEvent, ...]
    problems: tuple[TaxProblem, ...]
    #: Whether a sheltered account takes part, so the report says what it is spared.
    sheltered: tuple[str, ...] = field(default=())

    def between(self, after: date, through: date) -> tuple[TaxEvent, ...]:
        """The events from the end of *after* to the end of *through*."""
        return tuple(event for event in self.events if after < event.on <= through)

    def refusal_between(self, after: date, through: date) -> PortableError | None:
        problem = next((p for p in self.problems if p.covers(after, through)), None)
        return problem.refusal if problem is not None else None


def taxes(repos: Repositories, *, accounts: Sequence[Account], through: date) -> Taxes:
    """Every taxable event in *accounts* to *through*, at the rate in force. ADR 0053 §2.

    Nothing is raised here: a refusal is kept with the days it covers, so a
    period clear of it is still measured (:meth:`Taxes.refusal_between`).
    """
    engine = TaxEngine()
    events: list[TaxEvent] = []
    problems: list[TaxProblem] = []
    taxable = {a.account_id: a for a in accounts if a.account_type is AccountType.TAXABLE}
    sheltered = tuple(a.name for a in accounts if a.account_type is not AccountType.TAXABLE)
    schedules = {aid: repos.accounts.rate_schedules(aid) for aid in taxable}

    for account_id, account in taxable.items():
        for gain in repos.lots.realized_gains(account_id=account_id):
            if gain.disposition_date > through or not gain.is_taxable:
                continue
            if gain.estimated_tax is None:
                try:
                    engine.rate_in_force(
                        schedules[account_id], gain.disposition_date, account_name=account.name
                    )
                except PortableError as refusal:
                    problems.append(
                        TaxProblem(gain.disposition_date, gain.disposition_date, refusal)
                    )
                continue
            rate = (
                (gain.federal_rate or _ZERO)
                + (gain.state_rate or _ZERO)
                + (gain.niit_rate or _ZERO)
            )
            events.append(
                TaxEvent(
                    on=gain.disposition_date,
                    account_id=account_id,
                    kind=TaxKind.REALIZED_GAIN,
                    amount=gain.gain,
                    rate=rate,
                    tax=gain.estimated_tax,
                    source=f"disposition {gain.disposition_id}",
                )
            )

    for txn in effective_ledger(repos.transactions.in_ledger_order()):
        holder = taxable.get(txn.account_id)
        if holder is None:
            continue
        on = txn.accrues_from or txn.trade_date
        if on > through:
            continue
        found = _income(repos, engine, txn, holder, schedules[txn.account_id], on)
        if isinstance(found, TaxProblem):
            problems.append(found)
        elif found is not None:
            events.append(found)

    events.sort(key=lambda event: (event.on, event.account_id, event.source))
    problems.sort(key=lambda problem: problem.first)
    return Taxes(tuple(events), tuple(problems), sheltered)


_DIVIDENDS: Final = frozenset({TransactionType.DIVIDEND, TransactionType.DIVIDEND_REINVEST})
_INSTRUMENT_INTEREST: Final = frozenset(
    {TransactionType.COUPON, TransactionType.ACCRUAL_INCOME}
)


def _income(
    repos: Repositories,
    engine: TaxEngine,
    txn: Transaction,
    account: Account,
    schedules: list[TaxRateSchedule],
    on: date,
) -> TaxEvent | TaxProblem | None:
    """The tax on one ledger row's income, a problem, or None for a row that is not income."""
    kind: TaxKind
    if txn.txn_type in _DIVIDENDS:
        if txn.is_qualified is None:
            return TaxProblem(on, on, _undeclared_dividend(repos, txn, on))
        kind = TaxKind.QUALIFIED_DIVIDEND if txn.is_qualified else TaxKind.ORDINARY_DIVIDEND
    elif txn.txn_type is TransactionType.CAPITAL_GAIN_LT:
        kind = TaxKind.LONG_TERM_DISTRIBUTION
    elif txn.txn_type is TransactionType.CAPITAL_GAIN_ST:
        kind = TaxKind.SHORT_TERM_DISTRIBUTION
    elif txn.txn_type is TransactionType.INTEREST and txn.instrument_id is None:
        kind = TaxKind.CASH_INTEREST
    elif txn.txn_type in _INSTRUMENT_INTEREST or (
        txn.txn_type is TransactionType.INTEREST and txn.instrument_id is not None
    ):
        # From the first interest it pays on: every later day may accrue it.
        return TaxProblem(on, None, _undeclared_interest(repos, txn, on))
    elif txn.instrument_id is not None and _bears_interest(repos, txn.instrument_id):
        # A bond bought accrues interest from that day, coupon or not.
        return TaxProblem(
            txn.trade_date, None, _undeclared_interest(repos, txn, txn.trade_date)
        )
    else:
        return None

    try:
        schedule = engine.rate_in_force(schedules, on, account_name=account.name)
    except PortableError as refusal:
        return TaxProblem(on, on, refusal)
    rate = _rate(kind, schedule)
    amount = (
        txn.gross_amount
        if txn.gross_amount is not None
        else (txn.net_cash_effect + txn.taxes_withheld)
    )
    with money_context():
        tax = quantize_money(amount * rate)
    return TaxEvent(on, txn.account_id, kind, amount, rate, tax, f"txn {txn.txn_id}")


def _rate(kind: TaxKind, schedule: TaxRateSchedule) -> Decimal:
    """The federal rate *kind* takes, plus state and NIIT, as `pt tax` combines them."""
    federal = {
        TaxKind.QUALIFIED_DIVIDEND: (
            schedule.qualified_dividend
            if schedule.qualified_dividend is not None
            else schedule.long_term_federal
        ),
        TaxKind.LONG_TERM_DISTRIBUTION: schedule.long_term_federal,
        TaxKind.ORDINARY_DIVIDEND: schedule.short_term_federal,
        TaxKind.SHORT_TERM_DISTRIBUTION: schedule.short_term_federal,
        TaxKind.CASH_INTEREST: schedule.short_term_federal,
    }[kind]
    with money_context():
        return federal + schedule.state + schedule.niit


def _bears_interest(repos: Repositories, instrument_id: int) -> bool:
    instrument = repos.instruments.get(instrument_id)
    return instrument is not None and instrument.instrument_type is InstrumentType.BOND


def _symbol(repos: Repositories, instrument_id: int | None) -> str:
    instrument = repos.instruments.get(instrument_id) if instrument_id is not None else None
    return instrument.symbol if instrument is not None else f"instrument {instrument_id}"


def _undeclared_dividend(repos: Repositories, txn: Transaction, on: date) -> ValidationError:
    symbol = _symbol(repos, txn.instrument_id)
    return ValidationError(
        f"the dividend on {symbol} entitled {on.isoformat()} (txn {txn.txn_id}) does not "
        "say whether it is qualified, so its tax is unknown",
        code=E_AFTER_TAX_DIVIDEND_UNDECLARED,
        remedy=(
            "A qualified dividend is taxed at the long-term rate and any other at the "
            "ordinary rate. The after-tax return assumes neither. Correct the row with "
            "its character, as the broker's 1099-DIV states it."
        ),
        txn_id=txn.txn_id,
        symbol=symbol,
        on=on.isoformat(),
    )


def _undeclared_interest(repos: Repositories, txn: Transaction, on: date) -> ValidationError:
    symbol = _symbol(repos, txn.instrument_id)
    return ValidationError(
        f"{symbol} accrues interest from {on.isoformat()} (txn {txn.txn_id}), and whether "
        "that interest is exempt from federal or state tax is not declared",
        code=E_AFTER_TAX_INTEREST_UNDECLARED,
        remedy=(
            "A Treasury's interest owes no state tax and a municipal bond's no federal "
            "tax. Taxing it at the full rate would overstate the tax. Declare the "
            "instrument's tax character first (ADR 0053 §4)."
        ),
        txn_id=txn.txn_id,
        symbol=symbol,
        on=on.isoformat(),
    )


# ── the return ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class AfterTaxReturn:
    """The pre-liquidation after-tax return over *result*'s days. ADR 0053 §1."""

    result: TimeWeightedReturn
    value: Decimal
    events: tuple[TaxEvent, ...]

    @property
    def realized_taxes(self) -> Decimal:
        with money_context():
            return sum((event.tax for event in self.events), _ZERO)


def after_tax(result: TimeWeightedReturn, found: Taxes) -> AfterTaxReturn:
    """*result*'s net-of-fees return with each sub-period's realized taxes deducted.

    ``(gain - realized taxes) x days / capital`` per sub-period, linked: the
    USIPC formulas (A.1.a), each tax in the sub-period of its event (A.1.b).

    Raises:
        PortableError: a problem covers the result's days (ADR 0053 §4).
    """
    refusal = found.refusal_between(result.start - _DAY, result.end)
    if refusal is not None:
        raise refusal
    growth = _ONE
    used: list[TaxEvent] = []
    with decimal.localcontext(RETURN_CONTEXT):
        for sub in result.subperiods:
            events = found.between(sub.after, sub.through)
            used.extend(events)
            deducted = sum((event.tax for event in events), _ZERO)
            growth *= _ONE + deduct(sub.measure_for(AFTER_TAX_BASIS), sub.days, deducted)
        return AfterTaxReturn(result, growth - _ONE, tuple(used))


def deduct(measure: BasisMeasure, days: int, realized_taxes: Decimal) -> Decimal:
    """A sub-period's return with *realized_taxes* deducted: the USIPC formula (A.1.a).

    ``(End - Start - Flows - Realized Taxes) / (Start + sum(w x Flows))``, with
    the gain and capital exactly as the before-tax return divided them.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        return (measure.gain - realized_taxes) * Decimal(days) / measure.capital


def ordinary_income_rate(events: Iterable[TaxEvent]) -> Decimal | None:
    """The dollar-weighted tax rate on interest and non-qualified dividends (A.4.f)."""
    ordinary = [event for event in events if event.kind.is_ordinary_income]
    with money_context():
        income = sum((event.amount for event in ordinary), _ZERO)
        if not income:
            return None
        with decimal.localcontext(RETURN_CONTEXT):
            return sum((event.tax for event in ordinary), _ZERO) / income
