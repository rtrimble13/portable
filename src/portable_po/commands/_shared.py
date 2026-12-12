"""What `po`'s commands share: the estimation flags, the book, the record.

`po optimize` and `po frontier` estimate the same way from the same flags,
read the book the same way, and report what produced their answer in the same
shape, so a consumer reads a frontier's covariance or a point's diagnostics
exactly as it reads a target's. `po propose --tax-aware` and `po rebalance`
share the tax-aware solve, and so its integer limits (issue #36).
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Final

import typer

from portable_core.domain.book import Book
from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, Table, rate, scientific
from portable_core.optimize.black_litterman import ViewKind
from portable_core.optimize.estimate import (
    CovarianceEstimate,
    CovarianceMethod,
    ExpectedReturns,
    Provenance,
    Ragged,
    ReturnsMethod,
    ScenarioMethod,
)
from portable_core.optimize.problem import Conditioning, Optimized
from portable_core.optimize.program import Solved
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import optimization
from portable_core.services.optimization_inputs import (
    DEFAULT_MONTHS,
    book_from_index,
    book_from_portfolio,
)
from portable_core.services.proposal import Limits
from portable_core.services.tail_risk import DEFAULT_CONFIDENCE, TailFigures
from portable_po import state

#: The owner's choice (ADR 0061, as built for #14): stated on every output.
DEFAULT_COVARIANCE = CovarianceMethod.LEDOIT_WOLF

# ── the flags ────────────────────────────────────────────────────────────────

CovarianceOption = Annotated[
    str,
    typer.Option(
        "--covariance",
        help="ledoit_wolf (the default, stated on the output), sample, oas or ewma.",
    ),
]
MonthsOption = Annotated[
    int,
    typer.Option("--months", help=f"Monthly returns in the window. Default {DEFAULT_MONTHS}."),
]
RaggedOption = Annotated[
    str | None,
    typer.Option(
        "--ragged",
        help="Histories of different lengths: common (truncate) or pairwise (sample only).",
    ),
]
EwmaOption = Annotated[
    str | None, typer.Option("--ewma-lambda", help="EWMA's decay. No default.")
]
FewerOption = Annotated[
    bool,
    typer.Option(
        "--allow-fewer-observations",
        help="Estimate from fewer months than assets, on purpose. Recorded on the result.",
    ),
]
ExpectedFileOption = Annotated[
    Path | None,
    typer.Option(
        "--expected-file",
        help="For --expected supplied: a CSV of symbol,expected_return (annual fractions).",
    ),
]
RisklessOption = Annotated[
    str | None,
    typer.Option(
        "--riskless-return",
        help="Cash's annual return, for historical expected returns over a .port.",
    ),
]
ConstraintsOption = Annotated[
    Path | None,
    typer.Option(
        "--constraints",
        help="A TOML constraints file. Without one: fully invested and long-only.",
    ),
]
HistoryOption = Annotated[
    Path | None,
    typer.Option(
        "--history",
        help=(
            "The .bmk the returns are read from. A .bmk book's own file by default; "
            "required for a .port."
        ),
    ),
]
ScenariosOption = Annotated[
    str | None,
    typer.Option(
        "--scenarios",
        help=(
            "Monthly scenarios for CVaR: historical, block_bootstrap or monte_carlo. No "
            "default: minimum CVaR, a [cvar] cap and --risk cvar refuse without them. With "
            "any objective, the book's and the target's monthly CVaR and VaR are reported."
        ),
    ),
]
ScenarioCountOption = Annotated[
    int | None,
    typer.Option(
        "--scenario-count", help="How many scenarios a bootstrap or Monte Carlo draws."
    ),
]
BlockLengthOption = Annotated[
    int | None,
    typer.Option("--block-length", help="A bootstrap's run of consecutive months."),
]
SeedOption = Annotated[
    int | None,
    typer.Option("--seed", help="A drawn set's seed: the same seed, the same scenarios."),
]
ConfidenceOption = Annotated[
    str | None,
    typer.Option(
        "--confidence",
        help=(
            f"CVaR's confidence, strictly between 0 and 1. Default {DEFAULT_CONFIDENCE}, "
            "stated on the output. One for the objective, a [cvar] cap and the report."
        ),
    ),
]

ViewsOption = Annotated[
    Path | None,
    typer.Option(
        "--views",
        help=(
            "For --expected black_litterman: a TOML file of [[view]] tables, absolute or "
            "relative, each with its return (annualized, in excess of the riskless rate), "
            "its source and its date, and optionally Idzorek's confidence."
        ),
    ),
]
PriorOption = Annotated[
    str | None,
    typer.Option(
        "--prior",
        help=(
            f"For --expected black_litterman: the weights pi = delta Sigma w is read from, "
            f"`{optimization.PRIOR_BOOK}` for the book's own or a .bmk for an index's. No "
            "default."
        ),
    ),
]
RobustConfidenceOption = Annotated[
    str | None,
    typer.Option(
        "--robust-confidence",
        help=(
            "Robust mean-variance's: the probability that the ellipsoid around the "
            "expected returns holds the true mean, strictly between 0 and 1; kappa is "
            "the root of chi-square's quantile there. No default."
        ),
    ),
]
TauOption = Annotated[
    str | None,
    typer.Option(
        "--tau",
        help=(
            "Black-Litterman's tau, the prior's uncertainty as a share of the covariance. "
            "Default one over the months the covariance read, stated on the output."
        ),
    ),
]


MinTradeOption = Annotated[
    str | None,
    typer.Option(
        "--min-trade",
        help=(
            "Each account's buy or sale of an instrument, all its lots together, is "
            "nothing or at least this many dollars. No default."
        ),
    ),
]
MinPositionOption = Annotated[
    str | None,
    typer.Option(
        "--min-position",
        help=(
            "A holding the trades buy or sell ends at nothing or at least this many "
            "dollars. One they leave alone is left alone, and listed. No default."
        ),
    ),
]
MaxHoldingsOption = Annotated[
    int | None,
    typer.Option(
        "--max-holdings",
        help=(
            "Each account ends holding at most this many instruments, cash not counted, "
            "what --hold keeps included. No default."
        ),
    ),
]

#: Stated wherever an integer limit is asked for: how it is held.
LIMITS: Final = (
    "Each limit is a constraint of the solve, a binary per account and instrument, and "
    "is checked again in Decimal on the replayed trades; where an account holds "
    "fractions, a minimum carries a margin of one millionth of a unit for rounding."
)


def choice[E: StrEnum](kind: type[E], text: str | None, flag: str) -> E | None:
    if text is None:
        return None
    try:
        return kind(text)
    except ValueError:
        raise UsageError(
            f"{flag} must be one of {', '.join(str(k) for k in kind)}, got {text!r}",
            value=text,
        ) from None


def number(text: str | None, flag: str) -> Decimal | None:
    if text is None:
        return None
    try:
        return Decimal(text)
    except ArithmeticError:
        raise UsageError(f"{flag} must be a number, got {text!r}", value=text) from None


def estimation(
    *,
    command: str,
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
    scenarios: str | None = None,
    scenario_count: int | None = None,
    block_length: int | None = None,
    seed: int | None = None,
    confidence: str | None = None,
    views: Path | None = None,
    prior: str | None = None,
    tau: str | None = None,
    robust_confidence: str | None = None,
) -> dict[str, Any]:
    """The shared fields of a request, read from the flags: keywords for its class."""
    method = choice(ReturnsMethod, expected, "--expected")
    supplied = source = None
    if (method is ReturnsMethod.SUPPLIED) != (expected_file is not None):
        raise UsageError(
            "--expected-file goes with --expected supplied, and only with it",
            remedy=f"po {command} --expected supplied --expected-file views.csv ...",
        )
    if expected_file is not None:
        supplied, source = optimization.read_expected_file(expected_file)
    if months < 1:
        raise UsageError(f"--months must be at least 1, got {months}")
    cov = choice(CovarianceMethod, covariance, "--covariance")
    assert cov is not None
    return {
        "covariance": cov,
        "months": months,
        "ragged": choice(Ragged, ragged, "--ragged"),
        "ewma_lambda": number(ewma_lambda, "--ewma-lambda"),
        "allow_fewer_observations": allow_fewer,
        "expected": method,
        "risk_aversion": number(risk_aversion, "--risk-aversion"),
        "riskless_return": number(riskless_return, "--riskless-return"),
        "supplied": supplied,
        "supplied_source": source,
        "constraints": constraints,
        "scenarios": choice(ScenarioMethod, scenarios, "--scenarios"),
        "scenario_count": scenario_count,
        "block_length": block_length,
        "seed": seed,
        "confidence": number(confidence, "--confidence"),
        "views": views,
        "prior": None if prior is None or prior == optimization.PRIOR_BOOK else Path(prior),
        "prior_book": prior == optimization.PRIOR_BOOK,
        "tau": number(tau, "--tau"),
        "robust_confidence": number(robust_confidence, "--robust-confidence"),
    }


def open_book(history: Path | None) -> tuple[Book, IndexRepositories, Repositories | None]:
    """The book on --as-of, the index its history is read from, and its `.port` if any."""
    kind, path = state.book_file()
    on = state.as_of()
    if kind == "bmk":
        index = state.open_index_file(path)
        book = book_from_index(index, on)
        return book, state.open_index_file(history) if history else index, None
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
    return book, state.open_index_file(history), repos


# ── JSON ─────────────────────────────────────────────────────────────────────


def theoretical() -> dict[str, Any]:
    return {"is_supplemental": True, "statement": optimization.THEORETICAL}


def book_json(book: Book, added: Sequence[str]) -> dict[str, Any]:
    return {
        "source": str(book.source),
        "name": book.name,
        "as_of": book.as_of.isoformat(),
        "total_market_value": book.total_market_value,
        "added": list(added),
    }


def provenance(found: Provenance) -> dict[str, Any]:
    return {
        "source": found.source,
        "method": found.method,
        "parameters": dict(found.parameters),
        "months": [m.isoformat() for m in found.months],
        "observations": found.observations,
        "input_hash": found.input_hash,
    }


def covariance_json(
    found: CovarianceEstimate, request: optimization.Estimation
) -> dict[str, Any]:
    return {
        **provenance(found.provenance),
        "is_default": request.covariance is DEFAULT_COVARIANCE,
        "annualized_by": "x12",
        "short": list(found.short),
        "coverage": [
            {
                "asset": c.asset,
                "observations": c.observations,
                "first_month": None if c.first_month is None else c.first_month.isoformat(),
                "riskless": c.riskless,
            }
            for c in found.coverage
        ],
    }


def expected_json(found: ExpectedReturns | None) -> dict[str, Any] | None:
    if found is None:
        return None
    return {
        **provenance(found.provenance),
        "values": [
            {"asset": a, "value": v} for a, v in zip(found.assets, found.values, strict=True)
        ],
    }


def figures_json(found: optimization.Figures) -> dict[str, Any]:
    ret = found.expected_return
    return {
        "expected_return": None if ret is None else ret.value,
        "expected_return_source": None if ret is None else ret.source,
        "volatility": found.volatility,
    }


def constraints_json(found: Optimized) -> list[dict[str, Any]]:
    return [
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
        for c in found.constraints
    ]


def turnover_json(found: Optimized) -> dict[str, Any] | None:
    t = found.turnover
    if t is None:
        return None
    return {"one_way": t.one_way, "bought": t.bought, "sold": t.sold, "rotation": t.rotation}


def bands_json(found: Optimized) -> list[dict[str, Any]]:
    return [
        {
            "asset": b.asset,
            "target": b.target,
            "current": b.current,
            "achieved": b.achieved,
            "width": b.width,
            "held": b.held,
            "distance": b.distance,
        }
        for b in found.bands
    ]


def solve_json(solved: Solved) -> dict[str, Any]:
    return {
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
    }


def conditioning_json(shape: Conditioning) -> dict[str, Any]:
    return {
        "risky_assets": shape.risky,
        "rank": shape.rank,
        "condition_number": shape.condition,
        "degenerate": shape.degenerate,
    }


def hashes_json(found: optimization.Hashes) -> dict[str, Any]:
    return {
        "book": found.book,
        "history": found.history,
        "expected_returns": found.expected,
        "constraints": found.constraints,
        "scenarios": found.scenarios,
        "views": found.views,
        "prior": found.prior,
        "parameters": found.parameters,
    }


def _vector(assets: Sequence[str], values: Sequence[Decimal], key: str) -> list[dict[str, Any]]:
    return [{"asset": a, key: v} for a, v in zip(assets, values, strict=True)]


def black_litterman_json(found: optimization.ViewsReport | None) -> dict[str, Any] | None:
    """The prior, the views and the posterior, every figure as computed."""
    if found is None:
        return None
    posterior, prior = found.posterior, found.prior
    assets = posterior.expected.assets
    covariance = posterior.covariance
    return {
        "basis": "annualized, in excess of the riskless rate",
        "risk_aversion": posterior.risk_aversion,
        "tau": posterior.tau,
        "tau_default": posterior.tau_default,
        "prior": {
            "kind": prior.kind,
            "source": prior.source,
            "index": prior.index,
            "file": prior.file,
            "sha256": prior.sha256,
            "weights": [
                {"asset": a, "weight": prior.weights.get(a, Decimal(0))} for a in assets
            ],
        },
        "equilibrium": _vector(assets, posterior.equilibrium.values, "value"),
        "views_file": {"file": found.views.name, "sha256": found.views.sha256},
        "views": [
            {
                "number": line.number,
                "kind": str(line.view.kind),
                "weights": [{"asset": a, "weight": w} for a, w in line.view.weights],
                "return": line.view.value,
                "confidence": line.view.confidence,
                "omega": line.omega,
                "omega_method": line.method,
                "source": line.view.source,
                "date": line.view.on.isoformat(),
                "prior_value": line.prior,
                "posterior_value": line.posterior,
            }
            for line in posterior.lines
        ],
        "posterior": _vector(assets, posterior.expected.values, "value"),
        "posterior_covariance": {
            **provenance(covariance.provenance),
            "annualized_by": "x12",
            "assets": list(covariance.assets),
            "matrix": [list(row) for row in covariance.matrix],
        },
    }


def robust_json(found: optimization.RobustReport | None) -> dict[str, Any] | None:
    """The ellipsoid around the expected returns, and the worst expected return within it."""
    if found is None:
        return None
    setting = found.setting
    return {
        "basis": "annualized",
        "confidence": setting.uncertainty.confidence,
        "kappa": setting.kappa,
        "kappa_method": "sqrt of the chi-square quantile at the confidence",
        "dof": setting.dof,
        "omega_source": str(setting.source),
        "omega_method": setting.described,
        "observations": setting.observations,
        "omega": [list(row) for row in setting.uncertainty.matrix],
        "worst_case_expected_return": {"current": found.current, "target": found.target},
    }


def robust_notes(found: optimization.RobustReport, where: str | None) -> list[str]:
    setting = found.setting
    figures = f"{rate(found.current)} for the book"
    if found.target is not None and where is not None:
        figures += f", {rate(found.target)} {where}"
    return [
        "Robust: the worst expected return within the ellipsoid (m - mu)' Omega^-1 "
        f"(m - mu) <= kappa^2, mu'w - kappa sqrt(w' Omega w). Omega is "
        f"{setting.described}; kappa {setting.kappa}, the root of chi-square's quantile "
        f"at a confidence of {setting.uncertainty.confidence} with {setting.dof} degrees "
        "of freedom, one per asset whose expected return is uncertain.",
        f"Worst-case expected return, ex ante and in Decimal: {figures}.",
    ]


def tail_figures_json(found: TailFigures | None) -> dict[str, Any] | None:
    return None if found is None else {"cvar": found.cvar, "var": found.var}


def tail_json(found: optimization.TailReport | None) -> dict[str, Any] | None:
    """The scenarios and confidence CVaR was measured at, and the book's (and target's)."""
    if found is None:
        return None
    setting = found.setting
    cut = setting.tail
    return {
        "horizon": "monthly",
        "annualized": False,
        "confidence": setting.confidence,
        "confidence_default": setting.confidence_default,
        "scenarios": {
            **provenance(setting.scenarios.provenance),
            "count": setting.count,
            "tail_size": cut.size,
        },
        "current": tail_figures_json(found.current),
        "target": tail_figures_json(found.target),
    }


# ── the notes ────────────────────────────────────────────────────────────────


def names(items: Sequence[str]) -> str:
    return ", ".join(items) if items else "none"


def covariance_note(found: CovarianceEstimate, request: optimization.Estimation) -> str:
    cov = found.provenance
    default = " (the default)" if request.covariance is DEFAULT_COVARIANCE else ""
    shrink = dict(cov.parameters).get("shrinkage")
    return (
        f"Covariance: {cov.method}{default}"
        + (f", shrinkage {shrink}" if shrink else "")
        + f", from {cov.observations} monthly total returns, "
        f"{cov.first_month.isoformat() if cov.first_month else '-'} to "
        f"{cov.last_month.isoformat() if cov.last_month else '-'}, in {cov.source}; "
        "annualized x12."
    )


def expected_note(found: ExpectedReturns) -> str:
    e = found.provenance
    return f"Expected returns: {e.method}, from {e.source}; annualized."


def black_litterman_notes(found: optimization.ViewsReport) -> list[str]:
    """Where the prior came from, tau, each view as applied, and what the risk model is."""
    posterior = found.posterior
    months = posterior.covariance.provenance.observations
    tau = (
        f"tau {posterior.tau} (the default, one over the {months} months the covariance read)"
        if posterior.tau_default
        else f"tau {posterior.tau} (stated)"
    )
    count = len(posterior.lines)
    notes = [
        "Black-Litterman (He and Litterman): the equilibrium pi = delta x Sigma x w, delta "
        f"{posterior.risk_aversion}, w {found.prior.described}; {tau}; {count} "
        f"{'view' if count == 1 else 'views'} from {found.views.source}. Returns "
        "annualized and in excess of the riskless rate, computed in Decimal. The "
        "posterior's covariance, Sigma + tau Sigma less what the views explain, is the "
        "risk model the solve and every figure read; the covariance stated is the "
        "estimate it came from."
    ]
    for line in posterior.lines:
        view = line.view
        if view.kind is ViewKind.ABSOLUTE:
            what = view.weights[0][0]
        else:
            what = " ".join(
                f"{'+' if w > 0 else '-'} {abs(w)} {a}" for a, w in view.weights
            ).removeprefix("+ ")
        omega = (
            f"Idzorek's at a confidence of {view.confidence}"
            if view.confidence is not None
            else "He and Litterman's tau p Sigma p' (no confidence stated)"
        )
        notes.append(
            f"View {line.number}, {view.kind}, {what}: {rate(view.value)}, from "
            f"{view.source}, dated {view.on.isoformat()}; variance {omega}, "
            f"{scientific(line.omega)}. Equilibrium {rate(line.prior)}, posterior "
            f"{rate(line.posterior)}."
        )
    return notes


def tail_notes(found: optimization.TailReport, where: str | None) -> list[str]:
    """Where the scenarios came from, the tail they leave, and the CVaR and VaR found."""
    setting = found.setting
    drawn = setting.scenarios.provenance
    parameters = dict(drawn.parameters)
    how = {
        str(ScenarioMethod.HISTORICAL): "the months themselves",
        str(ScenarioMethod.BLOCK_BOOTSTRAP): (
            f"drawn in runs of {parameters.get('block_length')} consecutive months, "
            f"seed {parameters.get('seed')}"
        ),
        str(ScenarioMethod.MONTE_CARLO): (
            "drawn from the multivariate normal with the monthly expected returns and "
            f"covariance, seed {parameters.get('seed')}"
        ),
    }[drawn.method]
    default = " (the default)" if setting.confidence_default else ""
    first = drawn.first_month.isoformat() if drawn.first_month else "-"
    last = drawn.last_month.isoformat() if drawn.last_month else "-"
    notes = [
        f"Scenarios: {drawn.method}, {setting.count} monthly scenarios, {how}, from "
        f"{drawn.observations} months {first} to {last} in {drawn.source}. CVaR and VaR "
        f"at a confidence of {setting.confidence}{default}: the tail is "
        f"{setting.tail.size} scenarios. Monthly losses, positive a loss, never "
        "annualized.",
    ]
    figures = f"{_loss(found.current)} for the book"
    if found.target is not None and where is not None:
        figures += f", {_loss(found.target)} {where}"
    notes.append(f"Monthly CVaR / VaR, computed in Decimal from the weights: {figures}.")
    return notes


def _loss(found: TailFigures) -> str:
    return f"{rate(found.cvar)} / {rate(found.var)}"


def constraints_note(found: Optimized, where: str) -> str:
    applied = [f"{c.name} (default)" if c.default else c.name for c in found.constraints]
    return f"Constraints: {names(applied)}. Active {where}: {names(found.active)}."


def solver_note(s: Solved) -> str:
    return (
        f"Solver: {s.solver} {s.solver_version} through {s.modeller}, {s.status} in "
        f"{s.iterations} iterations; primal residual {scientific(s.primal_residual)}, "
        f"dual residual {scientific(s.dual_residual)}, duality gap "
        f"{scientific(s.duality_gap)}; worst constraint violation "
        f"{scientific(s.max_violation)} (tolerance {scientific(s.feasibility_tolerance)})."
    )


def conditioning_note(shape: Conditioning, what: str) -> str:
    return f"Covariance of the {shape.risky} assets with variance: rank {shape.rank}" + (
        f", condition number {shape.condition.quantize(Decimal('1'))}."
        if shape.condition is not None
        else f", singular: {what} may not be the only optimum."
    )


# ── the integer limits (issue #36) ───────────────────────────────────────────


def limits_json(found: Limits | None) -> dict[str, Any] | None:
    if found is None:
        return None
    return {
        "statement": LIMITS,
        "min_trade": found.min_trade,
        "min_position": found.min_position,
        "max_holdings": found.max_holdings,
        "holdings": [
            {"account": h.account, "before": h.before, "after": h.after} for h in found.holdings
        ],
        "untouched_below_min_position": [
            {"account": s.account, "symbol": s.symbol, "value": s.value}
            for s in found.untouched
        ],
    }


def limits_notes(found: Limits | None) -> list[str]:
    if found is None:
        return []
    asked = []
    if found.min_trade is not None:
        asked.append(
            f"each account's trade in an instrument nothing or at least {found.min_trade}"
        )
    if found.min_position is not None:
        asked.append(
            f"every holding a trade touches ending at nothing or at least {found.min_position}"
        )
    if found.max_holdings is not None:
        asked.append(f"at most {found.max_holdings} holdings an account, cash not counted")
    notes = [f"Integer limits: {'; '.join(asked)}. {LIMITS}"]
    notes.extend(
        f"Left as it is: {s.account} {s.symbol}, worth {s.value}, under --min-position, "
        "and no trade touches it."
        for s in found.untouched
    )
    return notes


def limits_table(found: Limits | None) -> tuple[Table, ...]:
    if found is None:
        return ()
    return (
        Table(
            title="Holdings by account, cash not counted",
            columns=(
                Column("account", "Account"),
                Column("before", "Before", ColumnKind.INTEGER),
                Column("after", "After", ColumnKind.INTEGER),
            ),
            rows=tuple(
                {"account": h.account, "before": h.before, "after": h.after}
                for h in found.holdings
            ),
        ),
    )
