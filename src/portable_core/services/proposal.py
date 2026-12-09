"""Trades that move a `.port` to a target, replayed in `Decimal`: `po propose`.

Issue #15, ADR 0061 §5-§6. The target is a custom `.bmk`'s membership on
``--as-of`` (:func:`optimization_inputs.book_from_index`), each of its
securities matched to an instrument of the `.port` by fafnir id, then by
symbol.

**Each account moves to the target on its own.** An account's value, less
what ``--hold`` keeps as it is, less ``--cash-weight`` of it, is spread over
the target's weights. Cash is never pooled across accounts and nothing needs
a transfer (#36). An account that does not hold fractional shares trades
whole ones; the residual, what rounding leaves between the target and what
the trades reach, is reported, not refused. Buys never spend more than the
cash the account has once its own sales settle: where rounding or a
receivable leaves too little, the buys are scaled down and the account is
marked so.

**Sales name their lots** (ADR 0036): chosen by the rule ``--relief`` names
or, failing that, the account's own, and designated by lineage as
``pt sell --lots`` takes them. Specific identification has no rule to choose
by, so an account whose default it is is refused a sale unless ``--relief``
names one. Average cost relieves no lot in particular and designates none.

**The proposal estimates, then replays** (ADR 0061 §6). Before the replay,
each account's cash after the trades and each asset's weight are computed
here, in `Decimal`, from the quantities and the prices: that is the
proposal's own estimate. Then every trade is planned and committed through
:class:`TradingService` in a transaction that is always rolled back
(ADR 0026): the real ledger, the engines `pt` uses, nothing kept. The replay
gives the realized gains, each lot's holding period, the tax, the wash sales,
the cash and the weights, and those are what the proposal reports. Where the
replay's cash differs from the estimate by a cent, or a weight by more than
the tolerance, the proposal is refused with the difference
(``PT-E-PROPOSAL-DISAGREES``): one of the two is wrong, and neither is shown.

**What is not modelled** is stated: no commission or fee; trades at the
``--as-of`` price each instrument is valued at; nothing a `.port` cannot
trade here -- a bond, an option, a short or multi-leg position, an
instrument with no market price -- unless ``--hold`` keeps it as it is.

`po` never writes the ledger. The rollback here is unconditional, and a
proposal is a file someone acts on at the broker; the trades are recorded
when their fills are imported (issue #15).
"""

from __future__ import annotations

import decimal
import enum
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Final

from portable_core.decimals import (
    QUANTITY_PLACES,
    ZERO,
    money_context,
    quantize_money,
)
from portable_core.domain.book import CASH, Book, BookSource
from portable_core.domain.enums import (
    AccountStatus,
    CashTreatment,
    HoldingPeriod,
    InstrumentType,
    ReliefMethod,
    TransactionType,
)
from portable_core.domain.models import Account, Instrument, Price
from portable_core.errors import (
    DataUnavailableError,
    ReconciliationBreakError,
    ValidationError,
)
from portable_core.errors.kinds import E_OPT_INPUT, E_PROPOSAL_DISAGREES
from portable_core.optimize.program import Solved
from portable_core.persistence.connection import write_or_rehearse
from portable_core.persistence.repositories import Repositories
from portable_core.services.holdings import HoldingLine, LineKind, holdings_on
from portable_core.services.lots import LotEngine, format_keyed_selection, lots_of_side
from portable_core.services.trading import TradeIntent, TradingService
from portable_core.services.valuation import Holding, ValuationEngine

__all__ = [
    "DEFAULT_LONG_TERM_WINDOW",
    "DEFAULT_TOLERANCE",
    "AccountProposal",
    "Disagreement",
    "Estimate",
    "Exclusion",
    "ExclusionReason",
    "Plan",
    "Proposal",
    "Realized",
    "Replayed",
    "Request",
    "TargetLine",
    "TaxAware",
    "TaxModelReport",
    "Trade",
    "WashNotice",
    "WeightLine",
    "account_proposal",
    "asset_of",
    "asset_values",
    "cap",
    "check",
    "distance",
    "estimate",
    "gross",
    "make_plan",
    "named_accounts",
    "propose",
    "replay",
    "require_current",
    "tidy",
]

#: The owner's choice for #15: a basis point of weight.
DEFAULT_TOLERANCE: Final = Decimal("0.0001")

#: The owner's choice for #16: a gain lot that turns long-term within this
#: many days is not sold by a tax-aware proposal.
DEFAULT_LONG_TERM_WINDOW: Final = 30

#: A tax-aware proposal's tax may differ from the model's by a cent for each
#: lot it sells: the model's tax is the lot's own, the replay splits a sale's
#: proceeds across its lots and rounds each lot's tax to the cent.
TAX_CENT: Final = Decimal("0.01")

#: What a proposal trades: a share or a unit priced by the share.
_TRADEABLE: Final = frozenset(
    {
        InstrumentType.EQUITY,
        InstrumentType.ETF,
        InstrumentType.MUTUAL_FUND,
        InstrumentType.ADR,
        InstrumentType.MONEY_MARKET,
    }
)
_WHOLE: Final = Decimal(1)


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


