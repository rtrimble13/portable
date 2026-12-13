"""Valuation snapshots: building them, and checking the stored ones still hold.

A snapshot is derived from two things: the ledger, as it stood at the end of
its date, and the prices it consumed, which it records in
``valuation_snapshot_price`` (``PORT-GIPS-J03``). Replay can reproduce the
first and not the second -- prices are not in the ledger -- so a snapshot
cannot be checked the way a lot is, by rebuilding and comparing. It is checked
by re-deriving it from the ledger *holding its recorded prices fixed*, which
is ADR 0010's "replay determinism is asserted holding the price set fixed",
applied to the stored rows themselves (ADR 0024).

`pt value` builds with :func:`value_range`; `pt validate` checks with
:func:`verify`. Both go through :func:`build`, so the check cannot drift from
what it checks.
"""

from __future__ import annotations

import enum
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from portable_core.decimals import from_text, money_context, quantize_money
from portable_core.domain.enums import TransactionType, ValuationBasis
from portable_core.domain.models import (
    Account,
    Instrument,
    Price,
    SnapshotPrice,
    Transaction,
    ValuationSnapshot,
)
from portable_core.errors import DataUnavailableError
from portable_core.persistence.repositories import RemovedSnapshots, Repositories
from portable_core.services.replay import effective_ledger, over_dates
from portable_core.services.valuation import (
    NO_MARKET_PRICE,
    Holding,
    ValuationEngine,
    is_accruing,
    receivable,
)

__all__ = [
    "Accrual",
    "AccrualKind",
    "AccruedIncome",
    "PriceLookup",
    "SnapshotProblem",
    "Unaccrued",
    "accrued_income",
    "build",
    "coupons_by_account",
    "declared_by_account",
    "held",
    "problems_between",
    "rederived_differently",
    "removal_notices",
    "store",
    "value_range",
    "verify",
]

ZERO = Decimal("0.00")

#: The price a snapshot uses for an instrument on a date, or None.
PriceLookup = Callable[[int, date], Price | None]

_REVALUE = "value it again with `pt value --date {on}`, or a range that covers it"

#: A recorded price was within tolerance when it was recorded. Re-checking it
#: against today's setting would report a changed configuration as a changed
#: snapshot, so verification accepts whatever was recorded.
_ANY_STALENESS = 36_500


class AccrualKind(enum.StrEnum):
    """Which term of a snapshot's accrued income a part is counted in."""

    #: A bond's interest since its last coupon, and a coupon entitled and not
    #: yet paid (ADR 0041 §3). Required (``PORT-GIPS-A06``).
    INTEREST = "accrued_interest"
    #: Any other distribution entitled on its ex-date and not yet paid
    #: (ADR 0040 §13.2). Recommended, and adopted.
    DIVIDEND = "accrued_dividend"


@dataclass(frozen=True, slots=True)
class Accrual:
    """One part of an account's accrued income on a date."""

    instrument_id: int | None
    kind: AccrualKind
    amount: Decimal


@dataclass(frozen=True, slots=True)
class Unaccrued:
    """A bond whose accrued interest cannot be stated on a date, and why."""

    instrument: Instrument
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class AccruedIncome:
    """An account's accrued income on a date, part by part."""

    parts: tuple[Accrual, ...]
    #: Bonds whose interest cannot be accrued on the date, or whose last
    #: coupon is not in the ledger. Either leaves the value unknown, as a
    #: missing price does.
    unavailable: tuple[Unaccrued, ...]

    def total(self, kind: AccrualKind) -> Decimal:
        with money_context():
            return quantize_money(sum((p.amount for p in self.parts if p.kind is kind), ZERO))


