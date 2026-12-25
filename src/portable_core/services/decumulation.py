"""The year's ARVA spending budget, from a plan and the book. ADR 0068, issue #124.

The sleeve is spent like an annuity: in plan year ``t`` of ``T`` it pays the
fraction

    f_t = w_t / sum_{k=t..T} w_k / (1 + d)^(k - t)

of what it is worth then (Waring and Siegel 2015; Sharkansky 2025). ``w_k`` is
the plan's weight for year ``k`` and ``d`` the sleeve's expected real,
geometric, annual return. With constant weights ``f_t`` is the annuity-due
payment, Excel's ``PMT(d, n, 1, 0, 1)`` with ``n = T - t + 1``, and in year
``T`` it is 1: the sleeve is spent then and never before.

The budget is the sleeve's withdrawal plus the ladder's cash flow for the
year. Until TIPS are held in the book (LP-7) the plan states that cash flow,
in the dollars of a stated date, brought to the date asked for by a stated
price level (§6).

- **The sleeve is valued as `pt mark` values the book** (ADR 0048 §4): each
  holding at the end of ``--as-of``, split by its classification on that
  date. A holding that cannot be valued refuses the budget; so does one that
  is unclassified, or in a class the plan names for neither the sleeve nor
  the ladder. Nothing is left out to make the sum work.
- **Every figure is `Decimal`**, under the one context (ADR 0005), and ``f_t``
  takes integer powers only.
- **``d`` has no default** (§5). A nominal or arithmetic ``d`` is converted
  here, and every step is printed.

Read-only: nothing is written, and no trade is proposed. `po rebalance
--raise` raises the withdrawal (ADR 0068 §2).
"""

from __future__ import annotations

import calendar
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from portable_core.decimals import money_context
from portable_core.domain.allocation import CASH_CLASS
from portable_core.domain.spending import RateBasis, RateForm, RateStatement, SpendingPlan
from portable_core.errors import DataUnavailableError, PortfolioFileError, ValidationError
from portable_core.errors.kinds import (
    E_PORTFOLIO_NOT_FOUND,
    E_SPEND_INPUT_CHANGED,
    E_SPEND_OUTSIDE_PLAN,
    E_SPEND_PLAN,
    E_SPEND_PRICE_LEVEL,
    E_SPEND_UNASSIGNED,
    E_SPEND_UNPRICED,
)
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import allocation
from portable_core.services import holdings as holdings_service

__all__ = [
    "LADDER",
    "NOTES",
    "SLEEVE",
    "Budget",
    "ClassValue",
    "PlanYear",
    "ResolvedRate",
    "Target",
    "annuity_due_rate",
    "budget",
    "plan_year",
    "resolve_rate",
    "withdrawal_rate",
]

ZERO: Final = Decimal(0)
ONE: Final = Decimal(1)

#: The two parts of the book a plan names.
SLEEVE: Final = "sleeve"
LADDER: Final = "ladder"

#: What every `spend` output says, first (ADR 0068 §10).
NOTES: Final[tuple[str, ...]] = (
    "Theoretical: a plan for spending, not a measurement. Nothing here is a return or a "
    "GIPS figure, and nothing is linked to a track record (PORT-GIPS-J04).",
    "Pre-tax and in real terms: a withdrawal from a tax-deferred account is taxed as "
    "ordinary income, and no tax is deducted here.",
    "Required minimum distributions, contribution limits and early-withdrawal penalties "
    "are outside this budget (#33).",
    "Not investment or tax advice.",
)


# ── the arithmetic ───────────────────────────────────────────────────────────


def withdrawal_rate(weights: Sequence[Decimal], year: int, d: Decimal) -> Decimal:
    """f_t: the share of the sleeve spent in plan year *year* of ``len(weights)``.

    *weights* are w_1 .. w_T, every one positive; *d* is real, geometric and
    annual, above -1.
    """
    years = len(weights)
    if not 1 <= year <= years:
        raise ValueError(f"year {year} is outside a plan of {years} years")
    if d <= -ONE:
        raise ValueError(f"d = {d} is -100% or less")
    with money_context():
        growth = ONE + d
        remaining = sum(
            (weights[k - 1] / growth ** (k - year) for k in range(year, years + 1)), ZERO
        )
        return weights[year - 1] / remaining


def annuity_due_rate(d: Decimal, years: int) -> Decimal:
    """``PMT(d, years, 1, 0, 1)``: the payment, at the start of each year, that spends 1.

    The closed form of :func:`withdrawal_rate` under constant weights, kept as
    its independent check.
    """
    if years < 1:
        raise ValueError("an annuity of no years")
    with money_context():
        if d == 0:
            return ONE / years
        growth = ONE + d
        return d / (growth * (ONE - ONE / growth**years))


