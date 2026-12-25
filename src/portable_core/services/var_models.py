"""How a VaR is read from a window of history: the four methods. ADR 0067 §5, §9.

`risky var` and `risky backtest` hand the same window, book and losses to a
:class:`Forecaster`, so the VaR that is backtested is the VaR that is
reported (#22). The methods:

* **Historical simulation:** the tail of the window's own losses.
* **Parametric:** a stated distribution, normal or Student-t, with the book's
  mean and its volatility ``sqrt(w' Sigma w)`` from the covariance `po` and
  `risky vol` estimate, here over one period and never annualized.
* **Monte Carlo:** scenarios drawn from that same distribution, the assets
  correlated by the Cholesky factor of that covariance. A book of linear
  weights has a closed form, the parametric figure, so each simulated figure
  carries it: the difference is the simulation's error, stated, not guessed.
* **Block bootstrap:** periods of the window redrawn in runs, `po`'s rows for
  the same seed.

Every figure is ``Decimal``, the draws included. Nothing is a default where
the choice moves the answer unseen: the distribution, its degrees of freedom,
the number of scenarios and the seed are stated or refused.

What a model does not change is the sample. The five-loss tail (ADR 0067 §7)
is asked of the window whatever the method: a fitted curve or ten thousand
draws add no observations to the ones they came from.
"""

from __future__ import annotations

import decimal
import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from operator import mul
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_INVARIANT_BROKEN, E_OPT_INPUT
from portable_core.optimize.blocks import tail
from portable_core.optimize.covariance import cholesky
from portable_core.optimize.draws import GENERATOR, StandardDraws, standard_draws
from portable_core.optimize.estimate import (
    CovarianceEstimate,
    CovarianceMethod,
    Frequency,
    History,
    bootstrap_rows,
    period_covariance,
)
from portable_core.services import tail_risk
from portable_core.services.distributions import (
    MAX_DEGREES,
    MIN_DEGREES,
    Distribution,
    unit_tail,
)
from portable_core.services.ex_ante_risk import variance

__all__ = [
    "HISTORICAL",
    "Fit",
    "Forecast",
    "Forecaster",
    "MeanMethod",
    "Shape",
    "VarMethod",
    "VarModel",
    "shape_of",
]

_ZERO = Decimal(0)


class VarMethod(enum.StrEnum):
    HISTORICAL = "historical"
    PARAMETRIC = "parametric"
    MONTE_CARLO = "monte_carlo"
    BLOCK_BOOTSTRAP = "block_bootstrap"


#: Each method as a result names it.
METHOD_NAMES: Final[Mapping[VarMethod, str]] = {
    VarMethod.HISTORICAL: "historical simulation",
    VarMethod.PARAMETRIC: "parametric",
    VarMethod.MONTE_CARLO: "monte carlo simulation",
    VarMethod.BLOCK_BOOTSTRAP: "block bootstrap",
}


class MeanMethod(enum.StrEnum):
    """What a fitted distribution is centred on. Cash earns its stated rate either way."""

    #: Each asset's mean return over the window, as historical simulation implies.
    HISTORICAL = "historical"
    #: No drift: the window's trend is not taken for a forecast.
    ZERO = "zero"


