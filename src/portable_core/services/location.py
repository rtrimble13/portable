"""Asset location: what each holding's income is expected to cost in tax, by account.

Issue #36, part 2, as the owner settled it. A holding's **drag** in an
account is the tax a dollar of it there is expected to owe on its
distributions in a year: its trailing twelve months' distributions per share,
over its price today, split by what they were -- a qualified dividend, an
ordinary one, a fund's long- or short-term gain distribution, interest --
each at the rate the account's schedule in force today sets for it. A
sheltered account's drag is zero. `po rebalance --location-years N` weighs N
years of it against the tax of moving: what is taxed heavily is drawn to a
sheltered account, and what is taxed lightly to a taxable one.

**Where a trailing year comes from** (the owner):

1. **The ledger**, where some account held the instrument on every day of the
   year: each distribution that account was entitled to, over the shares it
   held at the close before the ex-date. A dividend's character is the row's
   own, else the declaration in force on its ex-date (ADR 0055), exactly as
   the after-tax return reads it.
2. **Otherwise a `.bmk`** (the target, or ``--distributions``): its stored
   cash dividends per share over the year, each of the character the `.port`
   declares for the instrument on its ex-date, over its own close today.
3. **Otherwise it is refused**, naming the instrument. A yield is never
   assumed, and a part year is never scaled up to a whole one.

A split, merger or other change of shares inside the year is refused from
either source: a distribution per share before it is not one after it. A bond
held directly is refused: its interest accrues by its coupon, which asset
location does not model yet. Cash's interest is not counted, and the report
says so. The drag is an estimate, labelled as one: next year's distributions
are not this year's, and nothing here is tax advice.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.decimals import ZERO, money_context
from portable_core.domain.enums import InstrumentType, TransactionType
from portable_core.domain.models import Account, Instrument, Transaction
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services.after_tax import (
    TaxKind,
    character_on,
    dividend_character_on,
    rate_of,
)
from portable_core.services.index_construction import IndexInputs, inputs_of
from portable_core.services.replay import effective_ledger, over_dates
from portable_core.services.tax import TaxEngine

__all__ = [
    "LEDGER",
    "AccountDrag",
    "Distribution",
    "TrailingYield",
    "drag_rates",
    "one_year_before",
    "trailing_yields",
]

#: A trailing year read from the ledger; otherwise it names the `.bmk`.
LEDGER: Final = "ledger"

_ONE: Final = Decimal(1)
_DAY: Final = timedelta(days=1)
_DIVIDENDS: Final = frozenset({TransactionType.DIVIDEND, TransactionType.DIVIDEND_REINVEST})
_GAINS: Final = {
    TransactionType.CAPITAL_GAIN_LT: TaxKind.LONG_TERM_DISTRIBUTION,
    TransactionType.CAPITAL_GAIN_ST: TaxKind.SHORT_TERM_DISTRIBUTION,
}
_INTEREST: Final = frozenset(
    {TransactionType.INTEREST, TransactionType.COUPON, TransactionType.ACCRUAL_INCOME}
)
#: What changes the shares a distribution is paid on.
_RESHAPES: Final = frozenset(
    {
        TransactionType.SPLIT,
        TransactionType.REVERSE_SPLIT,
        TransactionType.STOCK_DIVIDEND,
        TransactionType.SPINOFF,
        TransactionType.MERGER_CASH,
        TransactionType.MERGER_STOCK,
        TransactionType.MERGER_MIXED,
        TransactionType.SYMBOL_CHANGE,
        TransactionType.DELIST,
    }
)
#: Kinds a declared exemption applies to, as the after-tax return applies it.
_EXEMPTED: Final = frozenset(
    {TaxKind.QUALIFIED_DIVIDEND, TaxKind.ORDINARY_DIVIDEND, TaxKind.INSTRUMENT_INTEREST}
)


def one_year_before(on: date) -> date:
    """The same day a year earlier; 28 February for 29 February."""
    try:
        return on.replace(year=on.year - 1)
    except ValueError:
        return on.replace(year=on.year - 1, day=28)


@dataclass(frozen=True, slots=True)
class Distribution:
    """One distribution counted in a trailing year, per share, of one kind."""

    ex_date: date
    kind: TaxKind
    per_share: Decimal
    #: ``txn 12``, or ``.bmk dividend 4``.
    source: str


@dataclass(frozen=True, slots=True)
class TrailingYield:
    """An instrument's distributions over the year to *through*, over its price."""

    instrument: Instrument
    #: The year: entitlements after *after*, to the end of *through*.
    after: date
    through: date
    #: Its price per share today, as the yield is read: the `.port`'s, or the
    #: `.bmk`'s close.
    price: Decimal
    distributions: tuple[Distribution, ...]
    #: :data:`LEDGER`, or the `.bmk`'s name.
    source: str
    #: The account whose year it is, read from the ledger.
    account: str | None = None

    def by_kind(self) -> dict[TaxKind, Decimal]:
        """Each kind's distributions per dollar held: its part of the yield."""
        found: dict[TaxKind, Decimal] = {}
        with money_context():
            for d in self.distributions:
                found[d.kind] = found.get(d.kind, ZERO) + d.per_share
            return {k: v / self.price for k, v in sorted(found.items())}

    @property
    def total(self) -> Decimal:
        """The whole trailing yield, every kind."""
        with money_context():
            return sum(self.by_kind().values(), ZERO)


