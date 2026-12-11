"""`po frontier` -- the constrained efficient frontier, with the book placed beside it.

Thin: it reads the flags, opens the book and the history, calls
:func:`portable_core.services.optimization.draw_frontier`, and lays the result
out. One row per point: its expected return, its volatility and its weights.
The estimates, the constraints and the solver's diagnostics across the points
are footnotes in `table` and `markdown`, and fields in `json`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

import typer

from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate, scientific
from portable_core.optimize.problem import FRONTIER_POINTS, Optimized
from portable_core.optimize.program import Solved
from portable_core.services import optimization
from portable_core.services.optimization_inputs import DEFAULT_MONTHS
from portable_po import state
from portable_po.commands import _shared as shared
from portable_po.commands._shared import (
    DEFAULT_COVARIANCE,
    ConstraintsOption,
    CovarianceOption,
    EwmaOption,
    ExpectedFileOption,
    FewerOption,
    HistoryOption,
    MonthsOption,
    RaggedOption,
    RisklessOption,
)

__all__ = ["SCHEMA", "frontier_command"]

SCHEMA = "po-frontier-1.0.json"


def frontier_command(
    expected: Annotated[
        str,
        typer.Option(
            "--expected",
            help="historical, equilibrium or supplied. Required: there is no default.",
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
            help="Equilibrium expected returns' delta, and only theirs. No default.",
        ),
    ] = None,
    riskless_return: RisklessOption = None,
    constraints: ConstraintsOption = None,
    history: HistoryOption = None,
) -> None:
    """The constrained efficient frontier, and the book beside it.

    Points are spaced evenly in expected return, from the constrained
    minimum-variance portfolio to the constrained maximum-return one; each is
    the least variance for at least its expected return, under the same
    constraints. The book is placed by its own expected return and
    volatility. Expected returns are named: they have no default.

    Theoretical: allocations no assets earned a return on. Never linked to a
    track record (PORT-GIPS-J04).
    """

    def action() -> CommandResult:
        if not FRONTIER_POINTS[0] <= points <= FRONTIER_POINTS[1]:
            raise UsageError(
                f"--points must be {FRONTIER_POINTS[0]} to {FRONTIER_POINTS[1]}, got {points}"
            )
        request = optimization.FrontierRequest(
            points=points,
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
    return {
        "theoretical": shared.theoretical(),
        "book": shared.book_json(found.book, found.added),
        "current": shared.figures_json(found.current),
        "covariance": shared.covariance_json(found.covariance, found.request),
        "expected_returns": shared.expected_json(found.expected),
        "frontier": {
            "spacing": "even_in_expected_return",
            "points_requested": found.request.points,
            "single_point": drawn.single,
            "lowest_expected_return": drawn.lowest,
            "highest_expected_return": drawn.highest,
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
        "hashes": shared.hashes_json(found.hashes),
    }


def _span(values: list[Decimal | None]) -> str:
    known = [v for v in values if v is not None]
    return scientific(max(known)) if known else scientific(None)


def _notes(found: optimization.FrontierResult) -> list[str]:
    drawn = found.frontier
    first = found.points[0].optimized
    notes = [optimization.THEORETICAL]
    if drawn.single:
        notes.append(
            "Frontier: the constraints leave one expected return, so the frontier is one "
            "point, the constrained minimum-variance portfolio."
        )
    else:
        notes.append(
            f"Frontier: {len(found.points)} points evenly spaced in expected return, from "
            f"the constrained minimum-variance portfolio ({rate(drawn.lowest)}) to the "
            f"constrained maximum-return one ({rate(drawn.highest)}). Each is the least "
            "variance for at least its expected return, under the same constraints."
        )
    notes.append(shared.covariance_note(found.covariance, found.request))
    notes.append(shared.expected_note(found.expected))
    book_return = found.current.expected_return
    assert book_return is not None
    notes.append(
        f"The book, ex ante: expected return {rate(book_return.value)}, volatility "
        f"{rate(found.current.volatility)}."
    )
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
        f"{scientific(s.feasibility_tolerance)}). The maximum return was found "
        f"{drawn.maximum.status} in {drawn.maximum.iterations} iterations."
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
            *(Column(_key(a), a, ColumnKind.RATE) for a in assets),
        ),
        rows=tuple(
            {
                "point": p.number,
                "expected_return": p.figures.expected_return.value
                if p.figures.expected_return is not None
                else None,
                "volatility": p.figures.volatility,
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
    """A frontier point's solve: every point is a least-variance program, never HRP."""
    assert opt.solved is not None
    return opt.solved
