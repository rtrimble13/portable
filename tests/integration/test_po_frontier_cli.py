"""`po frontier` through the real CLI. Issue #18, ADR 0061.

The book is `examples/sample_model.bmk` on 2025-12-31 (ALFA .35, BRAV .25,
CHAR .20, ECHO .20), with eleven months of its own history behind it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.integration.conftest import ROOT, CliRunner
from tests.integration.test_po_optimize_cli import _normalised
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

MODEL = ROOT / "examples" / "sample_model.bmk"
GOLDEN = ROOT / "tests" / "golden" / "frontier"
AS_OF = "2025-12-31"
HISTORICAL = ("--expected", "historical", "--months", "11")


@pytest.fixture
def model(tmp_path: Path) -> str:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(MODEL, copy)
    return str(copy)


def _frontier(run_po: CliRunner, model: str, *args: str) -> dict[str, Any]:
    payload = run_po("--bmk", model, "--as-of", AS_OF, "frontier", *args).json()
    assert payload["$schema"] == "po-frontier-1.1.json"
    errors = sorted(_validator("po-frontier-1.1.json").iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def test_frontier_output_is_labelled_supplemental(run_po: CliRunner, model: str) -> None:
    """PORT-GIPS-J04, I11: labelled theoretical and supplemental in every format."""
    payload = _frontier(run_po, model, *HISTORICAL)
    assert payload["disclaimer"] is None
    assert payload["data"]["theoretical"]["is_supplemental"] is True
    assert "Supplemental information" in payload["data"]["theoretical"]["statement"]
    for point in payload["data"]["points"]:
        assert "ex ante" in point["expected_return_source"]
    for fmt in ("table", "markdown"):
        out = run_po("--bmk", model, "--as-of", AS_OF, "frontier", *HISTORICAL, fmt=fmt).stdout
        assert "(theoretical, ex ante)" in out
        assert "Supplemental information, never linked to a track record" in out


def test_the_frontier_has_the_points_asked_for_and_places_the_book(
    run_po: CliRunner, model: str
) -> None:
    data = _frontier(run_po, model, *HISTORICAL, "--points", "5")["data"]
    assert [row["point"] for row in data["rows"]] == [1, 2, 3, 4, 5]
    assert set(data["rows"][0]) == {
        "point", "expected_return", "volatility",
        "weight:ALFA", "weight:BRAV", "weight:CHAR", "weight:ECHO",
    }  # fmt: skip
    assert data["frontier"]["points_requested"] == 5
    assert data["frontier"]["spacing"] == "even_in_expected_return"
    assert data["current"]["expected_return"] is not None
    assert data["current"]["volatility"] is not None
    assert data["covariance"]["is_default"] is True
    table = run_po(
        "--bmk", model, "--as-of", AS_OF, "frontier", *HISTORICAL, "--points", "5", fmt="table"
    ).stdout  # fmt: skip
    assert "The book, ex ante: expected return" in table


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (("--months", "11"), "--expected"),
        ((*HISTORICAL, "--risk-aversion", "4"), "only for equilibrium"),
        (("--expected", "equilibrium", "--months", "11"), "need a risk aversion"),
        ((*HISTORICAL, "--points", "1"), "--points must be"),
        ((*HISTORICAL, "--points", "201"), "--points must be"),
    ],
)
def test_nothing_is_guessed(
    run_po: CliRunner, model: str, args: tuple[str, ...], match: str
) -> None:
    found = run_po("--bmk", model, "--as-of", AS_OF, "frontier", *args, expect=None)
    assert found.returncode in (2, 4), found.stderr
    assert match in found.stdout + found.stderr


@pytest.mark.parametrize(
    ("fmt", "name"),
    [("json", "sample.json"), ("table", "sample.txt"), ("markdown", "sample.md"),
     ("csv", "sample.csv")],
)  # fmt: skip
def test_the_sample_frontier_matches_its_golden_file(
    run_po: CliRunner, model: str, fmt: str, name: str
) -> None:
    """Pinned solves (ADR 0061 §7 and §8): a change in any library shows here."""
    out = run_po("--bmk", model, "--as-of", AS_OF, "frontier", *HISTORICAL, fmt=fmt).stdout
    out = _normalised(out, fmt)
    path = GOLDEN / name
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding="utf-8", newline="\n")
    assert out == path.read_text(encoding="utf-8"), (
        f"{name} differs from its golden file. If the change is intended, rerun with "
        "PORTABLE_REGENERATE_GOLDEN=1 and review the diff."
    )
