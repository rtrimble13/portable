"""`pert chart` on the sample, through the real CLI. ADR 0066.

Each chart is held to the command that owns its figures: the growth line ends
at `pert periods`' since-inception return, the deepest drawdown is `pert
risk`'s, each bar is a `pert periods` row and each cell a `pert risk` month.
The six SVGs are held to golden files: regenerate with
``PORTABLE_REGENERATE_GOLDEN=1`` and look at the diff, and at the charts.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from portable_core.services.returns import RETURN_CONTEXT
from tests.integration.conftest import ROOT, CliResult, CliRunner, _module_runner
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

SAMPLE = ROOT / "examples" / "sample.port"
GOLDEN = ROOT / "tests" / "golden" / "charts"
AS_OF = "2025-12-31"
KINDS = ("growth", "drawdown", "trailing", "calendar", "monthly", "allocation")


@pytest.fixture(scope="module")
def drawn(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, Any], Path, CliRunner]:
    """Every chart of the sample, drawn once for the module."""
    home = tmp_path_factory.mktemp("chart")
    sample = home / "sample.port"
    shutil.copyfile(SAMPLE, sample)
    run = _module_runner("portable_pert", home)
    out = home / "charts"
    payload = run(
        "--port", str(sample), "--as-of", AS_OF, "chart", "--out-dir", str(out)
    ).json()
    return payload, out, run


def _validate(payload: dict[str, Any]) -> None:
    assert payload["$schema"] == "chart-1.0.json"
    errors = sorted(_validator("chart-1.0.json").iter_errors(payload), key=str)
    assert not errors, [f"{list(e.absolute_path)}: {e.message}" for e in errors[:5]]


def _chart(payload: dict[str, Any], kind: str) -> dict[str, Any]:
    found: dict[str, Any] = next(c for c in payload["data"]["charts"] if c["kind"] == kind)
    return found


def _sample(drawn: tuple[dict[str, Any], Path, CliRunner]) -> str:
    return str(drawn[1].parent / "sample.port")


def test_every_chart_is_drawn_and_its_json_validates(
    drawn: tuple[dict[str, Any], Path, CliRunner],
) -> None:
    payload, out, _ = drawn
    _validate(payload)
    assert payload["disclaimer"]
    assert [c["kind"] for c in payload["data"]["charts"]] == list(KINDS)
    for chart in payload["data"]["charts"]:
        written = (out / f"{chart['kind']}.svg").read_bytes()
        assert chart["refusal"] is None
        assert chart["file"] == str(out / f"{chart['kind']}.svg")
        assert chart["bytes"] == len(written)
        assert chart["sha256"] == hashlib.sha256(written).hexdigest()


@pytest.mark.gips
def test_the_growth_line_ends_at_the_since_inception_return(
    drawn: tuple[dict[str, Any], Path, CliRunner],
) -> None:
    """The line is linked from pert risk's months; its end is pert periods' figure."""
    payload, _, run = drawn
    growth = _chart(payload, "growth")["data"]
    periods = run("--port", _sample(drawn), "--as-of", AS_OF, "periods").data
    since = next(r for r in periods["rows"] if r["period"].startswith("Since inception"))
    assert since["cumulative"]["basis"] == growth["basis"] == "net_of_fees"
    assert growth["first"] == since["from"] == "2021-01-04"
    assert growth["last"] == since["to"] == AS_OF
    with localcontext(RETURN_CONTEXT):
        cumulative = Decimal(growth["cumulative"])
        assert abs(cumulative - Decimal(since["cumulative"]["value"])) < Decimal("1e-28")
        assert Decimal(growth["points"][-1]["portfolio"]) == 100 * (1 + cumulative)
    assert growth["points"][0] == {
        "date": "2021-01-03",
        "portfolio": "100",
        "benchmark": "100",
        "cash_default": None,
    }


@pytest.mark.gips
def test_cash_is_marked_where_no_benchmark_was_assigned(
    drawn: tuple[dict[str, Any], Path, CliRunner],
) -> None:
    """ADR 0030: Cash (0%) before 2025-01-03, the sample index after."""
    payload, out, _ = drawn
    points = _chart(payload, "growth")["data"]["points"][1:]
    cash = {p["date"][:7] for p in points if p["cash_default"]}
    assert "2024-12" in cash and "2025-01" not in cash
    assert all(p["benchmark"] == "100" for p in points if p["date"] < "2025-01-01")
    assert "Cash (0%) †" in (out / "growth.svg").read_text(encoding="utf-8")
    calendar = {g["label"]: g for g in _chart(payload, "calendar")["data"]["groups"]}
    assert calendar["2024"]["cash_default"] and calendar["2024"]["benchmark"] == "0"


@pytest.mark.gips
def test_the_deepest_drawdown_is_pert_risks(
    drawn: tuple[dict[str, Any], Path, CliRunner],
) -> None:
    """At gross of fees by default (PORT-GIPS-F04), as pert risk's since-inception figure."""
    payload, _, run = drawn
    drawdown = _chart(payload, "drawdown")["data"]
    risk = run("--port", _sample(drawn), "--as-of", AS_OF, "risk").data
    since = risk["since_inception"]["portfolio"]
    assert drawdown["basis"] == risk["basis"] == "gross_of_fees"
    assert drawdown["deepest"] == {key: since[key] for key in drawdown["deepest"]}
    assert min(Decimal(p["drawdown"]) for p in drawdown["points"]) == Decimal(since["depth"])


