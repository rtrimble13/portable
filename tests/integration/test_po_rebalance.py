"""`po rebalance`: one tax-aware solve across every account to a portfolio target. Issue #36.

**The household**, small enough to work by hand. On 2025-12-01 XYZ (equity)
and BND (bonds) are both at 100.

* **T**, taxable at 37% short-term and 15% long-term, holds 100 XYZ bought at
  80 on 2025-06-02: a short-term gain of $20 a share, $7.40 of tax, 7.4 cents a
  dollar sold.
* **IRA**, tax-deferred, holds 100 XYZ bought at 90 on 2024-06-03: untaxed.

The policy is equity 50% ± 5, bonds 50% ± 5, cash 0% ± 2, and BND is the
bonds vehicle. The portfolio is $20,000, all of it equity: $10,000 off target.
λ is 0.05: a sale is made where its tax is under 5 cents a dollar moved.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from tests.integration.conftest import CliRunner, _module_runner, build_template, copy_template
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

ON = "2025-12-01"
SCHEMA = "po-rebalance-1.0.json"
LAMBDA = "0.05"
BONDS = ("--vehicle", "bonds=BND")


def _build_household(run_pt: CliRunner, portfolio: Path) -> None:
    run_pt("init", str(portfolio), "--name", "Household", "--inception", "2024-01-02")
    port = str(portfolio)

    def pt(*args: str) -> None:
        run_pt("--port", port, *args)

    pt("allocation", "class", "add", "equity", "--description", "Stocks")
    pt("allocation", "class", "add", "bonds", "--description", "Bonds")
    for symbol in ("XYZ", "BND"):
        pt("instrument", "add", symbol, "--type", "etf")
    pt("--as-of", "2024-01-02", "allocation", "classify", "XYZ", "equity")
    pt("--as-of", "2024-01-02", "allocation", "classify", "BND", "bonds")
    pt("account", "add", "--name", "T", "--type", "taxable", "--opened", "2024-01-02",
       "--relief-method", "fifo")  # fmt: skip
    pt("account", "tax-rates", "set", "-a", "T", "--short", "0.37", "--long", "0.15",
       "--effective-from", "2024-01-01")  # fmt: skip
    pt("cash", "deposit", "-a", "T", "--amount", "8000", "--date", "2024-01-02")
    pt("buy", "XYZ", "--qty", "100", "--price", "80", "--date", "2025-06-02", "-a", "T")
    pt("account", "add", "--name", "IRA", "--type", "tax_deferred", "--opened", "2024-01-02",
       "--relief-method", "fifo")  # fmt: skip
    pt("cash", "deposit", "-a", "IRA", "--amount", "9000", "--date", "2024-01-02")
    pt("buy", "XYZ", "--qty", "100", "--price", "90", "--date", "2024-06-03", "-a", "IRA")
    for symbol in ("XYZ", "BND"):
        pt("price", "set", symbol, "--price", "100", "--date", ON)
    pt("allocation", "target", "set", "equity=0.5:0.05", "bonds=0.5:0.05", "cash=0:0.02",
       "--effective-from", "2024-01-02")  # fmt: skip


@pytest.fixture(scope="module")
def household_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_template(tmp_path_factory, _build_household)


@pytest.fixture
def household(household_template: Path, tmp_path: Path) -> Path:
    return copy_template(household_template, tmp_path / "t.port")


def _pt(run_pt: CliRunner, port: Path, *args: str) -> None:
    run_pt("--port", str(port), *args)


def _policy(run_pt: CliRunner, port: Path, *targets: str) -> None:
    """A new policy from --as-of: the household's is replaced for this test."""
    _pt(run_pt, port, "allocation", "target", "set", *targets, "--effective-from", ON)


def _rebalance(run_po: CliRunner, port: Path, *args: str, expect: int = 0) -> Any:
    result = run_po(
        "--port", str(port), "--as-of", ON, "rebalance", "--tax-per-dollar-moved", LAMBDA,
        *args, expect=expect,
    )  # fmt: skip
    if expect:
        return result
    payload = result.json()
    assert payload["$schema"] == SCHEMA
    errors = sorted(_validator(SCHEMA).iter_errors(payload), key=str)
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors[:5]]
    return payload


