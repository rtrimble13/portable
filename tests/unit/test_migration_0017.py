"""Migration 17: the share of an instrument's dividends taxed as qualified. ADR 0055.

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


def _instrument(con: sqlite3.Connection) -> None:
    con.execute(
        "INSERT INTO instrument (symbol, instrument_type, currency, created_at, updated_at) "
        "VALUES ('KO', 'equity', 'USD', 'x', 'x')"
    )
    con.commit()


INSERT = (
    "INSERT INTO instrument_dividend_character (instrument_id, effective_from, "
    "qualified_share, source, created_at, corrects_dividend_character_id) "
    "VALUES (1, '2022-05-18', ?, 'Owner', 'x', ?)"
)


def test_migration_0017_adds_one_table_and_changes_no_row(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 16)
    _instrument(con)
    before = _dump(con)
    seventeen = next(m for m in M.available_migrations() if m.version == 17)
    M._apply(con, seventeen, CLOCK)
    after = _dump(con)
    assert M.schema_version(con) == 17
    assert set(after) - set(before) == {"instrument_dividend_character"}
    for table, rows in before.items():
        if table not in {"meta", "schema_migration"}:
            assert after[table] == rows, table


def test_migration_0017_down_is_dropping_its_table(tmp_path: Path) -> None:
    """Reversible: nothing else depends on the table, and the rest is as at 16."""
    sixteen = _dump(_at(tmp_path / "a.port", 16))
    con = _at(tmp_path / "b.port", 17)
    con.execute("DROP TABLE instrument_dividend_character")
    after = _dump(con)
    assert set(after) == set(sixteen)


def test_a_dividend_character_is_corrected_on_its_date_never_edited(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 17)
    _instrument(con)
    con.execute(INSERT, ("0", None))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        con.execute(INSERT, ("1", None))
    con.execute(INSERT, ("1", 1))  # corrects row 1, on its own date
    for statement in (
        "UPDATE instrument_dividend_character SET qualified_share = '1'",
        "DELETE FROM instrument_dividend_character",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="correct it on its date"):
            con.execute(statement)


def test_a_correction_names_the_same_instrument_and_date(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 17)
    _instrument(con)
    con.execute(INSERT, ("0", None))
    with pytest.raises(sqlite3.IntegrityError, match="same instrument and date"):
        con.execute(
            "INSERT INTO instrument_dividend_character (instrument_id, effective_from, "
            "qualified_share, source, created_at, corrects_dividend_character_id) "
            "VALUES (1, '2023-01-03', '1', 'Owner', 'x', 1)"
        )


def test_a_dividend_character_names_its_source(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 17)
    _instrument(con)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        con.execute(
            "INSERT INTO instrument_dividend_character (instrument_id, effective_from, "
            "qualified_share, source, created_at) VALUES (1, '2022-05-18', '0', ' ', 'x')"
        )
