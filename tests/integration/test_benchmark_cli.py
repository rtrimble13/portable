"""`pt benchmark`, and the benchmark beside `pert`'s returns, through the real CLI.

ADR 0030: Cash (0%) until a benchmark is assigned. ADR 0050, phase 3: an
index copied from a `.bmk`, assigned, and set beside every return.
"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from portable_core.services.returns import RETURN_CONTEXT
from tests.integration.conftest import ROOT, CliRunner

pytestmark = pytest.mark.integration


@pytest.mark.gips
def test_port_gips_g02_a_new_portfolio_is_benchmarked_against_cash_at_zero(
    run_pt: CliRunner, portfolio: Path
) -> None:
    """The default, named and explained, in the envelope an agent reads."""
    shown = run_pt("--port", str(portfolio), "benchmark", "show")

    assert shown.data["in_effect"] == "Cash (0%)"
    assert shown.data["is_default"] is True
    assert "zero in every period" in shown.data["description"]
    assert any("No benchmark has been assigned" in d for d in shown.data["disclosures"])
    assert shown.data["rows"] == [
        {
            "effective_from": None,
            "benchmark": "Cash (0%)",
            "return_type": "total_return",
            "default": True,
            "change_type": None,
        }
    ]


# ── ADR 0050, phase 3: an index imported, assigned and measured beside ───────

SAMPLE_PORT = ROOT / "examples" / "sample.port"
SAMPLE_BMK = ROOT / "examples" / "sample.bmk"
INDEX = "Example cap-weighted five, quarterly"


def _tr(on: str) -> Decimal:
    with closing(sqlite3.connect(SAMPLE_BMK)) as con:
        (level,) = con.execute(
            "SELECT total_return_level FROM level WHERE level_date = ?", (on,)
        ).fetchone()
    return Decimal(level)


@pytest.fixture
def benchmarked(tmp_path: Path, run_pt: CliRunner) -> str:
    """The sample portfolio, the sample index imported and assigned from 2025-01-03."""
    port = tmp_path / "sample.port"
    shutil.copyfile(SAMPLE_PORT, port)
    run_pt("--port", str(port), "benchmark", "import", str(SAMPLE_BMK), "--yes").ok()
    run_pt(
        "--port", str(port), "benchmark", "assign", INDEX,
        "--effective-from", "2025-01-03", "--change-type", "prospective",
        "--reason", "The equity sleeve's index", "--yes",
    ).ok()  # fmt: skip
    return str(port)


def test_an_import_reads_the_index_and_never_writes_it(
    tmp_path: Path, run_pt: CliRunner
) -> None:
    port = tmp_path / "sample.port"
    shutil.copyfile(SAMPLE_PORT, port)
    before = SAMPLE_BMK.read_bytes()

    dry = run_pt("--port", str(port), "--dry-run", "benchmark", "import", str(SAMPLE_BMK)).ok()
    assert dry.data["added"] == 122
    assert run_pt("--port", str(port), "benchmark", "show").data["rows"][0]["default"]

    done = run_pt("--port", str(port), "benchmark", "import", str(SAMPLE_BMK), "--yes").ok()
    assert (done.data["created"], done.data["added"]) == (True, 122)
    assert done.data["source"].startswith("bmk:")
    again = run_pt("--port", str(port), "benchmark", "import", str(SAMPLE_BMK), "--yes").ok()
    assert (again.data["created"], again.data["added"], again.data["unchanged"]) == (
        False,
        0,
        122,
    )
    assert SAMPLE_BMK.read_bytes() == before


def test_an_assignment_is_refused_before_the_index_has_a_level(
    tmp_path: Path, run_pt: CliRunner
) -> None:
    port = tmp_path / "sample.port"
    shutil.copyfile(SAMPLE_PORT, port)
    run_pt("--port", str(port), "benchmark", "import", str(SAMPLE_BMK), "--yes").ok()

    refused = run_pt(
        "--port", str(port), "benchmark", "assign", INDEX, "--effective-from", "2025-01-02",
        "--change-type", "prospective", "--reason", "x", "--yes", expect=4,
    )  # fmt: skip
    assert refused.json()["error"]["code"] == "PT-E-BENCHMARK-ASSIGNMENT"


@pytest.mark.gips
def test_no_benchmark_requires_reason(benchmarked: str, run_pert: CliRunner) -> None:
    """PORT-GIPS-G02: a return beside a benchmark, or beside the reason it has none."""
    account = run_pert(
        "--port", benchmarked, "--as-of", "2025-06-30", "twr", "--from", "2025-02-01",
        "--account", "Rollover IRA",
    ).data  # fmt: skip
    assert account["benchmark"]["return"] is None
    assert account["benchmark"]["refusal"]["code"] == "PT-E-BENCHMARK-PORTFOLIO-ONLY"
    assert all(entry["active"] is None for entry in account["active_returns"])

    past = run_pert(
        "--port", benchmarked, "--as-of", "2025-07-31", "twr", "--from", "2025-07-01"
    )
    benchmark = past.data["benchmark"]
    assert benchmark["return"] is None
    assert benchmark["refusal"]["code"] == "PT-E-BENCHMARK-LEVEL-MISSING"


def test_pert_twr_sets_the_index_beside_the_return_by_hand(
    benchmarked: str, run_pert: CliRunner
) -> None:
    """Cash (0%) on 2025-01-02, the index from its close to 2025-06-30's."""
    from tests.unit.test_json_schemas import _validator

    payload = run_pert(
        "--port", benchmarked, "--as-of", "2025-06-30", "twr", "--from", "2025-01-02"
    ).json()  # fmt: skip
    assert payload["$schema"] == "twr-3.0.json"
    errors = sorted(_validator("twr-3.0.json").iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]

    data = payload["data"]
    cash, index = data["benchmark"]["segments"]
    assert (cash["benchmark"], cash["from"], cash["to"]) == (
        "Cash (0%)",
        "2025-01-02",
        "2025-01-02",
    )
    assert (index["start_level"]["date"], index["end_level"]["date"]) == (
        "2025-01-02",
        "2025-06-30",
    )
    with localcontext(RETURN_CONTEXT):
        by_hand = _tr("2025-06-30") / _tr("2025-01-02") - 1
        measured = Decimal(data["benchmark"]["return"]["value"])
        assert abs(measured - by_hand) < Decimal("1e-30")
        for entry, active in zip(data["returns"], data["active_returns"], strict=True):
            assert active["basis"] == entry["basis"]
            assert Decimal(active["active"]["value"]) == Decimal(entry["value"]) - measured
            assert active["active"]["is_supplemental"] == entry["is_supplemental"]
    assert data["benchmark"]["return"]["method"] == "index"
    assert data["benchmark"]["label"] == f"Cash (0%) then {INDEX}"
    disclosed = data["benchmark"]["disclosures"]
    assert f"{INDEX} is gross of withholding taxes." in disclosed
    assert any(note.startswith("Benchmark changed on 2025-01-03") for note in disclosed)


