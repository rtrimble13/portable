"""Global flag state for `po`, and the files it opens. Read only, in this phase.

`po` reads a book from a `.port` (``--port``) or a custom `.bmk`
(``--bmk``), never both, and the history of its assets from a `.bmk`. It
writes nothing yet: writing a target back to a `.bmk` comes with its own
`--dry-run` and `--yes` (issue #18). What every CLI needs lives in
`portable_core.cli`; no CLI imports another (`CLAUDE.md`).
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, date, datetime
from pathlib import Path

import typer

import portable_core.schema.bmk as bmk_schema
from portable_core.cli.context import CommandContext, GlobalOptions, build_context, make_options
from portable_core.cli.runner import run_command
from portable_core.errors import PortfolioFileError, UsageError
from portable_core.errors.kinds import E_PORTFOLIO_NOT_FOUND
from portable_core.formatters import CommandResult
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories

__all__ = ["as_of", "dispatch", "open_index_file", "open_portfolio", "options", "set_options"]

_OPTIONS = GlobalOptions()
_BMK: list[Path | None] = [None]
_OPENED: list[Callable[[], None]] = []


def set_options(
    *,
    port: Path | None,
    bmk: Path | None,
    output_format: str,
    as_of: str | None,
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


def open_index_file(path: Path) -> IndexRepositories:
    """A `.bmk`, opened read-only: `po` reads an index here and never writes one."""
    if not path.exists():
        raise PortfolioFileError(
            f"{path} does not exist",
            code=E_PORTFOLIO_NOT_FOUND,
            remedy="Name an index file `bmk init` created.",
            path=str(path),
        )
    connection = open_index(path, read_only=True)
    try:
        bmk_schema.check_openable(connection, path)
    except BaseException:
        connection.close()
        raise
    _OPENED.append(connection.close)
    return IndexRepositories(connection)


def dispatch(action: Callable[[], CommandResult]) -> None:
    """Run a command, render it, close what it opened, and exit with its code."""
    try:
        code = run_command(
            action,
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
