"""A program with named constraints, and the step that vouches for its solution. ADR 0061 §6-7.

`po` reports nothing a solver returned without checking it. :func:`solve`
refuses, with a stable code and its reason:

* ``PT-E-OPT-INFEASIBLE``: the constraints cannot all hold;
* ``PT-E-OPT-UNBOUNDED``: the objective has no finite optimum;
* ``PT-E-OPT-UNCONVERGED``: the solver stopped short, failed, or reports its
  answer as inaccurate;
* ``PT-E-OPT-CONSTRAINT-VIOLATED``: the point it returned breaks a constraint
  by more than :data:`FEASIBILITY_TOLERANCE`, re-evaluated here, constraint by
  constraint, whatever the solver's status said;
* ``PT-E-OPT-NOT-OPTIMAL``: an integer program's objective, evaluated here on
  the point HiGHS returned, is further from HiGHS's own dual bound than the
  gap it was told to close (:func:`mip_allowance`). HiGHS 1.11 to 1.16 has
  called such a point optimal (ADR 0061, the tax model's scale).

Determinism (§7): no time limit is ever set, so an answer never depends on the
clock; integer programs run on one thread; the solver's name and version, the
modelling layer's version, and every option are recorded on the result.
"""

from __future__ import annotations

import importlib.metadata
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

import cvxpy as cp
import numpy as np
from cvxpy.reductions.solvers.conic_solvers.clarabel_conif import CLARABEL as _Clarabel

from portable_core.errors import PortableError, ValidationError
from portable_core.errors.kinds import (
    E_OPT_CONSTRAINT_VIOLATED,
    E_OPT_INFEASIBLE,
    E_OPT_INPUT,
    E_OPT_NOT_OPTIMAL,
    E_OPT_UNBOUNDED,
    E_OPT_UNCONVERGED,
)

__all__ = [
    "FEASIBILITY_TOLERANCE",
    "MIP_ABSOLUTE_GAP",
    "MIP_RELATIVE_GAP",
    "Program",
    "Solved",
    "SolverName",
    "check_feasibility",
    "mip_allowance",
    "solve",
]

#: The largest violation of any constraint, on the point a solver returned,
#: that is still read as satisfied. A solver's own tolerances are near 1e-8;
#: this leaves room for them and no more.
FEASIBILITY_TOLERANCE: Final = Decimal("1E-7")

#: The gap HiGHS closes before it calls an integer program optimal: its own
#: defaults, set explicitly so that they are recorded and cannot move with a
#: release. The objective is within the larger of the absolute gap and the
#: relative gap times its size (at least one) of the solver's dual bound.
MIP_RELATIVE_GAP: Final = Decimal("0.0001")
MIP_ABSOLUTE_GAP: Final = Decimal("0.000001")


class SolverName(StrEnum):
    """The solvers `po` uses (ADR 0061 §1). Never chosen silently."""

    #: Interior point, for continuous programs: LP, QP, SOCP, exponential cone.
    CLARABEL = "CLARABEL"
    #: For programs with integer variables.
    HIGHS = "HIGHS"


_PACKAGE: Final = {SolverName.CLARABEL: "clarabel", SolverName.HIGHS: "highspy"}


@dataclass(frozen=True, slots=True)
class Program:
    """An objective and its constraints, each under a name a refusal can give."""

    objective: Any  # cvxpy.Minimize or cvxpy.Maximize
    constraints: Mapping[str, Any]  # name -> cvxpy constraint
    #: The problem, built once: a program whose parameters change between
    #: solves (resampling's draws) is compiled once, not once a solve.
    _built: list[Any] = field(default_factory=list, init=False, repr=False, compare=False)

    def problem(self) -> Any:
        if not self._built:
            self._built.append(cp.Problem(self.objective, list(self.constraints.values())))
        return self._built[0]


@dataclass(frozen=True, slots=True)
class Solved:
    """What produced a result, recorded on it (ADR 0061 §4, §7). No wall-clock time."""

    solver: str
    solver_version: str
    modeller: str
    status: str
    iterations: int | None
    options: tuple[tuple[str, str], ...]
    feasibility_tolerance: Decimal
    #: The largest violation found on the returned point, over every constraint.
    max_violation: Decimal
    #: The solver's own residuals and the gap between its primal and dual
    #: objectives, as Clarabel reports them. None where a solver reports none.
    primal_residual: Decimal | None = None
    dual_residual: Decimal | None = None
    duality_gap: Decimal | None = None


def _options(
    solver: SolverName, max_iterations: int | None, tolerance: Decimal | None = None
) -> dict[str, Any]:
    """The options a solve is given. Never a time limit (ADR 0061 §7)."""
    if solver is SolverName.HIGHS:
        if tolerance is not None:
            raise ValidationError(
                "a tolerance is set for Clarabel only",
                code=E_OPT_INPUT,
                remedy="Leave the tolerance out of an integer program.",
            )
        options: dict[str, Any] = {
            "threads": 1,
            "mip_rel_gap": float(MIP_RELATIVE_GAP),  # no-float: allow -- the solver's option
            "mip_abs_gap": float(MIP_ABSOLUTE_GAP),  # no-float: allow -- the solver's option
        }
        if max_iterations is not None:
            options["simplex_iteration_limit"] = max_iterations
        return options
    options = {"max_iter": max_iterations} if max_iterations is not None else {}
    if tolerance is not None:
        gap = float(tolerance)  # no-float: allow -- the solver's own tolerance
        options |= {"tol_gap_abs": gap, "tol_gap_rel": gap, "tol_feas": gap}
    return options