def _trades(payload: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    return [
        (t["account"], t["side"], t["symbol"], t["quantity"]) for t in payload["data"]["rows"]
    ]


def _classes(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["asset_class"]: c for c in payload["data"]["classes"]}


def _accounts(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {a["account"]: a for a in payload["data"]["accounts"]}


def _model(tmp_path: Path, name: str, **weights: str) -> Path:
    path = tmp_path / f"{name}.bmk"
    bmk = _module_runner("portable_bmk", tmp_path)
    bmk("init", str(path), "--name", name, "--description", "test",
        "--base-date", "2025-01-02")  # fmt: skip
    for symbol in weights:
        bmk("--bmk", str(path), "security", "add", symbol, "--type", "etf")
    bmk("--bmk", str(path), "methodology", "set", "--weighting", "custom",
        "--rebalance", "never", "--effective-from", "2025-01-02")  # fmt: skip
    bmk("--bmk", str(path), "reconstitute", *(f"{s}={w}" for s, w in weights.items()),
        "--effective-date", "2025-01-02")  # fmt: skip
    return path


# ── one solve across the accounts ────────────────────────────────────────────


def test_a_portfolio_rebalance_sells_where_it_costs_no_tax(
    run_po: CliRunner, household: Path
) -> None:
    # Either account's XYZ would move the portfolio to its target; the IRA's is
    # free and T's would cost $740. Each account keeps its own cash.
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS)
    assert _trades(payload) == [("IRA", "sell", "XYZ", "100"), ("IRA", "buy", "BND", "100")]
    data = payload["data"]
    assert (data["portfolio"]["distance_before"], data["portfolio"]["distance_after"]) == (
        "10000.00",
        "0.00",
    )
    classes = _classes(payload)
    assert (classes["equity"]["status_before"], classes["equity"]["status_after"]) == (
        "above",
        "inside",
    )
    assert classes["bonds"]["weight_after"] == "0.5"
    accounts = _accounts(payload)
    assert accounts["T"]["replayed_tax"] == "0"
    assert accounts["IRA"]["cash_after"] == "0.00"
    assert data["target"]["kind"] == "policy"


def test_a_large_short_term_gain_is_not_realized_to_correct_drift(
    run_po: CliRunner, run_pt: CliRunner, household: Path
) -> None:
    # Equity to 25%: $15,000 to move. The IRA's $10,000 is free; T's would cost
    # 7.4 cents a dollar against λ's 5, so equity is left above its band, said so.
    _policy(run_pt, household, "equity=0.25:0.05", "bonds=0.75:0.05", "cash=0:0.02")
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS)
    assert _trades(payload) == [("IRA", "sell", "XYZ", "100"), ("IRA", "buy", "BND", "100")]
    classes = _classes(payload)
    assert classes["equity"]["status_after"] == "above"
    assert payload["data"]["portfolio"]["distance_after"] == "5000.00"


# ── issue #36's acceptance ───────────────────────────────────────────────────


def test_within_band_positions_are_not_traded(
    run_po: CliRunner, run_pt: CliRunner, household: Path
) -> None:
    # Equity at 95.2% against 95% ± 5 is inside: never sold, so a $1,000
    # contribution buys bonds with cash alone, and every XYZ holding is listed.
    _pt(run_pt, household, "cash", "deposit", "-a", "T", "--amount", "1000", "--date", ON)
    _policy(run_pt, household, "equity=0.95:0.05", "bonds=0.05:0.01", "cash=0:0")
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS)
    assert _trades(payload) == [("T", "buy", "BND", "10")]
    classes = _classes(payload)
    assert classes["equity"]["inside_band_before"] is True
    assert classes["bonds"]["inside_band_before"] is False
    excluded = payload["data"]["tax_model"]["excluded_lots"]
    assert sorted((e["reason"], e["account"]) for e in excluded) == [
        ("in_band", "IRA"),
        ("in_band", "T"),
    ]


def test_a_class_inside_its_band_is_bought_only_to_its_target(
    run_po: CliRunner, run_pt: CliRunner, household: Path
) -> None:
    # $5,000 deposited: bonds at 0% against 4% ± 5 are inside, so they may be
    # bought only up to their $1,000 target; equity, inside too, is not sold.
    _pt(run_pt, household, "cash", "deposit", "-a", "T", "--amount", "5000", "--date", ON)
    _policy(run_pt, household, "equity=0.8:0.05", "bonds=0.04:0.05", "cash=0.16:0.05")
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS)
    assert _trades(payload) == [("T", "buy", "BND", "10")]
    bonds = _classes(payload)["bonds"]
    assert (bonds["inside_band_before"], bonds["most_bought"]) == (True, "1000.00")
    assert payload["data"]["portfolio"]["distance_after"] == "0.00"


