"""An optimization under constraints, and what it reports. ADR 0061 §4, §6; issues #17, #90.

:func:`optimize` solves minimum variance, mean-variance, minimum CVaR, risk
parity, HRP or maximum diversification under a resolved constraint set and
returns the weights beside everything needed to read them: each constraint
with its parameters and the rows active at the solution, the turnover, and
each no-trade band's achieved weights beside its targets.

Minimum CVaR minimizes the one-month CVaR over a stated scenario set by the
exact Rockafellar-Uryasev program (#90, part 2), and a frontier may be drawn
in CVaR rather than variance. Log utility (Kelly) maximizes the mean monthly
log growth over a stated scenario set, exactly, on the exponential cone.
Robust mean-variance takes the worst expected return within a stated
ellipsoid (:mod:`.robust`), and a frontier may be drawn in it; resampled
mean-variance averages mean-variance over seeded draws (:mod:`.resample`)
(#90, part 3b). Risk parity and HRP are exact only for a fully
invested, long-only book, so they take the default constraints alone;
maximum diversification takes any set. Those three hold cash at its current
weight and spread the rest over the assets with variance, and refuse an
asset other than cash that has none.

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
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from typing import Any, Final

import cvxpy as cp
import numpy as np
from cvxpy.atoms.affine.sum import sum as total_of
from cvxpy.atoms.elementwise.log import log
from cvxpy.atoms.norm import norm
from cvxpy.atoms.sum_squares import sum_squares

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import (
    E_OPT_CONSTRAINT_VIOLATED,
    E_OPT_INFEASIBLE,
    E_OPT_INPUT,
    E_OPT_UNCONVERGED,
)
from portable_core.optimize.blocks import (
    Cvar,
    cvar,
    cvar_of,
    normalized,
    tail,
    variance,
    weights,
)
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
from portable_core.optimize.estimate import Scenarios
from portable_core.optimize.methods import Linkage, hrp, maximum_diversification, risk_parity
from portable_core.optimize.program import (
    FEASIBILITY_TOLERANCE,
    Program,
    Solved,
    check_feasibility,
    solve,
)
from portable_core.optimize.resample import Resample, Resampling, draws
from portable_core.optimize.robust import (
    Ellipsoid,
    Uncertainty,
    ellipsoid,
    square_root,
    worst_case,
)

__all__ = [
    "FRONTIER_POINTS",
    "FRONTIER_SPAN_TOLERANCE",
    "RISK_METHODS",
    "BandLine",
    "Conditioning",
    "ConstraintRecord",
    "Frontier",
    "FrontierPoint",
    "Objective",
    "Optimized",
    "Risk",
    "RowRecord",
    "TurnoverReport",
    "cvar_at",
    "frontier",
    "log_growth",
    "optimize",
]

#: An eigenvalue of the risky assets' covariance below this share of the
#: largest is read as zero: the covariance is singular in that direction.
RANK_TOLERANCE: Final = Decimal("1E-10")

#: Clarabel's gap and feasibility tolerance for log utility. Log growth is
#: flat at its optimum, so the default 1e-8 pins the weights only to about
#: 1e-4; at 1e-12 they agree with the closed form to 1e-9.
LOG_UTILITY_TOLERANCE: Final = Decimal("1E-12")

#: Slack below this is read as none: the row held without giving.
_SLACK_TOLERANCE: Final = FEASIBILITY_TOLERANCE


class Objective(enum.StrEnum):
    """What is optimized."""

    #: The least variance under the constraints.
    MINIMUM_VARIANCE = "minimum_variance"
    #: The most expected return less delta / 2 x variance, delta stated.
    MEAN_VARIANCE = "mean_variance"
    #: Each risky asset's share of the variance equal to its budget (Spinu).
    RISK_PARITY = "risk_parity"
    #: Hierarchical risk parity (López de Prado), with its linkage stated.
    HRP = "hrp"
    #: The most diversification ratio under the constraints (Dinkelbach).
    MAXIMUM_DIVERSIFICATION = "maximum_diversification"
    #: The least one-month CVaR over a scenario set (Rockafellar-Uryasev).
    MINIMUM_CVAR = "minimum_cvar"
    #: The most mean monthly log growth over a scenario set (Kelly).
    LOG_UTILITY = "log_utility"
    #: Mean-variance on the worst expected return within an ellipsoid.
    ROBUST_MEAN_VARIANCE = "robust_mean_variance"
    #: Mean-variance averaged over seeded draws of the estimates (Michaud).
    RESAMPLED_MEAN_VARIANCE = "resampled_mean_variance"


class Risk(enum.StrEnum):
    """What a frontier's points minimize for their expected return."""

    VARIANCE = "variance"
    #: The one-month CVaR over the request's scenario set.
    CVAR = "cvar"
    #: Variance, each point holding a floor on the worst expected return
    #: within the request's ellipsoid.
    ROBUST = "robust"


