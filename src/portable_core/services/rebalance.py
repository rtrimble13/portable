"""`po rebalance`: one tax-aware solve across every account to a portfolio-level target.

Issue #36, part 1, ADR 0061 §5's rebalancing case, as the owner settled it:

**The target is the portfolio's**, not each account's: the allocation policy
in force on ``--as-of`` (ADR 0048), its classes, targets and bands, or a
custom `.bmk`'s membership, each security a class of its own. Every open
account counts toward it; the accounts ``--account`` names (all, by default)
trade. They are solved together by #16's model, so a sale is made where it
costs least -- in a sheltered account before a taxable one -- but each keeps
its own cash: nothing is transferred.

**Bands** (the owner): a class inside its band before the trades is never
sold, and is bought only up to its target, never past it. A class outside
its band is moved toward its target as far as λ says the tax is worth: it
may end still outside, and is shown so. A rebalance that would realize a
large short-term gain to correct a small drift is declined by the objective.
Cash is the residual, never frozen.

**What is bought** (the owner): for the policy, only the vehicles ``--vehicle
CLASS=SYMBOL`` names, in every account or in one (``ACCOUNT:CLASS=SYMBOL``);
an underweight class no account may buy is refused, never guessed. For a
`.bmk`, its members.

**Cash flows**: a contribution is cash the ledger already records, and
``--no-sales`` directs it to what is underweight without selling anything.
``--raise ACCOUNT=AMOUNT`` leaves that much more cash in the account, for a
withdrawal, and the target is the portfolio less it.

**Asset location** (part 2, :mod:`.location`): ``--location-years N`` adds N
years of each holding's drag -- the tax its distributions are expected to
owe where it is held -- to the solve, so what is taxed heavily is bought, and
kept, in a sheltered account. Bands still hold: location steers the trades
the rebalance makes. ``--relocate`` lets a class inside its band be sold in
one account and bought back in another, its weight never reduced and raised
no further than its target, where the drag saved beats the tax.

Every figure reported is the replay's (ADR 0061 §6), as in `po propose`: each
account's cash and weights, and each class's weight, must agree with the
proposal's own estimate, and the tax with the sale path's. `po` writes
nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from portable_core.decimals import QUANTITY_PLACES, ZERO, money_context, quantize_money
from portable_core.domain.allocation import AllocationPolicy
from portable_core.domain.book import CASH, Book
from portable_core.domain.enums import AccountStatus, CashTreatment, TransactionType
from portable_core.domain.models import Account, Instrument
from portable_core.errors import DataUnavailableError, ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.tax_aware import GroupTerm, TaxModel, solve_tax_model
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import allocation
from portable_core.services.holdings import HoldingLine, LineKind, holdings_on
from portable_core.services.location import (
    AccountDrag,
    TrailingYield,
    drag_rates,
    trailing_yields,
)
from portable_core.services.proposal import (
    DEFAULT_TOLERANCE,
    AccountProposal,
    Disagreement,
    Exclusion,
    ExclusionReason,
    Limits,
    Plan,
    Request,
    TargetLine,
    TaxAware,
    TaxModelReport,
    Trade,
    WashNotice,
    account_proposal,
    asset_of,
    asset_values,
    cap,
    check,
    estimate,
    make_plan,
    match_target,
    named_accounts,
    replay,
    require_current,
)
from portable_core.services.proposal_tax import (
    TaxBook,
    account_terms,
    estimated_tax,
    fill_buys,
    fill_sales,
    find_conflicts,
    limits,
    lot_terms,
)
from portable_core.services.valuation import ValuationEngine

__all__ = [
    "INSIDE",
    "POLICY",
    "ClassLine",
    "Location",
    "LocationLine",
    "Raise",
    "Rebalance",
    "RebalanceRequest",
    "Vehicle",
    "rebalance",
]

#: ``--to policy``: the allocation policy in force on ``--as-of``.
POLICY = "policy"
INSIDE = allocation.INSIDE
_ABOVE = allocation.ABOVE
_BELOW = allocation.BELOW
_BPS = Decimal("0.0001")
_WHOLE = Decimal(1)


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


# ── what is asked ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Vehicle:
    """What a class is bought through: in every account, or in one."""

    asset_class: str
    symbol: str
    #: None for every account that names no vehicle of its own for the class.
    account: str | None = None


@dataclass(frozen=True, slots=True)
class Raise:
    """Cash an account is to be left with for a withdrawal, beyond what it has."""

    account: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class RebalanceRequest:
    """What the flags ask of a rebalance."""

    #: λ, the long-term window and the cost: #16's parameters, λ required.
    tax: TaxAware
    vehicles: tuple[Vehicle, ...] = ()
    #: A `.bmk` target's band, absolute, for every class; the policy has its own.
    band: Decimal | None = None
    #: A `.bmk` target's share left in cash; the policy has a cash target.
    cash_weight: Decimal = ZERO
    #: The accounts that trade; empty for every open invested account.
    accounts: tuple[str, ...] = ()
    hold: frozenset[str] = frozenset()
    no_sales: bool = False
    raises: tuple[Raise, ...] = ()
    tolerance: Decimal = DEFAULT_TOLERANCE
    #: Asset location: the years of drag weighed against the tax of moving;
    #: None for none.
    location_years: Decimal | None = None
    #: A class inside its band may be moved between accounts for its drag.
    relocate: bool = False

    def __post_init__(self) -> None:
        if self.location_years is not None and self.location_years <= 0:
            raise _refuse(
                f"--location-years must be more than 0, got {self.location_years}",
                remedy="It is how many years of each holding's drag the solve weighs.",
            )
        if self.relocate and self.location_years is None:
            raise _refuse(
                "--relocate moves holdings between accounts for their drag, and no "
                "--location-years says how much drag is worth",
                remedy="Give --location-years N, or drop --relocate.",
            )
        if self.relocate and self.no_sales:
            raise _refuse(
                "--relocate sells to move holdings, and --no-sales sells nothing",
                remedy="Drop one of them.",
            )
        if self.band is not None and self.band < 0:
            raise _refuse(
                f"--band must not be negative, got {self.band}",
                remedy="It is absolute, in weight: 0.05 is five points either side.",
            )
        if not ZERO <= self.cash_weight < 1:
            raise _refuse(
                f"--cash-weight must be at least 0 and less than 1, got {self.cash_weight}",
                remedy="It is the share of the portfolio left in cash: 0.02 for 2%.",
            )
        if self.tolerance < 0:
            raise _refuse(
                f"--tolerance must not be negative, got {self.tolerance}",
                remedy="It is a weight: 0.0001 for a basis point.",
            )
        named = [r.account for r in self.raises]
        if len(set(named)) != len(named):
            raise _refuse(
                "--raise names an account more than once",
                remedy="Give each account's withdrawal once, in full.",
            )
        for r in self.raises:
            if r.amount <= 0:
                raise _refuse(
                    f"--raise {r.account}={r.amount}: the amount must be more than 0",
                    remedy="It is the cash to be left for a withdrawal.",
                )
        seen: set[tuple[str | None, str]] = set()
        for v in self.vehicles:
            if (v.account, v.asset_class) in seen:
                raise _refuse(
                    f"--vehicle names {v.asset_class} twice"
                    + (f" for {v.account}" if v.account else ""),
                    remedy="One vehicle per class, in every account or in one.",
                )
            seen.add((v.account, v.asset_class))


# ── what is proposed ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ClassLine:
    """One class of the target: before, as the solve was told, and as replayed."""

    asset_class: str
    target: Decimal
    band: Decimal
    value_before: Decimal
    weight_before: Decimal
    #: inside, above or below, before the trades.
    status_before: str
    #: Inside its band before the trades: never sold, bought only to target.
    #: The most its value could rise, in dollars; None outside its band.
    most_bought: Decimal | None
    #: The vehicles it could be bought through, ``ACCOUNT:SYMBOL``.
    vehicles: tuple[str, ...]
    estimated_weight: Decimal
    value_after: Decimal
    weight_after: Decimal
    status_after: str

    @property
    def difference(self) -> Decimal:
        """The replay less the estimate: the check's figure."""
        with money_context():
            return self.weight_after - self.estimated_weight


