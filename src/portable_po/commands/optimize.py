"""`po optimize` -- a target allocation beside the book, with everything that produced it.

Thin: it reads the flags, opens the book and the history, calls
:func:`portable_core.services.optimization.run`, and lays the result out. The
table is the weights; every estimate, constraint and solver diagnostic is a
footnote in `table` and `markdown`, and a field in `json`. For risk parity,
HRP and maximum diversification, each asset's share of the target's risk is
a column. With ``--scenarios``, the book's and the target's monthly CVaR
and VaR are footnotes and a field, and minimum CVaR, log utility and a
``[cvar]`` cap can be solved. Robust mean-variance reports the worst
expected return within its ellipsoid, and resampled mean-variance each
weight's spread across its draws, as a column. With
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
from portable_core.formatters import (
    Column,
    ColumnKind,
    CommandResult,
    Table,
    rate,
    scientific,
)
from portable_core.optimize.methods import Linkage
from portable_core.optimize.problem import Objective, Optimized
from portable_core.services import optimization
from portable_core.services import optimization_writeback as writeback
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

__all__ = ["DEFAULT_COVARIANCE", "SCHEMA", "optimize_command"]

SCHEMA = "po-optimize-1.5.json"


def optimize_command(
    objective: Annotated[
        str,
        typer.Option(
            "--objective",
            help=(
                "minimum_variance, mean_variance, robust_mean_variance (with "
                "--robust-confidence), resampled_mean_variance (with --resamples and "
                "--resample-seed), minimum_cvar or log_utility (each with --scenarios), "
                "risk_parity, hrp or maximum_diversification. Required: there is no "
                "default."
            ),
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
            help=(
                "Mean-variance's expected returns, and Monte Carlo scenarios': historical, "
                "equilibrium, supplied or black_litterman (with --views and --prior), whose "
                "posterior covariance is also the risk model of any objective."
            ),
        ),
    ] = None,
    expected_file: ExpectedFileOption = None,
    risk_aversion: Annotated[
        str | None,
        typer.Option(
            "--risk-aversion",
            help="Mean-variance's delta, and equilibrium's and Black-Litterman's. No default.",
        ),
    ] = None,
    riskless_return: RisklessOption = None,
    constraints: ConstraintsOption = None,
    history: HistoryOption = None,
    scenarios: ScenariosOption = None,
    scenario_count: ScenarioCountOption = None,
    block_length: BlockLengthOption = None,
    seed: SeedOption = None,
    confidence: ConfidenceOption = None,
    views: ViewsOption = None,
    prior: PriorOption = None,
    tau: TauOption = None,
    robust_confidence: RobustConfidenceOption = None,
    resamples: Annotated[
        int | None,
        typer.Option(
            "--resamples",
            help=(
                "Resampled mean-variance's draws, each a history as long as the one read, "
                "estimated as it was. No default."
            ),
        ),
    ] = None,
    resample_seed: Annotated[
        int | None,
        typer.Option(
            "--resample-seed",
            help=(
                "The draws' seed, PCG64: the same seed, the same draws. Its own, not "
                "--seed's. No default."
            ),
        ),
    ] = None,
    risk_budgets: Annotated[
        Path | None,
        typer.Option(
            "--risk-budgets",
            help=(
                "Risk parity's budgets: a CSV of symbol,budget, one row per asset with "
                "variance, each positive, summing to exactly 1. Default: equal, stated."
            ),
        ),
    ] = None,
    linkage: Annotated[
        str | None,
        typer.Option(
            "--linkage",
            help="HRP's clustering: single, complete, average or ward. Default single, stated.",
        ),
    ] = None,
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
    so is the risk aversion: neither has a default.

    Risk parity (--risk-budgets), HRP (--linkage) and maximum diversification
    read risk alone. Each holds cash at its current weight and spreads the
    rest; risk parity and HRP take no constraints file, being exact only fully
    invested and long-only. Each asset's share of the target's risk is
    reported beside its weight.

    Minimum CVaR (--scenarios, --confidence) is the least mean loss in the
    worst months of a scenario set: historical months, a seeded block
    bootstrap, or seeded Monte Carlo draws. A constraints file's [cvar] caps
    it beside any solved objective. Each is refused without scenarios, never
    approximated from a covariance. CVaR and VaR are monthly, never
    annualized, at one confidence, 0.95 unless stated. The target is reported
    with each side's expected return and volatility, ex ante, every
    constraint and whether it binds, the turnover, and the solver's status,
    iterations, residuals and version.

    Black-Litterman (--expected black_litterman) blends the equilibrium
    pi = delta Sigma w, read from --prior (the book's weights, or a .bmk's),
    with the views of a --views file, He and Litterman's way, a view's
    variance Idzorek's where it states a confidence. Its posterior returns
    and covariance are what every objective then reads. tau defaults to one
    over the months the covariance read, stated on the output.

    Log utility (Kelly) is the most mean monthly log growth over --scenarios,
    solved exactly, with no fractional Kelly. Robust mean-variance takes the
    worst expected return within an ellipsoid sized by --robust-confidence;
    its Omega is a historical mean's sampling error, or Black-Litterman's
    posterior uncertainty, and is refused for equilibrium or supplied
    returns. Resampled mean-variance averages mean-variance over --resamples
    draws from --resample-seed, each re-estimated the same way, and reports
    each weight's spread.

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
        budgets = source = None
        if risk_budgets is not None:
            budgets, source = optimization.read_risk_budgets_file(risk_budgets)
        request = optimization.Request(
            objective=chosen,
            risk_budgets=budgets,
            risk_budgets_source=source,
            linkage=shared.choice(Linkage, linkage, "--linkage"),
            resamples=resamples,
            resample_seed=resample_seed,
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
            "findings": dict(opt.findings),
            "risk_budgets_source": found.request.risk_budgets_source,
        },
        "risk": _risk_json(found),
        "covariance": shared.covariance_json(found.covariance, found.request),
        "expected_returns": shared.expected_json(found.expected),
        "current": shared.figures_json(found.current),
        "target": shared.figures_json(found.target),
        "tail_risk": shared.tail_json(found.tail),
        "constraints": shared.constraints_json(opt),
        "active": list(opt.active),
        "turnover": shared.turnover_json(opt),
        "bands": shared.bands_json(opt),
        "diagnostics": {
            **_solve_json(opt),
            "conditioning": shared.conditioning_json(opt.conditioning),
        },
        "black_litterman": shared.black_litterman_json(found.black_litterman),
        "robust": shared.robust_json(found.robust),
        "log_utility": _growth_json(found.growth),
        "resampling": _resampling_json(found),
        "hashes": shared.hashes_json(found.hashes),
        "write_back": None
        if path is None or written is None
        else _write_back_json(path, written),
    }


def _growth_json(found: optimization.GrowthReport | None) -> dict[str, Any] | None:
    if found is None:
        return None
    return {
        "horizon": "monthly",
        "annualized": False,
        "measure": "mean of ln(1 + R_t w) over the scenarios",
        "scenarios": found.scenarios,
        "current": found.current,
        "target": found.target,
    }


def _resampling_json(found: optimization.Optimization) -> dict[str, Any] | None:
    record = found.optimized.resampling
    if record is None:
        return None
    asked = record.resample
    return {
        "count": asked.count,
        "seed": asked.seed,
        "generator": "PCG64",
        "observations": asked.observations,
        "distribution": "multivariate normal at the stated expected returns and covariance",
        "covariance": str(asked.method),
        "ewma_lambda": asked.ewma_lambda,
        "expected": "sample mean",
        "spread": [
            {"asset": a, "sd": sd}
            for a, sd in zip(found.optimized.assets, record.spread, strict=True)
        ],
        "solver": record.solver,
        "solver_version": record.solver_version,
        "modeller": record.modeller,
        "iterations": None
        if record.iterations is None
        else {"fewest": record.iterations[0], "most": record.iterations[1]},
        "max_violation": record.max_violation,
        "average_violation": record.average_violation,
    }


def _solve_json(opt: Optimized) -> dict[str, Any]:
    """The solve's diagnostics; null for HRP, which solves nothing, and for
    resampling, whose many solves are recorded under ``resampling``."""
    if opt.solved is not None:
        return shared.solve_json(opt.solved)
    return {
        "solver": None,
        "solver_version": None,
        "modeller": None,
        "status": None,
        "iterations": None,
        "options": None,
        "feasibility_tolerance": None,
        "max_violation": None,
        "primal_residual": None,
        "dual_residual": None,
        "duality_gap": None,
    }


def _risk_json(found: optimization.Optimization) -> dict[str, Any] | None:
    risk = found.risk
    if risk is None:
        return None
    return {
        "shares": [
            {"asset": line.asset, "share": risk.shares[line.asset]} for line in found.lines
        ],
        "diversification_ratio": None
        if found.request.objective is not Objective.MAXIMUM_DIVERSIFICATION
        else {"current": risk.current_ratio, "target": risk.target_ratio},
    }


def _objective_note(found: optimization.Optimization) -> str:
    opt = found.optimized
    parameters = dict(opt.objective_parameters)
    findings = dict(opt.findings)
    held = [
        f"{key.removeprefix('cash_held.')} at {rate(Decimal(value))}"
        for key, value in parameters.items()
        if key.startswith("cash_held.")
    ]
    cash = (
        f" Cash held at its current weight ({', '.join(held)}); the rest spread over the "
        "assets with variance."
        if held
        else ""
    )
    match opt.objective:
        case Objective.MINIMUM_VARIANCE:
            return "Objective: minimum variance."
        case Objective.MINIMUM_CVAR:
            default = (
                " (the default)" if found.tail and found.tail.setting.confidence_default else ""
            )
            return (
                "Objective: minimum CVaR, the least mean monthly loss in the worst "
                f"{rate(1 - Decimal(parameters['confidence']))} of the scenarios, at a "
                f"confidence of {parameters['confidence']}{default}: Rockafellar and "
                "Uryasev's linear program over the scenarios, with no normal approximation."
            )
        case Objective.MEAN_VARIANCE:
            return (
                "Objective: mean-variance, expected return less delta / 2 x variance, delta "
                f"{parameters['risk_aversion']}."
            )
        case Objective.ROBUST_MEAN_VARIANCE:
            return (
                "Objective: robust mean-variance, the worst expected return within the "
                "ellipsoid less delta / 2 x variance, delta "
                f"{parameters['risk_aversion']}, kappa {parameters['kappa']} at a "
                f"confidence of {parameters['robust_confidence']}."
            )
        case Objective.RESAMPLED_MEAN_VARIANCE:
            record = opt.resampling
            assert record is not None
            took = (
                f", in {record.iterations[0]} to {record.iterations[1]} iterations"
                if record.iterations is not None
                else ""
            )
            return (
                "Objective: resampled mean-variance (Michaud), mean-variance at delta "
                f"{parameters['risk_aversion']} averaged over {parameters['resamples']} "
                f"draws, seed {parameters['seed']} (PCG64), each "
                f"{parameters['observations']} months from the multivariate normal at the "
                "stated expected returns and covariance, estimated by the sample mean and "
                f"the {parameters['covariance']} covariance, and solved under the same "
                f"constraints by {record.solver} {record.solver_version}{took}; worst "
                f"violation {scientific(record.max_violation)} over the draws and "
                f"{scientific(record.average_violation)} at the average. Spread: each "
                "weight's standard deviation across the draws."
            )
        case Objective.LOG_UTILITY:
            growth = found.growth
            assert growth is not None
            book = (
                "none (a scenario loses it all)"
                if growth.current is None
                else rate(growth.current)
            )
            return (
                "Objective: log utility (Kelly), the most mean monthly log growth, "
                f"ln(1 + R_t w) averaged over the {parameters['scenarios']} scenarios, "
                "solved exactly on the exponential cone; its risk aversion is one, and no "
                f"fractional Kelly is offered. Monthly log growth: {book} for the book, "
                f"{rate(growth.target)} at the target, never annualized."
            )
        case Objective.RISK_PARITY:
            budgets = (
                "equal risk budgets (the default)"
                if parameters["risk_budgets"] == "equal"
                else f"the risk budgets stated in {found.request.risk_budgets_source}"
            )
            return (
                f"Objective: risk parity (Spinu's convex form), {budgets}: each asset's share "
                "of the target's variance is its budget. Long-only and fully invested; no "
                f"constraints file is taken.{cash}"
            )
        case Objective.HRP:
            default = " (the default)" if parameters["linkage_default"] == "true" else ""
            return (
                f"Objective: hierarchical risk parity, {parameters['linkage']} "
                f"linkage{default} on correlation distance, the leaves in the tree's order "
                f"({findings['leaf_order'].replace(',', ', ')}), each split weighted by "
                "inverse cluster variance. Long-only and fully invested; no constraints "
                f"file is taken.{cash}"
            )
    assert found.risk is not None
    ratios = found.risk
    current = "none" if ratios.current_ratio is None else f"{ratios.current_ratio:.4f}"
    target = "none" if ratios.target_ratio is None else f"{ratios.target_ratio:.4f}"
    return (
        "Objective: maximum diversification, the most weighted-average volatility per unit "
        f"of volatility, by Dinkelbach's method in {findings['dinkelbach_steps']} steps. "
        f"Diversification ratio {current} for the book, {target} at the target.{cash}"
    )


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
    notes = [optimization.THEORETICAL, _objective_note(found)]
    notes.append(shared.covariance_note(found.covariance, found.request))
    if found.black_litterman is not None:
        notes.extend(shared.black_litterman_notes(found.black_litterman))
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
    if found.robust is not None:
        notes.extend(shared.robust_notes(found.robust, "at the target"))
    if found.tail is not None:
        notes.extend(shared.tail_notes(found.tail, "at the target"))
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
    if found.risk is not None:
        notes.append(
            "Risk share: each asset's part of the target's variance, w_i (Sigma w)_i / "
            "w' Sigma w, computed from the weights in Decimal; the shares sum to 1."
        )
    if opt.solved is not None:
        notes.append(shared.solver_note(opt.solved))
    elif opt.resampling is None:
        notes.append(
            "Solver: none. HRP is an algorithm, not a program: each step is fixed by the "
            "covariance and the assets' order, and its weights are checked against the "
            "budget and long-only rows."
        )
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
    bl = found.black_litterman
    views = (
        {}
        if bl is None
        else {
            a: (bl.posterior.equilibrium.of(a), bl.posterior.expected.of(a))
            for a in bl.posterior.expected.assets
        }
    )
    record = found.optimized.resampling
    spread = (
        None
        if record is None
        else dict(zip(found.optimized.assets, record.spread, strict=True))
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
            *(
                ()
                if found.risk is None
                else (Column("risk_share", "Risk share", ColumnKind.RATE),)
            ),
            *(() if spread is None else (Column("spread", "Spread", ColumnKind.RATE),)),
            *(
                ()
                if bl is None
                else (
                    Column("equilibrium", "Equilibrium", ColumnKind.RATE),
                    Column("posterior", "Posterior", ColumnKind.RATE),
                )
            ),
        ),
        rows=tuple(
            {
                "asset": line.asset,
                "current": line.current,
                "target": line.target,
                "change": line.change,
                **({} if written is None else {"written": shares[line.asset]}),
                **({} if found.risk is None else {"risk_share": found.risk.shares[line.asset]}),
                **({} if spread is None else {"spread": spread[line.asset]}),
                **(
                    {}
                    if bl is None
                    else {
                        "equilibrium": views[line.asset][0],
                        "posterior": views[line.asset][1],
                    }
                ),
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