#: The objectives read from risk alone: cash held at its weight, no expected return.
RISK_METHODS: Final = frozenset(
    {Objective.RISK_PARITY, Objective.HRP, Objective.MAXIMUM_DIVERSIFICATION}
)
#: The objectives exact only fully invested and long-only: the defaults alone.
_DEFAULTS_ONLY: Final = frozenset({Objective.RISK_PARITY, Objective.HRP})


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
    #: The solve that reached the weights; None for HRP, which solves no program.
    solved: Solved | None
    constraints: tuple[ConstraintRecord, ...]
    turnover: TurnoverReport | None
    bands: tuple[BandLine, ...]
    conditioning: Conditioning
    #: What the method found on the way: HRP's leaf order, Dinkelbach's steps.
    findings: tuple[tuple[str, str], ...] = ()
    #: Resampled mean-variance's draws: each weight's spread, and their solves.
    resampling: Resampling | None = None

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


@dataclass(frozen=True, slots=True)
class _Setup:
    """What every solve over one book shares: the assets, the risk model and the rows."""

    labels: tuple[str, ...]
    sigma: Array
    context: Context
    specs: tuple[Spec, ...]
    w: Any
    rows: list[tuple[Spec, Row]]
    risk: Any
    #: The scale normalized() divides by, so a return term is divided alike.
    scale: float  # no-float: allow -- the solver's scale


def _setup(
    assets: Sequence[str],
    covariance: Sequence[Sequence[Decimal]],
    constraints: Sequence[Spec],
    current: Mapping[str, Decimal] | None,
    scenarios: Scenarios | None = None,
) -> _Setup:
    labels = tuple(assets)
    sigma = to_covariance(covariance)
    if sigma.shape[0] != len(labels):
        raise ValidationError(
            f"{len(labels)} assets and a covariance of {sigma.shape[0]}",
            code=E_OPT_INPUT,
            remedy="One row and column of the covariance per asset, in the same order.",
        )
    if scenarios is not None and scenarios.assets != labels:
        raise ValidationError(
            "the scenarios are of other assets, or in another order",
            code=E_OPT_INPUT,
            remedy="Draw the scenarios from the same history as the covariance.",
        )
    context = Context(
        assets=labels,
        covariance=sigma,
        current=None
        if current is None
        else Context(labels).aligned(current, what="the current weights"),
        scenarios=None if scenarios is None else scenarios.values,
    )
    specs = resolve(constraints)
    w = weights(len(labels))
    return _Setup(
        labels=labels,
        sigma=sigma,
        context=context,
        specs=specs,
        w=w,
        rows=_rows(specs, w, context),
        risk=variance(w, normalized(sigma)),
        scale=float(np.mean(np.diag(sigma))),  # no-float: allow -- the solver's scale
    )


def _expected_vector(setup: _Setup, expected: Sequence[Decimal]) -> Array:
    mu = to_vector(expected, what="an expected return")
    if mu.shape[0] != len(setup.labels):
        raise ValidationError(
            "the expected returns are not one per asset",
            code=E_OPT_INPUT,
            remedy="One expected return per asset, in the same order.",
        )
    return mu


def _named(rows: Sequence[tuple[Spec, Row]]) -> dict[str, Any]:
    """Every constraint of *rows*, named for a refusal.

    A row's own condition is named by its label, and each constraint that
    defines its expression (CVaR's) by the label and its place. Keyed by the
    label alone, a definition would replace the condition it defines, and a
    CVaR limit would silently not be applied.
    """
    return {
        label if i == 0 else f"{label} (definition {i})": c
        for label, row in ((row.label, row) for _, row in rows)
        for i, c in enumerate(row.constraint())
    }


def _solve(
    setup: _Setup,
    goal: Any,
    extra: Mapping[str, Any] | None = None,
    *,
    tolerance: Decimal | None = None,
) -> Solved:
    """Solve *goal* under the setup's rows, and *extra* rows that are not the owner's."""
    program = Program(goal, _named(setup.rows) | dict(extra or {}))
    try:
        return solve(program, tolerance=tolerance)
    except ValidationError as refused:
        if refused.code != E_OPT_INFEASIBLE:
            raise
        raise _diagnose(setup.rows, len(setup.labels)) from refused


