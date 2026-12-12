"""`pert risk` -- the three-year standard deviation, Sharpe ratio and drawdown. ADR 0051.

Beside them, the portfolio against its benchmark: tracking error, the
information ratio and up and down capture (ADR 0054).

Thin: it resolves the date, the account, the basis and the drawdown's
periodicity, calls :func:`portable_core.services.risk.risk_report`, and lays
the rows out. Which months count, every figure and every reason there is
none are decided in the service.
"""

from __future__ import annotations

from typing import Annotated, Any

import typer

from portable_core.disclaimer import GIPS_DISCLAIMER
from portable_core.domain.returns import BASES, Basis
from portable_core.errors import PortableError, UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table
from portable_core.services.risk import (
    MONTHS,
    Drawdown,
    Periodicity,
    Relative,
    RiskReport,
    RiskRow,
    Side,
    risk_report,
)
from portable_pert import state
from portable_pert.commands.twr import (
    BASIS_LABELS,
    ESTIMATE_HELP,
    FLOW_TIMING,
    estimate_limit,
)

__all__ = ["risk"]

DEVIATION_NOTE = (
    f"Standard deviation: the sample deviation (n - 1) of {MONTHS} consecutive "
    "calendar-month time-weighted returns, annualized by sqrt(12), for the "
    "portfolio and for the benchmark over the same months (PORT-GIPS-F01, F03). "
    "A month counts only if it is whole and measured: the first month of a track "
    "record is partial and never counts."
)


SHARPE_NOTE = (
    "Sharpe ratio: sqrt(12) x the mean monthly return in excess of the risk-free "
    "rate, over the sample deviation of those excess returns, from the same 36 "
    "months, for the portfolio and for the benchmark against the same rate "
    "(PORT-GIPS-F03, F05)."
)


RELATIVE_NOTE = (
    f"Relative to the benchmark, over the same {MONTHS} months, and only when a "
    "benchmark, not Cash (0%), stands beside every one of them (ADR 0054). Active "
    "return: the portfolio's monthly return less the benchmark's, arithmetic. "
    "Tracking error: the sample deviation of the active returns, annualized by "
    "sqrt(12). Information ratio: the portfolio's annualized return less the "
    "benchmark's, over the tracking error. Up and down capture: over the months the "
    "benchmark rose, or fell, each side's geometric mean monthly return annualized, "
    "the portfolio's over the benchmark's (Morningstar's method); a flat month is in "
    "neither."
)


ADJUSTED_NOTE = (
    "Sortino ratio: the Sharpe ratio's numerator, 12 x the mean monthly excess return, "
    "over the downside deviation, sqrt(12) x the root mean square of each month's "
    "shortfall below the risk-free return over all 36 months, a month at or above it "
    "counting as none. Calmar ratio: the row's 36-month return annualized, over the size "
    "of its maximum drawdown at the drawdown's periodicity. Each is computed for the "
    "portfolio and for the benchmark the same way (ADR 0065, PORT-GIPS-F03)."
)


CAPM_NOTE = (
    "Beta and Jensen's alpha: the least-squares regression of the portfolio's monthly "
    "excess returns on the benchmark's, over the same 36 months and the same risk-free "
    "rate; alpha is the intercept x 12, arithmetic. Treynor ratio: 12 x the mean monthly "
    "excess return over beta, refused at a beta of zero or below. M2: 12 x the mean "
    "risk-free return plus the Sharpe ratio x the benchmark's risk, the deviation its own "
    "Sharpe ratio divides by; the benchmark's own M2, its mean monthly return x 12, is in "
    "--format json. Alpha and M2 are arithmetic annualized figures, not compounded "
    "returns. Each needs a benchmark beside every month, as the relative figures do "
    "(ADR 0065)."
)


