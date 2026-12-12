"""`po optimize`'s target, written back to a custom `.bmk` as a dated reconstitution.

Issue #18, ADR 0061 §7. The solver's weights are quantized to 1e-10; a
`.bmk`'s declared weights are stated to a precision a person reads, 0.0001 by
default, and must sum to exactly 1 (`index_definition.reconstitute`). Rounding
each weight on its own does not sum to 1, so the weights are apportioned by
largest remainder (:func:`portable_core.decimals.allocate`), ties broken by
asset name. A weight that rounds to nothing leaves the membership. What
dropped, and the largest move from the solver's weight, are reported.

The write adds one membership after the file's latest one, from a stated
date's close, and never rewrites what is there: a target is history the file
keeps, and the index carries it forward only when `bmk build` is run. The
reconstitution's note records why, and the hashes of everything that produced
the target, so the row says where it came from without the `po` output.

What is written stays theoretical (``PORT-GIPS-J04``): a `.bmk` is an index,
never linked onto a portfolio's own returns (ADR 0050).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from portable_core.decimals import WEIGHT_QUANTUM, allocate, money_context
from portable_core.domain.book import BookLine
from portable_core.domain.index import Member, SyntheticSecurity, Weighting
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.program import FEASIBILITY_TOLERANCE
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.services import index_definition
from portable_core.services.optimization import Optimization

__all__ = [
    "COARSEST_PRECISION",
    "DEFAULT_PRECISION",
    "Apportioned",
    "Apportionment",
    "WriteBack",
    "WrittenMember",
    "apportion",
    "check_precision",
    "write_back",
]

#: The owner's choice for #18: a basis point of weight.
DEFAULT_PRECISION: Final = Decimal("0.0001")
#: The coarsest precision a weight is written to: a whole percent.
COARSEST_PRECISION: Final = Decimal("0.01")
#: How far the solver's weights may sum from 1 and still be written. The
#: budget row holds to FEASIBILITY_TOLERANCE; each weight's quantization to
#: 1e-10 adds at most half of that, so a sum further off than this is not the
#: solver's rounding and is refused rather than spread across the members.
SUM_TOLERANCE: Final = Decimal("1E-6")

_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


# ── apportionment ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Apportioned:
    """One asset's weight as the solver found it and as it is written."""

    asset: str
    solved: Decimal
    written: Decimal

    @property
    def move(self) -> Decimal:
        """Written less solved: what the rounding moved the weight by."""
        with money_context():
            return self.written - self.solved


@dataclass(frozen=True, slots=True)
class Apportionment:
    """The solver's weights stated to *precision*, summing to exactly 1."""

    precision: Decimal
    #: Every asset of the target, in name order.
    lines: tuple[Apportioned, ...]

    @property
    def kept(self) -> tuple[Apportioned, ...]:
        """The members written: every asset whose weight did not round to nothing."""
        return tuple(a for a in self.lines if a.written > 0)

    @property
    def dropped(self) -> tuple[str, ...]:
        """Assets the solver held that round to nothing and leave the membership.

        Held means more than the solver's feasibility tolerance: a weight it
        drove to within that of zero, 1e-10 say, is zero as far as the
        solve can tell, and is not reported as a holding dropped.
        """
        return tuple(
            a.asset for a in self.lines if a.solved > FEASIBILITY_TOLERANCE and a.written == 0
        )

    @property
    def largest_move(self) -> Decimal:
        """The largest distance, either way, between a written weight and the solver's."""
        return max((abs(a.move) for a in self.lines), default=_ZERO)


