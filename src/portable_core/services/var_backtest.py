"""The VaR backtest: exceptions counted, and Kupiec's and Christoffersen's tests of them.

ADR 0067 §6. A VaR model that has never been backtested is an assertion
(#22). For each period ``t`` of the tested span, VaR is estimated from the
``W`` periods before ``t``, over the book as it was held at the close before
``t``, and compared with that book's loss over ``t``: its **hypothetical**
P&L, the book held through the period with no trade, fee or flow inside it,
which is what the VaR forecast (the owner's answer to question 3). An
**exception** is a loss greater than the VaR.

* **Kupiec's proportion of failures:** the likelihood ratio of the observed
  exception rate against ``1 - a``, chi-squared with one degree of freedom.
* **Christoffersen's independence:** whether an exception makes the next
  more likely, from the four transition counts, chi-squared with one; and
  **conditional coverage**, the two summed, with two.

Every statistic and p-value is ``Decimal``: logarithms and exponentials at
60 digits, and the chi-squared tail by the complementary error function,
by its series below 6 and its continued fraction above. The verdict is the
owner's: each test is reported with its p-value beside the stated
significance, and no model is called accepted.

The edge cases are stated, not guessed. ``0 ln 0`` is 0, so no exceptions
and all exceptions have closed forms under Kupiec's test. Christoffersen's
test conditions on the state before each period, so it is undefined when
no period follows an exception (or none follows a period without one), and
it is reported as null with that reason, as is the conditional coverage.
"""

from __future__ import annotations

import decimal
import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.domain.book import Book, BookLine, BookSource
from portable_core.domain.dates import month_end
from portable_core.errors import DataUnavailableError, ValidationError
from portable_core.errors.kinds import E_INVARIANT_BROKEN, E_OPT_INPUT, E_RISKY_SHORT_SAMPLE
from portable_core.optimize.blocks import tail
from portable_core.optimize.estimate import Frequency, History
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.services.ex_ante_risk import Hashes
from portable_core.services.historical_var import (
    book_losses,
    confidence_text,
    read_history,
    require_rate,
    require_tail,
    riskless_returns,
    value_at_risk,
)
from portable_core.services.index_construction import inputs_of
from portable_core.services.optimization_inputs import session_window, window_months

__all__ = [
    "DEFAULT_PERIODS",
    "DEFAULT_SIGNIFICANCE",
    "MIN_EXCEPTIONS",
    "BacktestLine",
    "BacktestReport",
    "BacktestRequest",
    "Breach",
    "Test",
    "Transitions",
    "backtest",
    "chi_squared_tail",
    "christoffersen",
    "conditional_coverage",
    "kupiec",
    "period_ends",
    "transitions",
]

#: The fewest exceptions a test may expect: ``(1 - a) N >= 5`` (ADR 0067 §7).
MIN_EXCEPTIONS: Final = 5

#: The default tested span, in periods: a year of sessions, stated as a default.
DEFAULT_PERIODS: Final = 250

#: The significance each test's p-value is set beside unless another is stated.
DEFAULT_SIGNIFICANCE: Final = Decimal("0.05")

#: The working precision of every logarithm, exponential and tail here.
_WIDE = decimal.Context(prec=60, rounding=decimal.ROUND_HALF_EVEN)
_SERIES = decimal.Context(prec=90, rounding=decimal.ROUND_HALF_EVEN)

#: pi to 100 digits: the error function's normalization needs its square root.
_PI: Final = Decimal(
    "3.141592653589793238462643383279502884197169399375105820974944592307816406286208998628034825342117068"
)

_ZERO = Decimal(0)
_ONE = Decimal(1)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── the chi-squared tail, in Decimal ─────────────────────────────────────────


def _erfc(z: Decimal) -> Decimal:
    """The complementary error function at ``z >= 0``, to at least 40 digits."""
    if z < 0:
        raise ValueError("the tail is taken at z >= 0 only")
    if z < 6:
        # erf(z) = 2/sqrt(pi) sum (-1)^n z^(2n+1) / (n! (2n+1)). Below 6 the
        # largest term is under 1e15, so 90 digits leave 60 after cancelling,
        # and 1 - erf(6) ~ 2e-17 leaves more than 40.
        with decimal.localcontext(_SERIES):
            square = z * z
            term = z
            total = z
            n = 0
            while True:
                n += 1
                term = -term * square / n
                step = term / (2 * n + 1)
                total += step
                if abs(step) < Decimal("1E-80"):
                    break
            return 1 - 2 * total / _PI.sqrt()
    return _erfc_fraction(z)