@dataclass(frozen=True, slots=True)
class ResolvedRate:
    """``d`` as stated, and as used: real, geometric and annual, with each step."""

    stated: RateStatement
    #: The rate f_t is computed at.
    real_geometric: Decimal
    #: Each conversion, in words, in the order it was made. Empty for a d
    #: stated real and geometric.
    steps: tuple[str, ...]


def resolve_rate(statement: RateStatement) -> ResolvedRate:
    """The real, geometric, annual ``d`` of *statement*, every conversion stated (§5).

    An arithmetic mean is compounded as a lognormal return's would be:
    ``1 + g = (1 + a) / sqrt(1 + (sigma / (1 + a))^2)``, its median. A nominal
    rate is deflated exactly: ``1 + r = (1 + n) / (1 + i)``. Arithmetic first,
    since the volatility is the nominal series'.
    """
    steps: list[str] = []
    with money_context():
        rate = statement.value
        if statement.form is RateForm.ARITHMETIC:
            assert statement.volatility is not None
            sigma = statement.volatility
            growth = ONE + rate
            compounded = growth / (ONE + (sigma / growth) ** 2).sqrt() - ONE
            steps.append(
                f"arithmetic {rate} at volatility {sigma} compounds to geometric "
                f"{compounded}: 1 + g = (1 + a) / sqrt(1 + (sigma / (1 + a))^2), "
                "the median of a lognormal return"
            )
            rate = compounded
        if statement.basis is RateBasis.NOMINAL:
            assert statement.inflation is not None
            inflation = statement.inflation
            real = (ONE + rate) / (ONE + inflation) - ONE
            steps.append(
                f"nominal {rate} less inflation {inflation} is real {real}: "
                "1 + r = (1 + n) / (1 + i)"
            )
            rate = real
    if rate <= -ONE:
        raise ValidationError(
            f"d resolves to {rate}, -100% or less",
            code=E_SPEND_PLAN,
            remedy="Check the rate, its inflation and its volatility.",
        )
    return ResolvedRate(stated=statement, real_geometric=rate, steps=tuple(steps))


# ── the plan's year ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PlanYear:
    """Which plan year a date falls in, and how many are left."""

    #: t, 1 to T.
    year: int
    #: n = T - t + 1, this one included.
    years_left: int
    begins: date
    ends: date


def _anniversary(start: date, years: int) -> date:
    """*start*, *years* years on; a 29 February start falls on the 28th otherwise."""
    year = start.year + years
    return date(year, start.month, min(start.day, calendar.monthrange(year, start.month)[1]))


def plan_year(plan: SpendingPlan, on: date) -> PlanYear:
    """The plan year *on* falls in. Before the start, or after year T, is refused."""
    if on < plan.start:
        raise ValidationError(
            f"{on.isoformat()} is before the plan starts, on {plan.start.isoformat()}",
            code=E_SPEND_OUTSIDE_PLAN,
            remedy="Ask for a date in the plan (--as-of), or move plan.start.",
            as_of=on.isoformat(),
            start=plan.start.isoformat(),
        )
    year = on.year - plan.start.year + 1
    if _anniversary(plan.start, year - 1) > on:
        year -= 1
    if year > plan.years:
        ends = _anniversary(plan.start, plan.years) - timedelta(days=1)
        raise ValidationError(
            f"{on.isoformat()} is after the plan's year {plan.years}, which ended on "
            f"{ends.isoformat()}: the sleeve was spent then",
            code=E_SPEND_OUTSIDE_PLAN,
            remedy=(
                "Extend plan.years, or start a new plan. Past year T there is no sleeve "
                "left to spend, and nothing is computed as if there were."
            ),
            as_of=on.isoformat(),
            years=plan.years,
        )
    return PlanYear(
        year=year,
        years_left=plan.years - year + 1,
        begins=_anniversary(plan.start, year - 1),
        ends=_anniversary(plan.start, year) - timedelta(days=1),
    )


# ── the book ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ClassValue:
    """One class the plan names, and what the book holds of it."""

    asset_class: str
    #: sleeve or ladder.
    part: str
    value: Decimal


@dataclass(frozen=True, slots=True)
class Target:
    """`po`'s target for the sleeve: a `.bmk`, recorded by its hash."""

    path: str
    name: str
    sha256: str


