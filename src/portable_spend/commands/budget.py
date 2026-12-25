"""`spend budget` -- the year's ARVA budget: the sleeve's withdrawal and the ladder's cash flow.

Thin: it reads the flags, reads the plan, opens the `.port`, calls
:func:`portable_core.services.decumulation.budget`, and lays the result out.
One row per class the sleeve holds, then the sleeve, the reserve, what is
spent from it at f_t, the ladder's cash flow, and the budget. The plan year,
``d`` with every conversion, the price level and the files' hashes are
footnotes, and fields in `json`.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final

import typer

from portable_core.errors import UsageError
from portable_core.formatters import Column, ColumnKind, CommandResult, Table, rate
from portable_spend import state

if TYPE_CHECKING:
    from portable_core.services.decumulation import Budget

__all__ = ["SCHEMA", "budget_command"]

SCHEMA: Final = "spend-budget-1.0.json"


def budget_command(
    plan: Annotated[
        Path,
        typer.Option(
            "--plan", help="The plan file: TOML, kept beside the .port (ADR 0068 §3)."
        ),
    ],
    price_level: Annotated[
        str | None,
        typer.Option(
            "--price-level",
            help=(
                "The price level on --as-of over that on the plan's dollars_of, such as "
                "the CPI-U ratio 1.031. Needed when the plan states amounts in another "
                "month's dollars; never assumed."
            ),
        ),
    ] = None,
) -> None:
    """The year's spending budget: the sleeve's withdrawal plus the ladder's cash flow."""
    state.dispatch(lambda: _run(plan=plan, price_level=price_level))


def _number(text: str | None, flag: str) -> Decimal | None:
    if text is None:
        return None
    try:
        found = Decimal(text)
    except ArithmeticError:
        raise UsageError(f"{flag} must be a number, got {text!r}", value=text) from None
    if not found.is_finite():
        raise UsageError(f"{flag} must be a finite number, got {text!r}", value=text)
    return found


def _run(*, plan: Path, price_level: str | None) -> CommandResult:
    from portable_core.services import decumulation
    from portable_core.services.spending_plan import read_plan

    level = _number(price_level, "--price-level")
    read = read_plan(plan)
    ctx = state.open_portfolio()
    repos = ctx.require_portfolio()
    name = ctx.portfolio_name() or (ctx.options.port.stem if ctx.options.port else None)
    tolerance = int(ctx.config.get("staleness_tolerance_days", 5))
    found = decumulation.budget(
        repos, read, state.as_of(), staleness_tolerance_days=tolerance, price_level=level
    )
    return _render(found, portfolio=name)


# ── the layout ───────────────────────────────────────────────────────────────


def _notes(found: Budget) -> list[str]:
    from portable_core.services.decumulation import LADDER, NOTES

    plan = found.plan
    year = found.year
    stated = plan.rate
    notes = list(NOTES)
    notes.append(
        f"Plan year {year.year} of {plan.years} ({year.begins.isoformat()} to "
        f"{year.ends.isoformat()}), {year.years_left} left with this one; weights "
        f"{plan.shape}. f_t = w_t / sum over k = t..T of w_k / (1 + d)^(k - t)"
        + (", the annuity-due payment PMT(d, n, 1, 0, 1)" if plan.shape == "constant" else "")
        + "."
    )
    notes.append(
        f"d = {found.rate.real_geometric}: real, geometric and annual. Stated as "
        f"{stated.value}, {stated.basis} and {stated.form}, from {stated.source}."
    )
    notes += [f"d: {step}." for step in found.rate.steps]
    if found.ladder_cash_flow is not None:
        assert found.ladder_stated is not None and plan.dollars_of is not None
        how = (
            "stated with --price-level"
            if found.price_level_stated
            else "1, since the plan's dollars are of the as-of month"
        )
        notes.append(
            f"Ladder: the plan states {found.ladder_stated} for year {year.year}, in the "
            f"dollars of {plan.dollars_of.isoformat()}, times the price level "
            f"{found.price_level} ({how}). Until TIPS are held in the book (LP-7), the plan "
            "states the ladder's cash flows; they are not read from holdings."
        )
    ladder = [c for c in found.classes if c.part == LADDER]
    if ladder:
        held = ", ".join(f"{c.asset_class} {c.value}" for c in ladder)
        notes.append(
            f"The ladder's classes hold {found.ladder_value} ({held}). The ladder pays out by "
            "maturing and is held to maturity: it is not part of the sleeve, and none of it "
            "is spent at f_t."
        )
    notes.append(f"Plan: {plan.source}, SHA-256 {plan.sha256}.")
    if found.target is not None:
        notes.append(
            f"The sleeve's target: {found.target.name} ({found.target.path}), SHA-256 "
            f"{found.target.sha256}."
        )
    return notes


