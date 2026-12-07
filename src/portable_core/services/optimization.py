"""`po optimize`: a target allocation for a book, with everything that produced it. Issue #18.

One call reads the book (a custom `.bmk`'s declared weights, or a `.port`'s
holdings), the monthly history its assets' returns are read from (a `.bmk`),
estimates the covariance and, for mean-variance, the expected returns, resolves
the constraints file, solves, and reports the target beside the current
weights, with:

* each side's expected return and volatility, ex ante, computed here in
  ``Decimal`` from the weights, the expected returns and the covariance, never
  read back from the solver;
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
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.constraints import Spec
from portable_core.optimize.estimate import (
    CovarianceEstimate,
    CovarianceMethod,
    ExpectedReturns,
    History,
    Ragged,
    ReturnsMethod,
    estimate_covariance,
    expected_returns,
)
from portable_core.optimize.problem import Frontier, Objective, Optimized, frontier, optimize
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services.optimization_constraints import (
    ConstraintFile,
    assets_named,
    extend,
    read_constraints,
    resolve_constraints,
)
from portable_core.services.optimization_inputs import DEFAULT_MONTHS, history_for

#: The points a frontier is drawn with when the owner names no number.
DEFAULT_POINTS: Final = 20

__all__ = [
    "DEFAULT_POINTS",
    "THEORETICAL",
    "Estimation",
    "Figures",
    "FrontierRequest",
    "FrontierResult",
    "Line",
    "Optimization",
    "Point",
    "Request",
    "draw_frontier",
    "read_expected_file",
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

    def parameters(self) -> tuple[tuple[str, str], ...]:
        """Every parameter as text, in a fixed order: what the parameter hash reads."""

        def text(value: object) -> str:
            return "" if value is None else str(value)

        return (
            ("covariance", str(self.covariance)),
            ("months", str(self.months)),
            ("ragged", text(self.ragged)),
            ("ewma_lambda", text(self.ewma_lambda)),
            ("allow_fewer_observations", str(self.allow_fewer_observations).lower()),
            ("expected", text(self.expected)),
            ("risk_aversion", text(self.risk_aversion)),
            ("riskless_return", text(self.riskless_return)),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Request(Estimation):
    """`po optimize`: an objective, and for mean-variance its returns and risk aversion."""

    objective: Objective

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (("objective", str(self.objective)), *Estimation.parameters(self))


@dataclass(frozen=True, slots=True, kw_only=True)
class FrontierRequest(Estimation):
    """`po frontier`: expected returns, always, and how many points."""

    points: int = DEFAULT_POINTS

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (("points", str(self.points)), *Estimation.parameters(self))


@dataclass(frozen=True, slots=True)
class Figures:
    """One allocation's ex-ante figures, computed in ``Decimal``."""

    #: None for minimum variance, which estimates no expected returns.
    expected_return: TheoreticalReturn | None
    #: sqrt(w' Sigma w), annualized as the covariance is.
    volatility: Decimal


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


def _checked_for_optimize(request: Request) -> None:
    if request.objective is Objective.MINIMUM_VARIANCE:
        if request.expected is not None or request.risk_aversion is not None:
            raise _refuse(
                "minimum variance reads no expected returns and no risk aversion",
                "Drop --expected and --risk-aversion, or choose mean_variance.",
            )
        return
    if request.expected is None:
        raise _refuse(
            "mean-variance needs expected returns, and they have no default",
            "Name them: --expected historical, equilibrium or supplied (with --expected-file).",
        )
    if request.risk_aversion is None:
        raise _refuse(
            "mean-variance needs a risk aversion, and it has no default",
            "State delta with --risk-aversion.",
        )