def risk(
    basis: Annotated[
        str,
        typer.Option(
            "--basis",
            help=(
                "The basis every figure is computed at: gross_of_fees (the default, "
                "PORT-GIPS-F04), net_of_external_costs_only, net_of_fees or "
                "net_of_all_costs."
            ),
        ),
    ] = str(Basis.GROSS_OF_FEES),
    drawdown: Annotated[
        str,
        typer.Option(
            "--drawdown",
            help=(
                "monthly (the default): read at month-end closes. daily: at every "
                "day the portfolio was valued. The standard deviation is monthly "
                "either way."
            ),
        ),
    ] = str(Periodicity.MONTHLY),
    account: Annotated[
        str | None,
        typer.Option("--account", "-a", help="One account. Default: the whole portfolio."),
    ] = None,
    estimate: Annotated[
        str | None, typer.Option("--estimate", metavar="MAX_SHARE", help=ESTIMATE_HELP)
    ] = None,
) -> None:
    """Three-year standard deviation, Sharpe ratio and maximum drawdown, beside the benchmark's.

    As of each fiscal year end, and of the last month end on or before
    --as-of, over the 36 calendar months to it. Each figure is computed the
    same way for the portfolio and its benchmark, over the same months.
    Where 36 consecutive whole, measured months are not available, the figure
    is empty with its reason, never zero.

    The Sharpe ratio is over the risk-free rate `pt risk-free assign` set,
    named in full beside it. With none assigned, there is no ratio: it is
    never computed over an assumed 0%.

    Gross-of-fees by default. Maximum drawdown is also shown since inception,
    with the peak, the trough and the recovery.
    """

    def action() -> CommandResult:
        limit = estimate_limit(estimate)
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        target = repos.accounts.resolve(account) if account else None
        report = risk_report(
            repos,
            as_of=ctx.as_of,
            account=target,
            staleness_days=int(ctx.config.get("staleness_tolerance_days", 5)),
            basis=_choice(Basis, basis, "--basis", BASES),
            drawdown=_choice(Periodicity, drawdown, "--drawdown", tuple(Periodicity)),
            estimate=limit,
        )
        return _render(report, portfolio=ctx.portfolio_name())

    state.dispatch(action)


def _choice(kind: Any, text: str, flag: str, allowed: Any) -> Any:
    try:
        return kind(text)
    except ValueError:
        raise UsageError(
            f"{flag} must be one of {', '.join(str(a) for a in allowed)}, got {text!r}",
            value=text,
        ) from None


# ── JSON ─────────────────────────────────────────────────────────────────────


def _refusal(error: PortableError | None) -> dict[str, Any] | None:
    return error.to_dict() if error is not None else None


def _drawdown(found: Drawdown | None) -> dict[str, Any] | None:
    if found is None:
        return None
    return {
        "depth": found.depth,
        "peak": found.peak.isoformat() if found.peak else None,
        "trough": found.trough.isoformat() if found.trough else None,
        "recovery": found.recovery.isoformat() if found.recovery else None,
        "periodicity": str(found.periodicity),
        "points": found.points,
    }


def _side(side: Side) -> dict[str, Any]:
    return {
        "deviation": side.deviation,
        "deviation_refusal": _refusal(side.deviation_refusal),
        "drawdown": _drawdown(side.drawdown),
        "drawdown_refusal": _refusal(side.drawdown_refusal),
        "sharpe": side.sharpe,
        "sharpe_refusal": _refusal(side.sharpe_refusal),
        "downside_deviation": side.downside_deviation,
        "downside_deviation_refusal": _refusal(side.downside_deviation_refusal),
        "sortino": side.sortino,
        "sortino_refusal": _refusal(side.sortino_refusal),
        "annualized_return": side.annualized_return,
        "calmar": side.calmar,
        "calmar_refusal": _refusal(side.calmar_refusal),
    }