def _finish(
    setup: _Setup,
    solved: Solved | None,
    *,
    objective: Objective,
    parameters: tuple[tuple[str, str], ...],
    cash: frozenset[str],
    findings: tuple[tuple[str, str], ...] = (),
    resampling: Resampling | None = None,
) -> Optimized:
    """The solution just found, with its record: read before the next solve moves it."""
    found = weights_from(setup.w.value)
    labels = setup.labels
    return Optimized(
        assets=labels,
        weights=found,
        objective=objective,
        objective_parameters=parameters,
        solved=solved,
        constraints=_records(setup.specs, setup.rows, setup.w.value),
        turnover=None
        if setup.context.current is None
        else _turnover(setup.context, found, cash),
        bands=_bands(setup.specs, setup.context, found),
        conditioning=conditioning(
            setup.sigma, cash=[labels.index(a) for a in cash if a in labels]
        ),
        findings=findings,
        resampling=resampling,
    )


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
    risk_budgets: Mapping[str, Decimal] | None = None,
    linkage: Linkage | None = None,
    scenarios: Scenarios | None = None,
    confidence: Decimal | None = None,
    uncertainty: Uncertainty | None = None,
    resample: Resample | None = None,
) -> Optimized:
    """The weights that best meet *objective* under *constraints*, with their record.

    *covariance* and *expected* are annualized, in the order of *assets*.
    *current* is the book's weights, which turnover and bands are measured
    from, and at which a risk method holds cash. *cash* names the assets left
    out of the securities bought and sold. *risk_budgets* is risk parity's
    budget per asset with variance (equal without it), and *linkage* HRP's
    (single without it). *scenarios* are monthly returns in the order of
    *assets*, and *confidence* CVaR's level, for minimum CVaR and for any
    CVaR limit among *constraints*; log utility is measured over the same
    scenarios. *uncertainty* is robust mean-variance's ellipsoid, and
    *resample* resampled mean-variance's draws.

    Raises:
        ValidationError: ``PT-E-OPT-INFEASIBLE`` naming the conflict, or any
            refusal of :func:`~portable_core.optimize.program.solve`.
    """
    if risk_budgets is not None and objective is not Objective.RISK_PARITY:
        raise _input("risk budgets are risk parity's", "Leave them out for this objective.")
    if linkage is not None and objective is not Objective.HRP:
        raise _input("a linkage is HRP's", "Leave it out for this objective.")
    if uncertainty is not None and objective is not Objective.ROBUST_MEAN_VARIANCE:
        raise _input(
            "an uncertainty in expected returns is robust mean-variance's",
            "Leave it out for this objective.",
        )
    if resample is not None and objective is not Objective.RESAMPLED_MEAN_VARIANCE:
        raise _input("resamples are resampled mean-variance's", "Leave them out.")
    setup = _setup(assets, covariance, constraints, current, scenarios)
    if objective is Objective.MINIMUM_CVAR:
        block = _cvar_block(setup, confidence)
        solved = _solve(setup, cp.Minimize(block.expression), _cvar_rows(block))
        return _finish(
            setup,
            solved,
            objective=objective,
            parameters=(("confidence", str(block.tail.confidence)), ("horizon", "monthly")),
            cash=cash,
        )
    if objective is Objective.LOG_UTILITY:
        return _log_utility(setup, risk_aversion, cash=cash)
    if objective in RISK_METHODS:
        return _risk_method(
            setup, objective, cash=cash, risk_budgets=risk_budgets, linkage=linkage
        )
    if objective is Objective.MINIMUM_VARIANCE:
        return _finish(
            setup,
            _solve(setup, cp.Minimize(setup.risk)),
            objective=objective,
            parameters=(),
            cash=cash,
        )
    mu, delta = _mean_variance_inputs(setup, objective, expected, risk_aversion)
    parameters: tuple[tuple[str, str], ...] = (("risk_aversion", str(risk_aversion)),)
    if objective is Objective.RESAMPLED_MEAN_VARIANCE:
        if resample is None:
            raise _input(
                "resampled mean-variance draws a stated number of times from a stated seed, "
                "and neither was given",
                "State the count of draws and the seed: neither has a default.",
            )
        return _resampled(setup, mu, delta, resample, parameters=parameters, cash=cash)
    # mu'w - delta/2 x w'Σw, divided through by the scale Σ was normalized by.
    gain: Any = mu @ setup.w
    if objective is Objective.ROBUST_MEAN_VARIANCE:
        if uncertainty is None:
            raise _input(
                "robust mean-variance needs the uncertainty in the expected returns",
                "State Omega and the confidence the ellipsoid holds the true mean at.",
            )
        found = ellipsoid(uncertainty, len(setup.labels))
        gain = _worst_expression(setup, mu, found)
        parameters += found.parameters()
    goal = cp.Maximize(gain / setup.scale - delta / 2 * setup.risk)
    solved = _solve(setup, goal)
    return _finish(setup, solved, objective=objective, parameters=parameters, cash=cash)