def accrued_income(
    held_now: Sequence[Holding],
    on: date,
    *,
    engine: ValuationEngine,
    declared: Sequence[Transaction] = (),
    coupons: Mapping[int, frozenset[date]] | None = None,
) -> AccruedIncome:
    """Every part of an account's accrued income at the end of *on*.

    The one statement of what a snapshot accrues: :func:`build` sums it into
    the snapshot's two terms, and `pt holdings` shows it part by part, so the
    two cannot disagree (``PORT-GIPS-A06``). *held_now* are the account's
    holdings that day; *declared* and *coupons* are as :func:`build` takes
    them.
    """
    parts: list[Accrual] = []
    unavailable: list[Unaccrued] = []
    for holding in held_now:
        if holding.instrument.bond is None:
            continue
        # ADR 0041 §3: accrued to the valuation date, and every coupon the
        # account was owed is in the ledger.
        try:
            amount = engine.accrued_interest(holding, on)
            engine.require_coupons_recorded(
                holding,
                on,
                (coupons or {}).get(holding.instrument.instrument_id, frozenset()),
            )
        except DataUnavailableError as gap:
            unavailable.append(Unaccrued(holding.instrument, gap.code, gap.message))
            continue
        parts.append(Accrual(holding.instrument.instrument_id, AccrualKind.INTEREST, amount))
    # A coupon entitled and not yet paid is accrued interest; any other
    # distribution, accrued dividends (ADR 0040 §13.2, ADR 0041 §3).
    for txn in declared:
        if not is_accruing(txn, on):
            continue
        kind = (
            AccrualKind.INTEREST
            if txn.txn_type is TransactionType.COUPON
            else AccrualKind.DIVIDEND
        )
        parts.append(Accrual(txn.instrument_id, kind, receivable(txn)))
    return AccruedIncome(parts=tuple(parts), unavailable=tuple(unavailable))


def build(
    repos: Repositories,
    account: Account,
    on: date,
    *,
    beginning: Decimal,
    transactions: list[Transaction],
    price_for: PriceLookup,
    staleness_tolerance_days: int,
    declared: Sequence[Transaction] = (),
    coupons: Mapping[int, frozenset[date]] | None = None,
) -> ValuationSnapshot:
    """Price an account's holdings and assemble its snapshot for one date.

    Reads positions and cash from derived state, so it must run where derived
    state is the state at the end of *on* -- inside :func:`over_dates`
    (ADR 0021). *transactions* are the account's effective ledger rows dated
    *on*: the rows, reversals netted out, that the positions and cash were
    derived from. A flow taken from any other set is a flow the market value
    does not reflect.
    *declared* are the account's distributions entitled before they are paid
    (:func:`declared_by_account`), from the ledger as it now stands, because
    each is dated after the snapshots that accrue it (ADR 0040 §13.2).
    *coupons* are the coupon dates the account's ledger records, by
    instrument (:func:`coupons_by_account`), for the check that none it was
    owed is missing (ADR 0041 §3).

    Instruments that cannot be priced are collected rather than raised on, so
    that one missing price does not hide the rest of the report -- but the
    snapshot is marked incomplete, and an incomplete snapshot must not be used
    for a return.
    """
    engine = ValuationEngine(staleness_tolerance_days=staleness_tolerance_days)
    priced: list[SnapshotPrice] = []
    held_now = _holdings(repos, account.account_id)
    income = accrued_income(held_now, on, engine=engine, declared=declared, coupons=coupons)
    # Interest that cannot be accrued leaves the snapshot incomplete, as a
    # missing price does.
    missing = [gap.instrument.symbol for gap in income.unavailable]
    for holding in held_now:
        if not holding.instrument.has_market_price:
            # ADR 0028: nothing quotes it, so no price is looked for.
            priced.append(engine.without_market_price(holding, on))
            continue
        try:
            priced.append(
                engine.price_holding(
                    holding, price_for(holding.instrument.instrument_id, on), on
                )
            )
        except DataUnavailableError:
            missing.append(holding.instrument.symbol)

    cash, margin = repos.valuations.cash(account.account_id, currency=account.currency)
    return engine.build_snapshot(
        account,
        on,
        priced=priced,
        cash_balance=cash,
        margin_loan=margin,
        beginning_market_value=beginning,
        transactions=transactions,
        accrued_interest=income.total(AccrualKind.INTEREST),
        accrued_dividends=income.total(AccrualKind.DIVIDEND),
        policy=repos.policies.in_force(on),
        incomplete_symbols=tuple(missing),
    )


