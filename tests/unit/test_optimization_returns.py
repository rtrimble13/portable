"""One security's monthly total return, walked as the index engine walks it. ADR 0061 §3.

Written by hand over four sessions:

    session      PAR     KID
    2025-01-30   100      -
    2025-01-31   100      -
    2025-02-03    90     10     PAR spins off 0.5 KID per share, at the open
    2025-02-28    95     12

February's return holds the spun-off shares at their close on the ex-date:
(90 + 0.5 x 10) / 100 x 95 / 90 - 1.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from decimal import localcontext

import pytest

from portable_core.domain.index import (
    EventType,
    IndexMeta,
    SecurityEvent,
    SecurityType,
    SyntheticSecurity,
)
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.services.index_construction import IndexInputs
from portable_core.services.optimization_inputs import monthly_total_returns

pytestmark = pytest.mark.unit

DAYS = (date(2025, 1, 30), date(2025, 1, 31), date(2025, 2, 3), date(2025, 2, 28))
MONTHS = (date(2025, 1, 31), date(2025, 2, 28))
SPIN = SecurityEvent(
    event_id=1,
    security_id=1,
    event_date=date(2025, 2, 3),
    event_type=EventType.SPINOFF,
    source="test",
    received_security_id=2,
    received_ratio=D("0.5"),
)


def _inputs(**changes: object) -> IndexInputs:
    closes = {
        (1, DAYS[0]): D(100),
        (1, DAYS[1]): D(100),
        (1, DAYS[2]): D(90),
        (1, DAYS[3]): D(95),
        (2, DAYS[2]): D(10),
        (2, DAYS[3]): D(12),
    }
    base = IndexInputs(
        meta=IndexMeta("t", "t", DAYS[0], D(100), "USD", "XNYS"),
        securities={
            1: SyntheticSecurity(1, "PAR", SecurityType.EQUITY, "test"),
            2: SyntheticSecurity(2, "KID", SecurityType.EQUITY, "test"),
        },
        methodologies=(),
        reconstitutions=(),
        events=(SPIN,),
        schedules=(),
        trading_days=DAYS,
        closes=closes,
        splits=(),
        dividends=(),
        caps={},
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def test_a_spinoff_is_held_at_its_close_on_the_ex_date() -> None:
    returns = monthly_total_returns(_inputs(), 1, MONTHS)
    with localcontext() as ctx:
        ctx.prec = 40
        want = (D(90) + D("0.5") * D(10)) / D(100) * D(95) / D(90) - 1
    assert abs(returns[date(2025, 2, 28)] - want) < D("1E-25")
    # January starts before the first close: no return, not zero.
    assert date(2025, 1, 31) not in returns


def test_a_close_missing_inside_the_history_is_refused() -> None:
    gapped = dict(_inputs().closes)
    del gapped[(1, DAYS[2])]
    with pytest.raises(ValidationError) as refused:
        monthly_total_returns(_inputs(closes=gapped), 1, MONTHS)
    assert refused.value.code == E_OPT_INPUT
    assert "PAR has no close on 2025-02-03" in refused.value.message


def test_a_security_that_left_inside_the_window_is_refused() -> None:
    gone = SecurityEvent(
        event_id=2,
        security_id=1,
        event_date=date(2025, 2, 3),
        event_type=EventType.CASH_MERGER,
        source="test",
        cash_per_share=D(92),
    )
    with pytest.raises(ValidationError, match="PAR left on 2025-02-03"):
        monthly_total_returns(_inputs(events=(gone,)), 1, MONTHS)


def test_a_security_with_no_close_has_no_history() -> None:
    assert monthly_total_returns(_inputs(), 2, (date(2025, 1, 31),)) == {}
