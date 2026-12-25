"""Global flag state for `spend`, and the `.port` it opens, read-only.

`spend` reads the book from a `.port` (``--port``) and the plan from a TOML
file beside it (``budget --plan``). It writes nothing. What every CLI needs
lives in `portable_core.cli`; no CLI imports another (`CLAUDE.md`).
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, date, datetime
from pathlib import Path

import typer

from portable_core.cli.context import CommandContext, GlobalOptions, build_context, make_options
from portable_core.cli.runner import run_command
from portable_core.formatters import CommandResult

__all__ = ["as_of", "dispatch", "open_portfolio", "options", "set_options"]

_OPTIONS = GlobalOptions()
_OPENED: list[Callable[[], None]] = []


def set_options(
    *,
    port: Path | None,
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
        dry_run=False,
        yes=False,
        verbose=verbose,
        quiet=quiet,
        no_color=no_color,
    )


def options() -> GlobalOptions:
    return _OPTIONS


def as_of() -> date:
    """``--as-of``, defaulted explicitly to today, once (`CLAUDE.md` invariant 6)."""
    return _OPTIONS.as_of or datetime.now(UTC).date()


def open_portfolio() -> CommandContext:
    ctx = build_context(_OPTIONS, require_portfolio=True)
    _OPENED.append(ctx.close)
    return ctx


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