@dataclass(frozen=True, slots=True)
class LocationLine:
    """One holding in one taxable account: its drag before and after the trades."""

    account: str
    symbol: str
    #: Tax per dollar held, a year.
    per_year: Decimal
    value_before: Decimal
    value_after: Decimal
    #: Dollars of tax a year, at the value before and the replay's after.
    drag_before: Decimal
    drag_after: Decimal


@dataclass(frozen=True, slots=True)
class Location:
    """What asset location weighed: each yield, each account's drag, and the totals."""

    years: Decimal
    relocate: bool
    yields: tuple[TrailingYield, ...]
    drags: tuple[AccountDrag, ...]
    lines: tuple[LocationLine, ...]
    #: The solve's own drag over the horizon, from its returned point.
    model_drag: Decimal

    @property
    def drag_before(self) -> Decimal:
        with money_context():
            return sum((line.drag_before for line in self.lines), ZERO)

    @property
    def drag_after(self) -> Decimal:
        with money_context():
            return sum((line.drag_after for line in self.lines), ZERO)


@dataclass(frozen=True, slots=True)
class Rebalance:
    """A portfolio's trades to a portfolio-level target, replayed."""

    as_of: date
    #: ``policy``, or the `.bmk` the target was read from.
    target: Book | None
    policy: AllocationPolicy | None
    targets: tuple[TargetLine, ...]
    request: RebalanceRequest
    classes: tuple[ClassLine, ...]
    #: The portfolio's value before, less what is raised: what targets weigh.
    total_before: Decimal
    total_after: Decimal
    raised: Decimal
    #: Dollars off target, before and after: half the sum of each class's gap.
    distance_before: Decimal
    distance_after: Decimal
    accounts: tuple[AccountProposal, ...]
    #: Accounts counted toward the target but not traded, and why.
    counted: tuple[tuple[str, str], ...]
    washes: tuple[WashNotice, ...]
    tax_model: TaxModelReport
    warnings: tuple[str, ...] = ()
    location: Location | None = None
    #: The integer limits and what the trades hold to; None where none is asked.
    limits: Limits | None = None

    @property
    def trades(self) -> tuple[Trade, ...]:
        """Every sale, then every buy: the order the replay applied them in."""
        sells = tuple(
            t for a in self.accounts for t in a.trades if t.side is TransactionType.SELL
        )
        buys = tuple(
            t for a in self.accounts for t in a.trades if t.side is TransactionType.BUY
        )
        return (*sells, *buys)

    @property
    def largest_difference(self) -> Decimal:
        """The largest weight difference, by account or by class, replay less estimate."""
        by_account = (abs(w.difference) for a in self.accounts for w in a.weights)
        by_class = (abs(c.difference) for c in self.classes)
        return max((*by_account, *by_class), default=ZERO)


