"""`risky vol` -- the book's ex-ante volatility, each asset's, and their correlations.

Thin: it reads the flags, opens the book and the history as `po` does, calls
:func:`portable_core.services.ex_ante_risk.measure`, and lays the result out.
One row per asset: its weight, its annualized volatility, its contribution to
the book's and its share of it, and a last row for the book. The
correlations are a section of their own in `table` and `markdown`, and a
field in `json`. The covariance's provenance and the sample are footnotes.

The service, and with it numpy, is imported when the command runs, not when
`risky --help` does (ADR 0067 §2).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final

import typer

from portable_core.errors import UsageError
from portable_core.formatters import (
    Column,
    ColumnKind,
    CommandResult,
    OutputFormat,
    Table,
    rate,
)
from portable_risky import state

if TYPE_CHECKING:
    from portable_core.services.ex_ante_risk import VolatilityReport

__all__ = ["SCHEMA", "vol_command"]

SCHEMA: Final = "risky-vol-1.0.json"

#: `po`'s default, the owner's choice (ADR 0061, #14): stated on every output.
DEFAULT_COVARIANCE: Final = "ledoit_wolf"
DEFAULT_MONTHS: Final = 60

#: The book's own row in the asset table.
BOOK_ROW: Final = "book"


def vol_command(
    history: Annotated[
        Path | None,
        typer.Option(
            "--history",
            help=(
                "The .bmk the returns are read from. A .bmk book's own file by default; "
                "required for a .port."
            ),
        ),
    ] = None,
    covariance: Annotated[
        str,
        typer.Option(
            "--covariance",
            help="ledoit_wolf (the default, stated on the output), sample, oas or ewma.",
        ),
    ] = DEFAULT_COVARIANCE,
    months: Annotated[
        int,
        typer.Option(
            "--months",
            help=f"Monthly returns in the window, 24 at least. Default {DEFAULT_MONTHS}.",
        ),
    ] = DEFAULT_MONTHS,
    ragged: Annotated[
        str | None,
        typer.Option(
            "--ragged",
            help="Histories of different lengths: common (truncate) or pairwise (sample only).",
        ),
    ] = None,
    ewma_lambda: Annotated[
        str | None, typer.Option("--ewma-lambda", help="EWMA's decay. No default.")
    ] = None,
    allow_fewer: Annotated[
        bool,
        typer.Option(
            "--allow-fewer-observations",
            help="Estimate from fewer months than assets, on purpose. Recorded on the result.",
        ),
    ] = False,
) -> None:
    """The book's ex-ante volatility, over its securities' monthly total returns."""
    state.dispatch(
        lambda: _run(
            history=history,
            covariance=covariance,
            months=months,
            ragged=ragged,
            ewma_lambda=ewma_lambda,
            allow_fewer=allow_fewer,
        )
    )


def _run(
    *,
    history: Path | None,
    covariance: str,
    months: int,
    ragged: str | None,
    ewma_lambda: str | None,
    allow_fewer: bool,
) -> CommandResult:
    from portable_core.optimize.estimate import CovarianceMethod, Ragged
    from portable_core.services import ex_ante_risk
    from portable_core.services.optimization_inputs import book_from_index, book_from_portfolio

    if months < 1:
        raise UsageError(f"--months must be at least 1, got {months}")
    request = ex_ante_risk.Request(
        covariance=_choice(CovarianceMethod, covariance, "--covariance"),
        months=months,
        ragged=None if ragged is None else _choice(Ragged, ragged, "--ragged"),
        ewma_lambda=_number(ewma_lambda, "--ewma-lambda"),
        allow_fewer_observations=allow_fewer,
    )
    kind, path = state.book_file()
    on = state.as_of()
    if kind == "bmk":
        index = state.open_index_file(path)
        book = book_from_index(index, on)
        source = state.open_index_file(history) if history else index
    else:
        if history is None:
            raise UsageError(
                "a .port's returns are read from a .bmk that holds its securities",
                remedy="Name it with --history FILE.bmk.",
            )
        ctx = state.open_portfolio()
        repos = ctx.require_portfolio()
        book = book_from_portfolio(
            repos,
            on,
            name=ctx.portfolio_name() or path.stem,
            staleness_tolerance_days=int(ctx.config.get("staleness_tolerance_days", 5)),
        )
        ex_ante_risk.check_instruments(book, repos)
        source = state.open_index_file(history)
    found = ex_ante_risk.measure(book, source, request)
    return _render(found, default=covariance == DEFAULT_COVARIANCE)


def _choice[E](kind: type[E], text: str, flag: str) -> E:
    try:
        return kind(text)  # type: ignore[call-arg]
    except ValueError:
        allowed = ", ".join(str(k) for k in kind)  # type: ignore[attr-defined]
        raise UsageError(f"{flag} must be one of {allowed}, got {text!r}", value=text) from None


def _number(text: str | None, flag: str) -> Decimal | None:
    if text is None:
        return None
    try:
        return Decimal(text)
    except ArithmeticError:
        raise UsageError(f"{flag} must be a number, got {text!r}", value=text) from None


# ── the layout ───────────────────────────────────────────────────────────────


def _notes(found: VolatilityReport, *, default: bool) -> list[str]:
    from portable_core.services.ex_ante_risk import MIN_OBSERVATIONS, THEORETICAL

    cov = found.covariance.provenance
    shrink = cov.parameter("shrinkage")
    first = cov.first_month.isoformat() if cov.first_month else "-"
    last = cov.last_month.isoformat() if cov.last_month else "-"
    notes = [
        THEORETICAL,
        f"Volatility: sqrt(w' Sigma w), annualized x sqrt(12) from monthly returns; "
        f"{rate(found.volatility_monthly)} over one month. Each asset's contribution is "
        "w_i (Sigma w)_i / sigma, and the contributions sum to the book's volatility.",
        f"Covariance: {cov.method}{' (the default)' if default else ''}"
        + (f", shrinkage {shrink}" if shrink else "")
        + f", from {cov.observations} monthly total returns, {first} to {last}, in "
        f"{cov.source}; computed in Decimal, the same as `po` estimates it.",
        f"Sample: {found.observations} months, at least the {MIN_OBSERVATIONS} any "
        "volatility is estimated from.",
    ]
    cash = [a.asset for a in found.assets if a.riskless]
    if cash:
        notes.append(
            f"{', '.join(cash)} is riskless: no variance and no correlation with anything, "
            "so it lowers the book's volatility by its weight alone."
        )
    return notes


def _asset_table(found: VolatilityReport, *, default: bool) -> Table:
    book = found.book
    rows: list[dict[str, Any]] = [
        {
            "asset": a.asset,
            "weight": a.weight,
            "volatility": a.volatility,
            "contribution": a.contribution,
            "share": a.share,
        }
        for a in found.assets
    ]
    rows.append(
        {
            "asset": BOOK_ROW,
            "weight": sum((a.weight for a in found.assets), Decimal(0)),
            "volatility": found.volatility,
            "contribution": found.volatility,
            "share": None if found.variance == 0 else Decimal(1),
        }
    )
    return Table(
        title=(
            f"Ex-ante volatility: {book.name}, {book.as_of.isoformat()} "
            "(theoretical, annualized)"
        ),
        columns=(
            Column("asset", "Asset"),
            Column("weight", "Weight", ColumnKind.RATE),
            Column("volatility", "Volatility", ColumnKind.RATE),
            Column("contribution", "Contribution", ColumnKind.RATE),
            Column("share", "Share of risk", ColumnKind.RATE),
        ),
        rows=tuple(rows),
        footnotes=tuple(_notes(found, default=default)),
    )


def _correlation_table(found: VolatilityReport) -> Table:
    names = found.correlated
    return Table(
        title="Correlations of the assets with variance, monthly",
        columns=(
            Column("asset", "Asset"),
            *(Column(f"with:{b}", b, ColumnKind.RATIO) for b in names),
        ),
        rows=tuple(
            {"asset": a, **{f"with:{b}": found.correlation[i][j] for j, b in enumerate(names)}}
            for i, a in enumerate(names)
        ),
    )


def _data(found: VolatilityReport, *, default: bool) -> dict[str, Any]:
    from portable_core.services.ex_ante_risk import FREQUENCY, MIN_OBSERVATIONS, THEORETICAL

    cov = found.covariance
    book = found.book
    return {
        "theoretical": {"is_supplemental": True, "statement": THEORETICAL},
        "book": {
            "source": str(book.source),
            "name": book.name,
            "as_of": book.as_of.isoformat(),
            "total_market_value": book.total_market_value,
        },
        "frequency": FREQUENCY,
        "annualized_by": "sqrt(12)",
        "volatility": {
            "annualized": found.volatility,
            "monthly": found.volatility_monthly,
            "variance_annualized": found.variance,
        },
        "assets": [
            {
                "asset": a.asset,
                "weight": a.weight,
                "riskless": a.riskless,
                "volatility": a.volatility,
                "contribution": a.contribution,
                "share": a.share,
            }
            for a in found.assets
        ],
        "correlation": {
            "assets": list(found.correlated),
            "matrix": [list(row) for row in found.correlation],
        },
        "covariance": {
            "source": cov.provenance.source,
            "method": cov.provenance.method,
            "parameters": dict(cov.provenance.parameters),
            "months": [m.isoformat() for m in cov.provenance.months],
            "observations": cov.provenance.observations,
            "input_hash": cov.provenance.input_hash,
            "is_default": default,
            "annualized_by": "x12",
            "short": list(cov.short),
            "coverage": [
                {
                    "asset": c.asset,
                    "observations": c.observations,
                    "first_month": None if c.first_month is None else c.first_month.isoformat(),
                    "riskless": c.riskless,
                }
                for c in cov.coverage
            ],
        },
        "sample": {"observations": found.observations, "minimum": MIN_OBSERVATIONS},
        "hashes": {
            "book": found.hashes.book,
            "history": found.hashes.history,
            "parameters": found.hashes.parameters,
        },
    }


def _render(found: VolatilityReport, *, default: bool) -> CommandResult:
    # CSV renders exactly one table, so the correlations, a second one, are a
    # section in `table` and `markdown` only; `json` carries them in `data`.
    sections = (
        ()
        if state.options().output_format is OutputFormat.CSV
        else (_correlation_table(found),)
    )
    return CommandResult(
        command="vol",
        table=_asset_table(found, default=default),
        data=_data(found, default=default),
        warnings=found.warnings,
        as_of=found.book.as_of,
        portfolio=found.book.name,
        schema_ref=SCHEMA,
        human_data=False,
        sections=sections,
    )
