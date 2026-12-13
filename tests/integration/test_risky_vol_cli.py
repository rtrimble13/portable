"""`risky vol` through the CLI. ADR 0067, issue #21.

The history is :mod:`tests.integration.risky_history`: three years of the
sample portfolio's five holdings, custom-weighted, so it serves as a `.bmk`
book and as the history of `examples/sample.port`'s.
"""

from __future__ import annotations

import json
import os
import shutil
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

import portable_risky.app
import portable_risky.argv
from portable_core.decimals import PORTABLE_CONTEXT
from tests.integration import risky_history
from tests.integration.conftest import ROOT, CliRunner, _module_runner
from tests.integration.test_global_flags_cli import _declared
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

SCHEMA = "risky-vol-1.0.json"
GOLDEN = ROOT / "tests" / "golden" / "risky"
AS_OF = "2025-12-31"
MONTHS = ("--months", "36")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return risky_history.build(tmp_path_factory.mktemp("risky") / "history.bmk")


@pytest.fixture
def history(built: Path, tmp_path: Path) -> str:
    copy = tmp_path / "history.bmk"
    shutil.copyfile(built, copy)
    return str(copy)


@pytest.fixture
def port(tmp_path: Path) -> str:
    copy = tmp_path / "sample.port"
    shutil.copyfile(ROOT / "examples" / "sample.port", copy)
    return str(copy)


@pytest.fixture
def run_risky(tmp_path: Path) -> CliRunner:
    return _module_runner("portable_risky", tmp_path)


@pytest.fixture
def run_po(tmp_path: Path) -> CliRunner:
    return _module_runner("portable_po", tmp_path)


