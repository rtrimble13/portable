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

from portable_core.domain.enums import TransactionType
from portable_core.domain.models import Account, Instrument, TaxRateSchedule, Transaction
from portable_core.domain.returns import Basis, BasisMeasure
from portable_core.errors import ValidationError
from portable_core.persistence.repositories import Repositories
from portable_core.services.after_tax import (
    Taxes,
    TaxEvent,
    TaxKind,
    declare_dividend_character,
    declare_tax_character,
    deduct,
    ordinary_income_rate,
    taxes,
)
from portable_core.services.returns import RETURN_CONTEXT, dietz_parts
from portable_pert.commands.after_tax import declared_notes
from tests.conftest import append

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


# ── what is taxed, when, and at what rate (ADR 0053 §2) ──────────────────────


def _dividend(
    repos: Repositories,
    account: Account,
    instrument: Instrument,
    *,
    ex: date,
    pay: date,
    amount: str = "100.00",
    qualified: bool | None = True,
) -> int:
    return repos.transactions.append(
        Transaction(
            txn_id=0,
            account_id=account.account_id,
            trade_date=pay,
            seq=0,
            txn_type=TransactionType.DIVIDEND,
            net_cash_effect=D(amount),
            instrument_id=instrument.instrument_id,
            gross_amount=D(amount),
            ex_date=ex,
            pay_date=pay,
            is_qualified=qualified,
        )
    )


def _taxes(repos: Repositories) -> Taxes:
    return taxes(repos, accounts=repos.accounts.all(), through=date(2024, 12, 31))


