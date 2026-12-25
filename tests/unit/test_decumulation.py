"""The ARVA withdrawal rate, d's conversions and the plan's year, in ``Decimal``. ADR 0068.

Held to the paper's own numbers (Sharkansky 2025, Table D1), to the closed
form of the annuity-due payment, to exact fractions for stated weights, and
to the plan year's boundaries, a leap day among them.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction
from pathlib import Path

import pytest

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.domain.spending import (
    RateBasis,
    RateForm,
    RateStatement,
    SpendingPlan,
    WeightShape,
)
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_SPEND_OUTSIDE_PLAN
from portable_core.services.decumulation import (
    annuity_due_rate,
    plan_year,
    resolve_rate,
    withdrawal_rate,
)

pytestmark = pytest.mark.unit

ONE = D(1)


def _constant(years: int) -> tuple[D, ...]:
    return (ONE,) * years


@pytest.mark.parametrize(
    ("years", "expected"),
    [(30, D("0.0746")), (10, D("0.1326")), (5, D("0.2275"))],
)
def test_the_papers_table_d1_withdrawal_rates(years: int, expected: D) -> None:
    """Sharkansky (2025), Table D1: 100% stock discounted at 6.9%, to four places."""
    found = withdrawal_rate(_constant(years), 1, D("0.069"))
    assert found.quantize(D("0.0001")) == expected


@pytest.mark.parametrize(
    "d", [D("-0.02"), D("0"), D("0.01"), D("0.035"), D("0.069"), D("0.12")]
)
@pytest.mark.parametrize("years", [1, 2, 5, 17, 30, 45])
def test_constant_weights_give_the_annuity_due_payment(d: D, years: int) -> None:
    """f_1 under constant weights is PMT(d, n, 1, 0, 1), to the context's last digits."""
    with localcontext(PORTABLE_CONTEXT):
        assert abs(withdrawal_rate(_constant(years), 1, d) - annuity_due_rate(d, years)) < D(
            "1E-30"
        )


@pytest.mark.parametrize("year", [1, 7, 30])
def test_a_later_year_is_the_payment_over_the_years_left(year: int) -> None:
    d = D("0.04")
    with localcontext(PORTABLE_CONTEXT):
        found = withdrawal_rate(_constant(30), year, d)
        assert abs(found - annuity_due_rate(d, 30 - year + 1)) < D("1E-30")


def test_the_final_year_spends_the_whole_sleeve() -> None:
    weights = (D("1.2"), D("1"), D("0.8"), D("0.5"))
    assert withdrawal_rate(weights, 4, D("0.05")) == ONE
    assert withdrawal_rate(_constant(30), 30, D("0.069")) == ONE


def test_no_return_spends_the_sleeve_in_equal_parts() -> None:
    assert withdrawal_rate(_constant(4), 1, D(0)) == D("0.25")


def test_stated_weights_match_exact_fractions() -> None:
    """f_t = w_t / sum_k w_k / (1 + d)^(k - t), checked against Fraction arithmetic."""
    weights = (D("1.10"), D("1.00"), D("0.95"), D("0.90"), D("1.30"))
    d = D("0.03")
    for year in range(1, 6):
        exact = Fraction(weights[year - 1]) / sum(
            Fraction(weights[k - 1]) / (1 + Fraction(d)) ** (k - year) for k in range(year, 6)
        )
        found = withdrawal_rate(weights, year, d)
        assert abs(Fraction(found) - exact) < Fraction(1, 10**30)


def test_a_year_outside_the_weights_is_an_error() -> None:
    with pytest.raises(ValueError, match="outside"):
        withdrawal_rate(_constant(5), 6, D("0.03"))
    with pytest.raises(ValueError, match="-100%"):
        withdrawal_rate(_constant(5), 1, D("-1"))


# ── d ────────────────────────────────────────────────────────────────────────