@dataclass(frozen=True, slots=True)
class AccountDrag:
    """An instrument's drag in one taxable account: tax per dollar held a year."""

    account: str
    symbol: str
    per_year: Decimal
    #: Each kind's yield and the account's rate on it.
    parts: tuple[tuple[TaxKind, Decimal, Decimal], ...]


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


# ── the ledger's year ────────────────────────────────────────────────────────


def _amount(txn: Transaction) -> Decimal:
    """What a distribution paid, before withholding: as the after-tax return reads it."""
    if txn.gross_amount is not None:
        return txn.gross_amount
    with money_context():
        return txn.net_cash_effect + txn.taxes_withheld


def _held_by_day(
    repos: Repositories, days: set[date]
) -> dict[date, dict[tuple[int, int], Decimal]]:
    """Each account's long quantity of each instrument at the end of each of *days*."""
    accounts = repos.accounts.all(include_closed=True)

    def read(_on: date) -> dict[tuple[int, int], Decimal]:
        found: dict[tuple[int, int], Decimal] = {}
        for account in accounts:
            for position in repos.positions.all(account_id=account.account_id, open_only=True):
                for leg in position.legs:
                    if leg.signed_quantity <= 0:
                        continue
                    key = (account.account_id, leg.instrument_id)
                    with money_context():
                        found[key] = found.get(key, ZERO) + leg.signed_quantity
        return found

    wanted = sorted(days)
    walked = over_dates(repos, wanted, read)
    return dict(zip(wanted, walked.results, strict=True))


def _ledger_year(
    repos: Repositories,
    instruments: Sequence[Instrument],
    prices: Mapping[int, Decimal],
    after: date,
    through: date,
) -> tuple[dict[int, TrailingYield], dict[int, str]]:
    """Each instrument's year from the ledger, or why the ledger cannot give one."""
    ledger = effective_ledger(repos.transactions.in_ledger_order())
    ids = {i.instrument_id for i in instruments}
    rows: dict[int, list[Transaction]] = {i: [] for i in ids}
    for txn in ledger:
        if txn.instrument_id in ids and txn.trade_date <= through:
            rows[txn.instrument_id].append(txn)
    why: dict[int, str] = {}
    days: set[date] = {after, through}
    for instrument_id, mine in rows.items():
        reshaped = [
            t for t in mine if t.txn_type in _RESHAPES and after < t.trade_date <= through
        ]
        if reshaped:
            t = reshaped[0]
            why[instrument_id] = (
                f"its shares changed inside the year ({t.txn_type}, txn {t.txn_id}, "
                f"{t.trade_date.isoformat()})"
            )
            continue
        for t in mine:
            if t.trade_date > after:
                days.add(t.trade_date)
            if _is_income(t) and after < t.values_from <= through:
                days.add(t.values_from - _DAY)
    held = _held_by_day(repos, days)
    names = {a.account_id: a.name for a in repos.accounts.all(include_closed=True)}

    found: dict[int, TrailingYield] = {}
    for instrument in instruments:
        instrument_id = instrument.instrument_id
        if instrument_id in why:
            continue
        mine = rows[instrument_id]
        # The days its holding could change, and the days the year is read on.
        checks = {after, through} | {t.trade_date for t in mine if t.trade_date > after}
        holders = sorted(
            (
                account_id
                for account_id in names
                if all(held[d].get((account_id, instrument_id), ZERO) > 0 for d in checks)
            ),
            key=lambda a: (names[a], a),
        )
        if not holders:
            why[instrument_id] = (
                f"no account held it on every day from {after.isoformat()} to "
                f"{through.isoformat()}"
            )
            continue
        holder = holders[0]
        paid: list[Distribution] = []
        problem: str | None = None
        for t in mine:
            if t.account_id != holder or not _is_income(t):
                continue
            on = t.values_from
            if not after < on <= through:
                continue
            shares = held[on - _DAY].get((holder, instrument_id), ZERO)
            with money_context():
                per_share = _amount(t) / shares
            parts = _ledger_parts(repos, t, on, per_share)
            if isinstance(parts, str):
                problem = parts
                break
            paid.extend(parts)
        if problem is not None:
            why[instrument_id] = problem
            continue
        found[instrument_id] = TrailingYield(
            instrument=instrument,
            after=after,
            through=through,
            price=prices[instrument_id],
            distributions=tuple(paid),
            source=LEDGER,
            account=names[holder],
        )
    return found, why


