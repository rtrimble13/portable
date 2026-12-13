"""Black-Litterman through the real CLI: views, a named prior, the posterior fed on. Issue #90.

The book is `examples/sample_model.bmk` on 2025-12-31 with eleven months of
history. The prior is the book's own weights, or a copy of the model given a
membership on that date that holds DELT, which so extends the book. Every
check here reads the JSON: the posterior's covariance must be the risk model
the target's figures were computed on, and each view must be reported as it
was applied.
"""

from __future__ import annotations

import hashlib
import shutil
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest

from portable_core.decimals import PORTABLE_CONTEXT
from tests.integration.conftest import ROOT, CliRunner, _module_runner
from tests.integration.test_po_optimize_cli import _matches_golden, _normalised
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

MODEL = ROOT / "examples" / "sample_model.bmk"
AS_OF = "2025-12-31"

VIEWS = """\
[[view]]
kind = "absolute"
asset = "ALFA"
return = 0.09
source = "house view"
date = 2025-12-01

[[view]]
kind = "relative"
weights = { BRAV = 1, ECHO = -1 }
return = 0.02
confidence = 0.6
source = "the owner"
date = 2025-12-15
"""
BL = ("--expected", "black_litterman", "--risk-aversion", "2.5", "--months", "11")


@pytest.fixture
def model(tmp_path: Path) -> str:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(MODEL, copy)
    return str(copy)


@pytest.fixture
def views(tmp_path: Path) -> str:
    return _write(tmp_path, VIEWS)


def _write(tmp_path: Path, text: str, name: str = "views.toml") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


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


def _by_asset(items: list[dict[str, Any]], key: str = "value") -> dict[str, Decimal]:
    return {item["asset"]: Decimal(item[key]) for item in items}


def _variance(weights: dict[str, Decimal], covariance: dict[str, Any]) -> Decimal:
    assets = covariance["assets"]
    matrix = covariance["matrix"]
    with localcontext(PORTABLE_CONTEXT):
        return sum(
            (
                weights[a] * weights[b] * Decimal(matrix[i][j])
                for i, a in enumerate(assets)
                for j, b in enumerate(assets)
            ),
            Decimal(0),
        )


def test_mean_variance_reads_the_posterior_and_reports_every_view(
    run_po: CliRunner, model: str, views: str
) -> None:
    data = _run(
        run_po, model, "optimize", "--objective", "mean_variance", *BL,
        "--views", views, "--prior", "book",
    )  # fmt: skip
    bl = data["black_litterman"]
    assert bl["basis"] == "annualized, in excess of the riskless rate"
    assert (bl["risk_aversion"], bl["tau_default"]) == ("2.5", True)
    with localcontext(PORTABLE_CONTEXT):
        assert Decimal(bl["tau"]) == Decimal(1) / 11
    assert bl["prior"]["kind"] == "book"
    assert (bl["prior"]["file"], bl["prior"]["sha256"]) == (None, None)
    assert sum(_by_asset(bl["prior"]["weights"], "weight").values()) == 1
    assert bl["views_file"]["sha256"] == hashlib.sha256(VIEWS.encode()).hexdigest()
    assert data["hashes"]["views"] == bl["views_file"]["sha256"]
    assert data["hashes"]["prior"] is None

    first, second = bl["views"]
    equilibrium = _by_asset(bl["equilibrium"])
    posterior = _by_asset(bl["posterior"])
    assert (first["omega_method"], first["confidence"]) == ("he_litterman", None)
    assert (second["omega_method"], second["confidence"]) == ("idzorek", "0.6")
    assert Decimal(first["prior_value"]) == equilibrium["ALFA"]
    assert Decimal(first["posterior_value"]) == posterior["ALFA"]
    with localcontext(PORTABLE_CONTEXT):
        # The covariance is Decimal at 34 digits (ADR 0067 §3), so the
        # difference is taken in the context the code takes it in.
        assert Decimal(second["prior_value"]) == equilibrium["BRAV"] - equilibrium["ECHO"]
        gap = Decimal(second["posterior_value"]) - (posterior["BRAV"] - posterior["ECHO"])
    assert abs(gap) <= Decimal("1E-30")

    expected = data["expected_returns"]
    assert expected["method"] == "black_litterman"
    assert _by_asset(expected["values"]) == posterior
    rows = {row["asset"]: row for row in data["rows"]}
    assert {a: Decimal(r["posterior"]) for a, r in rows.items()} == posterior
    assert {a: Decimal(r["equilibrium"]) for a, r in rows.items()} == equilibrium


