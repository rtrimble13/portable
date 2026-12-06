"""An optimization under constraints, and what it reports. ADR 0061 §4, §6; issue #17.

:func:`optimize` solves minimum variance or mean-variance under a resolved
constraint set and returns the weights beside everything needed to read
them: each constraint with its parameters and the rows active at the
solution, the turnover, and each no-trade band's achieved weights beside its
targets.

**An infeasible set is diagnosed, never defaulted.** It is solved again with a
nonnegative slack on every row, minimizing their sum, to show how far each
row would have to give; then a deletion filter finds a minimal set of rows
that cannot hold together, which the refusal names as the conflict. Neither
an empty result nor the unconstrained answer is ever returned.
"""

from __future__ import annotations

import enum
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any, Final

import cvxpy as cp
import numpy as np
from cvxpy.atoms.affine.sum import sum as total_of

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INFEASIBLE, E_OPT_INPUT, E_OPT_UNCONVERGED
from portable_core.optimize.blocks import normalized, variance, weights
from portable_core.optimize.constraints import (
    ACTIVE_TOLERANCE,
    Context,
    NoTradeBand,
    Row,
    Sense,
    Spec,
    resolve,
)
from portable_core.optimize.convert import Array, _float, to_covariance, to_vector, weights_from
from portable_core.optimize.program import FEASIBILITY_TOLERANCE, Program, Solved, solve

__all__ = [
    "BandLine",
    "Conditioning",
    "ConstraintRecord",
    "Objective",
    "Optimized",
    "RowRecord",
    "TurnoverReport",
    "optimize",
]

#: An eigenvalue of the risky assets' covariance below this share of the
#: largest is read as zero: the covariance is singular in that direction.
RANK_TOLERANCE: Final = Decimal("1E-10")

#: Slack below this is read as none: the row held without giving.
_SLACK_TOLERANCE: Final = FEASIBILITY_TOLERANCE


class Objective(enum.StrEnum):
    """What is optimized. More come with #90."""

    #: The least variance under the constraints.
    MINIMUM_VARIANCE = "minimum_variance"
    #: The most expected return less delta / 2 x variance, delta stated.
    MEAN_VARIANCE = "mean_variance"


@dataclass(frozen=True, slots=True)
class RowRecord:
    """One row of a constraint at the solution: its bound, its value, whether it binds."""

    label: str
    sense: str
    bound: Decimal
    value: Decimal
    active: bool


@dataclass(frozen=True, slots=True)
class ConstraintRecord:
    """A constraint as it was resolved and applied: what "why not X" is read from."""

    name: str
    kind: str
    default: bool
    parameters: tuple[tuple[str, str], ...]
    rows: tuple[RowRecord, ...]

    @property
    def active(self) -> bool:
        return any(row.active for row in self.rows)


@dataclass(frozen=True, slots=True)
class BandLine:
    """One asset under a no-trade band: the weight achieved, beside its target."""

    asset: str
    target: Decimal
    current: Decimal
    achieved: Decimal
    width: Decimal
    #: Within the band before the solve, so held where it was.
    held: bool

    @property
    def distance(self) -> Decimal:
        """How far the achieved weight is from the target: never read as met."""
        with _context():
            return self.achieved - self.target


@dataclass(frozen=True, slots=True)
class TurnoverReport:
    """How much the solution trades, against the current weights."""

    #: 1/2 x sum |change|, cash included: what a turnover cap holds.
    one_way: Decimal
    #: The securities bought and sold, cash left out, as fractions of the book.
    bought: Decimal
    sold: Decimal

    @property
    def rotation(self) -> Decimal:
        """min(bought, sold): rotation between securities, reported, never constrained."""
        return min(self.bought, self.sold)


