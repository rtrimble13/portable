"""What `po` optimizes: a book of weights, read from a `.bmk` or a `.port`. ADR 0061 §2.

Frozen, with no I/O: :mod:`portable_core.services.optimization_inputs` reads
one from a file. A book says what its file could answer, so that a request
the file cannot answer -- tax from a `.bmk` -- is refused with its reason
rather than met with a plausible default.
"""

from __future__ import annotations

import enum
import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from portable_core.decimals import money_context
from portable_core.domain.base import check_decimal_fields
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT

__all__ = ["CASH", "Book", "BookLine", "BookSource", "Need"]

#: The label of a `.port`'s cash, every account's, as one line.
CASH = "cash"


class BookSource(enum.StrEnum):
    """Which kind of file a book was read from."""

    #: A custom-weighted index's declared membership: weights alone.
    INDEX = "bmk"
    #: A portfolio's holdings at a date, valued as a snapshot values them.
    PORTFOLIO = "port"


class Need(enum.StrEnum):
    """What an optimization may ask of a book beyond its weights."""

    LOTS = "lots"
    ACCOUNTS = "accounts"
    TAX = "tax"
    TRADES = "trades"
    WHOLE_SHARES = "whole_shares"


@dataclass(frozen=True, slots=True)
class BookLine:
    """One asset of a book and its weight."""

    #: How the asset is named in every estimate: the symbol, or ``cash``.
    label: str
    weight: Decimal
    #: The `.bmk`'s id for the security, when the book is an index's.
    security_id: int | None = None
    #: The `.port`'s instrument, when the book is a portfolio's.
    instrument_id: int | None = None
    #: fafnir's id for the security, when the `.port`'s instrument records one:
    #: what a portfolio's line is matched to a `.bmk`'s security by.
    fafnir_sid: int | None = None
    #: What the line is worth: a `.port`'s, None for a `.bmk`'s.
    market_value: Decimal | None = None

    def __post_init__(self) -> None:
        check_decimal_fields(self)

    @property
    def is_cash(self) -> bool:
        """Cash: an asset whose price never moves, never dropped from a book."""
        return self.label == CASH and self.security_id is None and self.instrument_id is None


@dataclass(frozen=True, slots=True)
class Book:
    """Weights by asset on a date, and what the file they came from can answer."""

    source: BookSource
    #: The index's or the portfolio's name.
    name: str
    as_of: date
    lines: tuple[BookLine, ...]
    #: Under a `.port`, the total the weights are shares of.
    total_market_value: Decimal | None = None

    def __post_init__(self) -> None:
        check_decimal_fields(self)
        labels = [line.label for line in self.lines]
        if len(set(labels)) != len(labels):
            raise ValueError("a book names each asset once")

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(line.label for line in self.lines)

    @property
    def weights(self) -> dict[str, Decimal]:
        return {line.label: line.weight for line in self.lines}

    def digest(self) -> str:
        """A SHA-256 of the book: its source, name, date and every weight, in order."""
        lines = [
            f"source={self.source}",
            f"name={self.name}",
            f"as_of={self.as_of.isoformat()}",
        ]
        lines += [f"{line.label}={line.weight}" for line in self.lines]
        return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()

    @property
    def total_weight(self) -> Decimal:
        with money_context():
            return sum((line.weight for line in self.lines), Decimal(0))

    def require(self, need: Need) -> None:
        """Refuse *need* when the book's file cannot answer it. ADR 0061 §2.

        A `.bmk` holds weights alone: no accounts, no lots, no basis, no tax
        status, no quantities. A `.port` holds all of them, and `po propose`
        reads them from its ledger (issue #15).
        """
        if self.source is BookSource.INDEX:
            raise ValidationError(
                f"{self.name} is a .bmk: it holds weights alone, with no lots, accounts, "
                f"tax status or quantities, so it cannot answer a request for {need}",
                code=E_OPT_INPUT,
                remedy=(
                    "Optimize the .port that holds the assets for trades, lots, accounts and "
                    "tax. A .bmk gives a target allocation only (ADR 0061 §2)."
                ),
                need=str(need),
                book=self.name,
            )