# ── what is asked ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TaxAware:
    """What ``--tax-aware`` asks of the solve (issue #16, the owner's choices)."""

    #: λ: the tax, in dollars, worth paying to move one dollar to the target.
    #: Required: there is no default.
    tax_per_dollar_moved: Decimal
    #: A gain lot that turns long-term within this many days is not sold.
    long_term_window: int = DEFAULT_LONG_TERM_WINDOW
    #: A penalty per dollar traded, in basis points, in the solve only.
    cost_bps: Decimal = ZERO
    #: Issue #36: each account's buy or sale of a symbol, all its lots
    #: together, is nothing or at least this many dollars. None for none.
    min_trade: Decimal | None = None
    #: Issue #36: a holding the trades touch ends at nothing or at least this.
    min_position: Decimal | None = None
    #: Issue #36: the most instruments each account may end holding, cash not
    #: counted.
    max_holdings: int | None = None

    @property
    def limited(self) -> bool:
        """Whether any of the integer limits is asked for."""
        return not (
            self.min_trade is None and self.min_position is None and self.max_holdings is None
        )

    def __post_init__(self) -> None:
        if self.tax_per_dollar_moved <= 0:
            raise _refuse(
                f"--tax-per-dollar-moved must be more than 0, got {self.tax_per_dollar_moved}",
                remedy=(
                    "It is the tax worth paying to move one dollar to the target: 0.05 "
                    "sells a lot only where its tax is under 5 cents a dollar sold."
                ),
            )
        if self.long_term_window < 0:
            raise _refuse(
                f"--long-term-window must not be negative, got {self.long_term_window}",
                remedy="It is a number of days; 0 turns the window off.",
            )
        if self.cost_bps < 0:
            raise _refuse(
                f"--cost-bps must not be negative, got {self.cost_bps}",
                remedy="It is a penalty per dollar traded, in basis points.",
            )
        for flag, dollars in (
            ("--min-trade", self.min_trade),
            ("--min-position", self.min_position),
        ):
            if dollars is not None and dollars <= 0:
                raise _refuse(
                    f"{flag} must be more than 0, got {dollars}",
                    remedy="It is in dollars; leave it out for no minimum.",
                )
        if self.max_holdings is not None and self.max_holdings < 1:
            raise _refuse(
                f"--max-holdings must be at least 1, got {self.max_holdings}",
                remedy="It is the most instruments an account may hold, cash not counted.",
            )


@dataclass(frozen=True, slots=True)
class Request:
    """What the flags ask of a proposal."""

    #: The share of each account left in cash. The target is scaled to the rest.
    cash_weight: Decimal = ZERO
    #: How far a replayed weight may differ from the estimate.
    tolerance: Decimal = DEFAULT_TOLERANCE
    #: The rule sales choose lots by, in every account; None for each account's own.
    relief: ReliefMethod | None = None
    #: Symbols kept as they are, outside the proposal, in every account.
    hold: frozenset[str] = frozenset()
    #: Account names; empty for every open account.
    accounts: tuple[str, ...] = ()
    #: The tax-aware solve's parameters; None for the pro-rata proposal.
    tax_aware: TaxAware | None = None

    def __post_init__(self) -> None:
        if self.tax_aware is not None and self.relief is not None:
            raise _refuse(
                "--relief names the rule sales choose lots by, and --tax-aware chooses "
                "them itself",
                remedy="Drop --relief: a tax-aware proposal designates every lot it sells.",
            )
        if not ZERO <= self.cash_weight < 1:
            raise _refuse(
                f"--cash-weight must be at least 0 and less than 1, got {self.cash_weight}",
                remedy="It is the share of each account left in cash: 0.02 for 2%.",
            )
        if self.tolerance < 0:
            raise _refuse(
                f"--tolerance must not be negative, got {self.tolerance}",
                remedy="It is a weight: 0.0001 for a basis point.",
            )


@dataclass(frozen=True, slots=True)
class TargetLine:
    """A security of the target, its weight, and the `.port` instrument it is."""

    asset: str
    weight: Decimal
    instrument: Instrument
    #: How it was matched: ``fafnir_id`` or ``symbol``.
    matched_by: str


# ── what is proposed ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Trade:
    """One order: an account, a side, a quantity, at the as-of price."""

    account: str
    side: TransactionType
    symbol: str
    quantity: Decimal
    price: Decimal
    price_date: date
    #: Quantity times price, to the cent, as the ledger row would state it.
    gross_amount: Decimal
    #: A sale's rule for choosing lots; None for a buy.
    relief_method: ReliefMethod | None = None
    #: A sale's lots by lineage, ``@key:qty;...`` as `pt sell --lots` takes
    #: them. None for a buy, and for a sale at average cost.
    lots: str | None = None


@dataclass(frozen=True, slots=True)
class Estimate:
    """An account after its trades, computed here before the replay."""

    cash_after: Decimal
    #: Each asset's share of the account, cash included, by asset.
    weights: dict[str, Decimal]


@dataclass(frozen=True, slots=True)
class WeightLine:
    """One asset of an account: its target, the estimate and the replay."""

    asset: str
    target: Decimal
    estimated: Decimal
    replayed: Decimal

    @property
    def residual(self) -> Decimal:
        """Where the trades leave the asset against the target: rounding's share."""
        with money_context():
            return _clean(self.replayed - self.target)

    @property
    def difference(self) -> Decimal:
        """The replay less the estimate: the check's figure."""
        with money_context():
            return _clean(self.replayed - self.estimated)


@dataclass(frozen=True, slots=True)
class Realized:
    """A lot a sale consumes, as the replay records it."""

    account: str
    symbol: str
    lot_key: str
    holding_period_start: date
    quantity: Decimal
    proceeds: Decimal
    cost_basis: Decimal
    gain: Decimal
    holding_period: HoldingPeriod
    days_held: int
    #: The part of a loss a wash sale disallows; None where none is.
    wash_sale_disallowed: Decimal | None
    is_taxable: bool
    #: None in a sheltered account, and where no rate schedule is in force.
    estimated_tax: Decimal | None


@dataclass(frozen=True, slots=True)
class WashNotice:
    """What the replay's wash-sale pairing said about a trade (ADR 0037)."""

    account: str
    symbol: str
    message: str


