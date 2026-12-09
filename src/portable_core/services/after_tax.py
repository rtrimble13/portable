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
  qualified-dividend, ordinary, or long- or short-term rate its kind takes. A
  dividend's character is its ledger row's, or, where the row says nothing,
  the share its instrument declares as qualified (ADR 0055).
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
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.decimals import money_context, quantize_money
from portable_core.domain.bonds import OddFirstPeriod, accrued_interest
from portable_core.domain.enums import AccountType, InstrumentType, TransactionType
from portable_core.domain.models import (
    Account,
    DividendCharacter,
    TaxCharacter,
    TaxRateSchedule,
    Transaction,
)
from portable_core.domain.periods import at_least_a_year
from portable_core.domain.returns import Basis, BasisMeasure, SubPeriod, TimeWeightedReturn
from portable_core.errors import PortableError, ValidationError
from portable_core.errors.kinds import (
    E_AFTER_TAX_DIVIDEND_UNDECLARED,
    E_AFTER_TAX_INTEREST_UNDECLARED,
    E_AFTER_TAX_NOT_LIQUIDATED,
    E_RETURN_UNDEFINED,
)
from portable_core.persistence.repositories import Repositories
from portable_core.services import risk
from portable_core.services.holdings import holdings_on
from portable_core.services.liquidation import EmbeddedTax, embedded_taxes
from portable_core.services.periods import PeriodRow, PeriodTable, annualize, period_table
from portable_core.services.replay import effective_ledger
from portable_core.services.returns import RETURN_CONTEXT, link
from portable_core.services.tax import TaxEngine

