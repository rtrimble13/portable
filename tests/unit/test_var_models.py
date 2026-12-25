"""Parametric, Monte Carlo and bootstrap VaR. ADR 0067 §5, §9; issue #22."""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from scipy.stats import kurtosis, norm, skew
from scipy.stats import t as student

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.optimize.estimate import (
    CovarianceMethod,
    Frequency,
    History,
    ScenarioMethod,
    estimate_covariance,
    period_covariance,
    scenarios,
)
from portable_core.services import tail_risk
from portable_core.services.distributions import Distribution
from portable_core.services.value_at_risk import (
    book_losses,
    require_scenarios,
    riskless_returns,
)
from portable_core.services.var_models import (
    HISTORICAL,
    Forecast,
    Forecaster,
    MeanMethod,
    VarMethod,
    VarModel,
    shape_of,
)
from tests.unit.test_ex_ante_risk import _history as _monthly

pytestmark = pytest.mark.unit

D = Decimal
LEVELS = (D("0.95"), D("0.99"))
WEIGHTS = {"A": D("0.5"), "B": D("0.2"), "C": D("0.2"), "cash": D("0.1")}


def _daily(n: int = 500, seed: int = 3) -> History:
    """Three assets with a common move, and cash."""
    rng = random.Random(seed)
    days = tuple(date(2023, 1, 2) + timedelta(days=i) for i in range(n))
    returns: dict[str, dict[date, Decimal]] = {"A": {}, "B": {}, "C": {}}
    for day in days:
        market = rng.randint(-150, 160)
        for asset in returns:
            returns[asset][day] = D(market + rng.randint(-90, 90)) / 10_000
    return History(
        source="test",
        assets=("A", "B", "C", "cash"),
        months=days,
        returns=returns,
        riskless=frozenset({"cash"}),
        frequency=Frequency.DAILY,
        previous=date(2023, 1, 1),
    )


def _model(method: VarMethod = VarMethod.PARAMETRIC, **changes: Any) -> VarModel:
    base: dict[str, Any] = {
        "method": method,
        "distribution": Distribution.NORMAL,
        "mean": MeanMethod.HISTORICAL,
        "covariance": CovarianceMethod.SAMPLE,
    }
    if method is VarMethod.MONTE_CARLO:
        base |= {"scenarios": 20_000, "seed": 7}
    return VarModel(**(base | changes))


def _forecast(
    model: VarModel, history: History, weights: dict[str, Decimal] = WEIGHTS
) -> Forecast:
    cash = riskless_returns(history, D("0.0365"))
    losses = book_losses(weights, history, cash, what="test")
    return Forecaster(model, LEVELS).forecast(
        weights, history, cash, losses, range(len(losses))
    )


def _array(history: History) -> np.ndarray:
    return np.array(
        [[float(history.returns[a][d]) for a in ("A", "B", "C")] for d in history.months]
    )


STUDENT = {"distribution": Distribution.STUDENT_T, "degrees_of_freedom": 5}


@pytest.mark.parametrize("shape", [{}, STUDENT])
def test_parametric_var_against_numpy_and_scipy(shape: dict[str, Any]) -> None:
    """-(mean) + sigma q, from numpy's covariance and scipy's quantile."""
    history = _daily()
    found = _forecast(_model(**shape), history)
    x, w = _array(history), np.array([0.5, 0.2, 0.2])
    sigma = float(np.sqrt(w @ np.cov(x, rowvar=False) @ w))
    mean = float(w @ x.mean(axis=0)) + 0.1 * 0.0365 / 365
    law = student(5, scale=(3 / 5) ** 0.5) if shape else norm()
    assert found.fit is not None
    assert float(found.fit.volatility) == pytest.approx(sigma, rel=1e-12)
    assert float(found.fit.mean) == pytest.approx(mean, rel=1e-12)
    for level, figures in zip(LEVELS, found.figures, strict=True):
        q = law.ppf(float(level))
        assert float(figures.var) == pytest.approx(sigma * q - mean, rel=1e-10)
        assert figures.cvar > figures.var
    assert found.closed_form is None


def test_the_covariance_is_pos_and_risky_vols_over_one_period() -> None:
    """ADR 0067 §5: the same covariance. A monthly one, x12, is theirs."""
    history = _monthly(36)
    for method in (CovarianceMethod.LEDOIT_WOLF, CovarianceMethod.OAS, CovarianceMethod.SAMPLE):
        period = period_covariance(history, method)
        annual = estimate_covariance(history, method)
        assert period.provenance.parameter("annualization") == "none"
        with localcontext(PORTABLE_CONTEXT):
            assert annual.matrix == tuple(
                tuple(value * 12 for value in row) for row in period.matrix
            )


