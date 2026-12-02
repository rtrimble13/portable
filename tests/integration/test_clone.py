"""`pt clone`: the holdings, the ledger and what values them, in a new file. ADR 0057."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from portable_core.clock import FixedClock
from portable_core.errors import PortfolioFileError, ValidationError
from portable_core.persistence.connection import open_portfolio
from portable_core.persistence.repositories import Repositories
from portable_core.schema import migrations as M
from portable_core.services import cloning
from tests.integration.conftest import ROOT, CliRunner

pytestmark = pytest.mark.integration

SAMPLE = ROOT / "examples" / "sample.port"
CLOCK = FixedClock(datetime(2026, 12, 2, tzinfo=UTC))


@pytest.fixture
def source(tmp_path: Path) -> Iterator[Repositories]:
    path = tmp_path / "source.port"
    shutil.copyfile(SAMPLE, path)
    con = open_portfolio(path)
    try:
        yield Repositories(con, clock=CLOCK)
    finally:
        con.close()


def _rows(path: Path, table: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as con:
        return list(con.execute(f'SELECT * FROM "{table}" ORDER BY 1'))


def test_adr_0057_every_table_the_schema_makes_is_accounted_for(tmp_path: Path) -> None:
    """A migration that adds a table must say whether a clone keeps it (§6)."""
    with closing(open_portfolio(tmp_path / "fresh.port", must_exist=False)) as con:
        M.initialise(con, clock=CLOCK)
        tables = set(Repositories(con).table_names())
    lists = (
        cloning.KEPT,
        cloning.SNAPSHOTS,
        cloning.LEFT_BEHIND,
        cloning.REPLAYED,
        cloning.SCHEMA_OWNED,
    )
    named = [table for names in lists for table in names]
    assert len(named) == len(set(named)), "a table is named twice"
    assert set(named) == tables


def test_adr_0057_a_clone_is_the_same_book_and_leaves_the_rest_behind(
    source: Repositories, tmp_path: Path
) -> None:
    destination = tmp_path / "clone.port"
    before = SAMPLE.read_bytes()

    made = cloning.clone(
        source, destination, name="Sandbox", description=None, clock=CLOCK,
        portable_version="test",
    )  # fmt: skip

    assert made.kept["transaction"] == source.row_count("transaction")
    assert made.snapshots["valuation_snapshot"] == source.row_count("valuation_snapshot")
    assert made.left_behind["benchmark_level"] == source.row_count("benchmark_level")
    assert made.left_behind["instrument_tax_character"] == 1
    for table in (*cloning.KEPT, *cloning.SNAPSHOTS):
        assert _rows(destination, table) == _rows(SAMPLE, table), table
    fresh = tmp_path / "fresh.port"
    with closing(open_portfolio(fresh, must_exist=False)) as con:
        M.initialise(con, clock=CLOCK)
    for table in cloning.LEFT_BEHIND:  # only what the schema itself seeds
        assert _rows(destination, table) == _rows(fresh, table), table
    meta = {str(k): v for k, v in _rows(destination, "meta")}
    assert meta["portfolio_name"] == "Sandbox"
    assert meta["inception_date"] == source.meta.get("inception_date")
    assert meta["description"] == source.meta.get("description")
    assert meta["created_at"] == CLOCK.stamp()
    assert any("Cash (0%)" in note for note in made.warnings)
    assert not destination.with_name("clone.port.partial").exists()
    assert SAMPLE.read_bytes() == before


def test_adr_0057_the_same_source_and_clock_give_the_same_bytes(
    source: Repositories, tmp_path: Path
) -> None:
    one, two = tmp_path / "one.port", tmp_path / "two.port"
    cloning.clone(
        source, one, name="Sandbox", description="x", clock=CLOCK, portable_version="test"
    )
    cloning.clone(
        source, two, name="Sandbox", description="x", clock=CLOCK, portable_version="test"
    )
    assert one.read_bytes() == two.read_bytes()


def test_adr_0057_a_clone_that_diverges_is_refused_and_leaves_nothing(
    source: Repositories, tmp_path: Path
) -> None:
    """Stored state a replay does not reproduce: the source would not validate."""
    source.con.execute("UPDATE lot SET remaining_quantity = '0' WHERE lot_id = 1")
    destination = tmp_path / "clone.port"
    with pytest.raises(ValidationError) as refused:
        cloning.clone(
            source,
            destination,
            name="Sandbox",
            description=None,
            clock=CLOCK,
            portable_version="test",
        )
    assert refused.value.code == "PT-E-CLONE-DIVERGED"
    assert "lot" in refused.value.context["differing"]
    assert list(tmp_path.glob("clone.port*")) == []


def test_adr_0057_a_clone_never_overwrites_and_a_dry_run_leaves_nothing(
    source: Repositories, tmp_path: Path
) -> None:
    taken = tmp_path / "taken.port"
    taken.write_bytes(b"mine")
    with pytest.raises(PortfolioFileError):
        cloning.clone(
            source,
            taken,
            name="Sandbox",
            description=None,
            clock=CLOCK,
            portable_version="test",
        )
    assert taken.read_bytes() == b"mine"

    rehearsed = tmp_path / "rehearsed.port"
    made = cloning.clone(
        source,
        rehearsed,
        name="Sandbox",
        description=None,
        clock=CLOCK,
        portable_version="test",
        dry_run=True,
    )
    assert made.kept["transaction"] == source.row_count("transaction")
    assert list(tmp_path.glob("rehearsed.port*")) == []


def test_pt_clone_makes_a_portfolio_that_validates_and_returns_the_same(
    tmp_path: Path, run_pt: CliRunner, run_pert: CliRunner
) -> None:
    clone = str(tmp_path / "clone.port")
    made = run_pt("--port", str(SAMPLE), "clone", clone, "--name", "Sandbox").ok()
    assert made.data["left_behind"]["portfolio_benchmark"] == 1

    assert run_pt("--port", clone, "validate").data["problems"] == 0
    window = ("--as-of", "2025-12-31", "twr", "--from", "2025-01-02")
    mine = run_pert("--port", str(SAMPLE), *window).data["returns"]
    theirs = run_pert("--port", clone, *window).data["returns"]
    assert [r["value"] for r in theirs] == [r["value"] for r in mine]
    assert run_pt("--port", clone, "benchmark", "show").data["is_default"] is True
