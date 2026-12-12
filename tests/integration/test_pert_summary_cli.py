"""`pert summary` on the sample, through the real CLI. ADR 0052.

The summary computes nothing: each section must equal what its own command
gives on the same date. So the main test runs each command separately and
compares, section by section.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from tests.integration.conftest import ROOT, CliRunner
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

SAMPLE = ROOT / "examples" / "sample.port"
GOLDEN = ROOT / "tests" / "golden" / "summary"
AS_OF = "2025-12-31"


@pytest.fixture
def sample(tmp_path: Path) -> str:
    copy = tmp_path / "sample.port"
    shutil.copyfile(SAMPLE, copy)
    return str(copy)


def _summary(run_pert: CliRunner, sample: str, *args: str) -> dict[str, Any]:
    payload = run_pert("--port", sample, "--as-of", AS_OF, "summary", *args).json()
    assert payload["$schema"] == "summary-1.3.json"
    errors = sorted(_validator("summary-1.3.json").iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    assert payload["disclaimer"]
    data: dict[str, Any] = payload["data"]
    return data


def test_every_section_is_what_its_own_command_gives(
    run_pert: CliRunner, run_pt: CliRunner, sample: str
) -> None:
    """ADR 0052 §1: a view, not a second computation."""
    page = _summary(run_pert, sample)
    periods = run_pert("--port", sample, "--as-of", AS_OF, "periods").data
    risk = run_pert("--port", sample, "--as-of", AS_OF, "risk").data
    mwr = run_pert("--port", sample, "--as-of", AS_OF, "mwr").data
    drift = run_pt("--port", sample, "--as-of", AS_OF, "allocation", "drift").data

    assert page["returns"]["summary"] == periods["summary"]
    assert page["returns"]["fiscal_years"] == periods["fiscal_years"]
    assert page["risk"]["rows"] == risk["rows"]
    assert page["risk"]["since_inception"] == risk["since_inception"]
    assert page["allocation"]["classes"] == drift["rows"]
    assert page["allocation"]["total_market_value"] == drift["total_market_value"]
    net = next(entry for entry in mwr["returns"] if entry["basis"] == "net_of_fees")
    assert page["money_weighted"]["mwr"] == net["mwr"]
    assert (page["money_weighted"]["from"], page["money_weighted"]["to"]) == (
        mwr["period"]["start"],
        mwr["period"]["end"],
    )


@pytest.mark.gips
def test_port_gips_h05_level5_share_rendered_even_at_zero(
    run_pert: CliRunner, sample: str
) -> None:
    """The sample holds nothing at level 5: 0%, shown, not a missing row."""
    page = _summary(run_pert, sample)
    assert [entry["share"] for entry in page["valuation"]] == ["0", "0"]
    table = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt="table").stdout
    section = table[table.index("Valuation: the share of value at level 5") :]
    assert section.count("0.00%") == 2


@pytest.mark.gips
def test_port_gips_h08_supplemental_section_is_apart_and_labelled(
    run_pert: CliRunner, sample: str
) -> None:
    page = _summary(run_pert, sample)
    rows = page["supplemental"]["rows"]
    assert [row["label"] for row in rows] == ["Since inception", "2025"]
    assert all(row["return"]["is_supplemental"] for row in rows)
    table = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt="table").stdout
    returns = table[: table.index("Risk figures")]
    assert "SUPPLEMENTAL" not in returns
    assert table.index("Supplemental information") > table.index("In addition:")


@pytest.mark.gips
def test_port_gips_h08_after_tax_rows_are_pert_after_taxs_and_carry_their_disclaimer(
    run_pert: CliRunner, sample: str
) -> None:
    """ADR 0053: the page's after-tax figures are `pert after-tax`'s, from the same walk."""
    page = _summary(run_pert, sample)
    own = run_pert("--port", sample, "--as-of", AS_OF, "after-tax").json()["data"]
    # The page holds after-tax-1.0 rows: `pert after-tax`'s, less the
    # mark-to-liquidation return it shows in addition (after-tax-1.2).
    for row in (*own["summary"], *own["fiscal_years"]):
        del row["mark_to_liquidation"], row["mark_to_liquidation_refusal"]
    since = next(row for row in own["summary"] if row["label"] == "Since inception")
    latest = own["fiscal_years"][-1]
    rows = page["after_tax"]["rows"]
    assert [entry["row"] for entry in rows] == [since, latest]
    assert rows[0]["shown"] == since["after_tax"]["annualized"]
    assert rows[1]["shown"] == latest["after_tax"]["cumulative"]
    assert all(entry["shown"]["is_supplemental"] for entry in rows)
    assert page["after_tax_refusal"] is None
    assert "not tax advice" in page["after_tax"]["tax_disclaimer"]
    assert page["after_tax"]["wash_sales_not_detected"]
    assert any(note.startswith("Wash sales not detected") for note in page["notes"])


@pytest.mark.gips
def test_port_gips_c01_the_mwr_stands_beside_its_twr(run_pert: CliRunner, sample: str) -> None:
    page = _summary(run_pert, sample)
    mwr = page["money_weighted"]
    assert mwr["twr"]["method"] == "twr" and mwr["mwr"]["method"] == "mwr"
    assert (mwr["mwr"]["period_start"], mwr["mwr"]["period_end"]) == (
        mwr["twr"]["period_start"],
        mwr["twr"]["period_end"],
    )


def test_each_section_names_its_basis_and_one_year_rows_are_a_years_return(
    run_pert: CliRunner, sample: str
) -> None:
    """Returns net-of-fees, risk gross-of-fees (answer 2). 2024 is a year, not 'annualized'."""
    table = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt="table").stdout
    assert "Returns, net-of-fees, through 2025-12-31" in table
    assert "Risk figures, portfolio, gross-of-fees, through 2025-12-31" in table
    returns = table[: table.index("Risk figures")].splitlines()
    [year] = [line for line in returns if line.startswith("2024 ")]
    assert "(TWR, net-of-fees)" in year and "annualized" not in year
    [since] = [line for line in returns if line.startswith("Since inception ")]
    assert "(TWR, net-of-fees, annualized)" in since


def test_each_note_is_printed_once(run_pert: CliRunner, sample: str) -> None:
    table = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt="table").stdout
    for note in (
        "Example cap-weighted five, quarterly is gross of withholding taxes.",
        "Benchmark changed on 2025-01-03",
        "Active return is the portfolio's return less the benchmark's",
    ):
        assert table.count(note) == 1, note


def test_a_section_that_cannot_be_computed_keeps_its_place(
    run_pert: CliRunner, sample: str
) -> None:
    """No allocation policy: the section says so, and the rest of the page stands."""
    with closing(sqlite3.connect(sample)) as con:
        for trigger in ("trg_allocation_target_no_delete", "trg_allocation_policy_no_delete"):
            con.execute(f"DROP TRIGGER {trigger}")
        con.execute("DELETE FROM allocation_target")
        con.execute("DELETE FROM allocation_policy")
        con.commit()
    page = _summary(run_pert, sample)
    assert page["allocation"] is None
    assert page["allocation_refusal"]["code"] == "PT-E-ALLOCATION-NO-POLICY"
    assert page["risk"] is not None
    table = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt="table").stdout
    assert "Allocation: not shown" in table
    assert "PT-E-ALLOCATION-NO-POLICY" in table


def test_an_after_tax_row_that_cannot_be_taxed_is_marked_not_dropped(
    run_pert: CliRunner, sample: str
) -> None:
    """The Treasury's tax character removed: no figure, its reason, the rest standing."""
    with closing(sqlite3.connect(sample)) as con:
        con.execute("DROP TRIGGER trg_instrument_tax_character_no_delete")
        con.execute("DELETE FROM instrument_tax_character")
        con.commit()
    page = _summary(run_pert, sample)
    (entry, _) = page["after_tax"]["rows"]
    assert entry["shown"] is None
    assert entry["row"]["refusal"]["code"] == "PT-E-AFTER-TAX-INTEREST-UNDECLARED"
    assert [row["label"] for row in page["supplemental"]["rows"]] == ["Since inception", "2025"]
    table = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt="table").stdout
    assert "Since inception [1]" in table
    assert "[1] After tax, Since inception:" in table


