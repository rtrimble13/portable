"""What `spend` reads: a spending plan, stated in a TOML file beside the `.port`. ADR 0068.

Frozen, with no I/O: :mod:`portable_core.services.spending_plan` reads one
from a file, and :mod:`portable_core.services.decumulation` computes the
year's budget from it. Every number is a `Decimal`, read from the file's own
text.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from portable_core.domain.base import check_decimal_fields

__all__ = ["RateBasis", "RateForm", "RateStatement", "SpendingPlan", "WeightShape"]


class RateBasis(enum.StrEnum):
    """Whether a stated rate is before or after inflation."""

    REAL = "real"
    NOMINAL = "nominal"


class RateForm(enum.StrEnum):
    """Whether a stated rate is a compound (geometric) or an average (arithmetic) one."""

    GEOMETRIC = "geometric"
    ARITHMETIC = "arithmetic"


class WeightShape(enum.StrEnum):
    """How the plan weighs each year's spending against the others (ADR 0068 §3)."""

    #: The same weight every year: the annuity-due payment.
    CONSTANT = "constant"
    #: One weight per plan year, written in the file.
    STATED = "stated"


@dataclass(frozen=True, slots=True)
class RateStatement:
    """``d`` as the plan states it, with its source. ADR 0068 §5: there is no default."""

    value: Decimal
    source: str
    basis: RateBasis
    form: RateForm
    #: The inflation a nominal rate is deflated by; None for a real one.
    inflation: Decimal | None = None
    #: The annual volatility an arithmetic rate is compounded at; None for a
    #: geometric one.
    volatility: Decimal | None = None

    def __post_init__(self) -> None:
        check_decimal_fields(self)


@dataclass(frozen=True, slots=True)
class SpendingPlan:
    """A spending plan, read and checked, before anything is valued."""

    #: The file it was read from, and the SHA-256 of its bytes.
    source: Path
    sha256: str
    name: str | None
    #: The first day of plan year 1.
    start: date
    #: T: the final plan year, when the sleeve is spent.
    years: int
    rate: RateStatement
    shape: WeightShape
    #: w_1 .. w_T, one per plan year, every one positive.
    weights: tuple[Decimal, ...]
    #: The classes whose holdings make up the sleeve, and those of the ladder.
    sleeve_classes: tuple[str, ...]
    ladder_classes: tuple[str, ...]
    #: Held out of the sleeve, in the dollars of ``dollars_of``.
    reserve: Decimal
    #: The date whose dollars the reserve and the ladder's cash flows are in;
    #: None when the plan states no amount that needs one.
    dollars_of: date | None
    #: The ladder's real cash flow in each plan year, 1 to T, in the dollars of
    #: ``dollars_of``; None when the plan holds no ladder.
    ladder_cash_flows: tuple[Decimal, ...] | None
    #: `po`'s target for the sleeve, a `.bmk`, recorded by its hash.
    target: Path | None = None
    #: The hash the plan expects the target to have, when it states one.
    target_sha256: str | None = None

    def __post_init__(self) -> None:
        # check_decimal_fields reads annotations as text, and a tuple of
        # Decimals is not a Decimal: each is checked here instead.
        figures = [self.reserve, *self.weights, *(self.ladder_cash_flows or ())]
        if any(not isinstance(figure, Decimal) for figure in figures):
            raise TypeError("a spending plan's figures are Decimal (CLAUDE.md invariant 1)")
        if len(self.weights) != self.years:
            raise ValueError("a plan has one weight per year")
        if self.ladder_cash_flows is not None and len(self.ladder_cash_flows) != self.years:
            raise ValueError("a ladder has one cash flow per year")