@dataclass(frozen=True, slots=True)
class Conditioning:
    """How well the covariance pins the answer down: the diagnostic for a degenerate solve.

    Over the assets with variance, cash left out. A covariance of lower rank
    than that is singular: some mix of the assets has no variance at all, and
    more than one allocation may reach the same optimum. The solver returns
    one of them, which is reported, never presented as the only one.
    """

    #: The assets with variance.
    risky: int
    rank: int
    #: The largest eigenvalue over the smallest; None when singular.
    condition: Decimal | None

    @property
    def degenerate(self) -> bool:
        return self.rank < self.risky


@dataclass(frozen=True, slots=True)
class Optimized:
    """The weights, and everything that says how they were reached."""

    assets: tuple[str, ...]
    weights: tuple[Decimal, ...]
    objective: Objective
    objective_parameters: tuple[tuple[str, str], ...]
    solved: Solved
    constraints: tuple[ConstraintRecord, ...]
    turnover: TurnoverReport | None
    bands: tuple[BandLine, ...]
    conditioning: Conditioning

    @property
    def active(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.constraints if c.active)

    def weight(self, asset: str) -> Decimal:
        return self.weights[self.assets.index(asset)]


def _context() -> Any:
    return localcontext(PORTABLE_CONTEXT)


def _decimal(value: Any) -> Decimal:
    number = float(value)  # no-float: allow -- a value read from the solution
    return Decimal(0) if number == 0 else Decimal(repr(number))


# ── the rows ─────────────────────────────────────────────────────────────────


def _rows(specs: Sequence[Spec], w: Any, context: Context) -> list[tuple[Spec, Row]]:
    out: list[tuple[Spec, Row]] = []
    for spec in specs:
        out.extend((spec, row) for row in spec.rows(w, context))
    labels = [row.label for _, row in out]
    if len(set(labels)) != len(labels):
        twice = sorted({label for label in labels if labels.count(label) > 1})
        raise ValidationError(
            f"two constraints build the same row: {', '.join(twice)}",
            code=E_OPT_INPUT,
            remedy="Give each constraint its own name.",
        )
    return out


def _status(problem: Any) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        try:
            problem.solve(solver=cp.CLARABEL)
        except cp.error.SolverError as exc:
            raise ValidationError(
                f"the diagnosis of an infeasible set failed: {exc}",
                code=E_OPT_UNCONVERGED,
                remedy="Nothing is reported from a solve that failed.",
            ) from exc
    return str(problem.status)


def _feasible(rows: Sequence[Row]) -> bool:
    status = _status(cp.Problem(cp.Minimize(0), [c for row in rows for c in row.constraint()]))
    if status == cp.OPTIMAL:
        return True
    if status in (cp.INFEASIBLE, cp.INFEASIBLE_INACCURATE):
        return False
    raise ValidationError(
        f"a feasibility check stopped with status {status!r}",
        code=E_OPT_UNCONVERGED,
        remedy="The conflict could not be found with certainty, so none is named.",
    )


def _diagnose(rows: Sequence[tuple[Spec, Row]], count: int) -> ValidationError:
    """Why *rows* cannot all hold: the slack each needs, and a minimal conflicting set."""
    # 1. Elastic: how far each row would have to give, in total as little as possible.
    slacks = cp.Variable(len(rows), nonneg=True, name="slack")
    relaxed = [c for i, (_, row) in enumerate(rows) for c in row.constraint(slacks[i])]
    elastic = cp.Problem(cp.Minimize(total_of(slacks)), relaxed)
    status = _status(elastic)
    if status != cp.OPTIMAL:
        raise ValidationError(
            "the constraints cannot all hold, and relaxing them stopped with status "
            f"{status!r}",
            code=E_OPT_INFEASIBLE,
            remedy="Relax a constraint. No allocation is invented to satisfy them.",
        )
    given = slacks.value
    assert given is not None
    amounts = {row.label: _decimal(given[i]) for i, (_, row) in enumerate(rows)}
    needed = {label: amount for label, amount in amounts.items() if amount > _SLACK_TOLERANCE}

    # 2. A deletion filter: drop each constraint, then each row, that the
    # conflict does not need. What is left cannot hold, and every part of it
    # is needed for that.
    kept = list(rows)
    for spec in dict.fromkeys(s for s, _ in rows):
        trial = [(s, r) for s, r in kept if s is not spec]
        if trial and not _feasible([r for _, r in trial]):
            kept = trial
    for pair in list(kept):
        trial = [p for p in kept if p is not pair]
        if trial and not _feasible([r for _, r in trial]):
            kept = trial
    conflict = [row.label for _, row in kept]
    names = list(dict.fromkeys(spec.name for spec, _ in kept))
    return ValidationError(
        f"the constraints cannot all hold: {' and '.join(names)} conflict "
        f"({'; '.join(conflict)})",
        code=E_OPT_INFEASIBLE,
        remedy=(
            "Relax one of the conflicting constraints. Nothing is returned for an "
            "infeasible set: not an empty allocation, and not the unconstrained one."
        ),
        conflict=names,
        rows=conflict,
        slack={label: str(amount) for label, amount in needed.items()},
        assets=count,
    )