def _target(plan: SpendingPlan) -> Target | None:
    if plan.target is None:
        return None
    path = plan.target
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PortfolioFileError(
            f"{path}, the plan's sleeve.target, cannot be read: {exc.strerror}",
            code=E_PORTFOLIO_NOT_FOUND,
            remedy="Name a .bmk that `po optimize --write-to` wrote, relative to the plan.",
            path=str(path),
        ) from exc
    digest = hashlib.sha256(raw).hexdigest()
    if plan.target_sha256 is not None and digest != plan.target_sha256:
        raise ValidationError(
            f"{path} has changed since the plan named it: its SHA-256 is {digest}, and the "
            f"plan expects {plan.target_sha256}",
            code=E_SPEND_INPUT_CHANGED,
            remedy=(
                "Look at what changed. If the new target is meant, write its hash into "
                "sleeve.target_sha256."
            ),
            path=str(path),
            sha256=digest,
            expected=plan.target_sha256,
        )
    connection = open_index(path, read_only=True)
    try:
        name = IndexRepositories(connection).index_meta().index_name
    finally:
        connection.close()
    return Target(path=str(path), name=name, sha256=digest)


def _by_class(
    repos: Repositories, as_of: date, staleness_tolerance_days: int
) -> tuple[dict[str, Decimal], tuple[str, ...]]:
    """The book's value by class at the end of *as_of*, and the replay's warnings."""
    view, warnings = holdings_service.holdings_on(
        repos, repos.accounts.all(), as_of, staleness_tolerance_days=staleness_tolerance_days
    )
    if view.unvalued:
        named = [
            f"{gap.symbol} in {gap.account}"
            + (f" (newest price {gap.price_date.isoformat()})" if gap.price_date else "")
            for gap in view.unvalued
        ]
        raise DataUnavailableError(
            f"{', '.join(named)} cannot be valued on {as_of.isoformat()}, so the sleeve "
            "has no value",
            code=E_SPEND_UNPRICED,
            remedy=(
                "Price them (`pt price set` or `pt price load`), or ask for a date they are "
                "priced on. A budget over a holding left out would be wrong."
            ),
            unvalued=[
                {"account": g.account, "symbol": g.symbol, "code": g.code}
                for g in view.unvalued
            ],
        )
    by_class: dict[str, Decimal] = {}
    unclassified: list[str] = []
    with money_context():
        for line in view.lines:
            if not line.in_total:
                continue
            assert line.market_value is not None
            shares = allocation.classes_of(repos, line, as_of)
            if shares is None:
                symbol = line.instrument.symbol if line.instrument else "CASH"
                unclassified.append(f"{symbol} in {line.account.name}")
                continue
            for share in shares:
                part = line.market_value * share.weight
                by_class[share.asset_class] = by_class.get(share.asset_class, ZERO) + part
    if unclassified:
        raise ValidationError(
            f"{', '.join(sorted(unclassified))} has no class on {as_of.isoformat()}, so the "
            "plan cannot place it in the sleeve or the ladder",
            code=E_SPEND_UNASSIGNED,
            remedy="Classify it (`pt allocation classify`): nothing is placed by guess.",
            unclassified=sorted(unclassified),
        )
    return by_class, warnings


# ── the budget ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Budget:
    """The year's budget, and every figure it was computed from."""

    plan: SpendingPlan
    as_of: date
    year: PlanYear
    rate: ResolvedRate
    #: f_t.
    withdrawal_rate: Decimal
    classes: tuple[ClassValue, ...]
    sleeve_value: Decimal
    ladder_value: Decimal
    #: The price level on --as-of over that on plan.dollars_of; None when the
    #: plan states no amount in another date's dollars.
    price_level: Decimal | None
    #: Whether the price level was stated (--price-level) or is 1 because
    #: plan.dollars_of is in the as-of month.
    price_level_stated: bool
    #: The reserve in the dollars of --as-of.
    reserve: Decimal
    #: The sleeve less the reserve: what f_t is applied to.
    spendable: Decimal
    sleeve_withdrawal: Decimal
    #: The ladder's cash flow for the year as the plan states it, and in the
    #: dollars of --as-of; None for a plan with no ladder.
    ladder_stated: Decimal | None
    ladder_cash_flow: Decimal | None
    total: Decimal
    target: Target | None
    warnings: tuple[str, ...]


