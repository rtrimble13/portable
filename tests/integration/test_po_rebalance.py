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
SCHEMA = "po-rebalance-1.2.json"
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


# ── integer limits (part 3) ──────────────────────────────────────────────────


def test_a_rebalance_trade_is_nothing_or_at_least_the_minimum(
    run_po: CliRunner, household: Path
) -> None:
    # The IRA's $10,000 each way is over $5,000; no trade could reach $20,000.
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS, "--min-trade", "5000")
    assert _trades(payload) == [("IRA", "sell", "XYZ", "100"), ("IRA", "buy", "BND", "100")]
    assert payload["data"]["limits"]["min_trade"] == "5000"
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS, "--min-trade", "20000")
    assert _trades(payload) == []
    assert payload["data"]["portfolio"]["distance_after"] == "10000.00"


def test_a_rebalance_account_ends_holding_no_more_than_the_most_allowed(
    run_po: CliRunner, run_pt: CliRunner, household: Path
) -> None:
    # Bonds to 30%: sixty of the IRA's XYZ for sixty BND would leave it two
    # holdings. Allowed one, it sells all of them ($4,000 off target) rather
    # than none ($6,000). Buying sixty BND or a hundred leaves the same $4,000
    # off, in cash or in bonds; the tie-break buys the sixty, which trade less.
    _policy(run_pt, household, "equity=0.7:0.05", "bonds=0.3:0.05", "cash=0:0.02")
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS)
    assert _trades(payload) == [("IRA", "sell", "XYZ", "60"), ("IRA", "buy", "BND", "60")]
    payload = _rebalance(run_po, household, "--to", "policy", *BONDS, "--max-holdings", "1")
    assert _trades(payload) == [("IRA", "sell", "XYZ", "100"), ("IRA", "buy", "BND", "60")]
    assert payload["data"]["portfolio"]["distance_after"] == "4000.00"
    holdings = {h["account"]: h for h in payload["data"]["limits"]["holdings"]}
    assert holdings["IRA"] == {"account": "IRA", "before": 1, "after": 1}
    assert holdings["T"] == {"account": "T", "before": 1, "after": 1}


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


# ── asset location (part 2) ──────────────────────────────────────────────────
#
# BND pays $1 a share a quarter, $4 a year on a price of 100: a 4% yield, all
# ordinary dividends, so 1.48 cents of tax a year on each dollar of it T
# holds at 37%, and nothing in the IRA. XYZ pays nothing.

QUARTERS = ("2025-01-02", "2025-04-01", "2025-07-01", "2025-10-01")
LOCATED = ("--vehicle", "bonds=BND", "--vehicle", "equity=XYZ")


def _household_with_classes(pt: Any) -> None:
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
    pt("account", "add", "--name", "IRA", "--type", "tax_deferred", "--opened", "2024-01-02",
       "--relief-method", "fifo")  # fmt: skip


def _finish(pt: Any) -> None:
    for symbol in ("XYZ", "BND"):
        pt("price", "set", symbol, "--price", "100", "--date", ON)
    pt("allocation", "target", "set", "equity=0.5:0.05", "bonds=0.5:0.05", "cash=0:0.02",
       "--effective-from", "2024-01-02")  # fmt: skip


def _build_located(run_pt: CliRunner, portfolio: Path) -> None:
    """T: 100 XYZ and $10,100 of cash. IRA: 90 XYZ, 10 BND paying $40, $40 of cash.

    $31,040 in all: equity $19,000, bonds $1,000, cash $11,040.
    """
    run_pt("init", str(portfolio), "--name", "Located", "--inception", "2024-01-02")

    def pt(*args: str) -> None:
        run_pt("--port", str(portfolio), *args)

    _household_with_classes(pt)
    pt("cash", "deposit", "-a", "T", "--amount", "20000", "--date", "2024-01-02")
    pt("buy", "XYZ", "--qty", "100", "--price", "99", "--date", "2024-06-03", "-a", "T")
    pt("cash", "deposit", "-a", "IRA", "--amount", "10000", "--date", "2024-01-02")
    pt("buy", "XYZ", "--qty", "90", "--price", "90", "--date", "2024-06-03", "-a", "IRA")
    pt("buy", "BND", "--qty", "10", "--price", "100", "--date", "2024-06-03", "-a", "IRA")
    for on in QUARTERS:
        pt("income", "dividend", "BND", "--non-qualified", "-a", "IRA", "--amount", "10",
           "--ex-date", on, "--pay-date", on)  # fmt: skip
    _finish(pt)