def _vol(run_risky: CliRunner, *args: str) -> dict[str, Any]:
    payload = run_risky("--as-of", AS_OF, "vol", *MONTHS, *args).json()
    assert payload["$schema"] == SCHEMA
    errors = sorted(_validator(SCHEMA).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def test_the_volatility_validates_and_is_labelled_theoretical(
    run_risky: CliRunner, history: str
) -> None:
    """PORT-GIPS-J04, I11: theoretical, never a track record, and no GIPS disclaimer."""
    payload = _vol(run_risky, "--bmk", history)
    data = payload["data"]
    assert payload["disclaimer"] is None
    assert data["theoretical"]["is_supplemental"] is True
    assert "PORT-GIPS-F01" in data["theoretical"]["statement"]
    assert data["footnotes"][0] == data["theoretical"]["statement"]
    assert "theoretical" in data["title"]
    assert (data["frequency"], data["annualized_by"]) == ("monthly", "sqrt(12)")
    assert data["sample"] == {"observations": 36, "minimum": 24}
    assert data["covariance"]["is_default"] is True
    assert data["covariance"]["parameters"]["arithmetic"] == "decimal"


def test_the_contributions_sum_to_the_book_row(run_risky: CliRunner, history: str) -> None:
    data = _vol(run_risky, "--bmk", history)["data"]
    rows = {row["asset"]: row for row in data["rows"]}
    book = rows.pop("book")
    with localcontext(PORTABLE_CONTEXT):
        total = sum((Decimal(r["contribution"]) for r in rows.values()), Decimal(0))
        assert abs(total - Decimal(book["volatility"])) <= Decimal("1E-30")
        assert Decimal(book["weight"]) == 1
        monthly = Decimal(data["volatility"]["monthly"])
        annual = Decimal(data["volatility"]["annualized"])
        assert abs(monthly * Decimal(12).sqrt() - annual) <= Decimal("1E-30")
    assert book["volatility"] == data["volatility"]["annualized"]


def test_po_and_risky_measure_the_same_book_the_same(
    run_risky: CliRunner, run_po: CliRunner, history: str
) -> None:
    """#21: one covariance for both CLIs, so the same book has the same volatility."""
    risky = _vol(run_risky, "--bmk", history)["data"]
    po = run_po(
        "--bmk", history, "--as-of", AS_OF, "optimize", "--objective", "minimum_variance",
        *MONTHS,
    ).data  # fmt: skip
    assert po["current"]["volatility"] == risky["volatility"]["annualized"]
    for key in ("input_hash", "parameters", "months", "method"):
        assert po["covariance"][key] == risky["covariance"][key]


def test_a_port_book_holds_its_cash_as_riskless(
    run_risky: CliRunner, port: str, history: str
) -> None:
    data = _vol(run_risky, "--port", port, "--history", history)["data"]
    assert data["book"]["source"] == "port"
    assert data["book"]["total_market_value"] == "819681.51"
    cash = next(a for a in data["assets"] if a["asset"] == "cash")
    assert cash["riskless"] is True
    assert (cash["volatility"], cash["contribution"]) == ("0", "0")
    assert "cash" not in data["correlation"]["assets"]


def test_a_port_book_names_its_history(run_risky: CliRunner, port: str) -> None:
    refused = run_risky("--port", port, "--as-of", AS_OF, "vol", expect=2).json()
    assert "--history" in refused["error"]["remedy"]


def test_a_short_sample_is_refused(run_risky: CliRunner, tmp_path: Path) -> None:
    """The sample model's eleven months: fewer than the 24 any volatility is read from."""
    model = tmp_path / "sample_model.bmk"
    shutil.copyfile(ROOT / "examples" / "sample_model.bmk", model)
    refused = run_risky(
        "--bmk", str(model), "--as-of", AS_OF, "vol", "--months", "11", expect=4
    ).json()
    assert refused["error"]["code"] == "PT-E-RISKY-SHORT-SAMPLE"
    assert refused["error"]["context"]["observations"] == 11


def test_global_flags_mean_the_same_in_either_position(
    run_risky: CliRunner, history: str
) -> None:
    before = run_risky("--bmk", history, "--as-of", AS_OF, "vol", *MONTHS).json()
    after = run_risky("vol", *MONTHS, "--bmk", history, "--as-of", AS_OF).json()
    for payload in (before, after):
        payload.pop("generated_at")
    assert before == after


def test_risky_moves_exactly_the_flags_its_root_declares() -> None:
    flags, value_flags = _declared(portable_risky.app.app)
    assert set(portable_risky.argv.GLOBAL_FLAGS) == flags
    assert set(portable_risky.argv.GLOBAL_VALUE_FLAGS) == value_flags


def test_csv_is_the_asset_table_alone(run_risky: CliRunner, history: str) -> None:
    out = run_risky("--bmk", history, "--as-of", AS_OF, "vol", *MONTHS, fmt="csv").stdout
    lines = out.splitlines()
    assert lines[0] == "Asset,Weight,Volatility,Contribution,Share of risk"
    assert len(lines) == 1 + 5 + 1


def _normalised(out: str, fmt: str) -> str:
    if fmt != "json":
        return out
    payload = json.loads(out)
    payload.pop("generated_at")
    payload.pop("portable_version")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@pytest.mark.parametrize(
    ("fmt", "name"),
    [("json", "vol.json"), ("table", "vol.txt"), ("markdown", "vol.md"), ("csv", "vol.csv")],
)
def test_the_volatility_matches_its_golden_file(
    run_risky: CliRunner, history: str, fmt: str, name: str
) -> None:
    """Decimal throughout (ADR 0067 §3): no CPU kernel can move a byte of it."""
    out = run_risky("--bmk", history, "--as-of", AS_OF, "vol", *MONTHS, fmt=fmt).stdout
    path = GOLDEN / name
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_normalised(out, fmt), encoding="utf-8", newline="\n")
    assert _normalised(out, fmt) == path.read_text(encoding="utf-8"), (
        f"{name} differs from its golden file. If the change is intended, rerun with "
        "PORTABLE_REGENERATE_GOLDEN=1 and review the diff."
    )
