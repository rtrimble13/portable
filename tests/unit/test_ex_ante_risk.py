"""The ex-ante volatility of a book, in ``Decimal``. ADR 0067, issue #21.

Held to exact fractions, to its own identities (the contributions sum to the
book's volatility, a correlation matrix is symmetric with ones on its
diagonal), to `po`'s figure for the same book, and to its refusals: a short
sample and an option.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction

import pytest

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.domain.book import CASH, Book, BookLine, BookSource
from portable_core.domain.enums import InstrumentType, OptionRight
from portable_core.domain.models import Instrument, OptionDetail
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_RISKY_SHORT_SAMPLE, E_RISKY_UNSUPPORTED_INSTRUMENT
from portable_core.optimize.estimate import CovarianceMethod, History, estimate_covariance
from portable_core.persistence.repositories import Repositories
from portable_core.services import ex_ante_risk
from portable_core.services.optimization import _figures

pytestmark = pytest.mark.unit

REQUEST = ex_ante_risk.Request(covariance=CovarianceMethod.SAMPLE, months=30)


def _months(n: int) -> tuple[date, ...]:
    ends, year, month = [], 2023, 1
    for _ in range(n):
        first_of_next = date(year + month // 12, month % 12 + 1, 1)
        ends.append(first_of_next - timedelta(days=1))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return tuple(ends)


def _history(n: int, *, cash: bool = True, seed: int = 21) -> History:
    rng = random.Random(seed)
    window = _months(n)
    labels = ("A", "B", "C")
    returns = {a: {m: D(rng.randint(-800, 1000)) / D(10_000) for m in window} for a in labels}
    return History(
        source="by hand",
        assets=(*labels, CASH) if cash else labels,
        months=window,
        returns=returns,
        riskless=frozenset({CASH}) if cash else frozenset(),
    )


def _book(weights: dict[str, str]) -> Book:
    return Book(
        source=BookSource.INDEX,
        name="test",
        as_of=date(2025, 6, 30),
        lines=tuple(BookLine(label=a, weight=D(w)) for a, w in weights.items()),
    )


BOOK = _book({"A": "0.4", "B": "0.3", "C": "0.2", CASH: "0.1"})


def _report(n: int = 30, book: Book = BOOK) -> ex_ante_risk.VolatilityReport:
    history = _history(n, cash=CASH in book.labels)
    covariance = estimate_covariance(history, CovarianceMethod.SAMPLE)
    return ex_ante_risk.volatility(book, covariance, REQUEST)


def test_the_book_variance_is_exact_to_fractions() -> None:
    history = _history(30)
    n = len(history.months)
    weights = {a: Fraction(BOOK.weights[a]) for a in ("A", "B", "C")}
    series = {a: [Fraction(history.returns[a][m]) for m in history.months] for a in weights}
    means = {a: sum(s, Fraction(0)) / n for a, s in series.items()}
    exact = Fraction(0)
    for a in weights:
        for b in weights:
            cov = sum(
                (
                    (x - means[a]) * (y - means[b])
                    for x, y in zip(series[a], series[b], strict=True)
                ),
                Fraction(0),
            ) / (n - 1)
            exact += weights[a] * weights[b] * cov * 12
    found = _report()
    assert abs(Fraction(found.variance) - exact) <= Fraction(1, 10**30)
    with localcontext(PORTABLE_CONTEXT):
        assert found.volatility == found.variance.sqrt()
        assert found.volatility_monthly == (found.variance / 12).sqrt()


def test_the_contributions_sum_to_the_book_volatility() -> None:
    found = _report()
    with localcontext(PORTABLE_CONTEXT):
        total = sum((a.contribution or D(0) for a in found.assets), D(0))
        shares = sum((a.share or D(0) for a in found.assets), D(0))
    assert abs(total - found.volatility) <= D("1E-30")
    assert abs(shares - 1) <= D("1E-30")


def test_cash_has_no_variance_no_contribution_and_no_correlation() -> None:
    found = _report()
    cash = next(a for a in found.assets if a.asset == CASH)
    assert cash.riskless
    assert (cash.volatility, cash.contribution, cash.share) == (D(0), D(0), D(0))
    assert CASH not in found.correlated


def test_the_correlations_are_symmetric_with_ones_on_the_diagonal() -> None:
    found = _report()
    names = found.correlated
    assert names == ("A", "B", "C")
    for i in range(3):
        assert found.correlation[i][i] == 1
        for j in range(3):
            assert found.correlation[i][j] == found.correlation[j][i]
            assert -1 <= found.correlation[i][j] <= 1


def test_po_measures_the_same_book_the_same() -> None:
    """One variance, `po`'s and `risky`'s (ADR 0067 §2, #21)."""
    history = _history(30)
    covariance = estimate_covariance(history, CovarianceMethod.LEDOIT_WOLF)
    risky = ex_ante_risk.volatility(BOOK, covariance, REQUEST)
    po = _figures(BOOK.weights, covariance, None, what="current")
    assert po.volatility == risky.volatility


def test_a_short_sample_is_refused_not_estimated() -> None:
    """#21: a short window is a different estimator, so below 24 months it is refused."""
    with pytest.raises(ValidationError) as refused:
        _report(23)
    assert refused.value.code == E_RISKY_SHORT_SAMPLE
    assert refused.value.context["minimum"] == ex_ante_risk.MIN_OBSERVATIONS == 24
    assert _report(24).observations == 24


def test_a_book_of_cash_alone_is_refused_by_the_estimator() -> None:
    book = _book({CASH: "1"})
    history = History(
        source="by hand",
        assets=(CASH,),
        months=_months(30),
        returns={},
        riskless=frozenset({CASH}),
    )
    with pytest.raises(ValidationError, match="nothing to estimate"):
        estimate_covariance(history, CovarianceMethod.SAMPLE)
    assert book.labels == (CASH,)


def test_the_periodicity_is_recorded_on_the_result() -> None:
    found = _report()
    assert ex_ante_risk.FREQUENCY == "monthly"
    assert found.covariance.provenance.parameter("frequency") == "monthly"
    assert ("frequency", "monthly") in found.request.parameters()


def test_the_hashes_move_with_the_book_and_the_parameters() -> None:
    found = _report()
    other = _report(book=_book({"A": "0.5", "B": "0.2", "C": "0.2", CASH: "0.1"}))
    assert found.hashes.history == other.hashes.history
    assert found.hashes.book != other.hashes.book
    history = _history(30)
    covariance = estimate_covariance(history, CovarianceMethod.SAMPLE)
    stated = ex_ante_risk.Request(covariance=CovarianceMethod.SAMPLE, months=36)
    assert (
        ex_ante_risk.volatility(BOOK, covariance, stated).hashes.parameters
        != found.hashes.parameters
    )


def test_an_option_is_refused_not_linearised(repos: Repositories) -> None:
    """#22: a weight on an option misstates its risk; it is refused until revalued (#24)."""
    stock = repos.instruments.add(
        Instrument(instrument_id=0, symbol="AAPL", instrument_type=InstrumentType.EQUITY)
    )
    option = repos.instruments.add(
        Instrument(
            instrument_id=0,
            symbol="AAPL260116C00200000",
            instrument_type=InstrumentType.OPTION,
            option=OptionDetail(
                underlier_instrument_id=stock,
                option_right=OptionRight.CALL,
                strike=D("200"),
                expiry=date(2026, 1, 16),
                multiplier=D("100"),
            ),
        )
    )
    held = Book(
        source=BookSource.PORTFOLIO,
        name="test",
        as_of=date(2025, 6, 30),
        lines=(
            BookLine(label="AAPL", weight=D("0.9"), instrument_id=stock),
            BookLine(label="AAPL260116C00200000", weight=D("0.1"), instrument_id=option),
        ),
    )
    with pytest.raises(ValidationError) as refused:
        ex_ante_risk.check_instruments(held, repos)
    assert refused.value.code == E_RISKY_UNSUPPORTED_INSTRUMENT
    assert refused.value.context["instruments"] == ["AAPL260116C00200000"]
    assert "#24" in (refused.value.remedy or "")

    stock_only = Book(
        source=BookSource.PORTFOLIO,
        name="test",
        as_of=date(2025, 6, 30),
        lines=(BookLine(label="AAPL", weight=D("1"), instrument_id=stock),),
    )
    ex_ante_risk.check_instruments(stock_only, repos)
