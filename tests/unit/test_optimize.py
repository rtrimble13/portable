"""`portable_core.optimize`: the float boundary and the solve-and-check step. ADR 0061, #13.

Every figure here is held to something computed another way: the closed form
for the minimum-variance portfolio in `Decimal`, and skfolio, an independent
optimizer, for the long-only case. Every refusal the step promises is made to
happen once.
"""

from __future__ import annotations

from decimal import Decimal as D
from decimal import localcontext
from types import SimpleNamespace
from typing import Any

import cvxpy as cp
import numpy as np
import pytest
from cvxpy.atoms.affine.sum import sum as total_of
from cvxpy.atoms.sum_squares import sum_squares

from portable_core.decimals import WEIGHT_QUANTUM
from portable_core.errors import ValidationError
from portable_core.optimize import minimum_variance, to_covariance, weights_from
from portable_core.optimize.blocks import budget, long_only, variance, weights
from portable_core.optimize.program import (
    FEASIBILITY_TOLERANCE,
    MIP_ABSOLUTE_GAP,
    MIP_RELATIVE_GAP,
    Program,
    SolverName,
    _check_bound,
    _options,
    check_feasibility,
    mip_allowance,
    solve,
)

pytestmark = pytest.mark.unit

#: Four assets, symmetric and positive definite, in annual variance units.
SIGMA = [
    [D("0.0400"), D("0.0060"), D("0.0020"), D("0.0010")],
    [D("0.0060"), D("0.0900"), D("0.0100"), D("0.0040")],
    [D("0.0020"), D("0.0100"), D("0.1600"), D("-0.0080")],
    [D("0.0010"), D("0.0040"), D("-0.0080"), D("0.0250")],
]
#: The solver's tolerance, as a comparison with a closed form can expect.
CLOSE = D("1E-6")


def _solve_linear(a: list[list[D]], b: list[D]) -> list[D]:
    """Gauss-Jordan elimination with partial pivoting, in `Decimal`: the reference."""
    n = len(a)
    m = [[*row, rhs] for row, rhs in zip(a, b, strict=True)]
    with localcontext() as ctx:
        ctx.prec = 50
        for col in range(n):
            pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
            m[col], m[pivot] = m[pivot], m[col]
            for r in range(n):
                if r != col:
                    factor = m[r][col] / m[col][col]
                    m[r] = [x - factor * y for x, y in zip(m[r], m[col], strict=True)]
        return [m[i][n] / m[i][i] for i in range(n)]


def test_unconstrained_min_variance_matches_the_closed_form() -> None:
    """w = Σ⁻¹1 / 1'Σ⁻¹1, solved in `Decimal` by hand; the solver within its tolerance."""
    x = _solve_linear(SIGMA, [D(1)] * 4)
    with localcontext() as ctx:
        ctx.prec = 50
        reference = [xi / sum(x) for xi in x]
    found = minimum_variance(SIGMA, long_only_weights=False)
    assert all(abs(f - r) < CLOSE for f, r in zip(found.weights, reference, strict=True))
    assert abs(sum(found.weights, D(0)) - 1) <= 4 * WEIGHT_QUANTUM