@dataclass(frozen=True, slots=True)
class AccountProposal:
    """One account's trades, and what the replay says they do."""

    account: Account
    #: The rule this account's sales choose lots by; None when nothing is sold.
    relief_method: ReliefMethod | None
    market_value: Decimal
    #: What ``--hold`` keeps as it is, accrued interest included.
    held_value: Decimal
    #: What is spread over the target: value less held, less the cash weight.
    investable: Decimal
    cash_before: Decimal
    estimated: Estimate
    cash_after: Decimal
    trades: tuple[Trade, ...]
    weights: tuple[WeightLine, ...]
    realized: tuple[Realized, ...]
    #: Buys scaled down to the cash on hand after the account's own sales.
    capped: bool
    held: tuple[str, ...]
    #: Dollars off the target, before and after: half the sum of how far each
    #: asset's value, cash included, is from its target value.
    distance_before: Decimal = ZERO
    distance_after: Decimal = ZERO
    #: The replay's estimated tax on the account's sales; None where sheltered.
    replayed_tax: Decimal | None = None
    #: `--tax-aware` only: the sale path's estimate before the replay, and the
    #: model's own. None otherwise, and the first None where sheltered.
    estimated_tax: Decimal | None = None
    model_tax: Decimal | None = None
    #: `--tax-aware` only: how many lots the model sells from.
    lots_sold: int = 0


class ExclusionReason(enum.StrEnum):
    """Why a tax-aware proposal leaves a lot unsold or an asset unbought."""

    #: A gain lot that turns long-term within ``--long-term-window`` days.
    NEAR_LONG_TERM = "near_long_term"
    #: A loss the ledger's purchases in the last 30 days would wash.
    WASHED_BY_LEDGER = "washed_by_ledger"
    #: A purchase that would wash a loss the ledger realized in the last 30 days.
    WOULD_WASH_LEDGER_LOSS = "would_wash_ledger_loss"
    #: `po rebalance` (issue #36): a holding in a class inside its band, which
    #: is never sold.
    IN_BAND = "in_band"


@dataclass(frozen=True, slots=True)
class Exclusion:
    """A lot the solve may not sell, or an asset it may not buy, and why."""

    reason: ExclusionReason
    symbol: str
    #: None for a buy, which is excluded in every account.
    account: str | None
    lot_key: str | None
    detail: str


@dataclass(frozen=True, slots=True)
class TaxModelReport:
    """How the tax-aware solve chose the trades (issue #16)."""

    solved: Solved
    #: The objective at the solution, in dollars, to two significant figures.
    objective: Decimal
    #: The model's own tax and dollars off target, at the solve's point.
    model_tax: Decimal
    model_distance: Decimal
    #: Loss instruments harvested, so nothing identical bought; and those
    #: whose identical instruments were bought instead, so not harvested.
    harvested: tuple[str, ...]
    deferred: tuple[str, ...]
    excluded_lots: tuple[Exclusion, ...]
    excluded_buys: tuple[Exclusion, ...]
    #: By account id: the model's tax on its trades, and the lots it sells from.
    account_model_tax: dict[int, Decimal]
    lots_sold: dict[int, int]


@dataclass(frozen=True, slots=True)
class HoldingCount:
    """How many instruments an account holds, before and after. Issue #36."""

    account: str
    before: int
    after: int


@dataclass(frozen=True, slots=True)
class SmallHolding:
    """A holding under ``--min-position`` that no trade touched, left as it is."""

    account: str
    symbol: str
    value: Decimal


@dataclass(frozen=True, slots=True)
class Limits:
    """The integer limits asked for, and what the replayed trades hold to. Issue #36.

    Every limit was a constraint of the solve and is checked again in
    `Decimal` on the replay: a trade under ``--min-trade``, a touched holding
    under ``--min-position`` or an account over ``--max-holdings`` there is a
    disagreement, and nothing is shown.
    """

    min_trade: Decimal | None
    min_position: Decimal | None
    max_holdings: int | None
    #: Every account the solve traded, in its order.
    holdings: tuple[HoldingCount, ...]
    #: With ``--min-position``: holdings under it that nothing traded.
    untouched: tuple[SmallHolding, ...]


@dataclass(frozen=True, slots=True)
class Proposal:
    """Every account's trades, replayed, and what the replay found."""

    as_of: date
    target: Book
    targets: tuple[TargetLine, ...]
    request: Request
    accounts: tuple[AccountProposal, ...]
    #: Accounts left out, and why: (name, reason).
    skipped: tuple[tuple[str, str], ...]
    washes: tuple[WashNotice, ...]
    warnings: tuple[str, ...] = ()
    #: How the tax-aware solve chose the trades; None for the pro-rata proposal.
    tax_model: TaxModelReport | None = None
    #: The integer limits and what the trades hold to; None where none is asked.
    limits: Limits | None = None

    @property
    def trades(self) -> tuple[Trade, ...]:
        """In the order the replay applied them: every sale, then every buy.

        The order they are to be entered in. A sale's lots are named as the
        replay found them open, after every sale listed before it.
        """
        sells = tuple(
            t for a in self.accounts for t in a.trades if t.side is TransactionType.SELL
        )
        buys = tuple(
            t for a in self.accounts for t in a.trades if t.side is TransactionType.BUY
        )
        return (*sells, *buys)

    @property
    def realized(self) -> tuple[Realized, ...]:
        return tuple(r for a in self.accounts for r in a.realized)

    @property
    def largest_difference(self) -> Decimal:
        """The largest weight difference between the replay and the estimate."""
        return max((abs(w.difference) for a in self.accounts for w in a.weights), default=ZERO)


# ── the target ───────────────────────────────────────────────────────────────


def _fafnir_sid(instrument: Instrument) -> int | None:
    ref = instrument.provider_ref or ""
    if not ref.startswith("security_id="):
        return None
    return int(ref.removeprefix("security_id=").split(";")[0])


