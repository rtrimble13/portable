"""Estimation: covariance, expected returns and scenarios, and what each records. ADR 0061 §3.

The histories here are written out, so every refusal and every number can be
read against the input that produced it. Ledoit-Wolf and OAS are checked
against skfolio and scikit-learn, as independent implementations.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from decimal import localcontext

import numpy as np
import pytest
from skfolio.moments import OAS as SkfolioOAS
from skfolio.moments import LedoitWolf as SkfolioLedoitWolf

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.estimate import (
    PERIODS_PER_YEAR,
    CovarianceMethod,
    History,
    Ragged,
    ReturnsMethod,
    ScenarioMethod,
    estimate_covariance,
    expected_returns,
    scenarios,
)

pytestmark = pytest.mark.unit

#: The tolerance Ledoit-Wolf and OAS are held to against skfolio: both are the
#: same closed form, so they differ only by floating-point rounding.
SHRINKAGE_TOLERANCE = 1e-15


def _months(count: int, *, last: date = date(2025, 12, 31)) -> tuple[date, ...]:
    out = []
    year, month = last.year, last.month
    for _ in range(count):
        nxt = date(year + (month == 12), month % 12 + 1, 1)
        out.append(date.fromordinal(nxt.toordinal() - 1))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return tuple(reversed(out))


def _random_history(months: int = 40, assets: int = 5, seed: int = 7) -> History:
    """Correlated returns, written to Decimal through their repr."""
    rng = np.random.default_rng(seed)
    mix = rng.normal(0, 1, (assets, assets))
    x = rng.normal(0.008, 0.04, (months, assets)) @ mix * 0.5
    window = _months(months)
    labels = tuple(f"S{i}" for i in range(assets))
    return History(
        source="test",
        assets=labels,
        months=window,
        returns={
            label: {m: D(repr(float(x[t, i]))) for t, m in enumerate(window)}
            for i, label in enumerate(labels)
        },
    )


def _matrix(history: History) -> np.ndarray:
    return np.array(
        [[float(history.returns[a][m]) for a in history.risky] for m in history.months]
    )


SMALL = History(
    source="by hand",
    assets=("A", "B"),
    months=_months(3),
    returns={
        "A": dict(zip(_months(3), (D("0.01"), D("0.03"), D("0.02")), strict=True)),
        "B": dict(zip(_months(3), (D("0.02"), D("0.00"), D("0.04")), strict=True)),
    },
)


# ── covariance ───────────────────────────────────────────────────────────────


def test_sample_covariance_by_hand() -> None:
    """A: mean 0.02, deviations -1, +1, 0 (in %). B: mean 0.02, deviations 0, -2, +2.

    var A = (1 + 1 + 0) / 2 = 1 (%²), var B = (0 + 4 + 4) / 2 = 4, cov = (0 - 2 + 0) / 2
    = -1. Annualized x12, in units of 0.0001.
    """
    estimate = estimate_covariance(SMALL, CovarianceMethod.SAMPLE)
    expected = [[D("0.0012"), D("-0.0012")], [D("-0.0012"), D("0.0048")]]
    for row, want in zip(estimate.matrix, expected, strict=True):
        for got, value in zip(row, want, strict=True):
            assert abs(got - value) < D("1E-17")
    assert estimate.matrix[0][1] == estimate.matrix[1][0]


def test_ledoit_wolf_matches_skfolio_within_tolerance() -> None:
    history = _random_history()
    estimate = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    oracle = SkfolioLedoitWolf().fit(_matrix(history)).covariance_ * PERIODS_PER_YEAR
    ours = np.array([[float(v) for v in row] for row in estimate.matrix])
    assert np.max(np.abs(ours - oracle)) < SHRINKAGE_TOLERANCE
    shrinkage = D(estimate.provenance.parameter("shrinkage") or "nan")
    assert D(0) < shrinkage < D(1)


def test_oas_matches_skfolio_within_tolerance() -> None:
    history = _random_history(seed=11)
    estimate = estimate_covariance(history, CovarianceMethod.OAS)
    oracle = SkfolioOAS().fit(_matrix(history)).covariance_ * PERIODS_PER_YEAR
    ours = np.array([[float(v) for v in row] for row in estimate.matrix])
    assert np.max(np.abs(ours - oracle)) < SHRINKAGE_TOLERANCE


def test_ewma_by_hand_and_lambda_has_no_default() -> None:
    """Weights 0.25, 0.5, 1 normalised to 1/7, 2/7, 4/7, for lambda 0.5 over three months."""
    with pytest.raises(ValidationError, match="lambda"):
        estimate_covariance(SMALL, CovarianceMethod.EWMA)
    estimate = estimate_covariance(SMALL, CovarianceMethod.EWMA, ewma_lambda=D("0.5"))
    a = np.array([0.01, 0.03, 0.02])
    w = np.array([1, 2, 4]) / 7
    var_a = float(w @ (a - w @ a) ** 2) * 12
    assert abs(float(estimate.matrix[0][0]) - var_a) < 1e-15
    assert estimate.provenance.parameter("lambda") == "0.5"


def test_estimator_and_window_recorded_on_result() -> None:
    history = _random_history(months=36)
    estimate = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    provenance = estimate.provenance
    assert provenance.method == "ledoit_wolf"
    assert provenance.source == "test"
    assert provenance.months == history.months
    assert provenance.observations == 36
    assert provenance.first_month == history.months[0]
    assert provenance.last_month == date(2025, 12, 31)
    assert provenance.parameter("frequency") == "monthly"
    assert provenance.parameter("annualization") == "12"
    assert provenance.parameter("shrinkage") is not None
    assert provenance.input_hash == history.digest()
    assert len(provenance.input_hash) == 64


def test_the_input_hash_moves_with_any_input() -> None:
    changed = History(
        source=SMALL.source,
        assets=SMALL.assets,
        months=SMALL.months,
        returns={**SMALL.returns, "A": {**SMALL.returns["A"], SMALL.months[0]: D("0.011")}},
    )
    assert changed.digest() != SMALL.digest()
    assert SMALL.digest() == History(**{f: getattr(SMALL, f) for f in SMALL.__slots__}).digest()


def test_the_estimate_is_deterministic() -> None:
    history = _random_history()
    first = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    second = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    assert first.matrix == second.matrix


# ── short, ragged and missing history ────────────────────────────────────────


def _ragged() -> History:
    """S2 starts four months late: 6 of 10 months."""
    months = _months(10)
    base = _random_history(months=10, assets=3, seed=3)
    returns = {a: dict(base.returns[a]) for a in base.assets}
    for m in months[:4]:
        del returns["S2"][m]
    return History(source="test", assets=base.assets, months=months, returns=returns)


def test_short_history_is_reported_not_dropped() -> None:
    history = _ragged()
    with pytest.raises(ValidationError) as refused:
        estimate_covariance(history, CovarianceMethod.SAMPLE)
    assert refused.value.code == E_OPT_INPUT
    assert "S2 (6)" in refused.value.message

    estimate = estimate_covariance(history, CovarianceMethod.SAMPLE, ragged=Ragged.COMMON)
    assert estimate.short == ("S2",)
    assert estimate.assets == history.assets  # S2 is still in the covariance.
    assert estimate.matrix[2][2] > 0
    assert estimate.provenance.months == history.months[4:]
    assert estimate.provenance.parameter("ragged") == "common"
    coverage = {c.asset: c for c in estimate.coverage}
    assert coverage["S2"].observations == 6
    assert coverage["S2"].first_month == history.months[4]
    assert coverage["S0"].observations == 10


def test_pairwise_is_the_sample_covariance_only() -> None:
    """A over six months, B over the last three: each variance over its own months,
    the covariance over the three they share.

    A: mean 0.02, deviations -1, +1, 0, +2, -2, 0 (%): variance 10 / 5 = 2 (0.0002).
    B: 0.02, 0.00, 0.04: variance 8 / 2 = 4 (0.0004). Over months 3-5, A is
    0.04, 0.00, 0.02 and B 0.02, 0.00, 0.04: covariance (0 + 4 + 0) / 2 = 2 (0.0002).
    """
    months = _months(6)
    a = (D("0.01"), D("0.03"), D("0.02"), D("0.04"), D("0.00"), D("0.02"))
    b = (D("0.02"), D("0.00"), D("0.04"))
    history = History(
        source="test",
        assets=("A", "B"),
        months=months,
        returns={
            "A": dict(zip(months, a, strict=True)),
            "B": dict(zip(months[3:], b, strict=True)),
        },
    )
    with pytest.raises(ValidationError, match="pairwise"):
        estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF, ragged=Ragged.PAIRWISE)
    estimate = estimate_covariance(history, CovarianceMethod.SAMPLE, ragged=Ragged.PAIRWISE)
    want = [[D("0.0024"), D("0.0024")], [D("0.0024"), D("0.0048")]]
    for row, expected in zip(estimate.matrix, want, strict=True):
        for got, value in zip(row, expected, strict=True):
            assert abs(got - value) < D("1E-17")
    assert estimate.provenance.parameter("ragged") == "pairwise"


def test_an_asset_with_no_history_is_an_error() -> None:
    history = History(
        source="test",
        assets=("A", "B"),
        months=SMALL.months,
        returns={"A": SMALL.returns["A"], "B": {}},
    )
    with pytest.raises(ValidationError, match="B has no monthly return"):
        estimate_covariance(history, CovarianceMethod.SAMPLE, ragged=Ragged.COMMON)


def test_fewer_observations_than_assets_is_refused_unless_accepted() -> None:
    history = _random_history(months=4, assets=6)
    with pytest.raises(ValidationError, match="fewer observations than assets"):
        estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    accepted = estimate_covariance(
        history, CovarianceMethod.LEDOIT_WOLF, allow_fewer_observations=True
    )
    assert accepted.provenance.parameter("fewer_observations_than_assets") == "true"


def test_non_psd_covariance_is_refused() -> None:
    """Pairwise over three overlaps: A with B and B with C move together, A with C
    opposite. Each pair is consistent; no covariance holds all three, so it is
    refused rather than repaired.

        month   0  1  2  3  4  5
        A       +  -  +  -
        B       +  -        +  -
        C             -  +  +  -
    """
    months = _months(6)
    up, down = D("0.02"), D("-0.02")
    history = History(
        source="test",
        assets=("A", "B", "C"),
        months=months,
        returns={
            "A": dict(zip(months[0:4], (up, down, up, down), strict=True)),
            "B": dict(zip(months[0:2] + months[4:6], (up, down, up, down), strict=True)),
            "C": dict(zip(months[2:6], (down, up, up, down), strict=True)),
        },
    )
    with pytest.raises(ValidationError) as refused:
        estimate_covariance(history, CovarianceMethod.SAMPLE, ragged=Ragged.PAIRWISE)
    assert refused.value.code == E_OPT_INPUT
    assert "positive semi-definite" in refused.value.message


def test_a_riskless_asset_has_no_variance_and_no_covariance() -> None:
    history = History(
        source="test",
        assets=("A", "B", "cash"),
        months=SMALL.months,
        returns={"A": SMALL.returns["A"], "B": SMALL.returns["B"]},
        riskless=frozenset({"cash"}),
    )
    estimate = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    assert estimate.matrix[2] == (D(0), D(0), D(0))
    assert [row[2] for row in estimate.matrix] == [D(0), D(0), D(0)]
    assert estimate.matrix[0][0] > 0


# ── expected returns ─────────────────────────────────────────────────────────


def test_historical_mean_by_hand_and_cash_needs_its_rate() -> None:
    result = expected_returns(SMALL, ReturnsMethod.HISTORICAL)
    assert result.values == (D("0.24"), D("0.24"))
    assert result.provenance.method == "historical"
    assert result.provenance.months == SMALL.months
    with_cash = History(
        source="test",
        assets=("A", "cash"),
        months=SMALL.months,
        returns={"A": SMALL.returns["A"]},
        riskless=frozenset({"cash"}),
    )
    with pytest.raises(ValidationError, match="cash is riskless"):
        expected_returns(with_cash, ReturnsMethod.HISTORICAL)
    stated = expected_returns(with_cash, ReturnsMethod.HISTORICAL, riskless_return=D("0.04"))
    assert stated.of("cash") == D("0.04")


def test_equilibrium_is_delta_sigma_w_in_decimal() -> None:
    covariance = estimate_covariance(SMALL, CovarianceMethod.SAMPLE)
    weights = {"A": D("0.5"), "B": D("0.5")}
    with pytest.raises(ValidationError, match="risk aversion"):
        expected_returns(
            SMALL, ReturnsMethod.EQUILIBRIUM, covariance=covariance, weights=weights
        )
    result = expected_returns(
        SMALL,
        ReturnsMethod.EQUILIBRIUM,
        covariance=covariance,
        weights=weights,
        risk_aversion=D("2.5"),
    )
    with localcontext() as ctx:
        ctx.prec = 28
        want_a = D("2.5") * (
            covariance.matrix[0][0] * D("0.5") + covariance.matrix[0][1] * D("0.5")
        )
    assert result.of("A") == want_a
    assert abs(result.of("A") - D(0)) < D("1E-17")  # 0.0012 - 0.0012, halved
    assert abs(result.of("B") - D("2.5") * D("0.0018")) < D("1E-17")
    assert result.provenance.parameter("risk_aversion") == "2.5"


def test_equilibrium_refuses_weights_that_are_not_one_per_asset() -> None:
    covariance = estimate_covariance(SMALL, CovarianceMethod.SAMPLE)
    with pytest.raises(ValidationError, match="one per asset"):
        expected_returns(
            SMALL,
            ReturnsMethod.EQUILIBRIUM,
            covariance=covariance,
            weights={"A": D(1)},
            risk_aversion=D(3),
        )
    with pytest.raises(ValidationError, match="sum to"):
        expected_returns(
            SMALL,
            ReturnsMethod.EQUILIBRIUM,
            covariance=covariance,
            weights={"A": D("0.5"), "B": D("0.6")},
            risk_aversion=D(3),
        )


def test_supplied_returns_cover_every_asset_and_name_their_source() -> None:
    with pytest.raises(ValidationError, match="where they came from"):
        expected_returns(SMALL, ReturnsMethod.SUPPLIED, supplied={"A": D(1), "B": D(1)})
    with pytest.raises(ValidationError, match="one per asset"):
        expected_returns(
            SMALL, ReturnsMethod.SUPPLIED, supplied={"A": D(1)}, supplied_source="views.csv"
        )
    result = expected_returns(
        SMALL,
        ReturnsMethod.SUPPLIED,
        supplied={"A": D("0.07"), "B": D("0.05")},
        supplied_source="views.csv",
    )
    assert result.values == (D("0.07"), D("0.05"))
    assert result.provenance.source == "views.csv"


# ── scenarios ────────────────────────────────────────────────────────────────


def test_historical_scenarios_are_the_months() -> None:
    drawn = scenarios(SMALL, ScenarioMethod.HISTORICAL)
    assert drawn.values.shape == (3, 2)
    assert drawn.values[1, 0] == 0.03
    assert drawn.provenance.months == SMALL.months


def test_drawn_scenarios_need_a_seed_and_repeat_from_it() -> None:
    history = _random_history()
    with pytest.raises(ValidationError, match="seed"):
        scenarios(history, ScenarioMethod.BLOCK_BOOTSTRAP, count=100, block_length=3)
    first = scenarios(
        history, ScenarioMethod.BLOCK_BOOTSTRAP, count=100, block_length=3, seed=42
    )
    second = scenarios(
        history, ScenarioMethod.BLOCK_BOOTSTRAP, count=100, block_length=3, seed=42
    )
    assert first.values.shape == (100, 5)
    assert np.array_equal(first.values, second.values)
    assert first.provenance.parameter("seed") == "42"
    # Every bootstrapped row is one of the months, and runs of three are consecutive.
    months = _matrix(history)
    rows = [int(np.flatnonzero((months == row).all(axis=1))[0]) for row in first.values]
    for start in range(0, 99, 3):
        assert rows[start + 1] == rows[start] + 1
        assert rows[start + 2] == rows[start] + 2


def test_monte_carlo_draws_from_the_estimates_with_a_seed() -> None:
    history = _random_history()
    covariance = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    mean = expected_returns(history, ReturnsMethod.HISTORICAL)
    drawn = scenarios(
        history,
        ScenarioMethod.MONTE_CARLO,
        count=20_000,
        seed=1,
        expected=mean,
        covariance=covariance,
    )
    again = scenarios(
        history,
        ScenarioMethod.MONTE_CARLO,
        count=20_000,
        seed=1,
        expected=mean,
        covariance=covariance,
    )
    assert np.array_equal(drawn.values, again.values)
    monthly = np.array([float(v) for v in mean.values]) / 12
    assert np.max(np.abs(drawn.values.mean(axis=0) - monthly)) < 0.002
    assert drawn.provenance.parameter("generator") == "PCG64"