class _CheckedClarabel(_Clarabel):
    """Clarabel, keeping the solution it returned so its residuals can be reported.

    CVXPY passes a solver's status and iteration count back, but not
    Clarabel's primal and dual residuals or its dual objective. A custom
    solver, which CVXPY requires to carry a name of its own, keeps them.
    """

    def __init__(self) -> None:
        super().__init__()
        self.raw: Any = None

    def name(self) -> str:
        return "CLARABEL_CHECKED"

    def solve_via_data(self, *args: Any, **kwargs: Any) -> Any:
        self.raw = super().solve_via_data(*args, **kwargs)
        return self.raw


def _reported(value: Any) -> Decimal | None:
    """A solver's diagnostic, to two significant figures (ADR 0061 §7).

    The digits past the second are the arithmetic's noise: rounded at a stated
    boundary, they cannot change a byte of the output.
    """
    if value is None:
        return None
    number = float(value)  # no-float: allow -- a solver's diagnostic, reported as read
    return Decimal(f"{abs(number):.1e}") if np.isfinite(number) else None


def _refuse(code: str, message: str, remedy: str, **context: Any) -> PortableError:
    return ValidationError(message, code=code, remedy=remedy, **context)


def _violation(constraint: Any) -> Decimal:
    found = np.abs(np.asarray(constraint.violation()))
    if not np.size(found):
        return Decimal(0)
    largest = float(np.max(found))  # no-float: allow -- read from the solver to be checked
    return Decimal(repr(largest))


def mip_allowance(objective: Decimal) -> Decimal:
    """How far above the best possible an integer program's *objective* may sit.

    The gap HiGHS is told to close (:data:`MIP_RELATIVE_GAP`,
    :data:`MIP_ABSOLUTE_GAP`), measured against the objective's size, or one
    where it is smaller: never tighter than HiGHS's own stopping rule, so a
    solve it finished honestly is never refused.
    """
    size = max(abs(objective), Decimal(1))
    return max(MIP_ABSOLUTE_GAP, MIP_RELATIVE_GAP * size)


def _check_bound(problem: Any, chosen: SolverName) -> None:
    """Hold an integer program's objective to HiGHS's own dual bound, or refuse.

    The objective is evaluated here, on the point returned, not taken from the
    solver. HiGHS minimizes (CVXPY turns a maximum into a minimum before it is
    given the program), and its bound is in its own terms, without CVXPY's
    constant offset; the offset is the difference between CVXPY's value and
    the objective HiGHS reports, and is added back.
    """
    info = problem.solver_stats.extra_stats
    if info is None:
        raise _refuse(
            E_OPT_UNCONVERGED,
            f"{chosen.value} returned no bound for an integer program",
            "An integer solve is reported only beside the bound it was proved against.",
            solver=chosen.value,
        )
    reported = float(info.objective_function_value)  # no-float: allow -- read to be checked
    bound = float(info.mip_dual_bound)  # no-float: allow -- read to be checked
    found = float(problem.objective.value)  # no-float: allow -- evaluated on the point
    if not (np.isfinite(reported) and np.isfinite(bound) and np.isfinite(found)):
        raise _refuse(
            E_OPT_UNCONVERGED,
            f"{chosen.value} returned objective {reported!r} and bound {bound!r}",
            "An integer solve is reported only beside a finite bound.",
            solver=chosen.value,
        )
    offset = float(problem.value) - reported  # no-float: allow -- CVXPY's constant
    maximized = isinstance(problem.objective, cp.Maximize)
    sign = -1.0 if maximized else 1.0  # no-float: allow -- CVXPY's sign for HiGHS
    # In HiGHS's terms: what the point costs, against the least it could.
    cost = Decimal(repr(sign * (found - offset)))
    least = Decimal(repr(bound))
    if cost - least > mip_allowance(cost):
        raise _refuse(
            E_OPT_NOT_OPTIMAL,
            f"{chosen.value} called its answer optimal, but its objective is "
            f"{cost:.6e} against a bound of {least:.6e}",
            "A solve further from its own bound than the gap it was given is not "
            "reported. It is a defect in the solver; report it with the inputs.",
            solver=chosen.value,
            objective=str(cost),
            bound=str(least),
            allowance=str(mip_allowance(cost)),
        )


def _iterations(problem: Any, chosen: SolverName) -> int | None:
    """The iterations a solve took. HiGHS marks a method it never ran -1;
    CVXPY adds those in, so a solve that ran none but the simplex read -4."""
    stats = problem.solver_stats
    info = stats.extra_stats
    if chosen is SolverName.HIGHS and info is not None:
        counts = [
            int(getattr(info, name))
            for name in (
                "simplex_iteration_count",
                "ipm_iteration_count",
                "crossover_iteration_count",
                "pdlp_iteration_count",
                "qp_iteration_count",
            )
        ]
        ran = [c for c in counts if c >= 0]
        return sum(ran) if ran else None
    return int(stats.num_iters) if stats.num_iters is not None else None


