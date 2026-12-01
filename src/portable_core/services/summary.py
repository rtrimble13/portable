"""The one-page summary: every section from the service its own command calls. ADR 0052.

Nothing here computes a figure. Each section is what `pert periods`,
`pert risk`, `pert mwr` or `pt allocation drift` gives on the same date, so
every number on the page equals its own command's; `pert after-tax` included,
whose rows are taken from the same walk as the returns. What this module decides
is which sections a page holds, and that a section which cannot be computed
keeps its place with its reason (§3). Only the returns section refuses the
page: nothing else on it means anything without it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from portable_core.domain.periods import PeriodKind
from portable_core.domain.returns import Basis, MoneyWeightedReturn
from portable_core.errors import PortableError, ValidationError
from portable_core.errors.kinds import E_RETURN_UNDEFINED
from portable_core.persistence.repositories import Repositories
from portable_core.services import allocation, money_weighted, risk
from portable_core.services.after_tax import AfterTaxRow, AfterTaxTable, after_tax_table
from portable_core.services.allocation import DriftReport
from portable_core.services.periods import PeriodRow, PeriodTable, period_table
from portable_core.services.risk import RiskReport

__all__ = ["Level5", "Summary", "summary"]


@dataclass(frozen=True, slots=True)
class Level5:
    """The share of value at level 5 on one day, or why there is none. ``PORT-GIPS-H05``."""

    label: str
    on: date | None
    value: Decimal | None
    share: Decimal | None
    refusal: PortableError | None


@dataclass(frozen=True, slots=True)
class Summary:
    as_of: date
    periods: PeriodTable
    risk: RiskReport | None
    risk_refusal: PortableError | None
    allocation: DriftReport | None
    allocation_refusal: PortableError | None
    allocation_warnings: tuple[str, ...]
    #: Since the current track record began, beside its TWR (PORT-GIPS-C01).
    mwr: MoneyWeightedReturn | None
    mwr_refusal: PortableError | None
    #: At the most recent fiscal year end, then at --as-of (PORT-GIPS-H05).
    level5: tuple[Level5, ...]
    #: Supplemental, from the same walk as ``periods`` (ADR 0053).
    after_tax: AfterTaxTable | None
    after_tax_refusal: PortableError | None

    @property
    def since_inception(self) -> PeriodRow:
        return next(
            row for row in self.periods.summary if row.window.kind is PeriodKind.SINCE_INCEPTION
        )

    @property
    def latest_fiscal_year(self) -> PeriodRow | None:
        measured = [row for row in self.periods.fiscal_years if row.result is not None]
        return measured[-1] if measured else None

    def after_tax_of(self, row: PeriodRow) -> AfterTaxRow | None:
        """The after-tax row measured over *row*'s days, or None when none was taken."""
        if self.after_tax is None:
            return None
        return next((found for found in self.after_tax.rows if found.row is row), None)


def summary(
    repos: Repositories,
    *,
    as_of: date,
    staleness_days: int,
    risk_basis: Basis = Basis.GROSS_OF_FEES,
    estimate: Decimal | None = None,
) -> Summary:
    """Every section of the page as of *as_of*, at portfolio level. ADR 0052 §2.

    Raises:
        PortableError: what `pert periods` raises, when no period can be
            measured. Every other section is refused on its own.
    """
    table = period_table(repos, through=as_of, staleness_days=staleness_days, estimate=estimate)
    try:
        risk_found: RiskReport | None = risk.risk_report(
            repos,
            as_of=as_of,
            staleness_days=staleness_days,
            basis=risk_basis,
            estimate=estimate,
        )
        risk_refusal: PortableError | None = None
    except PortableError as refusal:
        risk_found, risk_refusal = None, refusal
    try:
        drift, warnings = allocation.drift(
            repos, as_of, staleness_tolerance_days=staleness_days, estimate_max_share=estimate
        )
        drift_refusal: PortableError | None = None
    except PortableError as refusal:
        drift, warnings, drift_refusal = None, (), refusal

    try:
        taxed: AfterTaxTable | None = after_tax_table(
            repos,
            through=as_of,
            staleness_days=staleness_days,
            estimate=estimate,
            periods=table,
        )
        taxed_refusal: PortableError | None = None
    except PortableError as refusal:
        taxed, taxed_refusal = None, refusal

    since = next(row for row in table.summary if row.window.kind is PeriodKind.SINCE_INCEPTION)
    mwr: MoneyWeightedReturn | None = None
    mwr_refusal: PortableError | None = since.refusal
    if since.result is not None:
        try:
            # Over the same days as the since-inception TWR: the current record's.
            mwr = money_weighted.money_weighted_return(
                repos,
                start=since.result.start,
                end=since.result.end,
                staleness_days=staleness_days,
                estimate=estimate,
            )
        except PortableError as refusal:
            mwr_refusal = refusal

    measured = [row for row in table.fiscal_years if row.result is not None]
    year_end = (
        _level5("Latest fiscal year end", measured[-1])
        if measured
        else Level5(
            "Latest fiscal year end",
            None,
            None,
            None,
            ValidationError(
                "no fiscal year has been measured yet",
                code=E_RETURN_UNDEFINED,
                remedy="The share is shown at each fiscal year end once one is measured.",
            ),
        )
    )
    return Summary(
        as_of=as_of,
        periods=table,
        risk=risk_found,
        risk_refusal=risk_refusal,
        allocation=drift,
        allocation_refusal=drift_refusal,
        allocation_warnings=tuple(warnings),
        mwr=mwr,
        mwr_refusal=mwr_refusal,
        level5=(year_end, _level5(f"As of {as_of.isoformat()}", since)),
        after_tax=taxed,
        after_tax_refusal=taxed_refusal,
    )


def _level5(label: str, row: PeriodRow) -> Level5:
    """The level-5 share at the last day *row* measured, as its disclosures record it."""
    if row.result is None:
        return Level5(label, None, None, None, row.refusal)
    disclosed = row.result.disclosures
    if disclosed.level5_share is None:
        return Level5(
            label,
            row.result.end,
            disclosed.level5_value,
            None,
            ValidationError(
                f"the portfolio's value on {row.result.end.isoformat()} is zero, so no "
                "share of it is defined",
                code=E_RETURN_UNDEFINED,
                remedy="A share of nothing is not 0%, and is not shown as one.",
            ),
        )
    return Level5(label, row.result.end, disclosed.level5_value, disclosed.level5_share, None)
