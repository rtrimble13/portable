"""A benchmark copied from a `.bmk` index, assigned, and measured over a window.

ADR 0050, phase 3. Import is checked on a copy of the generated
`examples/sample.bmk`. The window arithmetic is checked on levels entered by
hand, so every expected return is a division done here:

    Index TR    2025-01-31  100    2025-02-28  110    2025-03-31  99
                (a daily series with nothing dated on 2025-03-01, a Saturday)
"""

from __future__ import annotations

import re
import shutil
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from portable_core.clock import FixedClock
from portable_core.domain.enums import BenchmarkReturnType
from portable_core.domain.models import Benchmark
from portable_core.domain.periods import FiscalYearEnd
from portable_core.errors import DataUnavailableError, GipsRefusalError, ValidationError
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import benchmarks
from portable_core.services.benchmarks import CASH_ZERO

pytestmark = pytest.mark.unit

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample.bmk"
NAME = "Example cap-weighted five, quarterly"
MARCH = FiscalYearEnd(3)
CLOCK = FixedClock(datetime(2025, 1, 15, tzinfo=UTC))


@pytest.fixture
def port(con: sqlite3.Connection) -> Repositories:
    return Repositories(con, clock=CLOCK)


@pytest.fixture
def index(tmp_path: Path) -> Iterator[IndexRepositories]:
    copy = tmp_path / "sample.bmk"
    shutil.copyfile(SAMPLE, copy)
    con = open_index(copy)
    yield IndexRepositories(con, clock=CLOCK)
    con.close()


def _manual(port: Repositories, name: str, levels: dict[str, str], **fields: object) -> int:
    benchmark_id = port.benchmarks.add(
        Benchmark(
            benchmark_id=0,
            name=name,
            description=f"{name}, total return",
            return_type=BenchmarkReturnType.TOTAL_RETURN,
            is_net_of_withholding=False,
            **fields,  # type: ignore[arg-type]
        )
    )
    for day, level in levels.items():
        port.benchmarks.put_level(
            benchmark_id, date.fromisoformat(day), D(level), source="test"
        )
    return benchmark_id


INDEX = {"2025-01-31": "100", "2025-02-28": "110", "2025-03-31": "99"}


# ── import ───────────────────────────────────────────────────────────────────


def test_an_import_copies_the_total_return_levels_with_the_file_s_hash(
    port: Repositories, index: IndexRepositories
) -> None:
    report = benchmarks.import_index(port, index, year_end=MARCH)

    built = index.levels()
    assert report.created and report.added == len(built) == 250
    assert report.source == f"bmk:{index.inputs_hash()}"
    stored = port.benchmarks.levels(report.benchmark.benchmark_id)
    assert {day: level for day, (level, _) in stored.items()} == {
        row.level_date: row.total_return_level for row in built
    }
    assert {source for _, source in stored.values()} == {report.source}
    assert report.benchmark.return_type is BenchmarkReturnType.TOTAL_RETURN
    assert report.benchmark.is_net_of_withholding is False
    assert report.benchmark.rebalance_rule == "cap-weighted, quarterly"


@pytest.mark.gips
def test_port_gips_g03_an_index_s_composition_is_kept_at_each_year_end(
    port: Repositories, index: IndexRepositories
) -> None:
    """The weights at the last session on or before each fiscal year end it spans."""
    report = benchmarks.import_index(port, index, year_end=MARCH)

    assert report.compositions == (date(2025, 3, 31),)
    (weights,) = port.benchmarks.composition(report.benchmark.benchmark_id).values()
    assert sum(weights.values()) == 1
    assert all(D(0) < w <= 1 for w in weights.values())


def test_a_calendar_year_end_is_read_at_its_last_session(
    port: Repositories, index: IndexRepositories
) -> None:
    report = benchmarks.import_index(port, index, year_end=FiscalYearEnd(12))
    assert report.compositions == (date(2025, 12, 31),)


def test_an_index_that_ends_before_a_year_end_keeps_no_composition(
    port: Repositories, index: IndexRepositories
) -> None:
    index.con.execute("DELETE FROM level WHERE level_date > '2025-06-30'")
    report = benchmarks.import_index(port, index, year_end=FiscalYearEnd(12))
    assert report.compositions == ()