def _relative(found: Relative) -> dict[str, Any]:
    return {
        "tracking_error": found.tracking_error,
        "tracking_error_refusal": _refusal(found.tracking_error_refusal),
        "active_annualized": found.active_annualized,
        "information_ratio": found.information_ratio,
        "information_ratio_refusal": _refusal(found.information_ratio_refusal),
        "up_capture": found.up_capture,
        "up_capture_refusal": _refusal(found.up_capture_refusal),
        "down_capture": found.down_capture,
        "down_capture_refusal": _refusal(found.down_capture_refusal),
        "up_months": found.up_months,
        "down_months": found.down_months,
        "flat_months": found.flat_months,
        "beta": found.beta,
        "beta_refusal": _refusal(found.beta_refusal),
        "jensens_alpha": found.jensens_alpha,
        "jensens_alpha_refusal": _refusal(found.jensens_alpha_refusal),
        "treynor": found.treynor,
        "treynor_refusal": _refusal(found.treynor_refusal),
        "m_squared": found.m_squared,
        "m_squared_refusal": _refusal(found.m_squared_refusal),
        "benchmark_m_squared": found.benchmark_m_squared,
    }


def _row_data(row: RiskRow) -> dict[str, Any]:
    return {
        "label": row.label,
        "as_of": row.as_of.isoformat(),
        "is_annual_period_end": row.is_annual,
        "from": row.first.isoformat(),
        "months_counted": row.months_counted,
        "is_estimated": row.is_estimated,
        "portfolio": _side(row.portfolio),
        "benchmark": _side(row.benchmark),
        "disclosure": row.disclosure,
        "relative": _relative(row.relative),
    }


def _data(report: RiskReport) -> dict[str, Any]:
    since = report.since_inception
    return {
        "level": str(report.level),
        "account": report.account,
        "through": report.through.isoformat(),
        "basis": str(report.basis),
        "method": "twr",
        "flow_timing": FLOW_TIMING,
        "fiscal_year_end": str(report.fiscal_year_end),
        "deviation": {
            "statistic": "sample",
            "periodicity": str(Periodicity.MONTHLY),
            "months": MONTHS,
            "annualized_by": "sqrt(12)",
        },
        "sharpe": {
            "excess_over": "risk_free_rate",
            "deviation_of": "excess_returns",
            "statistic": "sample",
            "annualized_by": "sqrt(12)",
        },
        "relative": {
            "requires": "a benchmark beside every month, never Cash (0%)",
            "active_return": "portfolio less benchmark, arithmetic, monthly",
            "tracking_error": "sample deviation of the active returns, annualized by sqrt(12)",
            "information_ratio": "annualized active return over the tracking error",
            "capture": (
                "annualized geometric mean over the benchmark's up or down months, "
                "portfolio over benchmark (Morningstar)"
            ),
        },
        "risk_adjusted": {
            "excess_over": "risk_free_rate, month by month",
            "sortino": (
                "12 x the mean monthly excess return over the downside deviation; the "
                "minimum acceptable return is the risk-free rate"
            ),
            "downside_deviation": (
                "sqrt(12) x sqrt(sum of min(excess, 0)^2 / months), over every month"
            ),
            "calmar": (
                "the row's return annualized by anniversary, over the size of the row's "
                "maximum drawdown at drawdown_periodicity"
            ),
            "beta": "least-squares slope of portfolio excess returns on benchmark excess",
            "jensens_alpha": "the regression's intercept x 12, arithmetic",
            "treynor": "12 x the mean monthly excess return over beta; refused at beta <= 0",
            "m_squared": (
                "12 x the mean risk-free return + Sharpe x the benchmark's excess-return "
                "deviation x sqrt(12); arithmetic, annualized"
            ),
        },
        "risk_free": [
            {
                "effective_from": rf.effective_from.isoformat(),
                "name": rf.series.name,
                "description": rf.series.description,
                "source": rf.series.source,
                "reason": rf.reason,
            }
            for rf in report.risk_free
        ],
        "risk_free_disclosures": list(report.risk_free_disclosures),
        "drawdown_periodicity": str(report.drawdown_periodicity),
        "rows": [_row_data(row) for row in report.rows],
        "since_inception": (
            None
            if since is None
            else {
                "from": since.first.isoformat(),
                "to": since.last.isoformat(),
                "is_estimated": since.is_estimated,
                "portfolio": _drawdown(since.portfolio),
                "portfolio_refusal": _refusal(since.portfolio_refusal),
                "benchmark": _drawdown(since.benchmark),
                "benchmark_refusal": _refusal(since.benchmark_refusal),
            }
        ),
        "months": [
            {
                "from": month.first.isoformat(),
                "to": month.last.isoformat(),
                "counts": month.counts,
                "why_not": None if month.counts else month.why_not,
                "partial": list(month.partial),
                "return": (
                    month.result.return_for(report.basis) if month.result is not None else None
                ),
                "is_estimated": month.result.is_estimated
                if month.result is not None
                else False,
                "benchmark_return": (
                    month.benchmark.value if month.benchmark is not None else None
                ),
            }
            for month in report.months
        ],
        "benchmark_disclosures": list(report.benchmark_disclosures),
    }


