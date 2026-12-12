"""`po optimize`: a target allocation for a book, with everything that produced it. Issue #18.

One call reads the book (a custom `.bmk`'s declared weights, or a `.port`'s
holdings), the monthly history its assets' returns are read from (a `.bmk`),
estimates the covariance and, for mean-variance, the expected returns, resolves
the constraints file, solves, and reports the target beside the current
weights, with:

* each side's expected return and volatility, ex ante, computed here in
  ``Decimal`` from the weights, the expected returns and the covariance, never
  read back from the solver;
* for risk parity, HRP and maximum diversification (#90), each asset's share
  of the target's variance, and for maximum diversification each side's
  diversification ratio, likewise in ``Decimal``;
* every constraint as applied, its active rows, the turnover and any band;
* the solver's name, version, status, iterations, residuals, duality gap and
  worst violation, and how well the covariance pins the answer down;
* SHA-256 hashes of every input and of the parameters, so two results can be
  compared by what they were computed from.

**What it reports is theoretical** (``PORT-GIPS-J04``, ``PORT-GIPS-I11``): an
expected return no assets earned, a :class:`TheoreticalReturn`, which
:func:`portable_core.services.returns.link` refuses to chain onto a track
record. Neither estimate is a default: the covariance method is named on every
call, and mean-variance names where its expected returns came from.
"""

from __future__ import annotations

import csv
import decimal
import hashlib
import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.domain.book import CASH, Book
from portable_core.domain.returns import TheoreticalReturn
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_CONSTRAINT_VIOLATED, E_OPT_INPUT
from portable_core.optimize.black_litterman import Posterior, black_litterman
from portable_core.optimize.constraints import CvarLimit, Spec
from portable_core.optimize.estimate import (
    PERIODS_PER_YEAR,
    CovarianceEstimate,
    CovarianceMethod,
    ExpectedReturns,
    History,
    Ragged,
    ReturnsMethod,
    ScenarioMethod,
    estimate_covariance,
    expected_returns,
    scenarios,
)
from portable_core.optimize.methods import Linkage
from portable_core.optimize.problem import (
    RISK_METHODS,
    Frontier,
    Objective,
    Optimized,
    Risk,
    frontier,
    log_growth,
    optimize,
)
from portable_core.optimize.program import FEASIBILITY_TOLERANCE
from portable_core.optimize.resample import Resample
from portable_core.optimize.robust import Uncertainty, kappa, worst_case
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import tail_risk
from portable_core.services.optimization_constraints import (
    ConstraintFile,
    assets_named,
    extend,
    over_book,
    read_constraints,
    resolve_constraints,
)
from portable_core.services.optimization_inputs import DEFAULT_MONTHS, history_for
from portable_core.services.optimization_views import (
    BOOK,
    Prior,
    ViewsFile,
    book_prior,
    read_prior,
    read_views,
)
from portable_core.services.tail_risk import TailFigures, TailSetting

#: The points a frontier is drawn with when the owner names no number.
DEFAULT_POINTS: Final = 20

#: The word ``--prior`` takes for the book's own weights.
PRIOR_BOOK: Final = BOOK

__all__ = [
    "DEFAULT_POINTS",
    "PRIOR_BOOK",
    "THEORETICAL",
    "Estimation",
    "Figures",
    "FrontierRequest",
    "FrontierResult",
    "GrowthReport",
    "Line",
    "Optimization",
    "Point",
    "Request",
    "RiskShares",
    "RobustReport",
    "RobustSetting",
    "TailReport",
    "ViewsReport",
    "draw_frontier",
    "read_expected_file",
    "read_risk_budgets_file",
    "run",
]

