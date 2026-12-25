"""`risky var` through the CLI. ADR 0067 §4, §5, §7, §9; issue #22.

The history is :mod:`tests.integration.risky_history`: three years of the
sample portfolio's five holdings, custom-weighted, so it serves as a `.bmk`
book and as the history of `examples/sample.port`'s.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest
from scipy.stats import norm

from portable_core.decimals import PORTABLE_CONTEXT, quantize_money
from portable_core.domain.book import Book, BookLine, BookSource
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.services.index_construction import inputs_of
from portable_core.services.optimization_inputs import (
    daily_total_returns,
    history_for,
    monthly_total_returns,
)
from tests.integration import risky_history
from tests.integration.conftest import ROOT, CliRunner, _module_runner
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

SCHEMA = "risky-var-1.1.json"
GOLDEN = ROOT / "tests" / "golden" / "risky"
AS_OF = "2025-12-31"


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


def _var(run_risky: CliRunner, *args: str) -> dict[str, Any]:
    payload = run_risky("--as-of", AS_OF, "var", *args).json()
    assert payload["$schema"] == SCHEMA
    errors = sorted(_validator(SCHEMA).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def test_var_result_carries_horizon_confidence_method_and_sample_size(
    run_risky: CliRunner, history: str
) -> None:
    """#22: every figure is labelled in full, and it is theoretical."""
    payload = _var(run_risky, "--bmk", history, "--confidence", "0.95", "--confidence", "0.99")
    data = payload["data"]
    assert payload["disclaimer"] is None
    assert data["theoretical"]["is_supplemental"] is True
    assert data["footnotes"][0] == data["theoretical"]["statement"]
    assert (data["method"], data["frequency"], data["horizon"]) == (
        "historical simulation",
        "daily",
        "one session",
    )
    assert data["scaled_by_time"] is False
    assert data["window"]["periods"] == 500 and data["window"]["is_default"] is True
    assert data["window"]["last"] == AS_OF
    labels = [m["label"] for m in data["measures"]]
    assert labels == [
        "One-session 95% historical VaR, 500 sessions to 2025-12-31",
        "One-session 99% historical VaR, 500 sessions to 2025-12-31",
    ]
    assert [m["tail_size"] for m in data["measures"]] == ["25.00", "5.00"]
    for measure in data["measures"]:
        assert Decimal(measure["cvar"]) >= Decimal(measure["var"])
        assert measure["var_amount"] is None
    assert data["confidence_default"] is False


def test_the_var_is_the_quantile_of_the_books_own_losses(
    run_risky: CliRunner, history: str, built: Path
) -> None:
    """Recounted here from the daily returns: the ceil(a T)-th smallest loss."""
    data = _var(run_risky, "--bmk", history)["data"]
    con = open_index(built, read_only=True)
    try:
        inputs = inputs_of(IndexRepositories(con))
        sessions = sorted(inputs.trading_days)
        window = sessions[-500:]
        by_symbol = {s.symbol: s.security_id for s in inputs.securities.values()}
        returns = {
            symbol: daily_total_returns(inputs, by_symbol[symbol], sessions[-501], window)
            for symbol in risky_history.WEIGHTS
        }
    finally:
        con.close()
    with localcontext(PORTABLE_CONTEXT):
        losses = sorted(
            -sum(
                (w * returns[s][day] for s, w in risky_history.WEIGHTS.items()),
                Decimal(0),
            )
            for day in window
        )
    assert data["measures"][0]["var"] == str(losses[475 - 1])
    assert data["worst"] == str(losses[-1])


def test_a_port_states_its_var_in_dollars_to_the_cent(
    run_risky: CliRunner, port: str, history: str
) -> None:
    data = _var(run_risky, "--port", port, "--history", history, "--riskless-rate", "0.04")[
        "data"
    ]
    total = Decimal(data["book"]["total_market_value"])
    measure = data["measures"][0]
    assert measure["var_amount"] == str(quantize_money(Decimal(measure["var"]) * total))
    assert measure["cvar_amount"] == str(quantize_money(Decimal(measure["cvar"]) * total))
    assert data["riskless_rate"] == "0.04"
    assert any(w["riskless"] for w in data["book"]["weights"])


def test_cash_is_refused_without_a_stated_rate(
    run_risky: CliRunner, port: str, history: str
) -> None:
    """Zero may be stated; it is never assumed."""
    refused = run_risky(
        "--port", port, "--as-of", AS_OF, "var", "--history", history, expect=4
    ).json()
    assert "--riskless-rate" in refused["error"]["remedy"]
    run_risky(
        "--port", port, "--as-of", AS_OF, "var", "--history", history, "--riskless-rate", "0"
    )


def test_short_sample_var_is_refused(run_risky: CliRunner, history: str) -> None:
    """ADR 0067 §7: 499 sessions at 99% leave 4.99 in the tail."""
    refused = run_risky(
        "--bmk",
        history,
        "--as-of",
        AS_OF,
        "var",
        "--confidence",
        "0.99",
        "--window",
        "499",
        expect=4,
    ).json()
    assert refused["error"]["code"] == "PT-E-RISKY-SHORT-SAMPLE"
    assert refused["error"]["context"]["minimum_observations"] == 500


