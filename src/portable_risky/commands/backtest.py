"""`risky backtest` -- a VaR tested against the book's hypothetical losses.

Any VaR `risky var` reports, by the same flags and the same code (ADR 0067 §9).

Thin: it reads the flags, opens the book and its history, and calls
:func:`portable_core.services.var_backtest.backtest` with the book as it was
held at the end of each period before one it tests: a `.port`'s holdings
rolled back to that date, or a `.bmk`'s membership in force (ADR 0067 §6).
One row per confidence: the periods tested, the exceptions expected and
observed, and Kupiec's, Christoffersen's and the conditional-coverage test,
each with its p-value beside the stated significance. The exceptions are a
section of their own in `table` and `markdown`, and a field in `json`.

The service, and with it numpy, is imported when the command runs, not when
`risky --help` does (ADR 0067 §2).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final

import typer

from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, OutputFormat, Table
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
    method_name,
    model_data,
    model_notes,
    simulation_data,
    var_model,
)

if TYPE_CHECKING:
    from portable_core.services.var_backtest import BacktestReport, Test
    from portable_core.services.var_models import VarModel

__all__ = ["SCHEMA", "backtest_command"]

SCHEMA: Final = "risky-backtest-1.1.json"


def backtest_command(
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
            help="Periods each VaR is estimated from. 500 sessions by default; required "
            "for monthly.",
        ),
    ] = None,
    periods: Annotated[
        int | None,
        typer.Option(
            "--periods",
            help="Periods tested, ending at --as-of. 250 sessions by default; required "
            "for monthly.",
        ),
    ] = None,
    confidence: Annotated[
        list[str] | None,
        typer.Option(
            "--confidence",
            help="A confidence, such as 0.99; give it again for more. 0.95 by default.",
        ),
    ] = None,
    significance: Annotated[
        str | None,
        typer.Option(
            "--significance",
            help="The level each p-value is set beside. 0.05 by default.",
        ),
    ] = None,
    riskless_rate: Annotated[
        str | None,
        typer.Option(
            "--riskless-rate",
            help="The annual rate cash earns. Required when a book holds cash; 0 is allowed.",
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
    """Backtest the book's VaR, historical by default: exceptions, Kupiec, Christoffersen."""
    state.dispatch(
        lambda: _run(
            history=history,
            frequency=frequency,
            window=window,
            periods=periods,
            confidence=confidence,
            significance=significance,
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
    periods: int | None,
    confidence: list[str] | None,
    significance: str | None,
    riskless_rate: str | None,
    model: Callable[[], VarModel],
) -> CommandResult:
    from portable_core.optimize.estimate import Frequency
    from portable_core.services import var_backtest
    from portable_core.services.tail_risk import DEFAULT_CONFIDENCE
    from portable_core.services.value_at_risk import DEFAULT_SESSIONS

    chosen = choice(Frequency, frequency, "--frequency")
    window_n, window_default = _count(window, "--window", chosen, DEFAULT_SESSIONS)
    periods_n, periods_default = _count(
        periods, "--periods", chosen, var_backtest.DEFAULT_PERIODS
    )
    levels, level_default = confidences(confidence, DEFAULT_CONFIDENCE)
    level = number(significance, "--significance")
    if level is not None and not 0 < level < 1:
        raise UsageError(
            f"--significance must be strictly between 0 and 1, got {significance!r}",
            value=significance,
        )
    request = var_backtest.BacktestRequest(
        frequency=chosen,
        window=window_n,
        periods=periods_n,
        confidences=levels,
        confidence_default=level_default,
        significance=var_backtest.DEFAULT_SIGNIFICANCE if level is None else level,
        significance_default=level is None,
        riskless_rate=number(riskless_rate, "--riskless-rate"),
        window_default=window_default,
        periods_default=periods_default,
        model=model(),
    )
    on = state.as_of()
    opened = open_book(history, on, read_today=False)
    found = var_backtest.backtest(
        opened.book_at, opened.history, request, through=on, name=opened.name
    )
    return _render(found)


def _count(value: int | None, flag: str, frequency: Any, default: int) -> tuple[int, bool]:
    from portable_core.optimize.estimate import Frequency

    if value is None:
        if frequency is Frequency.MONTHLY:
            raise UsageError(
                f"a monthly backtest has no default {flag}: state it",
                remedy=(
                    "Daily is the default because a monthly backtest at 95% over five "
                    "years expects three exceptions, which no test can tell from chance "
                    "(ADR 0067 §7)."
                ),
            )
        return default, True
    if value < 1:
        raise UsageError(f"{flag} must be at least 1, got {value}")
    return value, False


# ── the layout ───────────────────────────────────────────────────────────────


def _notes(found: BacktestReport) -> list[str]:
    from portable_core.services.ex_ante_risk import THEORETICAL
    from portable_core.services.var_backtest import MIN_EXCEPTIONS

    request = found.request
    unit = "sessions" if str(request.frequency) == "daily" else "months"
    held = (
        "its holdings rolled back to that date"
        if str(found.source) == "port"
        else "the membership in force that day"
    )
    notes = [
        THEORETICAL,
        f"Tested: {request.periods} {unit}, {found.first.isoformat()} to "
        f"{found.last.isoformat()}"
        + (" (the default)" if request.periods_default else "")
        + f". Each against the {method_name(request.model)} VaR of the book held at the "
        f"end of the {unit[:-1]} before it ({held}), estimated from the {request.window} "
        f"{unit} before it"
        + (" (the default window)" if request.window_default else "")
        + f", in {found.history.source}.",
        *model_notes(request.model, unit[:-1]),
        "Realized: the hypothetical P&L, the book held through the period with no trade, "
        "fee or flow. An exception is a loss greater than the VaR.",
        f"{found.books} distinct set(s) of weights held over the span.",
        "Kupiec: the exception rate against 1 - a, chi-squared with one degree of freedom. "
        "Independence (Christoffersen): whether an exception makes the next more likely, "
        "with one. Conditional coverage: the two summed, with two.",
        f"Each p-value is set beside a significance of {request.significance}"
        + (" (the default)" if request.significance_default else "")
        + ": below it, the test rejects. Not rejecting is not acceptance.",
        f"Each confidence expects at least {MIN_EXCEPTIONS} exceptions, or it is refused.",
    ]
    if request.confidence_default:
        notes.append("Confidence: 0.95, the default.")
    for line in found.lines:
        for test in (line.independence, line.conditional_coverage):
            if test.reason:
                notes.append(f"{test.name} at {line.confidence}: undefined, as {test.reason}.")
    return notes


def _test_cells(prefix: str, test: Test) -> dict[str, Any]:
    return {f"{prefix}_statistic": test.statistic, f"{prefix}_p": test.p_value}


def _table(found: BacktestReport) -> Table:
    rows = []
    for line in found.lines:
        rows.append(
            {
                "confidence": line.confidence,
                "periods": line.periods,
                "expected": line.expected,
                "observed": line.observed,
                **_test_cells("kupiec", line.kupiec),
                **_test_cells("independence", line.independence),
                **_test_cells("conditional", line.conditional_coverage),
            }
        )
    return Table(
        title=(
            f"VaR backtest: {found.name}, to {found.as_of.isoformat()} "
            f"(theoretical, {found.request.frequency}, hypothetical P&L)"
        ),
        columns=(
            Column("confidence", "Confidence", ColumnKind.RATE),
            Column("periods", "Periods", ColumnKind.INTEGER),
            Column("expected", "Expected", ColumnKind.RATIO),
            Column("observed", "Exceptions", ColumnKind.INTEGER),
            Column("kupiec_statistic", "Kupiec LR", ColumnKind.RATIO),
            Column("kupiec_p", "Kupiec p", ColumnKind.PROBABILITY),
            Column("independence_statistic", "Independence LR", ColumnKind.RATIO),
            Column("independence_p", "Independence p", ColumnKind.PROBABILITY),
            Column("conditional_statistic", "Conditional LR", ColumnKind.RATIO),
            Column("conditional_p", "Conditional p", ColumnKind.PROBABILITY),
        ),
        rows=tuple(rows),
        footnotes=tuple(_notes(found)),
    )


def _breach_table(found: BacktestReport) -> Table:
    return Table(
        title="Exceptions: periods whose loss exceeded the VaR forecast for them",
        columns=(
            Column("period", "Period", ColumnKind.DATE),
            Column("confidence", "Confidence", ColumnKind.RATE),
            Column("loss", "Loss", ColumnKind.RATE),
            Column("var", "VaR", ColumnKind.RATE),
        ),
        rows=tuple(
            {"period": b.period, "confidence": line.confidence, "loss": b.loss, "var": b.var}
            for line in found.lines
            for b in line.breaches
        ),
    )


def _test_data(test: Test) -> dict[str, Any]:
    return {
        "degrees_of_freedom": test.degrees,
        "statistic": test.statistic,
        "p_value": test.p_value,
        "rejected": test.rejected,
        "undefined_because": test.reason,
    }


def _data(found: BacktestReport) -> dict[str, Any]:
    from portable_core.services.ex_ante_risk import THEORETICAL
    from portable_core.services.var_backtest import MIN_EXCEPTIONS

    request = found.request
    history = found.history
    return {
        "theoretical": {"is_supplemental": True, "statement": THEORETICAL},
        "book": {"source": str(found.source), "name": found.name, "distinct": found.books},
        "method": request.model.name,
        "model": model_data(request.model),
        "simulation": simulation_data(request.model),
        "realized": "hypothetical",
        "frequency": str(request.frequency),
        "window": {"periods": request.window, "is_default": request.window_default},
        "tested": {
            "periods": request.periods,
            "is_default": request.periods_default,
            "first": found.first.isoformat(),
            "last": found.last.isoformat(),
        },
        "history": {
            "source": history.source,
            "first": history.months[0].isoformat(),
            "last": history.months[-1].isoformat(),
        },
        "confidence_default": request.confidence_default,
        "significance": {
            "level": request.significance,
            "is_default": request.significance_default,
        },
        "riskless_rate": request.riskless_rate,
        "minimum_expected_exceptions": MIN_EXCEPTIONS,
        "results": [
            {
                "confidence": line.confidence,
                "periods": line.periods,
                "expected": line.expected,
                "observed": line.observed,
                "transitions": {
                    "n00": line.transitions.n00,
                    "n01": line.transitions.n01,
                    "n10": line.transitions.n10,
                    "n11": line.transitions.n11,
                },
                "kupiec": _test_data(line.kupiec),
                "independence": _test_data(line.independence),
                "conditional_coverage": _test_data(line.conditional_coverage),
                "exceptions": [
                    {"period": b.period.isoformat(), "loss": b.loss, "var": b.var}
                    for b in line.breaches
                ],
            }
            for line in found.lines
        ],
        "hashes": {
            "books": found.hashes.book,
            "history": found.hashes.history,
            "parameters": found.hashes.parameters,
        },
    }


def _render(found: BacktestReport) -> CommandResult:
    # CSV renders exactly one table, so the exceptions, a second, are a section
    # in `table` and `markdown` only; `json` carries them in `data`.
    sections = (
        () if state.options().output_format is OutputFormat.CSV else (_breach_table(found),)
    )
    return CommandResult(
        command="backtest",
        table=_table(found),
        data=_data(found),
        warnings=found.warnings,
        as_of=found.as_of,
        portfolio=found.name,
        schema_ref=SCHEMA,
        human_data=False,
        sections=sections,
    )
