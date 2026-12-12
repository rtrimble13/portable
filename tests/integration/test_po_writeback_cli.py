"""`po optimize --write-to` through the real CLI. Issue #18, ADR 0061 §7.

The book is `examples/sample_model.bmk` on 2025-12-31 (ALFA .35, BRAV .25,
CHAR .20, ECHO .20, its membership from 2025-07-01). The target is written
back into the same file, as the owner would.
"""

from __future__ import annotations

import hashlib
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from tests.integration.conftest import ROOT, CliRunner
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

AS_OF = "2025-12-31"
SCHEMA = "po-optimize-1.5.json"
MIN_VAR = ("--objective", "minimum_variance", "--months", "11")


@pytest.fixture
def model(tmp_path: Path) -> Path:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(ROOT / "examples" / "sample_model.bmk", copy)
    return copy


@pytest.fixture
def capped(tmp_path: Path) -> str:
    path = tmp_path / "capped.toml"
    path.write_text("[box]\nmax = 0.30\n", encoding="utf-8")
    return str(path)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(run_po: CliRunner, model: Path, capped: str, *args: str) -> dict[str, Any]:
    payload = run_po(
        "--bmk", str(model), "--as-of", AS_OF, "optimize", *MIN_VAR, "--constraints", capped,
        "--write-to", str(model), "--reason", "Quarterly review.", *args,
    ).json()  # fmt: skip
    assert payload["$schema"] == SCHEMA
    errors = sorted(_validator(SCHEMA).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def _memberships(path: Path) -> list[str]:
    con = open_index(path, read_only=True)
    try:
        return [r.effective_date.isoformat() for r in IndexRepositories(con).reconstitutions()]
    finally:
        con.close()


def test_a_dry_run_leaves_the_index_unchanged(
    run_po: CliRunner, model: Path, capped: str
) -> None:
    """ADR 0026: the real write, rolled back, reported as what would be written."""
    before = _digest(model)
    payload = _write(run_po, model, capped, "--dry-run", "--effective-date", "2026-01-02")
    assert _digest(model) == before
    data = payload["data"]
    assert data["dry_run"] is True
    assert "DRY RUN: nothing was written to the index." in payload["warnings"]
    assert data["write_back"]["effective_date"] == "2026-01-02"
    assert _memberships(model) == ["2025-01-02", "2025-07-01"]


def test_the_target_is_written_with_what_produced_it(
    run_po: CliRunner, model: Path, capped: str
) -> None:
    data = _write(run_po, model, capped, "--precision", "0.001")["data"]
    written = data["write_back"]
    assert written["effective_date"] == AS_OF
    assert written["previous_membership"] == "2025-07-01"
    assert written["precision"] == "0.001"
    assert written["apportionment"] == "largest_remainder"
    assert written["build_required"] is True
    assert written["reason"] == "Quarterly review."
    assert data["hashes"]["parameters"] in written["note"]
    weights = {m["asset"]: m["weight"] for m in written["members"]}
    assert {row["asset"]: row["written"] for row in data["rows"]} == weights
    assert sum((Decimal(w) for w in weights.values()), Decimal(0)) == 1
    assert _memberships(model) == ["2025-01-02", "2025-07-01", AS_OF]
    # A second write on the same date would rewrite history: refused.
    again = run_po(
        "--bmk", str(model), "--as-of", AS_OF, "optimize", *MIN_VAR, "--constraints", capped,
        "--write-to", str(model), "--reason", "Again.", expect=4,
    )  # fmt: skip
    assert "not after" in again.stdout + again.stderr


def test_the_table_shows_the_weights_written_and_what_to_run_next(
    run_po: CliRunner, model: Path, capped: str
) -> None:
    out = run_po(
        "--bmk", str(model), "--as-of", AS_OF, "optimize", *MIN_VAR, "--constraints", capped,
        "--write-to", str(model), "--reason", "Quarterly review.", "--dry-run", fmt="table",
    ).stdout  # fmt: skip
    assert "Written" in out
    assert "by largest remainder so they sum to exactly 1" in out
    assert "Run `bmk build`" in out


@pytest.mark.parametrize(
    ("args", "code", "match"),
    [
        (("--reason", "x"), 2, "--reason goes with --write-to"),
        (("--precision", "0.01", "--effective-date", "2026-01-02"), 2, "go with --write-to"),
        (("--write-to", "{model}"), 2, "--write-to needs --reason"),
        (("--write-to", "{model}", "--reason", "x", "--precision", "0.0005"), 4,
         "not a power of ten"),
        (("--write-to", "{model}", "--reason", "x", "--effective-date", "soon"), 2,
         "--effective-date"),
    ],
)  # fmt: skip
def test_nothing_is_guessed(
    run_po: CliRunner, model: Path, args: tuple[str, ...], code: int, match: str
) -> None:
    before = _digest(model)
    found = run_po(
        "--bmk", str(model), "--as-of", AS_OF, "optimize", *MIN_VAR,
        *(a.format(model=model) for a in args), expect=code,
    )  # fmt: skip
    assert match in found.stdout + found.stderr
    assert _digest(model) == before