MONTE_CARLO = (
    *("--method", "monte_carlo", "--distribution", "student_t"),
    *("--degrees-of-freedom", "5", "--scenario-count", "2000", "--seed", "7"),
)


def test_a_parametric_var_states_its_distribution_and_its_fit(
    run_risky: CliRunner, history: str
) -> None:
    """Recomputed from what the result states: sigma q - mean, by scipy's normal."""
    data = _var(
        run_risky, "--bmk", history, "--method", "parametric", "--distribution", "normal"
    )["data"]
    assert (data["method"], data["simulation"]) == ("parametric", None)
    assert data["model"] == {
        "distribution": "normal",
        "degrees_of_freedom": None,
        "mean": {"method": "historical", "is_default": True},
        "covariance": {"method": "ledoit_wolf", "is_default": True, "ewma_lambda": None},
    }
    measure, fit = data["measures"][0], data["fit"]
    assert measure["label"] == (
        "One-session 95% parametric VaR (normal), 500 sessions to 2025-12-31"
    )
    mean, sigma = float(fit["mean"]), float(fit["volatility"])
    assert float(measure["var"]) == pytest.approx(sigma * norm.ppf(0.95) - mean, rel=1e-10)
    beyond = norm.pdf(norm.ppf(0.95)) / 0.05
    assert float(measure["cvar"]) == pytest.approx(sigma * beyond - mean, rel=1e-10)
    # The defaults are stated in words too, and the window's own shape beside them.
    notes = " ".join(data["footnotes"])
    assert "ledoit_wolf covariance (the default)" in notes
    assert "excess kurtosis" in notes


def test_a_monte_carlo_var_records_its_seed_and_the_answer_it_estimates(
    run_risky: CliRunner, history: str
) -> None:
    """#22: a seeded, recorded generator; and the exact figure beside each draw's."""
    data = _var(run_risky, "--bmk", history, *MONTE_CARLO)["data"]
    assert data["simulation"] == {
        "scenarios": 2000,
        "seed": 7,
        "generator": "PCG64",
        "block_length": None,
    }
    measure = data["measures"][0]
    assert (measure["tail_size"], measure["simulated_tail_size"]) == ("25.00", "100.00")
    exact = _var(
        run_risky,
        *("--bmk", history, "--method", "parametric"),
        *("--distribution", "student_t", "--degrees-of-freedom", "5"),
    )["data"]["measures"][0]
    assert measure["closed_form"] == {"var": exact["var"], "cvar": exact["cvar"]}
    assert float(measure["var"]) == pytest.approx(float(exact["var"]), rel=0.1)


def test_a_bootstrap_var_holds_no_loss_the_window_does_not(
    run_risky: CliRunner, history: str
) -> None:
    data = _var(
        run_risky,
        *("--bmk", history, "--method", "block_bootstrap"),
        *("--block-length", "10", "--scenario-count", "2000", "--seed", "3"),
    )["data"]
    assert (data["method"], data["model"], data["fit"]) == ("block bootstrap", None, None)
    assert data["simulation"]["block_length"] == 10
    assert Decimal(data["measures"][0]["cvar"]) <= Decimal(data["worst"])


def test_a_method_without_its_setting_is_refused_naming_the_flag(
    run_risky: CliRunner, history: str
) -> None:
    for args, flag in (
        (("--method", "parametric"), "--distribution"),
        (("--seed", "7"), "--seed"),
        ((*MONTE_CARLO[:-2],), "--seed"),
    ):
        refused = run_risky("--bmk", history, "--as-of", AS_OF, "var", *args, expect=4).json()
        assert refused["error"]["code"] == "PT-E-OPT-INPUT"
        assert flag in refused["error"]["message"]


def test_a_fitted_var_is_refused_on_a_short_window_too(
    run_risky: CliRunner, history: str
) -> None:
    """ADR 0067 §7: a curve through 99 returns, or draws from it, adds none to them."""
    for method in (("--method", "parametric", "--distribution", "normal"), MONTE_CARLO):
        refused = run_risky(
            *("--bmk", history, "--as-of", AS_OF, "var", "--window", "99", *method), expect=4
        ).json()
        assert refused["error"]["code"] == "PT-E-RISKY-SHORT-SAMPLE"