# ── the classes ──────────────────────────────────────────────────────────────

#: A line's classes and its share in each, read once per asset.
Shares = Callable[[HoldingLine], tuple[tuple[str, Decimal], ...]]


@dataclass(frozen=True, slots=True)
class _Targets:
    """Each class's target weight and band, and how an asset divides among them."""

    weights: dict[str, tuple[Decimal, Decimal]]
    #: Asset to (class, share): what an asset held or bought counts toward.
    of_asset: dict[str, tuple[tuple[str, Decimal], ...]]
    #: Each class's buyable instruments, by account name; None for every account.
    vehicles: dict[str, dict[str | None, Instrument]]
    policy: AllocationPolicy | None = None
    targets: tuple[TargetLine, ...] = ()


def _policy_targets(
    repos: Repositories, request: RebalanceRequest, lines: Sequence[HoldingLine], on: date
) -> _Targets:
    if request.band is not None or request.cash_weight != 0:
        raise _refuse(
            "--band and --cash-weight shape a .bmk target; the policy states its own "
            "bands and cash target",
            remedy="Drop them, or change the policy (`pt allocation target set`).",
        )
    policy = allocation.policy_on(repos, on)
    weights = {t.asset_class: (t.target, t.band) for t in policy.targets}
    of_asset: dict[str, tuple[tuple[str, Decimal], ...]] = {CASH: ((CASH, _WHOLE),)}
    unclassified: list[str] = []
    for line in lines:
        if not line.in_total:
            continue
        shares = allocation.classes_of(repos, line, on)
        if shares is None:
            unclassified.append(f"{line.account.name}:{asset_of(line)}")
            continue
        of_asset[asset_of(line)] = tuple((s.asset_class, s.weight) for s in shares)
    if unclassified:
        raise _refuse(
            f"{', '.join(sorted(unclassified))} is classified into no class on "
            f"{on.isoformat()}, so no class's weight is known",
            remedy="Classify each (`pt allocation classify`): nothing is guessed.",
            unclassified=sorted(unclassified),
        )
    unpoliced = sorted({c for shares in of_asset.values() for c, _ in shares} - set(weights))
    if unpoliced:
        raise _refuse(
            f"{', '.join(unpoliced)} is held and the policy names no target for it",
            remedy="Give it a target in the policy, zero if it is to be sold "
            "(`pt allocation target set`).",
            classes=unpoliced,
        )
    vehicles: dict[str, dict[str | None, Instrument]] = {}
    for v in request.vehicles:
        if v.asset_class not in weights:
            raise _refuse(
                f"--vehicle {v.asset_class}={v.symbol}: the policy has no class "
                f"{v.asset_class}",
                remedy="`pt allocation target show` names its classes.",
            )
        if v.asset_class == CASH:
            raise _refuse(
                "--vehicle names cash, which is what is left, not bought",
                remedy="Name vehicles for the other classes.",
            )
        instrument = repos.instruments.find(v.symbol, on=on)
        if instrument is None:
            raise _refuse(
                f"--vehicle {v.asset_class}={v.symbol}: the portfolio has no instrument "
                f"{v.symbol}",
                remedy="`pt instrument add` it first.",
            )
        found = allocation.classification_on(repos, instrument, on)
        share = (
            None
            if found is None
            else next((s.weight for s in found.shares if s.asset_class == v.asset_class), None)
        )
        if share is None:
            raise _refuse(
                f"--vehicle {v.asset_class}={v.symbol}: {v.symbol} is not classified into "
                f"{v.asset_class} on {on.isoformat()}",
                remedy=f"Classify it (`pt allocation classify {v.symbol} "
                f"{v.asset_class}`), or name another vehicle.",
            )
        assert found is not None
        of_asset[instrument.symbol] = tuple((s.asset_class, s.weight) for s in found.shares)
        vehicles.setdefault(v.asset_class, {})[v.account] = instrument
    return _Targets(weights, of_asset, vehicles, policy=policy)