def test_without_returns_there_is_no_page(run_pert: CliRunner, sample: str) -> None:
    refused = run_pert("--port", sample, "--as-of", "2020-12-31", "summary", expect=None)
    assert refused.returncode != 0
    assert refused.json()["error"]["code"]


def test_an_account_and_csv_are_refused(run_pert: CliRunner, sample: str) -> None:
    account = run_pert(
        "--port", sample, "--as-of", AS_OF, "summary", "--account", "Rollover IRA", expect=2
    )
    assert "the summary is the portfolio's" in account.json()["error"]["message"]
    csv = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt="csv", expect=2)
    assert "several tables" in csv.stderr + csv.stdout


@pytest.mark.parametrize(("fmt", "name"), [
    ("json", "sample.json"),
    ("table", "sample.txt"),
    ("markdown", "sample.md"),
])  # fmt: skip
def test_the_sample_page_matches_its_golden_file(
    run_pert: CliRunner, sample: str, fmt: str, name: str
) -> None:
    out = run_pert("--port", sample, "--as-of", AS_OF, "summary", fmt=fmt).stdout
    if fmt == "json":
        envelope = json.loads(out)
        for clock in ("generated_at", "portable_version"):
            envelope.pop(clock)
        out = json.dumps(envelope, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    path = GOLDEN / name
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding="utf-8", newline="\n")
    assert out == path.read_text(encoding="utf-8"), (
        f"{name} no longer matches. If the change is meant, regenerate with "
        "PORTABLE_REGENERATE_GOLDEN=1 and review the diff."
    )
