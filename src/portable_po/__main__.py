"""Entry point for the `po` CLI."""

from __future__ import annotations

import sys

from portable_core.cli.streams import configure_streams
from portable_po.argv import command, normalise_argv


def main() -> None:
    """Run the Typer application, its streams UTF-8 and its global flags anywhere.

    As for `pt`, `pert` and `bmk`: the bytes written do not depend on the
    console's code page (:mod:`portable_core.cli.streams`), and a global flag
    works after the subcommand as well as before it (:mod:`portable_core.cli.argv`).
    """
    configure_streams()
    # Run the command tree normalise_argv read, as `app(args=...)` would run
    # it, rather than have Typer build it again: building it, every command's
    # signature and annotations read, is a third of a short command's time.
    command()(args=normalise_argv(sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    main()