def _price_level(
    plan: SpendingPlan, as_of: date, stated: Decimal | None
) -> tuple[Decimal | None, bool]:
    if stated is not None and stated <= 0:
        raise ValidationError(
            f"--price-level {stated} is not positive",
            code=E_SPEND_PRICE_LEVEL,
            remedy="The price level on --as-of over that on plan.dollars_of: 1.031, say.",
        )
    if plan.dollars_of is None:
        if stated is not None:
            raise ValidationError(
                "--price-level is given and the plan states no plan.dollars_of to apply it to",
                code=E_SPEND_PRICE_LEVEL,
                remedy="Leave it out, or state plan.dollars_of.",
            )
        return None, False
    if stated is not None:
        return stated, True
    if (plan.dollars_of.year, plan.dollars_of.month) == (as_of.year, as_of.month):
        # One month's CPI: the same price level, exactly.
        return ONE, False
    raise ValidationError(
        f"the plan's amounts are in the dollars of {plan.dollars_of.isoformat()}, and "
        f"{as_of.isoformat()} is in another month: no price level brings them to it",
        code=E_SPEND_PRICE_LEVEL,
        remedy=(
            "State it with --price-level: the CPI-U for the as-of month over that for "
            "plan.dollars_of's. Real amounts are never added to today's dollars unconverted."
        ),
        dollars_of=plan.dollars_of.isoformat(),
        as_of=as_of.isoformat(),
    )


def budget(
    repos: Repositories,
    plan: SpendingPlan,
    as_of: date,
    *,
    staleness_tolerance_days: int,
    price_level: Decimal | None = None,
) -> Budget:
    """The budget for the plan year *as_of* falls in, from the book at its end.

    Raises:
        ValidationError: outside the plan (PT-E-SPEND-OUTSIDE-PLAN); a holding
            the plan cannot place (PT-E-SPEND-UNASSIGNED); no price level for
            amounts in another month's dollars (PT-E-SPEND-PRICE-LEVEL); a
            target whose hash has changed (PT-E-SPEND-INPUT-CHANGED); a
            reserve that leaves nothing to spend (PT-E-SPEND-PLAN).
        DataUnavailableError: a holding cannot be valued (PT-E-SPEND-UNPRICED).
    """
    year = plan_year(plan, as_of)
    rate = resolve_rate(plan.rate)
    level, level_stated = _price_level(plan, as_of, price_level)
    target = _target(plan)
    by_class, warnings = _by_class(repos, as_of, staleness_tolerance_days)

    named = set(plan.sleeve_classes) | set(plan.ladder_classes)
    stray = sorted(name for name, value in by_class.items() if name not in named and value != 0)
    if stray:
        raise ValidationError(
            f"the book holds {', '.join(stray)} on {as_of.isoformat()}, which the plan names "
            "for neither the sleeve nor the ladder",
            code=E_SPEND_UNASSIGNED,
            remedy=(
                "Name each class the book holds in sleeve.classes or ladder.classes"
                + (" (cash too)" if CASH_CLASS in stray else "")
                + ". Nothing held is left out of the plan."
            ),
            classes=stray,
        )

    rate_f = withdrawal_rate(plan.weights, year.year, rate.real_geometric)
    classes = tuple(
        [ClassValue(name, SLEEVE, by_class.get(name, ZERO)) for name in plan.sleeve_classes]
        + [ClassValue(name, LADDER, by_class.get(name, ZERO)) for name in plan.ladder_classes]
    )
    with money_context():
        sleeve_value = sum((c.value for c in classes if c.part == SLEEVE), ZERO)
        ladder_value = sum((c.value for c in classes if c.part == LADDER), ZERO)
        reserve = plan.reserve if level is None else plan.reserve * level
        spendable = sleeve_value - reserve
        if spendable <= 0:
            raise ValidationError(
                f"the sleeve is worth {sleeve_value} on {as_of.isoformat()}, and the reserve "
                f"of {reserve} leaves nothing to spend",
                code=E_SPEND_PLAN,
                remedy="Check sleeve.classes and sleeve.reserve.",
                sleeve=str(sleeve_value),
                reserve=str(reserve),
            )
        withdrawal = rate_f * spendable
        if plan.ladder_cash_flows is None:
            stated = None
            ladder = None
            total = withdrawal
        else:
            stated = plan.ladder_cash_flows[year.year - 1]
            ladder = stated if level is None else stated * level
            total = withdrawal + ladder
    return Budget(
        plan=plan,
        as_of=as_of,
        year=year,
        rate=rate,
        withdrawal_rate=rate_f,
        classes=classes,
        sleeve_value=sleeve_value,
        ladder_value=ladder_value,
        price_level=level,
        price_level_stated=level_stated,
        reserve=reserve,
        spendable=spendable,
        sleeve_withdrawal=withdrawal,
        ladder_stated=stated,
        ladder_cash_flow=ladder,
        total=total,
        target=target,
        warnings=warnings,
    )
