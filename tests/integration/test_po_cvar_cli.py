"""Minimum CVaR, a `[cvar]` cap and the mean-CVaR frontier through the real CLI. Issue #90.

The book is `examples/sample_model.bmk` on 2025-12-31, with eleven months of
history: historical scenarios are those eleven months, and a seeded bootstrap
draws more from them. CVaR and VaR are monthly, positive a loss, computed in
`Decimal` from the weights over the scenarios.
"""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.integration.conftest import ROOT, CliRunner
from tests.integration.test_po_optimize_cli import _matches_golden, _normalised
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

MODEL = ROOT / "examples" / "sample_model.bmk"
AS_OF = "2025-12-31"
BOOTSTRAP = (
    "--months",
    "11",
    "--scenarios",
    "block_bootstrap",
    "--scenario-count",
    "240",
    "--block-length",
    "3",
    "--seed",
    "20261211",
)
MIN_CVAR = ("--objective", "minimum_cvar", *BOOTSTRAP)


@pytest.fixture
def model(tmp_path: Path) -> str:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(MODEL, copy)
    return str(copy)


def _run(run_po: CliRunner, model: str, command: str, *args: str) -> dict[str, Any]:
    payload = run_po("--bmk", model, "--as-of", AS_OF, command, *args).json()
    schema = {"optimize": "po-optimize-1.4.json", "frontier": "po-frontier-1.2.json"}[command]
    assert payload["$schema"] == schema
    errors = sorted(_validator(schema).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def _refused(run_po: CliRunner, model: str, command: str, *args: str) -> str:
    found = run_po("--bmk", model, "--as-of", AS_OF, command, *args, expect=None)
    assert found.returncode in (2, 4), found.stderr
    return found.stdout + found.stderr


def _constraints(tmp_path: Path, text: str) -> str:
    path = tmp_path / "constraints.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_minimum_cvar_is_solved_and_its_tail_reported(run_po: CliRunner, model: str) -> None:
    data = _run(run_po, model, "optimize", *MIN_CVAR)["data"]
    assert data["objective"]["name"] == "minimum_cvar"
    assert data["objective"]["parameters"] == {"confidence": "0.95", "horizon": "monthly"}
    tail = data["tail_risk"]
    assert tail["horizon"] == "monthly"
    assert tail["annualized"] is False
    assert (tail["confidence"], tail["confidence_default"]) == ("0.95", True)
    assert tail["scenarios"]["method"] == "block_bootstrap"
    assert tail["scenarios"]["count"] == 240
    assert Decimal(tail["scenarios"]["tail_size"]) == Decimal(12)
    assert tail["scenarios"]["parameters"]["seed"] == "20261211"
    assert Decimal(tail["target"]["cvar"]) <= Decimal(tail["current"]["cvar"])
    assert Decimal(tail["target"]["var"]) <= Decimal(tail["target"]["cvar"])
    assert data["hashes"]["scenarios"] is not None
    weights = [Decimal(row["target"]) for row in data["rows"]]
    assert sum(weights) == pytest.approx(Decimal(1), abs=Decimal("1E-9"))


def test_the_confidence_and_its_default_are_stated_in_every_format(
    run_po: CliRunner, model: str
) -> None:
    stated = _run(run_po, model, "optimize", *MIN_CVAR, "--confidence", "0.9")["data"]
    assert (stated["tail_risk"]["confidence"], stated["tail_risk"]["confidence_default"]) == (
        "0.9",
        False,
    )
    assert stated["objective"]["parameters"]["confidence"] == "0.9"
    table = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *MIN_CVAR, fmt="table").stdout
    assert "confidence of 0.95 (the default)" in table
    assert "never annualized" in table
    assert "Objective: minimum CVaR" in table


def test_a_seeded_method_gives_the_same_bytes_twice(run_po: CliRunner, model: str) -> None:
    """The scenarios are drawn from a stated seed, so the whole output repeats exactly."""
    for fmt in ("json", "table"):
        first, second = (
            _normalised(
                run_po("--bmk", model, "--as-of", AS_OF, "optimize", *MIN_CVAR, fmt=fmt).stdout,
                fmt,
            )
            for _ in range(2)
        )
        assert first == second


