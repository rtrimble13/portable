"""The benchmark and active return beside a portfolio's return, as `pert` shows them.

ADR 0050, phase 3, decisions 5 and 7. The arithmetic is in
:mod:`portable_core.services.benchmarks`. This is how it is labelled.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any, Final

from portable_core.formatters import ReturnValue
from portable_core.services.benchmarks import BenchmarkReturn, active_return

__all__ = [
    "ACTIVE_NOTE",
    "active_value",
    "benchmark_data",
    "benchmark_value",
]

#: A benchmark's return is an index's, at its one basis: total return.
_METHOD: Final = "index"
_BASIS: Final = "total_return"

ACTIVE_NOTE: Final = (
    "Active return is the portfolio's return less the benchmark's, arithmetic, at each "
    "basis. Annualized, it is the difference of the two annualized returns. The "
    "benchmark is an index: theoretical, set beside the portfolio's returns and never "
    "linked onto them."
)


def benchmark_value(
    benchmark: BenchmarkReturn, value: Decimal, *, annualized: bool = False
) -> ReturnValue:
    """The benchmark's return over the same period as the portfolio's."""
    return ReturnValue(
        value=value,
        method=_METHOD,
        basis=_BASIS,
        period_start=benchmark.after,
        period_end=benchmark.through,
        is_annualized=annualized,
        label=benchmark.label,
    )


def active_value(portfolio: ReturnValue, benchmark: Decimal) -> ReturnValue:
    """*portfolio* less *benchmark*, labelled with the portfolio's basis and period.

    It is supplemental or estimated exactly when the portfolio's return is.
    """
    return replace(
        portfolio,
        value=active_return(portfolio.value, benchmark),
        method="active",
        label=f"{portfolio.label}, active" if portfolio.label else "active",
    )


def benchmark_data(benchmark: BenchmarkReturn) -> dict[str, Any]:
    """The benchmark beside one return, for JSON: what it is, and what it was made from."""
    return {
        "label": benchmark.label or None,
        "return": (
            benchmark_value(benchmark, benchmark.value) if benchmark.value is not None else None
        ),
        "segments": [
            {
                "benchmark": segment.benchmark.name,
                "is_default": segment.is_default,
                "from": segment.first.isoformat(),
                "to": segment.last.isoformat(),
                "start_level": _level(segment.start),
                "end_level": _level(segment.end),
                "return": segment.value,
            }
            for segment in benchmark.segments
        ],
        "refusal": benchmark.refusal.to_dict() if benchmark.refusal is not None else None,
    }


def _level(read: tuple[Any, Decimal] | None) -> dict[str, Any] | None:
    if read is None:
        return None
    on, level = read
    return {"date": on.isoformat(), "level": level}
