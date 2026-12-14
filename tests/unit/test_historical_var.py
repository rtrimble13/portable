"""Historical VaR and CVaR, in ``Decimal``. ADR 0067 §5, §7; issue #22."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.optimize.estimate import Frequency, History, ScenarioMethod, scenarios
from portable_core.services import historical_var, tail_risk
from portable_core.services.historical_var import (
    book_losses,
    require_rate,
    require_tail,
    riskless_returns,
    value_at_risk,
)

D = Decimal


def _months(n: int) -> tuple[date, ...]:
    out = []
    year, month = 2015, 1
    for _ in range(n):
        out.append(date(year, month, 28))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return tuple(out)


def _history(n: int = 120, *, cash: bool = False) -> History:
    """Two assets whose returns are short decimals, so a float reads each exactly."""
    months = _months(n)
    a = {m: D((i * 7) % 23 - 11) / 100 for i, m in enumerate(months)}
    b = {m: D((i * 5) % 17 - 8) / 100 for i, m in enumerate(months)}
    return History(
        source="test",
        assets=("A", "B", "cash") if cash else ("A", "B"),
        months=months,
        returns={"A": a, "B": b},
        riskless=frozenset({"cash"}) if cash else frozenset(),
    )


def test_var_and_cvar_are_pos_on_the_same_scenarios() -> None:
    """`po`'s CVaR of a book over its historical months is `risky`'s, to the byte."""
    history = _history()
    weights = {"A": D("0.6"), "B": D("0.4")}
    found = tail_risk.figures(
        weights, tail_risk.setting(scenarios(history, ScenarioMethod.HISTORICAL), D("0.95"))
    )
    losses = book_losses(weights, history, riskless_returns(history, None), what="test")
    ours = value_at_risk(losses, D("0.95"))
    assert (ours.var, ours.cvar) == (found.var, found.cvar)


def test_var_is_the_ceiling_quantile_and_cvar_the_tail_mean() -> None:
    """Twenty losses 1..20 at 0.9: VaR the 18th smallest, CVaR the mean of the worst two."""
    losses = [D(i) for i in range(1, 21)]
    found = value_at_risk(losses, D("0.9"))
    assert found.var == D(18)
    assert found.cvar == D("19.5")
    # 0.95 of 30: a tail of 1.5, the worst in full and half the next.
    found = value_at_risk([D(i) for i in range(1, 31)], D("0.95"))
    with localcontext(PORTABLE_CONTEXT):
        assert found.cvar == (D(30) + D("0.5") * D(29)) / D("1.5")


@settings(max_examples=200, deadline=None)
@given(
    st.lists(
        st.decimals(min_value=D("-0.5"), max_value=D("0.5"), places=6, allow_nan=False),
        min_size=1,
        max_size=300,
    ),
    st.sampled_from([D("0.5"), D("0.9"), D("0.95"), D("0.975"), D("0.99")]),
)
def test_cvar_is_at_least_var(losses: list[Decimal], confidence: Decimal) -> None:
    """#22: CVaR >= VaR for every sample, at every confidence."""
    found = value_at_risk(losses, confidence)
    assert found.cvar >= found.var
    assert max(losses) >= found.cvar


def test_short_sample_var_is_refused() -> None:
    """ADR 0067 §7: the tail holds five losses, or the confidence is refused."""
    require_tail(D("0.95"), 100, "test")
    require_tail(D("0.99"), 500, "test")
    for confidence, observations, needed in ((D("0.95"), 99, 100), (D("0.99"), 250, 500)):
        with pytest.raises(ValidationError) as caught:
            require_tail(confidence, observations, "test")
        assert caught.value.code == "PT-E-RISKY-SHORT-SAMPLE"
        assert caught.value.context["minimum_observations"] == needed


def test_cash_needs_a_stated_rate_and_zero_is_allowed() -> None:
    history = _history(cash=True)
    with pytest.raises(ValidationError, match="no rate is stated"):
        require_rate({"A": D("0.5"), "cash": D("0.5")}, history, None)
    require_rate({"A": D("0.5"), "cash": D("0.5")}, history, D(0))
    # Cash at no weight earns nothing either way.
    require_rate({"A": D(1), "cash": D(0)}, history, None)


def test_cash_accrues_a_twelfth_a_month_and_days_over_365_a_session() -> None:
    monthly = _history(cash=True)
    assert set(riskless_returns(monthly, D("0.06"))) == {D("0.005")}
    days = (date(2025, 1, 3), date(2025, 1, 6), date(2025, 1, 7))
    daily = History(
        source="test",
        assets=("A", "cash"),
        months=days,
        returns={"A": dict.fromkeys(days, D(0))},
        riskless=frozenset({"cash"}),
        frequency=Frequency.DAILY,
        previous=date(2025, 1, 2),
    )
    # Thursday to Friday is one day, Friday to Monday three.
    assert riskless_returns(daily, D("0.0365")) == (D("0.0001"), D("0.0003"), D("0.0001"))


def test_an_asset_without_every_period_is_refused_not_dropped() -> None:
    history = _history(30)
    short = dict(history.returns["B"])
    del short[history.months[3]]
    ragged = History(
        source="test",
        assets=history.assets,
        months=history.months,
        returns={"A": history.returns["A"], "B": short},
    )
    with pytest.raises(ValidationError) as caught:
        book_losses({"A": D("0.5"), "B": D("0.5")}, ragged, [D(0)] * 30, what="the test")
    assert caught.value.code == "PT-E-RISKY-SHORT-SAMPLE"
    assert caught.value.context["asset"] == "B"
    # Held at no weight, its gap does not matter.
    book_losses({"A": D(1), "B": D(0)}, ragged, [D(0)] * 30, what="the test")


def test_a_daily_history_is_never_estimated_from() -> None:
    """Every estimate annualizes x12: a daily history is refused there."""
    days = _months(30)
    daily = History(
        source="test",
        assets=("A",),
        months=days,
        returns={"A": dict.fromkeys(days, D("0.01"))},
        frequency=Frequency.DAILY,
        previous=date(2014, 12, 31),
    )
    with pytest.raises(ValidationError, match="daily history"):
        scenarios(daily, ScenarioMethod.HISTORICAL)


def test_a_monthly_history_hashes_as_it_did_before_daily_ones() -> None:
    """`po`'s recorded input hashes stand: the frequency is hashed only when daily."""
    history = _history(3)
    assert "frequency" not in repr(history.digest())
    daily = History(
        source=history.source,
        assets=history.assets,
        months=history.months,
        returns=history.returns,
        frequency=Frequency.DAILY,
        previous=date(2014, 12, 31),
    )
    assert daily.digest() != history.digest()


def test_confidence_reads_as_a_percent() -> None:
    assert historical_var.confidence_text(D("0.95")) == "95%"
    assert historical_var.confidence_text(D("0.975")) == "97.5%"