def test_a_method_that_needs_scenarios_refuses_without_them(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    """Minimum CVaR, a [cvar] cap and a CVaR frontier: none falls back to a normal
    approximation from the covariance."""
    out = _refused(run_po, model, "optimize", "--objective", "minimum_cvar", "--months", "11")
    assert "minimum CVaR is measured over scenarios, and none were named" in out
    assert "never approximated from a covariance" in out

    capped = _constraints(tmp_path, "[cvar]\nmax = 0.05\n")
    out = _refused(
        run_po,
        model,
        "optimize",
        "--objective",
        "minimum_variance",
        "--months",
        "11",
        "--constraints",
        capped,
    )
    assert "[cvar] caps CVaR" in out
    assert "--scenarios" in out

    out = _refused(
        run_po,
        model,
        "frontier",
        "--expected",
        "historical",
        "--months",
        "11",
        "--risk",
        "cvar",
    )
    assert "a CVaR frontier is measured over scenarios" in out


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (("--objective", "minimum_variance", "--seed", "1"), "read only with scenarios"),
        (
            ("--objective", "minimum_cvar", "--scenarios", "historical", "--seed", "1"),
            "historical scenarios read no --seed",
        ),
        (
            (
                "--objective",
                "minimum_cvar",
                "--scenarios",
                "block_bootstrap",
                "--scenario-count",
                "100",
                "--seed",
                "1",
            ),
            "need --block-length",
        ),
        (
            (
                "--objective",
                "minimum_cvar",
                "--scenarios",
                "monte_carlo",
                "--scenario-count",
                "100",
                "--seed",
                "1",
            ),
            "Monte Carlo scenarios are drawn from expected returns",
        ),
        (
            ("--objective", "minimum_cvar", "--scenarios", "historical", "--confidence", "1"),
            "strictly between 0 and 1",
        ),
        (
            (
                "--objective",
                "minimum_cvar",
                "--scenarios",
                "historical",
                "--risk-aversion",
                "4",
            ),
            "minimum CVaR reads no expected returns and no risk aversion",
        ),
        (("--objective", "minimum_cvar", "--scenarios", "guess"), "--scenarios must be one of"),
    ],
)
def test_nothing_about_the_scenarios_is_guessed(
    run_po: CliRunner, model: str, args: tuple[str, ...], match: str
) -> None:
    assert match in _refused(run_po, model, "optimize", "--months", "11", *args)


def test_monte_carlo_scenarios_read_the_expected_returns(run_po: CliRunner, model: str) -> None:
    data = _run(
        run_po,
        model,
        "optimize",
        "--objective",
        "minimum_cvar",
        "--months",
        "11",
        "--expected",
        "historical",
        "--scenarios",
        "monte_carlo",
        "--scenario-count",
        "500",
        "--seed",
        "7",
    )["data"]
    scenarios = data["tail_risk"]["scenarios"]
    assert scenarios["method"] == "monte_carlo"
    assert scenarios["parameters"]["distribution"] == "multivariate normal"
    assert data["expected_returns"]["method"] == "historical"