def _mean_variance_inputs(
    setup: _Setup,
    objective: Objective,
    expected: Sequence[Decimal] | None,
    risk_aversion: Decimal | None,
) -> tuple[Array, float]:  # no-float: allow -- delta, for the solver
    if expected is None or risk_aversion is None:
        raise ValidationError(
            f"{objective} needs expected returns and a risk aversion",
            code=E_OPT_INPUT,
            remedy="Estimate the expected returns, and state delta: neither has a default.",
        )
    if risk_aversion <= 0:
        raise ValidationError(
            f"a risk aversion of {risk_aversion} is not positive",
            code=E_OPT_INPUT,
            remedy="delta is a positive number.",
        )
    return _expected_vector(setup, expected), _float(risk_aversion, what="the risk aversion")


def _worst_expression(setup: _Setup, mu: Array, found: Ellipsoid) -> Any:
    """mu'w - kappa ||F w||: the worst expected return within the ellipsoid, for a solve."""
    radius = _float(found.kappa, what="kappa")
    return mu @ setup.w - radius * norm(found.factor @ setup.w, 2)


# ── log utility ──────────────────────────────────────────────────────────────


def _log_utility(
    setup: _Setup, risk_aversion: Decimal | None, *, cash: frozenset[str]
) -> Optimized:
    """The most mean monthly log growth, (1/T) sum log(1 + R_t w), over the scenarios."""
    if risk_aversion is not None:
        raise _input(
            "log utility takes no risk aversion",
            "Its risk aversion is one, by definition; no fractional Kelly is offered. "
            "Use mean-variance to state delta.",
        )
    found = setup.context.scenarios
    if found is None:
        raise _input(
            "log utility is measured over scenarios, and none were given",
            "Name a scenario set: historical, block_bootstrap or monte_carlo. Log growth "
            "is never approximated from a mean and a covariance.",
        )
    count = found.shape[0]
    growth = total_of(log(1 + found @ setup.w)) / count
    solved = _solve(setup, cp.Maximize(growth), tolerance=LOG_UTILITY_TOLERANCE)
    return _finish(
        setup,
        solved,
        objective=Objective.LOG_UTILITY,
        parameters=(("horizon", "monthly"), ("scenarios", str(count))),
        cash=cash,
    )


def log_growth(found: Sequence[Decimal], scenarios: Scenarios) -> Decimal:
    """The mean monthly log growth of the weights *found* over *scenarios*, in `Decimal`.

    Each scenario's return is read as the `Decimal` its repr gives, and its
    growth 1 + R_t w is refused if not positive: the log of a loss of the
    whole book or more has no value.
    """
    values = scenarios.values
    with _context():
        total = Decimal(0)
        for t in range(values.shape[0]):
            gross = 1 + sum(
                (_decimal(values[t, i]) * w for i, w in enumerate(found)), Decimal(0)
            )
            if gross <= 0:
                raise _input(
                    f"scenario {t + 1} loses the whole book or more: its growth is {gross}",
                    "Log growth is defined only where every scenario leaves something.",
                    scenario=t + 1,
                )
            total += gross.ln()
        mean: Decimal = total / values.shape[0]
        return mean


# ── resampling ───────────────────────────────────────────────────────────────