def check_precision(precision: Decimal) -> None:
    """A precision is a power of ten from 0.01 to the solver's own 1e-10."""
    norm = precision.normalize() if precision.is_finite() else precision
    sign, digits, exponent = norm.as_tuple()
    is_power = (
        precision.is_finite() and sign == 0 and digits == (1,) and isinstance(exponent, int)
    )
    if not is_power or not WEIGHT_QUANTUM <= precision <= COARSEST_PRECISION:
        raise _refuse(
            f"a precision of {precision} is not a power of ten from "
            f"{COARSEST_PRECISION} to {WEIGHT_QUANTUM.normalize():f}",
            remedy=(
                f"--precision 0.0001 (the default) states weights to a basis point; "
                f"the finest is the solver's own {WEIGHT_QUANTUM.normalize():f}."
            ),
            precision=str(precision),
        )


def apportion(
    weights: Mapping[str, Decimal], precision: Decimal = DEFAULT_PRECISION
) -> Apportionment:
    """State *weights* to *precision* by largest remainder, summing to exactly 1.

    A weight the solver drove just below zero, within its feasibility
    tolerance, is zero. One further below is a short sale, which a `.bmk`
    cannot hold, and is refused rather than clipped: clipping it would write
    a different allocation from the one the solver found.
    """
    check_precision(precision)
    labels = sorted(weights)
    if not labels:
        raise _refuse("a target has at least one asset", remedy="Optimize a book with assets.")
    short = [a for a in labels if weights[a] < -FEASIBILITY_TOLERANCE]
    if short:
        raise _refuse(
            "a .bmk declares long weights alone, and the target sells "
            + ", ".join(f"{a} short at {weights[a]}" for a in short),
            remedy=(
                "Write back a long-only target: leave `long_only` at its default, true, in "
                "the constraints file."
            ),
            short=short,
        )
    held = [max(weights[a], _ZERO) for a in labels]
    with money_context():
        total = sum(held, _ZERO)
        off = abs(total - _ONE)
    if off > SUM_TOLERANCE:
        raise _refuse(
            f"the target's weights sum to {total}, not 1 within {SUM_TOLERANCE}: a .bmk "
            "declares a fully invested membership",
            remedy="Keep the budget constraint, fully invested, when writing a target back.",
            total=str(total),
        )
    written = allocate(_ONE, held, quantum=precision)
    return Apportionment(
        precision=precision,
        lines=tuple(
            Apportioned(asset=a, solved=weights[a], written=w)
            for a, w in zip(labels, written, strict=True)
        ),
    )


# ── the write ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class WrittenMember:
    """A member of the reconstitution written: the target's asset and the index's security."""

    asset: str
    security_id: int
    symbol: str
    weight: Decimal


@dataclass(frozen=True, slots=True)
class WriteBack:
    """The reconstitution a target was written back as."""

    index_name: str
    effective_date: date
    reason: str
    reconstitution_id: int
    #: The file's latest membership before this one, if it had any.
    previous: date | None
    apportionment: Apportionment
    members: tuple[WrittenMember, ...]
    #: What the reconstitution row records about itself.
    note: str


def _security(
    index: IndexRepositories, asset: str, line: BookLine | None, on: date
) -> SyntheticSecurity:
    """The index's security for *asset*: by fafnir id where the book knows it, else by symbol.

    A `.port`'s instrument names its fafnir id, and a symbol can be reused,
    so where the id is known it decides; a symbol that happens to match is
    not a fallback for an id the index does not hold.
    """
    sid = None if line is None else line.fafnir_sid
    if sid is None:
        return index_definition.resolve(index, asset, on)
    found = index.by_fafnir_sid(sid)
    if found is None:
        raise _refuse(
            f"the index holds no security with fafnir id {sid}, which the book holds as "
            f"{asset}",
            remedy=(
                f"Add it first with `bmk security add {asset}`, looked up in the source "
                "fafnir is read through."
            ),
            asset=asset,
            fafnir_sid=sid,
        )
    return found


