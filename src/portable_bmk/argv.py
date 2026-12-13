"""`bmk`'s global flags, which work after the subcommand as well as before it.

Every option the root callback declares (`portable_bmk.app.main`) except the
eager ``--version``. A test holds the two together, as for `pt` and `pert`.
"""

from __future__ import annotations

import functools
from typing import Any, Final

import typer

from portable_core.cli import argv as _argv

__all__ = ["GLOBAL_FLAGS", "GLOBAL_VALUE_FLAGS", "command", "normalise_argv"]

GLOBAL_FLAGS: Final[frozenset[str]] = frozenset(
    {
        "--quiet", "-q", "--no-color", "--log-json", "-v", "-vv", "-vvv", "--verbose",
        "--offline", "--dry-run", "--yes", "-y",
    }
)  # fmt: skip

GLOBAL_VALUE_FLAGS: Final[frozenset[str]] = frozenset(
    {"--bmk", "--format", "-f", "--as-of", "--source"}
)


def normalise_argv(argv: list[str]) -> list[str]:
    """``bmk levels --format json`` becomes ``bmk --format json levels``."""
    return _argv.normalise_argv(
        argv, flags=GLOBAL_FLAGS, value_flags=GLOBAL_VALUE_FLAGS, command=command()
    )


@functools.cache
def command() -> Any:
    """The command tree, so a subcommand's own option of a global flag's name stays put.

    Imported here, not at the top: the app imports every command module, and
    this module is imported by the entry point before the app is needed.
    """
    from portable_bmk.app import app

    return typer.main.get_command(app)