# ── the solve ────────────────────────────────────────────────────────────────


def optimize(
    assets: Sequence[str],
    covariance: Sequence[Sequence[Decimal]],
    constraints: Sequence[Spec] = (),
    *,
    objective: Objective,
    current: Mapping[str, Decimal] | None = None,
    expected: Sequence[Decimal] | None = None,
    risk_aversion: Decimal | None = None,
    cash: frozenset[str] = frozenset(),
) -> Optimized:
    """The weights that best meet *objective* under *constraints*, with their record.

    *covariance* and *expected* are annualized, in the order of *assets*.
    *current* is the book's weights, which turnover and bands are measured
    from. *cash* names the assets left out of the securities bought and sold.

    Raises:
        ValidationError: ``PT-E-OPT-INFEASIBLE`` naming the conflict, or any
            refusal of :func:`~portable_core.optimize.program.solve`.
    """
    labels = tuple(assets)
    sigma = to_covariance(covariance)
    if sigma.shape[0] != len(labels):
        raise ValidationError(
            f"{len(labels)} assets and a covariance of {sigma.shape[0]}",
            code=E_OPT_INPUT,
            remedy="One row and column of the covariance per asset, in the same order.",
        )
    context = Context(
        assets=labels,
        covariance=sigma,
        current=None
        if current is None
        else Context(labels).aligned(current, what="the current weights"),
    )
    specs = resolve(constraints)
    w = weights(len(labels))
    rows = _rows(specs, w, context)

    risk = variance(w, normalized(sigma))
    # The scale normalized() divides by, so the return term is divided alike.
    scale = float(np.mean(np.diag(sigma)))  # no-float: allow -- the solver's scale
    parameters: tuple[tuple[str, str], ...] = ()
    if objective is Objective.MINIMUM_VARIANCE:
        goal = cp.Minimize(risk)
    else:
        if expected is None or risk_aversion is None:
            raise ValidationError(
                "mean-variance needs expected returns and a risk aversion",
                code=E_OPT_INPUT,
                remedy="Estimate the expected returns, and state delta: neither has a default.",
            )
        if risk_aversion <= 0:
            raise ValidationError(
                f"a risk aversion of {risk_aversion} is not positive",
                code=E_OPT_INPUT,
                remedy="delta is a positive number.",
            )
        mu = to_vector(expected, what="an expected return")
        if mu.shape[0] != len(labels):
            raise ValidationError(
                "the expected returns are not one per asset",
                code=E_OPT_INPUT,
                remedy="One expected return per asset, in the same order.",
            )
        delta = _float(risk_aversion, what="the risk aversion")
        # mu'w - delta/2 x w'Σw, divided through by the scale Σ was normalized by.
        goal = cp.Maximize(mu @ w / scale - delta / 2 * risk)
        parameters = (("risk_aversion", str(risk_aversion)),)

    program = Program(goal, {row.label: c for _, row in rows for c in row.constraint()})
    try:
        solved = solve(program)
    except ValidationError as refused:
        if refused.code != E_OPT_INFEASIBLE:
            raise
        raise _diagnose(rows, len(labels)) from refused

    found = weights_from(w.value)
    return Optimized(
        assets=labels,
        weights=found,
        objective=objective,
        objective_parameters=parameters,
        solved=solved,
        constraints=_records(specs, rows),
        turnover=None if context.current is None else _turnover(context, found, cash),
        bands=_bands(specs, context, found),
        conditioning=conditioning(sigma, cash=[labels.index(a) for a in cash if a in labels]),
    )


