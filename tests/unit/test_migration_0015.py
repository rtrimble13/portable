"""Migration 15: which index is the risk-free rate. ADR 0051, phase 2.

Additive: one new table, nothing else touched, so down is dropping it.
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

CLOCK = FixedClock(datetime(2026, 11, 30, tzinfo=UTC))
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


def _benchmark(con: sqlite3.Connection) -> None:
    con.execute(
        "INSERT INTO benchmark (name, description, return_type, created_at) "
        "VALUES ('T-bills TR', 'test', 'total_return', 'x')"
    )
    con.commit()


def test_migration_0015_adds_one_table_and_changes_no_row(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 14)
    _benchmark(con)
    before = _dump(con)
    fifteen = next(m for m in M.available_migrations() if m.version == 15)
    M._apply(con, fifteen, CLOCK)
    after = _dump(con)
    assert M.schema_version(con) == 15
    assert set(after) - set(before) == {"risk_free_assignment"}
    for table, rows in before.items():
        if table not in {"meta", "schema_migration"}:
            assert after[table] == rows, table


def test_a_risk_free_rate_names_a_series_the_file_holds(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 15)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        con.execute(
            "INSERT INTO risk_free_assignment (benchmark_id, effective_from, reason, "
            "created_at) VALUES (9, '2025-01-02', 'x', 'x')"
        )


def test_one_date_takes_one_risk_free_rate(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 15)
    _benchmark(con)
    insert = (
        "INSERT INTO risk_free_assignment (benchmark_id, effective_from, reason, "
        "created_at) VALUES (1, '2025-01-02', ?, 'x')"
    )
    con.execute(insert, ("first",))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        con.execute(insert, ("second",))
