"""Asset location's arithmetic: the trailing year, its kinds, and the yield. Issue #36."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from portable_core.domain.enums import InstrumentType
from portable_core.domain.models import Instrument
from portable_core.services.after_tax import TaxKind
from portable_core.services.location import (
    LEDGER,
    Distribution,
    TrailingYield,
    _dividend_parts,
    one_year_before,
)

BND = Instrument(instrument_id=1, symbol="BND", instrument_type=InstrumentType.ETF)


def test_a_trailing_year_reaches_back_to_the_same_day() -> None:
    assert one_year_before(date(2025, 12, 1)) == date(2024, 12, 1)


def test_a_trailing_year_from_a_leap_day_starts_on_28_february() -> None:
    assert one_year_before(date(2028, 2, 29)) == date(2027, 2, 28)


def test_a_partly_qualified_dividend_is_taxed_in_two_parts() -> None:
    parts = _dividend_parts(date(2025, 3, 3), D("1.00"), D("0.6"), "txn 4")
    assert [(p.kind, p.per_share) for p in parts] == [
        (TaxKind.QUALIFIED_DIVIDEND, D("0.600")),
        (TaxKind.ORDINARY_DIVIDEND, D("0.400")),
    ]


def test_a_wholly_ordinary_dividend_is_one_part() -> None:
    parts = _dividend_parts(date(2025, 3, 3), D("1.00"), D(0), "txn 4")
    assert [(p.kind, p.per_share) for p in parts] == [(TaxKind.ORDINARY_DIVIDEND, D("1.00"))]


def test_the_yield_is_each_kind_over_todays_price() -> None:
    trailing = TrailingYield(
        instrument=BND,
        after=date(2024, 12, 1),
        through=date(2025, 12, 1),
        price=D(50),
        distributions=(
            Distribution(date(2025, 3, 3), TaxKind.ORDINARY_DIVIDEND, D("0.50"), "txn 1"),
            Distribution(date(2025, 6, 2), TaxKind.ORDINARY_DIVIDEND, D("0.50"), "txn 2"),
            Distribution(date(2025, 12, 1), TaxKind.LONG_TERM_DISTRIBUTION, D("1.00"), "txn 3"),
        ),
        source=LEDGER,
        account="IRA",
    )
    assert trailing.by_kind() == {
        TaxKind.ORDINARY_DIVIDEND: D("0.02"),
        TaxKind.LONG_TERM_DISTRIBUTION: D("0.02"),
    }
    assert trailing.total == D("0.04")


def test_a_year_with_nothing_paid_yields_nothing() -> None:
    trailing = TrailingYield(
        instrument=BND,
        after=date(2024, 12, 1),
        through=date(2025, 12, 1),
        price=D(100),
        distributions=(),
        source=LEDGER,
    )
    assert trailing.by_kind() == {}
    assert trailing.total == 0