def conditioning(sigma: Array, *, cash: Sequence[int] = ()) -> Conditioning:
    """The rank and condition number of *sigma* over the assets with variance."""
    keep = [
        i
        for i in range(sigma.shape[0])
        if i not in cash and sigma[i, i] > 0  # no-float: allow -- a variance, compared to 0
    ]
    if not keep:
        return Conditioning(risky=0, rank=0, condition=None)
    block = sigma[np.ix_(keep, keep)]
    values = np.linalg.eigvalsh(block)
    largest = float(values[-1])  # no-float: allow -- an eigenvalue, read to be reported
    floor = largest * float(RANK_TOLERANCE)  # no-float: allow -- the rank's threshold
    rank = int(np.sum(values > floor))
    smallest = float(values[0])  # no-float: allow -- an eigenvalue, read to be reported
    # Three significant figures: a condition number is read for its order of
    # magnitude, and the digits past the third are noise (ADR 0061 §7).
    condition = (
        Decimal(f"{largest / smallest:.2e}") if rank == len(keep) and smallest > 0 else None
    )
    return Conditioning(risky=len(keep), rank=rank, condition=condition)


def _records(
    specs: Sequence[Spec], rows: Sequence[tuple[Spec, Row]]
) -> tuple[ConstraintRecord, ...]:
    out = []
    for spec in specs:
        recorded = []
        for owner, row in rows:
            if owner is not spec:
                continue
            value = _decimal(row.expression.value)
            if row.sense is Sense.EQ:
                active = True
            elif row.sense is Sense.LE:
                active = row.bound - value <= ACTIVE_TOLERANCE
            else:
                active = value - row.bound <= ACTIVE_TOLERANCE
            recorded.append(RowRecord(row.label, str(row.sense), row.bound, value, active))
        out.append(
            ConstraintRecord(
                name=spec.name,
                kind=spec.kind,
                default=spec.default,
                parameters=spec.parameters(),
                rows=tuple(recorded),
            )
        )
    return tuple(out)


def _turnover(
    context: Context, found: Sequence[Decimal], cash: frozenset[str]
) -> TurnoverReport:
    assert context.current is not None
    with _context():
        changes = [n - c for n, c in zip(found, context.current, strict=True)]
        one_way = sum((abs(d) for d in changes), Decimal(0)) / 2
        securities = [d for a, d in zip(context.assets, changes, strict=True) if a not in cash]
        bought = sum((d for d in securities if d > 0), Decimal(0))
        sold = -sum((d for d in securities if d < 0), Decimal(0))
    return TurnoverReport(one_way=one_way, bought=bought, sold=sold)


def _bands(
    specs: Sequence[Spec], context: Context, found: Sequence[Decimal]
) -> tuple[BandLine, ...]:
    lines: list[BandLine] = []
    for spec in specs:
        if not isinstance(spec, NoTradeBand):
            continue
        assert context.current is not None
        targets = context.aligned(spec.targets, what="the band's targets")
        for asset, target, held_at, achieved, pinned in zip(
            context.assets, targets, context.current, found, spec.pinned(context), strict=True
        ):
            lines.append(
                BandLine(
                    asset=asset,
                    target=target,
                    current=held_at,
                    achieved=achieved,
                    width=spec.width,
                    held=pinned,
                )
            )
    return tuple(lines)