def value_range(
    repos: Repositories,
    accounts: Sequence[Account],
    first: date,
    last: date,
    *,
    staleness_tolerance_days: int,
) -> tuple[list[ValuationSnapshot], list[str]]:
    """Every account's snapshot for every day from *first* to *last*, from the cache.

    Account-major, oldest first. Positions and cash on each day are the state
    at the end of that day, not today's state at that day's prices
    (ADR 0021). Beginning market value chains from one day's snapshot to the
    next in memory; only the day before *first* comes from a stored snapshot,
    read before the walk rewinds derived state.
    """
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    rows_on = _rows_on(repos, set(days))
    declared = declared_by_account(repos)
    coupons = coupons_by_account(repos)

    beginning: dict[int, Decimal] = {}
    for target in accounts:
        previous = repos.valuations.snapshot(target.account_id, first - timedelta(days=1))
        beginning[target.account_id] = (
            from_text(str(previous["ending_market_value"])) if previous is not None else ZERO
        )

    def visit(on: date) -> list[ValuationSnapshot]:
        built: list[ValuationSnapshot] = []
        for target in accounts:
            snapshot = build(
                repos,
                target,
                on,
                beginning=beginning[target.account_id],
                transactions=rows_on.get((target.account_id, on), []),
                price_for=repos.prices.newest_on_or_before,
                staleness_tolerance_days=staleness_tolerance_days,
                declared=declared.get(target.account_id, ()),
                coupons=coupons.get(target.account_id, {}),
            )
            beginning[target.account_id] = snapshot.ending_market_value
            built.append(snapshot)
        return built

    walked = over_dates(repos, days, visit)
    by_account = [[day[index] for day in walked.results] for index in range(len(accounts))]
    return [snapshot for series in by_account for snapshot in series], list(walked.warnings)


def verify(repos: Repositories) -> list[str]:
    """Every stored snapshot that no longer holds, one sentence each.

    Two checks (ADR 0024):

    * **Re-derived from the ledger as it now stands**, with the prices the
      snapshot recorded, it must come out the same, field for field, price for
      price and flow for flow. Its beginning value is the stored ending value
      of the day before when there is one, and what it recorded when there is
      not. A snapshot that does not come out the same describes a book the
      ledger, or the day before, no longer contains.
    * **Each recorded price must still be what its price row says.** One that
      is not -- a reloaded price, an estimate since made final -- is the case
      ``PORT-GIPS-A09`` exists for: the snapshot used a figure that has since
      changed, and has to be valued again so the change can be reported.
    """
    return [problem.text for problem in _problems(repos, None)]


@dataclass(frozen=True, slots=True)
class SnapshotProblem:
    """One stored snapshot that no longer holds, and the sentence that says so."""

    account_id: int
    on: date
    text: str


def problems_between(
    repos: Repositories, account_ids: set[int], first: date, last: date
) -> list[SnapshotProblem]:
    """:func:`verify`, for the snapshots of *account_ids* from *first* to *last*.

    What a return checks before it uses them (ADR 0040 §2): the same two
    checks, on the days it reads and no others. Each problem carries its
    account and day, so a walk checked once can give every window inside it
    exactly the problems a check of that window alone would, in the same
    order (ADR 0045 §1). That holds because each snapshot is derived again on
    its own, whichever others are chosen.
    """
    return _problems(
        repos, lambda account_id, on: account_id in account_ids and first <= on <= last
    )


def _problems(
    repos: Repositories, wanted: Callable[[int, date], bool] | None
) -> list[SnapshotProblem]:
    names = {account.account_id: account.name for account in repos.accounts.all()}
    problems = [
        SnapshotProblem(
            account_id,
            on,
            f"{names.get(account_id)} {on.isoformat()}: recorded {symbol} at {recorded}, "
            f"and its price row now says {current} -- {_REVALUE.format(on=on.isoformat())}",
        )
        for account_id, on, symbol, recorded, current in repos.valuations.superseded_prices()
        if wanted is None or wanted(account_id, on)
    ]

    for (account_id, on), differing in _differing(repos, wanted):
        if differing:
            problems.append(
                SnapshotProblem(
                    account_id,
                    on,
                    f"{names.get(account_id)} {on.isoformat()}: re-derived from "
                    f"the ledger with the prices it recorded, its {', '.join(differing)} "
                    f"{'differs' if len(differing) == 1 else 'differ'} from what is stored "
                    f"-- {_REVALUE.format(on=on.isoformat())}",
                )
            )
    return problems


@dataclass(slots=True)
class _Checked:
    """What re-deriving each stored snapshot found, while the file stands unchanged."""

    #: :meth:`Repositories.state_token` when this was last true.
    token: tuple[int, int]
    #: Per (account, day), the fields that re-derived differently; empty when none did.
    differing: dict[tuple[int, date], tuple[str, ...]]


