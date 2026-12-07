"""`po optimize` -- a target allocation beside the book, with everything that produced it.

Thin: it reads the flags, opens the book and the history, calls
:func:`portable_core.services.optimization.run`, and lays the result out. The
table is the weights; every estimate, constraint and solver diagnostic is a
footnote in `table` and `markdown`, and a field in `json`. With
``--write-to``, the target is written into a custom `.bmk` as a dated
reconstitution by
:func:`portable_core.services.optimization_writeback.write_back`, and the
weights written are a column beside the solver's.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer

from portable_core.cli.context import parse_date
from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate
from portable_core.optimize.problem import Objective
from portable_core.services import optimization
from portable_core.services import optimization_writeback as writeback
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

SCHEMA = "po-optimize-1.1.json"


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
    write_to: Annotated[
        Path | None,
        typer.Option(
            "--write-to",
            help=(
                "Write the target into this custom .bmk as its membership from "
                "--effective-date's close. Needs --reason."
            ),
        ),
    ] = None,
    reason: Annotated[
        str | None,
        typer.Option("--reason", help="Why the target is written back: kept on the row."),
    ] = None,
    effective_date: Annotated[
        str | None,
        typer.Option(
            "--effective-date",
            help=(
                "The close the written membership holds from. Default: --as-of. After the "
                "file's latest membership, and not before --as-of."
            ),
        ),
    ] = None,
    precision: Annotated[
        str | None,
        typer.Option(
            "--precision",
            help=(
                f"What the written weights are stated to, by largest remainder. Default "
                f"{writeback.DEFAULT_PRECISION}."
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

    With --write-to, the target becomes a custom .bmk's membership from
    --effective-date's close: the weights stated to --precision by largest
    remainder so they sum to exactly 1, a weight that rounds to nothing
    dropped, and the reason and the hashes of every input kept on the row.
    It is added after the file's latest membership and rewrites nothing;
    `bmk build` carries the index forward. --dry-run does the write and rolls
    it back.
    """

    def action() -> CommandResult:
        stated = _write_back_flags(write_to, reason, effective_date, precision)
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
        found = optimization.run(book, history_index, request, repos=repos)
        written = None
        if write_to is not None:
            on, places = stated
            assert reason is not None
            assert places is not None
            with state.write_index(write_to) as index:
                written = writeback.write_back(
                    index, found, on=on or book.as_of, reason=reason, precision=places
                )
        return _render(found, write_to, written)

    state.dispatch(action)


def _write_back_flags(
    write_to: Path | None,
    reason: str | None,
    effective_date: str | None,
    precision: str | None,
) -> tuple[date | None, Decimal | None]:
    """The write-back's date and precision, checked before anything is solved."""
    if write_to is None:
        given = [
            flag
            for flag, value in (
                ("--reason", reason),
                ("--effective-date", effective_date),
                ("--precision", precision),
            )
            if value is not None
        ]
        if given:
            raise UsageError(
                f"{', '.join(given)} {'goes' if len(given) == 1 else 'go'} with --write-to, "
                "and only with it",
                remedy='po optimize ... --write-to MODEL.bmk --reason "..."',
            )
        return None, None
    if reason is None or not reason.strip():
        raise UsageError(
            "--write-to needs --reason: why the target is written back is kept on the row",
            remedy='--reason "Quarterly review: minimum variance under the policy bands."',
        )
    places = shared.number(precision, "--precision") or writeback.DEFAULT_PRECISION
    writeback.check_precision(places)
    return parse_date(effective_date, what="--effective-date"), places


def _write_back_json(path: Path, written: writeback.WriteBack) -> dict[str, Any]:
    shares = written.apportionment
    by_asset = {m.asset: m for m in written.members}
    return {
        "file": str(path),
        "index_name": written.index_name,
        "effective_date": written.effective_date.isoformat(),
        "previous_membership": None
        if written.previous is None
        else written.previous.isoformat(),
        "reason": written.reason,
        "reconstitution_id": written.reconstitution_id,
        "precision": shares.precision,
        "apportionment": "largest_remainder",
        "members": [
            {
                "asset": a.asset,
                "symbol": by_asset[a.asset].symbol,
                "security_id": by_asset[a.asset].security_id,
                "weight": a.written,
                "solver_weight": a.solved,
                "move": a.move,
            }
            for a in shares.kept
        ],
        "dropped": list(shares.dropped),
        "largest_move": shares.largest_move,
        "note": written.note,
        "build_required": True,
    }


def _data(
    found: optimization.Optimization, path: Path | None, written: writeback.WriteBack | None
) -> dict[str, Any]:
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
        "write_back": None
        if path is None or written is None
        else _write_back_json(path, written),
    }


def _write_back_note(path: Path, written: writeback.WriteBack) -> str:
    shares = written.apportionment
    count = len(written.members)
    after = (
        f", after its membership from {written.previous.isoformat()}"
        if written.previous is not None
        else ""
    )
    dropped = (
        f" Dropped, rounding to nothing: {shared.names(shares.dropped)}."
        if shares.dropped
        else ""
    )
    return (
        f"Written back to {path} ({written.index_name}) as its membership from "
        f"{written.effective_date.isoformat()}'s close{after}: {count} "
        f"{'member' if count == 1 else 'members'}, the weights stated to "
        f"{shares.precision} by largest remainder so they "
        f"sum to exactly 1; the largest move from the solver's weight is "
        f'{shares.largest_move}.{dropped} Reason given: "{written.reason}". Run `bmk build` to '
        "carry the index forward from that date."
    )


def _notes(
    found: optimization.Optimization, path: Path | None, written: writeback.WriteBack | None
) -> list[str]:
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
    if path is not None and written is not None:
        notes.append(_write_back_note(path, written))
    return notes


def _render(
    found: optimization.Optimization,
    path: Path | None = None,
    written: writeback.WriteBack | None = None,
) -> CommandResult:
    book = found.book
    shares = (
        {} if written is None else {a.asset: a.written for a in written.apportionment.lines}
    )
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
            *(() if written is None else (Column("written", "Written", ColumnKind.RATE),)),
        ),
        rows=tuple(
            {
                "asset": line.asset,
                "current": line.current,
                "target": line.target,
                "change": line.change,
                **({} if written is None else {"written": shares[line.asset]}),
            }
            for line in found.lines
        ),
        footnotes=tuple(_notes(found, path, written)),
    )
    return CommandResult(
        command="optimize",
        table=table,
        data=_data(found, path, written),
        warnings=found.warnings,
        as_of=book.as_of,
        portfolio=book.name,
        schema_ref=SCHEMA,
        human_data=False,
    )