def _build_misplaced(run_pt: CliRunner, portfolio: Path) -> None:
    """T: 100 BND bought at 99, paying $400 a year. IRA: 100 XYZ. Both at target."""
    run_pt("init", str(portfolio), "--name", "Misplaced", "--inception", "2024-01-02")

    def pt(*args: str) -> None:
        run_pt("--port", str(portfolio), *args)

    _household_with_classes(pt)
    pt("cash", "deposit", "-a", "T", "--amount", "9900", "--date", "2024-01-02")
    pt("buy", "BND", "--qty", "100", "--price", "99", "--date", "2024-06-03", "-a", "T")
    for on in QUARTERS:
        pt("income", "dividend", "BND", "--non-qualified", "-a", "T", "--amount", "100",
           "--ex-date", on, "--pay-date", on)  # fmt: skip
    pt("cash", "withdraw", "-a", "T", "--amount", "400", "--date", "2025-10-02")
    pt("cash", "deposit", "-a", "IRA", "--amount", "9000", "--date", "2024-01-02")
    pt("buy", "XYZ", "--qty", "100", "--price", "90", "--date", "2024-06-03", "-a", "IRA")
    _finish(pt)


@pytest.fixture(scope="module")
def located_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_template(tmp_path_factory, _build_located)


@pytest.fixture
def located(located_template: Path, tmp_path: Path) -> Path:
    return copy_template(located_template, tmp_path / "located.port")


@pytest.fixture(scope="module")
def misplaced_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_template(tmp_path_factory, _build_misplaced)


@pytest.fixture
def misplaced(misplaced_template: Path, tmp_path: Path) -> Path:
    return copy_template(misplaced_template, tmp_path / "misplaced.port")


def _holdings(payload: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(h["account"], h["symbol"]): h for h in payload["data"]["location"]["holdings"]}


def test_asset_location_moves_tax_inefficient_assets_to_sheltered_accounts(
    run_po: CliRunner, located: Path
) -> None:
    # Without location, T's own cash buys the bonds: it is the cheapest trade.
    plain = _rebalance(run_po, located, "--to", "policy", *LOCATED)
    assert _trades(plain) == [
        ("IRA", "sell", "XYZ", "35"),
        ("IRA", "buy", "BND", "44"),
        ("T", "buy", "BND", "101"),
    ]
    assert plain["data"]["location"] is None
    # Three years of drag at 1.48 cents a dollar is 4.44 cents: the IRA holds
    # every bond it can, and T buys equity and only the bonds left over.
    payload = _rebalance(run_po, located, "--to", "policy", *LOCATED, "--location-years", "3")
    assert _trades(payload) == [
        ("IRA", "sell", "XYZ", "90"),
        ("IRA", "buy", "BND", "99"),
        ("T", "buy", "BND", "45"),
        ("T", "buy", "XYZ", "56"),
    ]
    location = payload["data"]["location"]
    yields = {y["symbol"]: y for y in location["yields"]}
    assert (yields["BND"]["source"], yields["BND"]["account"]) == ("ledger", "IRA")
    assert yields["BND"]["by_kind"] == {"ordinary_dividend": "0.04"}
    assert [d["per_share"] for d in yields["BND"]["distributions"]] == ["1.00"] * 4
    assert yields["XYZ"]["yield"] == "0"
    drags = {(d["account"], d["symbol"]): d["per_year"] for d in location["drags"]}
    assert drags == {("T", "BND"): "0.0148", ("T", "XYZ"): "0"}
    assert _holdings(payload)[("T", "BND")]["drag_after"] == "66.60"
    assert location["drag_after"] == "66.60"
    assert all(c["status_after"] == "inside" for c in payload["data"]["classes"])


def test_bands_hold_without_relocate(run_po: CliRunner, misplaced: Path) -> None:
    # Both classes sit at target, so neither is sold, however T's bonds drag.
    payload = _rebalance(run_po, misplaced, "--to", "policy", *LOCATED, "--location-years", "3")
    assert _trades(payload) == []
    assert payload["data"]["location"]["drag_after"] == "148.00"


def test_relocate_swaps_a_class_inside_its_band_between_accounts(
    run_po: CliRunner, misplaced: Path
) -> None:
    # $444 of drag saved over three years for $15 of long-term tax on T's BND:
    # the bonds go to the IRA and the equity to T, and neither class moves.
    payload = _rebalance(
        run_po, misplaced, "--to", "policy", *LOCATED, "--location-years", "3", "--relocate"
    )
    assert _trades(payload) == [
        ("IRA", "sell", "XYZ", "100"),
        ("T", "sell", "BND", "100"),
        ("IRA", "buy", "BND", "100"),
        ("T", "buy", "XYZ", "100"),
    ]
    data = payload["data"]
    assert data["location"]["drag_after"] == "0.00"
    assert _accounts(payload)["T"]["replayed_tax"] == "15.00"
    assert data["portfolio"]["distance_after"] == "0.00"


def test_relocation_is_declined_where_the_tax_outweighs_the_drag(
    run_po: CliRunner, misplaced: Path
) -> None:
    # A twentieth of a year saves $7.40 of drag; the move would cost $15.
    payload = _rebalance(
        run_po, misplaced, "--to", "policy", *LOCATED, "--location-years", "0.05", "--relocate"
    )
    assert _trades(payload) == []


