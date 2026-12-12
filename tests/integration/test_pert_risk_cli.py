"""`pert risk` on the sample, through the real CLI. ADR 0051.

The sample's record begins on 2021-01-04, so January 2021 is partial and the
first 36 counted months run from February 2021. The year ends 2021-2023 have
no three-year figure, each with its reason; 2024 and 2025 have one. The
benchmark is Cash (0%) before 2025-01-03 and the sample index after
(ADR 0050, phase 3).

Each figure is checked against a reference computed another way: every month
measured by its own `time_weighted_return`, not the report's walk, and the
deviation by `statistics.stdev`.
"""

from __future__ import annotations

import shutil
import sqlite3
import statistics
from collections.abc import Iterator
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from portable_core.domain.dates import month_end
from portable_core.domain.returns import Basis
from portable_core.persistence.connection import open_portfolio
from portable_core.persistence.repositories import Repositories
from portable_core.services.returns import RETURN_CONTEXT, time_weighted_return
from tests.integration.conftest import ROOT, CliRunner
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

SAMPLE = ROOT / "examples" / "sample.port"
SAMPLE_BMK = ROOT / "examples" / "sample.bmk"
TOLERANCE = Decimal("1e-30")


@pytest.fixture
def sample(tmp_path: Path) -> str:
    copy = tmp_path / "sample.port"
    shutil.copyfile(SAMPLE, copy)
    return str(copy)


@pytest.fixture
def repos(sample: str) -> Iterator[Repositories]:
    con = open_portfolio(sample)
    try:
        yield Repositories(con)
    finally:
        con.close()