def _rows(found: Budget) -> list[dict[str, Any]]:
    from portable_core.services.decumulation import SLEEVE

    rows: list[dict[str, Any]] = [
        {"item": f"Sleeve: {c.asset_class}", "amount": c.value, "rate": None}
        for c in found.classes
        if c.part == SLEEVE
    ]
    rows += [
        {"item": "Sleeve", "amount": found.sleeve_value, "rate": None},
        {"item": "Less the reserve", "amount": found.reserve, "rate": None},
        {"item": "Sleeve to spend", "amount": found.spendable, "rate": None},
        {
            "item": "Sleeve withdrawal",
            "amount": found.sleeve_withdrawal,
            "rate": found.withdrawal_rate,
        },
    ]
    if found.ladder_cash_flow is not None:
        rows.append(
            {"item": "Ladder cash flow", "amount": found.ladder_cash_flow, "rate": None}
        )
    rows.append({"item": "Budget", "amount": found.total, "rate": None})
    return rows


def _data(found: Budget) -> dict[str, Any]:
    from portable_core.services.decumulation import NOTES

    plan = found.plan
    stated = plan.rate
    return {
        "theoretical": {"is_supplemental": True, "statements": list(NOTES)},
        "plan": {
            "path": str(plan.source),
            "sha256": plan.sha256,
            "name": plan.name,
            "start": plan.start.isoformat(),
            "years": plan.years,
            "shape": str(plan.shape),
            "weights": list(plan.weights),
            "dollars_of": None if plan.dollars_of is None else plan.dollars_of.isoformat(),
        },
        "year": {
            "year": found.year.year,
            "years_left": found.year.years_left,
            "begins": found.year.begins.isoformat(),
            "ends": found.year.ends.isoformat(),
        },
        "rate": {
            "stated": {
                "value": stated.value,
                "source": stated.source,
                "basis": str(stated.basis),
                "form": str(stated.form),
                "inflation": stated.inflation,
                "volatility": stated.volatility,
            },
            "d": found.rate.real_geometric,
            "steps": list(found.rate.steps),
        },
        "withdrawal_rate": found.withdrawal_rate,
        "classes": [
            {"asset_class": c.asset_class, "part": c.part, "value": c.value}
            for c in found.classes
        ],
        "sleeve": {
            "value": found.sleeve_value,
            "reserve": found.reserve,
            "spendable": found.spendable,
            "withdrawal": found.sleeve_withdrawal,
            "target": None
            if found.target is None
            else {
                "path": found.target.path,
                "name": found.target.name,
                "sha256": found.target.sha256,
            },
        },
        "ladder": None
        if found.ladder_cash_flow is None
        else {
            "value": found.ladder_value,
            "stated": found.ladder_stated,
            "cash_flow": found.ladder_cash_flow,
            "source": "plan",
        },
        "price_level": {
            "value": found.price_level,
            "stated": found.price_level_stated,
        },
        "budget": found.total,
    }


def _render(found: Budget, *, portfolio: str | None) -> CommandResult:
    year = found.year
    return CommandResult(
        command="budget",
        table=Table(
            title=(
                f"Spending budget: plan year {year.year} of {found.plan.years}, "
                f"{found.as_of.isoformat()} (theoretical, pre-tax, real; "
                f"f_t {rate(found.withdrawal_rate)})"
            ),
            columns=(
                Column("item", "Item"),
                Column("amount", "Amount", ColumnKind.MONEY),
                Column("rate", "Rate", ColumnKind.RATE),
            ),
            rows=tuple(_rows(found)),
            footnotes=tuple(_notes(found)),
        ),
        data=_data(found),
        warnings=found.warnings,
        as_of=found.as_of,
        portfolio=portfolio,
        schema_ref=SCHEMA,
        human_data=False,
    )
