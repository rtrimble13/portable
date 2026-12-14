"""The tax-aware trade model: lot-level tax, loss harvesting, wash-sale exclusion. Issue #16.

ADR 0061 §5, as the owner settled it for #16: the objective is the distance
to a target, priced in tax, not mean-variance. Risk and expected return enter
through the target, which `po optimize` chose; what this model decides is how
to reach it from a real book, lot by lot, and how far to go.

**The variables.** The units sold from each open lot, and the units bought of
each target asset in each account. Where an account holds whole shares both
are integers. One binary per instrument whose loss could be harvested decides
whether its losses are harvested, or the instruments a loss sale of it would
wash are bought; never both.

**The objective**, every term in dollars, and solved in dollars: not
divided by the portfolio's value, as §5 first had it, because that put a
dollar off target under HiGHS's tolerances (ADR 0061, the tax model's
scale)::

    λ * (dollars off target) + Σ tax + Σ drag + (cost + tie-break) * (dollars traded)

* *Dollars off target*, in each account: half the sum, over its assets and
  its cash, of how far each one's value after the trades is from its target
  value. Moving a dollar from an overweight asset to an underweight one
  brings it down by one. Given :attr:`TaxModel.groups` instead -- the
  classes of a portfolio-level target, issue #36 -- the sum is over the
  groups, each counting its share of every account's holdings, and the
  accounts are solved together, each still with its own cash.
* *λ* is the tax worth paying to move one dollar to the target: a lot is sold
  only where its tax per dollar sold is less (the owner; no default).
* *Tax* is linear in the sales: each lot's units sold times its tax per unit,
  which is its gain per unit times the rate in force for its holding period
  on the proposal's date. A sheltered account's rate is zero. A loss is a
  negative tax, so harvesting is part of the objective, not a feature beside
  it.
* *Drag*, given :attr:`TaxModel.drag` (asset location, issue #36): each
  holding's value after the trades in each account times the tax a dollar of
  it is expected to owe on its distributions over the stated horizon. Zero in
  a sheltered account, so an asset whose income is taxed heavily is drawn
  there, and one taxed lightly to a taxable account.
* *Cost* is a stated penalty per dollar traded, in the solve only. The
  tie-break, :data:`TIE_BREAK`, is a millionth of a dollar per dollar traded,
  so that among trades that cost the same, fewer are proposed: without it a
  sheltered account could sell and rebuy at no cost at all.

**Constraints.** Sales never exceed a lot; buys never take an account's cash
below its floor; and a loss sale of an instrument excludes a buy of anything
declared substantially identical to it, in any account. What is excluded
outright -- a lot near the long-term threshold, a loss the ledger's last 30
days would wash, a buy that would wash a loss the ledger already realized --
is decided in `Decimal` before the solve, and given here as a bound of zero.

**Integer constraints** (issue #36, part 3), each given or absent:

* *A minimum trade*: each account's sale of an asset, all its lots
  together, and each buy, is nothing or at least :attr:`TaxModel.min_trade`
  dollars. An account never both buys and sells one asset.
* *A minimum position*: a holding the trades touch ends at nothing or at
  least :attr:`TaxModel.min_position`. One they leave alone is left alone,
  however small.
* *Cardinality*: each account ends holding at most
  :attr:`TaxModel.max_holdings` assets, cash not counted, what the model
  cannot trade (:attr:`AccountTerms.fixed_holdings`) included.

Each is a binary per account and asset: whether it is sold, bought, held.
Where an account holds fractions, a minimum carries a margin of one
:data:`FRACTION` of a unit, so that rounding a quantity to the ledger's
places never takes a trade or a holding under it.

Every constraint is named and re-evaluated on the returned point
(:func:`.program.check_feasibility`). The solve is HiGHS, on one thread, with
no time limit (§7). The quantities come back as `Decimal`, whole where the
account holds whole shares; every figure the proposal reports is the replay's.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from typing import Any, Final

import cvxpy as cp
import numpy as np
from cvxpy.atoms.affine.hstack import hstack
from cvxpy.atoms.affine.sum import sum as total_of

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT, E_OPT_NOT_OPTIMAL, E_OPT_UNCONVERGED
from portable_core.optimize.convert import Array, _float
from portable_core.optimize.program import Program, Solved, SolverName, mip_allowance, solve

__all__ = [
    "CASH",
    "FRACTION",
    "TIE_BREAK",
    "AccountTerms",
    "GroupTerm",
    "LotTerm",
    "TaxModel",
    "TaxSolution",
    "solve_tax_model",
    "standing_objective",
]

#: Dollars per dollar traded: a millionth. Small enough never to outweigh a
#: cent of tax or distance on any trade the model can propose, large enough to
#: separate trades that cost the same.
TIE_BREAK: Final = Decimal("0.000001")
#: The key for cash in :attr:`AccountTerms.targets`: the book's own label for
#: it, ``portable_core.domain.book.CASH``, which this layer may not import
#: (docs/architecture.md §1). A unit test holds the two equal.
CASH: Final = "cash"
_NOTHING: Final[Any] = cp.Constant(0.0)  # no-float: allow -- an empty sum in the solve

#: A fractional account's quantities, as the ledger holds them.
FRACTION: Final = Decimal("0.000001")

#: How far an integer the solver returns may sit from a whole number. HiGHS's
#: own MIP feasibility tolerance is 1e-6.
_INTEGRAL: Final = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class LotTerm:
    """What may be sold from one lot -- or, in a sheltered account, one holding."""

    #: Unique in the model: what the solution is keyed by.
    name: str
    #: Index into :attr:`TaxModel.accounts`.
    account: int
    asset: str
    #: The most that may be sold. Zero excludes the lot; its units still count.
    sellable: Decimal
    #: The units it holds: what it is worth, sold or not.
    quantity: Decimal
    #: Dollars of tax per unit sold: negative for a loss, zero where sheltered.
    tax_per_unit: Decimal
    #: A loss in a taxable account: its sale is what a wash sale would disallow.
    is_loss: bool


@dataclass(frozen=True, slots=True)
class AccountTerms:
    """One account: its cash, its target in dollars, and what it may buy."""

    name: str
    #: Trades whole units: its sales and buys are integers.
    whole: bool
    #: Net cash now: what sales add to and buys spend.
    cash: Decimal
    #: Counted in the account's cash line but not spendable: receivables.
    receivable: Decimal
    #: The least the cash may be after the trades.
    cash_floor: Decimal
    #: Each asset's target value, cash included. Assets it holds and the
    #: target does not name have a target of zero.
    targets: Mapping[str, Decimal]
    #: Each asset it may buy, and the most units it could: zero excludes it.
    buyable: Mapping[str, Decimal]
    #: Assets it holds that the model cannot trade (held out): counted
    #: toward :attr:`TaxModel.max_holdings`.
    fixed_holdings: int = 0


@dataclass(frozen=True, slots=True)
class GroupTerm:
    """One class of a portfolio-level target: what counts toward it. Issue #36.

    Its value after the trades is its share of each account's holdings, plus
    every account's cash where it is the cash class, plus what no trade can
    change; its distance is how far that is from :attr:`target`.
    """

    name: str
    #: Its target value, in dollars.
    target: Decimal
    #: (account index, asset) to the share of that asset's value counted
    #: here: 1 for an asset wholly in the class, a stated weight for a blend.
    members: Mapping[tuple[int, str], Decimal]
    #: Every account's cash, receivables included, counts here: the cash class.
    holds_cash: bool = False
    #: What the trades cannot change: accounts not traded, what is held out,
    #: accrued interest beside its bond, and less any cash to be raised.
    fixed: Decimal = Decimal(0)
    #: How far its value may rise through the trades, net of what they sell
    #: of it, in dollars: between nothing and this. None for no bound. A class
    #: inside its band is bounded so: it is never reduced, and is raised only
    #: to its target. Where its holdings may be sold (to relocate them, issue
    #: #36), what is sold in one account is bought back in another.
    most_bought: Decimal | None = None


@dataclass(frozen=True, slots=True)
class TaxModel:
    """Everything the solve is given, in `Decimal`."""

    accounts: tuple[AccountTerms, ...]
    lots: tuple[LotTerm, ...]
    #: Each asset's value per unit at the proposal's price.
    unit_values: Mapping[str, Decimal]
    #: A loss asset, and the assets a loss sale of it excludes buying.
    conflicts: Mapping[str, frozenset[str]]
    #: λ: the tax worth paying to move one dollar to the target.
    tax_per_dollar_moved: Decimal
    #: A penalty per dollar traded, in the solve only.
    cost_per_dollar: Decimal
    #: The portfolio's value. A model over nothing is refused; the objective
    #: is in dollars, not divided by it (ADR 0061, the tax model's scale).
    scale: Decimal
    #: A portfolio-level target's classes. Given, they replace each account's
    #: own targets, which are then empty.
    groups: tuple[GroupTerm, ...] = ()
    #: (account index, asset) to the tax a dollar of it held after the trades
    #: is expected to owe on its distributions, over the horizon asked for:
    #: asset location. Absent, nothing is drawn by where an asset is held.
    drag: Mapping[tuple[int, str], Decimal] = field(default_factory=dict)
    #: The least dollars a trade may be, by account and asset; None for none.
    min_trade: Decimal | None = None
    #: The least dollars a holding the trades touch may end at, unless nothing.
    min_position: Decimal | None = None
    #: The most assets each account may end holding, cash not counted.
    max_holdings: int | None = None


@dataclass(frozen=True, slots=True)
class TaxSolution:
    """The solve's quantities, as `Decimal`, and what produced them."""

    #: Lot name to units sold; only lots something is sold from.
    sold: dict[str, Decimal]
    #: (account index, asset) to units bought; only what is bought.
    bought: dict[tuple[int, str], Decimal]
    #: Loss assets whose losses the solve chose to harvest, so not buy.
    harvested: frozenset[str]
    #: Loss assets whose binary chose buying, so their losses stay unsold.
    deferred: frozenset[str]
    #: The objective at the solution, in dollars, to two significant figures.
    objective: Decimal
    #: The solve's own tax, from its returned point, in dollars.
    tax: Decimal
    #: The solve's own dollars off target, from its returned point.
    distance: Decimal
    solved: Solved
    #: The solve's own drag over the horizon, from its returned point: zero
    #: without :attr:`TaxModel.drag`.
    drag: Decimal = Decimal(0)