# ── the table ────────────────────────────────────────────────────────────────


def _render(report: RiskReport, *, portfolio: str | None) -> CommandResult:
    notes: list[str] = []

    def mark(text: str) -> str:
        notes.append(text)
        return f" [{len(notes)}]"

    rows: list[dict[str, Any]] = []
    for row in report.rows:
        label = row.label
        if row.is_estimated:
            label += mark(f"{row.label}: ESTIMATED, over at least one carried price.")
        why = row.portfolio.deviation_refusal
        if why is not None:
            label += mark(f"{row.label}: {why.message}.")
        bench = row.benchmark.deviation_refusal
        if bench is not None and why is None and bench.code != "PT-E-BENCHMARK-PORTFOLIO-ONLY":
            label += mark(f"{row.label}, no benchmark figure: {bench.message}.")
        sharpe = row.portfolio.sharpe_refusal
        if why is None and sharpe is not None and sharpe.code != "PT-E-RISK-NO-RISK-FREE":
            label += mark(f"{row.label}, no Sharpe ratio: {sharpe.message}.")
        if why is None:
            label += "".join(mark(text) for text in _adjusted_marks(row))
        if row.portfolio.drawdown is not None:
            label += mark(f"{row.label}: {_drawdown_text(row.portfolio.drawdown)}")
        if why is None:
            label += "".join(mark(text) for text in _relative_marks(row))
        rows.append(
            {
                "period": label,
                "as_of": row.as_of,
                "months": row.months_counted,
                "deviation": row.portfolio.deviation,
                "benchmark_deviation": row.benchmark.deviation,
                "sharpe": row.portfolio.sharpe,
                "benchmark_sharpe": row.benchmark.sharpe,
                "drawdown": _depth(row.portfolio.drawdown),
                "benchmark_drawdown": _depth(row.benchmark.drawdown),
                "tracking_error": row.relative.tracking_error,
                "information_ratio": row.relative.information_ratio,
                "up_capture": row.relative.up_capture,
                "down_capture": row.relative.down_capture,
                "sortino": row.portfolio.sortino,
                "benchmark_sortino": row.benchmark.sortino,
                "downside_deviation": row.portfolio.downside_deviation,
                "calmar": row.portfolio.calmar,
                "benchmark_calmar": row.benchmark.calmar,
                "beta": row.relative.beta,
                "jensens_alpha": row.relative.jensens_alpha,
                "treynor": row.relative.treynor,
                "m_squared": row.relative.m_squared,
            }
        )
    since = report.since_inception
    if since is not None:
        label = "Since inception"
        if since.portfolio_refusal is not None:
            label += mark(f"Since inception: {since.portfolio_refusal.message}.")
        elif since.portfolio is not None:
            label += mark(
                f"Since inception, {since.first.isoformat()} to {since.last.isoformat()}: "
                f"{_drawdown_text(since.portfolio)} The standard deviation and the "
                "Sharpe ratio are three-year figures only."
            )
        rows.append(
            {
                "period": label,
                "as_of": since.last,
                "months": None,
                "deviation": None,
                "benchmark_deviation": None,
                "sharpe": None,
                "benchmark_sharpe": None,
                "drawdown": _depth(since.portfolio),
                "benchmark_drawdown": _depth(since.benchmark),
                "tracking_error": None,
                "information_ratio": None,
                "up_capture": None,
                "down_capture": None,
                **dict.fromkeys(_ADJUSTED_COLUMNS),
            }
        )

    scope = report.account or "portfolio"
    return CommandResult(
        command="risk",
        table=Table(
            columns=(
                Column("period", "Period", ColumnKind.TEXT),
                Column("as_of", "As of", ColumnKind.DATE),
                Column("months", "Months", ColumnKind.INTEGER),
                Column("deviation", "Std dev, 3 yr", ColumnKind.RATE),
                Column("benchmark_deviation", "Benchmark std dev", ColumnKind.RATE),
                Column("sharpe", "Sharpe", ColumnKind.RATIO),
                Column("benchmark_sharpe", "Benchmark Sharpe", ColumnKind.RATIO),
                Column("drawdown", "Max drawdown", ColumnKind.RATE),
                Column("benchmark_drawdown", "Benchmark max drawdown", ColumnKind.RATE),
                Column("tracking_error", "Tracking error", ColumnKind.RATE),
                Column("information_ratio", "Info ratio", ColumnKind.RATIO),
                Column("up_capture", "Up capture", ColumnKind.RATIO),
                Column("down_capture", "Down capture", ColumnKind.RATIO),
                Column("sortino", "Sortino", ColumnKind.RATIO),
                Column("benchmark_sortino", "Benchmark Sortino", ColumnKind.RATIO),
                Column("downside_deviation", "Downside dev", ColumnKind.RATE),
                Column("calmar", "Calmar", ColumnKind.RATIO),
                Column("benchmark_calmar", "Benchmark Calmar", ColumnKind.RATIO),
                Column("beta", "Beta", ColumnKind.RATIO),
                Column("jensens_alpha", "Jensen's alpha", ColumnKind.RATE),
                Column("treynor", "Treynor", ColumnKind.RATE),
                Column("m_squared", "M2", ColumnKind.RATE),
            ),
            rows=tuple(rows),
            title=(
                (
                    "ESTIMATED where marked: risk figures"
                    if _estimated(report)
                    else "Risk figures"
                )
                + f", {scope}, {BASIS_LABELS[report.basis].lower()}, through "
                f"{report.through.isoformat()}"
            ),
            footnotes=(
                *_general_notes(report),
                *(f"[{n}] {t}" for n, t in enumerate(notes, 1)),
            ),
        ),
        data=_data(report),
        warnings=tuple(row.disclosure for row in report.rows if row.disclosure),
        as_of=report.through,
        portfolio=portfolio,
        disclaimer=GIPS_DISCLAIMER,
        schema_ref="risk-1.2.json",
        human_data=False,
    )