def test_pert_periods_sets_the_index_beside_every_row(
    benchmarked: str, run_pert: CliRunner
) -> None:
    from tests.unit.test_json_schemas import _validator

    payload = run_pert("--port", benchmarked, "--as-of", "2025-06-30", "periods").json()
    assert payload["$schema"] == "periods-2.0.json"
    errors = sorted(_validator("periods-2.0.json").iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]

    rows = {row["label"]: row for row in payload["data"]["summary"]}
    ytd = rows["Year to date"]["benchmark"]
    with localcontext(RETURN_CONTEXT):
        by_hand = _tr("2025-06-30") / _tr("2025-01-02") - 1
        assert abs(Decimal(ytd["return"]["value"]) - by_hand) < Decimal("1e-30")
    # Under a year: neither the benchmark nor the active return is annualized.
    assert ytd["annualized"] is None
    assert ytd["not_annualized"]["code"] == "PT-E-GIPS-ANNUALIZE-SUB-YEAR"
    # Three years: both annualized, and the active rate is their difference.
    three = rows["3 years"]
    annual = Decimal(three["benchmark"]["annualized"]["value"])
    for entry in three["returns"]:
        with localcontext(RETURN_CONTEXT):
            assert Decimal(entry["active_annualized"]["value"]) == (
                Decimal(entry["annualized"]["value"]) - annual
            )
    # Before the assignment, every fiscal year is set beside Cash (0%).
    assert all(
        row["benchmark"]["label"] == "Cash (0%)"
        and Decimal(row["benchmark"]["return"]["value"]) == 0
        for row in payload["data"]["fiscal_years"]
    )