def test_a_covariance_from_fewer_periods_than_assets_is_refused() -> None:
    with pytest.raises(ValidationError, match="2 sessions for 3 assets") as caught:
        period_covariance(_daily(2), CovarianceMethod.SAMPLE)
    assert "on purpose" not in (caught.value.remedy or "")


@pytest.mark.parametrize("shape", [{}, STUDENT])
def test_monte_carlo_converges_on_the_closed_form(shape: dict[str, Any]) -> None:
    """The simulated figure is the parametric one, within its own sampling error."""
    history = _daily()
    simulated = _forecast(_model(VarMethod.MONTE_CARLO, **shape), history)
    exact = _forecast(_model(**shape), history)
    assert simulated.closed_form == exact.figures
    assert simulated.fit == exact.fit
    for drawn, closed in zip(simulated.figures, exact.figures, strict=True):
        assert drawn != closed
        assert float(drawn.var) == pytest.approx(float(closed.var), rel=0.05)
        assert float(drawn.cvar) == pytest.approx(float(closed.cvar), rel=0.08)


def test_monte_carlo_is_the_same_bytes_for_a_seed_and_moves_with_it() -> None:
    history = _daily()
    model = _model(VarMethod.MONTE_CARLO, scenarios=1000)
    assert _forecast(model, history) == _forecast(model, history)
    other = _model(VarMethod.MONTE_CARLO, scenarios=1000, seed=8)
    assert _forecast(other, history).figures != _forecast(model, history).figures


def test_the_bootstrap_draws_pos_rows() -> None:
    """`po`'s block bootstrap of the same months from the same seed, to the byte.

    Returns of few digits, so a float reads each exactly and the two agree whole.
    """
    history = _monthly(120, cash=False)
    weights = {"A": D("0.5"), "B": D("0.25"), "C": D("0.25")}
    model = VarModel(VarMethod.BLOCK_BOOTSTRAP, scenarios=1000, seed=4, block_length=6)
    ours = _forecast(model, history, weights).figures[0]
    drawn = scenarios(
        history, ScenarioMethod.BLOCK_BOOTSTRAP, count=1000, seed=4, block_length=6
    )
    found = tail_risk.figures(weights, tail_risk.setting(drawn, LEVELS[0]))
    assert (ours.var, ours.cvar) == (found.var, found.cvar)


def test_a_zero_mean_keeps_cashs_rate() -> None:
    history = _daily()
    found = _forecast(_model(mean=MeanMethod.ZERO), history)
    assert found.fit is not None
    # A tenth of the book in cash at 3.65% a year, a day at a time.
    assert found.fit.mean == D("0.00001")
    trend = _forecast(_model(), history)
    assert trend.fit is not None
    assert trend.fit.volatility == found.fit.volatility


def test_only_the_window_and_the_assets_held_are_read() -> None:
    """A backtest hands the whole history: a figure must not see past its window."""
    history = _daily(300)
    weights = {"A": D("0.7"), "B": D("0.3"), "C": D(0)}
    cash = riskless_returns(history, None)
    losses = book_losses(weights, history, cash, what="test")
    window = range(100, 250)
    inside = Forecaster(_model(covariance=CovarianceMethod.LEDOIT_WOLF), LEVELS).forecast(
        weights, history, cash, losses[100:250], window
    )
    days = history.months[100:250]
    alone = History(
        source="test",
        assets=("A", "B"),
        months=days,
        returns={a: {d: history.returns[a][d] for d in days} for a in ("A", "B")},
        frequency=Frequency.DAILY,
        previous=history.months[99],
    )
    expected = _forecast(_model(covariance=CovarianceMethod.LEDOIT_WOLF), alone, weights)
    assert inside == expected


def test_a_book_of_cash_has_no_distribution_to_fit() -> None:
    with pytest.raises(ValidationError, match="cash alone"):
        _forecast(_model(), _daily(), {"cash": D(1)})