def _index_targets(
    repos: Repositories,
    request: RebalanceRequest,
    target: Book,
    lines: Sequence[HoldingLine],
    on: date,
) -> _Targets:
    if request.vehicles:
        raise _refuse(
            "--vehicle names what a policy class is bought through; a .bmk's members "
            "are bought as themselves",
            remedy="Drop --vehicle.",
        )
    targets = match_target(repos, target, on)
    band = request.band if request.band is not None else ZERO
    with money_context():
        weights = {
            t.instrument.symbol: (t.weight * (1 - request.cash_weight), band) for t in targets
        }
    weights[CASH] = (request.cash_weight, band)
    of_asset: dict[str, tuple[tuple[str, Decimal], ...]] = {CASH: ((CASH, _WHOLE),)}
    for line in lines:
        if line.in_total:
            asset = asset_of(line)
            of_asset[asset] = ((asset, _WHOLE),)
            # What the .bmk does not name is to be sold: a class with a zero target.
            weights.setdefault(asset, (ZERO, band))
    vehicles: dict[str, dict[str | None, Instrument]] = {
        t.instrument.symbol: {None: t.instrument} for t in targets
    }
    for t in targets:
        of_asset[t.instrument.symbol] = ((t.instrument.symbol, _WHOLE),)
    return _Targets(weights, of_asset, vehicles, targets=targets)


def _status(weight: Decimal, target: Decimal, band: Decimal) -> str:
    """As `pt allocation drift` judges it: a weight on the band's edge is inside."""
    with money_context():
        difference = weight - target
    if abs(difference) <= band:
        return INSIDE
    return _ABOVE if difference > 0 else _BELOW


def _by_class(
    values: Mapping[str, Decimal], of_asset: Mapping[str, tuple[tuple[str, Decimal], ...]]
) -> dict[str, Decimal]:
    """Each class's value from each asset's: its share of every asset it is in."""
    found: dict[str, Decimal] = {}
    with money_context():
        for asset, value in values.items():
            for name, share in of_asset[asset]:
                found[name] = found.get(name, ZERO) + value * share
    return found


def _distance(values: Mapping[str, Decimal], targets: Mapping[str, Decimal]) -> Decimal:
    with money_context():
        off = sum(
            (
                abs(values.get(c, ZERO) - targets.get(c, ZERO))
                for c in set(values) | set(targets)
            ),
            ZERO,
        )
        return quantize_money(off / 2)


# ── the whole ────────────────────────────────────────────────────────────────


def _traded(
    repos: Repositories, request: RebalanceRequest, every: Sequence[Account]
) -> tuple[list[Account], list[tuple[str, str]]]:
    """The accounts that trade, and those counted but not traded, with why."""
    if request.accounts:
        named = named_accounts(repos, request.accounts)
        for account in named:
            if account.cash_treatment is not CashTreatment.INVESTED:
                raise _refuse(
                    f"{account.name} holds operating cash, which is outside the value a "
                    "target weighs",
                    remedy="Leave it out of --account: it is counted, and not traded.",
                    account=account.name,
                )
    else:
        named = [a for a in every if a.cash_treatment is CashTreatment.INVESTED]
    ids = {a.account_id for a in named}
    counted = [
        (
            a.name,
            "holds operating cash"
            if a.cash_treatment is not CashTreatment.INVESTED
            else "not named by --account",
        )
        for a in every
        if a.account_id not in ids
    ]
    return named, counted