@dataclass(frozen=True, slots=True)
class VarModel:
    """A method and everything it needs stated. Checked on construction.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for a setting the method needs
            and was not given, was given and does not read, or cannot use.
    """

    method: VarMethod = VarMethod.HISTORICAL
    distribution: Distribution | None = None
    degrees_of_freedom: int | None = None
    mean: MeanMethod | None = None
    mean_default: bool = False
    covariance: CovarianceMethod | None = None
    covariance_default: bool = False
    ewma_lambda: Decimal | None = None
    scenarios: int | None = None
    seed: int | None = None
    block_length: int | None = None

    def __post_init__(self) -> None:
        student = self.distribution is Distribution.STUDENT_T
        ewma = self.covariance is CovarianceMethod.EWMA
        blocks = self.method is VarMethod.BLOCK_BOOTSTRAP
        for flag, value, wanted in (
            ("--distribution", self.distribution, self.fitted),
            ("--degrees-of-freedom", self.degrees_of_freedom, student),
            ("--mean", self.mean, self.fitted),
            ("--covariance", self.covariance, self.fitted),
            ("--ewma-lambda", self.ewma_lambda, ewma),
            ("--scenario-count", self.scenarios, self.simulated),
            ("--seed", self.seed, self.simulated),
            ("--block-length", self.block_length, blocks),
        ):
            self._require(flag, value is not None, wanted)
        degrees = self.degrees_of_freedom
        if degrees is not None and not MIN_DEGREES <= degrees <= MAX_DEGREES:
            raise _refuse(
                f"a Student-t with {degrees} degrees of freedom",
                f"State {MIN_DEGREES} to {MAX_DEGREES}: below {MIN_DEGREES} it has no "
                "variance for the covariance to state, and above it is a normal.",
            )
        for flag, number, least in (
            ("--scenario-count", self.scenarios, 1),
            ("--seed", self.seed, 0),
            ("--block-length", self.block_length, 1),
        ):
            if number is not None and number < least:
                raise _refuse(f"{flag} of {number}", f"State a whole number from {least}.")

    def _require(self, flag: str, given: bool, wanted: bool) -> None:
        if given == wanted:
            return
        what = f"--method {self.method}" + (
            f" --distribution {self.distribution}" if self.distribution else ""
        )
        if wanted:
            raise _refuse(
                f"{what} needs {flag}",
                f"State it with {flag}. It has no default: it moves the answer.",
            )
        raise _refuse(
            f"{what} does not read {flag}",
            f"Leave {flag} out, or name the method, distribution or covariance it goes with.",
        )

    @property
    def fitted(self) -> bool:
        """The method rests on a distribution fitted to the window, not on its losses."""
        return self.method in (VarMethod.PARAMETRIC, VarMethod.MONTE_CARLO)

    @property
    def simulated(self) -> bool:
        return self.method in (VarMethod.MONTE_CARLO, VarMethod.BLOCK_BOOTSTRAP)

    @property
    def name(self) -> str:
        return METHOD_NAMES[self.method]

    @property
    def shape_name(self) -> str | None:
        if self.distribution is None:
            return None
        if self.degrees_of_freedom is None:
            return "normal"
        return f"Student-t, {self.degrees_of_freedom} degrees of freedom"

    @property
    def short_label(self) -> str:
        """The method inside a figure's label: "parametric VaR (normal)"."""
        if self.method is VarMethod.HISTORICAL:
            return "historical VaR"
        if self.method is VarMethod.PARAMETRIC:
            return f"parametric VaR ({self.shape_name})"
        drawn = f"{self.scenarios:,} scenarios, seed {self.seed}"
        if self.method is VarMethod.MONTE_CARLO:
            return f"Monte Carlo VaR ({self.shape_name}; {drawn})"
        return f"bootstrap VaR (blocks of {self.block_length}; {drawn})"

    @property
    def generator(self) -> str | None:
        return GENERATOR if self.simulated else None

    def parameters(self) -> tuple[tuple[str, str], ...]:
        """What the parameter hash reads. Historical's is what it was before models."""
        out = [("method", self.name)]
        for name, value in (
            ("distribution", self.distribution),
            ("degrees_of_freedom", self.degrees_of_freedom),
            ("mean", self.mean),
            ("covariance", self.covariance),
            ("ewma_lambda", self.ewma_lambda),
            ("scenarios", self.scenarios),
            ("seed", self.seed),
            ("generator", self.generator),
            ("block_length", self.block_length),
        ):
            if value is not None:
                out.append((name, str(value)))
        return tuple(out)


HISTORICAL: Final = VarModel()


def _refuse(message: str, remedy: str) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy)


