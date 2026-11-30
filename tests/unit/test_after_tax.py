"""The after-tax arithmetic of ADR 0053, against the USIPC standards' own example.

USIPC After-Tax Performance Standards, Appendix A, C.i, Example 1: a month of
30 days, a starting value of 10.00, distributions of 1.75 long-term gains and
0.75 short-term gains and income paid out on day 10, an ending value of 10.50,
at 20.0% long-term and 39.6% ordinary rates. The standard gives a before-tax
return of 36.0% and a pre-liquidation after-tax return of 28.2%.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from decimal import localcontext

import pytest

from portable_core.domain.returns import Basis, BasisMeasure
from portable_core.services.after_tax import TaxEvent, TaxKind, deduct, ordinary_income_rate
from portable_core.services.returns import RETURN_CONTEXT, dietz_parts

pytestmark = pytest.mark.unit

AFTER = date(2025, 5, 31)
THROUGH = date(2025, 6, 30)


def _example() -> tuple[BasisMeasure, int]:
    gain, capital = dietz_parts(
        D("10.00"), D("10.50"), [(date(2025, 6, 10), D("-2.50"))], after=AFTER, through=THROUGH
    )
    return BasisMeasure(Basis.NET_OF_FEES, gain, capital), (THROUGH - AFTER).days


def test_usipc_example_1_before_tax_is_3_over_10_less_2_5_times_20_over_30() -> None:
    """3 / (10 - 2.5 x 20/30) = 36.0%: the before-tax side of the example."""
    measure, days = _example()
    assert (measure.gain, measure.capital) == (D("3.00"), D("250.00"))
    assert round(deduct(measure, days, D(0)), 3) == D("0.360")


def test_usipc_example_1_pre_liquidation_is_3_less_0_647_over_8_333() -> None:
    """Taxes 1.75 x 20% + 0.75 x 39.6% = 0.647; (3 - 0.647) / (10 - 1.667) = 28.2% (A.1.a)."""
    measure, days = _example()
    with localcontext(RETURN_CONTEXT):
        taxes = D("1.75") * D("0.20") + D("0.75") * D("0.396")
    assert taxes == D("0.647")
    after = deduct(measure, days, taxes)
    assert round(after, 3) == D("0.282")
    with localcontext(RETURN_CONTEXT):
        assert after == (D("3.00") - taxes) * 30 / 250


def test_a_realized_loss_is_credited_in_full_raising_the_after_tax_return() -> None:
    """A.1.h: a negative tax, the loss's value at the rate, adds to the return."""
    measure, days = _example()
    assert deduct(measure, days, D("-0.50")) > deduct(measure, days, D(0))


def test_the_dollar_weighted_rate_on_ordinary_income() -> None:
    """A.4.f: interest and non-qualified dividends only, weighted by amount."""

    def event(kind: TaxKind, amount: str, rate: str) -> TaxEvent:
        with localcontext(RETURN_CONTEXT):
            tax = D(amount) * D(rate)
        return TaxEvent(date(2025, 6, 1), 1, kind, D(amount), D(rate), tax, "test")

    events = [
        event(TaxKind.CASH_INTEREST, "100", "0.40"),
        event(TaxKind.ORDINARY_DIVIDEND, "300", "0.40"),
        event(TaxKind.QUALIFIED_DIVIDEND, "1000", "0.20"),
    ]
    assert ordinary_income_rate(events) == D("0.4")
    assert ordinary_income_rate(events[2:]) is None