def _erfc_fraction(z: Decimal) -> Decimal:
    """``erfc(z) = exp(-z^2)/sqrt(pi) / (z + (1/2)/(z + 1/(z + (3/2)/(z + ...))))``.

    Evaluated from the bottom: at ``z >= 6`` two hundred levels converge far
    past 60 digits, and they agree with the series below 6 to 40 (a test).
    """
    with decimal.localcontext(_WIDE):
        fraction = z
        for k in range(200, 0, -1):
            fraction = z + (Decimal(k) / 2) / fraction
        return (-(z * z)).exp() / _PI.sqrt() / fraction


def chi_squared_tail(statistic: Decimal, degrees: int) -> Decimal:
    """``P(X > statistic)`` for chi-squared *degrees* of freedom, one or two.

    One: ``erfc(sqrt(x / 2))``. Two: ``exp(-x / 2)``.
    """
    if statistic < 0:
        raise ValueError("a likelihood ratio is never below zero")
    with decimal.localcontext(_WIDE):
        if degrees == 1:
            found = _erfc((statistic / 2).sqrt())
        elif degrees == 2:
            found = (-statistic / 2).exp()
        else:
            raise ValueError(f"{degrees} degrees of freedom: only one or two are used here")
    with decimal.localcontext(PORTABLE_CONTEXT):
        return +found


def _xlnp(count: int, p: Decimal) -> Decimal:
    """``count x ln(p)``, with ``0 ln 0 = 0``."""
    if count == 0:
        return _ZERO
    return count * p.ln()


# ── the tests ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Test:
    """One likelihood-ratio test: null, with a reason, where it is undefined."""

    name: str
    degrees: int
    statistic: Decimal | None
    p_value: Decimal | None
    #: ``p_value < significance``; None where the test is undefined.
    rejected: bool | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Transitions:
    """Christoffersen's counts: ``n_ij`` periods in state ``j`` after one in state ``i``."""

    n00: int
    n01: int
    n10: int
    n11: int


def transitions(hits: Sequence[bool]) -> Transitions:
    counts = {(a, b): 0 for a in (False, True) for b in (False, True)}
    for before, after in pairwise(hits):
        counts[(before, after)] += 1
    return Transitions(
        n00=counts[(False, False)],
        n01=counts[(False, True)],
        n10=counts[(True, False)],
        n11=counts[(True, True)],
    )


def _verdict(name: str, statistic: Decimal, degrees: int, significance: Decimal) -> Test:
    if statistic < 0:
        raise ValidationError(
            f"{name}'s likelihood ratio came out as {statistic}, below zero",
            code=E_INVARIANT_BROKEN,
            remedy="A likelihood ratio of a maximum against a restriction cannot; report it.",
        )
    with decimal.localcontext(PORTABLE_CONTEXT):
        statistic = +statistic
    p_value = chi_squared_tail(statistic, degrees)
    return Test(
        name=name,
        degrees=degrees,
        statistic=statistic,
        p_value=p_value,
        rejected=p_value < significance,
    )


def _kupiec_ratio(periods: int, exceptions: int, confidence: Decimal) -> Decimal:
    with decimal.localcontext(_WIDE):
        p = 1 - confidence
        observed = Decimal(exceptions) / periods
        restricted = _xlnp(periods - exceptions, 1 - p) + _xlnp(exceptions, p)
        free = _xlnp(periods - exceptions, 1 - observed) + _xlnp(exceptions, observed)
        return -2 * (restricted - free)


def kupiec(periods: int, exceptions: int, confidence: Decimal, significance: Decimal) -> Test:
    """Kupiec's proportion-of-failures test: *exceptions* in *periods* against ``1 - a``."""
    if not 0 <= exceptions <= periods or periods < 1:
        raise ValueError(f"{exceptions} exceptions in {periods} periods")
    return _verdict("kupiec", _kupiec_ratio(periods, exceptions, confidence), 1, significance)


def _independence_ratio(counts: Transitions) -> Decimal | str:
    if counts.n00 + counts.n01 == 0:
        return "no period follows one without an exception, so independence cannot be tested"
    if counts.n10 + counts.n11 == 0:
        return "no period follows an exception, so independence cannot be tested"
    with decimal.localcontext(_WIDE):
        pi0 = Decimal(counts.n01) / (counts.n00 + counts.n01)
        pi1 = Decimal(counts.n11) / (counts.n10 + counts.n11)
        total = counts.n00 + counts.n01 + counts.n10 + counts.n11
        pi = Decimal(counts.n01 + counts.n11) / total
        restricted = _xlnp(counts.n00 + counts.n10, 1 - pi) + _xlnp(counts.n01 + counts.n11, pi)
        free = (
            _xlnp(counts.n00, 1 - pi0)
            + _xlnp(counts.n01, pi0)
            + _xlnp(counts.n10, 1 - pi1)
            + _xlnp(counts.n11, pi1)
        )
        return -2 * (restricted - free)