#: What every figure here is: shown beside a track record, never linked onto it.
THEORETICAL: Final = (
    "Theoretical, not based on assets held over any period: an optimizer's target, "
    "estimated ex ante from the stated history and methods (PORT-GIPS-J04, I11). "
    "Supplemental information, never linked to a track record."
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Estimation:
    """How the risk model and the expected returns are estimated, and under what.

    Shared by :class:`Request` and :class:`FrontierRequest`. Nothing here has a
    silent default.
    """

    covariance: CovarianceMethod
    months: int = DEFAULT_MONTHS
    ragged: Ragged | None = None
    ewma_lambda: Decimal | None = None
    allow_fewer_observations: bool = False
    expected: ReturnsMethod | None = None
    risk_aversion: Decimal | None = None
    #: Cash's return, for historical expected returns: no history holds it.
    riskless_return: Decimal | None = None
    #: For ``supplied``: one value per asset, and where they came from.
    supplied: Mapping[str, Decimal] | None = None
    supplied_source: str | None = None
    constraints: Path | None = None
    #: The monthly scenarios CVaR is measured over: none unless named.
    scenarios: ScenarioMethod | None = None
    scenario_count: int | None = None
    block_length: int | None = None
    seed: int | None = None
    #: CVaR's one confidence; :data:`tail_risk.DEFAULT_CONFIDENCE` when not stated.
    confidence: Decimal | None = None
    #: Black-Litterman's views file, and its prior: a `.bmk`, or the book's own
    #: weights. Neither has a default.
    views: Path | None = None
    prior: Path | None = None
    prior_book: bool = False
    #: Black-Litterman's tau; one over the months the covariance read when not stated.
    tau: Decimal | None = None
    #: Robust mean-variance's, and the robust frontier's: the probability that
    #: the ellipsoid holds the true mean. No default.
    robust_confidence: Decimal | None = None

    def parameters(self) -> tuple[tuple[str, str], ...]:
        """Every parameter as text, in a fixed order: what the parameter hash reads.

        The scenario parameters are hashed only when scenarios are named, and
        Black-Litterman's only when it is, so the hash of a request that names
        neither is what it was before them. The views file and a prior `.bmk`
        are hashed by their bytes, in :class:`Hashes`.
        """

        def text(value: object) -> str:
            return "" if value is None else str(value)

        tail: tuple[tuple[str, str], ...] = ()
        if self.scenarios is not None:
            tail = (
                ("scenarios", str(self.scenarios)),
                ("scenario_count", text(self.scenario_count)),
                ("block_length", text(self.block_length)),
                ("seed", text(self.seed)),
                ("confidence", str(self.confidence_used)),
            )
        if self.expected is ReturnsMethod.BLACK_LITTERMAN:
            tail = (
                *tail,
                ("prior", BOOK if self.prior_book else "index"),
                ("tau", text(self.tau)),
            )
        if self.robust_confidence is not None:
            tail = (*tail, ("robust_confidence", str(self.robust_confidence)))
        return (
            ("covariance", str(self.covariance)),
            ("months", str(self.months)),
            ("ragged", text(self.ragged)),
            ("ewma_lambda", text(self.ewma_lambda)),
            ("allow_fewer_observations", str(self.allow_fewer_observations).lower()),
            ("expected", text(self.expected)),
            ("risk_aversion", text(self.risk_aversion)),
            ("riskless_return", text(self.riskless_return)),
            *tail,
        )

    @property
    def confidence_used(self) -> Decimal:
        return tail_risk.DEFAULT_CONFIDENCE if self.confidence is None else self.confidence


@dataclass(frozen=True, slots=True, kw_only=True)
class Request(Estimation):
    """`po optimize`: an objective, and what that objective reads.

    Mean-variance reads expected returns and a risk aversion; risk parity
    reads *risk_budgets* (equal without them) and HRP a *linkage* (single
    without it).
    """

    objective: Objective
    risk_budgets: Mapping[str, Decimal] | None = None
    #: Where the risk budgets came from: the file and its SHA-256.
    risk_budgets_source: str | None = None
    linkage: Linkage | None = None
    #: Resampled mean-variance's draws and their seed: neither has a default.
    resamples: int | None = None
    resample_seed: int | None = None

    def parameters(self) -> tuple[tuple[str, str], ...]:
        # Each of #90's parameters is hashed only when stated, so the hash of
        # a request that states none is what it was before them.
        extra: list[tuple[str, str]] = []
        if self.risk_budgets is not None:
            extra.append(
                (
                    "risk_budgets",
                    ";".join(f"{a}={b}" for a, b in sorted(self.risk_budgets.items())),
                )
            )
        if self.linkage is not None:
            extra.append(("linkage", str(self.linkage)))
        if self.resamples is not None:
            extra.append(("resamples", str(self.resamples)))
        if self.resample_seed is not None:
            extra.append(("resample_seed", str(self.resample_seed)))
        return (("objective", str(self.objective)), *Estimation.parameters(self), *extra)


@dataclass(frozen=True, slots=True, kw_only=True)
class FrontierRequest(Estimation):
    """`po frontier`: expected returns, always, how many points, and which risk."""

    points: int = DEFAULT_POINTS
    #: What each point has least of: variance, or CVaR over the scenarios.
    risk: Risk = Risk.VARIANCE

    def parameters(self) -> tuple[tuple[str, str], ...]:
        # The risk is hashed only when it is not variance, which was the only one.
        risk = () if self.risk is Risk.VARIANCE else (("risk", str(self.risk)),)
        return (("points", str(self.points)), *Estimation.parameters(self), *risk)


@dataclass(frozen=True, slots=True)
class Figures:
    """One allocation's ex-ante figures, computed in ``Decimal``."""

    #: None for minimum variance, which estimates no expected returns.
    expected_return: TheoreticalReturn | None
    #: sqrt(w' Sigma w), annualized as the covariance is.
    volatility: Decimal


@dataclass(frozen=True, slots=True)
class RiskShares:
    """How a risk method's target spreads risk, computed in ``Decimal`` from its weights.

    *shares* is each asset's share of the target's variance,
    ``w_i (Σw)_i / w'Σw``, summing to 1, with cash at 0. The diversification
    ratios, ``sum(w_i sd_i) / sqrt(w'Σw)``, are maximum diversification's.
    """

    shares: Mapping[str, Decimal]
    current_ratio: Decimal | None
    target_ratio: Decimal | None


@dataclass(frozen=True, slots=True)
class TailReport:
    """The scenarios and confidence a request measured CVaR at, and the book's figures."""

    setting: TailSetting
    current: TailFigures
    #: The target's; None on a frontier, whose points carry their own.
    target: TailFigures | None = None


@dataclass(frozen=True, slots=True)
class Line:
    asset: str
    current: Decimal
    target: Decimal

    @property
    def change(self) -> Decimal:
        with decimal.localcontext(PORTABLE_CONTEXT):
            return self.target - self.current


@dataclass(frozen=True, slots=True)
class Hashes:
    book: str
    history: str
    expected: str | None
    constraints: str | None
    parameters: str
    #: The scenario set's input hash, when scenarios were named.
    scenarios: str | None = None
    #: Black-Litterman's views file's SHA-256, and a prior `.bmk`'s.
    views: str | None = None
    prior: str | None = None


@dataclass(frozen=True, slots=True)
class ViewsReport:
    """Black-Litterman's posterior, and the prior and views it was computed from.

    The posterior's covariance is the risk model every figure and the solve
    read; the estimate it was computed from is reported as the covariance.
    """

    posterior: Posterior
    prior: Prior
    views: ViewsFile


@dataclass(frozen=True, slots=True)
class RobustSetting:
    """Omega, where it came from, and the confidence the ellipsoid is sized at."""

    uncertainty: Uncertainty
    #: The expected returns' source, which Omega is the uncertainty of.
    source: ReturnsMethod
    #: Omega's construction, in words.
    described: str
    #: The months a historical mean read: Omega is Sigma x 12 over them.
    observations: int | None
    #: The assets with an uncertain expected return: chi-square's degrees of freedom.
    dof: int
    kappa: Decimal


@dataclass(frozen=True, slots=True)
class RobustReport:
    """The ellipsoid, and the worst expected return within it, in ``Decimal``."""

    setting: RobustSetting
    #: mu'w - kappa sqrt(w' Omega w) for the book, and for the target (None on a frontier).
    current: Decimal
    target: Decimal | None = None


@dataclass(frozen=True, slots=True)
class GrowthReport:
    """Log utility's figure: the mean monthly log growth over the scenarios, in ``Decimal``."""

    scenarios: int
    #: None when a scenario loses the whole book or more: its log has no value.
    current: Decimal | None
    target: Decimal


@dataclass(frozen=True, slots=True)
class Optimization:
    """A target, beside the book it starts from, and everything that produced it."""

    book: Book
    request: Request
    covariance: CovarianceEstimate
    expected: ExpectedReturns | None
    optimized: Optimized
    lines: tuple[Line, ...]
    current: Figures
    target: Figures
    hashes: Hashes
    #: Assets added to the book at weight 0 because a benchmark or a target holds them.
    added: tuple[str, ...]
    warnings: tuple[str, ...]
    #: For risk parity, HRP and maximum diversification; None for the others.
    risk: RiskShares | None = None
    #: Monthly CVaR and VaR, when scenarios were named.
    tail: TailReport | None = None
    #: Black-Litterman's posterior, prior and views, when it was named.
    black_litterman: ViewsReport | None = None
    #: Robust mean-variance's ellipsoid and worst cases.
    robust: RobustReport | None = None
    #: Log utility's growth.
    growth: GrowthReport | None = None


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_expected_file(path: Path) -> tuple[dict[str, Decimal], str]:
    """Supplied expected returns: a CSV of ``symbol,expected_return``, annualized fractions.

    Returns the values and their source, which names the file and its SHA-256.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _refuse(f"cannot read {path}: {exc}", "Name a readable CSV file.") from exc
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if reader.fieldnames is None or set(reader.fieldnames) != {"symbol", "expected_return"}:
        raise _refuse(
            f"{path} has the columns {reader.fieldnames}, not symbol and expected_return",
            "One header row, `symbol,expected_return`, and one row per asset.",
        )
    values: dict[str, Decimal] = {}
    for number, row in enumerate(reader, start=2):
        symbol = (row["symbol"] or "").strip()
        if not symbol or symbol in values:
            raise _refuse(
                f"{path} line {number}: the symbol {symbol!r} is empty or repeated",
                "Name each asset once.",
            )
        try:
            values[symbol] = Decimal((row["expected_return"] or "").strip())
        except decimal.InvalidOperation as exc:
            raise _refuse(
                f"{path} line {number}: {row['expected_return']!r} is not a number",
                "Write each expected return as a decimal fraction: 7% is 0.07.",
            ) from exc
    return values, f"file {path.name}, sha256 {hashlib.sha256(raw).hexdigest()}"


def read_risk_budgets_file(path: Path) -> tuple[dict[str, Decimal], str]:
    """Risk parity's budgets: a CSV of ``symbol,budget``, one row per asset with variance.

    Read as written: whether there is one per asset, each positive and all
    summing to exactly 1 is checked against the book when it is optimized,
    and nothing is rescaled. Returns the budgets and their source, which
    names the file and its SHA-256.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _refuse(f"cannot read {path}: {exc}", "Name a readable CSV file.") from exc
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if reader.fieldnames is None or set(reader.fieldnames) != {"symbol", "budget"}:
        raise _refuse(
            f"{path} has the columns {reader.fieldnames}, not symbol and budget",
            "One header row, `symbol,budget`, and one row per asset with variance.",
        )
    values: dict[str, Decimal] = {}
    for number, row in enumerate(reader, start=2):
        symbol = (row["symbol"] or "").strip()
        if not symbol or symbol in values:
            raise _refuse(
                f"{path} line {number}: the symbol {symbol!r} is empty or repeated",
                "Name each asset once.",
            )
        text = (row["budget"] or "").strip()
        try:
            value = Decimal(text)
        except decimal.InvalidOperation as exc:
            raise _refuse(
                f"{path} line {number}: {text!r} is not a number",
                "Write each budget as a decimal fraction of the risk: a third is 0.3333...",
            ) from exc
        if not value.is_finite():
            raise _refuse(
                f"{path} line {number}: {text!r} is not a number",
                "Write each budget as a decimal fraction of the risk.",
            )
        values[symbol] = value
    if not values:
        raise _refuse(f"{path} names no asset", "One row per asset with variance.")
    return values, f"file {path.name}, sha256 {hashlib.sha256(raw).hexdigest()}"


def _book_hash(book: Book) -> str:
    lines = [f"source={book.source}", f"name={book.name}", f"as_of={book.as_of.isoformat()}"]
    lines += [f"{line.label}={line.weight}" for line in book.lines]
    return _sha256("\n".join(lines))


def _figures(
    weights: Mapping[str, Decimal],
    covariance: CovarianceEstimate,
    expected: ExpectedReturns | None,
    *,
    what: str,
    command: str = "po optimize",
) -> Figures:
    assets = covariance.assets
    with decimal.localcontext(PORTABLE_CONTEXT):
        variance = Decimal(0)
        for i, a in enumerate(assets):
            for j, b in enumerate(assets):
                variance += weights[a] * weights[b] * covariance.matrix[i][j]
        if variance < 0:
            raise _refuse(
                f"the {what} allocation's variance is {variance}, below zero",
                "A covariance that passed the positive semi-definite check cannot give "
                "this; report it.",
            )
        volatility = variance.sqrt()
        found = None
        if expected is not None:
            total = sum((weights[a] * expected.of(a) for a in assets), Decimal(0))
            found = TheoreticalReturn(
                total, source=f"{command}: the {what} allocation's expected return, ex ante"
            )
    return Figures(expected_return=found, volatility=volatility)


def _checked_scenarios(request: Estimation) -> None:
    """The scenario flags agree with each other: nothing stated is left unread."""
    method = request.scenarios
    stated = {
        "--scenario-count": request.scenario_count,
        "--block-length": request.block_length,
        "--seed": request.seed,
        "--confidence": request.confidence,
    }
    if method is None:
        given = [flag for flag, value in stated.items() if value is not None]
        if given:
            raise _refuse(
                f"{', '.join(given)} {'is' if len(given) == 1 else 'are'} read only with "
                "scenarios, and none were named",
                "Name them with --scenarios historical, block_bootstrap or monte_carlo.",
            )
        return
    needed: dict[ScenarioMethod, tuple[str, ...]] = {
        ScenarioMethod.HISTORICAL: (),
        ScenarioMethod.BLOCK_BOOTSTRAP: ("--scenario-count", "--block-length", "--seed"),
        ScenarioMethod.MONTE_CARLO: ("--scenario-count", "--seed"),
    }
    wanted = needed[method]
    missing = [flag for flag in wanted if stated[flag] is None]
    if missing:
        raise _refuse(
            f"{method} scenarios need {', '.join(missing)}, and none has a default",
            "A drawn set states how many scenarios and its seed, so the same request "
            "draws the same scenarios; a bootstrap also states its block length.",
        )
    extra = [
        flag
        for flag in ("--scenario-count", "--block-length", "--seed")
        if flag not in wanted and stated[flag] is not None
    ]
    if extra:
        raise _refuse(
            f"{method} scenarios read no {', '.join(extra)}",
            "Historical scenarios are the months themselves, and Monte Carlo draws no "
            "blocks: drop the flag.",
        )
    if method is ScenarioMethod.MONTE_CARLO and request.expected is None:
        raise _refuse(
            "Monte Carlo scenarios are drawn from expected returns and the covariance, and "
            "no expected returns were named",
            "Name them: --expected historical, equilibrium, supplied or black_litterman.",
        )


def _checked_black_litterman(request: Estimation) -> None:
    """Black-Litterman states its views, its prior and delta; nothing else reads them."""
    prior_stated = request.prior is not None or request.prior_book
    if request.expected is not ReturnsMethod.BLACK_LITTERMAN:
        given = [
            flag
            for flag, stated in (
                ("--views", request.views is not None),
                ("--prior", prior_stated),
                ("--tau", request.tau is not None),
            )
            if stated
        ]
        if given:
            raise _refuse(
                f"{', '.join(given)} {'is' if len(given) == 1 else 'are'} read only by "
                "Black-Litterman",
                "Drop them, or choose --expected black_litterman.",
            )
        return
    if request.views is None:
        raise _refuse(
            "Black-Litterman's views are read from a file, and none was named",
            "Name it with --views FILE.toml.",
        )
    if not prior_stated:
        raise _refuse(
            "Black-Litterman's prior, the weights pi = delta Sigma w is read from, has no "
            "default",
            f"Name it: --prior {BOOK} for the book's own weights, or --prior FILE.bmk for "
            "an index's.",
        )
    if request.prior is not None and request.prior_book:
        raise _refuse(
            "Black-Litterman has one prior, and two were named",
            f"Name the book's weights ({BOOK}) or a .bmk, not both.",
        )
    if request.risk_aversion is None:
        raise _refuse(
            "Black-Litterman's equilibrium pi = delta Sigma w needs a risk aversion, and it "
            "has no default",
            "State delta with --risk-aversion.",
        )


#: Where an Omega is read from, by the source of the expected returns.
_OMEGA_SOURCES: Final = (ReturnsMethod.HISTORICAL, ReturnsMethod.BLACK_LITTERMAN)


def _checked_robust(request: Estimation, *, robust: bool, flag: str) -> None:
    """A robust confidence is stated for robust, and only then, over an Omega it can read.

    Omega is the uncertainty in the expected returns' estimate, and only two
    sources state one: a historical mean's sampling error, and
    Black-Litterman's posterior. Equilibrium returns are a model's output and
    supplied ones a statement; neither comes with an error, and none is
    invented for them.
    """
    if not robust:
        if request.robust_confidence is not None:
            raise _refuse(
                "--robust-confidence is read only by robust mean-variance and the robust "
                "frontier",
                f"Drop it, or choose {flag}.",
            )
        return
    if request.robust_confidence is None:
        raise _refuse(
            "robust mean-variance's ellipsoid is sized by a confidence, and it has no default",
            "State the probability that the ellipsoid holds the true mean with "
            "--robust-confidence, such as 0.95.",
        )
    if request.expected is not None and request.expected not in _OMEGA_SOURCES:
        raise _refuse(
            f"{request.expected} expected returns state no uncertainty, so robust "
            "mean-variance has no Omega to read",
            "Use --expected historical, whose Omega is the mean's sampling error, or "
            "black_litterman, whose Omega is the posterior's own uncertainty. None is "
            "invented.",
            expected=str(request.expected),
        )
    if request.expected is ReturnsMethod.HISTORICAL and request.ragged is Ragged.PAIRWISE:
        raise _refuse(
            "a historical mean's Omega is Sigma over the months read, and a pairwise "
            "history reads a different number for each pair",
            "Use --ragged common.",
        )


def _checked_resampling(request: Request) -> None:
    """The draws are stated for resampled mean-variance, both of them, and only then."""
    stated = {
        "--resamples": request.resamples,
        "--resample-seed": request.resample_seed,
    }
    if request.objective is not Objective.RESAMPLED_MEAN_VARIANCE:
        given = [flag for flag, value in stated.items() if value is not None]
        if given:
            raise _refuse(
                f"{', '.join(given)} {'is' if len(given) == 1 else 'are'} read only by "
                "resampled mean-variance",
                "Drop them, or choose --objective resampled_mean_variance.",
            )
        return
    missing = [flag for flag, value in stated.items() if value is None]
    if missing:
        raise _refuse(
            f"resampled mean-variance needs {', '.join(missing)}, and neither has a default",
            "State how many draws and their seed, so the same request draws the same "
            "histories. The seed is its own: one shared with Monte Carlo scenarios would "
            "draw the same months for both.",
        )
    if request.ragged is Ragged.PAIRWISE:
        raise _refuse(
            "each draw is one window of months for every asset, and a pairwise history "
            "has none",
            "Use --ragged common.",
        )


def _reads_expected(request: Estimation) -> bool:
    """Monte Carlo scenarios read expected returns whatever the objective."""
    return request.scenarios is ScenarioMethod.MONTE_CARLO


def _checked_for_optimize(request: Request) -> None:
    _checked_scenarios(request)
    _checked_black_litterman(request)
    objective = request.objective
    _checked_robust(
        request,
        robust=objective is Objective.ROBUST_MEAN_VARIANCE,
        flag="--objective robust_mean_variance",
    )
    _checked_resampling(request)
    if request.risk_budgets is not None and objective is not Objective.RISK_PARITY:
        raise _refuse(
            "risk budgets are read only by risk parity",
            "Drop --risk-budgets, or choose --objective risk_parity.",
        )
    if request.linkage is not None and objective is not Objective.HRP:
        raise _refuse(
            "a linkage is read only by HRP",
            "Drop --linkage, or choose --objective hrp.",
        )
    # Outside mean-variance, expected returns are read only by Monte Carlo
    # scenarios, and a risk aversion only by their equilibrium returns.
    # Black-Litterman's posterior is a covariance too, which every method
    # reads, and its delta is the equilibrium's (issue #90).
    posterior = request.expected is ReturnsMethod.BLACK_LITTERMAN
    surplus_expected = (
        request.expected is not None and not _reads_expected(request) and not posterior
    )
    surplus_delta = request.risk_aversion is not None and not (
        posterior
        or (_reads_expected(request) and request.expected is ReturnsMethod.EQUILIBRIUM)
    )
    if objective in RISK_METHODS:
        if surplus_expected or surplus_delta:
            raise _refuse(
                f"{objective} reads risk alone: no expected returns and no risk aversion",
                "Drop --expected and --risk-aversion; Monte Carlo scenarios alone read "
                "expected returns.",
            )
        if (
            request.constraints is not None
            and objective is not Objective.MAXIMUM_DIVERSIFICATION
        ):
            raise _refuse(
                f"{objective} takes no constraints file",
                f"{objective} is exact only fully invested and long-only, so no constraint "
                "is imposed on it, and a constraint it ignored would be reported as held. "
                "Drop --constraints, or choose maximum_diversification or minimum_variance, "
                "which take one.",
            )
        return
    if objective is Objective.MINIMUM_VARIANCE:
        if surplus_expected or surplus_delta:
            raise _refuse(
                "minimum variance reads no expected returns and no risk aversion",
                "Drop --expected and --risk-aversion, or choose mean_variance; Monte Carlo "
                "scenarios alone read expected returns.",
            )
        return
    if objective in (Objective.MINIMUM_CVAR, Objective.LOG_UTILITY):
        name = "minimum CVaR" if objective is Objective.MINIMUM_CVAR else "log utility"
        if request.scenarios is None:
            raise _refuse(
                f"{name} is measured over scenarios, and none were named",
                "Name them with --scenarios historical, block_bootstrap or monte_carlo. "
                + (
                    "CVaR is never approximated from a covariance."
                    if objective is Objective.MINIMUM_CVAR
                    else "Log growth is never approximated from a mean and a covariance."
                ),
            )
        if posterior and not _reads_expected(request):
            raise _refuse(
                f"{name} over {request.scenarios} scenarios reads neither the "
                "Black-Litterman posterior's returns nor its covariance",
                "Drop --expected black_litterman, or draw Monte Carlo scenarios from the "
                "posterior with --scenarios monte_carlo.",
            )
        if surplus_expected or surplus_delta:
            raise _refuse(
                f"{name} reads no expected returns and no risk aversion",
                "Drop --expected and --risk-aversion; Monte Carlo scenarios alone read "
                "expected returns."
                + (
                    " Log utility's risk aversion is one: no fractional Kelly is offered."
                    if objective is Objective.LOG_UTILITY
                    else ""
                ),
            )
        return
    if request.expected is None:
        raise _refuse(
            f"{_described(objective)} needs expected returns, and they have no default",
            "Name them: --expected historical, equilibrium, supplied (with --expected-file) "
            "or black_litterman.",
        )
    if request.risk_aversion is None:
        raise _refuse(
            f"{_described(objective)} needs a risk aversion, and it has no default",
            "State delta with --risk-aversion.",
        )


def _described(objective: Objective) -> str:
    return {
        Objective.ROBUST_MEAN_VARIANCE: "robust mean-variance",
        Objective.RESAMPLED_MEAN_VARIANCE: "resampled mean-variance",
    }.get(objective, "mean-variance")


def _checked_for_frontier(request: FrontierRequest) -> None:
    _checked_scenarios(request)
    _checked_black_litterman(request)
    _checked_robust(request, robust=request.risk is Risk.ROBUST, flag="--risk robust")
    if request.risk is Risk.CVAR and request.scenarios is None:
        raise _refuse(
            "a CVaR frontier is measured over scenarios, and none were named",
            "Name them with --scenarios historical, block_bootstrap or monte_carlo. "
            "CVaR is never approximated from a covariance.",
        )
    if request.expected is None:
        raise _refuse(
            "a frontier is drawn in expected return, and expected returns have no default",
            "Name them: --expected historical, equilibrium, supplied (with --expected-file) "
            "or black_litterman.",
        )
    equilibrium = request.expected in (
        ReturnsMethod.EQUILIBRIUM,
        ReturnsMethod.BLACK_LITTERMAN,
    )
    if equilibrium and request.risk_aversion is None:
        raise _refuse(
            "equilibrium expected returns need a risk aversion, and it has no default",
            "State delta with --risk-aversion.",
        )
    if not equilibrium and request.risk_aversion is not None:
        raise _refuse(
            "a frontier reads a risk aversion only for equilibrium or Black-Litterman "
            "expected returns",
            "Every point is the least variance for its expected return, whatever delta; "
            "drop --risk-aversion.",
        )


def _expected(
    request: Estimation, book: Book, history: History, covariance: CovarianceEstimate
) -> ExpectedReturns | None:
    if request.expected is None:
        return None
    equilibrium = request.expected is ReturnsMethod.EQUILIBRIUM
    return expected_returns(
        history,
        request.expected,
        ragged=request.ragged,
        riskless_return=request.riskless_return,
        covariance=covariance,
        weights=book.weights if equilibrium else None,
        risk_aversion=request.risk_aversion if equilibrium else None,
        supplied=request.supplied,
        supplied_source=request.supplied_source,
    )


@dataclass(frozen=True, slots=True)
class _Inputs:
    """The book as extended, and everything estimated or read for it."""

    book: Book
    added: tuple[str, ...]
    constraints_hash: str | None
    #: The covariance as estimated, which is reported.
    covariance: CovarianceEstimate
    expected: ExpectedReturns | None
    specs: tuple[Spec, ...]
    #: The risk model the solve and every figure read: the estimate, or
    #: Black-Litterman's posterior covariance.
    model: CovarianceEstimate
    #: The scenarios and confidence, when scenarios were named.
    tail: TailSetting | None = None
    black_litterman: ViewsReport | None = None
    robust: RobustSetting | None = None

    @property
    def cash(self) -> frozenset[str]:
        return frozenset({CASH}) & frozenset(self.book.labels)

    def expected_vector(self) -> list[Decimal] | None:
        found = self.expected
        return None if found is None else [found.of(a) for a in self.model.assets]


def _inputs(
    book: Book,
    history_index: IndexRepositories,
    request: Estimation,
    repos: Repositories | None,
) -> _Inputs:
    on = book.as_of
    constraint_file: ConstraintFile | None = None
    constraints_hash = None
    original = book.labels
    views = None if request.views is None else read_views(request.views)
    if request.constraints is not None:
        constraint_file = read_constraints(request.constraints)
        constraints_hash = hashlib.sha256(request.constraints.read_bytes()).hexdigest()
        book = extend(book, assets_named(constraint_file, on))
    prior = None
    if views is not None:
        # A prior index's assets extend the book, as a benchmark's do; the book's
        # own weights are read over the book as extended, at 0 where it holds none.
        if request.prior is not None:
            prior = read_prior(request.prior, on)
            book = extend(book, tuple(prior.weights))
        else:
            prior = book_prior(book)
    added = tuple(label for label in book.labels if label not in original)

    history = history_for(book, history_index, through=on, months=request.months)
    covariance = estimate_covariance(
        history,
        request.covariance,
        ragged=request.ragged,
        ewma_lambda=request.ewma_lambda,
        allow_fewer_observations=request.allow_fewer_observations,
    )
    model = covariance
    report = None
    expected: ExpectedReturns | None
    if views is not None:
        assert prior is not None
        assert request.risk_aversion is not None
        posterior = black_litterman(
            history,
            covariance,
            weights=over_book(prior.weights, book, "the prior"),
            risk_aversion=request.risk_aversion,
            views=views.views,
            tau=request.tau,
            on=on,
            prior_source=prior.described,
            views_source=views.source,
        )
        expected, model = posterior.expected, posterior.covariance
        report = ViewsReport(posterior=posterior, prior=prior, views=views)
    else:
        expected = _expected(request, book, history, covariance)
    setting = None
    if request.scenarios is not None:
        drawn = scenarios(
            history,
            request.scenarios,
            ragged=request.ragged,
            riskless_return=request.riskless_return,
            count=request.scenario_count,
            block_length=request.block_length,
            seed=request.seed,
            expected=expected,
            covariance=model,
        )
        setting = tail_risk.setting(drawn, request.confidence)
    specs = (
        ()
        if constraint_file is None
        else tuple(
            resolve_constraints(
                constraint_file,
                book,
                on=on,
                repos=repos,
                confidence=None if setting is None else setting.confidence,
            )
        )
    )
    return _Inputs(
        book=book,
        added=added,
        constraints_hash=constraints_hash,
        covariance=covariance,
        expected=expected,
        specs=specs,
        model=model,
        tail=setting,
        black_litterman=report,
        robust=None
        if request.robust_confidence is None
        else _robust_setting(request.robust_confidence, covariance, model, report),
    )


def _robust_setting(
    confidence: Decimal,
    covariance: CovarianceEstimate,
    model: CovarianceEstimate,
    views: ViewsReport | None,
) -> RobustSetting:
    """Omega by the expected returns' source: never assumed.

    A historical mean of T monthly returns has the sampling covariance
    Sigma_m / T; annualized (x12), its covariance is 144 Sigma_m / T, which
    is 12 Sigma / T in the annualized Sigma. Black-Litterman's posterior
    covariance is Sigma plus the posterior's uncertainty in its mean, so that
    uncertainty is the difference, computed exactly.
    """
    with decimal.localcontext(PORTABLE_CONTEXT):
        if views is None:
            observations = len(covariance.provenance.months)
            omega = tuple(
                tuple(v * PERIODS_PER_YEAR / observations for v in row)
                for row in covariance.matrix
            )
            source = ReturnsMethod.HISTORICAL
            described = (
                f"the historical mean's sampling error: the {covariance.provenance.method} "
                f"covariance x {PERIODS_PER_YEAR} / {observations} months"
            )
        else:
            observations = None
            omega = tuple(
                tuple(b - a for a, b in zip(prior, post, strict=True))
                for prior, post in zip(covariance.matrix, model.matrix, strict=True)
            )
            source = ReturnsMethod.BLACK_LITTERMAN
            described = (
                "the Black-Litterman posterior's own uncertainty in its mean: the posterior "
                "covariance less the estimate"
            )
    dof = sum(1 for i, row in enumerate(omega) if row[i] > 0)
    return RobustSetting(
        uncertainty=Uncertainty(matrix=omega, confidence=confidence),
        source=source,
        described=described,
        observations=observations,
        dof=dof,
        kappa=kappa(confidence, dof),
    )


def _worst(found: _Inputs, weights: Mapping[str, Decimal], setting: RobustSetting) -> Decimal:
    assert found.expected is not None
    assets = found.model.assets
    return worst_case(
        [weights[a] for a in assets],
        [found.expected.of(a) for a in assets],
        setting.uncertainty.matrix,
        setting.kappa,
    )


def _growth(
    found: _Inputs, current: Mapping[str, Decimal], target: Mapping[str, Decimal]
) -> GrowthReport:
    assert found.tail is not None
    drawn = found.tail.scenarios
    assets = drawn.assets
    try:
        book: Decimal | None = log_growth([current[a] for a in assets], drawn)
    except ValidationError:
        book = None
    return GrowthReport(
        scenarios=found.tail.count,
        current=book,
        target=log_growth([target[a] for a in assets], drawn),
    )


def _resample(request: Request, found: _Inputs) -> Resample | None:
    if request.objective is not Objective.RESAMPLED_MEAN_VARIANCE:
        return None
    assert request.resamples is not None
    assert request.resample_seed is not None
    return Resample(
        count=request.resamples,
        seed=request.resample_seed,
        observations=len(found.covariance.provenance.months),
        method=request.covariance,
        ewma_lambda=request.ewma_lambda,
    )


def _cvar_checked(found: _Inputs, target: Mapping[str, Decimal], figures: TailFigures) -> None:
    """Every CVaR cap holds at the target, measured again in ``Decimal`` from the scenarios.

    The solver's check reads its own weights in floating point; this one reads
    the weights reported, so a cap shown as held is held by them.
    """
    for spec in found.specs:
        if not isinstance(spec, CvarLimit):
            continue
        with decimal.localcontext(PORTABLE_CONTEXT):
            over = figures.cvar - spec.cap
        if over > FEASIBILITY_TOLERANCE:
            raise ValidationError(
                f"the target's monthly CVaR, {figures.cvar}, is over the cap {spec.cap} of "
                f"{spec.name!r} by {over}, measured in Decimal",
                code=E_OPT_CONSTRAINT_VIOLATED,
                remedy="A target that breaks a cap it was given is not reported, whatever "
                "the solver's status said.",
                constraint=spec.name,
                violation=str(over),
                tolerance=str(FEASIBILITY_TOLERANCE),
                assets=len(target),
            )


def _hashes(found: _Inputs, request: Estimation, optimized: Optimized) -> Hashes:
    return Hashes(
        book=_book_hash(found.book),
        history=found.covariance.provenance.input_hash,
        expected=None if found.expected is None else found.expected.provenance.input_hash,
        constraints=found.constraints_hash,
        scenarios=None if found.tail is None else found.tail.scenarios.provenance.input_hash,
        views=None if found.black_litterman is None else found.black_litterman.views.sha256,
        prior=None if found.black_litterman is None else found.black_litterman.prior.sha256,
        parameters=_sha256(
            "\n".join(f"{k}={v}" for k, v in request.parameters())
            + "\n"
            + "\n".join(
                f"{c.name}:{k}={v}"
                for c in optimized.constraints
                for k, v in (("kind", c.kind), *c.parameters)
            )
        ),
    )


def run(
    book: Book,
    history_index: IndexRepositories,
    request: Request,
    *,
    repos: Repositories | None = None,
) -> Optimization:
    """Optimize *book* on its date, reading returns from *history_index*.

    *repos* is the `.port` a `.port` book came from: its classification,
    sectors and assigned benchmark resolve the constraints file.
    """
    _checked_for_optimize(request)
    found = _inputs(book, history_index, request, repos)
    book, covariance, expected = found.book, found.covariance, found.expected
    model = found.model
    optimized = optimize(
        model.assets,
        model.matrix,
        found.specs,
        objective=request.objective,
        current=book.weights,
        expected=found.expected_vector(),
        # Log utility's risk aversion is one; a delta stated is equilibrium's.
        risk_aversion=None
        if request.objective is Objective.LOG_UTILITY
        else request.risk_aversion,
        cash=found.cash,
        risk_budgets=request.risk_budgets,
        linkage=request.linkage,
        scenarios=None if found.tail is None else found.tail.scenarios,
        confidence=None if found.tail is None else found.tail.confidence,
        uncertainty=None if found.robust is None else found.robust.uncertainty,
        resample=_resample(request, found),
    )

    current = book.weights
    target = dict(zip(optimized.assets, optimized.weights, strict=True))
    lines = tuple(Line(a, current[a], target[a]) for a in covariance.assets)
    tail = None
    if found.tail is not None:
        tail = TailReport(
            setting=found.tail,
            current=tail_risk.figures(current, found.tail),
            target=tail_risk.figures(target, found.tail),
        )
        assert tail.target is not None
        _cvar_checked(found, target, tail.target)
    risk = (
        _risk_shares(request.objective, current, target, model)
        if request.objective in RISK_METHODS
        else None
    )
    robust = (
        None
        if found.robust is None
        else RobustReport(
            setting=found.robust,
            current=_worst(found, current, found.robust),
            target=_worst(found, target, found.robust),
        )
    )
    growth = (
        _growth(found, current, target) if request.objective is Objective.LOG_UTILITY else None
    )
    warnings = list(_warnings(optimized, covariance, found.added, found.tail))
    if growth is not None and growth.current is None:
        warnings.append(
            "A scenario loses the whole book or more at its current weights: its log "
            "growth has no value, and none is reported for the book."
        )
    return Optimization(
        book=book,
        request=request,
        covariance=covariance,
        expected=expected,
        optimized=optimized,
        lines=lines,
        current=_figures(current, model, expected, what="current"),
        target=_figures(target, model, expected, what="target"),
        hashes=_hashes(found, request, optimized),
        added=found.added,
        warnings=tuple(warnings),
        risk=risk,
        tail=tail,
        black_litterman=found.black_litterman,
        robust=robust,
        growth=growth,
    )


def _risk_shares(
    objective: Objective,
    current: Mapping[str, Decimal],
    target: Mapping[str, Decimal],
    covariance: CovarianceEstimate,
) -> RiskShares:
    """Each asset's share of the target's variance; maximum diversification's ratios."""
    assets = covariance.assets
    matrix = covariance.matrix
    with decimal.localcontext(PORTABLE_CONTEXT):
        marginal = {
            a: sum((matrix[i][j] * target[b] for j, b in enumerate(assets)), Decimal(0))
            for i, a in enumerate(assets)
        }
        variance = sum((target[a] * marginal[a] for a in assets), Decimal(0))
        if variance <= 0:
            raise _refuse(
                f"the target's variance is {variance}, so no asset has a share of it",
                "A risk method spreads risk over assets with variance; report it.",
            )
        shares = {a: target[a] * marginal[a] / variance for a in assets}
        ratios: tuple[Decimal | None, Decimal | None] = (None, None)
        if objective is Objective.MAXIMUM_DIVERSIFICATION:
            ratios = (_ratio(current, covariance), _ratio(target, covariance))
    return RiskShares(shares=shares, current_ratio=ratios[0], target_ratio=ratios[1])


def _ratio(weights: Mapping[str, Decimal], covariance: CovarianceEstimate) -> Decimal | None:
    """``sum(w_i sd_i) / sqrt(w'Σw)``; None for an allocation with no variance, all cash."""
    assets = covariance.assets
    matrix = covariance.matrix
    with decimal.localcontext(PORTABLE_CONTEXT):
        spread = sum(
            (weights[a] * matrix[i][i].sqrt() for i, a in enumerate(assets)), Decimal(0)
        )
        variance = sum(
            (
                weights[a] * weights[b] * matrix[i][j]
                for i, a in enumerate(assets)
                for j, b in enumerate(assets)
            ),
            Decimal(0),
        )
        return None if variance <= 0 else spread / variance.sqrt()


# ── the frontier ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Point:
    """One allocation on the frontier, numbered from minimum variance up."""

    number: int
    #: The expected return it was held at or above.
    floor: Decimal
    optimized: Optimized
    figures: Figures
    #: Its monthly CVaR and VaR, when scenarios were named.
    tail: TailFigures | None = None
    #: Its worst expected return within the ellipsoid, on a robust frontier.
    worst_case: Decimal | None = None

    def weight(self, asset: str) -> Decimal:
        return self.optimized.weight(asset)


@dataclass(frozen=True, slots=True)
class FrontierResult:
    """The constrained frontier, with the book placed beside it."""

    book: Book
    request: FrontierRequest
    covariance: CovarianceEstimate
    expected: ExpectedReturns
    frontier: Frontier
    points: tuple[Point, ...]
    #: The book's own expected return and volatility, ex ante.
    current: Figures
    hashes: Hashes
    added: tuple[str, ...]
    warnings: tuple[str, ...]
    #: The scenarios, the confidence and the book's CVaR, when scenarios were named.
    tail: TailReport | None = None
    #: Black-Litterman's posterior, prior and views, when it was named.
    black_litterman: ViewsReport | None = None
    #: The ellipsoid and the book's worst case, on a robust frontier.
    robust: RobustReport | None = None


def draw_frontier(
    book: Book,
    history_index: IndexRepositories,
    request: FrontierRequest,
    *,
    repos: Repositories | None = None,
) -> FrontierResult:
    """The constrained efficient frontier for *book*'s assets, and the book beside it.

    Points are spaced evenly in expected return, from the constrained
    minimum-variance portfolio to the constrained maximum-return one, and
    each is solved under the same constraints. Each point's expected return
    and volatility are computed here in ``Decimal`` from its weights.
    """
    _checked_for_frontier(request)
    found = _inputs(book, history_index, request, repos)
    book, covariance, expected = found.book, found.covariance, found.expected
    assert expected is not None  # _checked_for_frontier requires a method
    model = found.model
    drawn = frontier(
        model.assets,
        model.matrix,
        found.specs,
        expected=[expected.of(a) for a in model.assets],
        points=request.points,
        current=book.weights,
        cash=found.cash,
        risk=request.risk,
        scenarios=None if found.tail is None else found.tail.scenarios,
        confidence=None if found.tail is None else found.tail.confidence,
        uncertainty=None if found.robust is None else found.robust.uncertainty,
    )
    points = []
    for n, point in enumerate(drawn.points, start=1):
        weights = dict(zip(point.optimized.assets, point.optimized.weights, strict=True))
        figures = None
        if found.tail is not None:
            figures = tail_risk.figures(weights, found.tail)
            _cvar_checked(found, weights, figures)
        points.append(
            Point(
                number=n,
                floor=point.floor,
                optimized=point.optimized,
                figures=_figures(
                    weights,
                    model,
                    expected,
                    what=f"frontier point {n}",
                    command="po frontier",
                ),
                tail=figures,
                worst_case=None
                if found.robust is None
                else _worst(found, weights, found.robust),
            )
        )
    warnings = list(_warnings(drawn.points[0].optimized, covariance, found.added, found.tail))
    if drawn.single:
        warnings.append(
            f"The constraints leave one expected return, {drawn.lowest}: the frontier is "
            "a single point."
        )
    return FrontierResult(
        book=book,
        request=request,
        covariance=covariance,
        expected=expected,
        frontier=drawn,
        points=tuple(points),
        current=_figures(book.weights, model, expected, what="current", command="po frontier"),
        hashes=_hashes(found, request, drawn.points[0].optimized),
        added=found.added,
        warnings=tuple(warnings),
        tail=None
        if found.tail is None
        else TailReport(
            setting=found.tail, current=tail_risk.figures(book.weights, found.tail)
        ),
        black_litterman=found.black_litterman,
        robust=None
        if found.robust is None
        else RobustReport(
            setting=found.robust, current=_worst(found, book.weights, found.robust)
        ),
    )


def _warnings(
    optimized: Optimized,
    covariance: CovarianceEstimate,
    added: Sequence[str],
    tail: TailSetting | None = None,
) -> tuple[str, ...]:
    out: list[str] = []
    if tail is not None and tail.under_one:
        out.append(
            f"The tail at a confidence of {tail.confidence} over {tail.count} scenarios is "
            f"{tail.tail.size} of one scenario: CVaR and VaR are both the single worst "
            "loss, and say nothing of the tail beyond it. More scenarios, or a lower "
            "confidence, would measure one."
        )
    found = optimized.conditioning
    if found.degenerate:
        out.append(
            f"The covariance of the {found.risky} assets with variance has rank "
            f"{found.rank}: some mix of them has no variance, so more than one "
            "allocation may reach this optimum. The target is the solver's choice "
            "among them, not the only one."
        )
    if covariance.short:
        out.append("Fewer months than the window for: " + ", ".join(covariance.short) + ".")
    if added:
        out.append(
            "Added to the book at weight 0, because a benchmark or a target holds them: "
            + ", ".join(added)
            + "."
        )
    return tuple(out)