def _is_income(txn: Transaction) -> bool:
    return (
        txn.txn_type in _DIVIDENDS
        or txn.txn_type in _GAINS
        or (txn.txn_type in _INTEREST and txn.instrument_id is not None)
    )


def _ledger_parts(
    repos: Repositories, txn: Transaction, on: date, per_share: Decimal
) -> list[Distribution] | str:
    """One ledger distribution per share, by kind, or why its kind is not known."""
    source = f"txn {txn.txn_id}"
    if txn.txn_type in _GAINS:
        return [Distribution(on, _GAINS[txn.txn_type], per_share, source)]
    if txn.txn_type in _INTEREST:
        return [Distribution(on, TaxKind.INSTRUMENT_INTEREST, per_share, source)]
    if txn.is_qualified is not None:
        share = _ONE if txn.is_qualified else ZERO
    else:
        assert txn.instrument_id is not None
        declared = dividend_character_on(
            repos.instruments.dividend_characters(txn.instrument_id), on
        )
        if declared is None:
            return (
                f"its dividend entitled {on.isoformat()} ({source}) does not say whether "
                "it is qualified, and no share qualified is declared"
            )
        share = declared.qualified_share
    return _dividend_parts(on, per_share, share, source)


def _dividend_parts(
    on: date, per_share: Decimal, qualified_share: Decimal, source: str
) -> list[Distribution]:
    with money_context():
        qualified = per_share * qualified_share
        ordinary = per_share - qualified
    parts = [
        Distribution(on, TaxKind.QUALIFIED_DIVIDEND, qualified, source),
        Distribution(on, TaxKind.ORDINARY_DIVIDEND, ordinary, source),
    ]
    return [p for p in parts if p.per_share != 0] or parts[1:]


# ── a .bmk's year ────────────────────────────────────────────────────────────


def _fafnir_sid(provider_ref: str | None) -> int | None:
    ref = provider_ref or ""
    if not ref.startswith("security_id="):
        return None
    return int(ref.removeprefix("security_id=").split(";")[0])


def _index_year(
    repos: Repositories,
    index: IndexRepositories,
    instrument: Instrument,
    after: date,
    through: date,
    staleness_tolerance_days: int,
) -> TrailingYield | str:
    """*instrument*'s year from a `.bmk`'s stored dividends, or why it cannot give one."""
    inputs: IndexInputs = inputs_of(index)
    name = inputs.meta.index_name
    sid = _fafnir_sid(instrument.provider_ref)
    matched = [
        s for s in inputs.securities.values() if sid is not None and s.fafnir_sid == sid
    ] or index.resolve(instrument.symbol.strip().upper(), through)
    if len(matched) != 1:
        return f"{name} holds no single security for it"
    security = matched[0]
    closes = {d: c for (s, d), c in inputs.closes.items() if s == security.security_id}
    if not closes or min(closes) > after:
        return f"{name}'s closes for it do not reach back to {after.isoformat()}"
    last = max((d for d in closes if d <= through), default=None)
    if last is None or (through - last).days > staleness_tolerance_days:
        return f"{name} has no close for it within {staleness_tolerance_days} days of " + (
            through.isoformat()
        )
    split = next(
        (
            s
            for s in inputs.splits
            if s.security_id == security.security_id and after < s.ex_date <= through
        ),
        None,
    )
    if split is not None:
        return f"it split inside the year ({split.ex_date.isoformat()}, in {name})"
    paid: list[Distribution] = []
    characters = repos.instruments.dividend_characters(instrument.instrument_id)
    for d in sorted(inputs.dividends, key=lambda d: (d.ex_date, d.dividend_id)):
        if d.security_id != security.security_id or not after < d.ex_date <= through:
            continue
        declared = dividend_character_on(characters, d.ex_date)
        if declared is None:
            return (
                f"its dividend entitled {d.ex_date.isoformat()} in {name} has no declared "
                "share qualified"
            )
        paid.extend(
            _dividend_parts(
                d.ex_date,
                d.amount,
                declared.qualified_share,
                f"{name} dividend {d.dividend_id}",
            )
        )
    return TrailingYield(
        instrument=instrument,
        after=after,
        through=through,
        price=closes[last],
        distributions=tuple(paid),
        source=name,
    )


