"""VaR and CVaR of a book as it stands, in ``Decimal``. ADR 0067 §5, §9.

`risky var` revalues today's book under its securities' own history: in
period ``t`` the book returns ``sum(w_i r_i,t)`` with today's weights, and
loses the negative of that. Historical VaR and CVaR are read from those
losses by :mod:`portable_core.services.tail_risk`, the definitions `po`'s
CVaR is reported by, so the two never differ in what they mean (#22). The
parametric, Monte Carlo and bootstrap figures are
:mod:`portable_core.services.var_models`'s, over the same window.

* **One period's horizon.** A daily VaR is a one-session VaR, a monthly one
  a one-month VaR. Nothing is scaled by the square root of time, which
  assumes independent, identically distributed returns (ADR 0067 §4).
* **Labelled in full**: method, confidence, horizon, frequency, the window
  and its last period, and the number of observations.
* **In money** for a `.port`: the fraction times the book's market value at
  its date, to the cent. A `.bmk` has no money.
* **Cash** is riskless, and returns the stated annual rate over each period:
  a twelfth of it a month, as `po` accrues it, or the days from the session
  before over 365, a day. A book holding cash is refused without a rate;
  zero may be stated, and is never assumed.

What is refused, never estimated (ADR 0067 §5, §7), whatever the method: a
window whose tail holds fewer than :data:`MIN_TAIL` observations at any
confidence asked for; an asset of the book without a return in every period
of the window; an option.
"""

from __future__ import annotations

import decimal
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT, quantize_money
from portable_core.domain.book import Book
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT, E_RISKY_SHORT_SAMPLE
from portable_core.optimize.blocks import tail
from portable_core.optimize.estimate import PERIODS_PER_YEAR, Frequency, History
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.services import tail_risk
from portable_core.services.ex_ante_risk import Hashes
from portable_core.services.optimization_inputs import daily_history_for, history_for
from portable_core.services.var_models import (
    HISTORICAL,
    Fit,
    Forecaster,
    Shape,
    VarModel,
    shape_of,
)

__all__ = [
    "ACCRUAL_DAYS",
    "DEFAULT_SESSIONS",
    "MIN_TAIL",
    "VarLine",
    "VarReport",
    "VarRequest",
    "book_losses",
    "confidence_text",
    "horizon",
    "measure",
    "read_history",
    "require_rate",
    "require_scenarios",
    "require_tail",
    "riskless_returns",
    "value_at_risk",
]

#: The fewest losses a tail at any confidence may hold: ``(1 - a) T >= 5`` (ADR 0067 §7).
MIN_TAIL: Final = 5

#: The default daily window, stated on the result as a default (ADR 0067 §4).
DEFAULT_SESSIONS: Final = 500

#: Cash's daily accrual: the stated annual rate times the days elapsed over 365.
ACCRUAL_DAYS: Final = 365

_ZERO = Decimal(0)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── the request ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class VarRequest:
    """What `risky var` measures: every choice stated, and whether it was a default."""

    frequency: Frequency
    #: Periods in the window: sessions for daily, months for monthly.
    window: int
    confidences: tuple[Decimal, ...]
    confidence_default: bool
    #: The annual rate cash earns; required when the book holds cash.
    riskless_rate: Decimal | None = None
    window_default: bool = False
    model: VarModel = HISTORICAL

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return (
            *self.model.parameters(),
            ("frequency", str(self.frequency)),
            ("window", str(self.window)),
            ("confidences", ",".join(str(c) for c in self.confidences)),
            (
                "riskless_rate",
                "none" if self.riskless_rate is None else str(self.riskless_rate),
            ),
        )


# ── reading the history ──────────────────────────────────────────────────────


def read_history(
    book: Book, index: IndexRepositories, *, through: date, frequency: Frequency, window: int
) -> History:
    """*book*'s assets' returns at *frequency*, over *window* periods to *through*."""
    if frequency is Frequency.DAILY:
        return daily_history_for(book, index, through=through, sessions=window)
    return history_for(book, index, through=through, months=window)


def horizon(frequency: Frequency) -> str:
    return "one session" if frequency is Frequency.DAILY else "one month"


def confidence_text(confidence: Decimal) -> str:
    """0.95 as ``95%``, 0.975 as ``97.5%``."""
    with decimal.localcontext(PORTABLE_CONTEXT):
        percent = (confidence * 100).normalize()
    return f"{percent:f}%"


def require_rate(
    weights: Mapping[str, Decimal], history: History, rate: Decimal | None
) -> None:
    """Refuse a book holding cash when no riskless rate is stated: zero is never assumed."""
    held = sorted(a for a in history.riskless if weights.get(a, _ZERO) != 0)
    if held and rate is None:
        raise ValidationError(
            f"the book holds {', '.join(held)}, and no rate is stated for it",
            code=E_OPT_INPUT,
            remedy=(
                "State the annual rate cash earns with --riskless-rate (0 is allowed, and "
                "recorded). It is never assumed."
            ),
            assets=held,
        )