def test_a_cvar_cap_binds_and_holds_beside_minimum_variance(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    """Halfway between the least CVaR any allocation has and minimum variance's own."""
    variance = _run(run_po, model, "optimize", "--objective", "minimum_variance", *BOOTSTRAP)
    least = _run(run_po, model, "optimize", *MIN_CVAR)
    high = Decimal(variance["data"]["tail_risk"]["target"]["cvar"])
    low = Decimal(least["data"]["tail_risk"]["target"]["cvar"])
    assert low < high
    cap = ((low + high) / 2).quantize(Decimal("1E-6"))
    capped = _constraints(tmp_path, f"[cvar]\nmax = {cap}\n")
    data = _run(
        run_po,
        model,
        "optimize",
        "--objective",
        "minimum_variance",
        *BOOTSTRAP,
        "--constraints",
        capped,
    )["data"]
    record = {c["name"]: c for c in data["constraints"]}["cvar"]
    assert record["kind"] == "cvar"
    assert record["parameters"] == {"cap": str(cap), "confidence": "0.95", "horizon": "monthly"}
    assert "cvar" in data["active"]
    assert Decimal(data["tail_risk"]["target"]["cvar"]) <= cap + Decimal("1E-7")


def test_a_cvar_cap_below_the_least_attainable_is_diagnosed(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    least = _run(run_po, model, "optimize", *MIN_CVAR)
    low = Decimal(least["data"]["tail_risk"]["target"]["cvar"])
    # The sample's worst months are gains, so its least CVaR is below zero: a
    # cap a point under it, not a fraction of it, is out of reach.
    capped = _constraints(
        tmp_path, f"[cvar]\nmax = {(low - Decimal('0.01')).quantize(Decimal('1E-6'))}\n"
    )
    found = run_po(
        "--bmk",
        model,
        "--as-of",
        AS_OF,
        "optimize",
        "--objective",
        "minimum_variance",
        *BOOTSTRAP,
        "--constraints",
        capped,
        expect=None,
    )
    assert found.returncode == 4, found.stderr
    error = json.loads(found.stdout)["error"]
    assert error["code"] == "PT-E-OPT-INFEASIBLE"
    assert "cvar" in error["context"]["conflict"]


def test_an_unknown_key_in_the_cvar_table_is_refused(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    capped = _constraints(tmp_path, "[cvar]\nmax = 0.05\nconfidence = 0.99\n")
    out = _refused(run_po, model, "optimize", *MIN_CVAR, "--constraints", capped)
    assert "[cvar] has confidence, which a constraints file does not know" in out


def test_a_tail_under_one_scenario_is_warned_of(run_po: CliRunner, model: str) -> None:
    """Eleven months at 0.95 leave 0.55 of a scenario: CVaR is the worst month alone."""
    payload = _run(
        run_po,
        model,
        "optimize",
        "--objective",
        "minimum_variance",
        "--months",
        "11",
        "--scenarios",
        "historical",
    )
    tail = payload["data"]["tail_risk"]
    assert Decimal(tail["scenarios"]["tail_size"]) == Decimal("0.55")
    assert tail["target"]["cvar"] == tail["target"]["var"]
    assert any("0.55 of one scenario" in w for w in payload["warnings"])


def test_the_cvar_frontier_rises_from_minimum_cvar(run_po: CliRunner, model: str) -> None:
    args = ("--expected", "historical", "--points", "5", "--risk", "cvar", *BOOTSTRAP)
    data = _run(run_po, model, "frontier", *args)["data"]
    assert data["risk"] == "cvar"
    assert data["tail_risk"]["target"] is None
    risks = [Decimal(p["tail"]["cvar"]) for p in data["points"]]
    assert len(risks) == 5
    assert risks == sorted(risks)
    least = _run(run_po, model, "optimize", *MIN_CVAR)["data"]["tail_risk"]["target"]["cvar"]
    assert risks[0] == pytest.approx(Decimal(least), abs=Decimal("1E-6"))
    assert all("cvar" in row and "var" in row for row in data["rows"])
    table = run_po("--bmk", model, "--as-of", AS_OF, "frontier", *args, fmt="table").stdout
    assert "constrained minimum-CVaR portfolio" in table
    assert "CVaR (monthly)" in table


def test_a_variance_frontier_with_scenarios_reports_each_points_cvar(
    run_po: CliRunner, model: str
) -> None:
    args = ("--expected", "historical", "--points", "3", *BOOTSTRAP)
    data = _run(run_po, model, "frontier", *args)["data"]
    assert data["risk"] == "variance"
    assert all(p["tail"] is not None for p in data["points"])


@pytest.mark.parametrize(("fmt", "name"), [("json", "cvar.json"), ("table", "cvar.txt")])
def test_the_sample_minimum_cvar_target_matches_its_golden_file(
    run_po: CliRunner, model: str, fmt: str, name: str
) -> None:
    """Over the eleven historical months at 0.8, so no random draw is pinned."""
    out = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--objective", "minimum_cvar",
        "--months", "11", "--scenarios", "historical", "--confidence", "0.8", fmt=fmt,
    ).stdout  # fmt: skip
    _matches_golden(_normalised(out, fmt), name)