def match_target(repos: Repositories, target: Book, on: date) -> tuple[TargetLine, ...]:
    """Each security of *target* as an instrument of the `.port`: by fafnir id, then symbol."""
    if target.source is not BookSource.INDEX:
        raise _refuse(
            "a proposal's target is a custom .bmk's membership",
            remedy="po --port BOOK.port propose --target MODEL.bmk",
        )
    with money_context():
        if target.total_weight != 1:
            raise _refuse(
                f"{target.name}'s weights on {on.isoformat()} sum to {target.total_weight}",
                remedy="A target is fully invested: its weights sum to exactly 1.",
            )
    by_fafnir: dict[int, list[Instrument]] = {}
    for instrument in repos.instruments.all():
        sid = _fafnir_sid(instrument)
        if sid is not None:
            by_fafnir.setdefault(sid, []).append(instrument)
    lines: list[TargetLine] = []
    unmatched: list[str] = []
    for line in target.lines:
        found = by_fafnir.get(line.fafnir_sid, []) if line.fafnir_sid is not None else []
        if len(found) == 1:
            lines.append(TargetLine(line.label, line.weight, found[0], "fafnir_id"))
            continue
        named = repos.instruments.find(line.label, on=on)
        if named is not None and (
            line.fafnir_sid is None
            or _fafnir_sid(named) is None
            or _fafnir_sid(named) == line.fafnir_sid
        ):
            lines.append(TargetLine(line.label, line.weight, named, "symbol"))
        else:
            unmatched.append(line.label)
    if unmatched:
        raise _refuse(
            f"the portfolio holds no single instrument for {', '.join(unmatched)} "
            f"of {target.name}",
            remedy="`pt instrument add` each, with the fafnir id the .bmk records.",
            unmatched=unmatched,
        )
    untradeable = [t.asset for t in lines if not _tradeable(t.instrument)]
    if untradeable:
        raise _refuse(
            f"{', '.join(untradeable)} of {target.name} cannot be proposed: a proposal "
            "trades shares and fund units, not bonds, options or what nothing prices",
            remedy="Take them out of the target.",
            untradeable=untradeable,
        )
    twice = sorted(
        {
            t.instrument.symbol
            for t in lines
            if [u.instrument for u in lines].count(t.instrument) > 1
        }
    )
    if twice:
        raise _refuse(
            f"{', '.join(twice)} is more than one security of {target.name}",
            remedy="Each instrument is one member of the target.",
        )
    return tuple(lines)


def _tradeable(instrument: Instrument) -> bool:
    return instrument.instrument_type in _TRADEABLE and instrument.has_market_price


# ── an account's trades ──────────────────────────────────────────────────────


@dataclass(slots=True)
class Plan:
    """An account's trades before the replay, and what they were made from."""

    account: Account
    lines: list[HoldingLine]
    market_value: Decimal
    held_value: Decimal
    investable: Decimal
    cash_before: Decimal
    held: tuple[str, ...]
    #: Instrument id to what the account holds of it now.
    quantities: dict[int, Decimal]
    instruments: dict[int, Instrument]
    prices: dict[int, Price]
    #: Asset to its weight in the account at the target.
    targets: dict[str, Decimal]
    relief_method: ReliefMethod | None = None
    sells: list[Trade] = field(default_factory=list)
    buys: list[Trade] = field(default_factory=list)
    capped: bool = False

    @property
    def trades(self) -> list[Trade]:
        return [*self.sells, *self.buys]


def tidy(quantity: Decimal) -> Decimal:
    """A quantity without trailing zeros: ``198``, not ``198.000000``."""
    if quantity == quantity.to_integral_value():
        return quantity.quantize(_WHOLE)
    return quantity.normalize()


def _floor(value: Decimal, places: Decimal) -> Decimal:
    with money_context():
        return tidy(value.quantize(places, rounding=decimal.ROUND_FLOOR))


def _ceiling(value: Decimal, places: Decimal) -> Decimal:
    with money_context():
        return tidy(value.quantize(places, rounding=decimal.ROUND_CEILING))


def gross(instrument: Instrument, quantity: Decimal, price: Decimal) -> Decimal:
    """What *quantity* costs or fetches at *price*, to the cent, as the ledger row states."""
    with money_context():
        return quantize_money(instrument.value_of(quantity, price))


def _price(
    repos: Repositories, engine: ValuationEngine, instrument: Instrument, on: date
) -> Price:
    """The price *instrument* is valued at on *on*, refused when missing or stale."""
    price = repos.prices.newest_on_or_before(instrument.instrument_id, on)
    engine.price_holding(Holding(instrument, _WHOLE), price, on)
    assert price is not None
    return price


def asset_of(line: HoldingLine) -> str:
    """The asset a line of holdings counts toward: its instrument's symbol, or cash."""
    if line.kind in (LineKind.LEG, LineKind.ACCRUED_INTEREST):
        assert line.instrument is not None
        return line.instrument.symbol
    return CASH


def asset_values(lines: Iterable[HoldingLine]) -> tuple[dict[str, Decimal], Decimal]:
    """Each asset's value in *lines*, and their total."""
    values: dict[str, Decimal] = {}
    with money_context():
        for line in lines:
            if not line.in_total:
                continue
            assert line.market_value is not None
            values[asset_of(line)] = values.get(asset_of(line), ZERO) + line.market_value
        return values, sum(values.values(), ZERO)


def _clean(value: Decimal) -> Decimal:
    """Zero as ``0``, not the ``0E-33`` a subtraction at full precision leaves."""
    return ZERO if value.is_zero() else value


def _weights(values: dict[str, Decimal], total: Decimal) -> dict[str, Decimal]:
    if total <= 0:
        return dict.fromkeys(values, ZERO)
    with money_context():
        return {asset: value / total for asset, value in values.items()}


