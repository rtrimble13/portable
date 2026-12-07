"""`pert after-tax` on the sample, through the real CLI. ADR 0053, phase 1.

The sample's taxable account holds a Treasury, declared exempt from state tax,
and pays qualified dividends; its two IRAs are sheltered. Each figure is set
against a reference computed another way: the realized-gain tax against
`pt tax`, which estimates the same liability from the same dispositions, and
the Treasury's interest against its coupon.
"""

from __future__ import annotations

import shutil
import sqlite3
import statistics
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from portable_core.domain.dates import month_end
from portable_core.persistence.connection import open_portfolio
from portable_core.persistence.repositories import Repositories
from portable_core.services.after_tax import after_tax, taxes
from portable_core.services.returns import RETURN_CONTEXT, time_weighted_return
from tests.integration.conftest import ROOT, CliRunner
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

SAMPLE = ROOT / "examples" / "sample.port"
FACE = Decimal(50000)
COUPON = Decimal("0.0425")
TREASURY = "T-4.25-2030"


@pytest.fixture
def sample(tmp_path: Path) -> str:
    copy = tmp_path / "sample.port"
    shutil.copyfile(SAMPLE, copy)
    return str(copy)


def _after_tax(run_pert: CliRunner, sample: str, *args: str) -> dict[str, Any]:
    payload = run_pert("--port", sample, "--as-of", "2025-12-31", "after-tax", *args).json()
    assert payload["$schema"] == "after-tax-1.2.json"
    errors = sorted(_validator("after-tax-1.2.json").iter_errors(payload), key=str)
    assert not errors, [f"{list(e.absolute_path)}: {e.message}" for e in errors[:5]]
    assert payload["disclaimer"]
    data: dict[str, Any] = payload["data"]
    return data


def _year(data: dict[str, Any], label: str) -> dict[str, Any]:
    (row,) = (row for row in data["fiscal_years"] if row["label"] == label)
    found: dict[str, Any] = row
    return found


@pytest.mark.gips
def test_after_tax_returns_are_supplemental(run_pert: CliRunner, sample: str) -> None:
    """PORT-GIPS-H08: after-tax performance is outside GIPS, and every figure says so."""
    data = _after_tax(run_pert, sample)
    shown = [row for row in data["summary"] + data["fiscal_years"] if row["after_tax"]]
    assert shown
    for row in shown:
        assert row["after_tax"]["cumulative"]["is_supplemental"] is True
        assert row["before_tax_cumulative"]["is_supplemental"] is False
    assert any("outside the GIPS standards" in note for note in data["notes"])
    assert any(
        "subject to the limitations of the specific calculation methodology applied" in note
        for note in data["notes"]
    )


def test_mark_to_liquidation_is_shown_in_addition_and_labelled(
    run_pert: CliRunner, sample: str
) -> None:
    """ADR 0053 §3 and §8: beside the pre-liquidation return, never instead of it (B.3.a)."""
    data = _after_tax(run_pert, sample)
    assert data["method"] == "pre_liquidation"
    assert data["mark_to_liquidation"]["valuation"] == "month_end"
    for row in data["summary"] + data["fiscal_years"]:
        if row["after_tax"] is None:
            assert row["mark_to_liquidation"] is None
            assert row["mark_to_liquidation_refusal"] == row["refusal"]
            continue
        marked = row["mark_to_liquidation"]["cumulative"]
        assert marked["basis"] == "after_tax_mark_to_liquidation"
        assert marked["is_supplemental"] is True
        assert marked["period_start"] == row["after_tax"]["cumulative"]["period_start"]
    assert any(note.startswith("After-tax, mark-to-liquidation") for note in data["notes"])
    table = run_pert("--port", sample, "--as-of", "2025-12-31", "after-tax", fmt="table").stdout
    assert "mark-to-liquidation" in table
    assert table.index("pre-liquidation") < table.index("mark-to-liquidation")


def test_after_tax_output_states_wash_sale_limitation(run_pert: CliRunner, sample: str) -> None:
    """ADR 0037: every tax report states what wash-sale detection does not cover."""
    data = _after_tax(run_pert, sample)
    assert data["wash_sales_not_detected"]
    assert "not tax advice" in data["tax_disclaimer"]
    assert "1099-B" in data["tax_disclaimer"]