def _vector(values: Sequence[Decimal], what: str) -> Array:
    return np.array(
        [_float(v, what=what) for v in values],
        dtype=np.float64,  # no-float: allow -- the solver's own array type
    )


def _scalar(value: Decimal, what: str) -> float:  # no-float: allow -- the solver's input
    return _float(value, what=what)


def _read(value: Any) -> Decimal:
    """One number from the solver, exactly as it returned it."""
    number = float(value)  # no-float: allow -- read from the solver, converted once
    exact = Decimal(number)
    if not exact.is_finite():
        raise ValidationError(
            f"the solver returned {number!r}",
            code=E_OPT_UNCONVERGED,
            remedy="A solve that returns a non-finite quantity is not reported.",
        )
    return exact


def _quantity(value: Any, *, whole: bool, most: Decimal, buying: bool, what: str) -> Decimal:
    """A solver's quantity as the ledger would hold it: whole, or to 1e-6.

    A whole quantity must come back within :data:`_INTEGRAL` of an integer.
    A fractional buy is floored, so it never spends more than the solve
    allowed; a fractional sale is rounded to the nearest 1e-6, never past
    what may be sold.
    """
    exact = _read(value)
    if whole:
        rounded = exact.quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
        if abs(exact - rounded) > _INTEGRAL:
            raise ValidationError(
                f"{what} came back as {exact:.9f}, not a whole number",
                code=E_OPT_UNCONVERGED,
                remedy="A whole-share account's quantity must be whole; nothing is rounded "
                "into one.",
            )
    else:
        rounded = exact.quantize(FRACTION, rounding=ROUND_FLOOR if buying else ROUND_HALF_EVEN)
    rounded = min(max(rounded, Decimal(0)), most)
    return Decimal(0) if rounded < FRACTION else rounded


