"""The `spend` Typer application. ADR 0068.

`spend` is thin: each command parses its arguments, calls one service in
`portable_core`, and lays the result out. What it reports is a plan for
spending, not a measurement: labelled so in every format, and never linked to
a track record (``PORT-GIPS-J04``). It writes nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from portable_core import __version__
from portable_core.cli.runner import configure_logging
from portable_spend import state
from portable_spend.commands import budget

app = typer.Typer(
    name="spend",
    help=(
        "spend -- the year's ARVA spending budget from a .port and a plan file (ADR 0068).\n\n"
        "Built so far: `spend budget`, the sleeve's withdrawal for the plan year, "
        "f_t = w_t / sum_k w_k / (1 + d)^(k - t) of what it is worth, plus the ladder's "
        "cash flow, in Decimal. Pre-tax, in real terms, theoretical, and not advice.\n\n"
        "Exit codes: 0 ok, 1 generic, 2 usage, 3 portfolio/file, 4 validation, "
        "5 data unavailable, 6 reconciliation break."
    ),
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    rich_markup_mode=None,
)


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit(0)


@app.callback()
def main(
    port: Annotated[
        Path | None,
        typer.Option("--port", envvar="PORTABLE_PORT", help="Read the book from this .port."),
    ] = None,
    output_format: Annotated[
        str, typer.Option("--format", "-f", help="table | json | markdown | csv")
    ] = "table",
    as_of: Annotated[
        str | None,
        typer.Option(
            "--as-of", help="The book, and the plan year, as of this date. Default: today."
        ),
    ] = None,
    verbose: Annotated[int, typer.Option("--verbose", "-v", count=True)] = 0,
    quiet: Annotated[bool, typer.Option("--quiet", "-q")] = False,
    no_color: Annotated[bool, typer.Option("--no-color")] = False,
    log_json: Annotated[
        bool, typer.Option("--log-json", help="One JSON object per log line, on stderr.")
    ] = False,
    version: Annotated[  # noqa: ARG001 -- Typer's eager-callback idiom
        bool, typer.Option("--version", callback=_version, is_eager=True)
    ] = False,
) -> None:
    """Global options, resolved once for whichever command follows."""
    configure_logging(verbose=verbose, quiet=quiet, log_json=log_json)
    state.set_options(
        port=port,
        output_format=output_format,
        as_of=as_of,
        verbose=verbose,
        quiet=quiet,
        no_color=no_color,
    )


app.command("budget")(budget.budget_command)
