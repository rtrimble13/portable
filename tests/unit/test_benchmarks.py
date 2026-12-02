"""The benchmark returns are set beside: cash at 0% until one is assigned (ADR 0030)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from portable_core.domain.enums import BenchmarkReturnType
from portable_core.domain.models import Benchmark
from portable_core.errors import GipsRefusalError, ValidationError
from portable_core.persistence.repositories import Repositories
from portable_core.services.benchmarks import (
    CASH_ZERO,
    assign,
    history,
    in_effect,
    replaced_assignments,
)

pytestmark = pytest.mark.unit


def _benchmark(repos: Repositories, name: str, return_type: str = "total_return") -> int:
    return repos.benchmarks.add(
        Benchmark(
            benchmark_id=0,
            name=name,
            description=f"{name}, total return",
            return_type=BenchmarkReturnType(return_type),
        )
    )


@pytest.mark.gips
def test_port_gips_g02_no_benchmark_assigned_is_cash_at_zero_labelled_as_such(
    repos: Repositories,
) -> None:
    """PORT-GIPS-G02: never a silent omission. The owner's default, and it says so."""
    current = in_effect(repos, date(2024, 6, 30))

    assert current.benchmark is CASH_ZERO
    assert current.is_default
    assert current.benchmark.name == "Cash (0%)"
    assert "zero in every period" in current.benchmark.description
    assert "Not a Treasury-bill" in current.benchmark.description
    assert "No benchmark has been assigned" in current.disclosure


@pytest.mark.gips
def test_port_gips_g04_leaving_the_default_is_a_change_disclosed_with_date_and_reason(
    repos: Repositories,
) -> None:
    """PORT-GIPS-G04: the default is a benchmark too, so leaving it is a change."""
    index = _benchmark(repos, "Blend 60/40 TR")
    repos.benchmarks.assign(
        index, date(2025, 1, 1), change_type="prospective", change_reason="IPS adopted"
    )

    assert in_effect(repos, date(2024, 12, 31)).benchmark is CASH_ZERO
    assert in_effect(repos, date(2025, 1, 1)).benchmark.name == "Blend 60/40 TR"
    assert [a.disclosure for a in history(repos)][1] == (
        "Benchmark changed on 2025-01-01 from Cash (0%) to Blend 60/40 TR "
        "(prospective): IPS adopted"
    )


@pytest.mark.gips
def test_port_gips_g04_once_one_is_assigned_the_default_no_longer_says_none_is(
    repos: Repositories,
) -> None:
    """Saying "no benchmark has been assigned" beside one that is would be false.

    The default then covers only the days before the first assignment, and says so.
    """
    index = _benchmark(repos, "Blend 60/40 TR")
    repos.benchmarks.assign(
        index, date(2025, 1, 1), change_type="retroactive", change_reason="IPS adopted"
    )

    default = history(repos)[0]
    assert default.is_default
    assert "No benchmark has been assigned" not in default.disclosure
    assert default.disclosure.startswith("Before 2025-01-01, no benchmark was assigned")


@pytest.mark.gips
def test_port_gips_g01_a_price_only_benchmark_is_refused_not_warned_about(
    repos: Repositories,
) -> None:
    """PORT-GIPS-G01, at the one place a benchmark is resolved."""
    index = _benchmark(repos, "S&P 500 price", return_type="price_only")
    repos.benchmarks.assign(
        index, date(2025, 1, 1), change_type="prospective", change_reason="mistake"
    )

    with pytest.raises(GipsRefusalError) as refused:
        in_effect(repos, date(2025, 6, 30))
    assert refused.value.code == "PT-E-GIPS-PRICE-ONLY-BENCHMARK"


def test_two_benchmarks_from_one_date_is_ambiguous(repos: Repositories) -> None:
    for name in ("A TR", "B TR"):
        repos.benchmarks.assign(
            _benchmark(repos, name),
            date(2025, 1, 1),
            change_type="prospective",
            change_reason="x",
        )

    with pytest.raises(ValidationError, match="two benchmarks are assigned from 2025-01-01"):
        history(repos)


# ── ADR 0056: an assignment corrected on its own date ────────────────────────


def _levelled(repos: Repositories, name: str) -> None:
    index = _benchmark(repos, name)
    repos.benchmarks.put_level(index, date(2024, 12, 31), D(100), source="test")


@pytest.mark.gips
def test_port_gips_g04_adr_0056_a_correction_replaces_the_assignment_over_every_day(
    repos: Repositories,
) -> None:
    _levelled(repos, "SPY TR")
    _levelled(repos, "Blend TR")
    assign(repos, "SPY TR", effective_from=date(2025, 1, 2), change_type="retroactive",
           reason="Market reference.")  # fmt: skip
    assign(repos, "Blend TR", effective_from=date(2025, 1, 2), change_type="retroactive",
           reason="What the portfolio holds.", corrects=True)  # fmt: skip

    _cash, current = history(repos)
    assert in_effect(repos, date(2025, 6, 30)).benchmark.name == "Blend TR"
    assert current.disclosure == (
        "Benchmark changed on 2025-01-02 from Cash (0%) to Blend TR (retroactive): What "
        "the portfolio holds. It replaces SPY TR, assigned from the same date on "
        f"{repos.clock.stamp()[:10]}."
    )
    ((replaced),) = replaced_assignments(repos)
    assert (replaced["benchmark"], replaced["replaced_by"]) == ("SPY TR", "Blend TR")


def test_adr_0056_a_correction_of_a_correction_resolves_to_the_last(
    repos: Repositories,
) -> None:
    for name in ("A TR", "B TR", "C TR"):
        _levelled(repos, name)
    on = date(2025, 1, 2)
    assign(repos, "A TR", effective_from=on, change_type="retroactive", reason="a")
    assign(
        repos, "B TR", effective_from=on, change_type="retroactive", reason="b", corrects=True
    )
    assign(
        repos, "C TR", effective_from=on, change_type="retroactive", reason="c", corrects=True
    )
    assert [a.benchmark.name for a in history(repos)] == ["Cash (0%)", "C TR"]
    assert "It replaces B TR" in history(repos)[1].disclosure
    assert len(replaced_assignments(repos)) == 2


def test_adr_0056_what_a_correction_refuses(repos: Repositories) -> None:
    _levelled(repos, "SPY TR")
    _levelled(repos, "Blend TR")
    on = date(2025, 1, 2)
    with pytest.raises(ValidationError, match="nothing is assigned from 2025-01-02"):
        assign(repos, "Blend TR", effective_from=on, change_type="retroactive", reason="x",
               corrects=True)  # fmt: skip
    assign(repos, "SPY TR", effective_from=on, change_type="retroactive", reason="x")
    with pytest.raises(ValidationError, match="already assigned") as plain:
        assign(repos, "Blend TR", effective_from=on, change_type="retroactive", reason="x")
    assert "--corrects" in (plain.value.remedy or "")
    with pytest.raises(ValidationError, match=r"retroactive"):
        assign(repos, "Blend TR", effective_from=on, change_type="prospective", reason="x",
               corrects=True)  # fmt: skip
    with pytest.raises(ValidationError, match="already the benchmark"):
        assign(repos, "SPY TR", effective_from=on, change_type="retroactive", reason="x",
               corrects=True)  # fmt: skip