class _Split:
    """A vector of variables, whole-unit entries integer, the rest continuous."""

    def __init__(self, whole: Sequence[bool], name: str) -> None:
        self.whole = [i for i, w in enumerate(whole) if w]
        self.part = [i for i, w in enumerate(whole) if not w]
        self.integer = (
            cp.Variable(len(self.whole), integer=True, name=f"{name}_whole")
            if (self.whole)
            else None
        )
        self.continuous = (
            cp.Variable(len(self.part), name=f"{name}_part") if self.part else None
        )
        self.size = len(whole)
        # x = P_w @ integer + P_c @ continuous, in the original order.
        terms: list[Any] = []
        if self.integer is not None:
            terms.append(_placement(self.whole, self.size) @ self.integer)
        if self.continuous is not None:
            terms.append(_placement(self.part, self.size) @ self.continuous)
        self.x: Any = sum(terms[1:], terms[0]) if terms else None

    def values(self) -> list[Any]:
        found: list[Any] = [0.0] * self.size  # no-float: allow -- read back from the solver
        if self.integer is not None:
            for i, value in zip(self.whole, np.atleast_1d(_values(self.integer)), strict=True):
                found[i] = value
        if self.continuous is not None:
            for i, value in zip(
                self.part, np.atleast_1d(_values(self.continuous)), strict=True
            ):
                found[i] = value
        return found