def test_importing_again_adds_nothing_and_changes_nothing(
    port: Repositories, index: IndexRepositories
) -> None:
    first = benchmarks.import_index(port, index, year_end=MARCH)
    again = benchmarks.import_index(port, index, year_end=MARCH)

    assert not again.created
    assert (again.added, again.restated, again.unchanged) == (0, 0, first.added)


def test_a_changed_level_is_refused_unless_restated_and_then_logged(
    port: Repositories, index: IndexRepositories
) -> None:
    first = benchmarks.import_index(port, index, year_end=MARCH)
    index.con.execute(
        "UPDATE level SET total_return_level = '1001' WHERE level_date = '2025-01-03'"
    )

    with pytest.raises(ValidationError) as refused:
        benchmarks.import_index(port, index, year_end=MARCH)
    assert refused.value.code == "PT-E-BENCHMARK-RESTATEMENT"
    assert "2025-01-03" in refused.value.message

    report = benchmarks.import_index(port, index, year_end=MARCH, restate_reason="rebuilt")
    assert report.restated == 1
    benchmark_id = first.benchmark.benchmark_id
    assert port.benchmarks.levels(benchmark_id)[date(2025, 1, 3)][0] == D(1001)
    (logged,) = port.benchmarks.level_restatements(benchmark_id)
    assert (logged["level_date"], logged["new_level"], logged["reason"]) == (
        "2025-01-03",
        "1001",
        "rebuilt",
    )


def test_a_level_the_index_no_longer_has_is_refused(
    port: Repositories, index: IndexRepositories
) -> None:
    benchmarks.import_index(port, index, year_end=MARCH)
    index.con.execute("DELETE FROM level WHERE level_date = '2025-06-30'")

    with pytest.raises(ValidationError, match="no longer has"):
        benchmarks.import_index(port, index, year_end=MARCH, restate_reason="any")


def test_an_import_never_overwrites_a_benchmark_from_elsewhere(
    port: Repositories, index: IndexRepositories
) -> None:
    _manual(port, NAME, INDEX)
    with pytest.raises(ValidationError, match=r"not copied from a \.bmk"):
        benchmarks.import_index(port, index, year_end=MARCH)


def test_an_index_built_from_older_inputs_is_refused(
    port: Repositories, index: IndexRepositories
) -> None:
    index.con.execute("UPDATE build SET inputs_hash = 'stale'")
    with pytest.raises(DataUnavailableError) as refused:
        benchmarks.import_index(port, index, year_end=MARCH)
    assert refused.value.code == "PT-E-INDEX-NOT-BUILT"


# ── assignment ───────────────────────────────────────────────────────────────


def test_an_assignment_names_a_benchmark_with_a_level_before_it(port: Repositories) -> None:
    _manual(port, "Index TR", INDEX)

    with pytest.raises(ValidationError, match="no benchmark 'Nope'"):
        benchmarks.assign(
            port, "Nope", effective_from=date(2025, 2, 1), change_type="prospective", reason="x"
        )
    with pytest.raises(ValidationError, match="no level before 2025-01-31"):
        benchmarks.assign(
            port,
            "Index TR",
            effective_from=date(2025, 1, 31),
            change_type="prospective",
            reason="x",
        )
    with pytest.raises(ValidationError, match="prospective or retroactive"):
        benchmarks.assign(
            port, "Index TR", effective_from=date(2025, 2, 1), change_type="later", reason="x"
        )
    with pytest.raises(ValidationError, match="needs a reason"):
        benchmarks.assign(
            port,
            "Index TR",
            effective_from=date(2025, 2, 1),
            change_type="prospective",
            reason=" ",
        )

    made = benchmarks.assign(
        port,
        "Index TR",
        effective_from=date(2025, 2, 1),
        change_type="prospective",
        reason="IPS",
    )
    assert made.benchmark.name == "Index TR"
    with pytest.raises(ValidationError, match="already assigned"):
        benchmarks.assign(
            port,
            "Index TR",
            effective_from=date(2025, 2, 1),
            change_type="prospective",
            reason="x",
        )