def test_long_only_min_variance_matches_skfolio() -> None:
    """The long-only case has no closed form; skfolio is an independent optimizer.

    skfolio estimates the covariance from returns. Minimum variance does not
    depend on the covariance's scale, so its estimator's divisor (n or n - 1)
    cannot move the answer, and the two are given the same returns.

    Two assets here are close substitutes, so the optimum is nearly flat
    along the line trading one for the other: two correct solvers can differ
    there by more than their tolerance while reaching the same variance. So
    the variance is held to skfolio's (ours no worse), and the weights to
    1e-4.
    """
    from skfolio import RiskMeasure
    from skfolio.optimization import MeanRisk, ObjectiveFunction

    returns = np.random.default_rng(2026).normal(size=(500, 5)) @ np.diag([1, 2, 3, 1, 2]) / 100
    returns[:, 4] += returns[:, 0]  # a correlated pair, so some weight goes to zero
    covariance = np.cov(returns, rowvar=False)
    # Exactly symmetric, from the upper triangle: `to_covariance` refuses any
    # asymmetry, and a matrix product need not be symmetric to the last bit.
    size = covariance.shape[0]
    rows = [
        [D(repr(float(covariance[min(i, j), max(i, j)]))) for j in range(size)]
        for i in range(size)
    ]
    ours = minimum_variance(rows)

    model = MeanRisk(
        risk_measure=RiskMeasure.VARIANCE, objective_function=ObjectiveFunction.MINIMIZE_RISK
    )
    model.fit(returns)
    for mine, theirs in zip(ours.weights, model.weights_, strict=True):
        assert abs(mine - D(repr(float(theirs)))) < D("1E-4")
    assert min(ours.weights) >= 0
    w_ours = np.array([float(w) for w in ours.weights])
    w_theirs = np.asarray(model.weights_)
    ours_variance, theirs_variance = (
        w_ours @ covariance @ w_ours,
        w_theirs @ covariance @ w_theirs,
    )
    assert ours_variance <= theirs_variance * (1 + 1e-9)


def test_weights_cross_back_as_decimal_quantized() -> None:
    """ADR 0061 §6: 1e-10, half-even, and no negative zero."""
    found = weights_from(np.array([1 / 3, -1e-17, 0.25, 0.123456789049999]))
    assert found == (D("0.3333333333"), D("0E-10"), D("0.2500000000"), D("0.1234567890"))
    assert not found[1].is_signed()
    assert all(w.as_tuple().exponent == -10 for w in found)


def test_an_infeasible_problem_is_refused_with_its_reason() -> None:
    w = weights(3)
    program = Program(cp.Minimize(sum_squares(w)), {"budget": budget(w), "cap": w <= D("0.2")})
    with pytest.raises(ValidationError) as refused:
        solve(program)
    assert refused.value.code == "PT-E-OPT-INFEASIBLE"


def test_an_unbounded_problem_is_refused() -> None:
    w = weights(3)
    with pytest.raises(ValidationError) as refused:
        solve(Program(cp.Minimize(w[0]), {"budget": budget(w)}))
    assert refused.value.code == "PT-E-OPT-UNBOUNDED"


def test_an_unconverged_solve_is_refused() -> None:
    """Capped at one iteration: the solver stops short, and nothing is reported."""
    w = weights(4)
    sigma = to_covariance(SIGMA)
    program = Program(
        cp.Minimize(variance(w, sigma)), {"budget": budget(w), "long only": long_only(w)}
    )
    with pytest.raises(ValidationError) as refused:
        solve(program, max_iterations=1)
    assert refused.value.code == "PT-E-OPT-UNCONVERGED"


def test_a_violated_constraint_on_the_returned_point_is_refused() -> None:
    """Re-evaluated here whatever a solver said: a point off its budget is caught, by name."""
    w = weights(2)
    program = Program(
        cp.Minimize(sum_squares(w)), {"budget": budget(w), "long only": long_only(w)}
    )
    w.value = np.array([0.5, 0.5 + 1e-5])
    with pytest.raises(ValidationError) as refused:
        check_feasibility(program)
    assert refused.value.code == "PT-E-OPT-CONSTRAINT-VIOLATED"
    assert refused.value.context["constraint"] == "budget"
    w.value = np.array([0.5, 0.5 + 1e-9])
    assert check_feasibility(program) <= FEASIBILITY_TOLERANCE


def test_no_solve_sets_a_time_limit() -> None:
    """ADR 0061 §7: an answer never depends on the clock."""
    for solver in SolverName:
        for cap in (None, 100):
            assert not [k for k in _options(solver, cap) if "time" in k.lower()]
    tightened = _options(SolverName.CLARABEL, None, D("1E-12"))
    assert not [k for k in tightened if "time" in k.lower()]
    assert tightened == {"tol_gap_abs": 1e-12, "tol_gap_rel": 1e-12, "tol_feas": 1e-12}