def rebalance(
    repos: Repositories,
    target: Book | None,
    request: RebalanceRequest,
    *,
    as_of: date,
    staleness_tolerance_days: int,
    distributions: IndexRepositories | None = None,
) -> Rebalance:
    """The trades that move the portfolio to *target*, or to its policy when None.

    *distributions* is the `.bmk` a trailing year is read from where the
    ledger has none, for asset location.

    Raises:
        ValidationError: what cannot be weighed or bought, named; the solve's
            own refusals.
        DataUnavailableError: a holding that cannot be valued.
        ReconciliationBreakError: the replay and the estimate disagree.
    """
    require_current(repos, as_of)
    every = sorted(
        (a for a in repos.accounts.all(include_closed=False) if a.status is AccountStatus.OPEN),
        key=lambda a: (a.name, a.account_id),
    )
    traded, counted = _traded(repos, request, every)
    view, warned = holdings_on(
        repos, every, as_of, staleness_tolerance_days=staleness_tolerance_days
    )
    if view.unvalued:
        raise DataUnavailableError(
            f"{len(view.unvalued)} holding(s) cannot be valued on {as_of.isoformat()}, so "
            "no class's weight, and no trade, can be",
            code=E_OPT_INPUT,
            remedy="Price them (`pt price`), or ask for a date they are priced on.",
            unvalued=[f"{u.account}:{u.symbol} ({u.code})" for u in view.unvalued],
        )
    lines = list(view.lines)
    goal = (
        _policy_targets(repos, request, lines, as_of)
        if target is None
        else _index_targets(repos, request, target, lines, as_of)
    )

    # ── before: every account's value, by class ──
    values, total = asset_values(lines)
    raises = {r.account: r.amount for r in request.raises}
    traded_names = {a.name for a in traded}
    unknown = sorted(set(raises) - traded_names)
    if unknown:
        raise _refuse(
            f"--raise names {', '.join(unknown)}, which this rebalance does not trade",
            remedy="Raise cash in an account that trades: name it with --account.",
        )
    with money_context():
        raised = sum(raises.values(), ZERO)
        base = total - raised
    if base <= 0:
        raise _refuse(
            f"the portfolio is worth {quantize_money(total)}, and {quantize_money(raised)} "
            "is to be raised: nothing is left to rebalance",
            remedy="Raise less, or nothing.",
        )
    before = _by_class(values, goal.of_asset)
    with money_context():
        target_value = {c: w * base for c, (w, _) in goal.weights.items()}
        before_after_raise = dict(before)
        before_after_raise[CASH] = before.get(CASH, ZERO) - raised
        statuses = {
            c: _status(before.get(c, ZERO) / total, w, band)
            for c, (w, band) in goal.weights.items()
        }
        frozen = {c for c, s in statuses.items() if s == INSIDE and c != CASH}
        most = {c: max(target_value[c] - before.get(c, ZERO), ZERO) for c in sorted(frozen)}

    # ── the accounts that trade, and what each may buy ──
    engine = ValuationEngine(staleness_tolerance_days=staleness_tolerance_days)
    plans: list[Plan] = []
    for account in traded:
        mine = [line for line in lines if line.account.account_id == account.account_id]
        worth = asset_values(mine)[1]
        if worth <= 0:
            counted.append((account.name, f"worth {quantize_money(worth)}: nothing to trade"))
            continue
        buyable = _vehicles_for(goal, account)
        plan = make_plan(
            repos,
            account,
            mine,
            [TargetLine(i.symbol, ZERO, i, "vehicle") for i in buyable],
            Request(hold=request.hold, accounts=request.accounts),
            engine,
            as_of,
        )
        plan.targets = {}
        plans.append(plan)
    if not plans:
        raise _refuse(
            "no account that trades has anything to trade",
            remedy="A rebalance moves the value the accounts that trade hold.",
        )
    _require_vehicles(goal, plans, before, target_value)

    # ── the model ──
    book = TaxBook()
    floors: dict[int, Decimal] = {}
    for plan in plans:
        lot_terms(repos, book, plan, request.tax, as_of)
        with money_context():
            floor = min(plan.cash_before, ZERO) + raises.get(plan.account.name, ZERO)
        floors[plan.account.account_id] = floor
        account_terms(
            repos,
            book,
            plan,
            _vehicles_for(goal, plan.account),
            {},
            cash_floor=floor,
            on=as_of,
        )
    _exclude_sales(book, goal, frozen, no_sales=request.no_sales, relocate=request.relocate)
    _require_raisable(book, plans, raises)
    find_conflicts(repos, book, [i for p in plans for i in _vehicles_for(goal, p.account)])
    groups = _groups(book, plans, goal, lines, target_value, most, raised)
    drags: dict[tuple[int, int], AccountDrag] = {}
    yields: dict[int, TrailingYield] = {}
    model_drag: dict[tuple[int, str], Decimal] = {}
    if request.location_years is not None:
        yields, drags, model_drag = _location(
            repos,
            book,
            plans,
            request.location_years,
            as_of=as_of,
            distributions=distributions,
            staleness_tolerance_days=staleness_tolerance_days,
        )
    model = TaxModel(
        accounts=tuple(book.accounts),
        lots=tuple(entry.term for entry in book.lots),
        unit_values=book.unit_values,
        conflicts=book.conflicts,
        tax_per_dollar_moved=request.tax.tax_per_dollar_moved,
        cost_per_dollar=request.tax.cost_bps * _BPS,
        scale=total,
        groups=groups,
        drag=model_drag,
        min_trade=request.tax.min_trade,
        min_position=request.tax.min_position,
        max_holdings=request.tax.max_holdings,
    )
    solution = solve_tax_model(model)
    fill_sales(repos, book, solution)
    fill_buys(book, plans, solution)
    for plan in plans:
        places = QUANTITY_PLACES if plan.account.allows_fractional else _WHOLE
        cap(plan, places, floor=floors[plan.account.account_id])

    # ── the estimate, the replay and the check ──
    model_tax: dict[int, Decimal] = {}
    lots_sold: dict[int, int] = {}
    for entry in book.lots:
        key = entry.plan.account.account_id
        sold = solution.sold.get(entry.term.name, ZERO)
        with money_context():
            model_tax[key] = model_tax.get(key, ZERO) + sold * entry.term.tax_per_unit
        if sold > 0:
            lots_sold[key] = lots_sold.get(key, 0) + 1
    report = TaxModelReport(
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
    taxes = {p.account.account_id: estimated_tax(repos, p, as_of) for p in plans}
    estimates = {p.account.account_id: estimate(p) for p in plans}
    estimated_values = _estimated_values(values, plans)
    replayed = replay(repos, plans, as_of, staleness_tolerance_days)
    proposed = tuple(
        account_proposal(p, estimates[p.account.account_id], replayed, report, taxes)
        for p in plans
    )
    after_values = dict(values)
    for plan in plans:
        for asset, value in asset_values(plan.lines)[0].items():
            with money_context():
                after_values[asset] = after_values[asset] - value
    for plan in plans:
        for asset, value in replayed.values[plan.account.account_id].items():
            with money_context():
                after_values[asset] = after_values.get(asset, ZERO) + value
    classes = _classes(
        goal,
        before,
        total,
        _by_class(_less_raised(estimated_values, raised), goal.of_asset),
        _by_class(_less_raised(after_values, raised), goal.of_asset),
        most,
        statuses,
        plans,
    )
    limited, broken = (
        limits(plans, replayed, request.tax) if request.tax.limited else (None, [])
    )
    check(
        proposed,
        request.tolerance,
        tax_aware=True,
        washes=replayed.washes,
        extra=[
            *(
                Disagreement(
                    "portfolio",
                    f"weight of {c.asset_class}",
                    c.estimated_weight,
                    c.weight_after,
                )
                for c in classes
                if abs(c.difference) > request.tolerance
            ),
            *broken,
        ],
    )
    with money_context():
        total_after = sum(after_values.values(), ZERO) - raised
    after = _by_class(_less_raised(after_values, raised), goal.of_asset)
    location = (
        None
        if request.location_years is None
        else Location(
            years=request.location_years,
            relocate=request.relocate,
            yields=tuple(
                yields[k] for k in sorted(yields, key=lambda k: yields[k].instrument.symbol)
            ),
            drags=tuple(
                drags[k]
                for k in sorted(drags, key=lambda k: (drags[k].account, drags[k].symbol))
            ),
            lines=_location_lines(plans, drags, replayed.values),
            model_drag=quantize_money(solution.drag),
        )
    )
    return Rebalance(
        as_of=as_of,
        target=target,
        policy=goal.policy,
        targets=goal.targets,
        request=request,
        classes=classes,
        total_before=base,
        total_after=quantize_money(total_after),
        raised=raised,
        distance_before=_distance(
            _by_class(_less_raised(values, raised), goal.of_asset), target_value
        ),
        distance_after=_distance(after, target_value),
        accounts=proposed,
        counted=tuple(sorted(counted)),
        washes=replayed.washes,
        tax_model=report,
        warnings=(*warned, *replayed.warnings),
        location=location,
        limits=limited,
    )


def _vehicles_for(goal: _Targets, account: Account) -> list[Instrument]:
    """What *account* may buy: each class's vehicle for it, its own or every account's."""
    found: dict[int, Instrument] = {}
    for by_account in goal.vehicles.values():
        instrument = by_account.get(account.name, by_account.get(None))
        if instrument is not None:
            found[instrument.instrument_id] = instrument
    return sorted(found.values(), key=lambda i: (i.symbol, i.instrument_id))


def _require_vehicles(
    goal: _Targets,
    plans: Sequence[Plan],
    before: Mapping[str, Decimal],
    target_value: Mapping[str, Decimal],
) -> None:
    """An underweight class that no trading account may buy is refused, never guessed."""
    names = {p.account.name for p in plans}
    missing = [
        c
        for c in sorted(goal.weights)
        if c != CASH
        and before.get(c, ZERO) < target_value[c]
        and not any(a is None or a in names for a in goal.vehicles.get(c, {}))
    ]
    if missing:
        raise _refuse(
            f"{', '.join(missing)} is under its target and no account may buy it",
            remedy="Name what it is bought through: --vehicle CLASS=SYMBOL, or "
            "--vehicle ACCOUNT:CLASS=SYMBOL for one account.",
            classes=missing,
        )


def _exclude_sales(
    book: TaxBook, goal: _Targets, frozen: set[str], *, no_sales: bool, relocate: bool
) -> None:
    """A holding in a class inside its band is never sold; nothing is, with --no-sales.

    With ``--relocate`` it may be sold, and the model holds its class: never
    reduced, raised no further than its target.
    """
    for index, entry in enumerate(book.lots):
        term = entry.term
        if term.sellable <= 0:
            continue
        if no_sales:
            book.lots[index] = replace(entry, term=replace(term, sellable=ZERO))
            continue
        if relocate:
            continue
        inside = sorted(c for c, _ in goal.of_asset[term.asset] if c in frozen)
        if not inside:
            continue
        book.lots[index] = replace(entry, term=replace(term, sellable=ZERO))
        book.excluded_lots.append(
            Exclusion(
                reason=ExclusionReason.IN_BAND,
                symbol=term.asset,
                account=entry.plan.account.name,
                lot_key=None if entry.lot is None else entry.lot.lot_key,
                detail=f"{', '.join(inside)} is inside its band, and is not sold",
            )
        )


def _require_raisable(
    book: TaxBook, plans: Sequence[Plan], raises: Mapping[str, Decimal]
) -> None:
    """Refuse a withdrawal an account could not raise even by selling all it may."""
    for i, plan in enumerate(plans):
        amount = raises.get(plan.account.name)
        if amount is None:
            continue
        with money_context():
            sellable = sum(
                (
                    entry.term.sellable * book.unit_values[entry.term.asset]
                    for entry in book.lots
                    if entry.term.account == i
                ),
                ZERO,
            )
            short = book.accounts[i].cash_floor - plan.cash_before - sellable
        if short > 0:
            raise _refuse(
                f"{plan.account.name} cannot raise {amount}: its cash and all it may sell "
                f"leave it {quantize_money(short)} short",
                remedy="Raise less, allow sales, or keep fewer holdings out.",
                account=plan.account.name,
            )


def _groups(
    book: TaxBook,
    plans: Sequence[Plan],
    goal: _Targets,
    lines: Sequence[HoldingLine],
    target_value: Mapping[str, Decimal],
    most: Mapping[str, Decimal],
    raised: Decimal,
) -> tuple[GroupTerm, ...]:
    """Each class: its share of every asset the model trades, and what it cannot."""
    traded_ids = {p.account.account_id for p in plans}
    in_model: dict[int, set[str]] = {i: set() for i in range(len(plans))}
    for entry in book.lots:
        in_model[entry.term.account].add(entry.term.asset)
    for i, terms in enumerate(book.accounts):
        in_model[i] |= set(terms.buyable)
    fixed: dict[str, Decimal] = {}
    for line in lines:
        if not line.in_total:
            continue
        assert line.market_value is not None
        asset = asset_of(line)
        if line.account.account_id in traded_ids:
            # Cash, the margin loan and receivables are the model's cash line;
            # what it sells or buys is its own. The rest is held as it is.
            if asset == CASH:
                continue
            index = next(
                i
                for i, p in enumerate(plans)
                if p.account.account_id == line.account.account_id
            )
            if line.kind is LineKind.LEG and asset in in_model[index]:
                continue
        with money_context():
            for name, share in goal.of_asset[asset]:
                fixed[name] = fixed.get(name, ZERO) + line.market_value * share
    groups: list[GroupTerm] = []
    for name in sorted(goal.weights, key=lambda c: (c == CASH, c)):
        members = {
            (i, asset): share
            for i in range(len(plans))
            for asset in sorted(in_model[i])
            for c, share in goal.of_asset[asset]
            if c == name
        }
        with money_context():
            held = fixed.get(name, ZERO) - (raised if name == CASH else ZERO)
        groups.append(
            GroupTerm(
                name=name,
                target=target_value[name],
                members=members,
                holds_cash=name == CASH,
                fixed=held,
                most_bought=most.get(name),
            )
        )
    return tuple(groups)


def _location(
    repos: Repositories,
    book: TaxBook,
    plans: Sequence[Plan],
    years: Decimal,
    *,
    as_of: date,
    distributions: IndexRepositories | None,
    staleness_tolerance_days: int,
) -> tuple[
    dict[int, TrailingYield],
    dict[tuple[int, int], AccountDrag],
    dict[tuple[int, str], Decimal],
]:
    """Each taxable account's drag on what it may hold after the trades, over *years*.

    Every instrument a taxable account may sell or buy needs a trailing year;
    a sheltered account's need not, since its drag is zero, and nor does what
    no trade can move.
    """
    instruments: dict[str, Instrument] = {}
    for plan in plans:
        for instrument in plan.instruments.values():
            instruments.setdefault(instrument.symbol, instrument)
    # What the trades can change: a lot that may be sold, or a buy that may be
    # made. What neither can move drags the same whatever is proposed.
    in_model: dict[int, set[str]] = {
        i: {asset for asset, most in terms.buyable.items() if most > 0}
        for i, terms in enumerate(book.accounts)
    }
    for entry in book.lots:
        if entry.term.sellable > 0:
            in_model[entry.term.account].add(entry.term.asset)
    taxable = [i for i, plan in enumerate(plans) if plan.account.is_taxable]
    needed = sorted({a for i in taxable for a in in_model[i] if a != CASH})
    chosen = [instruments[a] for a in needed]
    prices = {instruments[a].instrument_id: book.unit_values[a] for a in needed}
    yields = trailing_yields(
        repos,
        chosen,
        prices,
        as_of=as_of,
        index=distributions,
        staleness_tolerance_days=staleness_tolerance_days,
    )
    drags = drag_rates(repos, [plans[i].account for i in taxable], yields, as_of=as_of)
    model: dict[tuple[int, str], Decimal] = {}
    for i in taxable:
        for asset in sorted(in_model[i] - {CASH}):
            drag = drags[(plans[i].account.account_id, instruments[asset].instrument_id)]
            with money_context():
                model[(i, asset)] = drag.per_year * years
    return yields, drags, model


def _location_lines(
    plans: Sequence[Plan],
    drags: Mapping[tuple[int, int], AccountDrag],
    replayed: Mapping[int, Mapping[str, Decimal]],
) -> tuple[LocationLine, ...]:
    """Each taxable holding's drag a year, before and as replayed after."""
    found: list[LocationLine] = []
    for plan in plans:
        if not plan.account.is_taxable:
            continue
        before = asset_values(plan.lines)[0]
        after = replayed[plan.account.account_id]
        for (account_id, _), drag in sorted(drags.items(), key=lambda kv: kv[1].symbol):
            if account_id != plan.account.account_id:
                continue
            value_before = before.get(drag.symbol, ZERO)
            value_after = after.get(drag.symbol, ZERO)
            if value_before == 0 and value_after == 0:
                continue
            with money_context():
                found.append(
                    LocationLine(
                        account=plan.account.name,
                        symbol=drag.symbol,
                        per_year=drag.per_year,
                        value_before=quantize_money(value_before),
                        value_after=quantize_money(value_after),
                        drag_before=quantize_money(value_before * drag.per_year),
                        drag_after=quantize_money(value_after * drag.per_year),
                    )
                )
    return tuple(found)


def _estimated_values(
    values: Mapping[str, Decimal], plans: Sequence[Plan]
) -> dict[str, Decimal]:
    """Each asset's value after the trades, from their gross amounts: the estimate."""
    found = dict(values)
    with money_context():
        for plan in plans:
            for trade in plan.trades:
                sign = 1 if trade.side is TransactionType.BUY else -1
                found[trade.symbol] = found.get(trade.symbol, ZERO) + sign * trade.gross_amount
                found[CASH] = found.get(CASH, ZERO) - sign * trade.gross_amount
    return found


def _less_raised(values: Mapping[str, Decimal], raised: Decimal) -> dict[str, Decimal]:
    found = dict(values)
    with money_context():
        found[CASH] = found.get(CASH, ZERO) - raised
    return found


def _classes(
    goal: _Targets,
    before: Mapping[str, Decimal],
    total: Decimal,
    estimated: Mapping[str, Decimal],
    after: Mapping[str, Decimal],
    most: Mapping[str, Decimal],
    statuses: Mapping[str, str],
    plans: Sequence[Plan],
) -> tuple[ClassLine, ...]:
    with money_context():
        estimated_total = sum(estimated.values(), ZERO)
        after_total = sum(after.values(), ZERO)
    found: list[ClassLine] = []
    for name in sorted(set(goal.weights) | set(after), key=lambda c: (c == CASH, c)):
        weight, band = goal.weights.get(name, (ZERO, ZERO))
        vehicles = sorted(
            f"{p.account.name}:{i.symbol}"
            for p in plans
            for i in _vehicles_for(goal, p.account)
            if any(c == name for c, _ in goal.of_asset[i.symbol])
        )
        with money_context():
            weight_after = after.get(name, ZERO) / after_total
            found.append(
                ClassLine(
                    asset_class=name,
                    target=weight,
                    band=band,
                    value_before=quantize_money(before.get(name, ZERO)),
                    weight_before=before.get(name, ZERO) / total,
                    status_before=statuses.get(name, INSIDE),
                    most_bought=None if name not in most else quantize_money(most[name]),
                    vehicles=tuple(vehicles),
                    estimated_weight=estimated.get(name, ZERO) / estimated_total,
                    value_after=quantize_money(after.get(name, ZERO)),
                    weight_after=weight_after,
                    status_after=_status(weight_after, weight, band),
                )
            )
    return tuple(found)
