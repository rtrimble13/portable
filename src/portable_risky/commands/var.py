"""`risky var` -- the book's VaR and CVaR, by one method, at each confidence asked for.

Thin: it reads the flags, opens the book and its history as `risky vol` does,
calls :func:`portable_core.services.value_at_risk.measure`, and lays the
result out. One row per confidence: the tail it holds, VaR and CVaR as a
fraction of the book and, for a `.port`, in dollars. Every row is labelled in
full, with its horizon, method, window and last period (ADR 0067 §5). A Monte
Carlo row carries the exact figure it is an estimate of (§9).

The service, and with it numpy, is imported when the command runs, not when
`risky --help` does (ADR 0067 §2).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final

import typer

from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate
from portable_risky import state
from portable_risky.commands.common import choice, confidences, number, open_book
from portable_risky.commands.model import (
    BlockLengthOption,
    CovarianceOption,
    DegreesOption,
    DistributionOption,
    EwmaOption,
    MeanOption,
    MethodOption,
    ScenarioCountOption,
    SeedOption,
    fit_notes,
    method_name,
    model_data,
    model_notes,
    simulation_data,
    var_model,
)

if TYPE_CHECKING:
    from portable_core.services.value_at_risk import VarReport
    from portable_core.services.var_models import VarModel

__all__ = ["SCHEMA", "var_command"]

SCHEMA: Final = "risky-var-1.1.json"


def var_command(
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
    frequency: Annotated[
        str,
        typer.Option(
            "--frequency",
            help="daily (the default: one return per session) or monthly. Never mixed.",
        ),
    ] = "daily",
    window: Annotated[
        int | None,
        typer.Option(
            "--window",
            help="Periods in the window. 500 sessions by default; required for monthly.",
        ),
    ] = None,
    confidence: Annotated[
        list[str] | None,
        typer.Option(
            "--confidence",
            help="A confidence, such as 0.99; give it again for more. 0.95 by default.",
        ),
    ] = None,
    riskless_rate: Annotated[
        str | None,
        typer.Option(
            "--riskless-rate",
            help="The annual rate cash earns. Required when the book holds cash; 0 is allowed.",
        ),
    ] = None,
    method: MethodOption = "historical",
    distribution: DistributionOption = None,
    degrees_of_freedom: DegreesOption = None,
    mean: MeanOption = None,
    covariance: CovarianceOption = None,
    ewma_lambda: EwmaOption = None,
    scenario_count: ScenarioCountOption = None,
    seed: SeedOption = None,
    block_length: BlockLengthOption = None,
) -> None:
    """VaR and CVaR of the book as it stands, over one period: historical by default."""
    state.dispatch(
        lambda: _run(
            history=history,
            frequency=frequency,
            window=window,
            confidence=confidence,
            riskless_rate=riskless_rate,
            model=lambda: var_model(
                method=method,
                distribution=distribution,
                degrees_of_freedom=degrees_of_freedom,
                mean=mean,
                covariance=covariance,
                ewma_lambda=ewma_lambda,
                scenario_count=scenario_count,
                seed=seed,
                block_length=block_length,
            ),
        )
    )


def _run(
    *,
    history: Path | None,
    frequency: str,
    window: int | None,
    confidence: list[str] | None,
    riskless_rate: str | None,
    model: Callable[[], VarModel],
) -> CommandResult:
    from portable_core.optimize.estimate import Frequency
    from portable_core.services import value_at_risk
    from portable_core.services.tail_risk import DEFAULT_CONFIDENCE

    chosen = choice(Frequency, frequency, "--frequency")
    periods, window_default = _window(window, chosen)
    levels, level_default = confidences(confidence, DEFAULT_CONFIDENCE)
    request = value_at_risk.VarRequest(
        frequency=chosen,
        window=periods,
        confidences=levels,
        confidence_default=level_default,
        riskless_rate=number(riskless_rate, "--riskless-rate"),
        window_default=window_default,
        model=model(),
    )
    opened = open_book(history, state.as_of())
    assert opened.book is not None
    found = value_at_risk.measure(opened.book, opened.history, request)
    return _render(found)


def _window(window: int | None, frequency: Any) -> tuple[int, bool]:
    from portable_core.optimize.estimate import Frequency
    from portable_core.services.value_at_risk import DEFAULT_SESSIONS

    if window is None:
        if frequency is Frequency.MONTHLY:
            raise UsageError(
                "a monthly window has no default: state it with --window",
                remedy=(
                    "At 95% the tail needs 100 months, at 99% 500 (ADR 0067 §7): daily is "
                    "the default because monthly history is rarely that long."
                ),
            )
        return DEFAULT_SESSIONS, True
    if window < 1:
        raise UsageError(f"--window must be at least 1, got {window}")
    return window, False


# ── the layout ───────────────────────────────────────────────────────────────


def _notes(found: VarReport) -> list[str]:
    from portable_core.services.ex_ante_risk import THEORETICAL
    from portable_core.services.value_at_risk import ACCRUAL_DAYS, MIN_TAIL, horizon
    from portable_core.services.var_models import VarMethod

    request = found.request
    model = request.model
    unit = "sessions" if str(request.frequency) == "daily" else "months"
    notes = [
        THEORETICAL,
        (
            "Historical simulation: the"
            if model.method is VarMethod.HISTORICAL
            else "Window: the"
        )
        + f" book's weights on {found.book.as_of.isoformat()} "
        f"revalued under each of {found.observations} {request.frequency} total returns, "
        f"{found.first.isoformat()} to {found.last.isoformat()}, in {found.history.source}"
        + (" (the default window)." if request.window_default else "."),
        *model_notes(model, unit[:-1]),
        *fit_notes(found, unit[:-1]),
        f"Horizon: {horizon(request.frequency)}. Nothing is scaled by the square root of "
        "time, which would assume independent, identically distributed returns.",
        (
            "VaR is the fitted distribution's loss at the confidence, and CVaR its mean loss "
            "beyond it, in closed form. A positive figure is a loss."
            if model.method is VarMethod.PARAMETRIC
            else "VaR is the loss that ceil(a T) of the "
            f"{'scenarios' if model.simulated else 'periods'} do not exceed; CVaR is the "
            "mean of the worst (1 - a) T, the last by its fraction: the definitions `po` "
            "reports CVaR by. A positive figure is a loss."
        ),
        f"Each tail{'' if model.method is VarMethod.HISTORICAL else ' of the window'} holds "
        f"at least {MIN_TAIL} losses, or the confidence is refused.",
        f"Over the window the book's largest loss in one {unit[:-1]} was "
        f"{rate(found.worst)}, and its largest gain {rate(-found.best)}.",
    ]
    if request.confidence_default:
        notes.append("Confidence: 0.95, the default.")
    if request.riskless_rate is not None:
        accrual = (
            "each session earns it times the days since the session before, over "
            f"{ACCRUAL_DAYS}"
            if str(request.frequency) == "daily"
            else "each month earns a twelfth of it"
        )
        notes.append(
            f"Cash is riskless, at {rate(request.riskless_rate)} a year as stated: {accrual}."
        )
    if found.book.total_market_value is not None:
        notes.append(
            "Dollars: each fraction times the book's market value on its date, "
            f"{found.book.total_market_value:,}, to the cent."
        )
    return notes


def _table(found: VarReport) -> Table:
    book = found.book
    name = method_name(found.request.model)
    money = book.total_market_value is not None
    columns = [
        Column("confidence", "Confidence", ColumnKind.RATE),
        Column("tail", "Tail", ColumnKind.RATIO),
        Column("var", "VaR", ColumnKind.RATE),
        Column("cvar", "CVaR", ColumnKind.RATE),
    ]
    if money:
        columns += [
            Column("var_amount", "VaR ($)", ColumnKind.MONEY),
            Column("cvar_amount", "CVaR ($)", ColumnKind.MONEY),
        ]
    exact = any(line.closed_form is not None for line in found.lines)
    if exact:
        columns += [
            Column("closed_form_var", "Exact VaR", ColumnKind.RATE),
            Column("closed_form_cvar", "Exact CVaR", ColumnKind.RATE),
        ]
    columns.append(Column("label", "Measure"))
    rows = []
    for line in found.lines:
        row: dict[str, Any] = {
            "confidence": line.confidence,
            "tail": line.tail_size,
            "var": line.var,
            "cvar": line.cvar,
            "label": line.label,
        }
        if money:
            row["var_amount"] = line.var_amount
            row["cvar_amount"] = line.cvar_amount
        if line.closed_form is not None:
            row["closed_form_var"] = line.closed_form.var
            row["closed_form_cvar"] = line.closed_form.cvar
        rows.append(row)
    return Table(
        title=(
            f"{name[0].upper()}{name[1:]} VaR and CVaR: {book.name}, {book.as_of.isoformat()} "
            f"(theoretical, {found.request.frequency})"
        ),
        columns=tuple(columns),
        rows=tuple(rows),
        footnotes=tuple(_notes(found)),
    )


def _fit_data(found: VarReport) -> dict[str, Any] | None:
    if found.fit is None or found.shape is None:
        return None
    return {
        "mean": found.fit.mean,
        "volatility": found.fit.volatility,
        "shrinkage": found.fit.shrinkage,
        "sample_skewness": found.shape.skewness,
        "sample_excess_kurtosis": found.shape.excess_kurtosis,
        "implied_degrees_of_freedom": found.shape.implied_degrees_of_freedom,
    }


def _data(found: VarReport) -> dict[str, Any]:
    from portable_core.services.ex_ante_risk import THEORETICAL
    from portable_core.services.value_at_risk import MIN_TAIL, horizon

    request = found.request
    book = found.book
    history = found.history
    return {
        "theoretical": {"is_supplemental": True, "statement": THEORETICAL},
        "book": {
            "source": str(book.source),
            "name": book.name,
            "as_of": book.as_of.isoformat(),
            "total_market_value": book.total_market_value,
            "weights": [
                {"asset": line.label, "weight": line.weight, "riskless": line.is_cash}
                for line in book.lines
            ],
        },
        "method": request.model.name,
        "model": model_data(request.model),
        "simulation": simulation_data(request.model),
        "fit": _fit_data(found),
        "frequency": str(request.frequency),
        "horizon": horizon(request.frequency),
        "scaled_by_time": False,
        "window": {
            "periods": found.observations,
            "is_default": request.window_default,
            "first": found.first.isoformat(),
            "last": found.last.isoformat(),
            "previous": None if history.previous is None else history.previous.isoformat(),
            "source": history.source,
        },
        "confidence_default": request.confidence_default,
        "riskless_rate": request.riskless_rate,
        "measures": [
            {
                "confidence": line.confidence,
                "label": line.label,
                "tail_size": line.tail_size,
                "var": line.var,
                "cvar": line.cvar,
                "var_amount": line.var_amount,
                "cvar_amount": line.cvar_amount,
                "simulated_tail_size": line.simulated_tail_size,
                "closed_form": (
                    None
                    if line.closed_form is None
                    else {"var": line.closed_form.var, "cvar": line.closed_form.cvar}
                ),
            }
            for line in found.lines
        ],
        "worst": found.worst,
        "best": found.best,
        "sample": {"observations": found.observations, "minimum_tail": MIN_TAIL},
        "hashes": {
            "book": found.hashes.book,
            "history": found.hashes.history,
            "parameters": found.hashes.parameters,
        },
    }


def _render(found: VarReport) -> CommandResult:
    return CommandResult(
        command="var",
        table=_table(found),
        data=_data(found),
        warnings=found.warnings,
        as_of=found.book.as_of,
        portfolio=found.book.name,
        schema_ref=SCHEMA,
        human_data=False,
    )
