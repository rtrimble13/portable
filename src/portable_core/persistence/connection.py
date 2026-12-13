"""Opening a `.port` file, and the one place SQLite is configured.

ADR 0002 and ADR 0005. Everything about how `portable` talks to SQLite is
decided here: pragmas, the Decimal adapter pair, row factory, and the
transaction discipline. No other module calls `sqlite3.connect`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from portable_core.clock import Clock
from portable_core.decimals import from_text, to_text
from portable_core.errors import PortfolioFileError
from portable_core.errors.kinds import (
    E_PORTFOLIO_CORRUPT,
    E_PORTFOLIO_LOCKED,
    E_PORTFOLIO_NOT_FOUND,
)

#: The file extension a portfolio uses. Not enforced -- a user may name a file
#: anything -- but it is what `pt init` appends and what the docs assume.
PORT_SUFFIX: Final[str] = ".port"
#: The extension of an index file (ADR 0050), appended by `bmk init`.
BMK_SUFFIX: Final[str] = ".bmk"

_ADAPTERS_REGISTERED = False


class _Connection(sqlite3.Connection):
    """A connection that counts the rows its scratch blocks wrote and rolled back.

    ``total_changes`` counts every row written, kept or not, so it alone would
    make a read that rewinds derived state in a scratch savepoint (ADR 0021)
    look like a write. :func:`state_token` subtracts these.
    """

    scratch_changes: int = 0


def _register_adapters() -> None:
    """Register the Decimal adapter/converter pair. Idempotent, once per process.

    ADR 0005: this is the *only* module permitted to call
    ``sqlite3.register_adapter``. The adapter is one direction only -- Decimal
    out to canonical text. There is deliberately **no** automatic conversion
    coming back, and ``detect_types`` is not used: repositories convert
    explicitly with :func:`~portable_core.decimals.from_text`, so a forgotten
    conversion surfaces as a ``str`` where a ``Decimal`` was expected and fails
    loudly, rather than as a value that silently behaves like text.
    """
    global _ADAPTERS_REGISTERED
    if _ADAPTERS_REGISTERED:
        return
    sqlite3.register_adapter(Decimal, to_text)
    _ADAPTERS_REGISTERED = True


def _configure(con: sqlite3.Connection, *, read_only: bool) -> None:
    con.row_factory = sqlite3.Row
    # Referential integrity is off by default in SQLite and must be enabled
    # per connection. Without it the schema's REFERENCES clauses are decoration.
    con.execute("PRAGMA foreign_keys = ON")
    # WAL: concurrent readers alongside one writer, and a crash-safe journal.
    # Not available on a read-only handle to a fresh file, hence the guard.
    if not read_only:
        con.execute("PRAGMA journal_mode = WAL")
        # FULL, not NORMAL. This file is a tax record; an fsync per commit is
        # a price worth paying for it.
        con.execute("PRAGMA synchronous = FULL")
    con.execute("PRAGMA busy_timeout = 5000")
    # Reject a foreign key that points at nothing when the schema is checked.
    con.execute("PRAGMA legacy_alter_table = OFF")


def open_portfolio(
    path: Path | str,
    *,
    read_only: bool = False,
    must_exist: bool = True,
) -> sqlite3.Connection:
    """Open a `.port` file and return a configured connection.

    Args:
        path: the portfolio file.
        read_only: open with an immutable URI so no write can occur. Used by
            ``pt query --sql``, where the guard against writes should not
            depend on parsing the user's SQL correctly.
        must_exist: when True (the default), a missing file is an error rather
            than an empty database. SQLite's habit of creating a file on
            connect turns a typo into a silently empty portfolio.

    Raises:
        PortfolioFileError: missing, locked, or not a database.
    """
    return _open(
        path,
        read_only=read_only,
        must_exist=must_exist,
        noun="portfolio",
        remedy="Create it with `pt init {path}` or check --port / PORTABLE_PORT.",
    )


def create_portfolio(path: Path | str, *, clock: Clock) -> tuple[sqlite3.Connection, int]:
    """A new `.port` file at the current schema, and the version it is at.

    Every migration's ``applied_at`` is read from *clock* (ADR 0035). The file
    must not exist; the caller checks, and says what to do instead.
    """
    from portable_core.schema import migrations

    con = open_portfolio(path, must_exist=False)
    try:
        version = migrations.initialise(con, clock=clock)
    except BaseException:
        con.close()
        raise
    return con, version


def open_index(
    path: Path | str, *, must_exist: bool = True, read_only: bool = False
) -> sqlite3.Connection:
    """Open a `.bmk` index file, configured exactly as a `.port` is (ADR 0050).

    *read_only* is how `pt benchmark import` reads one: it copies from the
    index and never writes to it.
    """
    return _open(
        path,
        read_only=read_only,
        must_exist=must_exist,
        noun="index",
        remedy="Create it with `bmk init {path}` or check --bmk / PORTABLE_BMK.",
    )


def _open(
    path: Path | str, *, read_only: bool, must_exist: bool, noun: str, remedy: str
) -> sqlite3.Connection:
    _register_adapters()
    file_path = Path(path)

    if must_exist and not file_path.exists():
        raise PortfolioFileError(
            f"{noun} file not found: {file_path}",
            code=E_PORTFOLIO_NOT_FOUND,
            remedy=remedy.format(path=file_path),
            path=str(file_path),
        )

    con: sqlite3.Connection | None = None
    try:
        if read_only:
            uri = f"file:{file_path.as_posix()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, isolation_level=None, factory=_Connection)
        else:
            con = sqlite3.connect(file_path, isolation_level=None, factory=_Connection)
        _configure(con, read_only=read_only)
    except sqlite3.DatabaseError as exc:
        # Closed before raising, so no handle outlives the error.
        # DatabaseError rather than only OperationalError, because a
        # file that is not a database ("file is not a database") raises the
        # base class, and reached the user as an unexpected error.
        if con is not None:
            con.close()
        message = str(exc)
        if "locked" in message or "busy" in message:
            raise PortfolioFileError(
                f"{noun} is locked by another process: {file_path}",
                code=E_PORTFOLIO_LOCKED,
                remedy="Close the other `portable` process and retry.",
                path=str(file_path),
            ) from exc
        raise PortfolioFileError(
            f"cannot open {noun}: {file_path}: {message}",
            code=E_PORTFOLIO_CORRUPT,
            path=str(file_path),
        ) from exc

    return con


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block in one all-or-nothing database transaction.

    ``isolation_level=None`` puts the driver in autocommit, so transactions are
    explicit here rather than implicit and surprising. A command that writes a
    ledger row plus the derived rows it implies writes all of them or none:
    a ledger entry whose derived state did not land would break the replay
    invariant with no error to point at.
    """
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    else:
        con.execute("COMMIT")