#: Per open bundle, so one command checks each snapshot once however many
#: walks read it: `pert summary` walks the same days four times. Weak, so a
#: closed portfolio takes its memo with it.
_CHECKED: weakref.WeakKeyDictionary[Repositories, _Checked] = weakref.WeakKeyDictionary()


def _differing(
    repos: Repositories, wanted: Callable[[int, date], bool] | None
) -> list[tuple[tuple[int, date], tuple[str, ...]]]:
    """Each wanted stored snapshot, in :func:`_rederive`'s order, and the fields it moves.

    A snapshot is derived again on its own, whichever others are chosen
    (ADR 0045 §1), so its answer can be kept and reused for as long as the
    file is unchanged, and only the snapshots not yet checked are derived.
    The memo is keyed by :meth:`Repositories.state_token`, so any write
    between two checks -- on this connection or another -- discards it.
    """
    checked = _CHECKED.get(repos)
    if checked is None or checked.token != repos.state_token():
        checked = _Checked(repos.state_token(), {})
    stored = repos.valuations.stored_snapshots()
    # stored_snapshots() is in date then account order, which is the order
    # _rederive returns any subset of them in.
    chosen = [
        (account_id, on)
        for _, account_id, on in stored
        if wanted is None or wanted(account_id, on)
    ]
    missing = {key for key in chosen if key not in checked.differing}
    if missing:
        for item in _rederive(repos, lambda account_id, on: (account_id, on) in missing):
            again = repos.valuations.record_of(item.again)
            checked.differing[(item.account_id, item.on)] = tuple(
                field for field in item.kept if item.kept[field] != again[field]
            )
        # _rederive writes only inside a scratch savepoint (ADR 0021), always
        # rolled back, so the file is still the one the memo describes.
        checked.token = repos.state_token()
    _CHECKED[repos] = checked
    return [(key, checked.differing[key]) for key in chosen]


def store(repos: Repositories, built: Sequence[ValuationSnapshot]) -> list[str]:
    """Save what :func:`value_range` built, and re-chain the stored day after it.

    A snapshot's beginning value is the ending value of the stored day before
    it. Valuing a range can supply that day for a snapshot already stored on
    the day after the range -- valued alone earlier, when it had no day before
    and began from zero. That snapshot is derived again with the prices it
    recorded and saved, so its beginning value follows the new chain; nothing
    else in it can change, because nothing else read the day before (ADR 0024).

    Returns one sentence per snapshot re-chained, for the command to report.
    """
    for snapshot in built:
        repos.valuations.save_snapshot(snapshot)
    after: set[tuple[int, date]] = set()
    for snapshot in built:
        after.add((snapshot.account_id, snapshot.snapshot_date + timedelta(days=1)))
    after -= {(snapshot.account_id, snapshot.snapshot_date) for snapshot in built}
    if not after:
        return []

    names = {account.account_id: account.name for account in repos.accounts.all()}
    notices: list[str] = []
    for again in _differently(repos, lambda account_id, on: (account_id, on) in after):
        repos.valuations.save_snapshot(again)
        notices.append(
            f"updated the stored {names.get(again.account_id)} snapshot of "
            f"{again.snapshot_date.isoformat()}: its beginning value follows the day "
            "valued before it"
        )
    return notices


def rederived_differently(
    repos: Repositories, since: date, until: date | None = None
) -> list[ValuationSnapshot]:
    """Stored snapshots dated from *since* up to *until* that re-derive differently.

    Each comes back as re-derived: the ledger as it now stands, the prices it
    recorded, and the policy now in force on its date. Saving them restates
    them without discarding a single recorded price (ADR 0025), which is what
    a change of return policy needs -- it moves flags, not values.
    """
    return _differently(
        repos, lambda _account_id, on: since <= on and (until is None or on < until)
    )


def _differently(
    repos: Repositories, wanted: Callable[[int, date], bool]
) -> list[ValuationSnapshot]:
    return [
        item.again
        for item in _rederive(repos, wanted)
        if repos.valuations.record_of(item.again) != item.kept
    ]


@dataclass(frozen=True, slots=True)
class _Rederived:
    account_id: int
    on: date
    #: The stored snapshot, in :meth:`ValuationRepository.record` form.
    kept: dict[str, Any]
    #: The same snapshot, derived again with its recorded prices held fixed.
    again: ValuationSnapshot


