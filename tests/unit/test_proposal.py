"""`po propose`'s arithmetic, without a file. Issues #15 and #16, ADR 0061 §6.

The cap on buys and the check against the replay, each on figures worked by
hand. The proposal through a real ledger is
`tests/integration/test_po_propose.py`.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal as D

import pytest

from portable_core.domain.book import CASH
from portable_core.domain.enums import AccountType, InstrumentType, TransactionType
from portable_core.domain.models import Account, Instrument, Price
from portable_core.errors import ReconciliationBreakError, ValidationError
from portable_core.errors.kinds import E_PROPOSAL_DISAGREES
from portable_core.services import proposal
from portable_core.services.proposal import (
    AccountProposal,
    Estimate,
    Request,
    Trade,
    WashNotice,
    WeightLine,
)

ON = date(2025, 12, 1)
ACCOUNT = Account(
    account_id=1, name="A", account_type=AccountType.TAXABLE, opened_date=date(2024, 1, 2)
)
ABC = Instrument(instrument_id=1, symbol="ABC", instrument_type=InstrumentType.EQUITY)
XYZ = Instrument(instrument_id=2, symbol="XYZ", instrument_type=InstrumentType.EQUITY)


def _price(instrument: Instrument, price: str) -> Price:
    return Price(
        instrument_id=instrument.instrument_id,
        price_date=ON,
        price=D(price),
        source="manual",
        as_of=datetime(2025, 12, 1, tzinfo=UTC),
    )


def _buy(instrument: Instrument, quantity: str, price: str) -> Trade:
    return Trade(
        account="A",
        side=TransactionType.BUY,
        symbol=instrument.symbol,
        quantity=D(quantity),
        price=D(price),
        price_date=ON,
        gross_amount=(D(quantity) * D(price)).quantize(D("0.01")),
    )


def _plan(cash: str, *buys: tuple[Instrument, str, str]) -> proposal.Plan:
    plan = proposal.Plan(
        account=ACCOUNT,
        lines=[],
        market_value=D(cash),
        held_value=D(0),
        investable=D(cash),
        cash_before=D(cash),
        held=(),
        quantities={},
        instruments={ABC.instrument_id: ABC, XYZ.instrument_id: XYZ},
        prices={ABC.instrument_id: _price(ABC, "50"), XYZ.instrument_id: _price(XYZ, "80")},
        targets={},
    )
    plan.buys = [_buy(i, q, p) for i, q, p in buys]
    return plan


# ── the cap ──────────────────────────────────────────────────────────────────


def test_buys_within_the_cash_are_left_alone() -> None:
    plan = _plan("1000.00", (ABC, "10", "50"), (XYZ, "6", "80"))
    proposal.cap(plan, D(1))
    assert not plan.capped
    assert [b.quantity for b in plan.buys] == [D(10), D(6)]


def test_buys_past_the_cash_are_scaled_to_it_in_whole_shares() -> None:
    """980.00 of buys on 490.00: half of each, floored, is 5 ABC and 3 XYZ for 490.00."""
    plan = _plan("490.00", (ABC, "10", "50"), (XYZ, "6", "80"))
    proposal.cap(plan, D(1))
    assert plan.capped
    assert [(b.symbol, b.quantity, b.gross_amount) for b in plan.buys] == [
        ("ABC", D(5), D("250.00")),
        ("XYZ", D(3), D("240.00")),
    ]


def test_a_scaled_buy_rounded_up_to_the_cent_gives_a_share_back() -> None:
    """3 at 33.335 costs 100.01 to the cent: over 100.00, so the buy is 2."""
    plan = _plan("100.00", (ABC, "4", "33.335"))
    plan.cash_before = D("100.00")
    proposal.cap(plan, D(1))
    assert [(b.quantity, b.gross_amount) for b in plan.buys] == [(D(2), D("66.67"))]


def test_no_cash_buys_nothing() -> None:
    plan = _plan("-5.00", (ABC, "1", "50"))
    proposal.cap(plan, D(1))
    assert plan.capped
    assert plan.buys == []


def test_fractional_quantities_are_trimmed() -> None:
    assert str(proposal._floor(D("198.0000004"), D("0.000001"))) == "198"
    assert str(proposal._floor(D("1.2500004"), D("0.000001"))) == "1.25"
    assert str(proposal._ceiling(D("95.3125"), D(1))) == "96"


# ── the check ────────────────────────────────────────────────────────────────


def _account(cash: str, replayed_cash: str, *weights: WeightLine) -> AccountProposal:
    return AccountProposal(
        account=ACCOUNT,
        relief_method=None,
        market_value=D("1000.00"),
        held_value=D(0),
        investable=D("1000.00"),
        cash_before=D("1000.00"),
        estimated=Estimate(D(cash), {w.asset: w.estimated for w in weights}),
        cash_after=D(replayed_cash),
        trades=(),
        weights=weights,
        realized=(),
        capped=False,
        held=(),
    )


def test_a_proposal_whose_replay_agrees_passes() -> None:
    w = WeightLine("ABC", D("0.5"), D("0.49"), D("0.49"))
    proposal.check([_account("10.00", "10.00", w)], D("0.0001"))
    assert w.residual == D("-0.01")
    assert w.difference == 0
    assert str(w.difference) == "0"


def test_a_cent_of_cash_is_a_disagreement() -> None:
    with pytest.raises(ReconciliationBreakError) as refused:
        proposal.check([_account("10.00", "10.01")], D("0.0001"))
    assert refused.value.code == E_PROPOSAL_DISAGREES
    (row,) = refused.value.context["disagreements"]
    assert row == {
        "account": "A",
        "figure": "cash",
        "estimated": "10.00",
        "replayed": "10.01",
        "difference": "0.01",
    }


def test_a_weight_is_held_to_the_tolerance_and_no_further() -> None:
    at = WeightLine(CASH, D(0), D("0.0100"), D("0.0101"))
    proposal.check([_account("10.00", "10.00", at)], D("0.0001"))
    past = WeightLine(CASH, D(0), D("0.0100"), D("0.01011"))
    with pytest.raises(ReconciliationBreakError, match="weight of cash"):
        proposal.check([_account("10.00", "10.00", past)], D("0.0001"))


def test_a_request_out_of_range_is_refused() -> None:
    with pytest.raises(ValidationError, match="--cash-weight"):
        Request(cash_weight=D(1))
    with pytest.raises(ValidationError, match="--cash-weight"):
        Request(cash_weight=D("-0.01"))
    with pytest.raises(ValidationError, match="--tolerance"):
        Request(tolerance=D("-0.1"))


# ── the tax check (issue #16) ────────────────────────────────────────────────


def _taxed(replayed: str, estimated: str, model: str, lots: int) -> AccountProposal:
    return replace(
        _account("10.00", "10.00"),
        replayed_tax=D(replayed),
        estimated_tax=D(estimated),
        model_tax=D(model),
        lots_sold=lots,
    )


def test_a_tax_aware_proposal_is_held_to_its_tax() -> None:
    # The model may part from the sale path by a cent a lot; the replay may not.
    proposal.check([_taxed("300.00", "300.00", "300.02", 2)], D("0.0001"), tax_aware=True)
    with pytest.raises(ReconciliationBreakError, match=r"A tax: estimated 300\.00"):
        proposal.check([_taxed("300.01", "300.00", "300.00", 1)], D("0.0001"), tax_aware=True)
    with pytest.raises(ReconciliationBreakError, match="the model's"):
        proposal.check([_taxed("300.00", "300.00", "300.03", 2)], D("0.0001"), tax_aware=True)


def test_tax_is_not_checked_without_the_flag() -> None:
    proposal.check([_taxed("300.01", "300.00", "999.00", 1)], D("0.0001"))


def test_a_wash_sale_in_a_tax_aware_replay_is_a_disagreement() -> None:
    notice = WashNotice("A", "XYZ", "a loss of 100.00 is washed")
    proposal.check([_account("10.00", "10.00")], D("0.0001"), washes=[notice])
    with pytest.raises(ReconciliationBreakError, match="wash sale on XYZ"):
        proposal.check(
            [_account("10.00", "10.00")], D("0.0001"), tax_aware=True, washes=[notice]
        )


def test_distance_is_half_the_sum_off_target() -> None:
    # 600 of ABC and 400 of cash against 50/50: 100 too much, 100 too little.
    assert proposal.distance({"ABC": D(600), CASH: D(400)}, {"ABC": D("0.5"), CASH: D("0.5")},
                             D(1000)) == D("100.00")  # fmt: skip
    # An asset held and not in the target counts in full.
    assert proposal.distance({"XYZ": D(1000)}, {"ABC": D(1)}, D(1000)) == D("1000.00")
