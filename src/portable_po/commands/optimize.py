"""`po optimize` -- a target allocation beside the book, with everything that produced it.

Thin: it reads the flags, opens the book and the history, calls
:func:`portable_core.services.optimization.run`, and lays the result out. The
table is the weights; every estimate, constraint and solver diagnostic is a
footnote in `table` and `markdown`, and a field in `json`.
"""

from __future__ import annotations

from typing import Annotated, Any

import typer

from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate
from portable_core.optimize.problem import Objective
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

__all__ = ["DEFAULT_COVARIANCE", "SCHEMA", "optimize_command"]

SCHEMA = "po-optimize-1.0.json"


def optimize_command(
    objective: Annotated[
        str,
        typer.Option(
            "--objective",
            help="minimum_variance or mean_variance. Required: there is no default.",
        ),
    ],
    covariance: CovarianceOption = str(DEFAULT_COVARIANCE),
    months: MonthsOption = DEFAULT_MONTHS,
    ragged: RaggedOption = None,
    ewma_lambda: EwmaOption = None,
    allow_fewer_observations: FewerOption = False,
    expected: Annotated[
        str | None,
        typer.Option(
            "--expected",
            help="Mean-variance's expected returns: historical, equilibrium or supplied.",
        ),
    ] = None,
    expected_file: ExpectedFileOption = None,
    risk_aversion: Annotated[
        str | None,
        typer.Option(
            "--risk-aversion",
            help="Mean-variance's delta, and equilibrium's. No default.",
        ),
    ] = None,
    riskless_return: RisklessOption = None,
    constraints: ConstraintsOption = None,
    history: HistoryOption = None,
) -> None:
    """A target allocation, beside the book's current weights.

    The book is a custom .bmk's declared weights (--bmk) or a .port's holdings
    (--port) on --as-of. The covariance is estimated from the monthly total
    returns a .bmk stores; expected returns, for mean-variance, are named, and
    so is the risk aversion: neither has a default. The target is reported
    with each side's expected return and volatility, ex ante, every
    constraint and whether it binds, the turnover, and the solver's status,
    iterations, residuals and version.

    Theoretical: an allocation no assets earned a return on. It is never
    linked to a track record (PORT-GIPS-J04).
    """

    def action() -> CommandResult:
        chosen = shared.choice(Objective, objective, "--objective")
        assert chosen is not None
        request = optimization.Request(
            objective=chosen,
            **shared.estimation(
                command="optimize",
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
        return _render(optimization.run(book, history_index, request, repos=repos))

    state.dispatch(action)


def _data(found: optimization.Optimization) -> dict[str, Any]:
    opt = found.optimized
    return {
        "theoretical": shared.theoretical(),
        "book": shared.book_json(found.book, found.added),
        "objective": {
            "name": str(opt.objective),
            "parameters": dict(opt.objective_parameters),
        },
        "covariance": shared.covariance_json(found.covariance, found.request),
        "expected_returns": shared.expected_json(found.expected),
        "current": shared.figures_json(found.current),
        "target": shared.figures_json(found.target),
        "constraints": shared.constraints_json(opt),
        "active": list(opt.active),
        "turnover": shared.turnover_json(opt),
        "bands": shared.bands_json(opt),
        "diagnostics": {
            **shared.solve_json(opt.solved),
            "conditioning": shared.conditioning_json(opt.conditioning),
        },
        "hashes": shared.hashes_json(found.hashes),
    }


def _notes(found: optimization.Optimization) -> list[str]:
    opt = found.optimized
    notes = [optimization.THEORETICAL]
    if opt.objective is Objective.MINIMUM_VARIANCE:
        notes.append("Objective: minimum variance.")
    else:
        notes.append(
            "Objective: mean-variance, expected return less delta / 2 x variance, delta "
            f"{dict(opt.objective_parameters)['risk_aversion']}."
        )
    notes.append(shared.covariance_note(found.covariance, found.request))
    if found.expected is not None:
        notes.append(shared.expected_note(found.expected))
        assert found.current.expected_return is not None
        assert found.target.expected_return is not None
        notes.append(
            f"Expected return, ex ante: {rate(found.current.expected_return.value)} for the "
            f"book, {rate(found.target.expected_return.value)} at the target."
        )
    notes.append(
        f"Volatility, ex ante and annualized: {rate(found.current.volatility)} for the "
        f"book, {rate(found.target.volatility)} at the target."
    )
    notes.append(shared.constraints_note(opt, "at the target"))
    if opt.turnover is not None:
        t = opt.turnover
        notes.append(
            f"Turnover, one-way and cash included: {rate(t.one_way)}. Securities bought "
            f"{rate(t.bought)}, sold {rate(t.sold)}; rotation {rate(t.rotation)}."
        )
    for band in opt.bands:
        how = "held where it was" if band.held else "pulled into its band"
        notes.append(
            f"Band on {band.asset}: target {rate(band.target)}, width {rate(band.width)}; "
            f"{how}, at {rate(band.achieved)}."
        )
    notes.append(shared.solver_note(opt.solved))
    notes.append(shared.conditioning_note(opt.conditioning, "the target"))
    return notes


def _render(found: optimization.Optimization) -> CommandResult:
    book = found.book
    table = Table(
        title=(
            f"Target beside the book: {book.name}, {book.as_of.isoformat()} "
            "(theoretical, ex ante)"
        ),
        columns=(
            Column("asset", "Asset"),
            Column("current", "Current", ColumnKind.RATE),
            Column("target", "Target", ColumnKind.RATE),
            Column("change", "Change", ColumnKind.RATE),
        ),
        rows=tuple(
            {
                "asset": line.asset,
                "current": line.current,
                "target": line.target,
                "change": line.change,
            }
            for line in found.lines
        ),
        footnotes=tuple(_notes(found)),
    )
    return CommandResult(
        command="optimize",
        table=table,
        data=_data(found),
        warnings=found.warnings,
        as_of=book.as_of,
        portfolio=book.name,
        schema_ref=SCHEMA,
        human_data=False,
    )
