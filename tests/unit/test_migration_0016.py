"""Migration 16: how much of an instrument's income is exempt from tax. ADR 0053 §4.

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

CLOCK = FixedClock(datetime(2026, 12, 1, tzinfo=UTC))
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
        "VALUES ('T-4.25-2030', 'bond', 'USD', 'x', 'x')"
    )
    con.commit()


INSERT = (
    "INSERT INTO instrument_tax_character (instrument_id, effective_from, federal_exempt, "
    "state_exempt, source, created_at, corrects_tax_character_id) "
    "VALUES (1, '2021-01-04', ?, '1', 'US Treasury', 'x', ?)"
)


def test_migration_0016_adds_one_table_and_changes_no_row(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 15)
    _instrument(con)
    before = _dump(con)
    sixteen = next(m for m in M.available_migrations() if m.version == 16)
    M._apply(con, sixteen, CLOCK)
    after = _dump(con)
    assert M.schema_version(con) == 16
    assert set(after) - set(before) == {"instrument_tax_character"}
    for table, rows in before.items():
        if table not in {"meta", "schema_migration"}:
            assert after[table] == rows, table


def test_a_tax_character_is_corrected_on_its_date_never_edited(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 16)
    _instrument(con)
    con.execute(INSERT, ("1", None))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        con.execute(INSERT, ("0", None))
    con.execute(INSERT, ("0", 1))  # corrects row 1, on its own date
    for statement in (
        "UPDATE instrument_tax_character SET federal_exempt = '1'",
        "DELETE FROM instrument_tax_character",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="correct it on its date"):
            con.execute(statement)


def test_a_correction_names_the_same_instrument_and_date(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 16)
    _instrument(con)
    con.execute(INSERT, ("0", None))
    with pytest.raises(sqlite3.IntegrityError, match="same instrument and date"):
        con.execute(
            "INSERT INTO instrument_tax_character (instrument_id, effective_from, "
            "federal_exempt, state_exempt, source, created_at, corrects_tax_character_id) "
            "VALUES (1, '2022-01-03', '0', '1', 'US Treasury', 'x', 1)"
        )


def test_a_declaration_names_its_source(tmp_path: Path) -> None:
    con = _at(tmp_path / "p.port", 16)
    _instrument(con)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        con.execute(
            "INSERT INTO instrument_tax_character (instrument_id, effective_from, "
            "federal_exempt, state_exempt, source, created_at) "
            "VALUES (1, '2021-01-04', '0', '1', '  ', 'x')"
        )
