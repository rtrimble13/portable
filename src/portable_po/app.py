"""The `po` Typer application. ADR 0061.

`po` is thin: each command parses its arguments, calls one service in
`portable_core`, and lays the result out. A target or a frontier is
theoretical, an allocation estimated ex ante, labelled so in every format, and
never linked to a track record (``PORT-GIPS-J04``, ``PORT-GIPS-I11``). A
proposal is trades, replayed on the ledger and rolled back: `po` never writes
the ledger (issue #15).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from portable_core import __version__
from portable_core.cli.runner import configure_logging
from portable_po import state
from portable_po.commands import frontier, optimize, propose, rebalance

app = typer.Typer(
    name="po",
    help=(
        "po -- portfolio optimization over a custom .bmk model or a .port's holdings "
        "(ADR 0061).\n\n"
        "Built so far: `po optimize`, minimum variance or mean-variance under a "
        "constraints file, with every estimate, constraint and solver diagnostic "
        "beside the target, written back to a custom .bmk as a dated reconstitution "
        "with --write-to, and `po frontier`, the constrained efficient frontier with "
        "the book placed beside it, both theoretical: shown beside a track record, "
        "never linked onto it (PORT-GIPS-J04). And `po propose`, the trades that move "
        "each account of a .port to a custom .bmk's weights, replayed through pt's "
        "engines and rolled back, and `po rebalance`, one tax-aware solve across every "
        "account to the allocation policy or a .bmk, within its bands: po never writes "
        "the ledger.\n\n"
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
    bmk: Annotated[
        Path | None,
        typer.Option(
            "--bmk",
            envvar="PORTABLE_BMK",
            help="Read the book from this custom-weighted .bmk: its declared weights.",
        ),
    ] = None,
    output_format: Annotated[
        str, typer.Option("--format", "-f", help="table | json | markdown | csv")
    ] = "table",
    as_of: Annotated[
        str | None,
        typer.Option(
            "--as-of", help="The book and its history as of this date. Default: today."
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Do the write --write-to names, then roll it back."),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Answer yes to any prompt.")] = False,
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
        bmk=bmk,
        output_format=output_format,
        as_of=as_of,
        dry_run=dry_run,
        yes=yes,
        verbose=verbose,
        quiet=quiet,
        no_color=no_color,
    )


app.command("optimize")(optimize.optimize_command)
app.command("frontier")(frontier.frontier_command)
app.command("propose")(propose.propose_command)
app.command("rebalance")(rebalance.rebalance_command)