def make_plan(
    repos: Repositories,
    account: Account,
    lines: list[HoldingLine],
    targets: Sequence[TargetLine],
    request: Request,
    engine: ValuationEngine,
    on: date,
) -> Plan:
    """What *account* holds, what it is worth, and what of it the target spreads over."""
    quantities: dict[int, Decimal] = {}
    instruments: dict[int, Instrument] = {}
    for line in lines:
        if line.kind is LineKind.LEG:
            assert line.instrument is not None and line.quantity is not None
            key = line.instrument.instrument_id
            instruments[key] = line.instrument
            quantities[key] = quantities.get(key, ZERO) + line.quantity
    spread = {
        leg.instrument_id
        for position in repos.positions.all(account_id=account.account_id, open_only=True)
        if len([leg for leg in position.legs if leg.quantity != 0]) > 1
        for leg in position.legs
    }
    held = sorted(
        {instruments[k].symbol for k in instruments if instruments[k].symbol in request.hold}
    )
    cannot = sorted(
        instruments[k].symbol
        for k in instruments
        if instruments[k].symbol not in request.hold
        and (not _tradeable(instruments[k]) or quantities[k] < 0 or k in spread)
    )
    if cannot:
        raise _refuse(
            f"{account.name} holds {', '.join(cannot)}, which a proposal cannot trade: "
            "a bond, an option, a short or multi-leg position, or an instrument nothing "
            "prices",
            remedy=(
                "Keep each as it is with --hold SYMBOL; the target is spread over the "
                "rest of the account."
            ),
            account=account.name,
            untradeable=cannot,
        )
    clash = sorted(t.asset for t in targets if t.instrument.symbol in request.hold)
    if clash:
        raise _refuse(
            f"{', '.join(clash)} is in the target and held out with --hold",
            remedy="An instrument is traded to the target or kept as it is, not both.",
        )
    values, total = asset_values(lines)
    with money_context():
        held_value = sum((values.get(symbol, ZERO) for symbol in held), ZERO)
        investable = (total - held_value) * (1 - request.cash_weight)
        cash, margin = repos.valuations.cash(account.account_id, currency=account.currency)
        cash_before = cash - margin
        weights = {t.instrument.symbol: investable * t.weight / total for t in targets}
        weights.update({symbol: values[symbol] / total for symbol in held})
        weights[CASH] = _clean(1 - sum(weights.values(), ZERO))
    # What --hold keeps is never traded, so never priced here: it is valued
    # as the holdings value it, a level-5 zero included (ADR 0028).
    prices = {
        k: _price(repos, engine, instruments[k], on)
        for k in instruments
        if instruments[k].symbol not in request.hold
    }
    for t in targets:
        key = t.instrument.instrument_id
        instruments.setdefault(key, t.instrument)
        if key not in prices:
            prices[key] = _price(repos, engine, t.instrument, on)
    return Plan(
        account=account,
        lines=lines,
        market_value=total,
        held_value=held_value,
        investable=investable,
        cash_before=cash_before,
        held=tuple(held),
        quantities=quantities,
        instruments=instruments,
        prices=prices,
        targets=weights,
    )


def _relief(plan: Plan, request: Request) -> ReliefMethod:
    method = request.relief or plan.account.default_relief_method
    if method is ReliefMethod.SPEC:
        raise _refuse(
            f"{plan.account.name} relieves lots by specific identification, which names "
            "lots and has no rule to choose them by",
            remedy=(
                "Name the rule its sales choose lots by: --relief fifo, lifo, hifo or lofo. "
                "It is recorded on the proposal, and each sale designates the lots it chose."
            ),
            account=plan.account.name,
        )
    return method


def _trades(plan: Plan, targets: Sequence[TargetLine], request: Request) -> None:
    """The sales and buys that move *plan*'s account toward the target."""
    account = plan.account
    places = QUANTITY_PLACES if account.allows_fractional else _WHOLE
    desired: dict[int, Decimal] = {}
    with money_context():
        for t in targets:
            key = t.instrument.instrument_id
            unit = t.instrument.value_of(_WHOLE, plan.prices[key].price)
            desired[key] = plan.investable * t.weight / unit
    held = set(plan.held)
    keys = sorted(
        {k for k in plan.quantities if plan.instruments[k].symbol not in held} | set(desired),
        key=lambda k: (plan.instruments[k].symbol, k),
    )
    for key in keys:
        instrument = plan.instruments[key]
        price = plan.prices[key]
        now = plan.quantities.get(key, ZERO)
        want = desired.get(key, ZERO)
        with money_context():
            if want < now:
                # Sell down to the target or below it, never more than is held.
                quantity = min(_ceiling(now - want, places), _floor(now, places))
                side = TransactionType.SELL
            else:
                quantity = _floor(want - now, places)
                side = TransactionType.BUY
        if quantity <= 0:
            continue
        trade = Trade(
            account=account.name,
            side=side,
            symbol=instrument.symbol,
            quantity=quantity,
            price=price.price,
            price_date=price.price_date,
            gross_amount=gross(instrument, quantity, price.price),
        )
        (plan.sells if side is TransactionType.SELL else plan.buys).append(trade)
    if plan.sells:
        method = plan.relief_method = _relief(plan, request)
        plan.sells = [replace(s, relief_method=method) for s in plan.sells]
    cap(plan, places)


def _designate(repos: Repositories, plan: Plan, sale: Trade, on: date) -> Trade:
    """The lots *sale* consumes under the account's rule, named by lineage (ADR 0036).

    Chosen in the replay, from the lots open when the sale is applied: an
    earlier loss sale in the proposal can make part of a lot here its
    replacement, and the wash sale splits that lot under a new key (ADR 0037).
    """
    method = sale.relief_method
    assert method is not None
    if method is ReliefMethod.AVERAGE or sale.lots is not None:
        # Average cost names no lot; a tax-aware sale's lots were named by the
        # solve, which excluded every wash that could rename them.
        return sale
    instrument = next(i for i in plan.instruments.values() if i.symbol == sale.symbol)
    open_lots = lots_of_side(
        repos.lots.open_lots(plan.account.account_id, instrument.instrument_id), short=False
    )
    relief = LotEngine().select(open_lots, sale.quantity, method, on)
    lots = format_keyed_selection({c.lot.lot_key: c.quantity for c in relief.consumptions})
    return replace(sale, relief_method=method, lots=lots)