@settings(max_examples=40, deadline=None)
@given(
    st.integers(min_value=0, max_value=10_000),
    st.sampled_from(["normal", "student_t"]),
    st.sampled_from(list(VarMethod)),
    st.integers(min_value=-20, max_value=20),
)
def test_cvar_is_at_least_var_by_every_method(
    seed: int, shape: str, method: VarMethod, tilt: int
) -> None:
    """#22: for any sample, always; short weights included."""
    history = _daily(100, seed)
    weights = {"A": D(tilt) / 10, "B": 1 - D(tilt) / 10, "C": D("0.3"), "cash": D("-0.3")}
    if method is VarMethod.HISTORICAL:
        model = HISTORICAL
    elif method is VarMethod.BLOCK_BOOTSTRAP:
        model = VarModel(method, scenarios=500, seed=seed, block_length=5)
    else:
        extra = STUDENT if shape == "student_t" else {}
        draws = {"scenarios": 500} if method is VarMethod.MONTE_CARLO else {}
        model = _model(method, **extra, **draws)
    found = _forecast(model, history, weights)
    for figures in (*found.figures, *(found.closed_form or ())):
        assert figures.cvar >= figures.var


def test_the_windows_shape_against_scipy() -> None:
    history = _daily()
    losses = book_losses(WEIGHTS, history, riskless_returns(history, D(0)), what="test")
    returns = [-float(loss) for loss in losses]
    found = shape_of(losses)
    assert found.skewness is not None
    assert found.excess_kurtosis is not None
    assert float(found.skewness) == pytest.approx(skew(returns), rel=1e-9)
    assert float(found.excess_kurtosis) == pytest.approx(kurtosis(returns), rel=1e-9)
    # Flatter than a normal, so no Student-t has its kurtosis.
    assert found.excess_kurtosis < 0
    assert found.implied_degrees_of_freedom is None
    heavy = shape_of([D(0)] * 98 + [D(1), D(-1)])
    assert heavy.excess_kurtosis == 47
    assert heavy.implied_degrees_of_freedom is not None
    assert 4 < heavy.implied_degrees_of_freedom < D("4.2")
    assert shape_of([D("0.01")] * 10).excess_kurtosis is None


@pytest.mark.parametrize(
    ("settings_", "flag"),
    [
        ({"method": VarMethod.PARAMETRIC}, "--distribution"),
        ({"distribution": Distribution.NORMAL}, "--distribution"),
        ({"seed": 1}, "--seed"),
        (
            {
                "method": VarMethod.PARAMETRIC,
                "distribution": Distribution.STUDENT_T,
                "mean": MeanMethod.ZERO,
                "covariance": CovarianceMethod.SAMPLE,
            },
            "--degrees-of-freedom",
        ),
        (
            {
                "method": VarMethod.MONTE_CARLO,
                "distribution": Distribution.NORMAL,
                "mean": MeanMethod.ZERO,
                "covariance": CovarianceMethod.SAMPLE,
                "scenarios": 1000,
            },
            "--seed",
        ),
        (
            {"method": VarMethod.BLOCK_BOOTSTRAP, "scenarios": 1000, "seed": 1},
            "--block-length",
        ),
    ],
)
def test_what_a_method_needs_is_stated_and_what_it_ignores_is_refused(
    settings_: dict[str, Any], flag: str
) -> None:
    """A flag silently ignored would label a figure with what it was not."""
    with pytest.raises(ValidationError) as caught:
        VarModel(**settings_)
    assert caught.value.code == "PT-E-OPT-INPUT"
    assert flag in caught.value.message
    assert flag in (caught.value.remedy or "")


@pytest.mark.parametrize("degrees", [2, 1001])
def test_a_student_t_without_a_variance_is_refused(degrees: int) -> None:
    with pytest.raises(ValidationError, match="degrees of freedom"):
        _model(distribution=Distribution.STUDENT_T, degrees_of_freedom=degrees)


def test_a_simulations_own_tail_holds_five_scenarios() -> None:
    require_scenarios(D("0.99"), _model(VarMethod.MONTE_CARLO, scenarios=500))
    with pytest.raises(ValidationError) as caught:
        require_scenarios(D("0.99"), _model(VarMethod.MONTE_CARLO, scenarios=499))
    assert caught.value.code == "PT-E-RISKY-SHORT-SAMPLE"
    assert caught.value.context["minimum_scenarios"] == 500


def test_historical_simulation_hashes_as_it_did_before_the_other_methods() -> None:
    assert HISTORICAL.parameters() == (("method", "historical simulation"),)
    names = [name for name, _ in _model(VarMethod.MONTE_CARLO).parameters()]
    assert {"distribution", "covariance", "mean", "scenarios", "seed"} <= set(names)