def _rederive(
    repos: Repositories, wanted: Callable[[int, date], bool] | None = None
) -> list[_Rederived]:
    """Derive stored snapshots again, holding their recorded prices fixed. ADR 0024.

    Each is derived from the ledger as it stands at the end of its date (the
    ADR 0021 walk), with exactly the prices it recorded. Its beginning value is
    the stored ending value of the day before when there is one, and what it
    recorded when there is not. *wanted* picks by account and date; every
    stored snapshot still supplies the ending values the chosen ones begin from.
    """
    stored = repos.valuations.stored_snapshots()
    chosen = [entry for entry in stored if wanted is None or wanted(entry[1], entry[2])]
    if not chosen:
        return []

    # Read before the walk: inside it, derived state is rewound, and these
    # are what is being derived again, not inputs to the derivation.
    kept = {snapshot_id: repos.valuations.record(snapshot_id) for snapshot_id, _, _ in stored}
    recorded = {
        snapshot_id: repos.valuations.recorded_prices(snapshot_id)
        for snapshot_id, _, _ in chosen
    }
    ending = {
        (account_id, on): kept[snapshot_id]["ending_market_value"]
        for snapshot_id, account_id, on in stored
    }
    by_date: dict[date, list[tuple[int, int]]] = {}
    for snapshot_id, account_id, on in chosen:
        by_date.setdefault(on, []).append((snapshot_id, account_id))
    days = sorted(by_date)
    accounts = {account.account_id: account for account in repos.accounts.all()}
    rows_on = _rows_on(repos, set(days))
    declared = declared_by_account(repos)
    coupons = coupons_by_account(repos)

    def visit(on: date) -> list[_Rederived]:
        again: list[_Rederived] = []
        for snapshot_id, account_id in by_date[on]:
            beginning = ending.get(
                (account_id, on - timedelta(days=1)),
                kept[snapshot_id]["beginning_market_value"],
            )
            snapshot = build(
                repos,
                accounts[account_id],
                on,
                beginning=from_text(beginning),
                transactions=rows_on.get((account_id, on), []),
                price_for=_recorded(recorded[snapshot_id]),
                staleness_tolerance_days=_ANY_STALENESS,
                declared=declared.get(account_id, ()),
                coupons=coupons.get(account_id, {}),
            )
            again.append(_Rederived(account_id, on, kept[snapshot_id], snapshot))
        return again

    return [item for day in over_dates(repos, days, visit).results for item in day]


def removal_notices(removed: Iterable[RemovedSnapshots], *, dry_run: bool) -> list[str]:
    """One sentence per account whose valuation snapshots a ledger write removed.

    A removed snapshot is valuation history the user had and no longer has, so
    it is never removed in silence (ADR 0024). A dry run that rehearses its
    writes in a rolled-back transaction (`pt import batch`) removed nothing, and
    says what it would have removed.
    """
    merged: dict[str, tuple[date, date, int]] = {}
    for entry in removed:
        if entry.account in merged:
            first, last, count = merged[entry.account]
            merged[entry.account] = (
                min(first, entry.first),
                max(last, entry.last),
                count + entry.count,
            )
        else:
            merged[entry.account] = (entry.first, entry.last, entry.count)

    verb = "would remove" if dry_run else "removed"
    notices: list[str] = []
    for account, (first, last, count) in sorted(merged.items()):
        span = first.isoformat() if first == last else f"{first.isoformat()} to {last}"
        noun = "snapshot" if count == 1 else "snapshots"
        notices.append(
            f"{verb} {count} valuation {noun} of {account} ({span}): this entry changes "
            f"them. Value them again with `pt value --from {first.isoformat()} "
            f'--to {last.isoformat()} -a "{account}"`.'
        )
    return notices


def _recorded(entries: Iterable[SnapshotPrice]) -> PriceLookup:
    """Offer a snapshot exactly the prices it recorded, and nothing else.

    A zero recorded for a holding nothing quotes (ADR 0028) is not a price:
    offered back as one, it would value a holding that has since become
    quoted at zero and call the snapshot complete.
    """
    by_instrument = {
        entry.instrument_id: entry for entry in entries if entry.source != NO_MARKET_PRICE
    }

    def lookup(instrument_id: int, on: date) -> Price | None:
        entry = by_instrument.get(instrument_id)
        if entry is None:
            return None
        return Price(
            instrument_id=instrument_id,
            price_date=on - timedelta(days=entry.staleness_days),
            price=entry.price,
            source=entry.source,
            as_of=entry.as_of,
            valuation_level=entry.valuation_level,
            valuation_basis=ValuationBasis.EXCHANGE_CLOSE,
            is_estimate=entry.is_estimate,
            price_id=entry.price_id,
        )

    return lookup


