"""`po optimize` through the real CLI. Issues #18 and #90, ADR 0061.

The book is `examples/sample_model.bmk` on 2025-12-31 (ALFA .35, BRAV .25,
CHAR .20, ECHO .20), with eleven months of its own history behind it.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import portable_po.app
import portable_po.argv
from tests.integration.conftest import ROOT, CliRunner
from tests.integration.test_global_flags_cli import _declared
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

MODEL = ROOT / "examples" / "sample_model.bmk"
GOLDEN = ROOT / "tests" / "golden" / "optimize"
AS_OF = "2025-12-31"
MEAN_VARIANCE = (
    "--objective",
    "mean_variance",
    "--expected",
    "historical",
    "--risk-aversion",
    "4",
    "--months",
    "11",
)


@pytest.fixture
def model(tmp_path: Path) -> str:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(MODEL, copy)
    return str(copy)


def _optimize(run_po: CliRunner, model: str, *args: str) -> dict[str, Any]:
    payload = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *args).json()
    assert payload["$schema"] == "po-optimize-1.5.json"
    errors = sorted(_validator("po-optimize-1.5.json").iter_errors(payload), key=str)
    assert not errors, [e.message for e in errors[:5]]
    return payload


def test_the_target_validates_and_is_labelled_theoretical(
    run_po: CliRunner, model: str
) -> None:
    """PORT-GIPS-J04, I11: labelled in every format, and no GIPS disclaimer."""
    payload = _optimize(run_po, model, *MEAN_VARIANCE)
    data = payload["data"]
    assert payload["disclaimer"] is None
    assert data["theoretical"]["is_supplemental"] is True
    assert "never linked to a track record" in data["theoretical"]["statement"]
    assert [row["asset"] for row in data["rows"]] == ["ALFA", "BRAV", "CHAR", "ECHO"]
    assert data["covariance"]["method"] == "ledoit_wolf"
    assert data["covariance"]["is_default"] is True
    assert data["expected_returns"]["method"] == "historical"
    assert data["objective"] == {
        "name": "mean_variance",
        "parameters": {"risk_aversion": "4"},
        "findings": {},
        "risk_budgets_source": None,
    }
    assert data["risk"] is None
    for fmt in ("table", "markdown"):
        out = run_po(
            "--bmk", model, "--as-of", AS_OF, "optimize", *MEAN_VARIANCE, fmt=fmt
        ).stdout
        assert "theoretical, ex ante" in out
        assert "never linked to a track record" in out
        assert "ledoit_wolf (the default)" in out


def test_solver_diagnostics_are_surfaced_on_a_degenerate_solve(
    run_po: CliRunner, model: str
) -> None:
    """A degenerate solve reports and does not pass quietly: it warns, in every format."""
    args = (
        "--objective",
        "minimum_variance",
        "--covariance",
        "sample",
        "--months",
        "3",
        "--allow-fewer-observations",
    )
    payload = _optimize(run_po, model, *args)
    shape = payload["data"]["diagnostics"]["conditioning"]
    assert shape["degenerate"] is True
    assert shape["condition_number"] is None
    assert any("more than one allocation" in w for w in payload["warnings"])
    table = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *args, fmt="table")
    assert "singular" in table.stdout
    assert "more than one allocation" in table.stderr + table.stdout


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (("--objective", "mean_variance", "--risk-aversion", "4"), "no default"),
        (("--objective", "mean_variance", "--expected", "historical"), "risk aversion"),
        (("--objective", "nonsense"), "--objective must be one of"),
        (("--objective", "minimum_variance", "--covariance", "guess"), "--covariance"),
        (
            ("--objective", "mean_variance", "--expected", "supplied", "--risk-aversion", "4"),
            "--expected-file goes with --expected supplied",
        ),
    ],
)
def test_nothing_is_guessed(
    run_po: CliRunner, model: str, args: tuple[str, ...], match: str
) -> None:
    found = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--months", "11", *args, expect=None
    )
    assert found.returncode in (2, 4), found.stderr
    assert match in found.stdout + found.stderr


# ── risk parity, HRP and maximum diversification (issue #90) ─────────────────


def _shares(payload: dict[str, Any]) -> dict[str, Decimal]:
    risk = payload["data"]["risk"]
    return {line["asset"]: Decimal(line["share"]) for line in risk["shares"]}


@pytest.mark.parametrize("objective", ["risk_parity", "hrp", "maximum_diversification"])
def test_each_risk_method_reports_each_assets_share_of_risk(
    run_po: CliRunner, model: str, objective: str
) -> None:
    payload = _optimize(run_po, model, "--objective", objective, "--months", "11")
    data = payload["data"]
    shares = _shares(payload)
    assert set(shares) == {"ALFA", "BRAV", "CHAR", "ECHO"}
    assert abs(sum(shares.values(), Decimal(0)) - 1) < Decimal("1E-20")
    assert [row["risk_share"] for row in data["rows"]] == [
        line["share"] for line in data["risk"]["shares"]
    ]
    assert all(Decimal(row["target"]) > 0 for row in data["rows"])
    assert data["expected_returns"] is None
    table = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--objective", objective, "--months",
        "11", fmt="table",
    ).stdout  # fmt: skip
    assert "Risk share" in table
    assert "never linked to a track record" in table


def test_risk_parity_gives_each_asset_an_equal_share_by_default(
    run_po: CliRunner, model: str
) -> None:
    payload = _optimize(run_po, model, "--objective", "risk_parity", "--months", "11")
    for share in _shares(payload).values():
        assert abs(share - Decimal("0.25")) < Decimal("1E-8")
    objective = payload["data"]["objective"]
    assert objective["parameters"] == {"risk_budgets": "equal", "risk_budgets_default": "true"}
    assert payload["data"]["diagnostics"]["status"] == "optimal"


def test_stated_risk_budgets_are_met_and_their_file_named(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    budgets = {"ALFA": "0.4", "BRAV": "0.3", "CHAR": "0.2", "ECHO": "0.1"}
    path = tmp_path / "budgets.csv"
    path.write_text(
        "symbol,budget\n" + "".join(f"{a},{b}\n" for a, b in budgets.items()), encoding="utf-8"
    )
    payload = _optimize(
        run_po,
        model,
        "--objective",
        "risk_parity",
        "--risk-budgets",
        str(path),
        "--months",
        "11",
    )
    for asset, share in _shares(payload).items():
        assert abs(share - Decimal(budgets[asset])) < Decimal("1E-8")
    objective = payload["data"]["objective"]
    assert objective["parameters"]["risk_budgets"] == "stated"
    assert objective["risk_budgets_source"].startswith("file budgets.csv, sha256 ")


def test_hrp_states_its_linkage_and_solves_nothing(run_po: CliRunner, model: str) -> None:
    payload = _optimize(run_po, model, "--objective", "hrp", "--months", "11")
    objective = payload["data"]["objective"]
    assert objective["parameters"] == {"linkage": "single", "linkage_default": "true"}
    assert sorted(objective["findings"]["leaf_order"].split(",")) == [
        "ALFA", "BRAV", "CHAR", "ECHO"
    ]  # fmt: skip
    diagnostics = payload["data"]["diagnostics"]
    assert diagnostics["solver"] is None and diagnostics["status"] is None
    ward = _optimize(
        run_po, model, "--objective", "hrp", "--linkage", "ward", "--months", "11"
    )["data"]["objective"]
    assert ward["parameters"] == {"linkage": "ward", "linkage_default": "false"}


def test_maximum_diversification_raises_the_ratio_and_takes_constraints(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    payload = _optimize(
        run_po, model, "--objective", "maximum_diversification", "--months", "11"
    )
    ratio = payload["data"]["risk"]["diversification_ratio"]
    assert Decimal(ratio["target"]) >= Decimal(ratio["current"])
    assert int(payload["data"]["objective"]["findings"]["dinkelbach_steps"]) >= 1
    cap = tmp_path / "constraints.toml"
    cap.write_text("[box]\nmax = 0.30\n", encoding="utf-8")
    capped = _optimize(
        run_po, model, "--objective", "maximum_diversification", "--constraints", str(cap),
        "--months", "11",
    )  # fmt: skip
    assert all(
        Decimal(r["target"]) <= Decimal("0.30") + Decimal("1E-8")
        for r in capped["data"]["rows"]
    )


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (
            ("--objective", "risk_parity", "--constraints", "CONSTRAINTS"),
            "takes no constraints",
        ),
        (("--objective", "hrp", "--constraints", "CONSTRAINTS"), "takes no constraints"),
        (("--objective", "hrp", "--risk-budgets", "BUDGETS"), "read only by risk parity"),
        (("--objective", "risk_parity", "--linkage", "ward"), "read only by HRP"),
        (("--objective", "hrp", "--linkage", "median"), "--linkage must be one of"),
        (("--objective", "hrp", "--expected", "historical"), "reads risk alone"),
        (("--objective", "risk_parity", "--risk-budgets", "SHORT"), "sum to 0.9, not 1"),
    ],
)
def test_a_risk_method_refuses_what_it_does_not_read(
    run_po: CliRunner, model: str, tmp_path: Path, args: tuple[str, ...], match: str
) -> None:
    files = {
        "CONSTRAINTS": ("constraints.toml", "[box]\nmax = 0.30\n"),
        "BUDGETS": (
            "budgets.csv",
            "symbol,budget\nALFA,0.25\nBRAV,0.25\nCHAR,0.25\nECHO,0.25\n",
        ),
        "SHORT": ("short.csv", "symbol,budget\nALFA,0.3\nBRAV,0.2\nCHAR,0.2\nECHO,0.2\n"),
    }
    stated = []
    for arg in args:
        if arg in files:
            name, text = files[arg]
            (tmp_path / name).write_text(text, encoding="utf-8")
            arg = str(tmp_path / name)
        stated.append(arg)
    found = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--months", "11", *stated, expect=None
    )
    assert found.returncode in (2, 4), found.stderr
    assert match in found.stdout + found.stderr


@pytest.mark.parametrize("book", [(), ("--port", "x.port", "--bmk", "x.bmk")])
def test_the_book_is_named_once(run_po: CliRunner, book: tuple[str, ...]) -> None:
    found = run_po(*book, "optimize", "--objective", "minimum_variance", expect=2)
    assert "--port or with --bmk" in found.stdout + found.stderr


def test_a_port_book_names_its_history(run_po: CliRunner, tmp_path: Path) -> None:
    port = tmp_path / "sample.port"
    shutil.copyfile(ROOT / "examples" / "sample.port", port)
    found = run_po(
        "--port", str(port), "--as-of", AS_OF, "optimize", "--objective", "minimum_variance",
        expect=2,
    )  # fmt: skip
    assert "--history" in found.stdout + found.stderr


def test_a_missing_index_is_refused(run_po: CliRunner, tmp_path: Path) -> None:
    found = run_po(
        "--bmk", str(tmp_path / "nowhere.bmk"), "optimize", "--objective", "minimum_variance",
        expect=3,
    )  # fmt: skip
    assert "does not exist" in found.stdout + found.stderr


def test_global_flags_mean_the_same_in_either_position(run_po: CliRunner, model: str) -> None:
    before = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--objective", "minimum_variance",
        "--months", "11",
    ).json()  # fmt: skip
    after = run_po(
        "optimize", "--objective", "minimum_variance", "--months", "11", "--bmk", model,
        "--as-of", AS_OF,
    ).json()  # fmt: skip
    for payload in (before, after):
        payload.pop("generated_at")
    assert before == after


def test_po_moves_exactly_the_flags_its_root_declares() -> None:
    flags, value_flags = _declared(portable_po.app.app)
    assert set(portable_po.argv.GLOBAL_FLAGS) == flags
    assert set(portable_po.argv.GLOBAL_VALUE_FLAGS) == value_flags


def _normalised(out: str, fmt: str) -> str:
    if fmt != "json":
        return out
    payload = json.loads(out)
    payload.pop("generated_at")
    payload.pop("portable_version")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@pytest.mark.parametrize(
    ("fmt", "name"),
    [("json", "sample.json"), ("table", "sample.txt"), ("markdown", "sample.md"),
     ("csv", "sample.csv")],
)  # fmt: skip
def test_the_sample_target_matches_its_golden_file(
    run_po: CliRunner, model: str, fmt: str, name: str
) -> None:
    """A pinned solve (ADR 0061 §7 and §8): a change in any library shows here."""
    out = run_po("--bmk", model, "--as-of", AS_OF, "optimize", *MEAN_VARIANCE, fmt=fmt).stdout
    _matches_golden(_normalised(out, fmt), name)


@pytest.mark.parametrize(("fmt", "name"), [("json", "hrp.json"), ("table", "hrp.txt")])
def test_the_sample_hrp_target_matches_its_golden_file(
    run_po: CliRunner, model: str, fmt: str, name: str
) -> None:
    """HRP solves nothing, so its weights move only if scipy's clustering does."""
    out = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--objective", "hrp", "--months", "11",
        fmt=fmt,
    ).stdout  # fmt: skip
    _matches_golden(_normalised(out, fmt), name)