def _rate(**changes: object) -> RateStatement:
    fields: dict[str, object] = {
        "value": D("0.035"),
        "source": "a test",
        "basis": RateBasis.REAL,
        "form": RateForm.GEOMETRIC,
    }
    fields.update(changes)
    return RateStatement(**fields)  # type: ignore[arg-type]


def test_a_real_geometric_d_is_used_as_stated() -> None:
    found = resolve_rate(_rate())
    assert (found.real_geometric, found.steps) == (D("0.035"), ())


def test_a_nominal_d_is_deflated_exactly_and_the_step_printed() -> None:
    found = resolve_rate(_rate(value=D("0.06"), basis=RateBasis.NOMINAL, inflation=D("0.025")))
    with localcontext(PORTABLE_CONTEXT):
        assert found.real_geometric == D("1.06") / D("1.025") - ONE
    assert len(found.steps) == 1 and "1 + r = (1 + n) / (1 + i)" in found.steps[0]


def test_an_arithmetic_d_is_compounded_as_a_lognormal_median() -> None:
    found = resolve_rate(_rate(value=D("0.08"), form=RateForm.ARITHMETIC, volatility=D("0.18")))
    with localcontext(PORTABLE_CONTEXT):
        expected = D("1.08") / (ONE + (D("0.18") / D("1.08")) ** 2).sqrt() - ONE
    assert found.real_geometric == expected
    assert D("0.06") < found.real_geometric < D("0.08")
    assert "lognormal" in found.steps[0]


def test_a_nominal_arithmetic_d_is_compounded_then_deflated() -> None:
    found = resolve_rate(
        _rate(
            value=D("0.08"),
            form=RateForm.ARITHMETIC,
            volatility=D("0.18"),
            basis=RateBasis.NOMINAL,
            inflation=D("0.025"),
        )
    )
    assert len(found.steps) == 2
    assert found.steps[0].startswith("arithmetic") and found.steps[1].startswith("nominal")


# ── the plan's year ──────────────────────────────────────────────────────────


def _plan(start: date, years: int = 30) -> SpendingPlan:
    return SpendingPlan(
        source=Path("plan.toml"),
        sha256="0" * 64,
        name=None,
        start=start,
        years=years,
        rate=_rate(),
        shape=WeightShape.CONSTANT,
        weights=_constant(years),
        sleeve_classes=("us_equity",),
        ladder_classes=(),
        reserve=D(0),
        dollars_of=None,
        ladder_cash_flows=None,
    )


def test_the_plan_year_turns_on_the_anniversary() -> None:
    plan = _plan(date(2026, 7, 1))
    first = plan_year(plan, date(2027, 6, 30))
    second = plan_year(plan, date(2027, 7, 1))
    assert (first.year, first.years_left) == (1, 30)
    assert (first.begins, first.ends) == (date(2026, 7, 1), date(2027, 6, 30))
    assert (second.year, second.years_left, second.begins) == (2, 29, date(2027, 7, 1))


def test_a_leap_day_start_turns_on_28_february_otherwise() -> None:
    plan = _plan(date(2028, 2, 29))
    assert plan_year(plan, date(2029, 2, 27)).year == 1
    assert plan_year(plan, date(2029, 2, 28)).year == 2
    assert plan_year(plan, date(2032, 2, 29)).begins == date(2032, 2, 29)


def test_a_date_before_the_start_is_refused() -> None:
    with pytest.raises(ValidationError) as refused:
        plan_year(_plan(date(2026, 1, 1)), date(2025, 12, 31))
    assert refused.value.code == E_SPEND_OUTSIDE_PLAN


def test_a_date_after_year_t_is_refused_not_spent_again() -> None:
    plan = _plan(date(2026, 1, 1), years=3)
    assert plan_year(plan, date(2028, 12, 31)).year == 3
    with pytest.raises(ValidationError) as refused:
        plan_year(plan, date(2029, 1, 1))
    assert refused.value.code == E_SPEND_OUTSIDE_PLAN
    assert "2028-12-31" in refused.value.message