def test_a_dividend_is_taxed_on_its_ex_date_at_its_characters_rate(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    """Qualified: 20% + 5% state + 3.8% NIIT = 28.8%; non-qualified: 37% + 5% + 3.8% = 45.8%."""
    _dividend(repos, taxable_account, aapl, ex=date(2024, 3, 1), pay=date(2024, 3, 10))
    _dividend(
        repos,
        taxable_account,
        aapl,
        ex=date(2024, 6, 3),
        pay=date(2024, 6, 10),
        qualified=False,
    )
    qualified, ordinary = _taxes(repos).events
    assert (qualified.on, qualified.kind, qualified.rate, qualified.tax) == (
        date(2024, 3, 1),
        TaxKind.QUALIFIED_DIVIDEND,
        D("0.288"),
        D("28.80"),
    )
    assert (ordinary.kind, ordinary.rate, ordinary.tax) == (
        TaxKind.ORDINARY_DIVIDEND,
        D("0.458"),
        D("45.80"),
    )


def test_a_dividend_of_unknown_character_refuses_only_its_own_day(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    _dividend(
        repos, taxable_account, aapl, ex=date(2024, 3, 1), pay=date(2024, 3, 10), qualified=None
    )
    found = _taxes(repos)
    (problem,) = found.problems
    assert problem.refusal.code == "PT-E-AFTER-TAX-DIVIDEND-UNDECLARED"
    assert found.refusal_between(date(2024, 2, 29), date(2024, 3, 1)) is problem.refusal
    assert found.refusal_between(date(2024, 3, 1), date(2024, 12, 31)) is None


def test_a_rate_change_taxes_each_side_at_its_own_rate(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    """A.1.f: the schedule in force on the event's day, never a later one."""
    repos.accounts.add_rate_schedule(
        TaxRateSchedule(
            rate_id=0,
            account_id=taxable_account.account_id,
            effective_from=date(2024, 7, 1),
            short_term_federal=D("0.32"),
            long_term_federal=D("0.15"),
            state=D("0.05"),
            niit=D("0.038"),
        )
    )
    _dividend(repos, taxable_account, aapl, ex=date(2024, 6, 28), pay=date(2024, 7, 5))
    _dividend(repos, taxable_account, aapl, ex=date(2024, 9, 27), pay=date(2024, 10, 4))
    assert [event.rate for event in _taxes(repos).events] == [D("0.288"), D("0.238")]


def test_no_rate_schedule_in_force_refuses_not_zero(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    _dividend(repos, taxable_account, aapl, ex=date(2023, 12, 1), pay=date(2023, 12, 8))
    (problem,) = _taxes(repos).problems
    assert problem.refusal.code == "PT-E-TAX-NO-RATE-SCHEDULE"


def test_a_sheltered_account_owes_nothing_and_is_named(
    repos: Repositories, ira_account: Account, aapl: Instrument
) -> None:
    _dividend(repos, ira_account, aapl, ex=date(2024, 3, 1), pay=date(2024, 3, 10))
    found = _taxes(repos)
    assert found.events == ()
    assert found.sheltered == ("IRA",)


def test_a_funds_declared_exemption_applies_to_its_dividends(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    """Fully federal-exempt: (1 - 1) x (37% + 3.8%) + (1 - 0) x 5% = 5% on 100.00."""
    declare_tax_character(
        repos,
        aapl.instrument_id,
        effective_from=date(2024, 1, 1),
        federal_exempt=D(1),
        state_exempt=D(0),
        source="test",
    )
    _dividend(
        repos,
        taxable_account,
        aapl,
        ex=date(2024, 3, 1),
        pay=date(2024, 3, 10),
        qualified=False,
    )
    (event,) = _taxes(repos).events
    assert (event.rate, event.tax) == (D("0.05"), D("5.00"))


def test_a_declaration_is_a_share_with_a_source_once_a_date(
    repos: Repositories, aapl: Instrument
) -> None:
    def declare(**kw: object) -> None:
        args: dict[str, object] = {
            "effective_from": date(2024, 1, 1),
            "federal_exempt": D(0),
            "state_exempt": D(1),
            "source": "US Treasury",
        }
        args.update(kw)
        declare_tax_character(repos, aapl.instrument_id, **args)  # type: ignore[arg-type]

    with pytest.raises(ValidationError, match="from 0 to 1"):
        declare(state_exempt=D("1.5"))
    with pytest.raises(ValidationError, match="needs its source"):
        declare(source=" ")
    with pytest.raises(ValidationError, match="nothing is declared"):
        declare(corrects=True)
    declare()
    with pytest.raises(ValidationError, match="already declared"):
        declare()
    declare(state_exempt=D("0.9"), corrects=True)
    (kept,) = repos.instruments.tax_characters(aapl.instrument_id)
    assert kept.state_exempt == D("0.9")
    assert len(repos.instruments.tax_characters(include_corrected=True)) == 2


# ── a declared dividend character (ADR 0055) ─────────────────────────────────


def _declare(
    repos: Repositories,
    instrument: Instrument,
    share: str,
    *,
    on: date = date(2024, 1, 1),
    source: str = "Owner: non-qualified",
) -> None:
    declare_dividend_character(
        repos,
        instrument.instrument_id,
        effective_from=on,
        qualified_share=D(share),
        source=source,
    )


def test_adr_0055_an_undeclared_row_is_taxed_by_its_instruments_declaration(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    """Share 0: 37% + 5% + 3.8% = 45.8% on 100.00, as an ordinary dividend."""
    _declare(repos, aapl, "0")
    _dividend(
        repos, taxable_account, aapl, ex=date(2024, 3, 1), pay=date(2024, 3, 10), qualified=None
    )
    found = _taxes(repos)
    (event,) = found.events
    assert (event.kind, event.rate, event.tax) == (
        TaxKind.ORDINARY_DIVIDEND,
        D("0.458"),
        D("45.80"),
    )
    assert found.problems == ()
    ((symbol, character),) = found.declared
    assert (symbol, character.qualified_share) == ("AAPL", D("0"))


def test_adr_0055_a_rows_own_character_wins_over_a_declaration(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    _declare(repos, aapl, "0")
    _dividend(repos, taxable_account, aapl, ex=date(2024, 3, 1), pay=date(2024, 3, 10))
    found = _taxes(repos)
    (event,) = found.events
    assert (event.kind, event.tax) == (TaxKind.QUALIFIED_DIVIDEND, D("28.80"))
    assert found.declared == ()


def test_adr_0055_a_declaration_covers_only_ex_dates_from_its_first_day(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    """Paid after the declaration's first day, but entitled before it: still refused."""
    _declare(repos, aapl, "0", on=date(2024, 3, 5))
    _dividend(
        repos, taxable_account, aapl, ex=date(2024, 3, 1), pay=date(2024, 3, 10), qualified=None
    )
    (problem,) = _taxes(repos).problems
    assert problem.refusal.code == "PT-E-AFTER-TAX-DIVIDEND-UNDECLARED"
    assert "dividend-character set AAPL" in (problem.refusal.remedy or "")


def test_adr_0055_a_share_taxes_each_part_at_its_own_rate_to_the_cent(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    """33.33 at 0.4 qualified: 13.33 x 28.8% = 3.84, and 20.00 x 45.8% = 9.16."""
    _declare(repos, aapl, "0.4")
    _dividend(
        repos,
        taxable_account,
        aapl,
        ex=date(2024, 3, 1),
        pay=date(2024, 3, 10),
        amount="33.33",
        qualified=None,
    )
    qualified, ordinary = _taxes(repos).events
    assert (qualified.kind, qualified.amount, qualified.tax) == (
        TaxKind.QUALIFIED_DIVIDEND,
        D("13.33"),
        D("3.84"),
    )
    assert (ordinary.kind, ordinary.amount, ordinary.tax) == (
        TaxKind.ORDINARY_DIVIDEND,
        D("20.00"),
        D("9.16"),
    )


def test_adr_0055_a_reinvested_dividend_is_covered_and_a_gain_distribution_is_not(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    """The reinvestment is taxed as declared; the long-term distribution keeps its term."""
    _declare(repos, aapl, "0")
    append(
        repos,
        taxable_account.account_id,
        TransactionType.DIVIDEND_REINVEST,
        date(2024, 3, 10),
        instrument_id=aapl.instrument_id,
        quantity=D("0.5"),
        gross_amount=D("100.00"),
        ex_date=date(2024, 3, 1),
        pay_date=date(2024, 3, 10),
    )
    append(
        repos,
        taxable_account.account_id,
        TransactionType.CAPITAL_GAIN_LT,
        date(2024, 12, 20),
        instrument_id=aapl.instrument_id,
        net_cash_effect=D("100.00"),
        gross_amount=D("100.00"),
        ex_date=date(2024, 12, 18),
        pay_date=date(2024, 12, 20),
    )
    reinvested, distribution = _taxes(repos).events
    assert (reinvested.kind, reinvested.tax) == (TaxKind.ORDINARY_DIVIDEND, D("45.80"))
    assert (distribution.kind, distribution.tax) == (TaxKind.LONG_TERM_DISTRIBUTION, D("28.80"))


def test_adr_0055_the_report_names_each_payer_taxed_by_a_declaration(
    repos: Repositories, taxable_account: Account, aapl: Instrument
) -> None:
    _declare(repos, aapl, "0", source="Owner: treated as non-qualified")
    for ex in (date(2024, 3, 1), date(2024, 6, 3)):
        _dividend(repos, taxable_account, aapl, ex=ex, pay=ex, qualified=None)
    (note,) = declared_notes(_taxes(repos))
    assert note == (
        "Dividends whose ledger row does not say whether they are qualified are taxed "
        "by their instrument's declared character (ADR 0055): none of it qualified, "
        "from 'Owner: treated as non-qualified', for AAPL."
    )


def test_adr_0055_a_dividend_character_is_a_share_with_a_source_once_a_date(
    repos: Repositories, aapl: Instrument
) -> None:
    def declare(**kw: object) -> None:
        args: dict[str, object] = {
            "effective_from": date(2024, 1, 1),
            "qualified_share": D(0),
            "source": "Owner",
        }
        args.update(kw)
        declare_dividend_character(repos, aapl.instrument_id, **args)  # type: ignore[arg-type]

    with pytest.raises(ValidationError, match="from 0 to 1"):
        declare(qualified_share=D("1.01"))
    with pytest.raises(ValidationError, match="needs its source"):
        declare(source=" ")
    with pytest.raises(ValidationError, match="nothing is declared"):
        declare(corrects=True)
    declare()
    with pytest.raises(ValidationError, match="already declared"):
        declare()
    declare(qualified_share=D("0.9"), corrects=True)
    (kept,) = repos.instruments.dividend_characters(aapl.instrument_id)
    assert kept.qualified_share == D("0.9")
    assert len(repos.instruments.dividend_characters(include_corrected=True)) == 2