def _needed(confidence: Decimal) -> int:
    """The fewest observations whose tail at *confidence* holds :data:`MIN_TAIL`."""
    with decimal.localcontext(PORTABLE_CONTEXT):
        return int(
            (Decimal(MIN_TAIL) / (1 - confidence)).to_integral_value(
                rounding=decimal.ROUND_CEILING
            )
        )


def require_scenarios(confidence: Decimal, model: VarModel) -> None:
    """Refuse a simulation whose own tail holds fewer than :data:`MIN_TAIL` scenarios.

    Raises:
        ValidationError: ``PT-E-RISKY-SHORT-SAMPLE``.
    """
    if model.scenarios is None:
        return
    cut = tail(confidence, model.scenarios)
    if cut.size < MIN_TAIL:
        needed = _needed(confidence)
        raise ValidationError(
            f"{model.scenarios} scenarios at {confidence_text(confidence)} leave "
            f"{cut.size.normalize():f} in the tail: fewer than the {MIN_TAIL} a tail is "
            "read from",
            code=E_RISKY_SHORT_SAMPLE,
            remedy=f"Draw at least {needed} (--scenario-count); ten thousand is usual.",
            scenarios=model.scenarios,
            confidence=str(confidence),
            minimum_tail=MIN_TAIL,
            minimum_scenarios=needed,
        )


def require_tail(confidence: Decimal, observations: int, what: str) -> None:
    """Refuse a tail of fewer than :data:`MIN_TAIL` observations (ADR 0067 §7).

    Of the window, whatever the method: a distribution fitted to a short
    sample, or drawn from one, is no better founded than its quantile.

    Raises:
        ValidationError: ``PT-E-RISKY-SHORT-SAMPLE``.
    """
    cut = tail(confidence, observations)
    if cut.size < MIN_TAIL:
        needed = _needed(confidence)
        raise ValidationError(
            f"{observations} observations at {confidence_text(confidence)} leave "
            f"{cut.size.normalize():f} in the tail of {what}: fewer than the {MIN_TAIL} a "
            "tail is read from",
            code=E_RISKY_SHORT_SAMPLE,
            remedy=(
                f"A window of at least {needed} periods (--window), over a .bmk whose "
                "history reaches back that far, or a lower confidence. A quantile read "
                "from fewer losses is a guess from one point (ADR 0067 §7)."
            ),
            observations=observations,
            confidence=str(confidence),
            minimum_tail=MIN_TAIL,
            minimum_observations=needed,
        )


def riskless_returns(history: History, rate: Decimal | None) -> tuple[Decimal, ...]:
    """Cash's return in each period of *history*: a twelfth a month, days/365 a session."""
    if rate is None:
        return tuple(_ZERO for _ in history.months)
    with decimal.localcontext(PORTABLE_CONTEXT):
        if history.frequency is Frequency.MONTHLY:
            return tuple(rate / PERIODS_PER_YEAR for _ in history.months)
        assert history.previous is not None
        out = []
        before = history.previous
        for day in history.months:
            out.append(rate * (day - before).days / ACCRUAL_DAYS)
            before = day
        return tuple(out)


def book_losses(
    weights: Mapping[str, Decimal],
    history: History,
    cash: Sequence[Decimal],
    *,
    periods: range | None = None,
    what: str,
) -> tuple[Decimal, ...]:
    """The book's loss in each period of *periods* (every one by default), in order.

    ``-sum(w_i r_i,t)``, cash at *cash*'s return, by :func:`tail_risk.losses`,
    so a loss here is `po`'s loss: positive is a loss. An asset the
    book holds at a non-zero weight must have a return in every period read.

    Raises:
        ValidationError: ``PT-E-RISKY-SHORT-SAMPLE`` for an asset without one.
    """
    span = range(len(history.months)) if periods is None else periods
    held = [a for a in history.assets if weights.get(a, _ZERO) != 0]
    days = [history.months[t] for t in span]
    for asset in held:
        if asset in history.riskless:
            continue
        returns = history.returns[asset]
        missing = [d for d in days if d not in returns]
        if missing:
            first = history.first_month(asset)
            raise ValidationError(
                f"{asset} has no {history.frequency} return for {missing[0].isoformat()}"
                + (f"; its first is {first.isoformat()}" if first else "; it has none")
                + f", inside the window {what} is measured over",
                code=E_RISKY_SHORT_SAMPLE,
                remedy=(
                    "A shorter window (--window), or a later --as-of. A scenario is every "
                    "asset in one period: an asset is never zero-filled or dropped."
                ),
                asset=asset,
                period=missing[0].isoformat(),
            )
    rows = [
        tuple(
            cash[t] if a in history.riskless else history.returns[a][history.months[t]]
            for a in held
        )
        for t in span
    ]
    return tail_risk.losses([weights[a] for a in held], rows)


