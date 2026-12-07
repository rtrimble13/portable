"""What `po` reads from the sample files: books and monthly total returns. ADR 0061 §2-§3.

`examples/sample_model.bmk` is the custom-weighted model the generator writes;
`examples/sample.bmk` is the cap-weighted index over the same stocks and
inputs; `examples/sample.port` is the sample portfolio.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import date
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

import pytest

from portable_core.domain.book import CASH, Book, BookLine, BookSource, Need
from portable_core.errors import DataUnavailableError, ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.estimate import CovarianceMethod, Ragged, estimate_covariance
from portable_core.persistence.connection import open_index, open_portfolio
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import optimization_inputs as inputs
from portable_core.services.index_construction import inputs_of
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

EXAMPLES = ROOT / "examples"


def _index(tmp_path: Path, name: str) -> Iterator[IndexRepositories]:
    copy = tmp_path / name
    shutil.copyfile(EXAMPLES / name, copy)
    con = open_index(copy, read_only=True)
    try:
        yield IndexRepositories(con)
    finally:
        con.close()


@pytest.fixture
def model(tmp_path: Path) -> Iterator[IndexRepositories]:
    yield from _index(tmp_path, "sample_model.bmk")


@pytest.fixture
def cap(tmp_path: Path) -> Iterator[IndexRepositories]:
    yield from _index(tmp_path, "sample.bmk")


@pytest.fixture
def port(tmp_path: Path) -> Iterator[Repositories]:
    copy = tmp_path / "sample.port"
    shutil.copyfile(EXAMPLES / "sample.port", copy)
    con = open_portfolio(copy, read_only=True)
    try:
        yield Repositories(con)
    finally:
        con.close()


# ── books ────────────────────────────────────────────────────────────────────


def test_weights_read_from_the_sample_bmk_equal_its_declared_membership(
    model: IndexRepositories,
) -> None:
    for on, recon in ((date(2025, 3, 31), 0), (date(2025, 7, 1), 1), (date(2025, 12, 31), 1)):
        book = inputs.book_from_index(model, on)
        declared = model.reconstitutions()[recon]
        assert book.weights == {
            model.security(m.security_id).symbol: m.weight for m in declared.members
        }
        assert book.source is BookSource.INDEX
        assert book.total_weight == D(1)
    assert inputs.book_from_index(model, date(2025, 3, 31)).weights == {
        "ALFA": D("0.40"),
        "BRAV": D("0.25"),
        "CHAR": D("0.20"),
        "DELT": D("0.15"),
    }


def test_an_index_weighted_by_prices_is_refused_as_a_book(cap: IndexRepositories) -> None:
    with pytest.raises(ValidationError) as refused:
        inputs.book_from_index(cap, date(2025, 6, 30))
    assert refused.value.code == E_OPT_INPUT
    assert "cap-weighted" in refused.value.message
    assert "custom" in (refused.value.remedy or "")


def test_a_bmk_input_refuses_a_tax_request_with_its_reason(model: IndexRepositories) -> None:
    book = inputs.book_from_index(model, date(2025, 12, 31))
    for need in (Need.TAX, Need.LOTS, Need.ACCOUNTS, Need.TRADES):
        with pytest.raises(ValidationError) as refused:
            book.require(need)
        assert refused.value.code == E_OPT_INPUT
        assert "holds weights alone" in refused.value.message
        assert str(need) in refused.value.message
        assert ".port" in (refused.value.remedy or "")


def test_a_book_from_the_sample_port_keeps_its_cash(port: Repositories) -> None:
    book = inputs.book_from_portfolio(
        port, date(2025, 12, 31), name="sample", staleness_tolerance_days=5
    )
    assert book.source is BookSource.PORTFOLIO
    assert CASH in book.labels
    assert book.labels[-1] == CASH
    with localcontext() as ctx:
        ctx.prec = 40
        assert abs(book.total_weight - 1) < D("1E-25")
        assert book.total_market_value is not None
        for line in book.lines:
            assert line.market_value is not None
            assert abs(line.weight * book.total_market_value - line.market_value) < D("1E-20")
    for need in Need:
        book.require(need)  # a .port answers every need: `po propose` reads them


def test_a_portfolio_held_nowhere_in_the_bmk_is_refused(
    port: Repositories, cap: IndexRepositories
) -> None:
    book = inputs.book_from_portfolio(
        port, date(2025, 12, 31), name="sample", staleness_tolerance_days=5
    )
    with pytest.raises(ValidationError) as refused:
        inputs.history_for(book, cap, through=date(2025, 12, 31))
    assert refused.value.code == E_OPT_INPUT
    assert "VTI" in refused.value.message


# ── total returns ────────────────────────────────────────────────────────────


def _close(repos: IndexRepositories, symbol: str, on: date) -> D:
    sid = repos.resolve(symbol, on)[0].security_id
    return repos.closes()[(sid, on)].close


def test_monthly_total_returns_by_hand(model: IndexRepositories) -> None:
    """ALFA in February goes ex 0.50 on 02-06: one share becomes 1 + 0.50 / close(02-06)
    shares at that close. BRAV in March splits 2-for-1 at the open of 03-03."""
    inputs_ = inputs_of(model)
    months = (date(2025, 2, 28), date(2025, 3, 31))
    alfa = inputs.monthly_total_returns(
        inputs_, model.resolve("ALFA", months[0])[0].security_id, months
    )
    brav = inputs.monthly_total_returns(
        inputs_, model.resolve("BRAV", months[0])[0].security_id, months
    )
    with localcontext() as ctx:
        ctx.prec = 40
        start, end = (
            _close(model, "ALFA", date(2025, 1, 31)),
            _close(model, "ALFA", date(2025, 2, 28)),
        )
        ex = _close(model, "ALFA", date(2025, 2, 6))
        want_alfa = end / start * (1 + D("0.50") / ex) - 1
        want_brav = (
            2
            * _close(model, "BRAV", date(2025, 3, 31))
            / _close(model, "BRAV", date(2025, 2, 28))
            - 1
        )
    assert abs(alfa[months[0]] - want_alfa) < D("1E-20")
    assert abs(brav[months[1]] - want_brav) < D("1E-20")


def test_a_month_before_the_first_close_has_no_return(model: IndexRepositories) -> None:
    book = inputs.book_from_index(model, date(2025, 12, 31))
    history = inputs.history_for(book, model, through=date(2025, 12, 31), months=12)
    assert history.months[0] == date(2025, 1, 31)
    for label in book.labels:
        # The base date is 2025-01-02: January has no close before it.
        assert date(2025, 1, 31) not in history.returns[label]
        assert history.observations(label) == 11


def test_short_history_on_the_sample_is_reported(model: IndexRepositories) -> None:
    book = inputs.book_from_index(model, date(2025, 12, 31))
    history = inputs.history_for(book, model, through=date(2025, 12, 31))
    assert len(history.months) == inputs.DEFAULT_MONTHS
    with pytest.raises(ValidationError, match="ragged"):
        estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    estimate = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF, ragged=Ragged.COMMON)
    assert set(estimate.short) == set(book.labels)
    assert estimate.provenance.observations == 11
    assert estimate.provenance.first_month == date(2025, 2, 28)
    assert "stored unadjusted closes, splits and dividends" in estimate.provenance.source


def test_a_portfolio_book_matches_by_symbol_and_its_cash_is_riskless(
    model: IndexRepositories,
) -> None:
    book = Book(
        source=BookSource.PORTFOLIO,
        name="hand-made",
        as_of=date(2025, 12, 31),
        lines=(
            BookLine("ALFA", D("0.6"), instrument_id=1),
            BookLine("BRAV", D("0.3"), instrument_id=2),
            BookLine(CASH, D("0.1")),
        ),
    )
    history = inputs.history_for(book, model, through=date(2025, 12, 31), months=11)
    assert history.riskless == frozenset({CASH})
    estimate = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    assert estimate.matrix[2] == (D(0), D(0), D(0))
    assert estimate.matrix[0][0] > 0


def test_a_window_past_the_calendar_is_refused(model: IndexRepositories) -> None:
    book = inputs.book_from_index(model, date(2025, 12, 31))
    with pytest.raises(DataUnavailableError, match="reaches 2025-12-31"):
        inputs.history_for(book, model, through=date(2026, 2, 28), months=12)


def test_window_months_end_at_the_last_month_end_on_or_before() -> None:
    assert inputs.window_months(date(2026, 12, 5), 2) == (
        date(2026, 10, 31),
        date(2026, 11, 30),
    )
    assert inputs.window_months(date(2026, 11, 30), 1) == (date(2026, 11, 30),)
    assert inputs.window_months(date(2024, 3, 1), 2) == (date(2024, 1, 31), date(2024, 2, 29))
