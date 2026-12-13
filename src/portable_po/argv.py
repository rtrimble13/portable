"""`po`'s global flags, which work after the subcommand as well as before it.

As for `pt`, `pert` and `bmk`: ``po optimize --as-of 2025-12-31`` is what a
person types. The rule lives in :mod:`portable_core.cli.argv`; the list is
`po`'s own, every option its root callback declares except the eager
``--version``, and a test holds the two together.
"""

from __future__ import annotations

import functools
from typing import Any, Final

import typer

from portable_core.cli import argv as _argv

__all__ = ["GLOBAL_FLAGS", "GLOBAL_VALUE_FLAGS", "command", "normalise_argv"]

GLOBAL_FLAGS: Final[frozenset[str]] = frozenset(
    {
        "--quiet",
        "-q",
        "--no-color",
        "--log-json",
        "-v",
        "-vv",
        "-vvv",
        "--verbose",
        "--dry-run",
        "--yes",
        "-y",
    }
)

GLOBAL_VALUE_FLAGS: Final[frozenset[str]] = frozenset(
    {"--port", "--bmk", "--format", "-f", "--as-of"}
)


def normalise_argv(argv: list[str]) -> list[str]:
    """``po optimize --as-of D`` becomes ``po --as-of D optimize``."""
    return _argv.normalise_argv(
        argv, flags=GLOBAL_FLAGS, value_flags=GLOBAL_VALUE_FLAGS, command=command()
    )


@functools.cache
def command() -> Any:
    from portable_po.app import app

    return typer.main.get_command(app)