def _note(found: Optimization, reason: str, precision: Decimal) -> str:
    h = found.hashes
    book = found.book
    return (
        f"po optimize, written back: {reason}. A {found.optimized.objective} target for "
        f"{book.name} ({book.source}) on {book.as_of.isoformat()}; theoretical, ex ante "
        f"(PORT-GIPS-J04). Weights apportioned by largest remainder to {precision} from "
        f"the solver's. Hashes: parameters {h.parameters}, book {h.book}, history "
        f"{h.history}, expected returns {h.expected or 'none'}, constraints "
        f"{h.constraints or 'none'}."
        + ("" if h.views is None else f" Views {h.views}.")
        + ("" if h.prior is None else f" Prior {h.prior}.")
    )


def write_back(
    index: IndexRepositories,
    found: Optimization,
    *,
    on: date,
    reason: str,
    precision: Decimal = DEFAULT_PRECISION,
) -> WriteBack:
    """Write *found*'s target into *index* as its membership from *on*'s close.

    *index* is open for writing, inside the caller's transaction or dry run.
    Refused, with nothing written, when the index is not custom-weighted on
    *on*, when *on* is not after the index's latest membership or precedes
    the date the target was estimated as of, when the target holds cash or
    a short, or when an asset is not a security the index holds.
    """
    reason = reason.strip()
    if not reason:
        raise _refuse(
            "a target is written back with its reason",
            remedy='--reason "Quarterly review: minimum variance under the policy bands."',
        )
    as_of = found.book.as_of
    if on < as_of:
        raise _refuse(
            f"a target estimated from history through {as_of.isoformat()} cannot be dated "
            f"{on.isoformat()}, before that close",
            remedy=f"Date it {as_of.isoformat()} or later with --effective-date.",
            effective_date=on.isoformat(),
            as_of=as_of.isoformat(),
        )
    meta = index.index_meta()
    methods = [m for m in index.methodologies() if m.effective_from <= on]
    if methods and methods[-1].weighting is not Weighting.CUSTOM:
        raise _refuse(
            f"{meta.index_name} is {methods[-1].weighting}-weighted on {on.isoformat()}: its "
            "weights follow from its method, and a target's would not be read",
            remedy="Write the target to a custom-weighted .bmk.",
            weighting=str(methods[-1].weighting),
        )
    recons = index.reconstitutions()
    previous = max((r.effective_date for r in recons), default=None)
    if previous is not None and on <= previous:
        raise _refuse(
            f"{on.isoformat()} is not after {meta.index_name}'s latest membership, from "
            f"{previous.isoformat()}: a target is added after the file's history and never "
            "rewrites it",
            remedy=(
                f"Date it after {previous.isoformat()} with --effective-date. To correct a "
                "membership already there, use `bmk reconstitute --corrects`."
            ),
            effective_date=on.isoformat(),
            latest=previous.isoformat(),
        )
    target = {line.asset: line.target for line in found.lines}
    shares = apportion(target, precision)
    lines = {line.label: line for line in found.book.lines}
    cash = next(
        (a for a in shares.kept if (line := lines.get(a.asset)) is not None and line.is_cash),
        None,
    )
    if cash is not None:
        raise _refuse(
            f"the target holds {cash.written} in cash, and a .bmk declares securities alone",
            remedy=(
                "Constrain cash to nothing in the constraints file "
                "(`max_by_asset = { cash = 0 }` under [box]) before writing the target back."
            ),
            cash=str(cash.written),
        )
    written = []
    for share in shares.kept:
        security = _security(index, share.asset, lines.get(share.asset), on)
        written.append(
            WrittenMember(
                asset=share.asset,
                security_id=security.security_id,
                symbol=security.symbol,
                weight=share.written,
            )
        )
    note = _note(found, reason, precision)
    row_id = index_definition.reconstitute(
        index,
        on,
        [Member(security_id=m.security_id, weight=m.weight) for m in written],
        note=note,
    )
    return WriteBack(
        index_name=meta.index_name,
        effective_date=on,
        reason=reason,
        reconstitution_id=row_id,
        previous=previous,
        apportionment=shares,
        members=tuple(written),
        note=note,
    )