def value_at_risk(losses: Sequence[Decimal], confidence: Decimal) -> tail_risk.TailFigures:
    """VaR and CVaR of equally likely *losses* at *confidence*: `po`'s definitions."""
    return tail_risk.of_losses(losses, tail(confidence, len(losses)))


def _amount(fraction: Decimal, total: Decimal | None) -> Decimal | None:
    """*fraction* of the book's market value, to the cent; None for a `.bmk`."""
    if total is None:
        return None
    with decimal.localcontext(PORTABLE_CONTEXT):
        product = fraction * total
    return quantize_money(product)


# ── the result ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class VarLine:
    """VaR and CVaR at one confidence: positive is a loss."""

    confidence: Decimal
    #: ``(1 - a) T``: the losses the window's tail holds, whatever the method.
    tail_size: Decimal
    var: Decimal
    cvar: Decimal
    #: In money, for a `.port`: the fraction times the book's market value, to the cent.
    var_amount: Decimal | None
    cvar_amount: Decimal | None
    #: "One-session 95% historical VaR, 500 sessions to 2025-12-31".
    label: str
    #: ``(1 - a) N``: the scenarios a simulation's tail holds. None without one.
    simulated_tail_size: Decimal | None = None
    #: Monte Carlo's exact answer for a book of linear weights: the parametric
    #: figure of the same fit, so the gap is the simulation's own error.
    closed_form: tail_risk.TailFigures | None = None


@dataclass(frozen=True, slots=True)
class VarReport:
    book: Book
    request: VarRequest
    history: History
    #: The window's periods, the first and last, and how many.
    first: date
    last: date
    observations: int
    lines: tuple[VarLine, ...]
    #: The worst and best period of the book over the window: losses, positive is a loss.
    worst: Decimal
    best: Decimal
    hashes: Hashes
    warnings: tuple[str, ...] = ()
    #: The distribution fitted, and the window's own shape beside it: a
    #: parametric or Monte Carlo figure's, and None for the others.
    fit: Fit | None = None
    shape: Shape | None = None


def measure(
    book: Book,
    index: IndexRepositories,
    request: VarRequest,
    *,
    through: date | None = None,
) -> VarReport:
    """Today's book over its securities' history: VaR and CVaR at each confidence."""
    on = through or book.as_of
    for confidence in request.confidences:
        require_tail(confidence, request.window, f"{book.name} on {book.as_of.isoformat()}")
        require_scenarios(confidence, request.model)
    history = read_history(
        book, index, through=on, frequency=request.frequency, window=request.window
    )
    weights = book.weights
    require_rate(weights, history, request.riskless_rate)
    cash = riskless_returns(history, request.riskless_rate)
    losses = book_losses(weights, history, cash, what=book.name)
    count = len(losses)
    last = history.months[-1]
    unit = "sessions" if request.frequency is Frequency.DAILY else "months"
    model = request.model
    forecast = Forecaster(model, request.confidences).forecast(
        weights, history, cash, losses, range(count)
    )
    lines = []
    for at, confidence in enumerate(request.confidences):
        figures = forecast.figures[at]
        total = book.total_market_value
        lines.append(
            VarLine(
                confidence=confidence,
                tail_size=tail(confidence, count).size,
                var=figures.var,
                cvar=figures.cvar,
                var_amount=_amount(figures.var, total),
                cvar_amount=_amount(figures.cvar, total),
                label=(
                    f"One-{'session' if request.frequency is Frequency.DAILY else 'month'} "
                    f"{confidence_text(confidence)} {model.short_label}, {count} {unit} to "
                    f"{last.isoformat()}"
                ),
                simulated_tail_size=(
                    None if model.scenarios is None else tail(confidence, model.scenarios).size
                ),
                closed_form=forecast.closed_form[at] if forecast.closed_form else None,
            )
        )
    warnings = []
    if request.frequency is Frequency.DAILY and last < on:
        warnings.append(
            f"The history's last {'session' if unit == 'sessions' else 'month end'} is "
            f"{last.isoformat()}, before {on.isoformat()}: the window ends there."
        )
    return VarReport(
        book=book,
        request=request,
        history=history,
        first=history.months[0],
        last=last,
        observations=count,
        lines=tuple(lines),
        worst=max(losses),
        best=min(losses),
        hashes=Hashes(
            book=book.digest(),
            history=history.digest(),
            parameters=_sha256("\n".join(f"{k}={v}" for k, v in request.parameters())),
        ),
        warnings=tuple(warnings),
        fit=forecast.fit,
        shape=shape_of(losses) if model.fitted else None,
    )
