"""Constraints read from a TOML file and resolved against a book. Issue #17, ADR 0061 §4.

The file states what an optimization must hold; this module turns it into
:mod:`portable_core.optimize.constraints` specs, over the book's assets, with
every group, benchmark and target read from where the file says:

```toml
[budget]
total = 1                 # 0 for dollar-neutral

[box]
long_only = true          # a floor of 0 for every asset not given one
max = 0.25                # a cap for every asset not given one
min_by_asset = { VTI = 0.10 }
max_by_asset = { BND = 0.40 }

[[group]]                 # one of members, asset_class or sector
name = "growth"
members = ["AAA", "BBB"]
max = 0.30

[turnover]
max = 0.10                # one-way: 1/2 x sum |change|, cash included

[tracking_error]
max = 0.04                # annualized
benchmark = "index.bmk"   # a path, relative to this file
assigned = true           # a .port's: the benchmark must be the one assigned

[no_trade_band]
width = 0.02
targets = "model.bmk"     # or an inline table, one target per asset

[cvar]
max = 0.06                # monthly: the mean loss in the worst 1 - confidence of
                          # the scenarios, at the request's --confidence
```

Every number is read as `Decimal` (``tomllib``'s ``parse_float``). A key the
file does not know is refused, never ignored: a misspelt ``mx`` would
otherwise drop a cap without a word.

**Where a group's members come from.** ``members`` names them. ``asset_class``
reads the `.port`'s classification on the date (ADR 0048), an instrument
split across classes counting at its share, and cash in the built-in class
``cash``. ``sector`` reads each instrument's declared sector. A `.bmk` holds
neither, and an instrument with no classification or no sector refuses the
group rather than being left out of it.

**A CVaR cap is measured over the request's scenarios**, at the request's
one confidence, and is a monthly loss, never annualized. The file states
only the cap: the scenario set and the confidence are the request's, so
the objective, the cap and the reported CVaR all read the same ones.
Without scenarios it is refused; it is never approximated from a covariance.

**Benchmarks and targets come from a named `.bmk`** (the owner's choice): a
custom index gives its declared weights, any other its built composition at
its last close on or before the date. An asset the index does not hold has a
target of exactly 0, which its full membership declares. For a `.port`, a
tracking-error benchmark is the assigned one unless the file says
``assigned = false``, and the named file must be the one imported: same
name, same inputs as the levels the portfolio holds.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from portable_core.domain.book import Book, BookLine, BookSource
from portable_core.domain.index import Weighting
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.constraints import (
    Box,
    Budget,
    CvarLimit,
    Group,
    NoTradeBand,
    Spec,
    TrackingError,
    Turnover,
)
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import allocation, benchmarks, index_construction
from portable_core.services.optimization_inputs import book_from_index

__all__ = [
    "BandRequest",
    "BoxRequest",
    "ConstraintFile",
    "GroupRequest",
    "TrackingErrorRequest",
    "assets_named",
    "extend",
    "index_weights",
    "over_book",
    "read_constraints",
    "read_index",
    "resolve_constraints",
]

_ZERO = Decimal(0)
_CASH_CLASS = "cash"


def _refuse(message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


# ── what the file says ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class BoxRequest:
    long_only: bool = True
    max: Decimal | None = None
    min_by_asset: Mapping[str, Decimal] = field(default_factory=dict)
    max_by_asset: Mapping[str, Decimal] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class GroupRequest:
    name: str
    members: tuple[str, ...] | None = None
    asset_class: str | None = None
    sector: str | None = None
    min: Decimal | None = None
    max: Decimal | None = None


@dataclass(frozen=True, slots=True)
class TrackingErrorRequest:
    max: Decimal
    benchmark: Path
    #: None when the file does not say: a `.port`'s must then be the assigned one.
    assigned: bool | None = None


@dataclass(frozen=True, slots=True)
class BandRequest:
    width: Decimal
    #: A `.bmk` to read the targets from, or the targets themselves.
    targets: Path | Mapping[str, Decimal]


@dataclass(frozen=True, slots=True)
class ConstraintFile:
    """A constraints file, read and checked, with nothing yet resolved."""

    source: str
    budget: Decimal | None = None
    box: BoxRequest | None = None
    groups: tuple[GroupRequest, ...] = ()
    turnover: Decimal | None = None
    tracking_error: TrackingErrorRequest | None = None
    band: BandRequest | None = None
    #: The monthly CVaR cap; the confidence is the request's.
    cvar: Decimal | None = None


def _keys(table: Mapping[str, Any], allowed: set[str], where: str, path: Path) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise _refuse(
            f"{path}: {where} has {', '.join(unknown)}, which a constraints file does not know",
            remedy=f"{where} takes {', '.join(sorted(allowed))}. Nothing unknown is ignored.",
            unknown=unknown,
        )


def _number(value: Any, where: str, path: Path) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise _refuse(
            f"{path}: {where} is {value!r}, not a number",
            remedy="Write the number bare: max = 0.25.",
        )
    return Decimal(value)


def _optional(table: Mapping[str, Any], key: str, where: str, path: Path) -> Decimal | None:
    return None if key not in table else _number(table[key], f"{where}.{key}", path)


def _weights(value: Any, where: str, path: Path) -> dict[str, Decimal]:
    if not isinstance(value, dict):
        raise _refuse(f"{path}: {where} is not a table", remedy="{ AAA = 0.1, BBB = 0.2 }")
    return {str(k): _number(v, f"{where}.{k}", path) for k, v in value.items()}


def _table(document: Mapping[str, Any], key: str, path: Path) -> dict[str, Any] | None:
    found = document.get(key)
    if found is None:
        return None
    if not isinstance(found, dict):
        raise _refuse(f"{path}: [{key}] is not a table", remedy=f"Write it as [{key}].")
    return found


def read_constraints(path: Path) -> ConstraintFile:
    """*path*, read as a constraints file, every number a `Decimal`, every key known."""
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    except OSError as exc:
        raise _refuse(
            f"{path} cannot be read: {exc.strerror}", remedy="Check the path."
        ) from exc
    except tomllib.TOMLDecodeError as exc:
        raise _refuse(f"{path} is not valid TOML: {exc}", remedy="Correct the file.") from exc
    _keys(
        document,
        {"budget", "box", "group", "turnover", "tracking_error", "no_trade_band", "cvar"},
        "the file",
        path,
    )
    base = path.parent
    out = ConstraintFile(source=str(path))

    if (budget := _table(document, "budget", path)) is not None:
        _keys(budget, {"total"}, "[budget]", path)
        if "total" not in budget:
            raise _refuse(f"{path}: [budget] states no total", remedy="total = 1, or 0.")
        out = replace(out, budget=_number(budget["total"], "budget.total", path))

    if (box := _table(document, "box", path)) is not None:
        _keys(box, {"long_only", "max", "min_by_asset", "max_by_asset"}, "[box]", path)
        long_only = box.get("long_only", True)
        if not isinstance(long_only, bool):
            raise _refuse(
                f"{path}: box.long_only is not true or false", remedy="true or false."
            )
        out = replace(
            out,
            box=BoxRequest(
                long_only=long_only,
                max=_optional(box, "max", "box", path),
                min_by_asset=_weights(box.get("min_by_asset", {}), "box.min_by_asset", path),
                max_by_asset=_weights(box.get("max_by_asset", {}), "box.max_by_asset", path),
            ),
        )

    groups = document.get("group", [])
    if not isinstance(groups, list):
        raise _refuse(f"{path}: group is not a list of tables", remedy="Write [[group]].")
    requests = []
    for number, group in enumerate(groups, start=1):
        where = f"group {number}"
        _keys(group, {"name", "members", "asset_class", "sector", "min", "max"}, where, path)
        named = [k for k in ("members", "asset_class", "sector") if k in group]
        if len(named) != 1 or not isinstance(group.get("name"), str):
            raise _refuse(
                f"{path}: {where} needs a name and exactly one of members, asset_class or "
                "sector",
                remedy='name = "growth" and members = ["AAA", "BBB"]',
            )
        members = group.get("members")
        if members is not None and (
            not isinstance(members, list) or not all(isinstance(m, str) for m in members)
        ):
            raise _refuse(
                f"{path}: {where}'s members are not a list of symbols", remedy="[...]"
            )
        requests.append(
            GroupRequest(
                name=group["name"],
                members=None if members is None else tuple(members),
                asset_class=group.get("asset_class"),
                sector=group.get("sector"),
                min=_optional(group, "min", where, path),
                max=_optional(group, "max", where, path),
            )
        )
    out = replace(out, groups=tuple(requests))

    if (turnover := _table(document, "turnover", path)) is not None:
        _keys(turnover, {"max"}, "[turnover]", path)
        if "max" not in turnover:
            raise _refuse(f"{path}: [turnover] states no max", remedy="max = 0.10")
        out = replace(out, turnover=_number(turnover["max"], "turnover.max", path))

    if (cap := _table(document, "cvar", path)) is not None:
        _keys(cap, {"max"}, "[cvar]", path)
        if "max" not in cap:
            raise _refuse(
                f"{path}: [cvar] states no max",
                remedy="max = 0.06, a monthly loss; the confidence is --confidence.",
            )
        out = replace(out, cvar=_number(cap["max"], "cvar.max", path))

    if (te := _table(document, "tracking_error", path)) is not None:
        _keys(te, {"max", "benchmark", "assigned"}, "[tracking_error]", path)
        if "max" not in te or not isinstance(te.get("benchmark"), str):
            raise _refuse(
                f"{path}: [tracking_error] states a max and a benchmark .bmk",
                remedy='max = 0.04 and benchmark = "index.bmk"',
            )
        assigned = te.get("assigned")
        if assigned is not None and not isinstance(assigned, bool):
            raise _refuse(f"{path}: tracking_error.assigned is not true or false", remedy="")
        out = replace(
            out,
            tracking_error=TrackingErrorRequest(
                max=_number(te["max"], "tracking_error.max", path),
                benchmark=base / te["benchmark"],
                assigned=assigned,
            ),
        )

    if (band := _table(document, "no_trade_band", path)) is not None:
        _keys(band, {"width", "targets"}, "[no_trade_band]", path)
        if "width" not in band or "targets" not in band:
            raise _refuse(
                f"{path}: [no_trade_band] states a width and its targets",
                remedy='width = 0.02 and targets = "model.bmk"',
            )
        targets = band["targets"]
        out = replace(
            out,
            band=BandRequest(
                width=_number(band["width"], "no_trade_band.width", path),
                targets=base / targets
                if isinstance(targets, str)
                else _weights(targets, "no_trade_band.targets", path),
            ),
        )
    return out


# ── weights read from a .bmk ─────────────────────────────────────────────────


def index_weights(index: IndexRepositories, on: date) -> tuple[dict[str, Decimal], str]:
    """An index's weights on *on*, and where they were read from.

    A custom index's declared membership; any other's built composition at
    its last close on or before *on*.
    """
    meta = index.index_meta()
    methods = [m for m in index.methodologies() if m.effective_from <= on]
    if methods and max(methods, key=lambda m: m.effective_from).weighting is Weighting.CUSTOM:
        book = book_from_index(index, on)
        return book.weights, f"{meta.index_name}: declared weights in force on {on.isoformat()}"
    index_construction.current_build(index)
    built = index.levels(meta.base_date, on)
    if not built:
        raise _refuse(
            f"{meta.index_name} has no built level on or before {on.isoformat()}",
            remedy="Build it (`bmk build`) through the date.",
        )
    close = built[-1].level_date
    _, holdings = index_construction.composition(index, close)
    return (
        {h.security.symbol: h.weight for h in holdings},
        f"{meta.index_name}: built composition at the close of {close.isoformat()}",
    )


def read_index(path: Path, on: date) -> tuple[dict[str, Decimal], str, str, str]:
    """A `.bmk`'s weights on *on*, their source, its name and its build's inputs hash."""
    if not path.exists():
        raise _refuse(f"{path} does not exist", remedy="Name a .bmk file that does.")
    con = open_index(path, read_only=True)
    try:
        index = IndexRepositories(con)
        weights, source = index_weights(index, on)
        name = index.index_meta().index_name
        build = index.build()
        return weights, source, name, build.inputs_hash if build else ""
    finally:
        con.close()


def assets_named(constraints: ConstraintFile, on: date) -> tuple[str, ...]:
    """The assets a benchmark or a target file holds: the book must hold them too."""
    names: list[str] = []
    if constraints.tracking_error is not None:
        names += read_index(constraints.tracking_error.benchmark, on)[0]
    if constraints.band is not None and isinstance(constraints.band.targets, Path):
        names += read_index(constraints.band.targets, on)[0]
    return tuple(dict.fromkeys(names))


def extend(book: Book, labels: Sequence[str]) -> Book:
    """*book* with a zero weight for each of *labels* it does not hold.

    Their returns are read by symbol, so a benchmark's or a model's asset can
    be bought, and measured against.
    """
    added = [
        BookLine(label=label, weight=_ZERO) for label in labels if label not in book.labels
    ]
    if book.source is BookSource.PORTFOLIO:
        added = [replace(line, market_value=_ZERO) for line in added]
    return replace(book, lines=(*book.lines, *added))


# ── resolution against a book ────────────────────────────────────────────────


def over_book(weights: Mapping[str, Decimal], book: Book, what: str) -> dict[str, Decimal]:
    """*weights* over every label of *book*, 0 where it holds none; refused outside it."""
    outside = sorted(set(weights) - set(book.labels))
    if outside:
        raise _refuse(
            f"{what} holds {', '.join(outside)}, which the book does not",
            remedy="Extend the book by the assets it names before resolving.",
            assets=outside,
        )
    return {label: weights.get(label, _ZERO) for label in book.labels}


def _assigned(repos: Repositories, on: date, name: str, inputs_hash: str, path: Path) -> None:
    assignment = benchmarks.in_effect(repos, on)
    if assignment.is_default:
        raise _refuse(
            f"the portfolio's benchmark on {on.isoformat()} is the default, cash at 0%, "
            f"not {name}",
            remedy="Assign it (`pt benchmark assign`), or say `assigned = false`.",
        )
    if assignment.benchmark.name != name:
        raise _refuse(
            f"{path} is {name}, and the portfolio's benchmark on {on.isoformat()} is "
            f"{assignment.benchmark.name}",
            remedy="Name the assigned benchmark's .bmk, or say `assigned = false`.",
        )
    levels = repos.benchmarks.levels(assignment.benchmark.benchmark_id)
    imported = levels[max(levels)][1] if levels else ""
    if imported != f"{benchmarks.BMK_SOURCE}:{inputs_hash}":
        raise _refuse(
            f"{path} is not the {name} the portfolio imported: its inputs have changed since",
            remedy="Import it again (`pt benchmark import`), or name the file imported.",
            imported=imported,
        )


def _group_members(
    request: GroupRequest, book: Book, repos: Repositories | None, on: date
) -> tuple[dict[str, Decimal], str]:
    if request.members is not None:
        return {m: Decimal(1) for m in request.members}, "named"
    if book.source is BookSource.INDEX or repos is None:
        by = "asset class" if request.asset_class else "sector"
        raise _refuse(
            f"the group {request.name!r} is by {by}, and a .bmk holds no classification",
            remedy="Name the members: members = [...].",
        )
    members: dict[str, Decimal] = {}
    missing: list[str] = []
    for line in book.lines:
        if line.is_cash:
            if request.asset_class == _CASH_CLASS:
                members[line.label] = Decimal(1)
            continue
        instrument = (
            None if line.instrument_id is None else repos.instruments.get(line.instrument_id)
        )
        if instrument is None:
            missing.append(line.label)
            continue
        if request.asset_class is not None:
            found = allocation.classification_on(repos, instrument, on)
            if found is None:
                missing.append(line.label)
                continue
            for share in found.shares:
                if share.asset_class == request.asset_class:
                    members[line.label] = share.weight
        else:
            if instrument.sector is None:
                missing.append(line.label)
            elif instrument.sector == request.sector:
                members[line.label] = Decimal(1)
    if missing:
        basis = "classified" if request.asset_class is not None else "given a sector"
        raise _refuse(
            f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} not {basis} on "
            f"{on.isoformat()}, so the group {request.name!r} cannot be measured",
            remedy=(
                "Classify them (`pt allocation classify`), or name the group's members. "
                "An unclassified holding is never left out of a group."
            ),
            assets=missing,
        )
    basis = (
        f"asset_class={request.asset_class}"
        if request.asset_class is not None
        else f"sector={request.sector}"
    )
    return members, basis


def resolve_constraints(
    constraints: ConstraintFile,
    book: Book,
    *,
    on: date,
    repos: Repositories | None = None,
    confidence: Decimal | None = None,
) -> tuple[Spec, ...]:
    """The specs *constraints* asks for, over *book*'s assets on *on*.

    *repos* is the `.port` a portfolio book was read from: its classification
    and assigned benchmark. *confidence* is the request's, which a CVaR cap
    is measured at. The book must already hold every asset a
    benchmark or target file names (:func:`assets_named`, :func:`extend`).
    """
    specs: list[Spec] = []
    if constraints.budget is not None:
        specs.append(Budget(total=constraints.budget))
    if constraints.box is not None:
        box = constraints.box
        specs.append(
            Box(
                default_lower=_ZERO if box.long_only else None,
                default_upper=box.max,
                lower=dict(box.min_by_asset),
                upper=dict(box.max_by_asset),
            )
        )
        if box.long_only and any(v < 0 for v in box.min_by_asset.values()):
            raise _refuse(
                "the box is long-only and gives a negative floor",
                remedy="Say long_only = false to allow a short position.",
            )
    for request in constraints.groups:
        members, basis = _group_members(request, book, repos, on)
        specs.append(
            Group(
                name=request.name,
                members=members,
                lower=request.min,
                upper=request.max,
                basis=basis,
            )
        )
    if constraints.turnover is not None:
        specs.append(Turnover(cap=constraints.turnover))
    if (te := constraints.tracking_error) is not None:
        weights, source, name, inputs_hash = read_index(te.benchmark, on)
        if book.source is BookSource.PORTFOLIO and te.assigned is not False:
            if repos is None:
                raise _refuse("a portfolio book is resolved with its .port", remedy="")
            _assigned(repos, on, name, inputs_hash, te.benchmark)
            source += ", the portfolio's assigned benchmark"
        elif book.source is BookSource.INDEX and te.assigned:
            raise _refuse(
                "a .bmk has no assigned benchmark",
                remedy="Leave `assigned` out for a .bmk book.",
            )
        specs.append(
            TrackingError(
                cap=te.max,
                benchmark=over_book(weights, book, f"the benchmark {name}"),
                source=source,
            )
        )
    if constraints.cvar is not None:
        if confidence is None:
            raise _refuse(
                "[cvar] caps CVaR, which is measured over scenarios at a confidence, and the "
                "request names neither",
                remedy="Name a scenario set with --scenarios; --confidence defaults to 0.95.",
            )
        specs.append(CvarLimit(cap=constraints.cvar, confidence=confidence))
    if (band := constraints.band) is not None:
        if isinstance(band.targets, Path):
            weights, source, name, _ = read_index(band.targets, on)
            targets = over_book(weights, book, f"the targets {name}")
        else:
            targets, source = dict(band.targets), f"{constraints.source}: targets inline"
        specs.append(NoTradeBand(width=band.width, targets=targets, source=source))
    return tuple(specs)
