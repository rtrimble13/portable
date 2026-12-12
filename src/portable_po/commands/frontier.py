"""`po frontier` -- the constrained efficient frontier, with the book placed beside it.

Thin: it reads the flags, opens the book and the history, calls
:func:`portable_core.services.optimization.draw_frontier`, and lays the result
out. One row per point: its expected return, its volatility and its weights,
and with ``--scenarios`` its monthly CVaR and VaR. ``--risk cvar`` draws the
mean-CVaR frontier: each point the least CVaR for its expected return.
``--risk robust`` draws the robust frontier: each point the least variance
for at least its worst expected return within an ellipsoid, which is a
column.
The estimates, the constraints and the solver's diagnostics across the points
are footnotes in `table` and `markdown`, and fields in `json`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

import typer

from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate, scientific
from portable_core.optimize.problem import FRONTIER_POINTS, Optimized, Risk
from portable_core.optimize.program import Solved
from portable_core.services import optimization
from portable_core.services.optimization_inputs import DEFAULT_MONTHS
from portable_po import state
from portable_po.commands import _shared as shared
from portable_po.commands._shared import (
    DEFAULT_COVARIANCE,
    BlockLengthOption,
    ConfidenceOption,
    ConstraintsOption,
    CovarianceOption,
    EwmaOption,
    ExpectedFileOption,
    FewerOption,
    HistoryOption,
    MonthsOption,
    PriorOption,
    RaggedOption,
    RisklessOption,
    RobustConfidenceOption,
    ScenarioCountOption,
    ScenariosOption,
    SeedOption,
    TauOption,
    ViewsOption,
)

__all__ = ["SCHEMA", "frontier_command"]

SCHEMA = "po-frontier-1.3.json"


def frontier_command(
    expected: Annotated[
        str,
        typer.Option(
            "--expected",
            help=(
                "historical, equilibrium, supplied or black_litterman (with --views and "
                "--prior). Required: there is no default."
            ),
        ),
    ],
    points: Annotated[
        int,
        typer.Option(
            "--points",
            help=(
                f"Points on the frontier, {FRONTIER_POINTS[0]} to {FRONTIER_POINTS[1]}. "
                f"Default {optimization.DEFAULT_POINTS}."
            ),
        ),
    ] = optimization.DEFAULT_POINTS,
    covariance: CovarianceOption = str(DEFAULT_COVARIANCE),
    months: MonthsOption = DEFAULT_MONTHS,
    ragged: RaggedOption = None,
    ewma_lambda: EwmaOption = None,
    allow_fewer_observations: FewerOption = False,
    expected_file: ExpectedFileOption = None,
    risk_aversion: Annotated[
        str | None,
        typer.Option(
            "--risk-aversion",
            help="Equilibrium's and Black-Litterman's delta, and only theirs. No default.",
        ),
    ] = None,
    riskless_return: RisklessOption = None,
    constraints: ConstraintsOption = None,
    history: HistoryOption = None,
    risk: Annotated[
        str,
        typer.Option(
            "--risk",
            help=(
                "What each point has least of: variance (the default); cvar, over "
                "--scenarios at --confidence; or robust, variance for a floor on the worst "
                "expected return within --robust-confidence's ellipsoid."
            ),
        ),
    ] = str(Risk.VARIANCE),
    scenarios: ScenariosOption = None,
    scenario_count: ScenarioCountOption = None,
    block_length: BlockLengthOption = None,
    seed: SeedOption = None,
    confidence: ConfidenceOption = None,
    views: ViewsOption = None,
    prior: PriorOption = None,
    tau: TauOption = None,
    robust_confidence: RobustConfidenceOption = None,
) -> None:
    """The constrained efficient frontier, and the book beside it.

    Points are spaced evenly in expected return, from the constrained
    minimum-variance portfolio to the constrained maximum-return one; each is
    the least variance for at least its expected return, under the same
    constraints. The book is placed by its own expected return and
    volatility. Expected returns are named: they have no default.

    With --risk cvar each point is instead the least monthly CVaR for at
    least its expected return, over --scenarios at --confidence (0.95 unless
    stated), and the lowest point is the constrained minimum-CVaR portfolio.
    It is refused without scenarios. With --scenarios, every point's and the
    book's monthly CVaR and VaR are reported, whatever the risk.

    With --risk robust each point is the least variance for at least its
    worst expected return within an ellipsoid sized by --robust-confidence,
    the points spaced evenly in that worst case, from the minimum-variance
    portfolio's to the highest any allocation reaches. Omega is a historical
    mean's sampling error or Black-Litterman's posterior uncertainty, and is
    refused for equilibrium or supplied returns.

    Theoretical: allocations no assets earned a return on. Never linked to a
    track record (PORT-GIPS-J04).
    """

    def action() -> CommandResult:
        if not FRONTIER_POINTS[0] <= points <= FRONTIER_POINTS[1]:
            raise UsageError(
                f"--points must be {FRONTIER_POINTS[0]} to {FRONTIER_POINTS[1]}, got {points}"
            )
        chosen = shared.choice(Risk, risk, "--risk")
        assert chosen is not None
        request = optimization.FrontierRequest(
            points=points,
            risk=chosen,
            **shared.estimation(
                command="frontier",
                covariance=covariance,
                months=months,
                ragged=ragged,
                ewma_lambda=ewma_lambda,
                allow_fewer=allow_fewer_observations,
                expected=expected,
                expected_file=expected_file,
                risk_aversion=risk_aversion,
                riskless_return=riskless_return,
                constraints=constraints,
                scenarios=scenarios,
                scenario_count=scenario_count,
                block_length=block_length,
                seed=seed,
                confidence=confidence,
                views=views,
                prior=prior,
                tau=tau,
                robust_confidence=robust_confidence,
            ),
        )
        book, history_index, repos = shared.open_book(history)
        found = optimization.draw_frontier(book, history_index, request, repos=repos)
        return _render(found)

    state.dispatch(action)


def _key(asset: str) -> str:
    return f"weight:{asset}"


def _point_json(point: optimization.Point) -> dict[str, Any]:
    opt = point.optimized
    ret = point.figures.expected_return
    assert ret is not None
    return {
        "number": point.number,
        "floor": point.floor,
        "expected_return": ret.value,
        "expected_return_source": ret.source,
        "volatility": point.figures.volatility,
        "worst_case_expected_return": point.worst_case,
        "tail": shared.tail_figures_json(point.tail),
        "weights": [
            {"asset": a, "weight": w} for a, w in zip(opt.assets, opt.weights, strict=True)
        ],
        "active": list(opt.active),
        "turnover": shared.turnover_json(opt),
        "bands": shared.bands_json(opt),
        "diagnostics": shared.solve_json(_solved(opt)),
    }


def _data(found: optimization.FrontierResult) -> dict[str, Any]:
    first = found.points[0].optimized
    drawn = found.frontier
    robust = found.request.risk is Risk.ROBUST
    return {
        "theoretical": shared.theoretical(),
        "book": shared.book_json(found.book, found.added),
        "current": shared.figures_json(found.current),
        "risk": str(found.request.risk),
        "tail_risk": shared.tail_json(found.tail),
        "covariance": shared.covariance_json(found.covariance, found.request),
        "expected_returns": shared.expected_json(found.expected),
        "robust": shared.robust_json(found.robust),
        "frontier": {
            "spacing": "even_in_worst_case_expected_return"
            if robust
            else "even_in_expected_return",
            "points_requested": found.request.points,
            "single_point": drawn.single,
            "lowest_expected_return": None if robust else drawn.lowest,
            "highest_expected_return": None if robust else drawn.highest,
            "lowest_worst_case_expected_return": drawn.lowest if robust else None,
            "highest_worst_case_expected_return": drawn.highest if robust else None,
            "maximum_return_solve": shared.solve_json(drawn.maximum),
        },
        "points": [_point_json(p) for p in found.points],
        "constraints": [
            {
                "name": c.name,
                "kind": c.kind,
                "default": c.default,
                "parameters": dict(c.parameters),
            }
            for c in first.constraints
        ],
        "conditioning": shared.conditioning_json(first.conditioning),
        "black_litterman": shared.black_litterman_json(found.black_litterman),
        "hashes": shared.hashes_json(found.hashes),
    }


def _span(values: list[Decimal | None]) -> str:
    known = [v for v in values if v is not None]
    return scientific(max(known)) if known else scientific(None)


def _notes(found: optimization.FrontierResult) -> list[str]:
    drawn = found.frontier
    first = found.points[0].optimized
    notes = [optimization.THEORETICAL]
    cvar = found.request.risk is Risk.CVAR
    least = "minimum-CVaR" if cvar else "minimum-variance"
    measure = "monthly CVaR over the scenarios" if cvar else "variance"
    if drawn.single:
        notes.append(
            "Frontier: the constraints leave one expected return, so the frontier is one "
            f"point, the constrained {least} portfolio."
        )
    elif found.request.risk is Risk.ROBUST:
        notes.append(
            f"Robust frontier: {len(found.points)} points evenly spaced in the worst "
            "expected return within the ellipsoid, from the constrained minimum-variance "
            f"portfolio's ({rate(drawn.lowest)}) to the highest any allocation reaches "
            f"({rate(drawn.highest)}). Each is the least variance for at least its worst "
            "case, under the same constraints; the last is the allocation of the highest "
            "worst case itself, the only one at that floor."
        )
    else:
        notes.append(
            f"Frontier: {len(found.points)} points evenly spaced in expected return, from "
            f"the constrained {least} portfolio ({rate(drawn.lowest)}) to the "
            f"constrained maximum-return one ({rate(drawn.highest)}). Each is the least "
            f"{measure} for at least its expected return, under the same constraints."
        )
    notes.append(shared.covariance_note(found.covariance, found.request))
    if found.black_litterman is not None:
        notes.extend(shared.black_litterman_notes(found.black_litterman))
    notes.append(shared.expected_note(found.expected))
    book_return = found.current.expected_return
    assert book_return is not None
    notes.append(
        f"The book, ex ante: expected return {rate(book_return.value)}, volatility "
        f"{rate(found.current.volatility)}."
    )
    if found.robust is not None:
        notes.extend(shared.robust_notes(found.robust, None))
    if found.tail is not None:
        notes.extend(shared.tail_notes(found.tail, None))
    active = sorted({name for p in found.points for name in p.optimized.active})
    applied = [f"{c.name} (default)" if c.default else c.name for c in first.constraints]
    notes.append(
        f"Constraints: {shared.names(applied)}. Active at one point or more: "
        f"{shared.names(active)}."
    )
    solves = [_solved(p.optimized) for p in found.points]
    s = solves[0]
    statuses = shared.names(sorted({x.status for x in solves}))
    counts = sorted(x.iterations for x in solves if x.iterations is not None)
    took = f", in {counts[0]} to {counts[-1]} iterations" if counts else ""
    notes.append(
        f"Solver: {s.solver} {s.solver_version} through {s.modeller}; every point "
        f"{statuses}{took}; largest primal residual "
        f"{_span([x.primal_residual for x in solves])}, dual residual "
        f"{_span([x.dual_residual for x in solves])}, duality gap "
        f"{_span([x.duality_gap for x in solves])}; worst constraint violation "
        f"{_span([x.max_violation for x in solves])} (tolerance "
        f"{scientific(s.feasibility_tolerance)}). The maximum "
        f"{'worst-case return' if found.request.risk is Risk.ROBUST else 'return'} was "
        f"found {drawn.maximum.status} in {drawn.maximum.iterations} iterations."
    )
    notes.append(shared.conditioning_note(first.conditioning, "a point"))
    return notes


def _render(found: optimization.FrontierResult) -> CommandResult:
    book = found.book
    assets = found.points[0].optimized.assets
    table = Table(
        title=(
            f"Efficient frontier for the book's assets: {book.name}, "
            f"{book.as_of.isoformat()} (theoretical, ex ante)"
        ),
        columns=(
            Column("point", "Point", ColumnKind.INTEGER),
            Column("expected_return", "Expected return", ColumnKind.RATE),
            Column("volatility", "Volatility", ColumnKind.RATE),
            *(
                ()
                if found.robust is None
                else (Column("worst_case", "Worst case", ColumnKind.RATE),)
            ),
            *(
                ()
                if found.tail is None
                else (
                    Column("cvar", "CVaR (monthly)", ColumnKind.RATE),
                    Column("var", "VaR (monthly)", ColumnKind.RATE),
                )
            ),
            *(Column(_key(a), a, ColumnKind.RATE) for a in assets),
        ),
        rows=tuple(
            {
                "point": p.number,
                "expected_return": p.figures.expected_return.value
                if p.figures.expected_return is not None
                else None,
                "volatility": p.figures.volatility,
                **({} if p.worst_case is None else {"worst_case": p.worst_case}),
                **({} if p.tail is None else {"cvar": p.tail.cvar, "var": p.tail.var}),
                **{_key(a): p.weight(a) for a in assets},
            }
            for p in found.points
        ),
        footnotes=tuple(_notes(found)),
    )
    return CommandResult(
        command="frontier",
        table=table,
        data=_data(found),
        warnings=found.warnings,
        as_of=book.as_of,
        portfolio=book.name,
        schema_ref=SCHEMA,
        human_data=False,
    )


def _solved(opt: Optimized) -> Solved:
    """A frontier point's solve: every point is a least-risk program, never HRP."""
    assert opt.solved is not None
    return opt.solved