def cap(plan: Plan, places: Decimal, *, floor: Decimal = ZERO) -> None:
    """Scale the buys down to the cash on hand after the account's own sales.

    *floor* is the least the cash may be left at: zero, or for `--tax-aware`
    the cash of an account already below zero, which no buy takes further down.
    """
    with money_context():
        available = plan.cash_before + sum((s.gross_amount for s in plan.sells), ZERO) - floor
        needed = sum((b.gross_amount for b in plan.buys), ZERO)
    if needed <= available:
        return
    plan.capped = True
    by_symbol = {i.symbol: i for i in plan.instruments.values()}

    def resized(buy: Trade, quantity: Decimal) -> Trade:
        amount = gross(by_symbol[buy.symbol], quantity, buy.price)
        return replace(buy, quantity=quantity, gross_amount=amount)

    if available <= 0:
        plan.buys = []
        return
    with money_context():
        factor = available / needed
        buys = [resized(b, _floor(b.quantity * factor, places)) for b in plan.buys]
        # Each gross is rounded to the cent, so a scaled total can still pass the
        # cash by a few cents: take a unit from the largest buy until it does not.
        while sum((b.gross_amount for b in buys), ZERO) > available:
            largest = max(
                range(len(buys)), key=lambda i: (buys[i].gross_amount, buys[i].symbol)
            )
            buys[largest] = resized(buys[largest], tidy(buys[largest].quantity - places))
    plan.buys = [b for b in buys if b.quantity > 0]


# ── the estimate ─────────────────────────────────────────────────────────────


def estimate(plan: Plan) -> Estimate:
    """The account after its trades, from quantities and prices, before any replay."""
    by_symbol = {i.symbol: i for i in plan.instruments.values()}
    with money_context():
        cash = (
            plan.cash_before
            + sum((s.gross_amount for s in plan.sells), ZERO)
            - sum((b.gross_amount for b in plan.buys), ZERO)
        )
        after = dict(plan.quantities)
        for trade in plan.trades:
            key = by_symbol[trade.symbol].instrument_id
            sign = -1 if trade.side is TransactionType.SELL else 1
            after[key] = after.get(key, ZERO) + sign * trade.quantity
        held = set(plan.held)
        values: dict[str, Decimal] = {}
        for key, quantity in after.items():
            if quantity == 0 or plan.instruments[key].symbol in held:
                continue
            instrument = plan.instruments[key]
            values[instrument.symbol] = gross(instrument, quantity, plan.prices[key].price)
        # What the trades do not touch, as the holdings value it: what --hold
        # keeps, accrued interest beside its bond, and receivables beside cash.
        for line in plan.lines:
            kept = line.kind is LineKind.LEG and asset_of(line) in held
            if line.in_total and (kept or line.kind is LineKind.ACCRUED_INTEREST):
                assert line.market_value is not None
                values[asset_of(line)] = values.get(asset_of(line), ZERO) + line.market_value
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
        values[CASH] = quantize_money(cash) + receivable
        total = sum(values.values(), ZERO)
    return Estimate(cash_after=quantize_money(cash), weights=_weights(values, total))


# ── the replay ───────────────────────────────────────────────────────────────


@contextmanager
def _rolled_back(repos: Repositories) -> Iterator[Repositories]:
    """ADR 0026's rehearsal, rolled back here whatever happens: `po` keeps nothing."""
    con = repos.con
    began = not con.in_transaction
    if began:
        con.execute("BEGIN IMMEDIATE")
    try:
        with write_or_rehearse(con, dry_run=True):
            yield repos
            con.execute("ROLLBACK TO dry_run")
    finally:
        if began and con.in_transaction:
            con.execute("ROLLBACK")


@dataclass(frozen=True, slots=True)
class Replayed:
    cash: dict[int, Decimal]
    values: dict[int, dict[str, Decimal]]
    totals: dict[int, Decimal]
    weights: dict[int, dict[str, Decimal]]
    realized: dict[int, list[Realized]]
    washes: tuple[WashNotice, ...]
    warnings: tuple[str, ...]


def _apply(
    trading: TradingService,
    plan: Plan,
    trade: Trade,
    on: date,
    washes: list[WashNotice],
    warnings: list[str],
) -> dict[int, str]:
    """Plan and commit *trade* as `pt buy` or `pt sell` would: its ledger row's id."""
    instrument = next(i for i in plan.instruments.values() if i.symbol == trade.symbol)
    intent = TradeIntent(
        account=plan.account,
        instrument=instrument,
        txn_type=trade.side,
        quantity=trade.quantity,
        price=trade.price,
        trade_date=on,
        relief_method=trade.relief_method if trade.lots is None else None,
        lot_selection=trade.lots,
        note="po propose: rehearsed and rolled back",
    )
    planned = trading.plan(intent)
    warnings.extend(f"{plan.account.name} {trade.symbol}: {w}" for w in planned.warnings)
    done = trading.commit(planned)
    assert done.transaction.txn_id is not None
    washes.extend(WashNotice(plan.account.name, trade.symbol, m) for m in done.notices)
    return {done.transaction.txn_id: trade.symbol}


def replay(
    repos: Repositories, plans: Sequence[Plan], on: date, staleness_tolerance_days: int
) -> Replayed:
    """Every trade through `pt`'s engines, read back, and rolled back."""
    trading = TradingService(repos)
    washes: list[WashNotice] = []
    warnings: list[str] = []
    mine: dict[int, str] = {}
    with _rolled_back(repos):
        # Every account's sales first, then every buy: cash is each account's
        # own, and a buy in one account may wash a loss sold in another. A
        # sale's lots are designated as it is applied, so the trades are to
        # be entered in this order, the order `Proposal.trades` lists them in.
        for plan in plans:
            for i, sale in enumerate(plan.sells):
                plan.sells[i] = _designate(repos, plan, sale, on)
                mine.update(_apply(trading, plan, plan.sells[i], on, washes, warnings))
        for plan in plans:
            for buy in plan.buys:
                mine.update(_apply(trading, plan, buy, on, washes, warnings))
        accounts = [p.account for p in plans]
        view, _ = holdings_on(
            repos, accounts, on, staleness_tolerance_days=staleness_tolerance_days
        )
        if view.unvalued:
            raise DataUnavailableError(
                "the replayed holdings cannot all be valued",
                code=E_OPT_INPUT,
                remedy="Price them (`pt price`).",
                unvalued=[f"{u.account}:{u.symbol} ({u.code})" for u in view.unvalued],
            )
        weights: dict[int, dict[str, Decimal]] = {}
        values_by: dict[int, dict[str, Decimal]] = {}
        totals: dict[int, Decimal] = {}
        cash: dict[int, Decimal] = {}
        realized: dict[int, list[Realized]] = {}
        for account in accounts:
            key = account.account_id
            values, total = asset_values(
                line for line in view.lines if line.account.account_id == key
            )
            values_by[key], totals[key] = values, total
            weights[key] = _weights(values, total)
            balance, margin = repos.valuations.cash(key, currency=account.currency)
            cash[key] = balance - margin
            realized[key] = _realized(repos, account, mine, on)
    return Replayed(cash, values_by, totals, weights, realized, tuple(washes), tuple(warnings))