def _checked_for_frontier(request: FrontierRequest) -> None:
    if request.expected is None:
        raise _refuse(
            "a frontier is drawn in expected return, and expected returns have no default",
            "Name them: --expected historical, equilibrium or supplied (with --expected-file).",
        )
    equilibrium = request.expected is ReturnsMethod.EQUILIBRIUM
    if equilibrium and request.risk_aversion is None:
        raise _refuse(
            "equilibrium expected returns need a risk aversion, and it has no default",
            "State delta with --risk-aversion.",
        )
    if not equilibrium and request.risk_aversion is not None:
        raise _refuse(
            "a frontier reads a risk aversion only for equilibrium expected returns",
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
    covariance: CovarianceEstimate
    expected: ExpectedReturns | None
    specs: tuple[Spec, ...]

    @property
    def cash(self) -> frozenset[str]:
        return frozenset({CASH}) & frozenset(self.book.labels)

    def expected_vector(self) -> list[Decimal] | None:
        found = self.expected
        return None if found is None else [found.of(a) for a in self.covariance.assets]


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
    if request.constraints is not None:
        constraint_file = read_constraints(request.constraints)
        constraints_hash = hashlib.sha256(request.constraints.read_bytes()).hexdigest()
        book = extend(book, assets_named(constraint_file, on))
    added = tuple(label for label in book.labels if label not in original)

    history = history_for(book, history_index, through=on, months=request.months)
    covariance = estimate_covariance(
        history,
        request.covariance,
        ragged=request.ragged,
        ewma_lambda=request.ewma_lambda,
        allow_fewer_observations=request.allow_fewer_observations,
    )
    expected = _expected(request, book, history, covariance)
    specs = (
        ()
        if constraint_file is None
        else tuple(resolve_constraints(constraint_file, book, on=on, repos=repos))
    )
    return _Inputs(book, added, constraints_hash, covariance, expected, specs)


def _hashes(found: _Inputs, request: Estimation, optimized: Optimized) -> Hashes:
    return Hashes(
        book=_book_hash(found.book),
        history=found.covariance.provenance.input_hash,
        expected=None if found.expected is None else found.expected.provenance.input_hash,
        constraints=found.constraints_hash,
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
    optimized = optimize(
        covariance.assets,
        covariance.matrix,
        found.specs,
        objective=request.objective,
        current=book.weights,
        expected=found.expected_vector(),
        risk_aversion=request.risk_aversion,
        cash=found.cash,
    )

    current = book.weights
    target = dict(zip(optimized.assets, optimized.weights, strict=True))
    lines = tuple(Line(a, current[a], target[a]) for a in covariance.assets)
    return Optimization(
        book=book,
        request=request,
        covariance=covariance,
        expected=expected,
        optimized=optimized,
        lines=lines,
        current=_figures(current, covariance, expected, what="current"),
        target=_figures(target, covariance, expected, what="target"),
        hashes=_hashes(found, request, optimized),
        added=found.added,
        warnings=_warnings(optimized, covariance, found.added),
    )


# ── the frontier ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Point:
    """One allocation on the frontier, numbered from minimum variance up."""

    number: int
    #: The expected return it was held at or above.
    floor: Decimal
    optimized: Optimized
    figures: Figures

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
    drawn = frontier(
        covariance.assets,
        covariance.matrix,
        found.specs,
        expected=[expected.of(a) for a in covariance.assets],
        points=request.points,
        current=book.weights,
        cash=found.cash,
    )
    points = tuple(
        Point(
            number=n,
            floor=point.floor,
            optimized=point.optimized,
            figures=_figures(
                dict(zip(point.optimized.assets, point.optimized.weights, strict=True)),
                covariance,
                expected,
                what=f"frontier point {n}",
                command="po frontier",
            ),
        )
        for n, point in enumerate(drawn.points, start=1)
    )
    warnings = list(_warnings(drawn.points[0].optimized, covariance, found.added))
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
        points=points,
        current=_figures(
            book.weights, covariance, expected, what="current", command="po frontier"
        ),
        hashes=_hashes(found, request, drawn.points[0].optimized),
        added=found.added,
        warnings=tuple(warnings),
    )


def _warnings(
    optimized: Optimized, covariance: CovarianceEstimate, added: Sequence[str]
) -> tuple[str, ...]:
    out: list[str] = []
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