def test_the_target_is_measured_on_the_posterior_covariance(
    run_po: CliRunner, model: str, views: str
) -> None:
    """Minimum variance reads the posterior's covariance, and so does its volatility."""
    data = _run(
        run_po, model, "optimize", "--objective", "minimum_variance", *BL,
        "--views", views, "--prior", "book",
    )  # fmt: skip
    covariance = data["black_litterman"]["posterior_covariance"]
    assert covariance["method"] == "black_litterman_posterior"
    assert data["covariance"]["method"] == "ledoit_wolf"
    target = {row["asset"]: Decimal(row["target"]) for row in data["rows"]}
    with localcontext(PORTABLE_CONTEXT):
        assert Decimal(data["target"]["volatility"]) == _variance(target, covariance).sqrt()
    # The posterior is wider than the estimate: tau Sigma is added, less what views explain.
    plain = _run(run_po, model, "optimize", "--objective", "minimum_variance", "--months", "11")
    assert Decimal(data["current"]["volatility"]) > Decimal(plain["current"]["volatility"])


def test_risk_parity_spreads_the_posterior_s_risk(
    run_po: CliRunner, model: str, views: str
) -> None:
    data = _run(
        run_po, model, "optimize", "--objective", "risk_parity", *BL,
        "--views", views, "--prior", "book",
    )  # fmt: skip
    shares = _by_asset(data["risk"]["shares"], "share")
    for share in shares.values():
        assert abs(share - Decimal("0.25")) < Decimal("1E-6")


def test_a_prior_index_extends_the_book_and_is_recorded_with_its_hash(
    run_po: CliRunner, model: str, views: str, tmp_path: Path
) -> None:
    index = tmp_path / "prior.bmk"
    shutil.copyfile(MODEL, index)
    _module_runner("portable_bmk", tmp_path)(
        "--bmk", str(index), "--as-of", AS_OF, "--yes", "reconstitute",
        "ALFA=0.3", "BRAV=0.2", "CHAR=0.2", "DELT=0.1", "ECHO=0.2",
    )  # fmt: skip
    data = _run(
        run_po, model, "optimize", "--objective", "mean_variance", *BL,
        "--views", views, "--prior", str(index),
    )  # fmt: skip
    prior = data["black_litterman"]["prior"]
    assert prior["kind"] == "index"
    assert prior["file"] == "prior.bmk"
    assert prior["sha256"] == hashlib.sha256(index.read_bytes()).hexdigest()
    assert data["hashes"]["prior"] == prior["sha256"]
    assert "DELT" in data["book"]["added"]
    weights = _by_asset(prior["weights"], "weight")
    assert weights == {
        "ALFA": Decimal("0.3"),
        "BRAV": Decimal("0.2"),
        "CHAR": Decimal("0.2"),
        "ECHO": Decimal("0.2"),
        "DELT": Decimal("0.1"),
    }
    assert {row["asset"]: Decimal(row["current"]) for row in data["rows"]}["DELT"] == 0


def test_a_view_held_with_certainty_is_met_and_a_stated_tau_is_not_the_default(
    run_po: CliRunner, model: str, tmp_path: Path
) -> None:
    certain = _write(
        tmp_path,
        '[[view]]\nkind = "absolute"\nasset = "CHAR"\nreturn = 0.05\nconfidence = 1\n'
        'source = "test"\ndate = 2025-12-31\n',
    )
    data = _run(
        run_po, model, "optimize", "--objective", "mean_variance", *BL,
        "--views", certain, "--prior", "book", "--tau", "0.05",
    )  # fmt: skip
    bl = data["black_litterman"]
    (line,) = bl["views"]
    assert Decimal(line["omega"]) == 0
    assert abs(Decimal(line["posterior_value"]) - Decimal("0.05")) <= Decimal("1E-25")
    assert (bl["tau"], bl["tau_default"]) == ("0.05", False)


def test_the_frontier_is_drawn_on_the_posterior(
    run_po: CliRunner, model: str, views: str
) -> None:
    data = _run(
        run_po, model, "frontier", *BL, "--points", "5", "--views", views, "--prior", "book"
    )
    posterior = _by_asset(data["black_litterman"]["posterior"])
    assert _by_asset(data["expected_returns"]["values"]) == posterior
    covariance = data["black_litterman"]["posterior_covariance"]
    for point in data["points"]:
        weights = _by_asset(point["weights"], "weight")
        with localcontext(PORTABLE_CONTEXT):
            assert Decimal(point["volatility"]) == _variance(weights, covariance).sqrt()


