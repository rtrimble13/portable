"""Log utility, robust and resampled mean-variance through the real CLI. Issue #90, part 3b.

The book is `examples/sample_model.bmk` on 2025-12-31 with eleven months of
history. Every check reads the JSON and recomputes what it can from it in
`Decimal`: the worst expected return within the ellipsoid from the expected
returns, Omega and kappa reported, and Omega's scale from the volatility,
since a historical mean's Omega is the covariance x 12 over the months read.
"""

from __future__ import annotations

import math
import shutil
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from portable_core.decimals import PORTABLE_CONTEXT
from tests.integration.conftest import ROOT, CliRunner
from tests.integration.test_po_optimize_cli import _matches_golden, _normalised
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

MODEL = ROOT / "examples" / "sample_model.bmk"
AS_OF = "2025-12-31"
MONTHS = ("--months", "11")
HISTORICAL = ("--expected", "historical", "--risk-aversion", "3", *MONTHS)
ROBUST = ("--objective", "robust_mean_variance", *HISTORICAL, "--robust-confidence", "0.95")
# At delta 3 every draw sits at the same corner; at 100 the draws disagree, so the average
# and the spread are both exercised.
RESAMPLED = (
    "--objective", "resampled_mean_variance", "--expected", "historical",
    "--risk-aversion", "100", *MONTHS, "--resamples", "50", "--resample-seed", "7",
)  # fmt: skip
KELLY = ("--objective", "log_utility", "--scenarios", "historical", *MONTHS)
VIEWS = """\
[[view]]
kind = "absolute"
asset = "ALFA"
return = 0.09
source = "house view"
date = 2025-12-01
"""


@pytest.fixture
def model(tmp_path: Path) -> str:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(MODEL, copy)
    return str(copy)


def _run(run_po: CliRunner, model: str, command: str, *args: str) -> dict[str, Any]:
    payload = run_po("--bmk", model, "--as-of", AS_OF, command, *args).json()
    schema = {"optimize": "po-optimize-1.5.json", "frontier": "po-frontier-1.3.json"}[command]
    assert payload["$schema"] == schema
    errors = sorted(_validator(schema).iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    data: dict[str, Any] = payload["data"]
    return data


def _refused(run_po: CliRunner, model: str, *args: str, command: str = "optimize") -> str:
    found = run_po("--bmk", model, "--as-of", AS_OF, command, *args, expect=None)
    assert found.returncode in (2, 4), found.stderr
    return found.stdout + found.stderr


def _weights(items: list[dict[str, Any]], key: str = "target") -> dict[str, Decimal]:
    return {item["asset"]: Decimal(item[key]) for item in items}


def _worst(
    weights: dict[str, Decimal], expected: dict[str, Decimal], robust: dict[str, Any]
) -> Decimal:
    assets = list(expected)
    omega = robust["omega"]
    with localcontext(PORTABLE_CONTEXT):
        mean = sum((weights[a] * expected[a] for a in assets), Decimal(0))
        form = sum(
            (
                weights[a] * weights[b] * Decimal(omega[i][j])
                for i, a in enumerate(assets)
                for j, b in enumerate(assets)
            ),
            Decimal(0),
        )
        return mean - Decimal(robust["kappa"]) * max(form, Decimal(0)).sqrt()


# ── log utility ──────────────────────────────────────────────────────────────


def test_log_utility_reports_the_growth_it_maximizes(run_po: CliRunner, model: str) -> None:
    data = _run(run_po, model, "optimize", *KELLY)
    assert data["objective"]["name"] == "log_utility"
    assert data["objective"]["parameters"] == {"horizon": "monthly", "scenarios": "11"}
    growth = data["log_utility"]
    assert growth["horizon"] == "monthly"
    assert growth["annualized"] is False
    assert growth["scenarios"] == 11
    assert Decimal(growth["target"]) >= Decimal(growth["current"])
    assert data["robust"] is None and data["resampling"] is None
    assert data["expected_returns"] is None
    assert data["diagnostics"]["options"]["tol_gap_abs"] == "1e-12"


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (("--objective", "log_utility", *MONTHS), "log utility is measured over scenarios"),
        ((*KELLY, "--risk-aversion", "2"), "no fractional Kelly"),
        ((*KELLY, "--expected", "historical"), "reads no expected returns"),
    ],
)
def test_log_utility_refuses_what_it_does_not_read(
    run_po: CliRunner, model: str, args: tuple[str, ...], match: str
) -> None:
    assert match in _refused(run_po, model, *args)