def christoffersen(hits: Sequence[bool], significance: Decimal) -> Test:
    """Christoffersen's independence test of the exception series *hits*."""
    found = _independence_ratio(transitions(hits))
    if isinstance(found, str):
        return Test("independence", 1, None, None, None, reason=found)
    return _verdict("independence", found, 1, significance)


def conditional_coverage(
    hits: Sequence[bool], confidence: Decimal, significance: Decimal
) -> Test:
    """Kupiec's and Christoffersen's ratios summed, chi-squared with two degrees."""
    independence = _independence_ratio(transitions(hits))
    if isinstance(independence, str):
        return Test("conditional_coverage", 2, None, None, None, reason=independence)
    with decimal.localcontext(_WIDE):
        statistic = _kupiec_ratio(len(hits), sum(hits), confidence) + independence
    return _verdict("conditional_coverage", statistic, 2, significance)


# ── the request and the result ──────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class BacktestRequest:
    frequency: Frequency
    #: The estimation window ``W``, in periods.
    window: int
    #: The tested span ``N``, in periods.
    periods: int
    confidences: tuple[Decimal, ...]
    confidence_default: bool
    significance: Decimal = DEFAULT_SIGNIFICANCE
    significance_default: bool = True
    riskless_rate: Decimal | None = None
    window_default: bool = False
    periods_default: bool = False

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (
            ("method", "historical simulation"),
            ("realized", "hypothetical"),
            ("frequency", str(self.frequency)),
            ("window", str(self.window)),
            ("periods", str(self.periods)),
            ("confidences", ",".join(str(c) for c in self.confidences)),
            ("significance", str(self.significance)),
            (
                "riskless_rate",
                "none" if self.riskless_rate is None else str(self.riskless_rate),
            ),
        )


@dataclass(frozen=True, slots=True)
class Breach:
    """A period whose hypothetical loss exceeded the VaR forecast for it."""

    period: date
    loss: Decimal
    var: Decimal


@dataclass(frozen=True, slots=True)
class BacktestLine:
    confidence: Decimal
    periods: int
    expected: Decimal
    observed: int
    transitions: Transitions
    kupiec: Test
    independence: Test
    conditional_coverage: Test
    breaches: tuple[Breach, ...]


@dataclass(frozen=True, slots=True)
class BacktestReport:
    name: str
    source: BookSource
    as_of: date
    request: BacktestRequest
    history: History
    #: The first and last period tested.
    first: date
    last: date
    #: How many distinct sets of weights were held over the tested span: a
    #: `.port`'s drift with prices every period, a `.bmk`'s change when it
    #: is reconstituted.
    books: int
    lines: tuple[BacktestLine, ...]
    hashes: Hashes
    warnings: tuple[str, ...] = ()


# ── the walk ─────────────────────────────────────────────────────────────────


def period_ends(
    index: IndexRepositories, *, through: date, frequency: Frequency, count: int
) -> tuple[date, ...]:
    """The *count* period ends a backtest reads to *through*, and the one before them.

    The first is the end before the first period: the book held through a
    period is the one held at the end of the period before it.
    """
    if frequency is Frequency.DAILY:
        previous, ends = session_window(sorted(inputs_of(index).trading_days), through, count)
        return (previous, *ends)
    months = window_months(through, count)
    before = month_end(date(months[0].year, months[0].month, 1) - timedelta(days=1))
    return (before, *months)


def _union(books: Sequence[Book], name: str) -> Book:
    """One book naming every asset any of *books* held, to read one history for all."""
    lines: dict[str, BookLine] = {}
    for book in books:
        for line in book.lines:
            seen = lines.get(line.label)
            if seen is not None and (
                seen.instrument_id != line.instrument_id or seen.security_id != line.security_id
            ):
                raise ValidationError(
                    f"{line.label} names two different holdings over the tested span",
                    code=E_OPT_INPUT,
                    remedy="Each asset is named once across the span. Correct the symbol "
                    "(ADR 0034), or test a shorter span (--periods).",
                    asset=line.label,
                )
            lines.setdefault(line.label, line)
    return Book(
        source=books[0].source,
        name=name,
        as_of=books[-1].as_of,
        lines=tuple(lines[label] for label in sorted(lines, key=lambda k: (k == "cash", k))),
    )


def _require_exceptions(confidence: Decimal, periods: int) -> None:
    cut = tail(confidence, periods)
    if cut.size < MIN_EXCEPTIONS:
        with decimal.localcontext(PORTABLE_CONTEXT):
            needed = int(
                (Decimal(MIN_EXCEPTIONS) / (1 - confidence)).to_integral_value(
                    rounding=decimal.ROUND_CEILING
                )
            )
        raise ValidationError(
            f"{periods} periods tested at {confidence_text(confidence)} expect "
            f"{cut.size.normalize():f} exceptions: fewer than the {MIN_EXCEPTIONS} a "
            "chi-squared test is read from",
            code=E_RISKY_SHORT_SAMPLE,
            remedy=(
                f"Test at least {needed} periods (--periods), over a .bmk whose history "
                "reaches back the window before them, or a lower confidence. Fewer "
                "expected exceptions cannot be told from chance (ADR 0067 §7)."
            ),
            periods=periods,
            confidence=str(confidence),
            minimum_exceptions=MIN_EXCEPTIONS,
            minimum_periods=needed,
        )