# ── what a method finds ──────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Fit:
    """The distribution fitted to one window, for one book: over one period."""

    #: The book's mean return a period: positive is a gain.
    mean: Decimal
    #: ``sqrt(w' Sigma w)`` over one period, never annualized.
    volatility: Decimal
    #: The covariance's shrinkage intensity, where its method has one.
    shrinkage: Decimal | None


@dataclass(frozen=True, slots=True)
class Forecast:
    """VaR and CVaR at each confidence, in the order they were asked for."""

    figures: tuple[tail_risk.TailFigures, ...]
    fit: Fit | None = None
    #: Monte Carlo's exact answer at each confidence, for a book of linear weights.
    closed_form: tuple[tail_risk.TailFigures, ...] | None = None


@dataclass(slots=True)
class Forecaster:
    """One model's VaR and CVaR of any book, over any window it is handed.

    A backtest calls it once a period. The draws depend on the seed and the
    number of assets alone, so they are drawn once and read again: every
    period's figure is the one `risky var` gives there from the same seed.
    """

    model: VarModel
    confidences: tuple[Decimal, ...]
    _draws: dict[int, StandardDraws] = field(default_factory=dict, repr=False)
    _rows: dict[int, tuple[int, ...]] = field(default_factory=dict, repr=False)

    def forecast(
        self,
        weights: Mapping[str, Decimal],
        history: History,
        cash: Sequence[Decimal],
        losses: Sequence[Decimal],
        window: range,
    ) -> Forecast:
        """VaR and CVaR from the periods *window* of *history*.

        *losses* are the book's over that window, and *cash* the riskless
        return of each period of the whole history.
        """
        model = self.model
        if model.method is VarMethod.HISTORICAL:
            return Forecast(self._read(losses))
        if model.method is VarMethod.BLOCK_BOOTSTRAP:
            return Forecast(self._read([losses[at] for at in self._bootstrap(len(losses))]))
        assert model.distribution is not None
        covariance = self._covariance(weights, history, window)
        fit = self._fit(weights, history, cash, losses, window, covariance)
        exact = []
        with decimal.localcontext(PORTABLE_CONTEXT):
            for confidence in self.confidences:
                unit = unit_tail(model.distribution, confidence, model.degrees_of_freedom)
                exact.append(
                    tail_risk.TailFigures(
                        cvar=fit.volatility * unit.mean_beyond - fit.mean,
                        var=fit.volatility * unit.quantile - fit.mean,
                    )
                )
        if model.method is VarMethod.PARAMETRIC:
            return Forecast(tuple(exact), fit)
        return Forecast(
            self._read(self._simulated(weights, covariance, fit)), fit, tuple(exact)
        )

    def _read(self, losses: Sequence[Decimal]) -> tuple[tail_risk.TailFigures, ...]:
        return tuple(
            tail_risk.of_losses(losses, tail(confidence, len(losses)))
            for confidence in self.confidences
        )

    def _bootstrap(self, periods: int) -> tuple[int, ...]:
        model = self.model
        assert model.scenarios is not None
        assert model.block_length is not None
        assert model.seed is not None
        if model.block_length > periods:
            raise _refuse(
                f"a block of {model.block_length} periods from a window of {periods}",
                "State a block length within the window.",
            )
        if periods not in self._rows:
            self._rows[periods] = bootstrap_rows(
                periods, model.scenarios, model.block_length, model.seed
            )
        return self._rows[periods]

    def _covariance(
        self, weights: Mapping[str, Decimal], history: History, window: range
    ) -> CovarianceEstimate:
        """Of the assets held with variance, over *window* alone."""
        assert self.model.covariance is not None
        held = tuple(a for a in history.risky if weights.get(a, _ZERO) != 0)
        if not held:
            raise _refuse(
                "the book is cash alone: no distribution is fitted to it",
                "Its return is the rate stated for it, and `--method historical` reads that.",
            )
        periods = tuple(history.months[t] for t in window)
        before = history.months[window.start - 1] if window.start else history.previous
        part = History(
            source=history.source,
            assets=held,
            months=periods,
            returns={a: {day: history.returns[a][day] for day in periods} for a in held},
            frequency=history.frequency,
            previous=before if history.frequency is Frequency.DAILY else None,
        )
        return period_covariance(
            part, self.model.covariance, ewma_lambda=self.model.ewma_lambda
        )

    def _fit(
        self,
        weights: Mapping[str, Decimal],
        history: History,
        cash: Sequence[Decimal],
        losses: Sequence[Decimal],
        window: range,
        covariance: CovarianceEstimate,
    ) -> Fit:
        shrinkage = covariance.provenance.parameter("shrinkage")
        with decimal.localcontext(PORTABLE_CONTEXT):
            if self.model.mean is MeanMethod.HISTORICAL:
                mean = -sum(losses, _ZERO) / len(losses)
            else:
                held = sum((weights.get(a, _ZERO) for a in sorted(history.riskless)), _ZERO)
                mean = held * sum((cash[t] for t in window), _ZERO) / len(window)
            return Fit(
                mean=mean,
                volatility=variance(weights, covariance).sqrt(),
                shrinkage=None if shrinkage is None else Decimal(shrinkage),
            )

    def _simulated(
        self, weights: Mapping[str, Decimal], covariance: CovarianceEstimate, fit: Fit
    ) -> tuple[Decimal, ...]:
        """Each scenario's loss, ``-(mean + w' L z)``, a Student-t's ``z`` scaled.

        ``L z`` is every asset's return about its mean. ``w' L`` is the same
        in every scenario, so it is multiplied out once.
        """
        model = self.model
        assert model.scenarios is not None
        assert model.seed is not None
        assets = covariance.assets
        if len(assets) not in self._draws:
            self._draws[len(assets)] = standard_draws(
                model.scenarios, len(assets), model.seed, degrees=model.degrees_of_freedom
            )
        draws = self._draws[len(assets)]
        try:
            lower = cholesky(covariance.matrix)
        except ValueError as error:
            raise ValidationError(
                f"the covariance could not be factored: {error}",
                code=E_INVARIANT_BROKEN,
                remedy="A covariance that passed the positive semi-definite check can be; "
                "report it.",
            ) from error
        with decimal.localcontext(PORTABLE_CONTEXT):
            loading = [
                sum((weights[a] * lower[i][j] for i, a in enumerate(assets)), _ZERO)
                for j in range(len(assets))
            ]
            moves = [sum(map(mul, loading, row), _ZERO) for row in draws.normals]
            if draws.scales is not None:
                moves = list(map(mul, moves, draws.scales))
            return tuple(-(fit.mean + move) for move in moves)


# ── whether the shape fits ───────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Shape:
    """How far the window's own returns are from the normal's shape.

    Moments over ``n``, of the book's returns: a normal has zero of each. All
    None for a book whose return never moved.
    """

    skewness: Decimal | None
    excess_kurtosis: Decimal | None
    #: The Student-t with that kurtosis, ``4 + 6 / excess``: None unless it is above zero.
    implied_degrees_of_freedom: Decimal | None


def shape_of(losses: Sequence[Decimal]) -> Shape:
    with decimal.localcontext(PORTABLE_CONTEXT):
        count = len(losses)
        mean = sum(losses, _ZERO) / count
        away = [mean - loss for loss in losses]  # A return is a loss with its sign turned.
        second = sum((a * a for a in away), _ZERO) / count
        if second == 0:
            return Shape(None, None, None)
        third = sum((a**3 for a in away), _ZERO) / count
        fourth = sum((a**4 for a in away), _ZERO) / count
        excess = fourth / (second * second) - 3
        return Shape(
            skewness=third / (second * second.sqrt()),
            excess_kurtosis=excess,
            implied_degrees_of_freedom=4 + 6 / excess if excess > 0 else None,
        )
