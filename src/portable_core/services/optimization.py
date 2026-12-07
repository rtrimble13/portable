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
from portable_core.optimize.problem import Objective, Optimized, optimize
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

__all__ = [
    "Figures",
    "Line",
    "Optimization",
    "Request",
    "read_expected_file",
    "run",
]

#: What every figure here is: shown beside a track record, never linked onto it.
THEORETICAL: Final = (
    "Theoretical, not based on assets held over any period: an optimizer's target, "
    "estimated ex ante from the stated history and methods (PORT-GIPS-J04, I11). "
    "Supplemental information, never linked to a track record."
)


@dataclass(frozen=True, slots=True)
class Request:
    """What the owner asked for. Nothing here has a silent default."""

    objective: Objective
    covariance: CovarianceMethod
    months: int = DEFAULT_MONTHS
    ragged: Ragged | None = None
    ewma_lambda: Decimal | None = None
    allow_fewer_observations: bool = False
    #: Mean-variance only, and then required.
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
            ("objective", str(self.objective)),
            ("covariance", str(self.covariance)),
            ("months", str(self.months)),
            ("ragged", text(self.ragged)),
            ("ewma_lambda", text(self.ewma_lambda)),
            ("allow_fewer_observations", str(self.allow_fewer_observations).lower()),
            ("expected", text(self.expected)),
            ("risk_aversion", text(self.risk_aversion)),
            ("riskless_return", text(self.riskless_return)),
        )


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
                total, source=f"po optimize: the {what} allocation's expected return, ex ante"
            )
    return Figures(expected_return=found, volatility=volatility)


def _expected(
    request: Request, book: Book, history: History, covariance: CovarianceEstimate
) -> ExpectedReturns | None:
    if request.objective is Objective.MINIMUM_VARIANCE:
        if request.expected is not None or request.risk_aversion is not None:
            raise _refuse(
                "minimum variance reads no expected returns and no risk aversion",
                "Drop --expected and --risk-aversion, or choose mean_variance.",
            )
        return None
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
    return expected_returns(
        history,
        request.expected,
        ragged=request.ragged,
        riskless_return=request.riskless_return,
        covariance=covariance,
        weights=book.weights if request.expected is ReturnsMethod.EQUILIBRIUM else None,
        risk_aversion=request.risk_aversion
        if request.expected is ReturnsMethod.EQUILIBRIUM
        else None,
        supplied=request.supplied,
        supplied_source=request.supplied_source,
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
        else resolve_constraints(constraint_file, book, on=on, repos=repos)
    )
    optimized = optimize(
        covariance.assets,
        covariance.matrix,
        specs,
        objective=request.objective,
        current=book.weights,
        expected=None if expected is None else [expected.of(a) for a in covariance.assets],
        risk_aversion=request.risk_aversion,
        cash=frozenset({CASH}) & frozenset(book.labels),
    )

    current = book.weights
    target = dict(zip(optimized.assets, optimized.weights, strict=True))
    lines = tuple(Line(a, current[a], target[a]) for a in covariance.assets)
    warnings = _warnings(optimized, covariance, added)
    return Optimization(
        book=book,
        request=request,
        covariance=covariance,
        expected=expected,
        optimized=optimized,
        lines=lines,
        current=_figures(current, covariance, expected, what="current"),
        target=_figures(target, covariance, expected, what="target"),
        hashes=Hashes(
            book=_book_hash(book),
            history=covariance.provenance.input_hash,
            expected=None if expected is None else expected.provenance.input_hash,
            constraints=constraints_hash,
            parameters=_sha256(
                "\n".join(f"{k}={v}" for k, v in request.parameters())
                + "\n"
                + "\n".join(
                    f"{c.name}:{k}={v}"
                    for c in optimized.constraints
                    for k, v in (("kind", c.kind), *c.parameters)
                )
            ),
        ),
        added=added,
        warnings=warnings,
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