def test_sheltered_accounts_are_named_and_untaxed(run_pert: CliRunner, sample: str) -> None:
    data = _after_tax(run_pert, sample)
    assert data["sheltered_accounts"] == ["Rollover IRA", "Roth IRA"]
    roth = _after_tax(run_pert, sample, "--account", "Roth IRA")
    since = roth["summary"][-1]
    assert Decimal(since["realized_taxes"]) == 0
    assert since["after_tax"]["cumulative"]["value"] == since["before_tax_cumulative"]["value"]


def test_the_gain_tax_each_year_is_pt_taxs_estimate(
    run_pt: CliRunner, run_pert: CliRunner, sample: str
) -> None:
    """The same dispositions at the same rates, a net loss credited in full (A.1.h)."""
    data = _after_tax(run_pert, sample)
    for year in ("2021", "2022", "2023", "2024", "2025"):
        expected = Decimal(
            run_pt("--port", sample, "tax", "--year", year).data["total_estimated_tax"]
        )
        by_kind = _year(data, year)["taxes_by_kind"]
        assert Decimal(by_kind.get("realized_gain", "0")) == expected, year
    assert Decimal(_year(data, "2022")["taxes_by_kind"]["realized_gain"]) < 0


def test_the_treasurys_interest_is_its_coupon_taxed_federally_only(
    run_pert: CliRunner, sample: str
) -> None:
    """Interest accrues day by day (A.1.c), exempt from state tax as declared.

    The schedule's short-term federal rate plus the NIIT: 32% + 3.8% in 2022,
    37% + 3.8% from 2023. A coupon period straddles each year end, so 2023 and
    2024 split two years' interest by days, and together hold exactly two.
    """
    data = _after_tax(run_pert, sample)

    def interest(year: str) -> Decimal:
        return Decimal(_year(data, year)["taxes_by_kind"]["instrument_interest"])

    a_year = FACE * COUPON
    assert abs(interest("2022") - a_year * Decimal("0.358")) < Decimal("1e-20")
    assert abs(interest("2025") - a_year * Decimal("0.408")) < Decimal("1e-20")
    assert abs(interest("2023") + interest("2024") - 2 * a_year * Decimal("0.408")) < Decimal(
        "1e-20"
    )


def test_the_years_taxes_add_up_to_since_inception(run_pert: CliRunner, sample: str) -> None:
    data = _after_tax(run_pert, sample)
    since = data["summary"][-1]
    assert since["label"] == "Since inception"
    assert since["start"] == data["fiscal_years"][0]["start"]
    with localcontext() as exact:
        exact.prec = 60
        total = sum(
            (Decimal(row["realized_taxes"]) for row in data["fiscal_years"]), Decimal(0)
        )
    # Interest accrues unrounded, so each total is summed at the money context's
    # precision; the years and the whole agree to well inside a millionth of a cent.
    assert abs(total - Decimal(since["realized_taxes"])) < Decimal("1e-20")


def test_after_tax_is_below_before_tax_when_taxes_were_paid(
    run_pert: CliRunner, sample: str
) -> None:
    data = _after_tax(run_pert, sample)
    row = _year(data, "2025")
    assert Decimal(row["realized_taxes"]) > 0
    assert Decimal(row["after_tax"]["cumulative"]["value"]) < Decimal(
        row["before_tax_cumulative"]["value"]
    )


def test_interest_of_undeclared_character_refuses_until_declared(
    run_pt: CliRunner, run_pert: CliRunner, sample: str
) -> None:
    """ADR 0053 §4: a rate schedule cannot say a Treasury is state-exempt, so nothing guesses.

    The declaration is removed from a scratch copy by dropping its guard: the
    ledger of declarations cannot otherwise lose one, by design.
    """
    with closing(sqlite3.connect(sample)) as con:
        con.execute("DROP TRIGGER trg_instrument_tax_character_no_delete")
        con.execute("DELETE FROM instrument_tax_character")
        con.commit()

    data = _after_tax(run_pert, sample)
    since = data["summary"][-1]
    assert since["after_tax"] is None
    assert since["refusal"]["code"] == "PT-E-AFTER-TAX-INTEREST-UNDECLARED"
    assert "pt instrument tax-character set" in since["refusal"]["remedy"]
    assert since["before_tax_cumulative"] is not None
    # Mark-to-liquidation deducts the same realized taxes: refused with them.
    assert since["mark_to_liquidation"] is None
    assert since["mark_to_liquidation_refusal"]["code"] == since["refusal"]["code"]

    run_pt(
        "--port",
        sample,
        "instrument",
        "tax-character",
        "set",
        TREASURY,
        "--federal-exempt",
        "0",
        "--state-exempt",
        "1",
        "--effective-from",
        "2021-01-04",
        "--reference",
        "US Treasury",
        "--yes",
    ).ok()
    shown = run_pt("--port", sample, "instrument", "tax-character", "show", TREASURY).data
    assert [(r["federal_exempt"], r["state_exempt"]) for r in shown["rows"]] == [("0", "1")]
    restored = _after_tax(run_pert, sample)["summary"][-1]
    assert restored["refusal"] is None
    assert (
        restored["realized_taxes"]
        == _after_tax(run_pert, str(SAMPLE))["summary"][-1]["realized_taxes"]
    )


