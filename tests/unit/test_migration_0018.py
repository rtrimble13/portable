"""Migration 18: a benchmark assignment corrected on its own date. ADR 0056.

Additive: one nullable column, an index and four triggers. Down drops them and
rebuilds the table without the column, since SQLite will not drop a column
that is a foreign key.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from portable_core.clock import FixedClock
from portable_core.schema import migrations as M

pytestmark = pytest.mark.unit

CLOCK = FixedClock(datetime(2026, 12, 2, tzinfo=UTC))
_OPENED: list[sqlite3.Connection] = []


@pytest.fixture(autouse=True)
def _close() -> Iterator[None]:
    yield
    while _OPENED:
        _OPENED.pop().close()


def _at(path: Path, version: int) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    _OPENED.append(con)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    for migration in M.available_migrations():
        if migration.version > version:
            break
        M._apply(con, migration, CLOCK)
    return con


def _dump(con: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    tables = [
        str(r[0])
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    return {
        t: [tuple(r) for r in con.execute(f'SELECT * FROM "{t}" ORDER BY 1')] for t in tables
    }


def _benchmarks(con: sqlite3.Connection) -> None:
    for name in ("SPY TR", "Blend TR"):
        con.execute(
            "INSERT INTO benchmark (name, description, return_type, created_at) "
            "VALUES (?, 'x', 'total_return', 'x')",
            (name,),
        )
    con.execute(
        "INSERT INTO portfolio_benchmark (benchmark_id, effective_from, change_type, "
        "change_reason, created_at) VALUES (1, '2022-05-18', 'retroactive', 'r', 'x')"
    )
    con.commit()


INSERT = (
    "INSERT INTO portfolio_benchmark (benchmark_id, effective_from, change_type, "
    "change_reason, created_at, corrects_id) VALUES (?, ?, ?, 'r', 'x', ?)"
)

DOWN = """
DROP TRIGGER trg_portfolio_benchmark_correction_same_date;
DROP TRIGGER trg_portfolio_benchmark_correction_retroactive;
DROP TRIGGER trg_portfolio_benchmark_no_update;
DROP TRIGGER trg_portfolio_benchmark_no_delete;
DROP INDEX ux_portfolio_benchmark_corrects;
CREATE TABLE pb_down (
    id              INTEGER PRIMARY KEY,
    benchmark_id    INTEGER NOT NULL REFERENCES benchmark (benchmark_id),
    effective_from  TEXT NOT NULL,
    change_type     TEXT NOT NULL CHECK (change_type IN ('prospective', 'retroactive')),
    change_reason   TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    UNIQUE (effective_from, benchmark_id)
);
INSERT INTO pb_down SELECT id, benchmark_id, effective_from, change_type, change_reason,
    created_at FROM portfolio_benchmark;
DROP TABLE portfolio_benchmark;
ALTER TABLE pb_down RENAME TO portfolio_benchmark;
"""


def test_migration_0018_adds_one_column_and_changes_no_row(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 17)
    _benchmarks(con)
    before = _dump(con)
    eighteen = next(m for m in M.available_migrations() if m.version == 18)
    M._apply(con, eighteen, CLOCK)
    after = _dump(con)
    assert M.schema_version(con) == 18
    assert set(after) == set(before)
    assert after["portfolio_benchmark"] == [(*r, None) for r in before["portfolio_benchmark"]]
    for table, rows in before.items():
        if table not in {"meta", "schema_migration", "portfolio_benchmark"}:
            assert after[table] == rows, table


def test_migration_0018_down_rebuilds_the_table_as_at_17(tmp_path: Path) -> None:
    seventeen = _at(tmp_path / "a.port", 17)
    _benchmarks(seventeen)
    con = _at(tmp_path / "b.port", 18)
    _benchmarks(con)
    con.executescript("PRAGMA foreign_keys = OFF;" + DOWN + "PRAGMA foreign_keys = ON;")
    columns = "SELECT name FROM pragma_table_info('portfolio_benchmark') ORDER BY cid"
    assert con.execute(columns).fetchall() == seventeen.execute(columns).fetchall()
    assert _dump(con)["portfolio_benchmark"] == _dump(seventeen)["portfolio_benchmark"]


def test_an_assignment_is_corrected_on_its_date_never_edited(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 18)
    _benchmarks(con)
    con.execute(INSERT, (2, "2022-05-18", "retroactive", 1))
    for statement in (
        "UPDATE portfolio_benchmark SET change_reason = 'y'",
        "DELETE FROM portfolio_benchmark",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="correct it on its date"):
            con.execute(statement)


def test_a_correction_names_an_assignment_of_the_same_date(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 18)
    _benchmarks(con)
    with pytest.raises(sqlite3.IntegrityError, match="same date"):
        con.execute(INSERT, (2, "2022-05-19", "retroactive", 1))


def test_a_benchmark_correction_is_retroactive(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 18)
    _benchmarks(con)
    with pytest.raises(sqlite3.IntegrityError, match="it is retroactive"):
        con.execute(INSERT, (2, "2022-05-18", "prospective", 1))


def test_an_assignment_is_corrected_at_most_once(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 18)
    _benchmarks(con)
    con.execute(
        "INSERT INTO benchmark (name, description, return_type, created_at) "
        "VALUES ('Third TR', 'x', 'total_return', 'x')"
    )
    con.execute(INSERT, (2, "2022-05-18", "retroactive", 1))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        con.execute(INSERT, (3, "2022-05-18", "retroactive", 1))
    con.execute(INSERT, (3, "2022-05-18", "retroactive", 2))  # a correction of a correction