def _values(variable: Any) -> Any:
    """A solved variable's values: an array, read back as the solver left them."""
    return np.asarray(variable.value)


def _placement(indices: Sequence[int], size: int) -> Array:
    matrix = np.zeros((size, len(indices)))
    for column, row in enumerate(indices):
        matrix[row, column] = 1.0  # no-float: allow -- a placement matrix
    return matrix


def _refuse(message: str, remedy: str) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy)


def solve_tax_model(model: TaxModel) -> TaxSolution:
    """Solve *model* with HiGHS and return its quantities, checked. ADR 0061 §5-§6.

    Raises:
        ValidationError: an input no solver can be given, or one of
            :func:`.program.solve`'s refusals.
    """
    if model.scale <= 0:
        raise _refuse(
            f"the portfolio's value is {model.scale}: there is nothing to optimize",
            "A proposal moves the value a portfolio holds.",
        )
    lots, accounts = model.lots, model.accounts
    unit = {a: _scalar(v, f"the unit value of {a}") for a, v in model.unit_values.items()}

    sells = _Split([accounts[t.account].whole for t in lots], "sell") if lots else None
    # An excluded buy keeps its variable, bounded at zero, so a book with
    # nothing open to it still solves, to no trade, and says so.
    buys_index = [
        (i, asset) for i, account in enumerate(accounts) for asset in sorted(account.buyable)
    ]
    buys = _Split([accounts[i].whole for i, _ in buys_index], "buy") if buys_index else None
    if sells is None and buys is None:
        raise _refuse(
            "no account holds anything to sell or may buy anything",
            "A proposal needs a holding or a target asset to trade.",
        )

    constraints: dict[str, Any] = {}
    sell_values = np.array([unit[t.asset] for t in lots])
    buy_values = np.array([unit[asset] for _, asset in buys_index])
    if sells is not None:
        most = _vector([t.sellable for t in lots], "a lot's sellable units")
        constraints["no lot sold below zero"] = sells.x >= 0
        constraints["no lot sold beyond what it holds"] = sells.x <= most
    if buys is not None:
        most_buy = _vector(
            [accounts[i].buyable[a] for i, a in buys_index], "a buy's most units"
        )
        constraints["no buy below zero"] = buys.x >= 0
        constraints["no buy beyond its bound"] = buys.x <= most_buy

    if model.groups and any(a.targets for a in accounts):
        raise _refuse(
            "a model is given each account's targets and a portfolio's groups",
            "The distance is measured one way: by account, or by group.",
        )

    def held(i: int, asset: str) -> float:  # no-float: allow -- the solver's arithmetic
        return sum(
            (
                _scalar(t.quantity, "a lot's units")
                for t in lots
                if t.account == i and t.asset == asset
            ),
            start=0.0,  # no-float: allow -- the solver's arithmetic
        )

    def bought_value(i: int, asset: str) -> Any:
        found: Any = _NOTHING
        if buys is not None:
            for k, (j, a) in enumerate(buys_index):
                if j == i and a == asset:
                    found = found + buy_values[k] * buys.x[k]
        return found

    def sold_value(i: int, asset: str) -> Any:
        found: Any = _NOTHING
        if sells is not None:
            for k, t in enumerate(lots):
                if t.account == i and t.asset == asset:
                    found = found + sell_values[k] * sells.x[k]
        return found

    def units_after(i: int, asset: str) -> Any:
        """The units of *asset* account *i* holds after the trades."""
        found: Any = cp.Constant(held(i, asset))
        if sells is not None:
            for k, t in enumerate(lots):
                if t.account == i and t.asset == asset:
                    found = found - sells.x[k]
        if buys is not None:
            for k, (j, a) in enumerate(buys_index):
                if j == i and a == asset:
                    found = found + buys.x[k]
        return found

    def asset_value(i: int, asset: str) -> Any:
        """The value of *asset* in account *i* after the trades: now - sold + bought."""
        value: Any = cp.Constant(held(i, asset) * unit[asset])
        return value - sold_value(i, asset) + bought_value(i, asset)

    # Each account's cash after its trades, never below its floor.
    cash_after: list[Any] = []
    for i, account in enumerate(accounts):
        mine = [k for k, t in enumerate(lots) if t.account == i]
        mine_buys = [k for k, (j, _) in enumerate(buys_index) if j == i]
        proceeds = (
            sum((sell_values[k] * sells.x[k] for k in mine), start=_NOTHING)
            if sells is not None and mine
            else _NOTHING
        )
        spent = (
            sum((buy_values[k] * buys.x[k] for k in mine_buys), start=_NOTHING)
            if buys is not None and mine_buys
            else _NOTHING
        )
        cash = _scalar(account.cash, f"{account.name}'s cash")
        floor = _scalar(account.cash_floor, f"{account.name}'s cash floor")
        constraints[f"{account.name}: cash after its trades at least its floor"] = (
            cash + proceeds - spent >= floor
        )
        receivable = _scalar(account.receivable, f"{account.name}'s receivables")
        cash_after.append(cash + receivable + proceeds - spent)

    _integer_constraints(
        model,
        lots,
        buys_index,
        unit,
        constraints,
        held,
        sold_value,
        bought_value,
        asset_value,
        units_after,
    )

    distance_terms: list[Any] = []
    if model.groups:
        # One solve across the accounts: each class against its target.
        lines: list[Any] = []
        for group in model.groups:
            value: Any = cp.Constant(_scalar(group.fixed, f"{group.name}'s fixed value"))
            rise: Any = _NOTHING
            for (i, asset), share in sorted(group.members.items()):
                weight = _scalar(share, f"{group.name}'s share of {asset}")
                value = value + weight * asset_value(i, asset)
                rise = rise + weight * (bought_value(i, asset) - sold_value(i, asset))
            if group.holds_cash:
                for after in cash_after:
                    value = value + after
            lines.append(value - _scalar(group.target, f"{group.name}'s target"))
            if group.most_bought is not None:
                constraints[f"{group.name}: bought only to its target"] = rise <= _scalar(
                    group.most_bought, f"{group.name}'s most bought"
                )
                constraints[f"{group.name}: never reduced"] = rise >= 0
        gap = cp.Variable(len(lines), nonneg=True, name="off")
        stacked = hstack(lines)
        constraints["off target, above"] = gap >= stacked
        constraints["off target, below"] = gap >= -stacked
        distance_terms.append(0.5 * total_of(gap))  # no-float: allow -- half the gross
    for i, account in enumerate(accounts):
        if model.groups:
            break
        # Each account's lines: value after = now - sold + bought, against target.
        assets = sorted(
            (set(account.targets) | {t.asset for t in lots if t.account == i}) - {CASH}
        )
        lines = [
            asset_value(i, asset)
            - _scalar(account.targets.get(asset, Decimal(0)), f"{account.name} {asset}")
            for asset in assets
        ]
        cash_target = _scalar(account.targets.get(CASH, Decimal(0)), f"{account.name} cash")
        lines.append(cash_after[i] - cash_target)
        gap = cp.Variable(len(lines), nonneg=True, name=f"off_{i}")
        stacked = hstack(lines)
        constraints[f"{account.name}: off target, above"] = gap >= stacked
        constraints[f"{account.name}: off target, below"] = gap >= -stacked
        distance_terms.append(0.5 * total_of(gap))  # no-float: allow -- half the gross

    # Wash-sale exclusion: harvest a loss asset, or buy what it would wash.
    binaries: dict[str, Any] = {}
    for loss in sorted(model.conflicts):
        losses = [
            k for k, t in enumerate(lots) if t.asset == loss and t.is_loss and t.sellable > 0
        ]
        washers = [
            k for k, (_, asset) in enumerate(buys_index) if asset in model.conflicts[loss]
        ]
        if not losses or not washers or sells is None or buys is None:
            continue
        harvest = cp.Variable(boolean=True, name=f"harvest_{loss}")
        binaries[loss] = harvest
        for k in losses:
            constraints[f"wash: {lots[k].name} sold only if {loss} is harvested"] = (
                sells.x[k] <= _scalar(lots[k].sellable, "a lot's sellable units") * harvest
            )
        for k in washers:
            i, asset = buys_index[k]
            bound = _scalar(accounts[i].buyable[asset], "a buy's most units")
            constraints[
                f"wash: {accounts[i].name} buys {asset} only if {loss} is not harvested"
            ] = buys.x[k] <= bound * (1 - harvest)

    lam = _scalar(model.tax_per_dollar_moved, "--tax-per-dollar-moved")
    per_dollar = _scalar(model.cost_per_dollar + TIE_BREAK, "the cost per dollar traded")
    distance = sum(distance_terms[1:], distance_terms[0])
    tax: Any = _NOTHING
    traded: Any = _NOTHING
    if sells is not None:
        tax = _vector([t.tax_per_unit for t in lots], "a lot's tax per unit") @ sells.x
        traded = traded + sell_values @ sells.x
    if buys is not None:
        traded = traded + buy_values @ buys.x
    drag: Any = _NOTHING
    for (i, asset), per_dollar_held in sorted(model.drag.items()):
        if asset not in unit:
            raise _refuse(
                f"a drag is given for {asset}, which the model holds no value for",
                "Drag is given only for what the model trades.",
            )
        drag = drag + _scalar(per_dollar_held, f"the drag on {asset}") * asset_value(i, asset)
    # In dollars, not over the portfolio's value as §5 first had it: divided
    # by it, a dollar off target at λ = 0.05 costs 6.5e-8 on a $386,666 book,
    # under HiGHS's own tolerances of 1e-7, and its presolve then returned a
    # point worse than not trading, as optimal. In dollars those tolerances
    # are a ten-thousandth of a cent.
    objective = lam * distance + tax + drag + per_dollar * traded
    program = Program(objective=cp.Minimize(objective), constraints=constraints)
    solved = solve(program, solver=SolverName.HIGHS)
    _check_against_standing(model, _read(objective.value))

    sold: dict[str, Decimal] = {}
    if sells is not None:
        for t, value in zip(lots, sells.values(), strict=True):
            q = _quantity(
                value,
                whole=accounts[t.account].whole,
                most=t.sellable,
                buying=False,
                what=f"the units sold from {t.name}",
            )
            if q > 0:
                sold[t.name] = q
    bought: dict[tuple[int, str], Decimal] = {}
    if buys is not None:
        for (i, asset), value in zip(buys_index, buys.values(), strict=True):
            q = _quantity(
                value,
                whole=accounts[i].whole,
                most=accounts[i].buyable[asset],
                buying=True,
                what=f"{accounts[i].name}'s units of {asset}",
            )
            if q > 0:
                bought[(i, asset)] = q
    harvested = frozenset(a for a, y in binaries.items() if _read(y.value) > Decimal("0.5"))
    return TaxSolution(
        sold=sold,
        bought=bought,
        harvested=harvested,
        deferred=frozenset(binaries) - harvested,
        objective=_figures(_read(objective.value)),
        tax=_read(tax.value),
        distance=_read(distance.value),
        solved=solved,
        drag=_read(drag.value),
    )