def backtest(
    book_at: Callable[[date], Book],
    index: IndexRepositories,
    request: BacktestRequest,
    *,
    through: date,
    name: str,
) -> BacktestReport:
    """Backtest the historical VaR of the book *book_at* gives at each period end.

    ``W + N`` periods are read to *through*; the last ``N`` are tested, each
    against the VaR of the book held at the end of the period before it,
    estimated from the ``W`` periods before it.
    """
    for confidence in request.confidences:
        require_tail(confidence, request.window, f"each window of {name}")
        _require_exceptions(confidence, request.periods)
    total = request.window + request.periods
    ends = period_ends(index, through=through, frequency=request.frequency, count=total)
    # ends[0] is the end before the first period; period t (0-based) ends at ends[t + 1].
    tested = range(request.window, total)
    try:
        held_at = {ends[t]: book_at(ends[t]) for t in tested}
    except DataUnavailableError as error:
        raise DataUnavailableError(
            f"{error.message}; a backtest values the book held at the end of every "
            "period before one it tests",
            code=error.code,
            remedy=(
                "Price the holdings over the span (`pt price`, or the broker-import "
                "skill's history pricing), test a span they are priced over (--periods, "
                "--as-of), or backtest a custom .bmk of the book's weights."
            ),
            **error.context,
        ) from error
    books = [held_at[ends[t]] for t in tested]
    history = read_history(
        _union(books, name),
        index,
        through=through,
        frequency=request.frequency,
        window=total,
    )
    if history.months != ends[1:]:
        raise ValidationError(
            "the history's periods are not the ones the books were read at",
            code=E_INVARIANT_BROKEN,
            remedy="Report it: both are read from the same calendar.",
        )
    cash = riskless_returns(history, request.riskless_rate)
    series: dict[tuple[tuple[str, Decimal], ...], tuple[Decimal, ...]] = {}
    hits: dict[Decimal, list[bool]] = {c: [] for c in request.confidences}
    breaches: dict[Decimal, list[Breach]] = {c: [] for c in request.confidences}
    digests = []
    for t in tested:
        book = held_at[ends[t]]
        digests.append(f"{ends[t].isoformat()}={book.digest()}")
        weights = book.weights
        require_rate(weights, history, request.riskless_rate)
        key = tuple(sorted((a, w) for a, w in weights.items() if w != 0))
        if key not in series:
            # Read from this book's first tested period's window to the end: a
            # later period holding the same book reads a slice of it.
            series[key] = book_losses(
                weights,
                history,
                cash,
                periods=range(t - request.window, total),
                what=f"{name} as held on {ends[t].isoformat()}",
            )
        offset = total - len(series[key])
        losses = series[key]
        window = losses[t - request.window - offset : t - offset]
        loss = losses[t - offset]
        for confidence in request.confidences:
            var = value_at_risk(window, confidence).var
            hit = loss > var
            hits[confidence].append(hit)
            if hit:
                breaches[confidence].append(
                    Breach(period=history.months[t], loss=loss, var=var)
                )
    warnings = []
    if request.frequency is Frequency.DAILY and history.months[-1] < through:
        warnings.append(
            f"The history's last session is {history.months[-1].isoformat()}, before "
            f"{through.isoformat()}: the tested span ends there."
        )
    lines = []
    for confidence in request.confidences:
        series_of = hits[confidence]
        lines.append(
            BacktestLine(
                confidence=confidence,
                periods=len(series_of),
                expected=tail(confidence, len(series_of)).size,
                observed=sum(series_of),
                transitions=transitions(series_of),
                kupiec=kupiec(len(series_of), sum(series_of), confidence, request.significance),
                independence=christoffersen(series_of, request.significance),
                conditional_coverage=conditional_coverage(
                    series_of, confidence, request.significance
                ),
                breaches=tuple(breaches[confidence]),
            )
        )
    return BacktestReport(
        name=name,
        source=books[-1].source,
        as_of=through,
        request=request,
        history=history,
        first=history.months[request.window],
        last=history.months[-1],
        books=len(series),
        lines=tuple(lines),
        hashes=Hashes(
            book=_sha256("\n".join(digests)),
            history=history.digest(),
            parameters=_sha256("\n".join(f"{k}={v}" for k, v in request.parameters())),
        ),
        warnings=tuple(warnings),
    )