# ── the three-year standard deviation (USIPC A.4.h, ADR 0053 phase 3) ────────


def _year_figures(data: dict[str, Any], label: str) -> dict[str, Any]:
    (found,) = (y for y in data["years"] if y["label"] == label)
    figures: dict[str, Any] = found["deviation"]
    return figures


def test_the_after_tax_deviation_by_hand_from_each_months_own_return(
    run_pert: CliRunner, sample: str
) -> None:
    """2025: each calendar month's TWR measured on its own, its taxes deducted, then stdev.

    Not the report's walk: `time_weighted_return` over each month, through the
    same tax events, so the reference reaches each figure another way.
    """
    figures = _year_figures(_after_tax(run_pert, sample), "2025")
    con = open_portfolio(sample)
    try:
        repos = Repositories(con)
        found = taxes(repos, accounts=repos.accounts.all(), through=date(2025, 12, 31))
        values = []
        first = date(2023, 1, 1)
        while first <= date(2025, 12, 1):
            last = month_end(first)
            result = time_weighted_return(repos, start=first, end=last, staleness_days=5)
            values.append(after_tax(result, found).value)
            first = last + timedelta(days=1)
    finally:
        con.close()
    assert len(values) == 36
    with localcontext(RETURN_CONTEXT):
        reference = statistics.stdev(values) * Decimal(12).sqrt()
    assert figures["months"] == 36
    assert abs(Decimal(figures["after_tax"]) - reference) < Decimal("1e-28")
    assert Decimal(figures["after_tax"]) != Decimal(figures["before_tax"])


def test_the_before_tax_and_benchmark_deviations_are_pert_risks_at_net_of_fees(
    run_pert: CliRunner, sample: str
) -> None:
    """The same 36 months and the same function: `pert risk --basis net_of_fees`'s figures."""
    data = _after_tax(run_pert, sample)
    risk = run_pert(
        "--port", sample, "--as-of", "2025-12-31", "risk", "--basis", "net_of_fees"
    ).json()["data"]  # fmt: skip
    for label in ("2024", "2025"):
        row = next(r for r in risk["rows"] if r["label"] == label)
        figures = _year_figures(data, label)
        assert figures["before_tax"] == row["portfolio"]["deviation"]
        assert figures["benchmark"] == row["benchmark"]["deviation"]
    assert data["deviation"]["basis"] == "net_of_fees"
    assert any("Cash (0%)" in note for note in data["benchmark_disclosures"])


def test_under_36_months_every_deviation_is_refused_with_its_count(
    run_pert: CliRunner, sample: str
) -> None:
    data = _after_tax(run_pert, sample)
    for label, counted in (("2021", 11), ("2022", 23), ("2023", 35)):
        figures = _year_figures(data, label)
        assert (figures["after_tax"], figures["before_tax"]) == (None, None)
        assert figures["after_tax_refusal"]["code"] == "PT-E-RISK-TOO-FEW-MONTHS"
        assert figures["months"] == counted


def test_a_month_with_no_after_tax_return_ends_the_after_tax_run(
    run_pert: CliRunner, sample: str
) -> None:
    """Undeclared Treasury interest refuses its months after tax; before tax still stands."""
    with closing(sqlite3.connect(sample)) as con:
        con.execute("DROP TRIGGER trg_instrument_tax_character_no_delete")
        con.execute("DELETE FROM instrument_tax_character")
        con.commit()
    figures = _year_figures(_after_tax(run_pert, sample), "2025")
    assert figures["after_tax"] is None
    refusal = figures["after_tax_refusal"]
    assert refusal["code"] == "PT-E-RISK-TOO-FEW-MONTHS"
    assert refusal["context"]["cause"] == "PT-E-AFTER-TAX-INTEREST-UNDECLARED"
    assert figures["months"] == 0
    assert figures["before_tax"] is not None