def standing_objective(model: TaxModel) -> Decimal | None:
    """The objective of not trading, in `Decimal`; None where not trading breaks a constraint.

    Worked here from the model's own inputs, not from the solver: λ times the
    dollars off target the book stands at, plus its drag. Not trading pays no
    tax, trades nothing and so costs nothing. It breaks a constraint only where
    an account's cash is already under its floor (cash to be raised), a class
    is bounded below nothing, or an account already holds more than
    :attr:`TaxModel.max_holdings`.
    """
    accounts = model.accounts
    held: dict[tuple[int, str], Decimal] = {}
    for t in model.lots:
        held[(t.account, t.asset)] = held.get((t.account, t.asset), Decimal(0)) + t.quantity
    if any(a.cash < a.cash_floor for a in accounts):
        return None
    if any(g.most_bought is not None and g.most_bought < 0 for g in model.groups):
        return None
    if model.max_holdings is not None:
        for i, account in enumerate(accounts):
            holding = sum(1 for (j, _), units in held.items() if j == i and units > 0)
            if holding + account.fixed_holdings > model.max_holdings:
                return None

    def value(i: int, asset: str) -> Decimal:
        return held.get((i, asset), Decimal(0)) * model.unit_values[asset]

    lines: list[Decimal] = []
    if model.groups:
        cash = sum((a.cash + a.receivable for a in accounts), Decimal(0))
        for group in model.groups:
            total = group.fixed + sum(
                (share * value(i, asset) for (i, asset), share in group.members.items()),
                Decimal(0),
            )
            lines.append(total + (cash if group.holds_cash else Decimal(0)) - group.target)
    else:
        for i, account in enumerate(accounts):
            assets = (set(account.targets) | {a for (j, a) in held if j == i}) - {CASH}
            lines.extend(
                value(i, asset) - account.targets.get(asset, Decimal(0)) for asset in assets
            )
            lines.append(
                account.cash + account.receivable - account.targets.get(CASH, Decimal(0))
            )
    distance = sum((abs(line) for line in lines), Decimal(0)) / 2
    drag = sum(
        (per_dollar * value(i, asset) for (i, asset), per_dollar in model.drag.items()),
        Decimal(0),
    )
    return model.tax_per_dollar_moved * distance + drag