def test_contribution_is_directed_to_the_underweight_sleeve_before_trading(
    run_po: CliRunner, run_pt: CliRunner, household: Path
) -> None:
    # $5,000 deposited in T: with --no-sales it all goes to bonds, the
    # underweight class, and nothing is sold. Without it, the IRA sells too.
    _pt(run_pt, household, "cash", "deposit", "-a", "T", "--amount", "5000", "--date", ON)
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS, "--no-sales")
    assert _trades(payload) == [("T", "buy", "BND", "50")]
    assert payload["data"]["parameters"]["no_sales"] is True
    selling = _rebalance(run_po, household, "--to", "policy", *BONDS)
    assert ("IRA", "sell", "XYZ") in {t[:3] for t in _trades(selling)}


def test_a_rebalance_target_may_be_a_bmk(
    run_po: CliRunner, household: Path, tmp_path: Path
) -> None:
    # Half XYZ, half BND as a .bmk: the same trades as the policy, each member
    # a class of its own, and no --vehicle.
    model = _model(tmp_path, "Half", XYZ="0.5", BND="0.5")
    payload = _rebalance(run_po, household, "--to", str(model))
    assert _trades(payload) == [("IRA", "sell", "XYZ", "100"), ("IRA", "buy", "BND", "100")]
    data = payload["data"]
    assert data["target"]["kind"] == "index"
    assert data["target"]["index"]["index_name"] == "Half"
    assert sorted(_classes(payload)) == ["BND", "XYZ", "cash"]


# ── cash for a withdrawal ────────────────────────────────────────────────────


def test_raise_leaves_the_cash_for_a_withdrawal(run_po: CliRunner, household: Path) -> None:
    # $1,000 is to leave T, which has no cash: it sells 10 XYZ for it, and the
    # target is the $19,000 left, which the IRA moves to.
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS, "--raise", "T=1000")
    assert _trades(payload) == [
        ("IRA", "sell", "XYZ", "95"),
        ("T", "sell", "XYZ", "10"),
        ("IRA", "buy", "BND", "95"),
    ]
    assert _accounts(payload)["T"]["cash_after"] == "1000.00"
    portfolio = payload["data"]["portfolio"]
    assert (portfolio["raised"], portfolio["total_after"]) == ("1000", "19000.00")
    assert portfolio["distance_after"] == "0.00"


# ── what is refused, and what is never written ───────────────────────────────


def test_an_underweight_class_with_no_vehicle_is_refused(
    run_po: CliRunner, household: Path
) -> None:
    result = _rebalance(run_po, household, "--to", "policy", expect=4)
    assert "bonds is under its target and no account may buy it" in result.stdout


def test_an_unclassified_holding_is_refused(
    run_po: CliRunner, run_pt: CliRunner, household: Path
) -> None:
    _pt(run_pt, household, "instrument", "add", "ODD", "--type", "etf")
    _pt(run_pt, household, "price", "set", "ODD", "--price", "10", "--date", ON)
    _pt(
        run_pt,
        household,
        "buy",
        "ODD",
        "--qty",
        "1",
        "--price",
        "10",
        "--date",
        ON,
        "-a",
        "IRA",
    )
    result = _rebalance(run_po, household, "--to", "policy", *BONDS, expect=4)
    assert "IRA:ODD is classified into no class" in result.stdout


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--to", "policy", "--band", "0.05", *BONDS), "--band and --cash-weight shape a .bmk"),
        (("--to", "policy", *BONDS, "--raise", "NOPE=5"), "--raise names NOPE"),
    ],
)
def test_flags_that_do_not_fit_the_target_are_refused(
    run_po: CliRunner, household: Path, args: tuple[str, ...], message: str
) -> None:
    result = _rebalance(run_po, household, *args, expect=4)
    assert message in result.stdout


def test_lambda_is_required(run_po: CliRunner, household: Path) -> None:
    result = run_po("--port", str(household), "--as-of", ON, "rebalance", "--to", "policy",
                    expect=2)  # fmt: skip
    assert "needs --tax-per-dollar-moved" in result.stdout


def test_the_ledger_is_untouched(run_po: CliRunner, household: Path) -> None:
    before = hashlib.sha256(household.read_bytes()).hexdigest()
    _rebalance(run_po, household, "--to", "policy", *BONDS)
    assert hashlib.sha256(household.read_bytes()).hexdigest() == before


def test_the_table_lists_trades_and_classes(run_po: CliRunner, household: Path) -> None:
    result = run_po("--port", str(household), "--as-of", ON, "--format", "table",
                    "rebalance", "--to", "policy", "--tax-per-dollar-moved", LAMBDA,
                    *BONDS)  # fmt: skip
    assert "Classes (replayed)" in result.stdout
    assert "Off target: 10000.00 before, 0.00 after" in result.stdout