@contextmanager
def scratch_transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block in a transaction that is **always** rolled back.

    For a command that can only answer a question by rewriting derived state --
    ``pt validate`` rebuilding in order to compare a rebuild against what was
    stored -- while leaving the file byte-identical afterwards.

    Rolling back is not tidiness. A command that repairs what it was asked to
    inspect reports a break the first time it runs and a clean file the second,
    with nothing to show which was true (ADR 0016).
    """
    con.execute("BEGIN IMMEDIATE")
    with _rolled_back(con):
        try:
            yield con
        finally:
            con.execute("ROLLBACK")


@contextmanager
def scratch_savepoint(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Like :func:`scratch_transaction`, but usable inside a transaction too.

    Outside one, it *is* a scratch transaction. Inside one, it is a savepoint
    rolled back to and released, so the enclosing transaction carries on with
    everything it wrote before the block and nothing written within it. That
    is what lets `pt value` rewind derived state to a past date, read it, and
    persist the snapshot it built -- all in one transaction (ADR 0021).
    """
    if not con.in_transaction:
        with scratch_transaction(con):
            yield con
        return
    con.execute("SAVEPOINT scratch")
    with _rolled_back(con):
        try:
            yield con
        finally:
            con.execute("ROLLBACK TO scratch")
            con.execute("RELEASE scratch")


@contextmanager
def _rolled_back(con: sqlite3.Connection) -> Iterator[None]:
    """Count every row the block writes as rolled back, which the caller ensures.

    Nested blocks are counted once: the outer block's count replaces whatever
    the inner ones added, because ``total_changes`` already includes them.
    """
    before = (con.total_changes, getattr(con, "scratch_changes", 0))
    try:
        yield
    finally:
        if isinstance(con, _Connection):
            con.scratch_changes = before[1] + con.total_changes - before[0]


def state_token(con: sqlite3.Connection) -> tuple[int, int]:
    """A value that moves whenever the file's content may have moved.

    ``data_version`` moves when another connection commits. The second part
    counts every row this connection has written and not rolled back in a
    scratch block; it never goes down. Two equal tokens mean nothing was
    written between them, so a result computed from the file at one still
    holds at the other. A write later undone some other way -- a dry run, a
    failed transaction -- still moves it: a memo keyed by the token can be
    discarded when it need not be, never kept when it must not be.
    """
    (version,) = con.execute("PRAGMA data_version").fetchone()
    return int(version), con.total_changes - getattr(con, "scratch_changes", 0)


@contextmanager
def write_or_rehearse(
    con: sqlite3.Connection, *, dry_run: bool
) -> Iterator[sqlite3.Connection]:
    """The transaction a mutating command writes in, or under ``--dry-run`` its rehearsal.

    Normally one all-or-nothing transaction. Under a dry run, a savepoint
    inside one outer transaction that is never committed: the command runs
    exactly the code it would run for real, refusals raised while writing
    included, and later writes see earlier ones; whoever closes the
    connection rolls the outer transaction back, so nothing is kept (ADR 0026).
    """
    if not dry_run:
        with transaction(con):
            yield con
        return
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    con.execute("SAVEPOINT dry_run")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK TO dry_run")
        con.execute("RELEASE dry_run")
        raise
    con.execute("RELEASE dry_run")


def decimal_or_none(value: Any) -> Decimal | None:
    """Convert a nullable text column to a Decimal.

    The explicit counterpart to the write-side adapter. Repositories call this
    rather than relying on a converter, per ADR 0005.
    """
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return from_text(str(value))


def decimal_of(value: Any) -> Decimal:
    """Convert a NOT NULL text column to a Decimal."""
    result = decimal_or_none(value)
    if result is None:
        raise ValueError("expected a decimal, found NULL")
    return result
