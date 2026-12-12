"""Black-Litterman's inputs for `po`: the views file, and the weights the prior is read from.

Issue #90, part 3. A views file is TOML, one ``[[view]]`` table per view:

.. code-block:: toml

    [[view]]
    kind = "absolute"
    asset = "VTI"
    return = 0.065          # annualized, in excess of the riskless rate
    confidence = 0.5        # optional: Idzorek's; without it, He and Litterman's
    source = "house CMA, November"
    date = 2025-11-28

    [[view]]
    kind = "relative"
    weights = { VTI = 1, BND = -1 }
    return = 0.03
    source = "the owner"
    date = 2025-11-28

Every number is read as `Decimal`, every key must be known, and nothing has a
default but the confidence, whose absence is itself the choice of He and
Litterman's variance. A view's return is on the equilibrium's basis:
annualized and in excess of the riskless rate.

The prior is named, never defaulted: ``book``, the book's own weights, or a
`.bmk`, whose weights are a custom index's declared membership or another
index's built composition on the date (:func:`index_weights`). Its assets
extend the book at weight 0, as a tracking-error benchmark's do, and the file
is recorded with its SHA-256.
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from portable_core.domain.book import Book
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.black_litterman import View, ViewKind
from portable_core.services.optimization_constraints import read_index

__all__ = ["BOOK", "Prior", "ViewsFile", "book_prior", "read_prior", "read_views"]

#: The word ``--prior`` takes for the book's own weights.
BOOK: Final = "book"

_KEYS: Final = {
    ViewKind.ABSOLUTE: {"kind", "asset", "return", "confidence", "source", "date"},
    ViewKind.RELATIVE: {"kind", "weights", "return", "confidence", "source", "date"},
}


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


@dataclass(frozen=True, slots=True)
class ViewsFile:
    """The views, as written, and the file they were read from."""

    views: tuple[View, ...]
    name: str
    sha256: str

    @property
    def source(self) -> str:
        return f"file {self.name}, sha256 {self.sha256}"


@dataclass(frozen=True, slots=True)
class Prior:
    """The weights the equilibrium ``pi = delta Sigma w`` is read from."""

    #: ``book``, or ``index`` for a `.bmk`.
    kind: str
    #: Where the weights came from, as said in the output.
    source: str
    weights: Mapping[str, Decimal]
    #: The `.bmk`'s name, file name and SHA-256; None for the book.
    index: str | None = None
    file: str | None = None
    sha256: str | None = None

    @property
    def described(self) -> str:
        """The source, with the file's hash: what the posterior's provenance records."""
        return self.source if self.sha256 is None else f"{self.source}; sha256 {self.sha256}"


def book_prior(book: Book) -> Prior:
    """The book's own weights on its date."""
    return Prior(
        kind=BOOK,
        source=f"the book's own weights on {book.as_of.isoformat()}",
        weights=book.weights,
    )


def read_prior(path: Path, on: date) -> Prior:
    """A `.bmk`'s weights on *on*, with the file's SHA-256."""
    weights, source, name, _ = read_index(path, on)
    return Prior(
        kind="index",
        source=source,
        weights=weights,
        index=name,
        file=path.name,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )


def _number(value: Any, where: str, path: Path) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise _refuse(
            f"{path}: {where} is {value!r}, not a number",
            remedy="Write the number bare: return = 0.065.",
        )
    return Decimal(value)


def _text(value: Any, where: str, path: Path) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _refuse(f"{path}: {where} is not text", remedy='Write it quoted: "VTI".')
    return value.strip()


def _view(table: Any, number: int, path: Path) -> View:
    where = f"view {number}"
    if not isinstance(table, dict):
        raise _refuse(f"{path}: {where} is not a table", remedy="Write each as [[view]].")
    raw_kind = table.get("kind")
    try:
        kind = ViewKind(str(raw_kind))
    except ValueError as exc:
        raise _refuse(
            f"{path}: {where} has the kind {raw_kind!r}",
            remedy='kind = "absolute" or "relative"; it has no default.',
        ) from exc
    unknown = sorted(set(table) - _KEYS[kind])
    if unknown:
        raise _refuse(
            f"{path}: {where} has {', '.join(unknown)}, which an {kind} view does not know",
            remedy=f"An {kind} view takes {', '.join(sorted(_KEYS[kind]))}. "
            "Nothing unknown is ignored.",
            unknown=unknown,
        )
    missing = sorted((_KEYS[kind] - {"confidence"}) - set(table))
    if missing:
        raise _refuse(
            f"{path}: {where} states no {', '.join(missing)}",
            remedy="Each view states its return, its source and its date; only the "
            "confidence may be left out.",
        )
    if kind is ViewKind.ABSOLUTE:
        weights: tuple[tuple[str, Decimal], ...] = (
            (_text(table["asset"], f"{where}.asset", path), Decimal(1)),
        )
    else:
        found = table["weights"]
        if not isinstance(found, dict):
            raise _refuse(
                f"{path}: {where}.weights is not a table",
                remedy="weights = { VTI = 1, BND = -1 }",
            )
        weights = tuple(
            (str(k), _number(v, f"{where}.weights.{k}", path)) for k, v in found.items()
        )
    on = table["date"]
    # A TOML datetime is a date too; a view is dated by a day, not a moment.
    if not isinstance(on, date) or isinstance(on, datetime):
        raise _refuse(
            f"{path}: {where}.date is {on!r}, not a date",
            remedy="Write it bare: date = 2025-11-28.",
        )
    return View(
        kind=kind,
        weights=weights,
        value=_number(table["return"], f"{where}.return", path),
        confidence=None
        if "confidence" not in table
        else _number(table["confidence"], f"{where}.confidence", path),
        source=_text(table["source"], f"{where}.source", path),
        on=on,
    )


def read_views(path: Path) -> ViewsFile:
    """*path*, read as a views file: every number a `Decimal`, every key known.

    Whether each view's assets are in the book, its weights well formed, its
    confidence in (0, 1] and its date on or before the book's is checked when
    the posterior is computed, against the book as extended.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _refuse(
            f"{path} cannot be read: {exc.strerror}", remedy="Check the path."
        ) from exc
    try:
        document = tomllib.loads(raw.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise _refuse(f"{path} is not valid TOML: {exc}", remedy="Correct the file.") from exc
    unknown = sorted(set(document) - {"view"})
    if unknown:
        raise _refuse(
            f"{path} has {', '.join(unknown)}, which a views file does not know",
            remedy="A views file is [[view]] tables and nothing else.",
            unknown=unknown,
        )
    tables = document.get("view", [])
    if not isinstance(tables, list):
        raise _refuse(f"{path}: view is not a list of tables", remedy="Write each as [[view]].")
    if not tables:
        raise _refuse(
            f"{path} states no view",
            remedy="Black-Litterman with no views is the equilibrium: say so with "
            "--expected equilibrium, or state a view.",
        )
    views = tuple(_view(table, n, path) for n, table in enumerate(tables, start=1))
    return ViewsFile(views=views, name=path.name, sha256=hashlib.sha256(raw).hexdigest())