def test_monte_carlo_scenarios_are_drawn_from_the_posterior(
    run_po: CliRunner, model: str, views: str
) -> None:
    data = _run(
        run_po, model, "optimize", "--objective", "minimum_cvar", *BL,
        "--views", views, "--prior", "book", "--scenarios", "monte_carlo",
        "--scenario-count", "500", "--seed", "7",
    )  # fmt: skip
    drawn = data["tail_risk"]["scenarios"]
    assert drawn["parameters"]["expected"] == "black_litterman"
    assert drawn["parameters"]["covariance"] == "black_litterman_posterior"
    posterior = data["black_litterman"]["posterior_covariance"]
    assert (
        drawn["input_hash"]
        == hashlib.sha256(
            f"{data['expected_returns']['input_hash']}\n{posterior['input_hash']}".encode()
        ).hexdigest()
    )


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (("--objective", "minimum_variance", "--views", "V"), "read only by Black-Litterman"),
        (("--objective", "minimum_variance", "--tau", "0.1"), "read only by Black-Litterman"),
        (("--objective", "mean_variance", *BL, "--prior", "book"), "none was named"),
        (("--objective", "mean_variance", *BL, "--views", "V"), "has no default"),
        (
            ("--objective", "mean_variance", "--expected", "black_litterman", "--views", "V",
             "--prior", "book", "--months", "11"),
            "needs a risk aversion",
        ),
        (
            ("--objective", "minimum_cvar", *BL, "--views", "V", "--prior", "book",
             "--scenarios", "historical"),
            "reads neither the Black-Litterman",
        ),
        (
            ("--objective", "mean_variance", *BL, "--views", "V", "--prior", "book",
             "--tau", "0"),
            "not positive",
        ),
    ],
)  # fmt: skip
def test_black_litterman_s_flags_are_refused_where_nothing_reads_them_or_one_is_missing(
    run_po: CliRunner, model: str, views: str, args: tuple[str, ...], match: str
) -> None:
    given = tuple(views if a == "V" else a for a in args)
    assert match in _refused(run_po, model, *given)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("", "states no view"),
        ("[budget]\ntotal = 1\n", "which a views file does not know"),
        (VIEWS + "colour = 'red'\n", "which an relative view does not know"),
        (
            '[[view]]\nkind = "absolute"\nasset = "ALFA"\nreturn = 0.05\ndate = 2025-12-01\n',
            "states no source",
        ),
        (
            '[[view]]\nkind = "absolute"\nasset = "ZULU"\nreturn = 0.05\nsource = "x"\n'
            "date = 2025-12-01\n",
            "which the book does not hold",
        ),
        (
            '[[view]]\nkind = "absolute"\nasset = "ALFA"\nreturn = 0.05\nsource = "x"\n'
            "date = 2026-01-02\n",
            "after the date",
        ),
        (
            '[[view]]\nkind = "absolute"\nasset = "ALFA"\nreturn = 0.05\nsource = "x"\n'
            "date = 2025-12-01T09:00:00\n",
            "not a date",
        ),
        (
            '[[view]]\nkind = "relative"\nweights = { ALFA = 1, BRAV = -0.5 }\n'
            'return = 0.05\nsource = "x"\ndate = 2025-12-01\n',
            "is relative",
        ),
        (
            '[[view]]\nkind = "absolute"\nasset = "ALFA"\nreturn = "0.05"\nsource = "x"\n'
            "date = 2025-12-01\n",
            "not a number",
        ),
        (
            '[[view]]\nkind = "absolute"\nasset = "ALFA"\nreturn = 0.05\nconfidence = 0\n'
            'source = "x"\ndate = 2025-12-01\n',
            "outside (0, 1]",
        ),
        (
            '[[view]]\nkind = "outlook"\nasset = "ALFA"\nreturn = 0.05\nsource = "x"\n'
            "date = 2025-12-01\n",
            "has the kind",
        ),
    ],
)
def test_a_views_file_that_cannot_be_read_as_written_is_refused(
    run_po: CliRunner, model: str, tmp_path: Path, text: str, match: str
) -> None:
    path = _write(tmp_path, text)
    found = _refused(
        run_po, model, "--objective", "mean_variance", *BL, "--views", path, "--prior", "book"
    )
    assert match in found


@pytest.mark.parametrize(("fmt", "name"), [("json", "black_litterman.json"),
                                           ("table", "black_litterman.txt")])  # fmt: skip
def test_the_sample_black_litterman_target_matches_its_golden_file(
    run_po: CliRunner, model: str, tmp_path: Path, fmt: str, name: str
) -> None:
    views = tmp_path / "views.toml"
    views.write_text(VIEWS, encoding="utf-8")
    out = run_po(
        "--bmk", model, "--as-of", AS_OF, "optimize", "--objective", "mean_variance", *BL,
        "--views", str(views), "--prior", "book", fmt=fmt,
    ).stdout  # fmt: skip
    _matches_golden(_normalised(out, fmt), name)