# ── robust mean-variance ─────────────────────────────────────────────────────


def test_robust_reports_its_ellipsoid_and_worst_case(run_po: CliRunner, model: str) -> None:
    data = _run(run_po, model, "optimize", *ROBUST)
    robust = data["robust"]
    assert robust["omega_source"] == "historical"
    assert robust["observations"] == 11
    assert robust["dof"] == 4
    assert robust["confidence"] == "0.95"
    # Chi-square with four degrees of freedom: P(X <= x) = 1 - e^(-x/2) (1 + x/2).
    x = float(robust["kappa"]) ** 2
    assert 1 - math.exp(-x / 2) * (1 + x / 2) == pytest.approx(0.95, abs=1e-12)

    expected = {v["asset"]: Decimal(v["value"]) for v in data["expected_returns"]["values"]}
    target = _weights(data["rows"])
    current = _weights(data["rows"], "current")
    worst = robust["worst_case_expected_return"]
    assert Decimal(worst["target"]) == _worst(target, expected, robust)
    assert Decimal(worst["current"]) == _worst(current, expected, robust)
    assert Decimal(worst["target"]) > Decimal(worst["current"])

    # Omega = Sigma x 12 / 11, so w' Omega w = (12 / 11) x volatility^2.
    omega = robust["omega"]
    assets = list(expected)
    with localcontext(PORTABLE_CONTEXT):
        form = sum(
            (
                target[a] * target[b] * Decimal(omega[i][j])
                for i, a in enumerate(assets)
                for j, b in enumerate(assets)
            ),
            Decimal(0),
        )
        volatility = Decimal(data["target"]["volatility"])
        assert abs(form - volatility**2 * 12 / 11) < Decimal("1E-25")
    assert {k: data["objective"]["parameters"][k] for k in ("kappa", "dof")} == {
        "kappa": robust["kappa"],
        "dof": "4",
    }


def test_robust_reads_the_posteriors_own_uncertainty(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    views = tmp_path / "views.toml"
    views.write_text(VIEWS, encoding="utf-8")
    data = _run(
        run_po, model, "optimize", "--objective", "robust_mean_variance",
        "--expected", "black_litterman", "--risk-aversion", "2.5", *MONTHS,
        "--views", str(views), "--prior", "book", "--robust-confidence", "0.9",
    )  # fmt: skip
    robust = data["robust"]
    assert robust["omega_source"] == "black_litterman"
    assert robust["observations"] is None
    expected = {v["asset"]: Decimal(v["value"]) for v in data["expected_returns"]["values"]}
    target = _weights(data["rows"])
    assert Decimal(robust["worst_case_expected_return"]["target"]) == _worst(
        target, expected, robust
    )
    # The posterior's uncertainty is tau-sized: far smaller than the posterior covariance.
    posterior = data["black_litterman"]["posterior_covariance"]["matrix"]
    for i, row in enumerate(robust["omega"]):
        assert Decimal(0) < Decimal(row[i]) < Decimal(posterior[i][i])


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (
            ("--objective", "robust_mean_variance", "--expected", "equilibrium",
             "--risk-aversion", "3", *MONTHS, "--robust-confidence", "0.95"),
            "equilibrium expected returns state no uncertainty",
        ),
        (
            ("--objective", "robust_mean_variance", *HISTORICAL),
            "sized by a confidence, and it has no default",
        ),
        (
            ("--objective", "mean_variance", *HISTORICAL, "--robust-confidence", "0.95"),
            "--robust-confidence is read only by robust",
        ),
        ((*ROBUST[:-1], "1"), "not strictly between 0 and 1"),
    ],
)  # fmt: skip
def test_robust_refuses_an_omega_it_cannot_read(
    run_po: CliRunner, model: str, args: tuple[str, ...], match: str
) -> None:
    assert match in _refused(run_po, model, *args)


def test_the_robust_confidence_is_hashed(run_po: CliRunner, model: str) -> None:
    first = _run(run_po, model, "optimize", *ROBUST)
    other = _run(run_po, model, "optimize", *ROBUST[:-1], "0.9")
    assert first["hashes"]["parameters"] != other["hashes"]["parameters"]


