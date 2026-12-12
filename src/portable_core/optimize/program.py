"""A program with named constraints, and the step that vouches for its solution. ADR 0061 §6-7.

`po` reports nothing a solver returned without checking it. :func:`solve`
refuses, with a stable code and its reason:

* ``PT-E-OPT-INFEASIBLE``: the constraints cannot all hold;
* ``PT-E-OPT-UNBOUNDED``: the objective has no finite optimum;
* ``PT-E-OPT-UNCONVERGED``: the solver stopped short, failed, or reports its
  answer as inaccurate;
* ``PT-E-OPT-CONSTRAINT-VIOLATED``: the point it returned breaks a constraint
  by more than :data:`FEASIBILITY_TOLERANCE`, re-evaluated here, constraint by
  constraint, whatever the solver's status said.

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
    E_OPT_UNBOUNDED,
    E_OPT_UNCONVERGED,
)

__all__ = [
    "FEASIBILITY_TOLERANCE",
    "Program",
    "Solved",
    "SolverName",
    "check_feasibility",
    "solve",
]

#: The largest violation of any constraint, on the point a solver returned,
#: that is still read as satisfied. A solver's own tolerances are near 1e-8;
#: this leaves room for them and no more.
FEASIBILITY_TOLERANCE: Final = Decimal("1E-7")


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
        options: dict[str, Any] = {"threads": 1}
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
        ValidationError: one of the four refusals in the module docstring.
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
    stats = problem.solver_stats
    return Solved(
        solver=chosen.value,
        solver_version=importlib.metadata.version(_PACKAGE[chosen]),
        modeller=f"cvxpy {importlib.metadata.version('cvxpy')}",
        status=status,
        iterations=int(stats.num_iters) if stats.num_iters is not None else None,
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
