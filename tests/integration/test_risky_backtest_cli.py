"""`risky backtest` through the CLI. ADR 0067 §6, §7, §9; issue #22.

The history is :mod:`tests.integration.risky_history`. Its custom weights
never change, so a `.bmk` book is the same every session; the sample
portfolio is priced there daily over the tested span, since a `.port`'s book
is valued at the end of every session before one it tests.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scipy.stats import chi2

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.services.index_construction import inputs_of
from portable_core.services.optimization_inputs import daily_total_returns
from tests.integration import risky_history
from tests.integration.conftest import ROOT, CliRunner, _module_runner
from tests.unit.test_json_schemas import _validator
from tests.unit.test_var_backtest import _independence, _kupiec

pytestmark = pytest.mark.integration

SCHEMA = "risky-backtest-1.1.json"
GOLDEN = ROOT / "tests" / "golden" / "risky"
AS_OF = "2025-12-31"
SPAN = ("--window", "250", "--periods", "500")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return risky_history.build(tmp_path_factory.mktemp("risky") / "history.bmk")


@pytest.fixture
def history(built: Path, tmp_path: Path) -> str:
    copy = tmp_path / "history.bmk"
    shutil.copyfile(built, copy)
    return str(copy)


@pytest.fixture
def port(tmp_path: Path) -> str:
    copy = tmp_path / "sample.port"
    shutil.copyfile(ROOT / "examples" / "sample.port", copy)
    return str(copy)


@pytest.fixture
def run_risky(tmp_path: Path) -> CliRunner:
    return _module_runner("portable_risky", tmp_path)


def _backtest(run_risky: CliRunner, *args: str) -> dict[str, Any]:
    payload = run_risky("--as-of", AS_OF, "backtest", *args).json()
    assert payload["$schema"] == SCHEMA
    errors = sorted(_validator(SCHEMA).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def test_the_backtest_validates_and_is_labelled_theoretical(
    run_risky: CliRunner, history: str
) -> None:
    payload = _backtest(run_risky, "--bmk", history, *SPAN)
    data = payload["data"]
    assert payload["disclaimer"] is None
    assert data["theoretical"]["is_supplemental"] is True
    assert (data["realized"], data["frequency"]) == ("hypothetical", "daily")
    assert data["tested"]["last"] == AS_OF and data["tested"]["periods"] == 500
    assert data["significance"] == {"level": "0.05", "is_default": True}
    assert data["book"]["distinct"] == 1


def test_the_exceptions_are_recounted_from_rolling_windows(
    run_risky: CliRunner, history: str, built: Path
) -> None:
    """Out of sample: each VaR from the 250 sessions before the session it forecasts.

    Recounted here with numpy's inverted-CDF quantile, the ceil(a T)-th
    smallest loss, over the same daily returns.
    """
    data = _backtest(run_risky, "--bmk", history, *SPAN)["data"]
    con = open_index(built, read_only=True)
    try:
        inputs = inputs_of(IndexRepositories(con))
        sessions = sorted(inputs.trading_days)
        window = sessions[-750:]
        by_symbol = {s.symbol: s.security_id for s in inputs.securities.values()}
        returns = {
            symbol: daily_total_returns(inputs, by_symbol[symbol], sessions[-751], window)
            for symbol in risky_history.WEIGHTS
        }
    finally:
        con.close()
    with localcontext(PORTABLE_CONTEXT):
        losses = [
            -sum((w * returns[s][d] for s, w in risky_history.WEIGHTS.items()), Decimal(0))
            for d in window
        ]
    floats = np.array([float(x) for x in losses])
    expected = []
    for t in range(250, 750):
        var = np.quantile(floats[t - 250 : t], 0.95, method="inverted_cdf")
        if floats[t] > var:
            expected.append(window[t].isoformat())
    result = data["results"][0]
    assert [e["period"] for e in result["exceptions"]] == expected
    assert result["observed"] == len(expected)
    for breach in result["exceptions"]:
        assert Decimal(breach["loss"]) > Decimal(breach["var"])


def test_the_statistics_are_kupiecs_and_christoffersens(
    run_risky: CliRunner, history: str
) -> None:
    """Against the formulas in floats and scipy's chi-squared tail."""
    result = _backtest(run_risky, "--bmk", history, *SPAN)["data"]["results"][0]
    periods, observed = result["periods"], result["observed"]
    exceptions = {e["period"] for e in result["exceptions"]}
    assert len(exceptions) == observed
    counts = result["transitions"]
    assert sum(counts.values()) == periods - 1
    kupiec = _kupiec(periods, observed, 0.95)
    assert float(result["kupiec"]["statistic"]) == pytest.approx(kupiec, rel=1e-12)
    assert float(result["kupiec"]["p_value"]) == pytest.approx(chi2.sf(kupiec, 1), rel=1e-11)
    # The series of hits, rebuilt from the dates, gives Christoffersen's ratio.
    tested = _tested_sessions(result)
    hits = [day in exceptions for day in tested]
    assert counts["n01"] + counts["n11"] == sum(hits[1:])
    assert counts["n10"] + counts["n11"] == sum(hits[:-1])
    independence = _independence(hits)
    assert float(result["independence"]["statistic"]) == pytest.approx(independence, rel=1e-12)
    both = kupiec + independence
    assert float(result["conditional_coverage"]["p_value"]) == pytest.approx(
        chi2.sf(both, 2), rel=1e-11
    )