@pytest.mark.gips
def test_port_gips_b07_bars_are_annualized_only_past_a_year(
    drawn: tuple[dict[str, Any], Path, CliRunner],
) -> None:
    payload, _, run = drawn
    groups = {g["label"]: g for g in _chart(payload, "trailing")["data"]["groups"]}
    periods = {
        r["period"].split(" [")[0]: r
        for r in run("--port", _sample(drawn), "--as-of", AS_OF, "periods").data["rows"]
    }
    for label in ("Month to date", "Quarter to date", "Year to date", "1 year"):
        assert not groups[label]["is_annualized"]
        assert groups[label]["portfolio"] == periods[label]["cumulative"]["value"]
    for label in ("3 years", "Since inception"):
        assert groups[label]["is_annualized"]
        assert groups[label]["portfolio"] == periods[label]["annualized"]["value"]
        assert groups[label]["benchmark"] == periods[label]["benchmark_annualized"]["value"]
    for label in ("5 years", "10 years"):
        assert groups[label]["portfolio"] is None
        assert periods[label]["cumulative"] is None
        assert groups[label]["refusal"]["code"].startswith("PT-E-")


def test_each_month_and_year_is_the_commands_own(
    drawn: tuple[dict[str, Any], Path, CliRunner],
) -> None:
    payload, _, run = drawn
    monthly = _chart(payload, "monthly")["data"]
    sample = _sample(drawn)
    risk = run("--port", sample, "--as-of", AS_OF, "risk", "--basis", "net_of_fees").data
    months = {m["from"][:7]: m for m in risk["months"]}
    years = {g["label"]: g["portfolio"] for g in _chart(payload, "calendar")["data"]["groups"]}
    assert [row["label"] for row in monthly["rows"]] == ["2021", "2022", "2023", "2024", "2025"]
    for row in monthly["rows"]:
        assert row["year_return"] == years[row["label"]]
        for cell in row["months"]:
            assert cell is not None
            assert cell["return"] == months[cell["month"]]["return"]
    assert monthly["rows"][0]["months"][0]["partial"] == ["inception"]


def test_allocation_is_pt_allocation_drifts(
    drawn: tuple[dict[str, Any], Path, CliRunner],
) -> None:
    payload, out, _ = drawn
    rows = {r["asset_class"]: r for r in _chart(payload, "allocation")["data"]["rows"]}
    assert rows["cash"]["status"] == "above"
    assert "▲ above its band" in (out / "allocation.svg").read_text(encoding="utf-8")


def test_an_account_is_drawn_without_a_benchmark(
    drawn: tuple[dict[str, Any], Path, CliRunner], tmp_path: Path
) -> None:
    """ADR 0050: the benchmark is the portfolio's. The policy is too (ADR 0048)."""
    _, _, run = drawn
    sample = _sample(drawn)
    args = ("--port", sample, "--as-of", AS_OF, "chart", "-o", str(tmp_path), "-a", "Roth IRA")
    payload = run(*args).json()
    _validate(payload)
    assert [c["kind"] for c in payload["data"]["charts"]] == list(KINDS[:-1])
    growth = _chart(payload, "growth")["data"]
    assert growth["benchmark_refusal"]["code"] == "PT-E-BENCHMARK-PORTFOLIO-ONLY"
    assert all(p["benchmark"] is None for p in growth["points"])
    assert all(g["benchmark"] is None for g in _chart(payload, "trailing")["data"]["groups"])
    assert "Benchmark" not in (tmp_path / "trailing.svg").read_text(encoding="utf-8")
    refused = run(*args, "--chart", "allocation", expect=2).json()
    assert "the allocation policy is the portfolio's" in refused["error"]["message"]


def test_a_refused_chart_writes_no_file_and_keeps_its_place(
    drawn: tuple[dict[str, Any], Path, CliRunner], tmp_path: Path
) -> None:
    """Mid-June 2025 has no valuation: every trailing period is refused; the rest draw."""
    _, _, run = drawn
    sample = _sample(drawn)
    payload = run(
        "--port", sample, "--as-of", "2025-06-15", "chart", "-o", str(tmp_path)
    ).json()
    _validate(payload)
    trailing = _chart(payload, "trailing")
    assert trailing["file"] is None and trailing["data"] is None
    assert trailing["refusal"]["code"] == "PT-E-GIPS-VALUATION-GAP"
    assert not (tmp_path / "trailing.svg").exists()
    assert (tmp_path / "growth.svg").exists()
    assert any(w.startswith("trailing not drawn") for w in payload["warnings"])
    # Asked for alone, the refusal is the command's.
    alone = run(
        "--port", sample, "--as-of", "2025-06-15", "chart", "-o", str(tmp_path / "x"),
        "--chart", "trailing", expect=4,
    )  # fmt: skip
    assert alone.json()["error"]["code"] == "PT-E-GIPS-VALUATION-GAP"
    assert not (tmp_path / "x").exists()


def test_an_unknown_chart_is_a_usage_error(
    drawn: tuple[dict[str, Any], Path, CliRunner], tmp_path: Path
) -> None:
    _, _, run = drawn
    result: CliResult = run(
        "--port", _sample(drawn), "chart", "-o", str(tmp_path), "--chart", "pie", expect=2
    )
    assert "--chart must be one of" in result.json()["error"]["message"]


@pytest.mark.parametrize("kind", KINDS)
def test_each_chart_matches_its_golden_file(
    drawn: tuple[dict[str, Any], Path, CliRunner], kind: str
) -> None:
    """Same inputs, same bytes (invariant 6)."""
    _, out, _ = drawn
    svg = (out / f"{kind}.svg").read_text(encoding="utf-8")
    path = GOLDEN / f"{kind}.svg"
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(svg, encoding="utf-8", newline="\n")
    assert svg == path.read_text(encoding="utf-8"), (
        f"{kind}.svg no longer matches. If the change is meant, regenerate with "
        "PORTABLE_REGENERATE_GOLDEN=1 and look at the charts."
    )