def held(repos: Repositories, account_id: int) -> list[Holding]:
    """The holdings a snapshot of *account_id* prices, in derived state as it stands.

    Inside :func:`~portable_core.services.replay.over_dates`, the state of the
    day being visited. An estimate reads exactly what valuation read, so a
    carried holding is one valuation could not price, never one it did not
    see (ADR 0044 §1).
    """
    return _holdings(repos, account_id)


def _holdings(repos: Repositories, account_id: int) -> list[Holding]:
    """Open legs in an account, as holdings to be priced.

    Takes no date on purpose. It reads derived state as it currently stands,
    and the caller is what makes that the right date: it runs inside
    :func:`over_dates`, which rewinds derived state to the date being valued
    when anything later is in the ledger (ADR 0021).
    """
    holdings: list[Holding] = []
    for position in repos.positions.all(account_id=account_id, open_only=True):
        for leg in position.legs:
            if leg.quantity == 0:
                continue
            instrument = repos.instruments.get(leg.instrument_id)
            if instrument is None:
                continue
            # ADR 0038: a short leg is held negatively, so it is valued so.
            holdings.append(
                Holding(
                    instrument,
                    leg.signed_quantity,
                    held_since=_arrived(repos, account_id, instrument.instrument_id)
                    if instrument.bond is not None
                    else None,
                )
            )
    return holdings


def declared_by_account(repos: Repositories) -> dict[int, list[Transaction]]:
    """Each account's distributions entitled before they are paid. ADR 0040 §13.2.

    From the effective ledger, so a reversed dividend accrues nothing. Read
    whole, not as of a date: a distribution is dated its pay-date, and the
    snapshots between its ex-date and that date are the ones that accrue it.
    """
    declared: dict[int, list[Transaction]] = {}
    for txn in effective_ledger(repos.transactions.in_ledger_order()):
        if txn.accrues_from is not None:
            declared.setdefault(txn.account_id, []).append(txn)
    return declared


def coupons_by_account(repos: Repositories) -> dict[int, dict[int, frozenset[date]]]:
    """Each account's recorded coupon dates, by instrument. ADR 0041 §3.

    A coupon's date is the scheduled date it pays, held in ``ex_date``; a row
    without one is dated by its pay-date. From the effective ledger, so a
    reversed coupon is not recorded.
    """
    found: dict[int, dict[int, set[date]]] = {}
    for txn in effective_ledger(repos.transactions.in_ledger_order()):
        if txn.txn_type is not TransactionType.COUPON or txn.instrument_id is None:
            continue
        on = txn.ex_date or txn.trade_date
        found.setdefault(txn.account_id, {}).setdefault(txn.instrument_id, set()).add(on)
    return {
        account_id: {instrument_id: frozenset(days) for instrument_id, days in by.items()}
        for account_id, by in found.items()
    }


def _arrived(repos: Repositories, account_id: int, instrument_id: int) -> date | None:
    """When the account's earliest open lot of a bond arrived: its opening row's date."""
    dates = []
    for lot in repos.lots.open_lots(account_id, instrument_id):
        opened = repos.transactions.get(lot.open_txn_id)
        dates.append(opened.trade_date if opened is not None else lot.open_date)
    return min(dates) if dates else None


def _rows_on(repos: Repositories, days: set[date]) -> dict[tuple[int, date], list[Transaction]]:
    """Effective ledger rows on *days*, filed under every account they touch.

    A transfer is one row with two sides, and the receiving account's snapshot
    needs its inflow (ADR 0007).
    """
    rows: dict[tuple[int, date], list[Transaction]] = {}
    for txn in effective_ledger(repos.transactions.in_ledger_order()):
        if txn.trade_date not in days:
            continue
        sides = [txn.account_id]
        if txn.txn_type is TransactionType.TRANSFER and txn.counter_account_id is not None:
            sides.append(txn.counter_account_id)
        for side in sides:
            rows.setdefault((side, txn.trade_date), []).append(txn)
    return rows