# ── resampled mean-variance ──────────────────────────────────────────────────


def test_resampling_is_reproduced_by_its_seed(run_po: CliRunner, model: str) -> None:
    first = _run(run_po, model, "optimize", *RESAMPLED)
    second = _run(run_po, model, "optimize", *RESAMPLED)
    assert first["rows"] == second["rows"]
    assert first["resampling"] == second["resampling"]
    record = first["resampling"]
    assert record["count"] == 50
    assert record["seed"] == 7
    assert record["observations"] == 11
    assert record["covariance"] == "ledoit_wolf"
    assert record["expected"] == "sample mean"
    assert [s["asset"] for s in record["spread"]] == [r["asset"] for r in first["rows"]]
    assert all(
        r["spread"] == s["sd"] for r, s in zip(first["rows"], record["spread"], strict=True)
    )
    assert first["diagnostics"]["solver"] is None
    assert max(Decimal(s["sd"]) for s in record["spread"]) > Decimal("0.05")
    with localcontext(PORTABLE_CONTEXT):
        total = sum(_weights(first["rows"]).values(), Decimal(0))
    assert abs(total - 1) <= Decimal("1E-9")
    other = _run(run_po, model, "optimize", *RESAMPLED[:-1], "8")
    assert other["rows"] != first["rows"]


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (RESAMPLED[:-2], "needs --resample-seed"),
        ((*RESAMPLED[:-4], "--resample-seed", "7"), "needs --resamples"),
        (("--objective", "mean_variance", *HISTORICAL, "--resamples", "5"), "read only by"),
        ((*RESAMPLED[:-3], "1", "--resample-seed", "7"), "1 resamples"),
    ],
)
def test_resampling_refuses_unstated_draws(
    run_po: CliRunner, model: str, args: tuple[str, ...], match: str
) -> None:
    assert match in _refused(run_po, model, *args)


@pytest.mark.parametrize(
    ("fmt", "name"), [("json", "resampled.json"), ("table", "resampled.txt")]
)
def test_the_resampled_target_matches_its_golden_file(
    run_po: CliRunner, model: str, fmt: str, name: str
) -> None:
    out = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *RESAMPLED, fmt=fmt).stdout
    _matches_golden(_normalised(out, fmt), name)


@pytest.mark.parametrize(("fmt", "name"), [("json", "robust.json"), ("table", "robust.txt")])
def test_the_robust_target_matches_its_golden_file(
    run_po: CliRunner, model: str, fmt: str, name: str
) -> None:
    out = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *ROBUST, fmt=fmt).stdout
    _matches_golden(_normalised(out, fmt), name)


# ── the robust frontier ──────────────────────────────────────────────────────


def test_the_robust_frontier_holds_each_worst_case_floor(run_po: CliRunner, model: str) -> None:
    data = _run(
        run_po, model, "frontier", "--expected", "historical", *MONTHS,
        "--risk", "robust", "--robust-confidence", "0.9", "--points", "5",
    )  # fmt: skip
    assert data["risk"] == "robust"
    drawn = data["frontier"]
    assert drawn["spacing"] == "even_in_worst_case_expected_return"
    assert drawn["lowest_expected_return"] is None
    assert drawn["highest_expected_return"] is None
    expected = {v["asset"]: Decimal(v["value"]) for v in data["expected_returns"]["values"]}
    robust = data["robust"]
    assert robust["worst_case_expected_return"]["target"] is None
    worsts = []
    for point in data["points"]:
        weights = {w["asset"]: Decimal(w["weight"]) for w in point["weights"]}
        worst = Decimal(point["worst_case_expected_return"])
        assert worst == _worst(weights, expected, robust)
        assert worst >= Decimal(point["floor"]) - Decimal("1E-8")
        worsts.append(worst)
    assert Decimal(drawn["lowest_worst_case_expected_return"]) == worsts[0]
    assert Decimal(drawn["highest_worst_case_expected_return"]) == worsts[-1]
    volatilities = [Decimal(p["volatility"]) for p in data["points"]]
    assert volatilities == sorted(volatilities)


def test_a_robust_frontier_needs_its_confidence(run_po: CliRunner, model: str) -> None:
    out = _refused(
        run_po, model, "--expected", "historical", *MONTHS, "--risk", "robust",
        command="frontier",
    )  # fmt: skip
    assert "sized by a confidence" in out