def _tested_sessions(result: dict[str, Any]) -> list[str]:
    days = []
    on = date(2022, 12, 30)
    while on <= date(2025, 12, 31):
        if on.weekday() < 5:
            days.append(on.isoformat())
        on = date.fromordinal(on.toordinal() + 1)
    return days[-result["periods"] :]


@pytest.mark.parametrize(
    "method",
    [
        ("--method", "parametric", "--distribution", "normal"),
        (
            *("--method", "monte_carlo", "--distribution", "student_t"),
            *("--degrees-of-freedom", "6", "--scenario-count", "500", "--seed", "7"),
        ),
        (
            *("--method", "block_bootstrap", "--block-length", "5"),
            *("--scenario-count", "500", "--seed", "7"),
        ),
    ],
    ids=["parametric", "monte_carlo", "block_bootstrap"],
)
def test_the_var_tested_is_the_var_risky_var_reports(
    run_risky: CliRunner, history: str, method: tuple[str, ...]
) -> None:
    """Every exception's VaR, asked again of `risky var` on the session before it."""
    data = _backtest(run_risky, "--bmk", history, "--window", "250", *method)["data"]
    assert data["method"] != "historical simulation"
    exceptions = data["results"][0]["exceptions"]
    assert exceptions
    tested = _tested_sessions({"periods": 251})
    for breach in (exceptions[0], exceptions[-1]):
        before = tested[tested.index(breach["period"]) - 1]
        reported = run_risky(
            *("--bmk", history, "--as-of", before, "var", "--window", "250", *method)
        ).json()
        assert breach["var"] == reported["data"]["measures"][0]["var"]


def test_too_few_expected_exceptions_are_refused(run_risky: CliRunner, history: str) -> None:
    """250 sessions at 99% expect 2.5: refused, as Basel's window would be (ADR 0067 §7)."""
    refused = run_risky(
        "--bmk",
        history,
        "--as-of",
        AS_OF,
        "backtest",
        "--window",
        "500",
        "--confidence",
        "0.99",
        expect=4,
    ).json()
    assert refused["error"]["code"] == "PT-E-RISKY-SHORT-SAMPLE"
    assert refused["error"]["context"]["minimum_periods"] == 500


def test_a_port_is_tested_against_the_book_it_held_each_day(
    run_risky: CliRunner, port: str, history: str
) -> None:
    """Its holdings rolled back and valued at each session's end, drifting with prices."""
    risky_history.price_portfolio(Path(port), date(2025, 1, 1))
    data = _backtest(
        run_risky,
        "--port",
        port,
        "--history",
        history,
        "--riskless-rate",
        "0.04",
        "--window",
        "250",
        "--periods",
        "200",
    )["data"]
    assert data["book"]["source"] == "port"
    assert data["book"]["distinct"] > 1
    assert data["riskless_rate"] == "0.04"


def test_an_unpriced_port_is_refused_with_the_reason(
    run_risky: CliRunner, port: str, history: str
) -> None:
    """The sample is priced about monthly: a day it is not refuses the backtest."""
    refused = run_risky(
        "--port",
        port,
        "--as-of",
        AS_OF,
        "backtest",
        "--history",
        history,
        "--riskless-rate",
        "0",
        "--window",
        "250",
        "--periods",
        "200",
        expect=5,
    ).json()
    assert "a backtest values the book" in refused["error"]["message"]
    assert "--periods" in refused["error"]["remedy"]


def test_csv_is_the_result_table_alone(run_risky: CliRunner, history: str) -> None:
    out = run_risky("--bmk", history, "--as-of", AS_OF, "backtest", *SPAN, fmt="csv").stdout
    lines = out.splitlines()
    assert lines[0].startswith("Confidence,Periods,Expected,Exceptions,Kupiec LR,Kupiec p")
    assert len(lines) == 2


def _normalised(out: str, fmt: str) -> str:
    if fmt != "json":
        return out
    payload = json.loads(out)
    payload.pop("generated_at")
    payload.pop("portable_version")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@pytest.mark.parametrize(
    ("fmt", "name"),
    [
        ("json", "backtest.json"),
        ("table", "backtest.txt"),
        ("markdown", "backtest.md"),
        ("csv", "backtest.csv"),
    ],
)
def test_the_backtest_matches_its_golden_file(
    run_risky: CliRunner, history: str, fmt: str, name: str
) -> None:
    """Decimal throughout (ADR 0067 §3), the chi-squared tail included."""
    out = run_risky(
        "--bmk",
        history,
        "--as-of",
        AS_OF,
        "backtest",
        *SPAN,
        "--confidence",
        "0.95",
        "--confidence",
        "0.975",
        fmt=fmt,
    ).stdout
    path = GOLDEN / name
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_normalised(out, fmt), encoding="utf-8", newline="\n")
    assert _normalised(out, fmt) == path.read_text(encoding="utf-8"), (
        f"{name} differs from its golden file. If the change is intended, rerun with "
        "PORTABLE_REGENERATE_GOLDEN=1 and review the diff."
    )