def _realized(
    repos: Repositories, account: Account, mine: dict[int, str], on: date
) -> list[Realized]:
    gains = {
        g.disposition_id: g
        for g in repos.lots.realized_gains(tax_year=on.year, account_id=account.account_id)
    }
    found: list[Realized] = []
    for d in repos.lots.dispositions(account_id=account.account_id, start=on, end=on):
        if d.txn_id not in mine:
            continue
        lot = repos.lots.get(d.lot_id)
        assert lot is not None
        gain = gains.get(d.disposition_id)
        found.append(
            Realized(
                account=account.name,
                symbol=mine[d.txn_id],
                lot_key=lot.lot_key,
                holding_period_start=lot.holding_period_start,
                quantity=d.quantity,
                proceeds=d.proceeds,
                cost_basis=d.cost_basis_relieved,
                gain=d.realized_gain,
                holding_period=d.holding_period,
                days_held=d.days_held,
                wash_sale_disallowed=d.wash_sale_deferred,
                is_taxable=gain.is_taxable if gain is not None else account.is_taxable,
                estimated_tax=gain.estimated_tax if gain is not None else None,
            )
        )
    return found


# ── the check ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Disagreement:
    """Where the replay and the estimate part: an account, a figure, both values."""

    account: str
    figure: str
    estimated: Decimal
    replayed: Decimal

    @property
    def difference(self) -> Decimal:
        with money_context():
            return _clean(self.replayed - self.estimated)


def check(
    accounts: Sequence[AccountProposal],
    tolerance: Decimal,
    *,
    tax_aware: bool = False,
    washes: Sequence[WashNotice] = (),
    extra: Sequence[Disagreement] = (),
) -> None:
    """Refuse a proposal whose replay and estimate part. ADR 0061 §6.

    Cash must agree to the cent and every weight within *tolerance*. A
    difference means the proposal's arithmetic and the ledger's disagree, so
    neither number is shown.

    A tax-aware proposal is held to its tax too (issue #16): the replay's must
    equal the sale path's estimate to the cent, and the model's own may differ
    from it by no more than a cent for each lot sold. The model excluded every
    wash sale it could see, so a wash the replay finds is a disagreement too.

    *extra* are differences a caller found in figures of its own: `po
    rebalance`'s class weights (issue #36).
    """
    found: list[Disagreement] = list(extra)
    for a in accounts:
        if a.cash_after != a.estimated.cash_after:
            found.append(
                Disagreement(a.account.name, "cash", a.estimated.cash_after, a.cash_after)
            )
        found.extend(
            Disagreement(a.account.name, f"weight of {w.asset}", w.estimated, w.replayed)
            for w in a.weights
            if abs(w.difference) > tolerance
        )
        if not tax_aware or a.estimated_tax is None:
            continue
        replayed = a.replayed_tax if a.replayed_tax is not None else ZERO
        if replayed != a.estimated_tax:
            found.append(Disagreement(a.account.name, "tax", a.estimated_tax, replayed))
        assert a.model_tax is not None
        with money_context():
            allowed = TAX_CENT * a.lots_sold
            if abs(a.model_tax - a.estimated_tax) > allowed:
                found.append(
                    Disagreement(
                        a.account.name, "tax (the model's)", a.model_tax, a.estimated_tax
                    )
                )
    if tax_aware:
        found.extend(
            Disagreement(w.account, f"wash sale on {w.symbol}: {w.message}", ZERO, ZERO)
            for w in washes
        )
    if found:
        raise ReconciliationBreakError(
            f"the replay disagrees with the proposal's own estimate in {len(found)} "
            "figure(s): "
            + "; ".join(
                f"{d.account} {d.figure}: estimated {d.estimated}, replayed {d.replayed}"
                for d in found
            ),
            code=E_PROPOSAL_DISAGREES,
            remedy=(
                "Nothing is shown when the two disagree: one of them is wrong. Report it, "
                "with this output; a weight within a wider --tolerance can be accepted "
                "knowingly."
            ),
            tolerance=str(tolerance),
            disagreements=[
                {
                    "account": d.account,
                    "figure": d.figure,
                    "estimated": str(d.estimated),
                    "replayed": str(d.replayed),
                    "difference": str(d.difference),
                }
                for d in found
            ],
        )


# ── the whole ────────────────────────────────────────────────────────────────


def named_accounts(repos: Repositories, names: Sequence[str]) -> list[Account]:
    every = repos.accounts.all(include_closed=False)
    if not names:
        return sorted(every, key=lambda a: (a.name, a.account_id))
    by_name = {a.name: a for a in every}
    missing = [n for n in names if n not in by_name]
    if missing:
        raise _refuse(
            f"no open account named {', '.join(missing)}",
            remedy="`pt account list` names them.",
            missing=missing,
        )
    return sorted(
        {by_name[n].account_id: by_name[n] for n in names}.values(),
        key=lambda a: (a.name, a.account_id),
    )