def test_a_tolerance_is_clarabels_alone() -> None:
    with pytest.raises(ValidationError, match="Clarabel only"):
        _options(SolverName.HIGHS, None, D("1E-12"))


def test_integer_programs_go_to_highs_on_one_thread() -> None:
    x = cp.Variable(3, integer=True)
    solved = solve(Program(cp.Minimize(total_of(x)), {"at least": x >= D("1.5")}))
    assert solved.solver == "HIGHS"
    assert ("threads", "1") in solved.options
    assert x.value is not None
    assert [int(v) for v in x.value] == [2, 2, 2]


def test_an_integer_solve_records_the_gap_it_was_given_and_its_iterations() -> None:
    x = cp.Variable(3, integer=True)
    solved = solve(Program(cp.Minimize(total_of(x)), {"at least": x >= D("1.5")}))
    assert ("mip_rel_gap", str(float(MIP_RELATIVE_GAP))) in solved.options
    assert ("mip_abs_gap", str(float(MIP_ABSOLUTE_GAP))) in solved.options
    # HiGHS marks a method it never ran -1; those are not counted as iterations.
    assert solved.iterations is None or solved.iterations >= 0


def _claimed(objective: float, bound: float, *, offset: float = 0.0) -> Any:
    """A problem as HiGHS left it: its objective on the point, and its bound."""
    info = SimpleNamespace(objective_function_value=objective - offset, mip_dual_bound=bound)
    return SimpleNamespace(
        solver_stats=SimpleNamespace(extra_stats=info),
        objective=SimpleNamespace(value=objective),
        value=objective,
    )


def test_an_integer_solve_further_from_its_bound_than_its_gap_is_refused() -> None:
    # What HiGHS 1.16.1's presolve returned on the tax model divided by the
    # book's value, called optimal with a gap of 0 (ADR 0061, the tax model's scale).
    with pytest.raises(ValidationError) as refused:
        _check_bound(_claimed(0.014079990169810638, 0.0002541624528662973), SolverName.HIGHS)
    assert refused.value.code == "PT-E-OPT-NOT-OPTIMAL"
    # Within the gap, measured past CVXPY's constant offset, it stands.
    _check_bound(_claimed(1506.785, 1506.70, offset=1000.0), SolverName.HIGHS)


def test_the_gap_allowed_is_never_tighter_than_highs_own() -> None:
    assert mip_allowance(D(0)) == MIP_RELATIVE_GAP
    assert mip_allowance(D("-0.5")) == MIP_RELATIVE_GAP
    assert mip_allowance(D(1000)) == MIP_RELATIVE_GAP * 1000


def test_a_solve_records_what_produced_it() -> None:
    found = minimum_variance(SIGMA)
    assert found.solved.solver == "CLARABEL"
    assert found.solved.solver_version
    assert found.solved.modeller.startswith("cvxpy ")
    assert found.solved.status == "optimal"
    assert found.solved.feasibility_tolerance == FEASIBILITY_TOLERANCE
    assert found.solved.max_violation <= FEASIBILITY_TOLERANCE


def test_the_same_problem_gives_the_same_weights() -> None:
    """Invariant 6: deterministic in the bytes a report would print."""
    assert minimum_variance(SIGMA).weights == minimum_variance(SIGMA).weights


@pytest.mark.parametrize(
    ("rows", "fragment"),
    [
        ([[D(1), D(0)]], "not square"),
        ([[D(1), D(2)], [D(3), D(1)]], "not symmetric"),
        ([[D(1), D(2)], [D(2), D(1)]], "not positive semi-definite"),
        ([[D("NaN")]], "no solver can be given"),
    ],
)
def test_a_covariance_that_cannot_be_trusted_is_refused_not_repaired(
    rows: list[list[D]], fragment: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        to_covariance(rows)
    assert refused.value.code == "PT-E-OPT-INPUT"
    assert fragment in refused.value.message