@pytest.mark.parametrize(
    "method",
    [("--method", "parametric", "--distribution", "normal"), MONTE_CARLO],
    ids=["parametric", "monte_carlo"],
)
def test_parametric_var_refuses_or_revalues_with_material_optionality(
    run_risky: CliRunner, run_pt: CliRunner, port: str, history: str, method: tuple[str, ...]
) -> None:
    """#22: a book holding an option is refused, never linearised (revaluation is #24's)."""
    run_pt(
        *("--port", port, "instrument", "add", "VTICALL", "--type", "option"),
        *("--underlier", "VTI", "--right", "call", "--strike", "300"),
        *("--expiry", "2026-06-19", "--multiplier", "100"),
    )
    run_pt(
        *("--port", port, "buy", "VTICALL", "--qty", "5", "--price", "20"),
        *("--date", "2025-12-30", "-a", "Taxable Brokerage"),
    )
    run_pt("--port", port, "price", "set", "VTICALL", "--price", "21", "--date", AS_OF)
    refused = run_risky(
        *("--port", port, "--as-of", AS_OF, "var", "--history", history),
        *("--riskless-rate", "0.04", *method),
        expect=4,
    ).json()
    assert refused["error"]["code"] == "PT-E-RISKY-UNSUPPORTED-INSTRUMENT"
    assert refused["error"]["context"]["instruments"] == ["VTICALL"]


def test_a_window_longer_than_the_history_is_refused(
    run_risky: CliRunner, history: str
) -> None:
    refused = run_risky(
        "--bmk", history, "--as-of", AS_OF, "var", "--window", "5000", expect=5
    ).json()
    assert refused["error"]["code"] == "PT-E-OPT-INPUT"


def test_a_monthly_window_is_stated_never_defaulted(run_risky: CliRunner, history: str) -> None:
    refused = run_risky(
        "--bmk", history, "--as-of", AS_OF, "var", "--frequency", "monthly", expect=2
    ).json()
    assert "--window" in refused["error"]["message"]
    data = _var(
        run_risky,
        "--bmk",
        history,
        "--frequency",
        "monthly",
        "--window",
        "36",
        "--confidence",
        "0.85",
    )["data"]
    assert (data["frequency"], data["horizon"]) == ("monthly", "one month")
    assert data["measures"][0]["label"] == (
        "One-month 85% historical VaR, 36 months to 2025-12-31"
    )


def test_daily_returns_compound_to_the_monthly_return(built: Path) -> None:
    """One walk, sampled every session or every month end (ADR 0067 §4)."""
    con = open_index(built, read_only=True)
    try:
        repos = IndexRepositories(con)
        inputs = inputs_of(repos)
        book = Book(
            source=BookSource.INDEX,
            name="test",
            as_of=date(2025, 12, 31),
            lines=(BookLine(label="VTI", weight=Decimal(1)),),
        )
        months = history_for(book, repos, through=date(2025, 12, 31), months=6).months
        sid = next(s.security_id for s in inputs.securities.values() if s.symbol == "VTI")
        monthly = monthly_total_returns(inputs, sid, months)
        sessions = sorted(inputs.trading_days)
        for end in months:
            inside = [d for d in sessions if (d.year, d.month) == (end.year, end.month)]
            before = max(d for d in sessions if d < inside[0])
            daily = daily_total_returns(inputs, sid, before, inside)
            with localcontext(PORTABLE_CONTEXT):
                growth = Decimal(1)
                for day in inside:
                    growth *= 1 + daily[day]
            assert abs(growth - 1 - monthly[end]) < Decimal("1E-25")
    finally:
        con.close()


def test_csv_is_the_measure_table_alone(run_risky: CliRunner, history: str) -> None:
    out = run_risky("--bmk", history, "--as-of", AS_OF, "var", fmt="csv").stdout
    lines = out.splitlines()
    assert lines[0] == "Confidence,Tail,VaR,CVaR,Measure"
    assert len(lines) == 2


def _normalised(out: str, fmt: str) -> str:
    if fmt != "json":
        return out
    payload = json.loads(out)
    payload.pop("generated_at")
    payload.pop("portable_version")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


GOLDENS = {
    "var": (),
    "var-parametric": ("--method", "parametric", "--distribution", "normal"),
    "var-monte-carlo": MONTE_CARLO,
}


@pytest.mark.parametrize("stem", list(GOLDENS))
@pytest.mark.parametrize(
    ("fmt", "suffix"), [("json", "json"), ("table", "txt"), ("markdown", "md"), ("csv", "csv")]
)
def test_the_var_matches_its_golden_file(
    run_risky: CliRunner, port: str, history: str, fmt: str, suffix: str, stem: str
) -> None:
    """Decimal throughout (ADR 0067 §3): no CPU kernel can move a byte of it."""
    out = run_risky(
        "--port",
        port,
        "--as-of",
        AS_OF,
        "var",
        "--history",
        history,
        "--riskless-rate",
        "0.04",
        "--confidence",
        "0.95",
        "--confidence",
        "0.99",
        *GOLDENS[stem],
        fmt=fmt,
    ).stdout
    name = f"{stem}.{suffix}"
    path = GOLDEN / name
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_normalised(out, fmt), encoding="utf-8", newline="\n")
    assert _normalised(out, fmt) == path.read_text(encoding="utf-8"), (
        f"{name} differs from its golden file. If the change is intended, rerun with "
        "PORTABLE_REGENERATE_GOLDEN=1 and review the diff."
    )