def _relative_marks(row: RiskRow) -> list[str]:
    """Why a relative figure is missing, once per distinct reason. ADR 0054."""
    found = row.relative
    reasons = [
        ("no relative figures", found.tracking_error_refusal),
        ("no information ratio", found.information_ratio_refusal),
        ("no up capture", found.up_capture_refusal),
        ("no down capture", found.down_capture_refusal),
        ("no beta or alpha", found.beta_refusal),
        ("no Treynor ratio", found.treynor_refusal),
        ("no M2", found.m_squared_refusal),
    ]
    marks: list[str] = []
    seen: set[str] = set()
    for what, refusal in reasons:
        if refusal is None or refusal.code in _SAID_ELSEWHERE:
            continue
        if refusal.message in seen:
            continue
        seen.add(refusal.message)
        marks.append(f"{row.label}, {what}: {refusal.message}.")
    return marks


#: Refusals a general note already explains, so no row marks them.
_SAID_ELSEWHERE = frozenset({"PT-E-BENCHMARK-PORTFOLIO-ONLY", "PT-E-RISK-NO-RISK-FREE"})

#: The ADR 0065 columns, empty on the since-inception row.
_ADJUSTED_COLUMNS = (
    "sortino", "benchmark_sortino", "downside_deviation", "calmar", "benchmark_calmar",
    "beta", "jensens_alpha", "treynor", "m_squared",
)  # fmt: skip


