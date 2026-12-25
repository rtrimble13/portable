"""Entry point for the `spend` CLI."""

from __future__ import annotations

import sys

from portable_core.cli.streams import configure_streams
from portable_spend.argv import command, normalise_argv


def main() -> None:
    """Run the Typer application, its streams UTF-8 and its global flags anywhere.

    As for every CLI of the family: the bytes written do not depend on the
    console's code page (:mod:`portable_core.cli.streams`), and a global flag
    works after the subcommand as well as before it (:mod:`portable_core.cli.argv`).
    """
    configure_streams()
    command()(args=normalise_argv(sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    main()