@pytest.mark.gips
def test_port_gips_g01_a_price_only_benchmark_cannot_be_assigned(port: Repositories) -> None:
    _manual(port, "Price", INDEX)
    port.con.execute("UPDATE benchmark SET return_type = 'price_only' WHERE name = 'Price'")
    with pytest.raises(GipsRefusalError) as refused:
        benchmarks.assign(
            port,
            "Price",
            effective_from=date(2025, 2, 1),
            change_type="prospective",
            reason="x",
        )
    assert refused.value.code == "PT-E-GIPS-PRICE-ONLY-BENCHMARK"


# ── the return over a window ─────────────────────────────────────────────────


def _assign(port: Repositories, name: str, on: date, change_type: str = "prospective") -> None:
    benchmarks.assign(port, name, effective_from=on, change_type=change_type, reason="test")


def test_a_window_reads_a_daily_series_at_its_last_level_on_or_before(
    port: Repositories,
) -> None:
    """2025-03-01 is a Saturday: the index stands at Friday's close, 110."""
    _manual(port, "Index TR", INDEX)
    _assign(port, "Index TR", date(2025, 2, 1))

    found = benchmarks.window_return(port, after=date(2025, 3, 1), through=date(2025, 3, 31))

    assert found.value == D(99) / D(110) - 1
    (segment,) = found.segments
    assert segment.start == (date(2025, 2, 28), D(110))
    assert found.refusal is None


def test_a_window_across_a_change_links_each_benchmark_over_its_own_days(
    port: Repositories,
) -> None:
    """Cash (0%) through January, the index from 1 February: (110/100) x (99/110) - 1."""
    _manual(port, "Index TR", INDEX)
    _assign(port, "Index TR", date(2025, 2, 1))

    found = benchmarks.window_return(port, after=date(2024, 12, 31), through=date(2025, 3, 31))

    cash, measured = found.segments
    assert cash.benchmark is CASH_ZERO
    assert (cash.first, cash.last, cash.value) == (date(2025, 1, 1), date(2025, 1, 31), D(0))
    assert (measured.first, measured.last) == (date(2025, 2, 1), date(2025, 3, 31))
    assert found.value == D(99) / D(100) - 1
    assert found.label == "Cash (0%) then Index TR"


def test_a_window_past_the_levels_has_no_benchmark_return_and_says_why(
    port: Repositories,
) -> None:
    _manual(port, "Index TR", INDEX)
    _assign(port, "Index TR", date(2025, 2, 1))

    found = benchmarks.window_return(port, after=date(2025, 2, 28), through=date(2025, 4, 30))

    assert found.value is None
    assert found.refusal is not None
    assert found.refusal.code == "PT-E-BENCHMARK-LEVEL-MISSING"
    assert "2025-01-31 to 2025-03-31" in found.refusal.message


def test_a_monthly_series_is_read_only_on_an_exact_date(port: Repositories) -> None:
    _manual(port, "Monthly TR", INDEX, periodicity="monthly")
    _assign(port, "Monthly TR", date(2025, 2, 1))

    exact = benchmarks.window_return(port, after=date(2025, 2, 28), through=date(2025, 3, 31))
    assert exact.value == D(99) / D(110) - 1

    between = benchmarks.window_return(port, after=date(2025, 3, 1), through=date(2025, 3, 31))
    assert between.value is None
    assert between.refusal is not None
    assert "none is dated then" in between.refusal.message


def test_unassigned_the_benchmark_is_cash_at_zero(port: Repositories) -> None:
    found = benchmarks.window_return(port, after=date(2024, 12, 31), through=date(2025, 3, 31))
    assert found.value == 0
    assert [s.benchmark for s in found.segments] == [CASH_ZERO]


def test_active_return_is_arithmetic() -> None:
    assert benchmarks.active_return(D("0.12"), D("0.0875")) == D("0.0325")


# ── disclosures ──────────────────────────────────────────────────────────────