def _adjusted_marks(row: RiskRow) -> list[str]:
    """Why a side's Sortino or Calmar ratio is missing, for a reason of its own."""
    marks: list[str] = []
    for what, refusal in (
        ("no Sortino ratio", row.portfolio.sortino_refusal),
        ("no Calmar ratio", row.portfolio.calmar_refusal),
        ("no benchmark Sortino ratio", row.benchmark.sortino_refusal),
        ("no benchmark Calmar ratio", row.benchmark.calmar_refusal),
    ):
        if refusal is not None and refusal.code in {
            "PT-E-RISK-SORTINO-UNDEFINED",
            "PT-E-RISK-CALMAR-UNDEFINED",
        }:
            marks.append(f"{row.label}, {what}: {refusal.message}.")
    return marks


def _estimated(report: RiskReport) -> bool:
    since = report.since_inception
    return any(row.is_estimated for row in report.rows) or (
        since is not None and since.is_estimated
    )


def _depth(found: Drawdown | None) -> Any:
    return found.depth if found is not None else None


def _drawdown_text(found: Drawdown) -> str:
    if found.peak is None or found.trough is None:
        return "no fall from a peak."
    recovered = (
        f"recovered {found.recovery.isoformat()}"
        if found.recovery is not None
        else "not recovered"
    )
    return (
        f"the largest fall ran from the {found.peak.isoformat()} peak to the "
        f"{found.trough.isoformat()} trough, {recovered}."
    )


def _general_notes(report: RiskReport) -> list[str]:
    basis = BASIS_LABELS[report.basis]
    notes = [
        f"Every figure is computed at {basis.lower()} (PORT-GIPS-F04).",
        DEVIATION_NOTE,
    ]
    if report.drawdown_periodicity is Periodicity.MONTHLY:
        notes.append(
            "Maximum drawdown: from month-end closes, the largest fall of the cumulative "
            "return from a peak to a later trough, over each row's 36 months and since "
            "inception. The benchmark's is read at the same closes."
        )
    else:
        notes.append(
            "Maximum drawdown: at every day the portfolio was valued, not every trading "
            "day, the largest fall of the cumulative return from a peak to a later "
            "trough. The benchmark's is read at the same days. The standard deviation "
            "is monthly whatever --drawdown says."
        )
    notes.append(SHARPE_NOTE)
    notes.extend(report.risk_free_disclosures)
    notes.append(ADJUSTED_NOTE)
    notes.append(RELATIVE_NOTE)
    notes.append(CAPM_NOTE)
    refused = [
        side.deviation_refusal
        for row in report.rows
        for side in (row.benchmark,)
        if side.deviation_refusal is not None
    ]
    if any(r.code == "PT-E-BENCHMARK-PORTFOLIO-ONLY" for r in refused):
        notes.append(
            "No benchmark figures: a benchmark is assigned to the portfolio, not to an account."
        )
    notes.extend(row.disclosure for row in report.rows if row.disclosure)
    notes.extend(report.benchmark_disclosures)
    notes.append(
        "Every month's return, and why each month did or did not count, is in --format json."
    )
    return notes
