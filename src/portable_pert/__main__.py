"""Entry point for the `pert` CLI."""

from __future__ import annotations

import sys

from portable_core.cli.streams import configure_streams
from portable_pert.argv import command, normalise_argv


def main() -> None:
    """Run the Typer application.

    The streams are set to UTF-8 before anything is written, help included, so
    the bytes `pert` writes do not depend on the console's code page, as for
    `pt` -- see :mod:`portable_core.cli.streams`. A report's disclaimer
    carries characters outside ASCII. ``argv`` is normalised so that a global
    flag works after the subcommand as well as before it, as for `pt` -- see
    :mod:`portable_core.cli.argv`. Exit codes are documented in ``pert --help``.
    """
    configure_streams()
    # Run the command tree normalise_argv read, as `app(args=...)` would run
    # it, rather than have Typer build it again: building it, every command's
    # signature and annotations read, is a third of a short command's time.
    command()(args=normalise_argv(sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    main()