__all__ = [
    "AFTER_TAX_BASIS",
    "AfterTaxReturn",
    "AfterTaxRow",
    "AfterTaxTable",
    "LiquidationMonth",
    "MarkToLiquidation",
    "TaxEvent",
    "TaxKind",
    "TaxProblem",
    "Taxes",
    "YearFigures",
    "after_tax",
    "after_tax_table",
    "character_on",
    "declare_dividend_character",
    "declare_tax_character",
    "deduct",
    "dividend_character_on",
    "liquidate",
    "liquidation_dates",
    "mark_to_liquidation",
    "month_groups",
    "month_parts",
    "ordinary_income_rate",
    "rate_of",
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
    #: Interest on a bond, as it accrues, or on another instrument when paid.
    INSTRUMENT_INTEREST = "instrument_interest"

    @property
    def is_ordinary_income(self) -> bool:
        """Interest and non-qualified dividends: what A.4.f's rate is weighted over."""
        return self in (
            TaxKind.ORDINARY_DIVIDEND,
            TaxKind.CASH_INTEREST,
            TaxKind.INSTRUMENT_INTEREST,
        )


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
    #: Each declaration a dividend was taxed by, with its instrument's symbol, so
    #: the report can say which characters were declared rather than recorded.
    declared: tuple[tuple[str, DividendCharacter], ...] = field(default=())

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

    characters = _characters(repos)
    dividend_characters = _dividend_characters(repos)
    used: dict[int, DividendCharacter] = {}
    ledger = effective_ledger(repos.transactions.in_ledger_order())
    for txn in ledger:
        holder = taxable.get(txn.account_id)
        if holder is None:
            continue
        on = txn.accrues_from or txn.trade_date
        if on > through:
            continue
        found = _income(
            repos,
            engine,
            txn,
            holder,
            schedules[txn.account_id],
            on,
            characters,
            dividend_characters,
            used,
        )
        if isinstance(found, TaxProblem):
            problems.append(found)
        else:
            events.extend(found)

    for account_id, account in taxable.items():
        bonds = sorted(
            {
                txn.instrument_id
                for txn in ledger
                if txn.account_id == account_id
                and txn.instrument_id is not None
                and _bears_interest(repos, txn.instrument_id)
            }
        )
        for instrument_id in bonds:
            accrued, trouble = _bond_interest(
                repos,
                engine,
                account,
                instrument_id,
                [t for t in ledger if t.account_id == account_id],
                schedules[account_id],
                characters.get(instrument_id, []),
                through,
            )
            events.extend(accrued)
            problems.extend(trouble)

    events.sort(key=lambda event: (event.on, event.account_id, event.source))
    problems.sort(key=lambda problem: problem.first)
    declared = tuple(
        (_symbol(repos, c.instrument_id), c)
        for c in sorted(used.values(), key=lambda c: (c.instrument_id, c.effective_from))
    )
    return Taxes(tuple(events), tuple(problems), sheltered, declared)


_DIVIDENDS: Final = frozenset({TransactionType.DIVIDEND, TransactionType.DIVIDEND_REINVEST})
#: Interest paid in cash on an instrument. On a bond it is part of the interest
#: :func:`_bond_interest` builds day by day, so it is not taxed again alone.
_INSTRUMENT_INTEREST: Final = frozenset(
    {TransactionType.COUPON, TransactionType.ACCRUAL_INCOME, TransactionType.INTEREST}
)


def _characters(repos: Repositories) -> dict[int, list[TaxCharacter]]:
    found: dict[int, list[TaxCharacter]] = {}
    for character in repos.instruments.tax_characters():
        found.setdefault(character.instrument_id, []).append(character)
    return found


def character_on(characters: Sequence[TaxCharacter], on: date) -> TaxCharacter | None:
    """The declaration in force on *on*: the latest one from on or before it."""
    applicable = [c for c in characters if c.effective_from <= on]
    return max(applicable, key=lambda c: c.effective_from) if applicable else None


def _dividend_characters(repos: Repositories) -> dict[int, list[DividendCharacter]]:
    found: dict[int, list[DividendCharacter]] = {}
    for character in repos.instruments.dividend_characters():
        found.setdefault(character.instrument_id, []).append(character)
    return found


def dividend_character_on(
    characters: Sequence[DividendCharacter], on: date
) -> DividendCharacter | None:
    """The dividend character in force on the ex-date *on*: the latest from on or before it."""
    applicable = [c for c in characters if c.effective_from <= on]
    return max(applicable, key=lambda c: c.effective_from) if applicable else None


def _income(
    repos: Repositories,
    engine: TaxEngine,
    txn: Transaction,
    account: Account,
    schedules: list[TaxRateSchedule],
    on: date,
    characters: dict[int, list[TaxCharacter]],
    dividend_characters: dict[int, list[DividendCharacter]],
    used: dict[int, DividendCharacter],
) -> tuple[TaxEvent, ...] | TaxProblem:
    """The tax on one ledger row's income, or a problem; nothing for a row that is not income.

    A dividend is taxed in two parts when its instrument declares a share of
    its dividends qualified that is neither 0 nor 1 (ADR 0055): the qualified
    part, rounded to the cent, and the rest.
    """
    kind: TaxKind
    character: TaxCharacter | None = None
    qualified_share: Decimal | None = None
    if txn.txn_type in _DIVIDENDS:
        if txn.is_qualified is not None:
            # The row's own character, stated when it was entered, wins (ADR 0055 §2).
            qualified_share = _ONE if txn.is_qualified else _ZERO
        else:
            declared = (
                dividend_character_on(dividend_characters.get(txn.instrument_id, []), on)
                if txn.instrument_id is not None
                else None
            )
            if declared is None:
                return TaxProblem(on, on, _undeclared_dividend(repos, txn, on))
            used[declared.dividend_character_id] = declared
            qualified_share = declared.qualified_share
        kind = (
            TaxKind.QUALIFIED_DIVIDEND if qualified_share == _ONE else TaxKind.ORDINARY_DIVIDEND
        )
        # A fund's declared exemption applies to its dividends (ADR 0053 §4).
        if txn.instrument_id is not None:
            character = character_on(characters.get(txn.instrument_id, []), on)
    elif txn.txn_type is TransactionType.CAPITAL_GAIN_LT:
        kind = TaxKind.LONG_TERM_DISTRIBUTION
    elif txn.txn_type is TransactionType.CAPITAL_GAIN_ST:
        kind = TaxKind.SHORT_TERM_DISTRIBUTION
    elif txn.txn_type is TransactionType.INTEREST and txn.instrument_id is None:
        kind = TaxKind.CASH_INTEREST
    elif txn.txn_type in _INSTRUMENT_INTEREST and txn.instrument_id is not None:
        if _bears_interest(repos, txn.instrument_id):
            return ()  # in the bond's daily interest
        character = character_on(characters.get(txn.instrument_id, []), on)
        if character is None:
            return TaxProblem(on, on, _undeclared_interest(repos, txn.instrument_id, on))
        kind = TaxKind.INSTRUMENT_INTEREST
    else:
        return ()

    try:
        schedule = engine.rate_in_force(schedules, on, account_name=account.name)
    except PortableError as refusal:
        return TaxProblem(on, on, refusal)
    amount = (
        txn.gross_amount
        if txn.gross_amount is not None
        else (txn.net_cash_effect + txn.taxes_withheld)
    )
    if qualified_share is None or qualified_share in (_ZERO, _ONE):
        parts = [(kind, amount)]
    else:
        with money_context():
            qualified = quantize_money(amount * qualified_share)
            parts = [
                (TaxKind.QUALIFIED_DIVIDEND, qualified),
                (TaxKind.ORDINARY_DIVIDEND, amount - qualified),
            ]
    found: list[TaxEvent] = []
    for part_kind, part in parts:
        rate = rate_of(part_kind, schedule, character)
        with money_context():
            tax = quantize_money(part * rate)
        found.append(
            TaxEvent(on, txn.account_id, part_kind, part, rate, tax, f"txn {txn.txn_id}")
        )
    return tuple(found)


def _bond_interest(
    repos: Repositories,
    engine: TaxEngine,
    account: Account,
    instrument_id: int,
    rows: Sequence[Transaction],
    schedules: list[TaxRateSchedule],
    characters: Sequence[TaxCharacter],
    through: date,
) -> tuple[list[TaxEvent], list[TaxProblem]]:
    """A bond's interest, taxed as it accrues, each day it is held. ADR 0053 §2, A.1.c.

    A day's interest is the change in the interest accrued on the face held,
    plus interest paid that day, plus the accrued interest a trade exchanged
    that day, signed like cash: bought accrued interest is not income, and
    sold accrued interest is not lost (ADR 0041). The accrual is
    :func:`portable_core.domain.bonds.accrued_interest`, which the snapshots
    sum, so the two cannot disagree. Unrounded until the period's sum.
    """
    instrument = repos.instruments.get(instrument_id)
    assert instrument is not None
    lots = repos.lots.lots_of(account.account_id, instrument_id)
    if not lots or instrument.bond is None:
        return [], []
    disposed = [
        d
        for d in repos.lots.dispositions(account_id=account.account_id)
        if d.instrument_id == instrument_id
    ]
    received: dict[date, Decimal] = {}
    exchanged: dict[date, Decimal] = {}
    for txn in rows:
        if txn.instrument_id != instrument_id:
            continue
        if txn.txn_type in _INSTRUMENT_INTEREST:
            on = txn.accrues_from or txn.trade_date
            amount = txn.gross_amount if txn.gross_amount is not None else txn.net_cash_effect
            received[on] = received.get(on, _ZERO) + amount
        if txn.accrued_interest is not None:
            exchanged[txn.trade_date] = (
                exchanged.get(txn.trade_date, _ZERO) + txn.accrued_interest
            )

    first = min(lot.open_date for lot in lots)
    events: list[TaxEvent] = []
    problems: list[TaxProblem] = []
    undeclared_from: date | None = None
    day, before = first, _ZERO
    while day <= through:
        with decimal.localcontext(RETURN_CONTEXT):
            face = sum((lot.original_quantity for lot in lots if lot.open_date <= day), _ZERO)
            face -= sum((d.quantity for d in disposed if d.disposition_date <= day), _ZERO)
        if face == 0 and day not in received and day not in exchanged and before == 0:
            if undeclared_from is not None:
                problems.append(_gap(repos, instrument_id, undeclared_from, day - _DAY))
                undeclared_from = None
            day += _DAY
            continue
        try:
            accrued = accrued_interest(instrument.bond, face, day) if face else _ZERO
        except OddFirstPeriod as odd:
            problems.append(
                TaxProblem(
                    day,
                    None,
                    ValidationError(
                        f"{instrument.symbol}'s interest on {day.isoformat()} cannot be "
                        f"accrued: {odd}",
                        code=E_AFTER_TAX_INTEREST_UNDECLARED,
                        remedy="Record the bond's first coupon date (ADR 0041).",
                        symbol=instrument.symbol,
                    ),
                )
            )
            break
        with decimal.localcontext(RETURN_CONTEXT):
            income = accrued - before + received.get(day, _ZERO) + exchanged.get(day, _ZERO)
        before = accrued
        character = character_on(characters, day)
        if character is None:
            if undeclared_from is None:
                undeclared_from = day
            day += _DAY
            continue
        if undeclared_from is not None:
            problems.append(_gap(repos, instrument_id, undeclared_from, day - _DAY))
            undeclared_from = None
        if income:
            try:
                schedule = engine.rate_in_force(schedules, day, account_name=account.name)
            except PortableError as refusal:
                problems.append(TaxProblem(day, day, refusal))
                day += _DAY
                continue
            rate = rate_of(TaxKind.INSTRUMENT_INTEREST, schedule, character)
            with decimal.localcontext(RETURN_CONTEXT):
                tax = income * rate
            events.append(
                TaxEvent(
                    day,
                    account.account_id,
                    TaxKind.INSTRUMENT_INTEREST,
                    income,
                    rate,
                    tax,
                    f"{instrument.symbol} accrued {day.isoformat()}",
                )
            )
        day += _DAY
    if undeclared_from is not None:
        problems.append(_gap(repos, instrument_id, undeclared_from, None))
    return events, problems


def _gap(repos: Repositories, instrument_id: int, first: date, last: date | None) -> TaxProblem:
    return TaxProblem(first, last, _undeclared_interest(repos, instrument_id, first))


def rate_of(
    kind: TaxKind, schedule: TaxRateSchedule, character: TaxCharacter | None
) -> Decimal:
    """The rate on *kind*, as `pt tax` combines rates, less any declared exemption.

    ``(1 - federal exempt) x (federal + NIIT) + (1 - state exempt) x state``:
    income exempt from federal tax is exempt from the NIIT too.
    """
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
        TaxKind.INSTRUMENT_INTEREST: schedule.short_term_federal,
    }[kind]
    federal_kept = _ONE - (character.federal_exempt if character is not None else _ZERO)
    state_kept = _ONE - (character.state_exempt if character is not None else _ZERO)
    with money_context():
        return federal_kept * (federal + schedule.niit) + state_kept * schedule.state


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
            "ordinary rate. The after-tax return assumes neither. Declare the share of "
            f"{symbol}'s dividends that is qualified, as the broker's 1099-DIV states it: "
            f"`pt instrument dividend-character set {symbol} --qualified-share SHARE "
            "--effective-from DATE --reference TEXT` (ADR 0055)."
        ),
        txn_id=txn.txn_id,
        symbol=symbol,
        on=on.isoformat(),
    )


