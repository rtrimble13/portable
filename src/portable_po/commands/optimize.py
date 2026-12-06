"""`po optimize` -- a target allocation beside the book, with everything that produced it.

Thin: it reads the flags, opens the book and the history, calls
:func:`portable_core.services.optimization.run`, and lays the result out. The
table is the weights; every estimate, constraint and solver diagnostic is a
footnote in `table` and `markdown`, and a field in `json`.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate, scientific
from portable_core.optimize.estimate import (
    CovarianceMethod,
    ExpectedReturns,
    Provenance,
    Ragged,
    ReturnsMethod,
)
from portable_core.optimize.problem import Objective
from portable_core.services import optimization
from portable_core.services.optimization_inputs import (
    DEFAULT_MONTHS,
    book_from_index,
    book_from_portfolio,
)
from portable_po import state

__all__ = ["DEFAULT_COVARIANCE", "SCHEMA", "optimize_command"]

SCHEMA = "po-optimize-1.0.json"

#: The owner's choice (ADR 0061, as built for #14): stated on every output.
DEFAULT_COVARIANCE = CovarianceMethod.LEDOIT_WOLF


def _choice[E: StrEnum](kind: type[E], text: str | None, flag: str) -> E | None:
    if text is None:
        return None
    try:
        return kind(text)
    except ValueError:
        raise UsageError(
            f"{flag} must be one of {', '.join(str(k) for k in kind)}, got {text!r}",
            value=text,
        ) from None


def _decimal(text: str | None, flag: str) -> Decimal | None:
    if text is None:
        return None
    try:
        return Decimal(text)
    except ArithmeticError:
        raise UsageError(f"{flag} must be a number, got {text!r}", value=text) from None


def optimize_command(
    objective: Annotated[
        str,
        typer.Option(
            "--objective",
            help="minimum_variance or mean_variance. Required: there is no default.",
        ),
    ],
    covariance: Annotated[
        str,
        typer.Option(
            "--covariance",
            help="ledoit_wolf (the default, stated on the output), sample, oas or ewma.",
        ),
    ] = str(DEFAULT_COVARIANCE),
    months: Annotated[
        int,
        typer.Option(
            "--months", help=f"Monthly returns in the window. Default {DEFAULT_MONTHS}."
        ),
    ] = DEFAULT_MONTHS,
    ragged: Annotated[
        str | None,
        typer.Option(
            "--ragged",
            help="Histories of different lengths: common (truncate) or pairwise (sample only).",
        ),
    ] = None,
    ewma_lambda: Annotated[
        str | None, typer.Option("--ewma-lambda", help="EWMA's decay. No default.")
    ] = None,
    allow_fewer_observations: Annotated[
        bool,
        typer.Option(
            "--allow-fewer-observations",
            help="Estimate from fewer months than assets, on purpose. Recorded on the result.",
        ),
    ] = False,
    expected: Annotated[
        str | None,
        typer.Option(
            "--expected",
            help="Mean-variance's expected returns: historical, equilibrium or supplied.",
        ),
    ] = None,
    expected_file: Annotated[
        Path | None,
        typer.Option(
            "--expected-file",
            help="For --expected supplied: a CSV of symbol,expected_return (annual fractions).",
        ),
    ] = None,
    risk_aversion: Annotated[
        str | None,
        typer.Option(
            "--risk-aversion",
            help="Mean-variance's delta, and equilibrium's. No default.",
        ),
    ] = None,
    riskless_return: Annotated[
        str | None,
        typer.Option(
            "--riskless-return",
            help="Cash's annual return, for historical expected returns over a .port.",
        ),
    ] = None,
    constraints: Annotated[
        Path | None,
        typer.Option(
            "--constraints",
            help="A TOML constraints file. Without one: fully invested and long-only.",
        ),
    ] = None,
    history: Annotated[
        Path | None,
        typer.Option(
            "--history",
            help=(
                "The .bmk the returns are read from. A .bmk book's own file by default; "
                "required for a .port."
            ),
        ),
    ] = None,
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
        request = _request(
            objective,
            covariance,
            months,
            ragged,
            ewma_lambda,
            allow_fewer_observations,
            expected,
            expected_file,
            risk_aversion,
            riskless_return,
            constraints,
        )
        kind, path = state.book_file()
        on = state.as_of()
        repos = None
        if kind == "bmk":
            index = state.open_index_file(path)
            book = book_from_index(index, on)
            history_index = state.open_index_file(history) if history else index
        else:
            if history is None:
                raise UsageError(
                    "a .port's returns are read from a .bmk that holds its securities",
                    remedy="Name it with --history FILE.bmk.",
                )
            ctx = state.open_portfolio()
            repos = ctx.require_portfolio()
            book = book_from_portfolio(
                repos,
                on,
                name=ctx.portfolio_name() or path.stem,
                staleness_tolerance_days=int(ctx.config.get("staleness_tolerance_days", 5)),
            )
            history_index = state.open_index_file(history)
        found = optimization.run(book, history_index, request, repos=repos)
        return _render(found)

    state.dispatch(action)


def _request(
    objective: str,
    covariance: str,
    months: int,
    ragged: str | None,
    ewma_lambda: str | None,
    allow_fewer: bool,
    expected: str | None,
    expected_file: Path | None,
    risk_aversion: str | None,
    riskless_return: str | None,
    constraints: Path | None,
) -> optimization.Request:
    method = _choice(ReturnsMethod, expected, "--expected")
    supplied = source = None
    if (method is ReturnsMethod.SUPPLIED) != (expected_file is not None):
        raise UsageError(
            "--expected-file goes with --expected supplied, and only with it",
            remedy="po optimize --expected supplied --expected-file views.csv ...",
        )
    if expected_file is not None:
        supplied, source = optimization.read_expected_file(expected_file)
    if months < 1:
        raise UsageError(f"--months must be at least 1, got {months}")
    chosen = _choice(Objective, objective, "--objective")
    assert chosen is not None
    cov = _choice(CovarianceMethod, covariance, "--covariance")
    assert cov is not None
    return optimization.Request(
        objective=chosen,
        covariance=cov,
        months=months,
        ragged=_choice(Ragged, ragged, "--ragged"),
        ewma_lambda=_decimal(ewma_lambda, "--ewma-lambda"),
        allow_fewer_observations=allow_fewer,
        expected=method,
        risk_aversion=_decimal(risk_aversion, "--risk-aversion"),
        riskless_return=_decimal(riskless_return, "--riskless-return"),
        supplied=supplied,
        supplied_source=source,
        constraints=constraints,
    )


# ── JSON ─────────────────────────────────────────────────────────────────────


def _provenance(found: Provenance) -> dict[str, Any]:
    return {
        "source": found.source,
        "method": found.method,
        "parameters": dict(found.parameters),
        "months": [m.isoformat() for m in found.months],
        "observations": found.observations,
        "input_hash": found.input_hash,
    }


def _expected(found: ExpectedReturns | None) -> dict[str, Any] | None:
    if found is None:
        return None
    return {
        **_provenance(found.provenance),
        "values": [
            {"asset": a, "value": v} for a, v in zip(found.assets, found.values, strict=True)
        ],
    }


def _figures(found: optimization.Figures) -> dict[str, Any]:
    ret = found.expected_return
    return {
        "expected_return": None if ret is None else ret.value,
        "expected_return_source": None if ret is None else ret.source,
        "volatility": found.volatility,
    }


def _data(found: optimization.Optimization) -> dict[str, Any]:
    book = found.book
    opt = found.optimized
    solved = opt.solved
    shape = opt.conditioning
    cov = found.covariance
    turnover = opt.turnover
    return {
        "theoretical": {"is_supplemental": True, "statement": optimization.THEORETICAL},
        "book": {
            "source": str(book.source),
            "name": book.name,
            "as_of": book.as_of.isoformat(),
            "total_market_value": book.total_market_value,
            "added": list(found.added),
        },
        "objective": {
            "name": str(opt.objective),
            "parameters": dict(opt.objective_parameters),
        },
        "covariance": {
            **_provenance(cov.provenance),
            "is_default": found.request.covariance is DEFAULT_COVARIANCE,
            "annualized_by": "x12",
            "short": list(cov.short),
            "coverage": [
                {
                    "asset": c.asset,
                    "observations": c.observations,
                    "first_month": None if c.first_month is None else c.first_month.isoformat(),
                    "riskless": c.riskless,
                }
                for c in cov.coverage
            ],
        },
        "expected_returns": _expected(found.expected),
        "current": _figures(found.current),
        "target": _figures(found.target),
        "constraints": [
            {
                "name": c.name,
                "kind": c.kind,
                "default": c.default,
                "active": c.active,
                "parameters": dict(c.parameters),
                "rows": [
                    {
                        "label": r.label,
                        "sense": r.sense,
                        "bound": r.bound,
                        "value": r.value,
                        "active": r.active,
                    }
                    for r in c.rows
                ],
            }
            for c in opt.constraints
        ],
        "active": list(opt.active),
        "turnover": None
        if turnover is None
        else {
            "one_way": turnover.one_way,
            "bought": turnover.bought,
            "sold": turnover.sold,
            "rotation": turnover.rotation,
        },
        "bands": [
            {
                "asset": b.asset,
                "target": b.target,
                "current": b.current,
                "achieved": b.achieved,
                "width": b.width,
                "held": b.held,
                "distance": b.distance,
            }
            for b in opt.bands
        ],
        "diagnostics": {
            "solver": solved.solver,
            "solver_version": solved.solver_version,
            "modeller": solved.modeller,
            "status": solved.status,
            "iterations": solved.iterations,
            "options": dict(solved.options),
            "feasibility_tolerance": solved.feasibility_tolerance,
            "max_violation": solved.max_violation,
            "primal_residual": solved.primal_residual,
            "dual_residual": solved.dual_residual,
            "duality_gap": solved.duality_gap,
            "conditioning": {
                "risky_assets": shape.risky,
                "rank": shape.rank,
                "condition_number": shape.condition,
                "degenerate": shape.degenerate,
            },
        },
        "hashes": {
            "book": found.hashes.book,
            "history": found.hashes.history,
            "expected_returns": found.hashes.expected,
            "constraints": found.hashes.constraints,
            "parameters": found.hashes.parameters,
        },
    }


# ── the table ────────────────────────────────────────────────────────────────


def _names(items: Sequence[str]) -> str:
    return ", ".join(items) if items else "none"


def _notes(found: optimization.Optimization) -> list[str]:
    opt = found.optimized
    cov = found.covariance.provenance
    notes = [optimization.THEORETICAL]
    if opt.objective is Objective.MINIMUM_VARIANCE:
        notes.append("Objective: minimum variance.")
    else:
        notes.append(
            "Objective: mean-variance, expected return less delta / 2 x variance, delta "
            f"{dict(opt.objective_parameters)['risk_aversion']}."
        )
    default = " (the default)" if found.request.covariance is DEFAULT_COVARIANCE else ""
    shrink = dict(cov.parameters).get("shrinkage")
    notes.append(
        f"Covariance: {cov.method}{default}"
        + (f", shrinkage {shrink}" if shrink else "")
        + f", from {cov.observations} monthly total returns, "
        f"{cov.first_month.isoformat() if cov.first_month else '-'} to "
        f"{cov.last_month.isoformat() if cov.last_month else '-'}, in {cov.source}; "
        "annualized x12."
    )
    if found.expected is not None:
        e = found.expected.provenance
        notes.append(f"Expected returns: {e.method}, from {e.source}; annualized.")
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
    applied = [f"{c.name} (default)" if c.default else c.name for c in opt.constraints]
    notes.append(f"Constraints: {_names(applied)}. Active at the target: {_names(opt.active)}.")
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
    s = opt.solved
    notes.append(
        f"Solver: {s.solver} {s.solver_version} through {s.modeller}, {s.status} in "
        f"{s.iterations} iterations; primal residual {scientific(s.primal_residual)}, "
        f"dual residual {scientific(s.dual_residual)}, duality gap "
        f"{scientific(s.duality_gap)}; worst constraint violation "
        f"{scientific(s.max_violation)} (tolerance {scientific(s.feasibility_tolerance)})."
    )
    shape = opt.conditioning
    notes.append(
        f"Covariance of the {shape.risky} assets with variance: rank {shape.rank}"
        + (
            f", condition number {shape.condition.quantize(Decimal('1'))}."
            if shape.condition is not None
            else ", singular: the target may not be the only optimum."
        )
    )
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
