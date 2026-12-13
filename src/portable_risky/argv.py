"""`risky`'s global flags, which work after the subcommand as well as before it.

As for `po`: ``risky vol --as-of 2025-12-31`` is what a person types. The rule
lives in :mod:`portable_core.cli.argv`; the list is `risky`'s own, every
option its root callback declares except the eager ``--version``, and a test
holds the two together.
"""

from __future__ import annotations

import functools
from typing import Any, Final

import typer

from portable_core.cli import argv as _argv

__all__ = ["GLOBAL_FLAGS", "GLOBAL_VALUE_FLAGS", "command", "normalise_argv"]

GLOBAL_FLAGS: Final[frozenset[str]] = frozenset(
    {"--quiet", "-q", "--no-color", "--log-json", "-v", "-vv", "-vvv", "--verbose"}
)

GLOBAL_VALUE_FLAGS: Final[frozenset[str]] = frozenset(
    {"--port", "--bmk", "--format", "-f", "--as-of"}
)


def normalise_argv(argv: list[str]) -> list[str]:
    """``risky vol --as-of D`` becomes ``risky --as-of D vol``."""
    return _argv.normalise_argv(
        argv, flags=GLOBAL_FLAGS, value_flags=GLOBAL_VALUE_FLAGS, command=command()
    )


@functools.cache
def command() -> Any:
    from portable_risky.app import app

    return typer.main.get_command(app)
