"""The mark-to-liquidation return on the sample. ADR 0053 §3, issue #10 phase 2.

Each liquidation value is set against a reference computed another way: the
embedded gain against `pt holdings`' unrealized gains on the same day, the
embedded tax against `pt lot candidates`, which sells each lot alone through
the same sale path, and each month's return against the formula written out
from the snapshots' market values.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from itertools import pairwise

import pytest

from portable_core.domain.returns import Basis
from portable_core.errors import ValidationError
from portable_core.persistence.connection import open_portfolio
from portable_core.persistence.repositories import Repositories
from portable_core.services.after_tax import (
    AfterTaxRow,
    AfterTaxTable,
    after_tax_table,
    liquidation_dates,
    mark_to_liquidation,
    month_groups,
    month_parts,
)
from portable_core.services.liquidation import EmbeddedTax, embedded_taxes
from portable_core.services.returns import RETURN_CONTEXT
from portable_core.services.sale_candidates import sale_candidates
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

THROUGH = date(2025, 12, 31)


@pytest.fixture(scope="module")
def repos(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Repositories]:
    copy = tmp_path_factory.mktemp("liquidation") / "sample.port"
    shutil.copyfile(ROOT / "examples" / "sample.port", copy)
    con: sqlite3.Connection = open_portfolio(copy)
    try:
        yield Repositories(con)
    finally:
        con.close()


@pytest.fixture(scope="module")
def table(repos: Repositories) -> AfterTaxTable:
    return after_tax_table(repos, through=THROUGH, staleness_days=5, liquidation=True)


def _since(table: AfterTaxTable) -> AfterTaxRow:
    return next(r for r in table.summary if r.row.window.label == "Since inception")


def test_the_embedded_gain_is_the_unrealized_gain_and_its_tax_pt_lot_candidates(
    repos: Repositories, table: AfterTaxTable
) -> None:
    """At each year end: the same lots, sold through the same sale path."""
    years = table.years
    found = embedded_taxes(
        repos, repos.accounts.all(), [y.year_end for y in years], staleness_days=5
    )
    compared = 0
    for year in years:
        embedded = found[year.year_end]
        assert embedded.refusal is None
        assert embedded.gain == year.unrealized_gains
        report, _ = sale_candidates(repos, as_of=year.year_end, staleness_tolerance_days=5)
        if report.short_lots or any(r.wash and r.wash.applied for r in report.rows):
            continue  # candidates leave out short lots and apply washes
        assert embedded.tax == sum(r.estimated_tax for r in report.rows if r.estimated_tax)
        compared += 1
    assert compared >= 3


def test_mark_to_liquidation_identity_for_a_month_without_flows(table: AfterTaxTable) -> None:
    """ADR 0053's test obligation: the gain is the pre-liquidation gain less the change
    in embedded tax, over the liquidation value it started from."""
    row = _since(table)
    assert row.liquidation is not None and row.row.result is not None
    groups = {(g[0].after, g[-1].through): g for g in month_groups(row.row.result)}
    checked = 0
    for month in row.liquidation.months:
        subs = groups[(month.after, month.through)]
        if any(sub.flows for sub in subs):
            continue
        start, end = subs[0].beginning_value, subs[-1].ending_value
        if month_parts(subs, Basis.NET_OF_FEES)[0] != end - start:
            continue  # a fee the basis undoes is a flow too
        with localcontext(RETURN_CONTEXT):
            pre_liquidation_gain = end - start - month.realized_taxes
            gain = pre_liquidation_gain - (month.embedded_end - month.embedded_start)
            # Multiplied through by the days, as every Dietz return here is
            # (ADR 0040 §3), so the one division is the only rounding.
            days = Decimal(month.days)
            assert month.value == gain * days / (days * (start - month.embedded_start))
        # The same gain, as the change in liquidation value less the taxes:
        # an identity, so held exactly, in a context too wide to round.
        with localcontext() as exact:
            exact.prec = 100
            assert (end - start - month.realized_taxes) - (
                month.embedded_end - month.embedded_start
            ) == (end - month.embedded_end) - (start - month.embedded_start) - (
                month.realized_taxes
            )
        checked += 1
    assert checked >= 12


def test_every_row_the_pre_liquidation_return_states_is_taken_to_liquidation(
    table: AfterTaxTable,
) -> None:
    for row in table.rows:
        if row.found is None:
            assert row.liquidation is None and row.liquidation_refusal is row.refusal
            continue
        assert row.liquidation is not None, row.liquidation_refusal
        assert row.liquidation_refusal is None
        months = row.liquidation.months
        result = row.row.result
        assert result is not None
        assert months[0].after == result.start - timedelta(days=1)
        assert months[-1].through == result.end
        assert all(a.through == b.after for a, b in pairwise(months))


def test_a_sheltered_account_is_liquidated_at_market_value(repos: Repositories) -> None:
    """§5: no tax inside, so each month is the net-of-fees Modified Dietz alone."""
    roth = repos.accounts.resolve("Roth IRA")
    found = after_tax_table(
        repos, through=THROUGH, account=roth, staleness_days=5, liquidation=True
    )
    row = _since(found)
    assert row.liquidation is not None
    for month in row.liquidation.months:
        assert not (month.embedded_start or month.embedded_end or month.realized_taxes)
        with localcontext(RETURN_CONTEXT):
            assert month.value == month.gain * month.days / month.capital


def test_securities_moved_in_kind_refuse_the_month(table: AfterTaxTable) -> None:
    """Their embedded tax at the transfer is not stated: refused, never taken at face."""
    row = _since(table)
    result = row.row.result
    assert result is not None
    flow = next(f for sub in result.subperiods for f in sub.flows)
    embedded = {on: _zero(on) for on in liquidation_dates([result])}
    with pytest.raises(ValidationError, match="moved securities in kind") as refused:
        mark_to_liquidation(
            result, table.found, embedded, {flow.txn_id: "txn 1, transfer_in of ACME"}
        )
    assert refused.value.code == "PT-E-AFTER-TAX-NOT-LIQUIDATED"


def test_an_end_whose_embedded_tax_cannot_be_stated_refuses_its_rows(
    repos: Repositories, table: AfterTaxTable
) -> None:
    """A month end is refused, and only the rows reading it carry the refusal."""
    row = _since(table)
    result = row.row.result
    assert result is not None
    dates = liquidation_dates([result])
    found = embedded_taxes(repos, repos.accounts.all(), dates, staleness_days=5)
    june = date(2024, 6, 30)
    why = ValidationError("no price", code="PT-E-PRICE-MISSING")
    found[june] = replace(found[june], gain=None, tax=None, refusal=why)
    with pytest.raises(ValidationError) as refused:
        mark_to_liquidation(result, table.found, found, {})
    assert refused.value is why
    latest = table.fiscal_years[-1].row.result
    assert latest is not None
    assert mark_to_liquidation(latest, table.found, found, {}).months


def _zero(on: date) -> EmbeddedTax:
    return EmbeddedTax(on, Decimal(0), Decimal(0), 0)