def _resampled(
    setup: _Setup,
    mu: Array,
    delta: float,  # no-float: allow -- delta, for the solver
    resample: Resample,
    *,
    parameters: tuple[tuple[str, str], ...],
    cash: frozenset[str],
) -> Optimized:
    """Mean-variance on each draw, under the same constraints, and the average weights.

    One program is compiled, its expected returns and covariance root
    parameters set anew for each draw. The rows are held under the stated
    model, not the draw's: a draw's estimates move the objective only. The
    risk term is divided by the stated covariance's scale throughout, so
    every draw is weighed on the same footing.
    """
    n = len(setup.labels)
    mu_draw = cp.Parameter(n, name="mu_draw")
    root = cp.Parameter((n, n), name="sigma_root")
    goal = cp.Maximize(
        (mu_draw @ setup.w - delta / 2 * sum_squares(root @ setup.w)) / setup.scale
    )
    program = Program(goal, _named(setup.rows))
    found: list[Array] = []
    solves: list[Solved] = []
    for k, (drawn_mu, drawn_sigma) in enumerate(draws(mu, setup.sigma, resample)):
        mu_draw.value = drawn_mu
        root.value = square_root(drawn_sigma)
        try:
            solves.append(solve(program))
        except ValidationError as refused:
            if refused.code == E_OPT_INFEASIBLE:
                # The rows are the same in every draw: they conflict, whatever was drawn.
                raise _diagnose(setup.rows, n) from refused
            raise ValidationError(
                f"draw {k + 1} of {resample.count}: {refused.message}",
                code=refused.code,
                remedy="Every draw must solve for the average to be reported; none is skipped.",
                draw=k + 1,
                **refused.context,
            ) from refused
        found.append(np.array(setup.w.value, copy=True))
    stacked = np.vstack(found)
    setup.w.value = stacked.mean(axis=0)
    average_violation = _held(setup)
    counts = [s.iterations for s in solves]
    first = solves[0]
    record = Resampling(
        resample=resample,
        spread=weights_from(stacked.std(axis=0, ddof=1), what="a weight's spread"),
        solver=first.solver,
        solver_version=first.solver_version,
        modeller=first.modeller,
        iterations=None
        if any(c is None for c in counts)
        else (min(c for c in counts if c is not None), max(c for c in counts if c is not None)),
        max_violation=max(s.max_violation for s in solves),
        average_violation=average_violation,
    )
    return _finish(
        setup,
        None,
        objective=Objective.RESAMPLED_MEAN_VARIANCE,
        parameters=parameters + resample.parameters(),
        cash=cash,
        resampling=record,
    )


def _held(setup: _Setup) -> Decimal:
    """Every row holds at the weights set, by its own measure: the largest violation.

    Weights no solver returned (an average) are checked row by row, each by
    its value at the weights: a CVaR limit by the exact CVaR, since its
    defining variables belong to no single solve.

    Raises:
        ValidationError: ``PT-E-OPT-CONSTRAINT-VIOLATED`` naming the row.
    """
    point = np.asarray(setup.w.value, dtype=float)  # no-float: allow -- the weights, read
    worst = Decimal(0)
    for _, row in setup.rows:
        value = _decimal(row.value(point))
        with _context():
            if row.sense is Sense.LE:
                amount = value - row.bound
            elif row.sense is Sense.GE:
                amount = row.bound - value
            else:
                amount = abs(value - row.bound)
        if amount > FEASIBILITY_TOLERANCE:
            raise ValidationError(
                f"the average of the draws breaks {row.label!r} by {amount}",
                code=E_OPT_CONSTRAINT_VIOLATED,
                remedy="A point that violates a constraint it was given is not reported.",
                constraint=row.label,
                violation=str(amount),
                tolerance=str(FEASIBILITY_TOLERANCE),
            )
        worst = max(worst, amount)
    return Decimal(0) if worst <= 0 else Decimal(f"{worst:.1e}")


# ── CVaR ─────────────────────────────────────────────────────────────────────


def _cvar_block(setup: _Setup, confidence: Decimal | None) -> Cvar:
    """The CVaR of the setup's weights over its scenarios: refused without either."""
    found = setup.context.scenarios
    if found is None:
        raise ValidationError(
            "minimum CVaR is measured over scenarios, and none were given",
            code=E_OPT_INPUT,
            remedy="Name a scenario set: historical, block_bootstrap or monte_carlo. "
            "CVaR is never approximated from a covariance.",
        )
    if confidence is None:
        raise ValidationError(
            "CVaR is measured at a confidence level, and none was given",
            code=E_OPT_INPUT,
            remedy="State the confidence, a fraction such as 0.95.",
        )
    return cvar(setup.w, found, confidence)


def _cvar_rows(block: Cvar) -> dict[str, Any]:
    """The constraints that make CVaR's expression a CVaR, named for a refusal."""
    return {f"cvar definition {i}": c for i, c in enumerate(block.constraints)}


def cvar_at(
    found: Optimized, scenarios: Scenarios, confidence: Decimal
) -> float:  # no-float: allow -- a check
    """The CVaR of *found*'s weights over *scenarios*, exactly: what a solve is checked by."""
    w = np.array([_float(x, what="a weight") for x in found.weights])
    return cvar_of(w, scenarios.values, tail(confidence, scenarios.values.shape[0]))


