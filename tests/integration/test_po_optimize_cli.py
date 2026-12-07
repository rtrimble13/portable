"""`po optimize` through the real CLI. Issue #18, ADR 0061.

The book is `examples/sample_model.bmk` on 2025-12-31 (ALFA .35, BRAV .25,
CHAR .20, ECHO .20), with eleven months of its own history behind it.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

import portable_po.app
import portable_po.argv
from tests.integration.conftest import ROOT, CliRunner
from tests.integration.test_global_flags_cli import _declared
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

MODEL = ROOT / "examples" / "sample_model.bmk"
GOLDEN = ROOT / "tests" / "golden" / "optimize"
AS_OF = "2025-12-31"
MEAN_VARIANCE = (
    "--objective",
    "mean_variance",
    "--expected",
    "historical",
    "--risk-aversion",
    "4",
    "--months",
    "11",
)


@pytest.fixture
def model(tmp_path: Path) -> str:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(MODEL, copy)
    return str(copy)


def _optimize(run_po: CliRunner, model: str, *args: str) -> dict[str, Any]:
    payload = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *args).json()
    assert payload["$schema"] == "po-optimize-1.1.json"
    errors = sorted(_validator("po-optimize-1.1.json").iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def test_the_target_validates_and_is_labelled_theoretical(
    run_po: CliRunner, model: str
) -> None:
    """PORT-GIPS-J04, I11: labelled in every format, and no GIPS disclaimer."""
    payload = _optimize(run_po, model, *MEAN_VARIANCE)
    data = payload["data"]
    assert payload["disclaimer"] is None
    assert data["theoretical"]["is_supplemental"] is True
    assert "never linked to a track record" in data["theoretical"]["statement"]
    assert [row["asset"] for row in data["rows"]] == ["ALFA", "BRAV", "CHAR", "ECHO"]
    assert data["covariance"]["method"] == "ledoit_wolf"
    assert data["covariance"]["is_default"] is True
    assert data["expected_returns"]["method"] == "historical"
    assert data["objective"] == {"name": "mean_variance", "parameters": {"risk_aversion": "4"}}
    for fmt in ("table", "markdown"):
        out = run_po(
            "--bmk", model, "--as-of", AS_OF, "optimize", *MEAN_VARIANCE, fmt=fmt
        ).stdout
        assert "theoretical, ex ante" in out
        assert "never linked to a track record" in out
        assert "ledoit_wolf (the default)" in out


def test_solver_diagnostics_are_surfaced_on_a_degenerate_solve(
    run_po: CliRunner, model: str
) -> None:
    """A degenerate solve reports and does not pass quietly: it warns, in every format."""
    args = (
        "--objective",
        "minimum_variance",
        "--covariance",
        "sample",
        "--months",
        "3",
        "--allow-fewer-observations",
    )
    payload = _optimize(run_po, model, *args)
    shape = payload["data"]["diagnostics"]["conditioning"]
    assert shape["degenerate"] is True
    assert shape["condition_number"] is None
    assert any("more than one allocation" in w for w in payload["warnings"])
    table = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *args, fmt="table")
    assert "singular" in table.stdout
    assert "more than one allocation" in table.stderr + table.stdout


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (("--objective", "mean_variance", "--risk-aversion", "4"), "no default"),
        (("--objective", "mean_variance", "--expected", "historical"), "risk aversion"),
        (("--objective", "nonsense"), "--objective must be one of"),
        (("--objective", "minimum_variance", "--covariance", "guess"), "--covariance"),
        (
            ("--objective", "mean_variance", "--expected", "supplied", "--risk-aversion", "4"),
            "--expected-file goes with --expected supplied",
        ),
    ],
)
def test_nothing_is_guessed(
    run_po: CliRunner, model: str, args: tuple[str, ...], match: str
) -> None:
    found = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--months", "11", *args, expect=None
    )
    assert found.returncode in (2, 4), found.stderr
    assert match in found.stdout + found.stderr


@pytest.mark.parametrize("book", [(), ("--port", "x.port", "--bmk", "x.bmk")])
def test_the_book_is_named_once(run_po: CliRunner, book: tuple[str, ...]) -> None:
    found = run_po(*book, "optimize", "--objective", "minimum_variance", expect=2)
    assert "--port or with --bmk" in found.stdout + found.stderr


def test_a_port_book_names_its_history(run_po: CliRunner, tmp_path: Path) -> None:
    port = tmp_path / "sample.port"
    shutil.copyfile(ROOT / "examples" / "sample.port", port)
    found = run_po(
        "--port", str(port), "--as-of", AS_OF, "optimize", "--objective", "minimum_variance",
        expect=2,
    )  # fmt: skip
    assert "--history" in found.stdout + found.stderr


def test_a_missing_index_is_refused(run_po: CliRunner, tmp_path: Path) -> None:
    found = run_po(
        "--bmk", str(tmp_path / "nowhere.bmk"), "optimize", "--objective", "minimum_variance",
        expect=3,
    )  # fmt: skip
    assert "does not exist" in found.stdout + found.stderr


def test_global_flags_mean_the_same_in_either_position(run_po: CliRunner, model: str) -> None:
    before = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--objective", "minimum_variance",
        "--months", "11",
    ).json()  # fmt: skip
    after = run_po(
        "optimize", "--objective", "minimum_variance", "--months", "11", "--bmk", model,
        "--as-of", AS_OF,
    ).json()  # fmt: skip
    for payload in (before, after):
        payload.pop("generated_at")
    assert before == after


def test_po_moves_exactly_the_flags_its_root_declares() -> None:
    flags, value_flags = _declared(portable_po.app.app)
    assert set(portable_po.argv.GLOBAL_FLAGS) == flags
    assert set(portable_po.argv.GLOBAL_VALUE_FLAGS) == value_flags


def _normalised(out: str, fmt: str) -> str:
    if fmt != "json":
        return out
    payload = json.loads(out)
    payload.pop("generated_at")
    payload.pop("portable_version")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@pytest.mark.parametrize(
    ("fmt", "name"),
    [("json", "sample.json"), ("table", "sample.txt"), ("markdown", "sample.md"),
     ("csv", "sample.csv")],
)  # fmt: skip
def test_the_sample_target_matches_its_golden_file(
    run_po: CliRunner, model: str, fmt: str, name: str
) -> None:
    """A pinned solve (ADR 0061 §7 and §8): a change in any library shows here."""
    out = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *MEAN_VARIANCE, fmt=fmt).stdout
    out = _normalised(out, fmt)
    path = GOLDEN / name
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding="utf-8", newline="\n")
    assert out == path.read_text(encoding="utf-8"), (
        f"{name} differs from its golden file. If the change is intended, rerun with "
        "PORTABLE_REGENERATE_GOLDEN=1 and review the diff."
    )
