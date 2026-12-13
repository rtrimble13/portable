"""What `risky`'s commands share: parsing a choice or a number, and opening the book.

The book is read as `po` reads it (ADR 0067 §2): a custom `.bmk`'s declared
weights, or a `.port`'s holdings valued at the date asked for. Its history is
read from a `.bmk`: the book's own by default, and named with ``--history``
for a `.port`, which holds no market history of its own.

Services, and numpy with them, are imported inside the functions, so
`risky --help` imports neither.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from portable_core.errors import UsageError
from portable_risky import state

if TYPE_CHECKING:
    from portable_core.domain.book import Book
    from portable_core.persistence.index_repositories import IndexRepositories

__all__ = ["Opened", "choice", "confidences", "number", "open_book"]


def choice[E](kind: type[E], text: str, flag: str) -> E:
    """*text* as a member of the enum *kind*, or a usage error naming every member."""
    try:
        return kind(text)  # type: ignore[call-arg]
    except ValueError:
        allowed = ", ".join(str(k) for k in kind)  # type: ignore[attr-defined]
        raise UsageError(f"{flag} must be one of {allowed}, got {text!r}", value=text) from None


def number(text: str | None, flag: str) -> Decimal | None:
    """*text* as a `Decimal`, or None when the flag was not given."""
    if text is None:
        return None
    try:
        found = Decimal(text)
    except ArithmeticError:
        raise UsageError(f"{flag} must be a number, got {text!r}", value=text) from None
    if not found.is_finite():
        raise UsageError(f"{flag} must be a finite number, got {text!r}", value=text)
    return found


def confidences(texts: list[str] | None, default: Decimal) -> tuple[tuple[Decimal, ...], bool]:
    """Each ``--confidence``, in the order given, or *default* alone; and whether it was."""
    if not texts:
        return (default,), True
    found = []
    for text in texts:
        value = number(text, "--confidence")
        assert value is not None
        if not Decimal(0) < value < Decimal(1):
            raise UsageError(
                f"--confidence must be strictly between 0 and 1, got {text!r}",
                remedy="State it as a fraction: 95% is 0.95.",
                value=text,
            )
        if value in found:
            raise UsageError(f"--confidence {text} is given twice", value=text)
        found.append(value)
    return tuple(found), False


@dataclass(frozen=True, slots=True)
class Opened:
    """The book on its date, the history's `.bmk`, and how to read the book on another date."""

    #: None when the command asked for no book on the as-of date.
    book: Book | None
    history: IndexRepositories
    #: The book as it was held at the end of a past date: a `.port`'s holdings
    #: rolled back (ADR 0021), or a `.bmk`'s membership in force.
    book_at: Callable[[date], Book]
    name: str


def open_book(history: Path | None, on: date, *, read_today: bool = True) -> Opened:
    """Open the book named by ``--port`` or ``--bmk``, and the `.bmk` its history is in.

    With *read_today* False the book at *on* is not read: a backtest reads
    only the books held before each period it tests.
    """
    from portable_core.services import ex_ante_risk
    from portable_core.services.optimization_inputs import book_from_index, book_from_portfolio

    kind, path = state.book_file()
    if kind == "bmk":
        index = state.open_index_file(path)
        source = state.open_index_file(history) if history else index

        def from_index(day: date) -> Book:
            return book_from_index(index, day)

        name = index.index_meta().index_name
        return Opened(
            book=from_index(on) if read_today else None,
            history=source,
            book_at=from_index,
            name=name,
        )
    if history is None:
        raise UsageError(
            "a .port's returns are read from a .bmk that holds its securities",
            remedy="Name it with --history FILE.bmk.",
        )
    ctx = state.open_portfolio()
    repos = ctx.require_portfolio()
    name = ctx.portfolio_name() or path.stem
    tolerance = int(ctx.config.get("staleness_tolerance_days", 5))

    def from_portfolio(day: date) -> Book:
        found = book_from_portfolio(repos, day, name=name, staleness_tolerance_days=tolerance)
        ex_ante_risk.check_instruments(found, repos)
        return found

    return Opened(
        book=from_portfolio(on) if read_today else None,
        history=state.open_index_file(history),
        book_at=from_portfolio,
        name=name,
    )
