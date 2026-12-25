"""The `risky` Typer application. ADR 0067.

`risky` is thin: each command parses its arguments, calls one service in
`portable_core`, and lays the result out. What it reports is the ex-ante risk
of a book as it stands, over its securities' own history: theoretical,
labelled so in every format, and never linked to a track record
(``PORT-GIPS-J04``, ``PORT-GIPS-I11``). It writes nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from portable_core import __version__
from portable_core.cli.runner import configure_logging
from portable_risky import state
from portable_risky.commands import backtest, var, vol

app = typer.Typer(
    name="risky",
    help=(
        "risky -- the ex-ante risk of a .port's holdings or a custom .bmk's weights, "
        "over its securities' own history (ADR 0067).\n\n"
        "Built so far: `risky vol`, the book's ex-ante volatility, each asset's "
        "volatility and part of the book's, and their correlations, from the covariance "
        "`po` estimates, in Decimal. Theoretical: never linked to a track record "
        "(PORT-GIPS-J04), and not `pert risk`'s ex-post standard deviation. `risky var`, the "
        "book's VaR and CVaR over one period: historical, parametric (normal or "
        "Student-t), Monte Carlo or block bootstrap. `risky backtest`, any of them tested "
        "out of sample.\n\n"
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
        verbose=verbose,
        quiet=quiet,
        no_color=no_color,
    )


app.command("vol")(vol.vol_command)
app.command("var")(var.var_command)
app.command("backtest")(backtest.backtest_command)