def require_current(repos: Repositories, as_of: date) -> None:
    """Refuse a proposal on a past date: it is made on the book as it now stands."""
    if repos.transactions.any_after(as_of):
        raise _refuse(
            f"the ledger has rows after {as_of.isoformat()}: a proposal is made on the "
            "book as it now stands",
            remedy="Ask for a date on or after the ledger's last row.",
            as_of=as_of.isoformat(),
        )


def propose(
    repos: Repositories,
    target: Book,
    request: Request,
    *,
    as_of: date,
    staleness_tolerance_days: int,
) -> Proposal:
    """The trades that move each account to *target* on *as_of*, replayed and checked."""
    require_current(repos, as_of)
    targets = match_target(repos, target, as_of)
    engine = ValuationEngine(staleness_tolerance_days=staleness_tolerance_days)
    accounts = [
        a for a in named_accounts(repos, request.accounts) if a.status is AccountStatus.OPEN
    ]
    view, warned = holdings_on(
        repos, accounts, as_of, staleness_tolerance_days=staleness_tolerance_days
    )
    if view.unvalued:
        raise DataUnavailableError(
            f"{len(view.unvalued)} holding(s) cannot be valued on {as_of.isoformat()}, so "
            "no account's value, and no trade, can be",
            code=E_OPT_INPUT,
            remedy="Price them (`pt price`), or ask for a date they are priced on.",
            unvalued=[f"{u.account}:{u.symbol} ({u.code})" for u in view.unvalued],
        )
    plans: list[Plan] = []
    skipped: list[tuple[str, str]] = []
    for account in accounts:
        if account.cash_treatment is not CashTreatment.INVESTED:
            raise _refuse(
                f"{account.name} holds operating cash, which is outside the value a "
                "target weighs",
                remedy="Name the accounts to propose for with --account, leaving it out.",
                account=account.name,
            )
        lines = [line for line in view.lines if line.account.account_id == account.account_id]
        _, total = asset_values(lines)
        if total <= 0:
            skipped.append((account.name, f"worth {quantize_money(total)}: nothing to invest"))
            continue
        plans.append(make_plan(repos, account, lines, targets, request, engine, as_of))
    if not plans:
        raise _refuse(
            "no account has anything to invest",
            remedy="A proposal moves the value an account holds toward the target.",
        )
    report: TaxModelReport | None = None
    taxes: dict[int, Decimal | None] = {}
    limits: Limits | None = None
    broken: list[Disagreement] = []
    if request.tax_aware is None:
        for plan in plans:
            _trades(plan, targets, request)
    else:
        # The one import of a module that builds on this one, made where it is
        # used so neither imports the other at load.
        from portable_core.services import proposal_tax

        report = proposal_tax.make_trades(repos, plans, targets, request, as_of)
        taxes = {
            p.account.account_id: proposal_tax.estimated_tax(repos, p, as_of) for p in plans
        }
    estimates = {p.account.account_id: estimate(p) for p in plans}
    replayed = replay(repos, plans, as_of, staleness_tolerance_days)
    proposed = tuple(
        account_proposal(p, estimates[p.account.account_id], replayed, report, taxes)
        for p in plans
    )
    if request.tax_aware is not None and request.tax_aware.limited:
        from portable_core.services import proposal_tax

        limits, broken = proposal_tax.limits(plans, replayed, request.tax_aware)
    check(
        proposed,
        request.tolerance,
        tax_aware=report is not None,
        washes=replayed.washes,
        extra=broken,
    )
    return Proposal(
        as_of=as_of,
        target=target,
        targets=targets,
        request=request,
        accounts=proposed,
        skipped=tuple(skipped),
        washes=replayed.washes,
        warnings=(*warned, *replayed.warnings),
        tax_model=report,
        limits=limits,
    )


def distance(
    values: dict[str, Decimal], targets: dict[str, Decimal], total: Decimal
) -> Decimal:
    """Dollars off target: half the sum of each asset's distance from its target value.

    *targets* are weights of *total*. Moving a dollar from an overweight asset
    to an underweight one brings it down by one. Cash is an asset like any
    other: what a proposal leaves uninvested is off target.
    """
    with money_context():
        off = sum(
            (
                abs(values.get(asset, ZERO) - targets.get(asset, ZERO) * total)
                for asset in set(values) | set(targets)
            ),
            ZERO,
        )
        return quantize_money(off / 2)


def account_proposal(
    plan: Plan,
    estimated: Estimate,
    replayed: Replayed,
    report: TaxModelReport | None,
    taxes: dict[int, Decimal | None],
) -> AccountProposal:
    key = plan.account.account_id
    after = replayed.weights[key]
    before, total = asset_values(plan.lines)
    realized = replayed.realized[key]
    replayed_tax: Decimal | None = None
    if plan.account.is_taxable:
        with money_context():
            replayed_tax = sum(
                (r.estimated_tax for r in realized if r.estimated_tax is not None), ZERO
            )
    assets = sorted(
        set(plan.targets) | set(estimated.weights) | set(after),
        key=lambda a: (a == CASH, a),
    )
    return AccountProposal(
        account=plan.account,
        relief_method=plan.relief_method,
        market_value=plan.market_value,
        held_value=plan.held_value,
        investable=plan.investable,
        cash_before=plan.cash_before,
        estimated=estimated,
        cash_after=replayed.cash[key],
        trades=tuple(plan.trades),
        weights=tuple(
            WeightLine(
                asset=a,
                target=plan.targets.get(a, ZERO),
                estimated=estimated.weights.get(a, ZERO),
                replayed=after.get(a, ZERO),
            )
            for a in assets
        ),
        realized=tuple(realized),
        capped=plan.capped,
        held=plan.held,
        distance_before=distance(before, plan.targets, total),
        distance_after=distance(replayed.values[key], plan.targets, replayed.totals[key]),
        replayed_tax=replayed_tax,
        estimated_tax=taxes.get(key),
        model_tax=None if report is None else report.account_model_tax.get(key, ZERO),
        lots_sold=0 if report is None else report.lots_sold.get(key, 0),
    )