def _risk(run_pert: CliRunner, sample: str, *args: str) -> dict[str, Any]:
    payload = run_pert("--port", sample, "--as-of", "2025-12-31", "risk", *args).json()
    assert payload["$schema"] == "risk-1.2.json"
    errors = sorted(_validator("risk-1.2.json").iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    data: dict[str, Any] = payload["data"]
    return data


def _months(last: date, count: int) -> list[tuple[date, date]]:
    found = []
    end = last
    for _ in range(count):
        first = end.replace(day=1)
        found.append((first, end))
        end = first - timedelta(days=1)
    return list(reversed(found))


def _tr(on: date) -> Decimal:
    """The sample index's level at the close of *on*: its last on or before."""
    with closing(sqlite3.connect(SAMPLE_BMK)) as con:
        (level,) = con.execute(
            "SELECT total_return_level FROM level WHERE level_date <= ? "
            "ORDER BY level_date DESC LIMIT 1",
            (on.isoformat(),),
        ).fetchone()
    return Decimal(level)


@pytest.mark.gips
def test_port_gips_f01_stddev_is_from_36_monthly_returns_times_root_12(
    run_pert: CliRunner, sample: str, repos: Repositories
) -> None:
    """2025's row: January 2023 to December 2025, each month its own TWR."""
    row = next(r for r in _risk(run_pert, sample)["rows"] if r["label"] == "2025")
    months = _months(date(2025, 12, 31), 36)
    assert row["from"] == months[0][0].isoformat() == "2023-01-01"
    measured = [
        time_weighted_return(repos, start=first, end=last, staleness_days=5).return_for(
            Basis.GROSS_OF_FEES
        )
        for first, last in months
    ]
    with localcontext(RETURN_CONTEXT):
        reference = statistics.stdev(measured) * Decimal(12).sqrt()
        assert abs(Decimal(row["portfolio"]["deviation"]) - reference) < TOLERANCE


@pytest.mark.gips
def test_port_gips_f01_benchmark_stddev_from_the_same_months(
    run_pert: CliRunner, sample: str
) -> None:
    """Cash (0%) through 2024, then the index: 2025-01-02's close to each month end."""
    row = next(r for r in _risk(run_pert, sample)["rows"] if r["label"] == "2025")
    with localcontext(RETURN_CONTEXT):
        index = [_tr(date(2025, 1, 31)) / _tr(date(2025, 1, 2)) - 1]
        for first, last in _months(date(2025, 12, 31), 11):
            index.append(_tr(last) / _tr(first - timedelta(days=1)) - 1)
        reference = statistics.stdev([Decimal(0)] * 24 + index) * Decimal(12).sqrt()
        assert abs(Decimal(row["benchmark"]["deviation"]) - reference) < TOLERANCE
    # 2024's 36 months are all Cash (0%): exactly no variation.
    cash = next(r for r in _risk(run_pert, sample)["rows"] if r["label"] == "2024")
    assert cash["benchmark"]["deviation"] == "0"


@pytest.mark.gips
def test_missing_stddev_emits_disclosure(run_pert: CliRunner, sample: str) -> None:
    """PORT-GIPS-F02: 35 months is a null with its reason and the disclosure, never 0."""
    rows = {r["label"]: r for r in _risk(run_pert, sample)["rows"]}

    short = rows["2023"]
    assert short["months_counted"] == 35
    assert short["portfolio"]["deviation"] is None
    assert short["portfolio"]["deviation_refusal"]["code"] == "PT-E-RISK-TOO-FEW-MONTHS"
    assert "January 2021 does not count" in short["portfolio"]["deviation_refusal"]["message"]
    assert short["disclosure"].startswith(
        "The three-year annualized ex-post standard deviation as of 2023-12-31 is not "
        "presented because 36 monthly returns are not available"
    )
    # 2022 holds two annual periods of performance: a reason, but no F02 disclosure.
    assert rows["2022"]["portfolio"]["deviation_refusal"] is not None
    assert rows["2022"]["disclosure"] is None

    table = run_pert("--port", sample, "--as-of", "2025-12-31", "risk", fmt="table").stdout
    [line] = [line for line in table.splitlines() if line.startswith("2023 [")]
    assert "—" in line and "0.00%" not in line


def test_a_month_that_cannot_be_measured_breaks_the_run(
    run_pert: CliRunner, sample: str
) -> None:
    """A missing snapshot in June 2024 leaves 2025 with 18 months, July 2024 on."""
    with closing(sqlite3.connect(sample)) as con:
        con.execute("DELETE FROM valuation_snapshot WHERE snapshot_date = '2024-06-14'")
        con.commit()
    rows = {r["label"]: r for r in _risk(run_pert, sample)["rows"]}

    row = rows["2025"]
    assert row["months_counted"] == 18
    assert row["portfolio"]["deviation"] is None
    assert "June 2024 does not count" in row["portfolio"]["deviation_refusal"]["message"]
    assert row["benchmark"]["deviation"] is None


def test_monthly_drawdown_by_hand_from_the_reported_months(
    run_pert: CliRunner, sample: str
) -> None:
    data = _risk(run_pert, sample)
    months = {m["to"]: m for m in data["months"]}
    row = next(r for r in data["rows"] if r["label"] == "2024")
    with localcontext(RETURN_CONTEXT):
        wealth, peak = Decimal(1), (Decimal(1), "2021-12-31")
        worst: tuple[Decimal, str | None, str | None] = (Decimal(0), None, None)
        for _, last in _months(date(2024, 12, 31), 36):
            wealth *= 1 + Decimal(months[last.isoformat()]["return"])
            if wealth >= peak[0]:
                peak = (wealth, last.isoformat())
            elif wealth / peak[0] - 1 < worst[0]:
                worst = (wealth / peak[0] - 1, peak[1], last.isoformat())
    drawdown = row["portfolio"]["drawdown"]
    assert Decimal(drawdown["depth"]) == worst[0]
    assert (drawdown["peak"], drawdown["trough"]) == worst[1:]
    assert drawdown["periodicity"] == "monthly"


def test_a_daily_drawdown_reads_every_valuation_day_and_falls_at_least_as_far(
    run_pert: CliRunner, sample: str
) -> None:
    """Month ends are valuation days, so the daily trough is the monthly's or deeper."""
    monthly = _risk(run_pert, sample)
    daily = _risk(run_pert, sample, "--drawdown", "daily")
    assert daily["drawdown_periodicity"] == "daily"
    for by_month, by_day in zip(monthly["rows"], daily["rows"], strict=True):
        if by_month["portfolio"]["drawdown"] is None:
            continue
        month_dd, day_dd = by_month["portfolio"]["drawdown"], by_day["portfolio"]["drawdown"]
        assert day_dd["periodicity"] == "daily"
        assert day_dd["points"] > month_dd["points"]
        assert Decimal(day_dd["depth"]) <= Decimal(month_dd["depth"])
        # The standard deviation is monthly whatever --drawdown says.
        assert by_day["portfolio"]["deviation"] == by_month["portfolio"]["deviation"]
        benchmark = by_day["benchmark"]["drawdown"]
        assert benchmark["points"] == day_dd["points"]


def test_an_account_has_no_benchmark_figures_and_says_why(
    run_pert: CliRunner, sample: str
) -> None:
    data = _risk(run_pert, sample, "--account", "Rollover IRA")
    for row in data["rows"]:
        refusal = row["benchmark"]["deviation_refusal"]
        assert row["benchmark"]["deviation"] is None
        assert refusal is not None
    measured = [r for r in data["rows"] if r["portfolio"]["deviation"] is not None]
    assert measured
    assert all(
        r["benchmark"]["deviation_refusal"]["code"] == "PT-E-BENCHMARK-PORTFOLIO-ONLY"
        for r in measured
    )


def test_the_basis_is_gross_of_fees_and_said_so(run_pert: CliRunner, sample: str) -> None:
    """PORT-GIPS-F04: the recommended basis by default, chosen otherwise, always stated."""
    assert _risk(run_pert, sample)["basis"] == "gross_of_fees"
    assert _risk(run_pert, sample, "--basis", "net_of_fees")["basis"] == "net_of_fees"
    table = run_pert("--port", sample, "--as-of", "2025-12-31", "risk", fmt="table").stdout
    assert "Every figure is computed at gross-of-fees (PORT-GIPS-F04)." in table


def test_the_latest_month_end_is_a_row_of_its_own(run_pert: CliRunner, sample: str) -> None:
    """Mid-month, the report runs to the last month end, and labels it as no year end."""
    payload = run_pert("--port", sample, "--as-of", "2025-11-15", "risk").json()
    data = payload["data"]
    assert data["through"] == "2025-10-31"
    latest = data["rows"][-1]
    assert (latest["label"], latest["as_of"], latest["is_annual_period_end"]) == (
        "Latest month end",
        "2025-10-31",
        False,
    )
    assert month_end(date.fromisoformat(latest["as_of"])) == date(2025, 10, 31)


# ── the Sharpe ratio (phase 2) ───────────────────────────────────────────────

SAMPLE_RF = ROOT / "examples" / "sample_rf.bmk"


def _rf(on: date) -> Decimal:
    """The sample rate's level at the close of *on*: its last on or before."""
    with closing(sqlite3.connect(SAMPLE_RF)) as con:
        (level,) = con.execute(
            "SELECT total_return_level FROM level WHERE level_date <= ? "
            "ORDER BY level_date DESC LIMIT 1",
            (on.isoformat(),),
        ).fetchone()
    return Decimal(level)


def test_the_sharpe_ratio_by_hand_from_the_two_index_files(
    run_pert: CliRunner, sample: str, repos: Repositories
) -> None:
    """2025's row: each month's TWR less the rate's month, sqrt(12) x mean over stdev."""
    row = next(r for r in _risk(run_pert, sample)["rows"] if r["label"] == "2025")
    months = _months(date(2025, 12, 31), 36)
    with localcontext(RETURN_CONTEXT):
        rates = [_rf(last) / _rf(first - timedelta(days=1)) - 1 for first, last in months]
        excess = [
            time_weighted_return(repos, start=first, end=last, staleness_days=5).return_for(
                Basis.GROSS_OF_FEES
            )
            - rate
            for (first, last), rate in zip(months, rates, strict=True)
        ]
        reference = Decimal(12).sqrt() * statistics.mean(excess) / statistics.stdev(excess)
        assert abs(Decimal(row["portfolio"]["sharpe"]) - reference) < Decimal("1e-28")


@pytest.mark.gips
def test_risk_free_rate_named_in_output(run_pert: CliRunner, sample: str) -> None:
    """PORT-GIPS-F05: the rate's name, what it holds, its source hash, beside every ratio."""
    data = _risk(run_pert, sample)
    (rate,) = data["risk_free"]
    assert rate["name"] == "Example T-bills (BILL), total return"
    assert rate["source"] == "bmk"
    (named,) = data["risk_free_disclosures"]
    with closing(sqlite3.connect(SAMPLE_RF)) as con:
        (inputs,) = con.execute("SELECT inputs_hash FROM build").fetchone()
    assert f"bmk:{inputs}" in named
    assert "net of its expenses" in named
    table = run_pert("--port", sample, "--as-of", "2025-12-31", "risk", fmt="table").stdout
    assert named in table


def test_no_rate_no_ratio(run_pert: CliRunner, sample: str) -> None:
    """ADR 0051 §3: never computed over an assumed 0%."""
    with closing(sqlite3.connect(sample)) as con:
        con.execute("DELETE FROM risk_free_assignment")
        con.commit()
    data = _risk(run_pert, sample)
    measured = [r for r in data["rows"] if r["portfolio"]["deviation"] is not None]
    assert measured
    for row in measured:
        for side in ("portfolio", "benchmark"):
            assert row[side]["sharpe"] is None
            assert row[side]["sharpe_refusal"]["code"] == "PT-E-RISK-NO-RISK-FREE"
    assert data["risk_free"] == []
    assert data["risk_free_disclosures"][0].startswith("No risk-free rate is assigned")


def test_pt_risk_free_assign_refuses_what_cannot_stand(
    portfolio: Path, run_pt: CliRunner
) -> None:
    port = str(portfolio)
    refused = run_pt(
        "--port", port, "risk-free", "assign", "Nope", "--effective-from", "2025-01-02",
        "--reason", "x", "--yes", expect=4,
    )  # fmt: skip
    assert refused.json()["error"]["code"] == "PT-E-RISK-FREE-ASSIGNMENT"

    run_pt("--port", port, "benchmark", "import", str(SAMPLE_RF), "--yes").ok()
    name = "Example T-bills (BILL), total return"
    early = run_pt(
        "--port", port, "risk-free", "assign", name, "--effective-from", "2020-12-31",
        "--reason", "x", "--yes", expect=4,
    )  # fmt: skip
    assert "no level before 2020-12-31" in early.json()["error"]["message"]

    run_pt(
        "--port", port, "risk-free", "assign", name, "--effective-from", "2021-01-04",
        "--reason", "Cash alternative", "--yes",
    ).ok()  # fmt: skip
    shown = run_pt("--port", port, "--as-of", "2025-12-31", "risk-free", "show").data
    assert shown["in_effect"] == name
    # The rate is not the benchmark.
    assert run_pt("--port", port, "benchmark", "show").data["in_effect"] == "Cash (0%)"


# ── relative to the benchmark (ADR 0054) ─────────────────────────────────────


@pytest.mark.gips
def test_port_gips_g02_a_month_at_cash_refuses_every_relative_figure(
    run_pert: CliRunner, sample: str
) -> None:
    """The sample's benchmark is Cash (0%) before 2025-01-03: no row compares anything."""
    rows = [r for r in _risk(run_pert, sample)["rows"] if r["months_counted"] == 36]
    assert [r["label"] for r in rows] == ["2024", "2025"]
    for row in rows:
        relative = row["relative"]
        assert relative["tracking_error"] is None
        refusal = relative["tracking_error_refusal"]
        assert refusal["code"] == "PT-E-RISK-BENCHMARK-DEFAULT"
        assert refusal["context"]["benchmark_from"] == "2025-01-03"
        for figure in (
            "information_ratio", "up_capture", "down_capture",
            "beta", "jensens_alpha", "treynor", "m_squared",
        ):  # fmt: skip
            assert relative[figure] is None
            assert relative[f"{figure}_refusal"]["code"] == "PT-E-RISK-BENCHMARK-DEFAULT"
    assert rows[1]["relative"]["tracking_error_refusal"]["context"]["months"] == 25


def test_relative_figures_at_account_level_are_portfolio_only(
    run_pert: CliRunner, sample: str
) -> None:
    for row in _risk(run_pert, sample, "--account", "Rollover IRA")["rows"]:
        if row["months_counted"] == 36:
            refusal = row["relative"]["tracking_error_refusal"]
            assert refusal["code"] == "PT-E-BENCHMARK-PORTFOLIO-ONLY"


@pytest.fixture
def bills_from_inception(run_pt: CliRunner, sample: str) -> str:
    """The sample with its T-bill index as the benchmark from inception (ADR 0054, answer 1)."""
    run_pt(
        "--port", sample, "--as-of", "2025-12-31", "benchmark", "assign",
        "Example T-bills (BILL), total return", "--effective-from", "2021-01-04",
        "--change-type", "retroactive", "--reason", "a benchmark beside every month",
        "--yes",
    ).ok()  # fmt: skip
    return sample


def test_relative_figures_by_hand_against_the_two_files(
    run_pert: CliRunner, bills_from_inception: str, repos: Repositories
) -> None:
    """2024's row: every month's TWR, and the index's month read from sample_rf.bmk.

    The benchmark is the T-bill index alone over 2022-2024, so both legs are
    computed outside the report. It never fell, so down capture is refused.
    """
    row = next(r for r in _risk(run_pert, bills_from_inception)["rows"] if r["label"] == "2024")
    relative = row["relative"]
    months = _months(date(2024, 12, 31), 36)
    with localcontext(RETURN_CONTEXT):
        mine = [
            time_weighted_return(repos, start=first, end=last, staleness_days=5).return_for(
                Basis.GROSS_OF_FEES
            )
            for first, last in months
        ]
        theirs = [_rf(last) / _rf(first - timedelta(days=1)) - 1 for first, last in months]
        active = [p - b for p, b in zip(mine, theirs, strict=True)]
        error = statistics.stdev(active) * Decimal(12).sqrt()
    assert abs(Decimal(relative["tracking_error"]) - error) < Decimal("1e-28")

    def annualized_mean(values: list[Decimal]) -> float:
        growth = 1.0
        for value in values:
            growth *= 1 + float(value)
        return float(growth ** (12 / len(values)) - 1)

    up = [(p, b) for p, b in zip(mine, theirs, strict=True) if b > 0]
    assert relative["up_months"] == len(up) == 36 - relative["flat_months"]
    expected = annualized_mean([p for p, _ in up]) / annualized_mean([b for _, b in up])
    assert abs(float(relative["up_capture"]) - expected) < 1e-10
    assert relative["down_months"] == 0
    assert relative["down_capture_refusal"]["code"] == "PT-E-RISK-NO-DOWN-MONTHS"

    active_annual = annualized_mean(mine) - annualized_mean(theirs)
    assert abs(float(relative["active_annualized"]) - active_annual) < 1e-12
    assert abs(float(relative["information_ratio"]) - active_annual / float(error)) < 1e-10


# ── ADR 0065: Sortino, Calmar, beta, Jensen's alpha, Treynor and M² ──────────


def test_sortino_and_calmar_by_hand_from_the_reported_months(
    run_pert: CliRunner, sample: str
) -> None:
    """2025's row: each month's return as reported, less the rate's month read from its file."""
    data = _risk(run_pert, sample)
    months = {m["to"]: m for m in data["months"]}
    row = next(r for r in data["rows"] if r["label"] == "2025")
    window = _months(date(2025, 12, 31), 36)
    with localcontext(RETURN_CONTEXT):
        mine = [Decimal(months[last.isoformat()]["return"]) for _, last in window]
        rates = [_rf(last) / _rf(first - timedelta(days=1)) - 1 for first, last in window]
        excess = [p - r for p, r in zip(mine, rates, strict=True)]
        shortfall = sum((e * e for e in excess if e < 0), Decimal(0)) / 36
        downside = (shortfall * 12).sqrt()
        sortino = 12 * statistics.mean(excess) / downside
        growth = Decimal(1)
        for value in mine:
            growth *= 1 + value
        rate = growth ** (Decimal(1) / 3) - 1
    side = row["portfolio"]
    assert abs(Decimal(side["downside_deviation"]) - downside) < Decimal("1e-30")
    assert abs(Decimal(side["sortino"]) - sortino) < Decimal("1e-28")
    assert abs(Decimal(side["annualized_return"]) - rate) < Decimal("1e-30")
    depth = -Decimal(side["drawdown"]["depth"])
    assert depth > 0
    assert abs(Decimal(side["calmar"]) - rate / depth) < Decimal("1e-28")
    assert data["risk_adjusted"]["calmar"].endswith("at drawdown_periodicity")


def test_a_benchmark_that_never_fell_has_no_calmar_ratio(
    run_pert: CliRunner, sample: str
) -> None:
    """The sample's 2025 benchmark is Cash (0%) and then an index that rose month on month."""
    row = next(r for r in _risk(run_pert, sample)["rows"] if r["label"] == "2025")
    assert row["benchmark"]["drawdown"]["depth"] == "0"
    assert row["benchmark"]["calmar"] is None
    assert row["benchmark"]["calmar_refusal"]["code"] == "PT-E-RISK-CALMAR-UNDEFINED"
    assert row["benchmark"]["sortino"] is not None


def test_sortino_and_calmar_at_account_level_and_no_capm(
    run_pert: CliRunner, sample: str
) -> None:
    rows = [
        r
        for r in _risk(run_pert, sample, "--account", "Rollover IRA")["rows"]
        if r["months_counted"] == 36
    ]
    assert rows
    for row in rows:
        assert row["portfolio"]["sortino"] is not None
        assert row["portfolio"]["calmar"] is not None or row["portfolio"]["calmar_refusal"]
        for figure in ("beta", "jensens_alpha", "treynor", "m_squared"):
            assert row["relative"][figure] is None
            refusal = row["relative"][f"{figure}_refusal"]
            assert refusal["code"] == "PT-E-BENCHMARK-PORTFOLIO-ONLY"


def test_the_risk_free_index_as_benchmark_has_no_beta(
    run_pert: CliRunner, bills_from_inception: str
) -> None:
    """Benchmark and rate are one index: its excess return is zero every month.

    The regression has nothing to regress on, so beta, alpha and Treynor are
    refused; M² levers to a benchmark risk of zero, which is the rate itself.
    """
    data = _risk(run_pert, bills_from_inception)
    row = next(r for r in data["rows"] if r["label"] == "2024")
    relative = row["relative"]
    for figure in ("beta", "jensens_alpha", "treynor"):
        assert relative[figure] is None
        assert relative[f"{figure}_refusal"]["code"] == "PT-E-RISK-BETA-UNDEFINED"
    window = _months(date(2024, 12, 31), 36)
    with localcontext(RETURN_CONTEXT):
        rates = [_rf(last) / _rf(first - timedelta(days=1)) - 1 for first, last in window]
        riskless = 12 * sum(rates, Decimal(0)) / 36
    assert abs(Decimal(relative["m_squared"]) - riskless) < Decimal("1e-30")
    assert abs(Decimal(relative["benchmark_m_squared"]) - riskless) < Decimal("1e-30")
    assert relative["tracking_error"] is not None


def test_no_rate_no_capm_figures(run_pert: CliRunner, bills_from_inception: str) -> None:
    """With a real benchmark beside every month but no rate, only the rate's figures go."""
    with closing(sqlite3.connect(bills_from_inception)) as con:
        con.execute("DELETE FROM risk_free_assignment")
        con.commit()
    row = next(r for r in _risk(run_pert, bills_from_inception)["rows"] if r["label"] == "2024")
    assert row["relative"]["tracking_error"] is not None
    for figure in ("beta", "jensens_alpha", "treynor", "m_squared"):
        assert row["relative"][f"{figure}_refusal"]["code"] == "PT-E-RISK-NO-RISK-FREE"
    for figure in ("sortino", "downside_deviation"):
        assert row["portfolio"][figure] is None
        assert row["portfolio"][f"{figure}_refusal"]["code"] == "PT-E-RISK-NO-RISK-FREE"
    assert row["portfolio"]["calmar"] is not None