def _check_against_standing(model: TaxModel, found: Decimal) -> None:
    """Refuse a solve whose objective is worse than not trading. ADR 0061 §6.

    Where not trading is allowed, the optimum is never above it, and a solve
    HiGHS finished honestly is within its gap of the optimum. This is checked
    against the model's own inputs, not the solver's bound, so it holds even
    where the bound is wrong.
    """
    standing = standing_objective(model)
    if standing is None:
        return
    if found - standing > mip_allowance(standing):
        raise ValidationError(
            f"the solve's objective, {found:.2f}, is worse than not trading's, "
            f"{standing:.2f}, though the solver called it optimal",
            code=E_OPT_NOT_OPTIMAL,
            remedy="No trades are proposed that are worse than not trading. It is a defect "
            "in the solve; report it with the inputs.",
            objective=str(_figures(found)),
            standing=str(_figures(standing)),
            allowance=str(mip_allowance(standing)),
        )


def _integer_constraints(
    model: TaxModel,
    lots: Sequence[LotTerm],
    buys_index: Sequence[tuple[int, str]],
    unit: Mapping[str, float],  # no-float: allow -- the solver's unit values
    constraints: dict[str, Any],
    held: Any,
    sold_value: Any,
    bought_value: Any,
    asset_value: Any,
    units_after: Any,
) -> None:
    """Minimum trade, minimum position and cardinality, as binaries. Issue #36."""
    if model.min_trade is None and model.min_position is None and model.max_holdings is None:
        return
    for name, value in (
        ("--min-trade", model.min_trade),
        ("--min-position", model.min_position),
    ):
        if value is not None and value <= 0:
            raise _refuse(f"{name} must be more than 0, got {value}", "It is in dollars.")
    if model.max_holdings is not None and model.max_holdings < 1:
        raise _refuse(
            f"--max-holdings must be at least 1, got {model.max_holdings}",
            "It is the most instruments an account may hold.",
        )
    accounts = model.accounts
    pairs = sorted({(t.account, t.asset) for t in lots} | set(buys_index))
    count: dict[int, Any] = {}
    for i, asset in pairs:
        account = accounts[i]
        label = f"{account.name}: {asset}"
        margin = (
            0.0  # no-float: allow -- whole shares round nothing away
            if account.whole
            else unit[asset] * _scalar(FRACTION, "a fraction")
        )
        sold_most = sum(
            (
                _scalar(t.sellable, "a lot's sellable units") * unit[asset]
                for t in lots
                if t.account == i and t.asset == asset
            ),
            start=0.0,  # no-float: allow -- the solver's arithmetic
        )
        buy_most = (
            _scalar(account.buyable[asset], "a buy's most units") * unit[asset]
            if asset in account.buyable
            else 0.0  # no-float: allow -- the solver's arithmetic
        )
        now = held(i, asset)
        flags: list[Any] = []
        if model.min_trade is not None or model.min_position is not None:
            least = (
                _scalar(model.min_trade, "--min-trade") + margin
                if model.min_trade is not None
                else 0.0  # no-float: allow -- no minimum
            )
            for side, most, value in (
                ("sold", sold_most, sold_value(i, asset)),
                ("bought", buy_most, bought_value(i, asset)),
            ):
                if most <= 0:
                    continue
                flag = cp.Variable(boolean=True, name=f"{side}_{i}_{asset}")
                constraints[f"{label} {side} only if chosen"] = value <= most * flag
                if least > 0:
                    constraints[f"{label} {side}, if at all, at least the minimum"] = (
                        value >= least * flag
                    )
                flags.append(flag)
            if len(flags) == 2:
                constraints[f"{label} bought or sold, not both"] = flags[0] + flags[1] <= 1
        if model.min_position is None and model.max_holdings is None:
            continue
        # Counted by units, not value: a holding valued at nothing is held.
        cap = now + (
            _scalar(account.buyable[asset], "a buy's most units")
            if asset in account.buyable
            else 0.0  # no-float: allow -- the solver's arithmetic
        )
        if cap <= 0:
            continue
        holds = cp.Variable(boolean=True, name=f"holds_{i}_{asset}")
        constraints[f"{label} held only if counted"] = units_after(i, asset) <= cap * holds
        after = asset_value(i, asset)
        if model.min_position is not None and flags:
            least = _scalar(model.min_position, "--min-position") + margin
            touched = sum(flags[1:], flags[0])
            # Traded, it ends at nothing or at least the minimum; untouched,
            # the bound falls away.
            constraints[f"{label}, traded, ends at nothing or at least the minimum"] = (
                after >= least * holds - least * (1 - touched)
            )
        count[i] = holds if i not in count else count[i] + holds
    if model.max_holdings is not None:
        for i, account in enumerate(accounts):
            if account.fixed_holdings > model.max_holdings:
                raise _refuse(
                    f"{account.name} holds {account.fixed_holdings} instruments the model "
                    f"cannot trade, more than --max-holdings {model.max_holdings}",
                    "Allow more holdings, or trade what is held out.",
                )
            if i in count:
                constraints[f"{account.name}: at most {model.max_holdings} holdings"] = (
                    count[i] + account.fixed_holdings <= model.max_holdings
                )


def _figures(value: Decimal) -> Decimal:
    """A solver's figure to two significant figures (ADR 0061 §7)."""
    return Decimal(0) if value.is_zero() else Decimal(f"{value:.1e}")
