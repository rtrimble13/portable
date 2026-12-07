"""Global flag state for `po`, and the files it opens.

`po` reads a book from a `.port` (``--port``) or a custom `.bmk`
(``--bmk``), never both, and the history of its assets from a `.bmk`, each
opened read-only. It writes one thing: a target, into the custom `.bmk`
``po optimize --write-to`` names, in one transaction, or under ``--dry-run``
the same write rolled back (ADR 0026, issue #18). ``po propose`` opens the
`.port` to rehearse its trades on the ledger, and the service rolls them back
itself: `po` never writes the ledger (issue #15). What every CLI needs lives
in `portable_core.cli`; no CLI imports another (`CLAUDE.md`).
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import typer

import portable_core.schema.bmk as bmk_schema
from portable_core.cli.context import CommandContext, GlobalOptions, build_context, make_options
from portable_core.cli.runner import dry_run_note, run_command
from portable_core.errors import PortfolioFileError, UsageError
from portable_core.errors.kinds import E_PORTFOLIO_NOT_FOUND
from portable_core.formatters import CommandResult
from portable_core.persistence.connection import open_index, write_or_rehearse
from portable_core.persistence.index_repositories import IndexRepositories

__all__ = [
    "as_of",
    "dispatch",
    "open_index_file",
    "open_portfolio",
    "options",
    "set_options",
    "write_index",
]

_OPTIONS = GlobalOptions()
_BMK: list[Path | None] = [None]
_OPENED: list[Callable[[], None]] = []
_WROTE: list[bool] = [False]


def set_options(
    *,
    port: Path | None,
    bmk: Path | None,
    output_format: str,
    as_of: str | None,
    dry_run: bool,
    yes: bool,
    verbose: int,
    quiet: bool,
    no_color: bool,
) -> None:
    """Record the global flags the Typer callback parsed."""
    global _OPTIONS
    _OPTIONS = make_options(
        port=port,
        output_format=output_format,
        as_of=as_of,
        dry_run=dry_run,
        yes=yes,
        verbose=verbose,
        quiet=quiet,
        no_color=no_color,
    )
    _BMK[0] = bmk


def options() -> GlobalOptions:
    return _OPTIONS


def book_file() -> tuple[str, Path]:
    """Which file the book is read from: ``("port", path)`` or ``("bmk", path)``."""
    port, bmk = _OPTIONS.port, _BMK[0]
    if (port is None) == (bmk is None):
        raise UsageError(
            "name the book with --port or with --bmk, not both and not neither",
            remedy=(
                "--bmk MODEL.bmk reads a custom index's declared weights; --port FILE.port "
                "reads a portfolio's holdings (PORTABLE_PORT and PORTABLE_BMK set them too)."
            ),
        )
    return ("port", port) if port is not None else ("bmk", bmk)  # type: ignore[return-value]


def as_of() -> date:
    """``--as-of``, defaulted explicitly to today, once (`CLAUDE.md` invariant 6)."""
    return _OPTIONS.as_of or datetime.now(UTC).date()


def open_portfolio() -> CommandContext:
    ctx = build_context(_OPTIONS, require_portfolio=True)
    _OPENED.append(ctx.close)
    return ctx


def _open_index(path: Path, *, read_only: bool) -> sqlite3.Connection:
    if not path.exists():
        raise PortfolioFileError(
            f"{path} does not exist",
            code=E_PORTFOLIO_NOT_FOUND,
            remedy="Name an index file `bmk init` created.",
            path=str(path),
        )
    connection = open_index(path, read_only=read_only)
    try:
        bmk_schema.check_openable(connection, path)
    except BaseException:
        connection.close()
        raise
    return connection


def open_index_file(path: Path) -> IndexRepositories:
    """A `.bmk`, opened read-only, to read a book or a history from."""
    connection = _open_index(path, read_only=True)
    _OPENED.append(connection.close)
    return IndexRepositories(connection)


def _close(connection: sqlite3.Connection) -> None:
    """Close, rolling back what was not committed: a dry run's write (ADR 0026)."""
    if connection.in_transaction:
        connection.execute("ROLLBACK")
    connection.close()


@contextmanager
def write_index(path: Path) -> Iterator[IndexRepositories]:
    """The `.bmk` at *path*, open to write in one transaction, or a dry run's rehearsal."""
    connection = _open_index(path, read_only=False)
    _OPENED.append(lambda: _close(connection))
    _WROTE[0] = True
    with write_or_rehearse(connection, dry_run=_OPTIONS.dry_run):
        yield IndexRepositories(connection)


def dispatch(action: Callable[[], CommandResult]) -> None:
    """Run a command, render it, close what it opened, and exit with its code."""
    _WROTE[0] = False

    def reported() -> CommandResult:
        result = action()
        if _OPTIONS.dry_run and _WROTE[0]:
            noted = dry_run_note(result)
            result = replace(
                noted,
                warnings=tuple(w.replace("the portfolio", "the index") for w in noted.warnings),
            )
        return result

    try:
        code = run_command(
            reported,
            output_format=_OPTIONS.output_format,
            no_color=_OPTIONS.no_color,
            verbose=_OPTIONS.verbose,
            quiet=_OPTIONS.quiet,
        )
    finally:
        while _OPENED:
            with suppress(sqlite3.ProgrammingError):
                _OPENED.pop()()
    sys.stdout.flush()
    raise typer.Exit(code)