# ── the whole ────────────────────────────────────────────────────────────────


def trailing_yields(
    repos: Repositories,
    instruments: Sequence[Instrument],
    prices: Mapping[int, Decimal],
    *,
    as_of: date,
    index: IndexRepositories | None,
    staleness_tolerance_days: int,
) -> dict[int, TrailingYield]:
    """Each of *instruments*' trailing year, from the ledger, else from *index*.

    *prices* are each instrument's value per share on *as_of*, as the
    proposal values it.

    Raises:
        ValidationError: an instrument with no trailing year, each named with
            why, in one refusal.
    """
    after = one_year_before(as_of)
    bonds = [i for i in instruments if i.instrument_type is InstrumentType.BOND]
    if bonds:
        raise _refuse(
            f"{', '.join(sorted(i.symbol for i in bonds))} is a bond held directly, whose "
            "interest accrues by its coupon; asset location does not model it yet",
            remedy="Hold it out (--hold), or rebalance without --location-years.",
            symbols=sorted(i.symbol for i in bonds),
        )
    found, why = _ledger_year(repos, instruments, prices, after, as_of)
    for instrument in instruments:
        if instrument.instrument_id in found or index is None:
            continue
        from_index = _index_year(
            repos, index, instrument, after, as_of, staleness_tolerance_days
        )
        if isinstance(from_index, TrailingYield):
            found[instrument.instrument_id] = from_index
            why.pop(instrument.instrument_id, None)
        else:
            why[instrument.instrument_id] = f"{why[instrument.instrument_id]}; {from_index}"
    missing = sorted(
        (i.symbol, why[i.instrument_id]) for i in instruments if i.instrument_id not in found
    )
    if missing:
        raise _refuse(
            f"no trailing year of distributions is known for "
            f"{', '.join(s for s, _ in missing)}: "
            + "; ".join(f"{s}: {reason}" for s, reason in missing),
            remedy=(
                "A yield is never assumed. Give a .bmk that holds its dividends over the "
                "year (--distributions FILE.bmk, or the target), declare what is "
                "undeclared, or hold it out (--hold)."
            ),
            missing=[s for s, _ in missing],
        )
    return found


def drag_rates(
    repos: Repositories,
    accounts: Sequence[Account],
    yields: Mapping[int, TrailingYield],
    *,
    as_of: date,
) -> dict[tuple[int, int], AccountDrag]:
    """(account id, instrument id) to its drag, for each taxable account.

    A sheltered account has none. A declared federal or state exemption
    applies to dividends and interest, as the after-tax return applies it.

    Raises:
        ValidationError: a taxable account with no rate schedule in force.
    """
    engine = TaxEngine()
    found: dict[tuple[int, int], AccountDrag] = {}
    for account in accounts:
        if not account.is_taxable:
            continue
        schedule = engine.rate_in_force(
            repos.accounts.rate_schedules(account.account_id), as_of, account_name=account.name
        )
        for instrument_id, trailing in sorted(yields.items()):
            character = character_on(repos.instruments.tax_characters(instrument_id), as_of)
            parts: list[tuple[TaxKind, Decimal, Decimal]] = []
            with money_context():
                for kind, part in trailing.by_kind().items():
                    rate = rate_of(kind, schedule, character if kind in _EXEMPTED else None)
                    parts.append((kind, part, rate))
                per_year = sum((part * rate for _, part, rate in parts), ZERO)
            found[(account.account_id, instrument_id)] = AccountDrag(
                account=account.name,
                symbol=trailing.instrument.symbol,
                per_year=per_year,
                parts=tuple(parts),
            )
    return found