def check_feasibility(program: Program) -> Decimal:
    """Re-evaluate every named constraint on the current point; return the worst violation.

    Raises:
        ValidationError: ``PT-E-OPT-CONSTRAINT-VIOLATED``, naming the first
            constraint, in order, that is broken by more than the tolerance.
    """
    worst = Decimal(0)
    for name, constraint in program.constraints.items():
        try:
            amount = _violation(constraint)
        except ValueError as exc:  # a variable with no value: nothing was solved
            raise _refuse(
                E_OPT_UNCONVERGED,
                f"constraint {name!r} cannot be checked: {exc}",
                "A program is checked only after a solver has given every variable a value.",
                constraint=name,
            ) from exc
        if amount > FEASIBILITY_TOLERANCE:
            raise _refuse(
                E_OPT_CONSTRAINT_VIOLATED,
                f"the solution breaks constraint {name!r} by {amount}",
                "A point that violates a constraint it was given is not reported, "
                "whatever the solver's status said.",
                constraint=name,
                violation=str(amount),
                tolerance=str(FEASIBILITY_TOLERANCE),
            )
        worst = max(worst, amount)
    return worst


def solve(
    program: Program,
    *,
    solver: SolverName | None = None,
    max_iterations: int | None = None,
    tolerance: Decimal | None = None,
) -> Solved:
    """Solve *program* and vouch for the result, or refuse it. ADR 0061 §6.

    The solver is Clarabel for a continuous program and HiGHS for one with
    integer variables, unless *solver* names one. *max_iterations* caps the
    work deterministically; there is no time limit. *tolerance* tightens
    Clarabel's gap and feasibility tolerances from their 1e-8, for an
    objective flat at its optimum (log growth), whose weights a gap of 1e-8
    pins only to about 1e-4. Every option set is recorded on the result.

    Raises:
        ValidationError: one of the five refusals in the module docstring.
    """
    problem = program.problem()
    chosen = solver or (SolverName.HIGHS if problem.is_mixed_integer() else SolverName.CLARABEL)
    options = _options(chosen, max_iterations, tolerance)
    with warnings.catch_warnings():
        # CVXPY warns that a solution "may be inaccurate"; the status says the
        # same, and the status is what is acted on, below.
        warnings.simplefilter("ignore", UserWarning)
        checked = _CheckedClarabel() if chosen is SolverName.CLARABEL else None
        try:
            problem.solve(solver=checked or chosen.value, **options)
        except cp.error.SolverError as exc:
            raise _refuse(
                E_OPT_UNCONVERGED,
                f"{chosen.value} failed: {exc}",
                "Nothing is reported from a solve that failed.",
                solver=chosen.value,
            ) from exc

    status = str(problem.status)
    if status in (cp.INFEASIBLE, cp.INFEASIBLE_INACCURATE):
        raise _refuse(
            E_OPT_INFEASIBLE,
            "the constraints cannot all hold at once",
            "Relax a constraint. No allocation is invented to satisfy them.",
            solver=chosen.value,
            status=status,
        )
    if status in (cp.UNBOUNDED, cp.UNBOUNDED_INACCURATE):
        raise _refuse(
            E_OPT_UNBOUNDED,
            "the objective has no finite optimum under these constraints",
            "Bound the weights, or the budget.",
            solver=chosen.value,
            status=status,
        )
    if status != cp.OPTIMAL:
        raise _refuse(
            E_OPT_UNCONVERGED,
            f"{chosen.value} stopped with status {status!r}, not a verified optimum",
            "An inaccurate or unfinished solve is not reported.",
            solver=chosen.value,
            status=status,
        )

    worst = check_feasibility(program)
    if chosen is SolverName.HIGHS and problem.is_mixed_integer():
        _check_bound(problem, chosen)
    return Solved(
        solver=chosen.value,
        solver_version=importlib.metadata.version(_PACKAGE[chosen]),
        modeller=f"cvxpy {importlib.metadata.version('cvxpy')}",
        status=status,
        iterations=_iterations(problem, chosen),
        options=tuple(sorted((k, str(v)) for k, v in options.items())),
        feasibility_tolerance=FEASIBILITY_TOLERANCE,
        # Checked above at full precision; reported to the same two figures as
        # the residuals, so noise below them cannot change a byte (§7).
        max_violation=Decimal(0) if worst == 0 else Decimal(f"{worst:.1e}"),
        **_residuals(checked.raw if checked is not None else None),
    )


def _residuals(raw: Any) -> dict[str, Decimal | None]:
    if raw is None:
        return {}
    gap = None
    if raw.obj_val is not None and raw.obj_val_dual is not None:
        gap = _reported(raw.obj_val - raw.obj_val_dual)
    return {
        "primal_residual": _reported(raw.r_prim),
        "dual_residual": _reported(raw.r_dual),
        "duality_gap": gap,
    }