def _disclosed(port: Repositories, first: date, last: date, as_of: date) -> tuple[str, ...]:
    shown = benchmarks.window_return(port, after=first - timedelta(days=1), through=last)
    return benchmarks.disclosures(port, [shown], first=first, last=last, as_of=as_of)


@pytest.mark.gips
def test_benchmark_change_disclosed_for_required_duration(port: Repositories) -> None:
    """PORT-GIPS-G04, ADR 0050 phase 3 decision 6.

    Prospective: while the report holds returns from before it. Retroactive:
    for a year from when it was recorded (2025-01-15, the clock), and after
    that while the report covers its effective date.
    """
    _manual(port, "Prospective TR", INDEX)
    _manual(port, "Retroactive TR", {"2024-12-31": "100", **INDEX})
    _assign(port, "Prospective TR", date(2025, 2, 1))
    _assign(port, "Retroactive TR", date(2025, 3, 1), change_type="retroactive")

    def changes(first: date, last: date, as_of: date) -> list[str]:
        return [
            " to ".join(found.groups())
            for note in _disclosed(port, first, last, as_of)
            if (
                found := re.match(
                    r"Benchmark changed on \S+ from (.+) to (.+) \((?:pro|retro)", note
                )
            )
        ]

    # Both changes fall inside the report.
    assert changes(date(2025, 1, 1), date(2025, 3, 31), date(2025, 3, 31)) == [
        "Cash (0%) to Prospective TR",
        "Prospective TR to Retroactive TR",
    ]
    # The report starts on the prospective change: nothing before it is shown.
    assert changes(date(2025, 2, 1), date(2025, 3, 31), date(2025, 3, 31)) == [
        "Prospective TR to Retroactive TR",
    ]
    # Inside the year, the retroactive change is disclosed though the report
    # starts after its effective date: the report's days were rewritten.
    assert changes(date(2025, 3, 2), date(2025, 3, 31), date(2026, 1, 14)) == [
        "Prospective TR to Retroactive TR",
    ]
    # A year after it was recorded, only while the report covers its date.
    assert changes(date(2025, 3, 2), date(2025, 3, 31), date(2026, 1, 15)) == []
    assert changes(date(2025, 2, 1), date(2025, 3, 31), date(2026, 1, 15)) == [
        "Prospective TR to Retroactive TR",
    ]
    # A report ending before a change holds none of it.
    assert changes(date(2025, 1, 1), date(2025, 1, 31), date(2025, 1, 31)) == []


@pytest.mark.gips
def test_port_gips_g05_each_benchmark_s_periodicity_and_withholding_are_disclosed(
    port: Repositories,
) -> None:
    _manual(
        port,
        "Quarterly TR",
        {"2024-12-31": "100", "2025-03-31": "103"},
        periodicity="quarterly",
    )
    _assign(port, "Quarterly TR", date(2025, 1, 1))

    notes = _disclosed(port, date(2025, 1, 1), date(2025, 3, 31), date(2025, 3, 31))

    assert "Quarterly TR: Quarterly TR, total return." in notes
    assert (
        "Quarterly TR's returns are calculated quarterly, less frequently than monthly."
        in notes
    )
    assert "Quarterly TR is gross of withholding taxes." in notes


@pytest.mark.gips
def test_port_gips_g02_days_before_any_assignment_say_they_are_cash(port: Repositories) -> None:
    _manual(port, "Index TR", INDEX)
    _assign(port, "Index TR", date(2025, 2, 1))

    notes = _disclosed(port, date(2025, 1, 1), date(2025, 3, 31), date(2025, 3, 31))

    assert notes[0].startswith("Before 2025-02-01, no benchmark was assigned")


def test_an_imported_index_is_described_as_a_custom_index(
    port: Repositories, index: IndexRepositories
) -> None:
    benchmarks.import_index(port, index, year_end=MARCH)
    _assign(port, NAME, date(2025, 1, 3))

    notes = _disclosed(port, date(2025, 1, 3), date(2025, 6, 30), date(2025, 6, 30))

    assert any("A custom index built by `bmk`, cap-weighted, quarterly" in n for n in notes)
    assert f"{NAME} is gross of withholding taxes." in notes