def test_a_holding_with_no_trailing_year_is_refused(run_po: CliRunner, household: Path) -> None:
    # Nothing in the household has held BND, and no .bmk is given.
    result = _rebalance(
        run_po, household, "--to", "policy", *BONDS, "--location-years", "3", expect=4
    )
    error = result.json()["error"]
    assert "no trailing year of distributions is known for BND" in error["message"]
    assert "no account held it on every day" in error["message"]


def test_a_year_across_a_split_is_refused(
    run_pt: CliRunner, run_po: CliRunner, located: Path
) -> None:
    # A dividend per share before the split is not one after it.
    _pt(run_pt, located, "ca", "split", "XYZ", "--ratio", "2:1", "--ex-date", "2025-08-01")
    _pt(run_pt, located, "price", "set", "XYZ", "--price", "50", "--date", ON)
    result = _rebalance(
        run_po, located, "--to", "policy", *LOCATED, "--location-years", "3", expect=4
    )
    message = result.json()["error"]["message"]
    assert "XYZ: its shares changed inside the year (split" in message


def _distributions(tmp_path: Path) -> Path:
    """A .bmk holding BND's closes and its four $1 dividends over the year."""
    days = ("2024-11-29", *QUARTERS, ON)
    (tmp_path / "cal.csv").write_text(
        "exchange,date\n" + "".join(f"XNYS,{d}\n" for d in days), encoding="utf-8"
    )
    (tmp_path / "px.csv").write_text(
        "symbol,date,price\n" + "".join(f"BND,{d},100\n" for d in days), encoding="utf-8"
    )
    (tmp_path / "ca.csv").write_text(
        "symbol,action_type,ex_date,cash_amount\n"
        + "".join(f"BND,cash_dividend,{d},1.00\n" for d in QUARTERS),
        encoding="utf-8",
    )
    env = {
        "PORTABLE_SOURCE": "file",
        "PORTABLE_PRICE_FILE": str(tmp_path / "px.csv"),
        "PORTABLE_ACTION_FILE": str(tmp_path / "ca.csv"),
        "PORTABLE_CALENDAR_FILE": str(tmp_path / "cal.csv"),
    }
    path = tmp_path / "bonds.bmk"
    bmk = _module_runner("portable_bmk", tmp_path)
    bmk("init", str(path), "--name", "Bond fund", "--description", "test",
        "--base-date", "2024-11-29")  # fmt: skip
    bmk("--bmk", str(path), "security", "add", "BND", "--type", "etf")
    bmk("--bmk", str(path), "methodology", "set", "--weighting", "equal",
        "--rebalance", "never", "--effective-from", "2024-11-29")  # fmt: skip
    bmk("--bmk", str(path), "reconstitute", "BND", "--effective-date", "2024-11-29")
    bmk("--bmk", str(path), "refresh", "--through", ON, extra_env=env)
    return path


def test_a_trailing_year_may_come_from_a_bmk(
    run_pt: CliRunner, run_po: CliRunner, household: Path, tmp_path: Path
) -> None:
    # The ledger has no year of BND; the .bmk does, of the character declared.
    _pt(run_pt, household, "instrument", "dividend-character", "set", "BND",
        "--qualified-share", "0", "--effective-from", "2024-01-01",
        "--reference", "Owner: treated as non-qualified")  # fmt: skip
    payload = _rebalance(
        run_po, household, "--to", "policy", *BONDS, "--location-years", "3",
        "--distributions", str(_distributions(tmp_path)),
    )  # fmt: skip
    yields = {y["symbol"]: y for y in payload["data"]["location"]["yields"]}
    assert (yields["BND"]["source"], yields["BND"]["account"]) == ("Bond fund", None)
    assert yields["BND"]["by_kind"] == {"ordinary_dividend": "0.04"}
    assert [d["ex_date"] for d in yields["BND"]["distributions"]] == list(QUARTERS)
    # The IRA's sale is free and its bonds drag nothing: the trades are part 1's.
    assert _trades(payload) == [("IRA", "sell", "XYZ", "100"), ("IRA", "buy", "BND", "100")]


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (("--relocate",), 4, "--relocate moves holdings between accounts"),
        (("--location-years", "0"), 4, "--location-years must be more than 0"),
        (("--location-years", "3", "--relocate", "--no-sales"), 4, "--no-sales sells"),
        (("--distributions", "x.bmk"), 2, "no --location-years asks for it"),
    ],
)
def test_location_flags_that_do_not_fit_are_refused(
    run_po: CliRunner, household: Path, args: tuple[str, ...], code: int, message: str
) -> None:
    result = _rebalance(run_po, household, "--to", "policy", *BONDS, *args, expect=code)
    assert message in result.stdout
