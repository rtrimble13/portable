"""Migration 14: an index benchmark's composition, and its restated levels. ADR 0050.

Additive: two new tables, nothing else touched, so down is dropping them. A
restatement is a record and is never edited.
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

CLOCK = FixedClock(datetime(2026, 11, 29, tzinfo=UTC))
NEW_TABLES = {"benchmark_composition", "benchmark_level_restatement"}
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


def _fourteen() -> M.Migration:
    return next(m for m in M.available_migrations() if m.version == 14)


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


def _benchmark(con: sqlite3.Connection) -> None:
    con.execute(
        "INSERT INTO benchmark (name, description, return_type, created_at) "
        "VALUES ('Four large caps', 'test', 'total_return', 'x')"
    )
    con.execute(
        "INSERT INTO benchmark_level (benchmark_id, level_date, level, source, as_of) "
        "VALUES (1, '2024-01-02', '100', 'bmk:abc', 'x')"
    )
    con.commit()


def test_migration_0014_adds_two_tables_and_changes_no_row(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 13)
    _benchmark(con)
    before = _dump(con)
    M._apply(con, _fourteen(), CLOCK)
    after = _dump(con)
    assert M.schema_version(con) == 14
    assert set(after) - set(before) == NEW_TABLES
    for table, rows in before.items():
        if table not in {"meta", "schema_migration"}:
            assert after[table] == rows, table


def test_a_restated_level_is_a_record_never_edited(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 14)
    _benchmark(con)
    con.execute(
        "INSERT INTO benchmark_level_restatement (benchmark_id, level_date, old_level, "
        "new_level, old_source, new_source, reason, created_at) "
        "VALUES (1, '2024-01-02', '100', '100.5', 'bmk:abc', 'bmk:def', 'vendor', 'x')"
    )
    for statement in (
        "UPDATE benchmark_level_restatement SET reason = 'other'",
        "DELETE FROM benchmark_level_restatement",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="never edited"):
            con.execute(statement)


def test_a_composition_names_a_benchmark_the_file_holds(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 14)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        con.execute(
            "INSERT INTO benchmark_composition (benchmark_id, as_of, constituent, weight, "
            "source) VALUES (9, '2024-12-31', 'AAPL', '0.5', 'bmk:abc')"
        )