# Interior solves differ by about 1e-11 from one CPU to another: the BLAS and
# LAPACK kernels numpy and the solvers call take different vector paths, so a
# robust solve's weights, or a resampled draw, lands a few ulps away and a
# figure written at full precision, or rounded at 1e-10, moves in its last
# digits (main, 2026-12-12). The full-precision formats are compared figure by
# figure within SOLVER_NOISE; table and markdown, rounded for reading, byte for
# byte. A library change that moves an answer by more than that still shows.
SOLVER_NOISE = Decimal("1e-9")
_FIGURE = re.compile(r"-?\d+(?:\.\d+)?")


def _matches_golden(out: str, name: str, directory: Path = GOLDEN) -> None:
    path = directory / name
    if os.environ.get("PORTABLE_REGENERATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding="utf-8", newline="\n")
    golden = path.read_text(encoding="utf-8")
    if name.endswith(".json"):
        apart = list(_apart(json.loads(golden), json.loads(out), "$"))
    elif name.endswith(".csv"):
        apart = list(_apart(_cells(golden), _cells(out), "row"))
    else:
        apart = [] if out == golden else ["the rendered text"]
    assert not apart, (
        f"{name} differs from its golden file at {', '.join(apart[:5])}. If the change is "
        "intended, rerun with PORTABLE_REGENERATE_GOLDEN=1 and review the diff."
    )


def _cells(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def _apart(golden: object, out: object, where: str) -> Iterator[str]:
    """Each place `out` differs from `golden` by more than SOLVER_NOISE."""
    if isinstance(golden, dict) and isinstance(out, dict):
        if golden.keys() != out.keys():
            yield f"{where} (keys)"
            return
        for key in golden:
            yield from _apart(golden[key], out[key], f"{where}.{key}")
    elif isinstance(golden, list) and isinstance(out, list):
        if len(golden) != len(out):
            yield f"{where} (length)"
            return
        for i, (g, o) in enumerate(zip(golden, out, strict=True)):
            yield from _apart(g, o, f"{where}[{i}]")
    elif (
        isinstance(golden, str)
        and isinstance(out, str)
        and _FIGURE.fullmatch(golden)
        and _FIGURE.fullmatch(out)
    ):
        if abs(Decimal(golden) - Decimal(out)) > SOLVER_NOISE:
            yield where
    elif golden != out or type(golden) is not type(out):
        yield where
