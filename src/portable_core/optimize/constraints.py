"""Constraints: hard, named, recorded with every parameter. ADR 0061 §4, issue #17.

Each constraint is a frozen spec over the assets by label, with `Decimal`
parameters. A spec turns into :class:`Row` s, one scalar condition each, so a
solve can name the row it broke, an infeasible set can be relaxed row by row
to find the conflict, and the result can say which rows were active.

* :class:`Budget`: the weights sum to a total, 1 fully invested or 0
  dollar-neutral.
* :class:`Box`: per-asset bounds, long-only by default.
* :class:`Group`: a cap or a floor on a named group, an asset class or a
  sector, each member counted at its share.
* :class:`Turnover`: a cap on one-way turnover, half the sum of every weight's
  change, cash included: the fraction of the book bought, which equals the
  fraction sold (the owner's choice, ADR 0061's as-built section for #17).
* :class:`TrackingError`: a cap on the annualized tracking error against a
  benchmark's weights.
* :class:`NoTradeBand`: an asset within the band of its target is held where
  it is; one outside must end inside the band.
* :class:`CvarLimit`: a cap on the one-month CVaR over the request's scenario
  set, at its confidence (#90, part 2).

None is a soft penalty. A budget and a long-only box apply unless a set
states its own, and the resolved set says which were defaults.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final

import numpy as np
from cvxpy.atoms.affine.sum import sum as total_of
from cvxpy.atoms.norm import norm

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.blocks import cvar, cvar_of
from portable_core.optimize.convert import Array, to_vector

__all__ = [
    "ACTIVE_TOLERANCE",
    "Box",
    "Budget",
    "Context",
    "CvarLimit",
    "Group",
    "NoTradeBand",
    "Row",
    "Sense",
    "Spec",
    "TrackingError",
    "Turnover",
    "resolve",
]

#: How close an inequality's value may be to its bound and still be read as
#: binding at the solution, in the row's own units.
ACTIVE_TOLERANCE: Final = Decimal("1E-6")

_ZERO = Decimal(0)
_ONE = Decimal(1)


def _refuse(message: str, *, remedy: str, **context: Any) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


class Sense(enum.StrEnum):
    LE = "<="
    GE = ">="
    EQ = "=="


@dataclass(frozen=True, slots=True)
class Row:
    """One scalar condition: ``expression sense bound``.

    A row whose expression needs variables of its own (CVaR's) carries the
    constraints that define them in *auxiliary*, which hold whenever the row
    does and are never relaxed. Where the expression's value at a solution is
    not the quantity itself (CVaR's, held under a limit, is only an upper
    bound), *measure* gives the quantity exactly from the weights.
    """

    label: str
    expression: Any  # a CVXPY scalar expression of the weights
    sense: Sense
    bound: Decimal
    auxiliary: tuple[Any, ...] = ()
    measure: Callable[[Array], Any] | None = None

    def constraint(self, slack: Any = None) -> list[Any]:
        """The CVXPY constraint, relaxed by a nonnegative *slack* when given."""
        bound = float(self.bound)  # no-float: allow -- the solver's bound
        give = 0 if slack is None else slack
        if self.sense is Sense.LE:
            main = [self.expression <= bound + give]
        elif self.sense is Sense.GE:
            main = [self.expression >= bound - give]
        elif slack is None:
            main = [self.expression == bound]
        else:
            main = [self.expression <= bound + give, self.expression >= bound - give]
        return [*main, *self.auxiliary]

    def value(self, weights_found: Array) -> Any:
        """The row's quantity at *weights_found*: its measure, else its expression's value."""
        return self.expression.value if self.measure is None else self.measure(weights_found)


@dataclass(frozen=True, slots=True, eq=False)
class Context:
    """What a spec may need to build its rows, beyond the weights."""

    assets: tuple[str, ...]
    #: The annualized covariance, as checked by :func:`to_covariance`.
    covariance: Array | None = field(default=None, repr=False)
    #: The book's current weights, in asset order.
    current: tuple[Decimal, ...] | None = None
    #: Monthly return scenarios, one row each, one column per asset in order.
    scenarios: Array | None = field(default=None, repr=False)

    def index(self, label: str, *, what: str) -> int:
        try:
            return self.assets.index(label)
        except ValueError:
            raise _refuse(
                f"{what} names {label}, which is not an asset of the book",
                remedy="Name the book's assets only, as the book labels them.",
                asset=label,
            ) from None

    def require_current(self, what: str) -> tuple[Decimal, ...]:
        if self.current is None:
            raise _refuse(
                f"{what} is measured from the current weights, and none were given",
                remedy="Optimize from a book: its weights are the current ones.",
            )
        return self.current

    def aligned(self, values: Mapping[str, Decimal], *, what: str) -> tuple[Decimal, ...]:
        """*values* in asset order, refused unless they name every asset and no other."""
        missing = [a for a in self.assets if a not in values]
        extra = sorted(set(values) - set(self.assets))
        if missing or extra:
            raise _refuse(
                f"{what} does not give one value per asset of the book",
                remedy="Give a value for every asset of the book (0 for one it omits).",
                missing=missing,
                extra=extra,
            )
        return tuple(values[a] for a in self.assets)


class Spec:
    """A constraint: a name, a kind, its parameters, and the rows it builds.

    Compared and hashed by identity: two specs with the same parameters are
    still two constraints, and a mapping of weights is not hashable.
    """

    name: str
    kind: str
    #: True for the budget and long-only box applied because none was stated.
    default: bool

    def parameters(self) -> tuple[tuple[str, str], ...]:
        raise NotImplementedError

    def rows(self, w: Any, context: Context) -> list[Row]:
        raise NotImplementedError


def _text(value: Decimal | None) -> str:
    return "none" if value is None else str(value)


# ── budget and box ───────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, eq=False)
class Budget(Spec):
    """The weights sum to *total*: 1 fully invested, 0 dollar-neutral."""

    total: Decimal = _ONE
    name: str = "budget"
    default: bool = False
    kind: str = field(default="budget", init=False)

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (("total", str(self.total)),)

    def rows(self, w: Any, context: Context) -> list[Row]:  # noqa: ARG002 -- the interface
        return [Row(f"{self.name}: sum = {self.total}", total_of(w), Sense.EQ, self.total)]


@dataclass(frozen=True, slots=True, eq=False)
class Box(Spec):
    """Per-asset bounds. Long-only (a floor of 0) unless a lower bound says otherwise."""

    #: The floor for an asset not in *lower*; None for no floor.
    default_lower: Decimal | None = _ZERO
    #: The cap for an asset not in *upper*; None for no cap.
    default_upper: Decimal | None = None
    lower: Mapping[str, Decimal] = field(default_factory=dict)
    upper: Mapping[str, Decimal] = field(default_factory=dict)
    name: str = "box"
    default: bool = False
    kind: str = field(default="box", init=False)

    def parameters(self) -> tuple[tuple[str, str], ...]:
        out = [
            ("default_lower", _text(self.default_lower)),
            ("default_upper", _text(self.default_upper)),
        ]
        out += [(f"lower.{a}", str(v)) for a, v in sorted(self.lower.items())]
        out += [(f"upper.{a}", str(v)) for a, v in sorted(self.upper.items())]
        return tuple(out)

    def rows(self, w: Any, context: Context) -> list[Row]:
        for label in (*self.lower, *self.upper):
            context.index(label, what=f"the box {self.name!r}")
        rows = []
        for i, asset in enumerate(context.assets):
            low = self.lower.get(asset, self.default_lower)
            high = self.upper.get(asset, self.default_upper)
            if low is not None and high is not None and low > high:
                raise _refuse(
                    f"{asset}'s floor {low} is above its cap {high}",
                    remedy="A box's floor is at most its cap.",
                    asset=asset,
                )
            if low is not None:
                rows.append(Row(f"{self.name}: {asset} >= {low}", w[i], Sense.GE, low))
            if high is not None:
                rows.append(Row(f"{self.name}: {asset} <= {high}", w[i], Sense.LE, high))
        return rows


# ── group ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, eq=False)
class Group(Spec):
    """A floor or a cap on a group's weight: each member counted at its share.

    A member's share is 1, or its part of an asset class it is split across
    (ADR 0048). *basis* says where the membership came from.
    """

    name: str
    members: Mapping[str, Decimal]
    upper: Decimal | None = None
    lower: Decimal | None = None
    basis: str = "named"
    default: bool = False
    kind: str = field(default="group", init=False)

    def parameters(self) -> tuple[tuple[str, str], ...]:
        out = [
            ("basis", self.basis),
            ("lower", _text(self.lower)),
            ("upper", _text(self.upper)),
        ]
        out += [(f"member.{a}", str(s)) for a, s in sorted(self.members.items())]
        return tuple(out)

    def rows(self, w: Any, context: Context) -> list[Row]:
        if self.upper is None and self.lower is None:
            raise _refuse(
                f"the group {self.name!r} has neither a floor nor a cap",
                remedy="A group constraint states a lower bound, an upper bound, or both.",
            )
        if not self.members:
            raise _refuse(
                f"the group {self.name!r} has no member in the book",
                remedy="A cap on nothing constrains nothing: check the group's definition.",
            )
        for label, share in self.members.items():
            if not _ZERO < share <= _ONE:
                raise _refuse(
                    f"{label}'s share of the group {self.name!r} is {share}",
                    remedy="A member's share is more than 0 and at most 1.",
                )
        shares = [_ZERO] * len(context.assets)
        for label, share in self.members.items():
            shares[context.index(label, what=f"the group {self.name!r}")] = share
        exposure = to_vector(shares, what="a group share") @ w
        rows = []
        if self.lower is not None:
            rows.append(
                Row(f"{self.name}: weight >= {self.lower}", exposure, Sense.GE, self.lower)
            )
        if self.upper is not None:
            rows.append(
                Row(f"{self.name}: weight <= {self.upper}", exposure, Sense.LE, self.upper)
            )
        return rows


# ── turnover ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, eq=False)
class Turnover(Spec):
    """One-way turnover, 1/2 x sum |w - current|, at most *cap*. Cash is an asset."""

    cap: Decimal
    name: str = "turnover"
    default: bool = False
    kind: str = field(default="turnover", init=False)

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (("cap", str(self.cap)), ("measure", "one-way: 1/2 x sum |change|"))

    def rows(self, w: Any, context: Context) -> list[Row]:
        if self.cap < 0:
            raise _refuse(f"a turnover cap of {self.cap}", remedy="A cap of 0 or more.")
        current = to_vector(context.require_current("turnover"), what="a current weight")
        traded = norm(w - current, 1) / 2
        return [Row(f"{self.name}: one-way <= {self.cap}", traded, Sense.LE, self.cap)]


# ── tracking error ───────────────────────────────────────────────────────────


def _root(covariance: Array) -> Array:
    """L with L'L = covariance: so ||L x|| is the risk of x, in its own units."""
    values, vectors = np.linalg.eigh(covariance)
    root: Array = np.diag(np.sqrt(np.clip(values, 0, None))) @ vectors.T
    return root


@dataclass(frozen=True, slots=True, eq=False)
class TrackingError(Spec):
    """Annualized tracking error against *benchmark*'s weights, at most *cap*."""

    cap: Decimal
    benchmark: Mapping[str, Decimal]
    #: Where the benchmark's weights were read from, and as of when.
    source: str
    name: str = "tracking_error"
    default: bool = False
    kind: str = field(default="tracking_error", init=False)

    def parameters(self) -> tuple[tuple[str, str], ...]:
        out = [("cap", str(self.cap)), ("source", self.source), ("annualized", "true")]
        out += [(f"benchmark.{a}", str(v)) for a, v in sorted(self.benchmark.items())]
        return tuple(out)

    def rows(self, w: Any, context: Context) -> list[Row]:
        if self.cap <= 0:
            raise _refuse(
                f"a tracking-error cap of {self.cap}",
                remedy="A cap above 0: at 0 the only answer is the benchmark itself.",
            )
        if context.covariance is None:
            raise _refuse(
                "tracking error is measured with a covariance, and none was given",
                remedy="Estimate the covariance of the book's assets first.",
            )
        b = to_vector(
            context.aligned(self.benchmark, what=f"the benchmark of {self.name!r}"),
            what="a benchmark weight",
        )
        active_risk = norm(_root(context.covariance) @ (w - b), 2)
        return [Row(f"{self.name}: annualized <= {self.cap}", active_risk, Sense.LE, self.cap)]


# ── CVaR ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, eq=False)
class CvarLimit(Spec):
    """The one-month CVaR at *confidence*, over the request's scenarios, at most *cap*.

    A loss is a negative return, so a cap of 0.08 is an average loss of 8%
    in the worst ``1 - confidence`` of the months. It is the exact
    Rockafellar-Uryasev program, never a normal approximation: without
    scenarios it is refused.
    """

    cap: Decimal
    confidence: Decimal
    name: str = "cvar"
    default: bool = False
    kind: str = field(default="cvar", init=False)

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (
            ("cap", str(self.cap)),
            ("confidence", str(self.confidence)),
            ("horizon", "monthly"),
        )

    def rows(self, w: Any, context: Context) -> list[Row]:
        if context.scenarios is None:
            raise _refuse(
                f"the constraint {self.name!r} caps CVaR, which is measured over scenarios, "
                "and none were given",
                remedy="Name a scenario set: historical, block_bootstrap or monte_carlo. "
                "CVaR is never approximated from a covariance.",
            )
        block = cvar(w, context.scenarios, self.confidence)
        returns = context.scenarios
        found = block.tail
        return [
            Row(
                f"{self.name}: monthly CVaR at {self.confidence} <= {self.cap}",
                block.expression,
                Sense.LE,
                self.cap,
                auxiliary=block.constraints,
                measure=lambda weights_found: cvar_of(weights_found, returns, found),
            )
        ]


# ── no-trade band ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, eq=False)
class NoTradeBand(Spec):
    """Each asset within *width* of its target is not traded; one outside ends inside.

    Decided from the current weights before the solve, so the program stays
    convex. The result reports each asset's achieved weight beside its target.
    """

    width: Decimal
    targets: Mapping[str, Decimal]
    source: str
    name: str = "no_trade_band"
    default: bool = False
    kind: str = field(default="no_trade_band", init=False)

    def parameters(self) -> tuple[tuple[str, str], ...]:
        out = [("width", str(self.width)), ("source", self.source)]
        out += [(f"target.{a}", str(v)) for a, v in sorted(self.targets.items())]
        return tuple(out)

    def pinned(self, context: Context) -> tuple[bool, ...]:
        current = context.require_current("a no-trade band")
        targets = context.aligned(self.targets, what=f"the targets of {self.name!r}")
        return tuple(abs(c - t) <= self.width for c, t in zip(current, targets, strict=True))

    def rows(self, w: Any, context: Context) -> list[Row]:
        if self.width < 0:
            raise _refuse(f"a band of width {self.width}", remedy="A width of 0 or more.")
        current = context.require_current("a no-trade band")
        targets = context.aligned(self.targets, what=f"the targets of {self.name!r}")
        rows = []
        for i, (asset, held, target, pin) in enumerate(
            zip(context.assets, current, targets, self.pinned(context), strict=True)
        ):
            if pin:
                rows.append(Row(f"{self.name}: {asset} held at {held}", w[i], Sense.EQ, held))
                continue
            low, high = target - self.width, target + self.width
            rows.append(Row(f"{self.name}: {asset} >= {low}", w[i], Sense.GE, low))
            rows.append(Row(f"{self.name}: {asset} <= {high}", w[i], Sense.LE, high))
        return rows


# ── a set ────────────────────────────────────────────────────────────────────


def resolve(specs: Sequence[Spec]) -> tuple[Spec, ...]:
    """*specs* with the defaults a set does not override, each named once.

    A budget of 1 applies unless a budget is stated; a long-only box applies
    unless a box is stated. Each default says so on the result.
    """
    names = [s.name for s in specs]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise _refuse(
            f"{', '.join(twice)} names more than one constraint",
            remedy="Give each constraint its own name, so the result can say which held.",
            names=twice,
        )
    kinds = {s.kind for s in specs}
    defaults: list[Spec] = []
    if "budget" not in kinds:
        defaults.append(Budget(default=True))
    if "box" not in kinds:
        defaults.append(Box(default=True))
    return (*defaults, *specs)
