"""A spending plan, read from a TOML file beside the `.port`. ADR 0068 §3.

```toml
[plan]
name = "Retirement"            # optional
start = 2026-01-01             # the first day of plan year 1
years = 30                     # T: the sleeve is spent in year T
dollars_of = 2026-01-01        # the date whose dollars the reserve and the
                               # ladder's cash flows are stated in

[rate]                         # d, the sleeve's expected return: no default
value = 0.035
source = "owner's estimate"    # required: where d came from
basis = "real"                 # real, or nominal with `inflation`
form = "geometric"             # geometric, or arithmetic with `volatility`

[weights]
shape = "constant"             # or "stated", with by_year = [ ... ], T of them

[sleeve]
classes = ["us_equity", "cash"]
reserve = 0                    # a legacy reserve, held out of the sleeve
target = "model.bmk"           # optional: po's target, recorded by its hash
target_sha256 = "..."          # optional: refused if the file has changed

[ladder]                       # optional: a plan may hold no ladder
classes = ["tips"]
cash_flows = [40000, ...]      # the ladder's real cash flow in each plan year,
                               # T of them, 0 where it pays nothing
```

Every number is read as `Decimal`, from the file's own text (``tomllib``'s
``parse_float``), so ``0.035`` is exactly 0.035. A key the file does not know
is refused, never ignored: a misspelt ``reserv`` would otherwise drop a
reserve without a word. Paths are relative to the plan file.

The plan file is read whole, and the SHA-256 of its bytes is printed on every
output, so a change to the plan shows (ADR 0068 §3).
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from portable_core.domain.spending import (
    RateBasis,
    RateForm,
    RateStatement,
    SpendingPlan,
    WeightShape,
)
from portable_core.errors import PortfolioFileError, ValidationError
from portable_core.errors.kinds import E_SPEND_NO_RATE, E_SPEND_PLAN

__all__ = ["MAX_YEARS", "read_plan"]

#: The longest horizon a plan may state. ARVA's own horizon is a lifetime; a
#: plan longer than a century is a typing error, not a plan.
MAX_YEARS: Final = 100

_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)

_SECTIONS: Final = {"plan", "rate", "weights", "sleeve", "ladder"}
_PLAN_KEYS: Final = {"name", "start", "years", "dollars_of"}
_RATE_KEYS: Final = {"value", "source", "basis", "form", "inflation", "volatility"}
_WEIGHT_KEYS: Final = {"shape", "by_year"}
_SLEEVE_KEYS: Final = {"classes", "reserve", "target", "target_sha256"}
_LADDER_KEYS: Final = {"classes", "cash_flows"}


def _refuse(path: Path, message: str, remedy: str, **context: object) -> ValidationError:
    return ValidationError(
        f"{path}: {message}", code=E_SPEND_PLAN, remedy=remedy, plan=str(path), **context
    )


def _keys(table: Mapping[str, Any], allowed: set[str], where: str, path: Path) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise _refuse(
            path,
            f"{where} has {', '.join(unknown)}, which a spending plan does not know",
            remedy=f"{where} takes {', '.join(sorted(allowed))}. Nothing unknown is ignored.",
            unknown=unknown,
        )


def _table(document: Mapping[str, Any], key: str, path: Path) -> dict[str, Any] | None:
    found = document.get(key)
    if found is None:
        return None
    if not isinstance(found, dict):
        raise _refuse(path, f"[{key}] is not a table", remedy=f"Write it as [{key}].")
    return found


def _number(value: Any, where: str, path: Path) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise _refuse(
            path, f"{where} is {value!r}, not a number", remedy="Write the number bare: 0.035."
        )
    found = Decimal(value)
    if not found.is_finite():
        raise _refuse(path, f"{where} is {value!r}", remedy="Write a finite number.")
    return found


def _text(value: Any, where: str, path: Path) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _refuse(path, f"{where} is {value!r}, not text", remedy=f'{where} = "..."')
    return value


def _date(value: Any, where: str, path: Path) -> date:
    # tomllib reads 2026-01-01 as a date, and a local date-time as a datetime,
    # which is a date too: a time of day here would be a mistake.
    if not isinstance(value, date) or hasattr(value, "hour"):
        raise _refuse(
            path,
            f"{where} is {value!r}, not a date",
            remedy=f"Write it bare, as a TOML date: {where.rsplit('.', 1)[-1]} = 2026-01-01.",
        )
    return value


def _classes(table: Mapping[str, Any], where: str, path: Path) -> tuple[str, ...]:
    found = table.get("classes")
    if not isinstance(found, list) or not found:
        raise _refuse(
            path,
            f"{where}.classes names no class",
            remedy=f'{where}.classes = ["us_equity", "cash"]: the classes it holds.',
        )
    names = tuple(_text(name, f"{where}.classes", path) for name in found)
    if len(set(names)) != len(names):
        raise _refuse(path, f"{where}.classes names a class twice", remedy="Name each once.")
    return names


def _yearly(
    value: Any, where: str, path: Path, years: int, *, positive: bool
) -> tuple[Decimal, ...]:
    if not isinstance(value, list):
        raise _refuse(
            path, f"{where} is not a list", remedy=f"{where} = [ ... ], one per plan year."
        )
    if len(value) != years:
        raise _refuse(
            path,
            f"{where} has {len(value)} entries for a plan of {years} years",
            remedy=(
                f"One for each plan year, 1 to {years}, in order. A year that has none "
                "says 0: a missing year is never read as zero."
                if not positive
                else f"One for each plan year, 1 to {years}, in order."
            ),
            entries=len(value),
            years=years,
        )
    found = tuple(_number(v, f"{where}[{i + 1}]", path) for i, v in enumerate(value))
    for i, v in enumerate(found):
        if (positive and v <= 0) or (not positive and v < 0):
            raise _refuse(
                path,
                f"{where}[{i + 1}] is {v}",
                remedy=(
                    "Every weight is positive: a year with no spending would leave the "
                    "sleeve unspent, or spent before its time."
                    if positive
                    else "A cash flow is not negative."
                ),
            )
    return found


def _rate(table: Mapping[str, Any] | None, path: Path) -> RateStatement:
    if table is None or "value" not in table:
        raise ValidationError(
            f"{path}: the plan states no rate d",
            code=E_SPEND_NO_RATE,
            remedy=(
                "State the sleeve's expected return under [rate]: value, source, basis and "
                "form. There is no default: a d above the sleeve's true return spends it "
                "early (ADR 0068 §5)."
            ),
            plan=str(path),
        )
    _keys(table, _RATE_KEYS, "[rate]", path)
    source = table.get("source")
    if not isinstance(source, str) or not source.strip():
        raise ValidationError(
            f"{path}: [rate] states d with no source",
            code=E_SPEND_NO_RATE,
            remedy='Say where d came from: source = "...". A d with no source is refused.',
            plan=str(path),
        )
    value = _number(table["value"], "rate.value", path)
    try:
        basis = RateBasis(_text(table.get("basis"), "rate.basis", path))
        form = RateForm(_text(table.get("form"), "rate.form", path))
    except ValueError:
        raise _refuse(
            path,
            "rate.basis is real or nominal, and rate.form is geometric or arithmetic",
            remedy="State both: neither is assumed.",
        ) from None
    inflation = (
        None
        if "inflation" not in table
        else _number(table["inflation"], "rate.inflation", path)
    )
    volatility = (
        None
        if "volatility" not in table
        else _number(table["volatility"], "rate.volatility", path)
    )
    if (basis is RateBasis.NOMINAL) != (inflation is not None):
        raise _refuse(
            path,
            "a nominal d states the inflation it is deflated by, and a real d states none",
            remedy='rate.inflation = 0.025 with basis = "nominal"; leave it out for real.',
        )
    if (form is RateForm.ARITHMETIC) != (volatility is not None):
        raise _refuse(
            path,
            "an arithmetic d states the volatility it is compounded at, and a geometric d "
            "states none",
            remedy=(
                'rate.volatility = 0.16 with form = "arithmetic"; leave it out for geometric.'
            ),
        )
    if value <= -_ONE or (inflation is not None and inflation <= -_ONE):
        raise _refuse(path, "a rate of -100% or less", remedy="State a rate above -1.")
    if volatility is not None and volatility < 0:
        raise _refuse(path, "rate.volatility is negative", remedy="A volatility is 0 or more.")
    return RateStatement(
        value=value,
        source=source,
        basis=basis,
        form=form,
        inflation=inflation,
        volatility=volatility,
    )


def read_plan(path: Path) -> SpendingPlan:
    """*path*, read as a spending plan: every number a `Decimal`, every key known.

    Raises:
        PortfolioFileError: the file does not exist or cannot be read.
        ValidationError: the file is not a plan `spend` can honour
            (PT-E-SPEND-PLAN), or states no d (PT-E-SPEND-NO-RATE).
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PortfolioFileError(
            f"{path} cannot be read: {exc.strerror}",
            remedy="Name the plan file with --plan.",
            path=str(path),
        ) from exc
    try:
        document = tomllib.loads(raw.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise _refuse(path, f"not valid TOML: {exc}", remedy="Correct the file.") from exc
    _keys(document, _SECTIONS, "the plan", path)

    plan = _table(document, "plan", path)
    if plan is None:
        raise _refuse(path, "there is no [plan]", remedy="[plan] states start and years.")
    _keys(plan, _PLAN_KEYS, "[plan]", path)
    if "start" not in plan or "years" not in plan:
        raise _refuse(path, "[plan] states no start or no years", remedy="State both.")
    start = _date(plan["start"], "plan.start", path)
    years = plan["years"]
    if isinstance(years, bool) or not isinstance(years, int) or not 1 <= years <= MAX_YEARS:
        raise _refuse(
            path,
            f"plan.years is {years!r}",
            remedy=f"A whole number of years, 1 to {MAX_YEARS}: years = 30.",
        )
    name = None if "name" not in plan else _text(plan["name"], "plan.name", path)
    dollars_of = (
        None if "dollars_of" not in plan else _date(plan["dollars_of"], "plan.dollars_of", path)
    )

    rate = _rate(_table(document, "rate", path), path)

    weights_table = _table(document, "weights", path)
    if weights_table is None:
        raise _refuse(
            path,
            "there is no [weights]",
            remedy='[weights] shape = "constant", or "stated" with by_year.',
        )
    _keys(weights_table, _WEIGHT_KEYS, "[weights]", path)
    try:
        shape = WeightShape(_text(weights_table.get("shape"), "weights.shape", path))
    except ValueError:
        raise _refuse(
            path, "weights.shape is constant or stated", remedy='shape = "constant"'
        ) from None
    if shape is WeightShape.CONSTANT:
        if "by_year" in weights_table:
            raise _refuse(
                path,
                "constant weights state no by_year",
                remedy='Say shape = "stated" to give a weight for each year.',
            )
        weights = (_ONE,) * years
    else:
        if "by_year" not in weights_table:
            raise _refuse(path, "stated weights need by_year", remedy="by_year = [ ... ]")
        weights = _yearly(
            weights_table["by_year"], "weights.by_year", path, years, positive=True
        )

    sleeve = _table(document, "sleeve", path)
    if sleeve is None:
        raise _refuse(path, "there is no [sleeve]", remedy="[sleeve] names its classes.")
    _keys(sleeve, _SLEEVE_KEYS, "[sleeve]", path)
    sleeve_classes = _classes(sleeve, "sleeve", path)
    reserve = (
        _ZERO if "reserve" not in sleeve else _number(sleeve["reserve"], "sleeve.reserve", path)
    )
    if reserve < 0:
        raise _refuse(path, "sleeve.reserve is negative", remedy="A reserve is 0 or more.")
    target = None
    if "target" in sleeve:
        target = path.parent / _text(sleeve["target"], "sleeve.target", path)
    target_sha256 = None
    if "target_sha256" in sleeve:
        if target is None:
            raise _refuse(
                path, "sleeve.target_sha256 names no target", remedy="State sleeve.target too."
            )
        target_sha256 = _text(sleeve["target_sha256"], "sleeve.target_sha256", path).lower()

    ladder = _table(document, "ladder", path)
    ladder_classes: tuple[str, ...] = ()
    cash_flows: tuple[Decimal, ...] | None = None
    if ladder is not None:
        _keys(ladder, _LADDER_KEYS, "[ladder]", path)
        ladder_classes = _classes(ladder, "ladder", path)
        if "cash_flows" not in ladder:
            raise _refuse(
                path,
                "[ladder] states no cash_flows",
                remedy=(
                    "State the ladder's real cash flow for each plan year. Until TIPS are "
                    "held in the book (LP-7), the plan states them (ADR 0068 §3)."
                ),
            )
        cash_flows = _yearly(
            ladder["cash_flows"], "ladder.cash_flows", path, years, positive=False
        )
        both = sorted(set(ladder_classes) & set(sleeve_classes))
        if both:
            raise _refuse(
                path,
                f"{', '.join(both)} is named for both the sleeve and the ladder",
                remedy="A class is in one or the other.",
            )

    stated = reserve != 0 or (cash_flows is not None and any(cash_flows))
    if stated and dollars_of is None:
        raise _refuse(
            path,
            "the plan states amounts and no plan.dollars_of",
            remedy=(
                "Say whose dollars the reserve and the ladder's cash flows are in: "
                "dollars_of = 2026-01-01."
            ),
        )

    return SpendingPlan(
        source=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        name=name,
        start=start,
        years=years,
        rate=rate,
        shape=shape,
        weights=weights,
        sleeve_classes=sleeve_classes,
        ladder_classes=ladder_classes,
        reserve=reserve,
        dollars_of=dollars_of,
        ladder_cash_flows=cash_flows,
        target=target,
        target_sha256=target_sha256,
    )