# ── the risk methods ─────────────────────────────────────────────────────────


def _input(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


@dataclass(frozen=True, slots=True)
class _Split:
    """The book split for a risk method: cash held at its weight, the rest spread."""

    #: The positions of the assets with variance, in the order given.
    risky: tuple[int, ...]
    #: Each cash asset's position and the weight it is held at.
    held: tuple[tuple[int, Decimal], ...]

    @property
    def spread(self) -> Decimal:
        """What the method spreads over the risky assets: the book less cash held."""
        with _context():
            return 1 - sum((weight for _, weight in self.held), Decimal(0))


def _split(setup: _Setup, objective: Objective, cash: frozenset[str]) -> _Split:
    labels = setup.labels
    held_at = [i for i, a in enumerate(labels) if a in cash]
    if held_at and setup.context.current is None:
        raise _input(
            f"{objective} holds cash at its current weight, and none was given",
            "Give the book's current weights.",
        )
    flat = [
        labels[i]
        for i in range(len(labels))
        if i not in held_at
        and setup.sigma[i, i] <= 0  # no-float: allow -- a variance, compared to 0
    ]
    if flat:
        raise _input(
            f"{', '.join(flat)} {'has' if len(flat) == 1 else 'have'} no variance, "
            f"and {objective} spreads risk",
            "An asset other than cash with no variance takes no share of risk; "
            "leave it out of the book or estimate over a window where it moves.",
            assets=flat,
        )
    risky = tuple(i for i in range(len(labels)) if i not in held_at)
    if not risky:
        raise _input(
            f"the book is all cash: {objective} has nothing to spread",
            "Hold an asset with variance.",
        )
    current = setup.context.current
    held = tuple((i, current[i]) for i in held_at) if current is not None else ()
    found = _Split(risky=risky, held=held)
    if found.spread <= 0:
        raise _input(
            f"cash held at its weight leaves {found.spread} to spread",
            "A risk method spreads what is not cash; there is none.",
        )
    return found


def _budgets_for(
    setup: _Setup, split: _Split, budgets: Mapping[str, Decimal] | None
) -> tuple[Array | None, tuple[tuple[str, str], ...]]:
    if budgets is None:
        return None, (("risk_budgets", "equal"), ("risk_budgets_default", "true"))
    risky = [setup.labels[i] for i in split.risky]
    missing = sorted(set(risky) - set(budgets))
    extra = sorted(set(budgets) - set(risky))
    if missing or extra:
        raise _input(
            "the risk budgets are not one per asset with variance"
            + (f"; none for {', '.join(missing)}" if missing else "")
            + (f"; {', '.join(extra)} not among them" if extra else ""),
            "One budget per asset with variance, and none for cash.",
            missing=missing,
            extra=extra,
        )
    low = sorted(a for a in risky if budgets[a] <= 0)
    if low:
        raise _input(
            f"the risk budget for {', '.join(low)} is not positive",
            "Every budget is positive: risk parity takes some risk in every asset.",
            assets=low,
        )
    with _context():
        total = sum((budgets[a] for a in risky), Decimal(0))
    if total != 1:
        raise _input(
            f"the risk budgets sum to {total}, not 1",
            "State budgets that sum to exactly 1; none is rescaled.",
            total=str(total),
        )
    vector = np.array([_float(budgets[a], what="a risk budget") for a in risky])
    recorded = (("risk_budgets", "stated"), ("risk_budgets_default", "false"))
    return vector, recorded + tuple((f"budget.{a}", str(budgets[a])) for a in risky)


def _place(setup: _Setup, split: _Split, spread: Array) -> None:
    """Set the weights: the method's spread over the risky assets, cash where it was held."""
    found = np.zeros(len(setup.labels))
    share = _float(split.spread, what="the share spread")
    found[list(split.risky)] = spread * share
    for i, weight in split.held:
        found[i] = _float(weight, what="a cash weight")
    setup.w.value = found


def _risk_method(
    setup: _Setup,
    objective: Objective,
    *,
    cash: frozenset[str],
    risk_budgets: Mapping[str, Decimal] | None,
    linkage: Linkage | None,
) -> Optimized:
    split = _split(setup, objective, cash)
    stated = [spec.name for spec in setup.specs if not spec.default]
    if objective in _DEFAULTS_ONLY and stated:
        raise _input(
            f"{objective} takes no constraints, and {len(stated)} were given: "
            f"{', '.join(stated)}",
            f"{objective} is exact only fully invested and long-only, so no constraint "
            "is imposed on it; use maximum_diversification or minimum_variance under "
            "constraints.",
            constraints=stated,
        )
    held = tuple((f"cash_held.{setup.labels[i]}", str(w)) for i, w in split.held)
    sub = setup.sigma[np.ix_(split.risky, split.risky)]
    risky = [setup.labels[i] for i in split.risky]
    if objective is Objective.RISK_PARITY:
        vector, parameters = _budgets_for(setup, split, risk_budgets)
        spread, solved = risk_parity(sub, None if vector is None else list(vector))
        _place(setup, split, spread)
        _checked(setup)
        return _finish(
            setup, solved, objective=objective, parameters=parameters + held, cash=cash
        )
    if objective is Objective.HRP:
        method = Linkage.SINGLE if linkage is None else linkage
        spread, order = hrp(sub, method)
        _place(setup, split, spread)
        _checked(setup)
        parameters = (
            ("linkage", str(method)),
            ("linkage_default", "true" if linkage is None else "false"),
        )
        return _finish(
            setup,
            None,
            objective=objective,
            parameters=parameters + held,
            cash=cash,
            findings=(("leaf_order", ",".join(risky[k] for k in order)),),
        )
    pinned = {
        f"cash held at its weight: {setup.labels[i]}": setup.w[i]
        == _float(weight, what="a cash weight")
        for i, weight in split.held
    }
    found = maximum_diversification(
        setup.sigma, setup.w, lambda goal: _solve(setup, goal, pinned)
    )
    return _finish(
        setup,
        found.solved,
        objective=objective,
        parameters=held,
        cash=cash,
        findings=(("dinkelbach_steps", str(found.steps)),),
    )


def _checked(setup: _Setup) -> None:
    """Every row of the defaults holds at weights no solver placed."""
    check_feasibility(Program(cp.Minimize(0), _named(setup.rows)))


# ── the frontier ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class FrontierPoint:
    """One allocation on the frontier: least variance for at least *floor* expected return."""

    floor: Decimal
    optimized: Optimized


@dataclass(frozen=True, slots=True)
class Frontier:
    """The constrained efficient frontier, from minimum variance to maximum return.

    *lowest* is the minimum-variance portfolio's expected return and *highest*
    the most any allocation under the constraints can expect; the points'
    floors are spaced evenly between them. *maximum* is the solve that found
    *highest*.
    """

    points: tuple[FrontierPoint, ...]
    lowest: Decimal
    highest: Decimal
    maximum: Solved

    @property
    def single(self) -> bool:
        """Whether the constraints leave one expected return: the frontier is a point."""
        return len(self.points) == 1


#: Expected returns closer than this are one: the frontier is a single point.
FRONTIER_SPAN_TOLERANCE: Final = Decimal("1E-9")

#: The fewest and most points a frontier is drawn with.
FRONTIER_POINTS: Final = (2, 200)


def _expected_of(weights_found: Sequence[Decimal], expected: Sequence[Decimal]) -> Decimal:
    with _context():
        return sum((w * m for w, m in zip(weights_found, expected, strict=True)), Decimal(0))


def frontier(
    assets: Sequence[str],
    covariance: Sequence[Sequence[Decimal]],
    constraints: Sequence[Spec] = (),
    *,
    expected: Sequence[Decimal],
    points: int,
    current: Mapping[str, Decimal] | None = None,
    cash: frozenset[str] = frozenset(),
    risk: Risk = Risk.VARIANCE,
    scenarios: Scenarios | None = None,
    confidence: Decimal | None = None,
    uncertainty: Uncertainty | None = None,
) -> Frontier:
    """*points* allocations, evenly spaced in expected return, each of least *risk*.

    *risk* is variance, or the one-month CVaR over *scenarios* at
    *confidence*: the mean-CVaR frontier. Robust is variance again, with each
    point's floor, and *lowest* and *highest*, read as the worst expected
    return within *uncertainty*'s ellipsoid rather than the expected return:
    the least variance for at least that worst case.

    The constrained minimum-variance portfolio sets the lowest expected
    return and the constrained maximum-return one the highest. Each point
    minimizes variance under the same constraints with its expected return
    held at or above its floor, which on the efficient side of the minimum
    binds, so each point expects its floor. When the constraints leave one
    expected return, the frontier is that one point.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for a count of points outside
            :data:`FRONTIER_POINTS`, ``PT-E-OPT-INFEASIBLE`` naming the
            conflict, ``PT-E-OPT-UNBOUNDED`` when nothing caps the expected
            return, or any other refusal of a solve.
    """
    fewest, most = FRONTIER_POINTS
    if not fewest <= points <= most:
        raise ValidationError(
            f"a frontier of {points} points",
            code=E_OPT_INPUT,
            remedy=f"Between {fewest} and {most} points.",
        )
    if uncertainty is not None and risk is not Risk.ROBUST:
        raise _input(
            "an uncertainty in expected returns is the robust frontier's",
            "Leave it out, or draw the frontier with robust risk.",
        )
    setup = _setup(assets, covariance, constraints, current, scenarios)
    mu_decimal = tuple(expected)
    mu = _expected_vector(setup, mu_decimal)
    least: Any = setup.risk
    defining: dict[str, Any] = {}
    objective = Objective.MINIMUM_VARIANCE
    named: tuple[tuple[str, str], ...] = ()
    gain: Any = mu @ setup.w
    floor_name = "expected_return_at_least"

    def return_of(found_weights: Sequence[Decimal]) -> Decimal:
        return _expected_of(found_weights, mu_decimal)

    if risk is Risk.CVAR:
        block = _cvar_block(setup, confidence)
        least, defining, objective = block.expression, _cvar_rows(block), Objective.MINIMUM_CVAR
        named = (("confidence", str(block.tail.confidence)), ("horizon", "monthly"))
    elif risk is Risk.ROBUST:
        if uncertainty is None:
            raise _input(
                "a robust frontier needs the uncertainty in the expected returns",
                "State Omega and the confidence the ellipsoid holds the true mean at.",
            )
        found_set = ellipsoid(uncertainty, len(setup.labels))
        gain = _worst_expression(setup, mu, found_set)
        named = found_set.parameters()
        floor_name = "worst_case_expected_return_at_least"

        def return_of(found_weights: Sequence[Decimal]) -> Decimal:
            return worst_case(found_weights, mu_decimal, uncertainty.matrix, found_set.kappa)

    # The highest expected return the constraints allow (the highest worst
    # case, robust). Unbounded (no cap on a weight, shorts allowed) is
    # refused by the solve, not capped here.
    maximum = _solve(setup, cp.Maximize(gain))
    highest = return_of(weights_from(setup.w.value))
    # Robust, the floor at the highest worst case leaves one allocation, the
    # one just found: a cone with no interior, which an interior-point solve
    # cannot be trusted on. So the top point is that solve, read now, and the
    # bottom the minimum-variance one (whose worst case is the floor itself).
    top = (
        _finish(
            setup,
            maximum,
            objective=objective,
            parameters=named,
            cash=cash,
            findings=(("solved_as", "the highest worst-case expected return"),),
        )
        if risk is Risk.ROBUST
        else None
    )
    lowest_found = _finish(
        setup,
        _solve(setup, cp.Minimize(least), defining),
        objective=objective,
        parameters=named,
        cash=cash,
    )
    lowest = return_of(lowest_found.weights)

    with _context():
        span = highest - lowest
    if span <= FRONTIER_SPAN_TOLERANCE:
        return Frontier(
            points=(FrontierPoint(lowest, lowest_found),),
            lowest=lowest,
            highest=highest,
            maximum=maximum,
        )

    found = []
    for k in range(points):
        with _context():
            floor = lowest + span * k / (points - 1)
        recorded = (*named, (floor_name, str(floor)))
        ends = {0: lowest_found, points - 1: top}
        if top is not None and k in ends:
            end = ends[k]
            assert end is not None
            found.append(FrontierPoint(floor, replace(end, objective_parameters=recorded)))
            continue
        target = _float(floor, what="a frontier point's expected return")
        what = floor_name.removesuffix("_at_least").replace("_", " ")
        solved = _solve(
            setup,
            cp.Minimize(least),
            {f"frontier: {what} >= {floor}": gain >= target} | defining,
        )
        found.append(
            FrontierPoint(
                floor,
                _finish(
                    setup,
                    solved,
                    objective=objective,
                    parameters=recorded,
                    cash=cash,
                ),
            )
        )
    return Frontier(points=tuple(found), lowest=lowest, highest=highest, maximum=maximum)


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
    specs: Sequence[Spec], rows: Sequence[tuple[Spec, Row]], found: Any
) -> tuple[ConstraintRecord, ...]:
    out = []
    point = np.asarray(found, dtype=float)  # no-float: allow -- the solution, read
    for spec in specs:
        recorded = []
        for owner, row in rows:
            if owner is not spec:
                continue
            value = _decimal(row.value(point))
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