def _undeclared_interest(repos: Repositories, instrument_id: int, on: date) -> ValidationError:
    symbol = _symbol(repos, instrument_id)
    return ValidationError(
        f"{symbol} accrues interest from {on.isoformat()}, and whether that interest "
        "is exempt from federal or state tax is not declared",
        code=E_AFTER_TAX_INTEREST_UNDECLARED,
        remedy=(
            "A Treasury's interest owes no state tax and a municipal bond's no federal "
            f"tax. Taxing it at the full rate would overstate the tax. Declare it: `pt "
            f"instrument tax-character set {symbol} --federal-exempt SHARE "
            "--state-exempt SHARE --effective-from DATE --reference TEXT` (ADR 0053 §4)."
        ),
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


# ── mark-to-liquidation (ADR 0053 §3) ───────────────────────────────────────


@dataclass(frozen=True, slots=True)
class LiquidationMonth:
    """One month end to the next, at liquidation value. ADR 0053 §3.

    *gain* and *capital* are the net-of-fees Modified Dietz numerator and
    day-weighted denominator over the month, before tax, composed exactly from
    the walk's sub-periods (:func:`month_parts`); the embedded taxes are those
    of :func:`portable_core.services.liquidation.embedded_taxes` at either end.
    """

    after: date
    through: date
    gain: Decimal
    capital: Decimal
    realized_taxes: Decimal
    embedded_start: Decimal
    embedded_end: Decimal
    value: Decimal

    @property
    def days(self) -> int:
        return (self.through - self.after).days


@dataclass(frozen=True, slots=True)
class MarkToLiquidation:
    """The mark-to-liquidation return over a period: its months, linked."""

    value: Decimal
    months: tuple[LiquidationMonth, ...]


def liquidate(
    gain: Decimal,
    capital: Decimal,
    days: int,
    realized_taxes: Decimal,
    embedded_start: Decimal,
    embedded_end: Decimal,
) -> Decimal:
    """A.1.a's Modified Dietz formula with liquidation values in place of market values.

    ::

        (LV_end - LV_start - sum(F) - Realized Taxes)
        ---------------------------------------------- ,   LV = MV - embedded tax
              LV_start + sum(w x F)

    Cash flows count at face, so with *gain* ``= MV_end - MV_start - sum(F)``
    and *capital* ``= days x (MV_start + sum(w x F))``, as :func:`dietz_parts`
    states them, the return is::

        (gain - realized - (embedded_end - embedded_start)) x days
        ----------------------------------------------------------
                  capital - days x embedded_start

    The USIPC guidance's Example 1 is 30.7% by it (Appendix A, C.i).

    Raises:
        ValidationError: the capital at liquidation value is not positive.
    """
    with decimal.localcontext(RETURN_CONTEXT):
        span = Decimal(days)
        denominator = capital - span * embedded_start
        if denominator <= 0:
            raise ValidationError(
                "the mark-to-liquidation return is undefined: the capital it is "
                "measured on, at liquidation value, is not positive",
                code=E_RETURN_UNDEFINED,
                remedy="Measure a period that excludes it; the pre-liquidation return "
                "is unaffected.",
            )
        return (gain - realized_taxes - (embedded_end - embedded_start)) * span / denominator


def month_groups(result: TimeWeightedReturn) -> tuple[tuple[SubPeriod, ...], ...]:
    """*result*'s sub-periods, grouped from one month end to the next.

    A group ends at a sub-period ending on a month end, at the result's end,
    or where the sub-periods do not join. A sub-period across a month end, a
    stretch of unpriced days measured by Modified Dietz (ADR 0040), carries
    its month on to the next month end it reaches: a liquidation value is
    taken only on a valued day.
    """
    groups: list[tuple[SubPeriod, ...]] = []
    current: list[SubPeriod] = []
    for sub in result.subperiods:
        if current and sub.after != current[-1].through:
            groups.append(tuple(current))
            current = []
        current.append(sub)
        if (sub.through + _DAY).day == 1:
            groups.append(tuple(current))
            current = []
    if current:
        groups.append(tuple(current))
    return tuple(groups)


def month_parts(subs: Sequence[SubPeriod], basis: Basis) -> tuple[Decimal, Decimal]:
    """One Modified Dietz gain and capital over *subs*, composed exactly from theirs.

    Each sub-period's flows, the fees *basis* undoes among them, sit at a
    day-weight its own capital already states. Over the longer span each moves
    by the days between the span's start and the sub-period's: the gains add,
    and the capital is ``D x V_B`` plus, per sub-period,
    ``(capital - d x V_b) + (D - offset - d) x (V_e - V_b - gain)``. Over one
    sub-period it is that sub-period's own; over a month of days it is the
    month's Modified Dietz, with no flow re-dated.
    """
    first = subs[0].after
    span = Decimal((subs[-1].through - first).days)
    with decimal.localcontext(RETURN_CONTEXT):
        gain = _ZERO
        capital = span * subs[0].beginning_value
        for sub in subs:
            measure = sub.measure_for(basis)
            days = Decimal(sub.days)
            offset = Decimal((sub.after - first).days)
            flows = sub.ending_value - sub.beginning_value - measure.gain
            gain += measure.gain
            capital += (measure.capital - days * sub.beginning_value) + (
                span - offset - days
            ) * flows
        return gain, capital


def _not_liquidated(message: str, **context: object) -> ValidationError:
    return ValidationError(
        message,
        code=E_AFTER_TAX_NOT_LIQUIDATED,
        remedy="The pre-liquidation return, the one the standard requires, is unaffected.",
        **context,
    )


def mark_to_liquidation(
    result: TimeWeightedReturn,
    found: Taxes,
    embedded: Mapping[date, EmbeddedTax],
    in_kind: Mapping[int, str],
) -> MarkToLiquidation:
    """*result*'s net-of-fees return at liquidation value, month by month, linked.

    *embedded* holds the embedded tax at every month end :func:`month_groups`
    gives; *in_kind* names each flow, by transaction id, that moved securities
    into or out of a taxable account.

    Raises:
        PortableError: a tax problem covers the days (§4), an end's embedded
            tax cannot be stated, the result is estimated, or securities moved
            in kind: their embedded tax at the transfer is not stated.
    """
    if result.is_estimated:
        raise _not_liquidated(
            "a return estimated over unpriced days (ADR 0044) is not taken to "
            "liquidation: the tax on a sale at a carried price is not a tax anyone owes"
        )
    refusal = found.refusal_between(result.start - _DAY, result.end)
    if refusal is not None:
        raise refusal
    months: list[LiquidationMonth] = []
    for subs in month_groups(result):
        after, through = subs[0].after, subs[-1].through
        moved = [f for sub in subs for f in sub.flows if f.txn_id in in_kind]
        if moved:
            raise _not_liquidated(
                f"{in_kind[moved[0].txn_id]} on {moved[0].on.isoformat()} moved securities "
                "in kind across a taxable account's boundary; their embedded tax at the "
                "transfer is not stated, so the month's flows have no liquidation value",
                txn_id=moved[0].txn_id,
            )
        ends = (embedded[after], embedded[through])
        for end in ends:
            if end.refusal is not None:
                raise end.refusal
        start_tax, end_tax = ends[0].tax, ends[1].tax
        assert start_tax is not None and end_tax is not None
        gain, capital = month_parts(subs, AFTER_TAX_BASIS)
        with money_context():
            realized = sum((e.tax for e in found.between(after, through)), _ZERO)
        months.append(
            LiquidationMonth(
                after=after,
                through=through,
                gain=gain,
                capital=capital,
                realized_taxes=realized,
                embedded_start=start_tax,
                embedded_end=end_tax,
                value=liquidate(
                    gain, capital, (through - after).days, realized, start_tax, end_tax
                ),
            )
        )
    return MarkToLiquidation(link(m.value for m in months), tuple(months))


def liquidation_dates(results: Iterable[TimeWeightedReturn]) -> set[date]:
    """Every day a liquidation value is needed on for *results*."""
    return {
        on
        for result in results
        if not result.is_estimated
        for subs in month_groups(result)
        for on in (subs[0].after, subs[-1].through)
    }


# ── declaring a tax character ────────────────────────────────────────────────


def declare_tax_character(
    repos: Repositories,
    instrument_id: int,
    *,
    effective_from: date,
    federal_exempt: Decimal,
    state_exempt: Decimal,
    source: str,
    note: str | None = None,
    corrects: bool = False,
) -> TaxCharacter:
    """Record how much of an instrument's income is exempt, from a date. ADR 0053 §4.

    Never edited. A declaration entered wrongly is replaced on its own date
    with *corrects*, and kept (ADR 0025 decision 5). Nothing stored depends on
    it, so a date in the past needs no restatement.

    Raises:
        ValidationError: a share outside 0 to 1, an empty source, a second
            declaration on one date without *corrects*, or *corrects* with
            nothing on that date to correct.
    """
    for name, share in (("--federal-exempt", federal_exempt), ("--state-exempt", state_exempt)):
        if not _ZERO <= share <= _ONE:
            raise ValidationError(
                f"{name} is a share of the income, from 0 to 1, not {share}",
                code=E_AFTER_TAX_INTEREST_UNDECLARED,
                remedy="0 is fully taxable, 1 fully exempt; a fund may sit between.",
                share=str(share),
            )
    if not source.strip():
        raise ValidationError(
            "a tax character needs its source",
            code=E_AFTER_TAX_INTEREST_UNDECLARED,
            remedy="Where it was read: a prospectus, a 1099-DIV footnote, 'US Treasury'.",
        )
    same_day = [
        c
        for c in repos.instruments.tax_characters(instrument_id)
        if c.effective_from == effective_from
    ]
    if same_day and not corrects:
        raise ValidationError(
            f"a tax character is already declared from {effective_from.isoformat()}",
            code=E_AFTER_TAX_INTEREST_UNDECLARED,
            remedy="Pass --corrects to replace it; the one it replaces is kept.",
        )
    if corrects and not same_day:
        raise ValidationError(
            f"nothing is declared on {effective_from.isoformat()} to correct",
            code=E_AFTER_TAX_INTEREST_UNDECLARED,
            remedy="Without --corrects, it is declared from that date.",
        )
    character = TaxCharacter(
        tax_character_id=0,
        instrument_id=instrument_id,
        effective_from=effective_from,
        federal_exempt=federal_exempt,
        state_exempt=state_exempt,
        source=source,
        note=note,
        corrects_tax_character_id=same_day[0].tax_character_id if same_day else None,
    )
    new_id = repos.instruments.add_tax_character(character)
    return TaxCharacter(
        tax_character_id=new_id,
        instrument_id=instrument_id,
        effective_from=effective_from,
        federal_exempt=federal_exempt,
        state_exempt=state_exempt,
        source=source,
        note=note,
        corrects_tax_character_id=character.corrects_tax_character_id,
    )


def declare_dividend_character(
    repos: Repositories,
    instrument_id: int,
    *,
    effective_from: date,
    qualified_share: Decimal,
    source: str,
    note: str | None = None,
    corrects: bool = False,
) -> DividendCharacter:
    """Record the share of an instrument's dividends taxed as qualified, from a date. ADR 0055.

    It applies to a dividend whose ledger row does not say, from the dividend's
    ex-date. Never edited: a declaration entered wrongly is replaced on its own
    date with *corrects*, and kept (ADR 0025 decision 5). Nothing stored
    depends on it, so a date in the past needs no restatement.

    Raises:
        ValidationError: a share outside 0 to 1, an empty source, a second
            declaration on one date without *corrects*, or *corrects* with
            nothing on that date to correct.
    """
    if not _ZERO <= qualified_share <= _ONE:
        raise ValidationError(
            "--qualified-share is a share of the dividends, from 0 to 1, "
            f"not {qualified_share}",
            code=E_AFTER_TAX_DIVIDEND_UNDECLARED,
            remedy="0 is wholly non-qualified, 1 wholly qualified; a fund may sit between.",
            share=str(qualified_share),
        )
    if not source.strip():
        raise ValidationError(
            "a dividend character needs its source",
            code=E_AFTER_TAX_DIVIDEND_UNDECLARED,
            remedy=(
                "Where it was read: '1099-DIV 2024, box 1b / 1a', or the owner's own decision."
            ),
        )
    same_day = [
        c
        for c in repos.instruments.dividend_characters(instrument_id)
        if c.effective_from == effective_from
    ]
    if same_day and not corrects:
        raise ValidationError(
            f"a dividend character is already declared from {effective_from.isoformat()}",
            code=E_AFTER_TAX_DIVIDEND_UNDECLARED,
            remedy="Pass --corrects to replace it; the one it replaces is kept.",
        )
    if corrects and not same_day:
        raise ValidationError(
            f"nothing is declared on {effective_from.isoformat()} to correct",
            code=E_AFTER_TAX_DIVIDEND_UNDECLARED,
            remedy="Without --corrects, it is declared from that date.",
        )
    character = DividendCharacter(
        dividend_character_id=0,
        instrument_id=instrument_id,
        effective_from=effective_from,
        qualified_share=qualified_share,
        source=source,
        note=note,
        corrects_dividend_character_id=same_day[0].dividend_character_id if same_day else None,
    )
    new_id = repos.instruments.add_dividend_character(character)
    return DividendCharacter(
        dividend_character_id=new_id,
        instrument_id=instrument_id,
        effective_from=effective_from,
        qualified_share=qualified_share,
        source=source,
        note=note,
        corrects_dividend_character_id=character.corrects_dividend_character_id,
    )


# ── every period, and each year's figures ───────────────────────────────────


@dataclass(frozen=True, slots=True)
class AfterTaxRow:
    """One period of `pert periods`, after tax: its return, or why it has none."""

    row: PeriodRow
    found: AfterTaxReturn | None
    #: Over a year or more; None under it, or when the period has no return.
    annualized: Decimal | None
    refusal: PortableError | None
    #: ADR 0053 §3, in addition: None when not asked for, or refused.
    liquidation: MarkToLiquidation | None = None
    liquidation_annualized: Decimal | None = None
    liquidation_refusal: PortableError | None = None


@dataclass(frozen=True, slots=True)
class YearDeviation:
    """The three-year standard deviation at one fiscal year end. USIPC A.4.h.

    ADR 0053, phase 3: of the after-tax monthly returns, beside the
    net-of-fees ones they are taken from and the benchmark's, over the same
    36 months `pert risk` counts. Each a value or its reason.
    """

    after_tax: Decimal | None
    after_tax_refusal: PortableError | None
    before_tax: Decimal | None
    before_tax_refusal: PortableError | None
    benchmark: Decimal | None
    benchmark_refusal: PortableError | None
    #: The run of months to the year end with an after-tax return, up to 36.
    months: int
    is_estimated: bool

    @classmethod
    def refused(cls, why: PortableError, months: int = 0) -> YearDeviation:
        return cls(None, why, None, why, None, why, months, False)


@dataclass(frozen=True, slots=True)
class YearFigures:
    """What ADR 0053 §7 reports at one fiscal year end."""

    label: str
    year_end: date
    #: Unrealized gains in taxable accounts, over the level's value (A.4.e).
    unrealized_gains: Decimal | None
    unrealized_share: Decimal | None
    unrealized_refusal: PortableError | None
    #: Tax over income on interest and non-qualified dividends (A.4.f).
    ordinary_income_rate: Decimal | None
    #: Only in a year whose realized losses exceed its realized gains (B.3.b).
    harvesting_benefit: Decimal | None
    #: The three-year standard deviation as of the year end (A.4.h).
    deviation: YearDeviation


@dataclass(frozen=True, slots=True)
class AfterTaxTable:
    periods: PeriodTable
    summary: tuple[AfterTaxRow, ...]
    fiscal_years: tuple[AfterTaxRow, ...]
    years: tuple[YearFigures, ...]
    found: Taxes
    #: Each taxable account taking part, with the schedules it was taxed at.
    rates: tuple[tuple[Account, tuple[TaxRateSchedule, ...]], ...]
    #: What must be said about the benchmarks the year-end deviations used.
    benchmark_disclosures: tuple[str, ...] = ()
    #: Whether each row was also taken to liquidation (ADR 0053 §3).
    liquidation: bool = False

    @property
    def rows(self) -> tuple[AfterTaxRow, ...]:
        return self.summary + self.fiscal_years


def after_tax_table(
    repos: Repositories,
    *,
    through: date,
    account: Account | None = None,
    staleness_days: int,
    estimate: Decimal | None = None,
    periods: PeriodTable | None = None,
    liquidation: bool = False,
) -> AfterTaxTable:
    """Every period `pert periods` measures, after tax, and each year's figures. ADR 0053.

    *periods* is that table when the caller has it already, as `pert summary`
    does, so the page's after-tax rows are taken from the same walk as its
    returns; it must be the table for *through*, *account* and *estimate*.

    With *liquidation*, each row also carries its mark-to-liquidation return
    (ADR 0053 §3), from one replay over every month end the rows need.

    Raises:
        PortableError: what `pert periods` raises when no period can be
            measured. A period the after-tax return cannot cover keeps its
            place with its reason.
    """
    table = periods or period_table(
        repos,
        through=through,
        account=account,
        staleness_days=staleness_days,
        estimate=estimate,
    )
    accounts = [account] if account is not None else repos.accounts.all()
    found = taxes(repos, accounts=accounts, through=through)
    marks: _Marks | None = None
    if liquidation:
        results = [r.result for r in (*table.summary, *table.fiscal_years) if r.result]
        marks = _Marks(
            embedded_taxes(
                repos, accounts, liquidation_dates(results), staleness_days=staleness_days
            ),
            _in_kind(repos, results),
        )
    summary = tuple(_row(row, found, marks) for row in table.summary)
    fiscal_years = tuple(_row(row, found, marks) for row in table.fiscal_years)
    taxable = [a for a in accounts if a.account_type is AccountType.TAXABLE]
    try:
        # Net-of-fees, the after-tax return's own basis (ADR 0053 §6), whatever
        # `pert risk` defaults to: the before-tax figure is the one taxes act on.
        report: risk.RiskReport | PortableError = risk.risk_report(
            repos,
            as_of=through,
            account=account,
            staleness_days=staleness_days,
            basis=AFTER_TAX_BASIS,
            estimate=estimate,
        )
    except PortableError as refusal:
        report = refusal
    years = tuple(
        _year(repos, row, found, taxable, staleness_days, report)
        for row in table.fiscal_years
        if row.result is not None
    )
    return AfterTaxTable(
        periods=table,
        summary=summary,
        fiscal_years=fiscal_years,
        years=years,
        found=found,
        rates=tuple((a, tuple(repos.accounts.rate_schedules(a.account_id))) for a in taxable),
        benchmark_disclosures=(
            report.benchmark_disclosures if isinstance(report, risk.RiskReport) else ()
        ),
        liquidation=liquidation,
    )


@dataclass(frozen=True, slots=True)
class _Marks:
    """What every row's mark-to-liquidation return is read from."""

    embedded: Mapping[date, EmbeddedTax]
    in_kind: Mapping[int, str]


def _in_kind(repos: Repositories, results: Iterable[TimeWeightedReturn]) -> dict[int, str]:
    """Each flow of *results* that moved securities into or out of a taxable account."""
    moved: dict[int, str] = {}
    seen: set[int] = set()
    for result in results:
        for sub in result.subperiods:
            for flow in sub.flows:
                if flow.txn_id in seen:
                    continue
                seen.add(flow.txn_id)
                txn = repos.transactions.get(flow.txn_id)
                if txn is None or txn.instrument_id is None:
                    continue
                touched = (repos.accounts.get(txn.account_id),) + (
                    (repos.accounts.get(txn.counter_account_id),)
                    if txn.counter_account_id is not None
                    else ()
                )
                if any(a is not None and a.is_taxable for a in touched):
                    moved[flow.txn_id] = (
                        f"txn {txn.txn_id}, {txn.txn_type} of "
                        f"{_symbol(repos, txn.instrument_id)}"
                    )
    return moved


def _annualized(value: Decimal, result: TimeWeightedReturn) -> Decimal | None:
    after = result.start - _DAY
    if not at_least_a_year(after, result.end):
        return None
    try:
        return annualize(value, after=after, through=result.end)
    except PortableError:
        return None


def _row(row: PeriodRow, found: Taxes, marks: _Marks | None = None) -> AfterTaxRow:
    if row.result is None:
        return AfterTaxRow(row, None, None, row.refusal, liquidation_refusal=row.refusal)
    try:
        measured = after_tax(row.result, found)
    except PortableError as refusal:
        return AfterTaxRow(row, None, None, refusal, liquidation_refusal=refusal)
    annualized = _annualized(measured.value, row.result)
    if marks is None:
        return AfterTaxRow(row, measured, annualized, None)
    try:
        marked = mark_to_liquidation(row.result, found, marks.embedded, marks.in_kind)
    except PortableError as refusal:
        return AfterTaxRow(row, measured, annualized, None, liquidation_refusal=refusal)
    return AfterTaxRow(
        row,
        measured,
        annualized,
        None,
        liquidation=marked,
        liquidation_annualized=_annualized(marked.value, row.result),
    )


def _year(
    repos: Repositories,
    row: PeriodRow,
    found: Taxes,
    taxable: Sequence[Account],
    staleness_days: int,
    report: risk.RiskReport | PortableError,
) -> YearFigures:
    assert row.result is not None
    result = row.result
    events = found.between(result.start - _DAY, result.end)
    gains = [e for e in events if e.kind is TaxKind.REALIZED_GAIN]
    with money_context():
        realized_gains = sum((e.amount for e in gains if e.amount > 0), _ZERO)
        realized_losses = -sum((e.amount for e in gains if e.amount < 0), _ZERO)
        beginning = result.subperiods[0].beginning_value
        ending = result.subperiods[-1].ending_value
    benefit: Decimal | None = None
    if realized_losses > realized_gains:
        with decimal.localcontext(RETURN_CONTEXT):
            # The guidance's formula (Appendix A, E): the tax value of the net
            # losses over the average of the beginning and ending values.
            benefit = -sum((e.tax for e in gains), _ZERO) / ((beginning + ending) / 2)

    unrealized: Decimal | None = None
    share: Decimal | None = None
    refusal: PortableError | None = None
    if not taxable:
        unrealized, share = _ZERO, _ZERO
    else:
        view, _ = holdings_on(
            repos, list(taxable), result.end, staleness_tolerance_days=staleness_days
        )
        if not view.is_complete:
            first = view.unvalued[0]
            refusal = ValidationError(
                f"the unrealized gains on {result.end.isoformat()} cannot be stated: "
                f"{first.symbol} in {first.account} cannot be valued ({first.code})",
                code=first.code,
                remedy="Price it for that day, as `pt holdings --as-of` asks.",
            )
        else:
            with money_context():
                unrealized = sum(
                    (line.unrealized for line in view.lines if line.unrealized is not None),
                    _ZERO,
                )
            total = row.ending_value
            if total:
                with decimal.localcontext(RETURN_CONTEXT):
                    share = unrealized / total
    return YearFigures(
        label=row.window.label,
        year_end=result.end,
        unrealized_gains=unrealized,
        unrealized_share=share,
        unrealized_refusal=refusal,
        ordinary_income_rate=ordinary_income_rate(events),
        harvesting_benefit=benefit,
        deviation=_deviation(report, result.end, found),
    )


def _deviation(
    report: risk.RiskReport | PortableError, end: date, found: Taxes
) -> YearDeviation:
    """USIPC A.4.h at *end*: the months `pert risk` counts, each taken after tax.

    A month whose after-tax return is refused ends the run, as an unmeasured
    month ends `pert risk`'s (ADR 0053, phase 3). The benchmark is the
    before-tax index: there is no after-tax benchmark (ADR 0053 §9).
    """
    if isinstance(report, PortableError):
        return YearDeviation.refused(report)
    row = next((r for r in report.rows if r.as_of == end), None)
    if row is None:
        return YearDeviation.refused(
            risk.too_few_months(
                f"the months do not reach {end.isoformat()}", as_of=end.isoformat(), counted=0
            )
        )
    before, benchmark = row.portfolio, row.benchmark
    if before.deviation is None:
        assert before.deviation_refusal is not None
        refused = before.deviation_refusal
        return YearDeviation(
            None, refused, None, refused, benchmark.deviation, benchmark.deviation_refusal,
            row.months_counted, False,
        )  # fmt: skip
    stop = next(i for i, month in enumerate(report.months) if month.last == end)
    run = report.months[stop - risk.MONTHS + 1 : stop + 1]
    values: list[Decimal] = []
    why: PortableError | None = None
    for month in reversed(run):
        assert month.result is not None
        try:
            values.append(after_tax(month.result, found).value)
        except PortableError as refusal:
            why = risk.too_few_months(
                f"{len(values)} consecutive month(s) to {end.isoformat()} have an after-tax "
                f"return, not {risk.MONTHS}: {month.first:%B %Y} has none: {refusal.message}",
                as_of=end.isoformat(),
                counted=len(values),
                cause=refusal.code,
            )
            break
    values.reverse()
    return YearDeviation(
        after_tax=risk.annualized_deviation(values) if why is None else None,
        after_tax_refusal=why,
        before_tax=before.deviation,
        before_tax_refusal=None,
        benchmark=benchmark.deviation,
        benchmark_refusal=benchmark.deviation_refusal,
        months=len(values),
        is_estimated=row.is_estimated,
    )
