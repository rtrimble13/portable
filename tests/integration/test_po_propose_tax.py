"""`po propose --tax-aware`: trades chosen lot by lot, tax against distance. Issue #16.

Three portfolios, each small enough to work by hand. On 2025-12-01 XYZ,
XYZ2 and QQQ are at 100 and ABC at 50. λ is 0.05: a lot is sold where its
tax is under 5 cents a dollar sold. The taxable accounts built here are taxed
at 37% short-term and 15% long-term, with no state tax or NIIT.

**The book** (target: all ABC). Each account holds 100 XYZ:

* **LT**, bought at 80 on 2024-06-03: a long-term gain of $20 a share, so
  $3.00 of tax a share, 3 cents a dollar. Sold: tax $300.00.
* **ST**, bought at 80 on 2025-06-02: short-term, $7.40 a share, 7.4 cents a
  dollar. Kept. Sold pro rata, as `po propose` without the flag sells it, it
  costs $740.00: the worked example in the docs.
* **NEAR**, bought at 20 on 2024-12-10: long-term from 2025-12-11, ten days
  away.
* **IRA**, tax-deferred, bought at 80 on 2025-06-02: untaxed, so sold.
* **HARV**, bought at 130 on 2025-06-02: a short-term loss of $30 a share,
  a tax of -$11.10 a share. Harvested: -$1,110.00.

**The wash book** (target: all XYZ2, declared substantially identical to
XYZ). **L** holds 100 XYZ bought at 130; **IRA2** has $10,000 of cash and
bought one QQQ on 2025-11-20; **P** holds 100 QQQ bought at 130. Harvesting
L's loss is worth $1,110.00 of tax, and leaves L as far from the target as
before; IRA2's purchase of XYZ2 is worth $495.00 of distance. Not both: L's
loss is harvested and nobody buys XYZ2. P's QQQ loss is washed by IRA2's
purchase twelve days earlier, so it is not sold.

**The loss book** (target: all ABC). **S** sold ABC at a loss on
2025-11-20; **C**, an IRA, has $1,000 of cash. A purchase of ABC would wash
S's loss, so none is made.

**The limits book** (issue #36, target: XYZ 97%, ABC 3%). **W**, an IRA,
holds 100 XYZ and 2 QQQ, $10,200; **F**, an IRA that holds fractions, the
same. With QQQ held out, the target is spread over the rest: $300 of ABC and
$9,700 of XYZ, so $600 off it, counting both sides, before anything trades.
Three XYZ sold for six ABC hit it; five for ten leave $400 off; ten for twenty
$1,400. Each lot is untaxed, so λ alone decides.
"""

from __future__ import annotations

import dataclasses
import hashlib
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from portable_core.domain.enums import ReliefMethod
from portable_core.errors import ReconciliationBreakError, ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.tax_aware import TaxModel, TaxSolution, solve_tax_model
from portable_core.persistence.connection import open_index, open_portfolio
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import proposal, proposal_tax
from portable_core.services.optimization_inputs import book_from_index
from tests.integration.conftest import (
    CliRunner,
    _module_runner,
    build_template,
    stack_template,
)
from tests.unit.test_json_schemas import _validator

pytestmark = pytest.mark.integration

ON = "2025-12-01"
SCHEMA = "po-propose-1.2.json"
LAMBDA = "0.05"


def _pt(run_pt: CliRunner, portfolio: Path):  # type: ignore[no-untyped-def]
    port = str(portfolio)

    def pt(*args: str) -> None:
        run_pt("--port", port, *args)

    return pt


def _account(pt: Any, name: str, kind: str = "taxable", cash: str = "0", *flags: str) -> None:
    pt("account", "add", "--name", name, "--type", kind, "--opened", "2024-01-02",
       "--relief-method", "fifo", *flags)  # fmt: skip
    if kind == "taxable":
        pt("account", "tax-rates", "set", "-a", name, "--short", "0.37", "--long", "0.15",
           "--effective-from", "2024-01-01")  # fmt: skip
    if cash != "0":
        pt("cash", "transfer", "--from", "B", "--to", name, "--amount", cash,
           "--date", "2024-01-02")  # fmt: skip


def _buy(pt: Any, account: str, symbol: str, qty: str, price: str, on: str) -> None:
    pt("buy", symbol, "--qty", qty, "--price", price, "--date", on, "-a", account)


def _build_book(run_pt: CliRunner, portfolio: Path) -> None:
    pt = _pt(run_pt, portfolio)
    for symbol in ("XYZ", "ABC"):
        pt("instrument", "add", symbol, "--type", "equity")
    for name, cash, price, bought in (
        ("LT", "8000", "80", "2024-06-03"),
        ("ST", "8000", "80", "2025-06-02"),
        ("NEAR", "2000", "20", "2024-12-10"),
        ("HARV", "13000", "130", "2025-06-02"),
    ):
        _account(pt, name, cash=cash)
        _buy(pt, name, "XYZ", "100", price, bought)
    _account(pt, "IRA", "tax_deferred", "8000")
    _buy(pt, "IRA", "XYZ", "100", "80", "2025-06-02")
    pt("price", "set", "XYZ", "--price", "100", "--date", ON)
    pt("price", "set", "ABC", "--price", "50", "--date", ON)


def _build_wash(run_pt: CliRunner, portfolio: Path) -> None:
    pt = _pt(run_pt, portfolio)
    for symbol in ("XYZ", "XYZ2", "QQQ"):
        pt("instrument", "add", symbol, "--type", "equity")
    pt("instrument", "equivalent", "XYZ", "XYZ2", "--reason", "the same index, test")
    _account(pt, "L", cash="13000")
    _buy(pt, "L", "XYZ", "100", "130", "2025-06-02")
    _account(pt, "P", cash="13000")
    _buy(pt, "P", "QQQ", "100", "130", "2025-06-02")
    _account(pt, "IRA2", "tax_deferred", "10000")
    _buy(pt, "IRA2", "QQQ", "1", "100", "2025-11-20")
    for symbol in ("XYZ", "XYZ2", "QQQ"):
        pt("price", "set", symbol, "--price", "100", "--date", ON)


def _build_loss(run_pt: CliRunner, portfolio: Path) -> None:
    pt = _pt(run_pt, portfolio)
    for symbol in ("XYZ", "ABC"):
        pt("instrument", "add", symbol, "--type", "equity")
    _account(pt, "S", cash="600")
    _buy(pt, "S", "ABC", "10", "60", "2025-06-02")
    pt("sell", "ABC", "--qty", "10", "--price", "50", "--date", "2025-11-20", "-a", "S")
    _account(pt, "C", "tax_deferred", "1000")
    pt("account", "add", "--name", "AV", "--type", "taxable", "--opened", "2024-01-02",
       "--relief-method", "avg")  # fmt: skip
    pt("cash", "transfer", "--from", "B", "--to", "AV", "--amount", "8000",
       "--date", "2024-01-02")  # fmt: skip
    _buy(pt, "AV", "XYZ", "100", "80", "2024-06-03")
    pt("price", "set", "XYZ", "--price", "100", "--date", ON)
    pt("price", "set", "ABC", "--price", "50", "--date", ON)


def _build_limits(run_pt: CliRunner, portfolio: Path) -> None:
    pt = _pt(run_pt, portfolio)
    for symbol in ("XYZ", "ABC", "QQQ"):
        pt("instrument", "add", symbol, "--type", "equity")
    _account(pt, "W", "tax_deferred", "10200")
    _account(pt, "F", "tax_deferred", "10200", "--allows-fractional")
    for name in ("W", "F"):
        _buy(pt, name, "XYZ", "100", "100", "2025-06-02")
        _buy(pt, name, "QQQ", "2", "100", "2025-06-02")
    for symbol, price in (("XYZ", "100"), ("ABC", "50"), ("QQQ", "100")):
        pt("price", "set", symbol, "--price", price, "--date", ON)


@pytest.fixture(scope="module")
def limits_template(tmp_path_factory: pytest.TempPathFactory, portfolio_template: Path) -> Path:
    return build_template(tmp_path_factory, _build_limits, start_from=portfolio_template)


@pytest.fixture
def limited(limits_template: Path, portfolio: Path) -> Path:
    return stack_template(limits_template, portfolio)


@pytest.fixture
def tilt(tmp_path: Path) -> Path:
    return _model(tmp_path, "Tilt", XYZ="0.97", ABC="0.03")


@pytest.fixture(scope="module")
def book_template(tmp_path_factory: pytest.TempPathFactory, portfolio_template: Path) -> Path:
    return build_template(tmp_path_factory, _build_book, start_from=portfolio_template)


@pytest.fixture(scope="module")
def wash_template(tmp_path_factory: pytest.TempPathFactory, portfolio_template: Path) -> Path:
    return build_template(tmp_path_factory, _build_wash, start_from=portfolio_template)


@pytest.fixture(scope="module")
def loss_template(tmp_path_factory: pytest.TempPathFactory, portfolio_template: Path) -> Path:
    return build_template(tmp_path_factory, _build_loss, start_from=portfolio_template)


@pytest.fixture
def book(book_template: Path, portfolio: Path) -> Path:
    return stack_template(book_template, portfolio)


@pytest.fixture
def wash(wash_template: Path, portfolio: Path) -> Path:
    return stack_template(wash_template, portfolio)


@pytest.fixture
def loss(loss_template: Path, portfolio: Path) -> Path:
    return stack_template(loss_template, portfolio)


def _model(tmp_path: Path, name: str, **weights: str) -> Path:
    path = tmp_path / f"{name}.bmk"
    bmk = _module_runner("portable_bmk", tmp_path)
    bmk("init", str(path), "--name", name, "--description", "test",
        "--base-date", "2025-01-02")  # fmt: skip
    for symbol in weights:
        bmk("--bmk", str(path), "security", "add", symbol, "--type", "equity")
    bmk("--bmk", str(path), "methodology", "set", "--weighting", "custom",
        "--rebalance", "never", "--effective-from", "2025-01-02")  # fmt: skip
    bmk("--bmk", str(path), "reconstitute", *(f"{s}={w}" for s, w in weights.items()),
        "--effective-date", "2025-01-02")  # fmt: skip
    return path


@pytest.fixture
def all_abc(tmp_path: Path) -> Path:
    return _model(tmp_path, "AllABC", ABC="1")


@pytest.fixture
def all_xyz2(tmp_path: Path) -> Path:
    return _model(tmp_path, "AllXYZ2", XYZ2="1")


def _propose(run_po: CliRunner, port: Path, model: Path, *args: str, expect: int = 0) -> Any:
    result = run_po(
        "--port", str(port), "--as-of", ON, "propose", "--target", str(model), *args,
        expect=expect,
    )  # fmt: skip
    if expect:
        return result
    payload = result.json()
    assert payload["$schema"] == SCHEMA
    errors = sorted(_validator(SCHEMA).iter_errors(payload), key=str)
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors[:5]]
    return payload


def _tax_aware(run_po: CliRunner, port: Path, model: Path, *args: str) -> Any:
    return _propose(run_po, port, model, "--tax-aware", "--tax-per-dollar-moved", LAMBDA, *args)


def _accounts(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {a["account"]: a for a in payload["data"]["accounts"]}


def _trades(account: dict[str, Any]) -> dict[tuple[str, str], str]:
    return {(t["side"], t["symbol"]): t["quantity"] for t in account["trades"]}


def _service(port: Path, model: Path, request: proposal.Request) -> proposal.Proposal:
    index = open_index(model, read_only=True)
    con = open_portfolio(port)
    try:
        target = book_from_index(IndexRepositories(index), date.fromisoformat(ON))
        return proposal.propose(
            Repositories(con),
            target,
            request,
            as_of=date.fromisoformat(ON),
            staleness_tolerance_days=5,
        )
    finally:
        con.close()
        index.close()


TAX_AWARE = proposal.TaxAware(tax_per_dollar_moved=D(LAMBDA))
BOOK = ("--account", "LT", "--account", "ST", "--account", "NEAR", "--account", "IRA",
        "--account", "HARV")  # fmt: skip


# ── issue #16's acceptance ───────────────────────────────────────────────────


def test_short_term_gain_is_penalised_more_than_long_term(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    # The same 100 XYZ with the same $20 gain a share: long-term, 3 cents of
    # tax a dollar, under λ; short-term, 7.4 cents, over it.
    accounts = _accounts(_tax_aware(run_po, book, all_abc, *BOOK))
    assert _trades(accounts["LT"]) == {("sell", "XYZ"): "100", ("buy", "ABC"): "200"}
    assert _trades(accounts["ST"]) == {}
    assert accounts["LT"]["replayed_tax"] == "300.00"
    assert accounts["ST"]["replayed_tax"] == "0"


def test_a_harvested_loss_is_a_negative_tax(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    accounts = _accounts(_tax_aware(run_po, book, all_abc, *BOOK))
    harv = accounts["HARV"]
    assert _trades(harv) == {("sell", "XYZ"): "100", ("buy", "ABC"): "200"}
    # $30 a share short-term, at 37%: 3,000.00 x 0.37.
    (sold,) = harv["realized"]
    assert (sold["gain"], sold["holding_period"]) == ("-3000.00", "short")
    assert sold["estimated_tax"] == "-1110.00"
    assert harv["replayed_tax"] == harv["estimated_tax"] == harv["model_tax"] == "-1110.00"


def test_sheltered_account_sales_are_untaxed(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    # The IRA's XYZ carries the short-term gain ST keeps: sheltered, it goes.
    accounts = _accounts(_tax_aware(run_po, book, all_abc, *BOOK))
    ira = accounts["IRA"]
    assert _trades(ira) == {("sell", "XYZ"): "100", ("buy", "ABC"): "200"}
    assert ira["replayed_tax"] is None and ira["estimated_tax"] is None
    assert ira["model_tax"] == "0.00"
    assert [r["is_taxable"] for r in ira["realized"]] == [False]


def test_a_loss_sale_excludes_a_substantially_identical_purchase_in_any_account(
    run_po: CliRunner, wash: Path, all_xyz2: Path
) -> None:
    payload = _tax_aware(run_po, wash, all_xyz2, "--account", "L", "--account", "IRA2")
    accounts = _accounts(payload)
    # Harvesting L's XYZ is worth $1,110.00; IRA2's XYZ2, $495.00 of distance.
    assert _trades(accounts["L"]) == {("sell", "XYZ"): "100"}
    bought = [t for a in accounts.values() for t in a["trades"] if t["side"] == "buy"]
    assert not [t for t in bought if t["symbol"] in ("XYZ", "XYZ2")], bought
    model = payload["data"]["tax_model"]
    assert model["harvested"] == ["XYZ"]
    assert payload["data"]["wash_sales"] == []
    assert accounts["L"]["replayed_tax"] == "-1110.00"


def test_a_purchase_in_the_last_30_days_excludes_a_loss_sale(
    run_po: CliRunner, wash: Path, all_xyz2: Path
) -> None:
    payload = _tax_aware(run_po, wash, all_xyz2, "--account", "P", "--account", "IRA2")
    accounts = _accounts(payload)
    # IRA2 bought a QQQ on 2025-11-20: P's QQQ loss would be washed.
    assert ("sell", "QQQ") not in _trades(accounts["P"])
    (excluded,) = payload["data"]["tax_model"]["excluded_lots"]
    assert (excluded["reason"], excluded["account"], excluded["symbol"]) == (
        "washed_by_ledger",
        "P",
        "QQQ",
    )
    assert "2025-11-20" in excluded["detail"]


def test_tax_equals_pt_lot_candidates_for_the_same_dispositions(
    run_po: CliRunner, run_pt: CliRunner, book: Path, all_abc: Path
) -> None:
    # The hand-worked figures above, and `pt lot candidates`, which sells each
    # lot alone in full: LT's and HARV's single lots are sold in full here.
    accounts = _accounts(_tax_aware(run_po, book, all_abc, *BOOK))
    for name in ("LT", "HARV"):
        rows = run_pt(
            "--port", str(book), "--as-of", ON, "--format", "json", "lot", "candidates",
            "-a", name,
        ).json()["data"]["rows"]  # fmt: skip
        (row,) = rows
        (sold,) = accounts[name]["realized"]
        assert row["estimated_tax"] == sold["estimated_tax"]
        assert row["gain"] == sold["gain"]


# ── the window and the exclusions ────────────────────────────────────────────


def test_a_gain_lot_near_long_term_is_kept(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    # NEAR's $80 gain a share is 29.6 cents a dollar short-term: under a λ of
    # 0.5, so it would be sold, but it turns long-term in ten days.
    args = ("--account", "NEAR", "--tax-aware", "--tax-per-dollar-moved", "0.5")
    payload = _propose(run_po, book, all_abc, *args)
    assert _trades(_accounts(payload)["NEAR"]) == {}
    (excluded,) = payload["data"]["tax_model"]["excluded_lots"]
    assert excluded["reason"] == "near_long_term"
    assert "2025-12-11" in excluded["detail"]
    opened = _propose(run_po, book, all_abc, *args, "--long-term-window", "0")
    assert _trades(_accounts(opened)["NEAR"]) == {("sell", "XYZ"): "100", ("buy", "ABC"): "200"}
    assert _accounts(opened)["NEAR"]["replayed_tax"] == "2960.00"


def test_a_purchase_that_would_wash_a_ledger_loss_is_not_made(
    run_po: CliRunner, loss: Path, all_abc: Path
) -> None:
    payload = _tax_aware(run_po, loss, all_abc, "--account", "S", "--account", "C")
    assert all(a["trades"] == [] for a in payload["data"]["accounts"])
    (excluded,) = payload["data"]["tax_model"]["excluded_buys"]
    assert (excluded["reason"], excluded["symbol"]) == ("would_wash_ledger_loss", "ABC")
    assert "2025-11-20" in excluded["detail"]


# ── the worked example, and what the output carries ──────────────────────────


def test_the_tax_aware_solve_declines_what_pro_rata_accepts(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    # docs/output-formats.md's worked example: ST's short-term gain.
    naive = _accounts(_propose(run_po, book, all_abc, "--account", "ST"))["ST"]
    assert _trades(naive) == {("sell", "XYZ"): "100", ("buy", "ABC"): "200"}
    assert naive["replayed_tax"] == "740.00"
    assert (naive["distance_before"], naive["distance_after"]) == ("10000.00", "0.00")
    aware = _accounts(_tax_aware(run_po, book, all_abc, "--account", "ST"))["ST"]
    assert _trades(aware) == {}
    assert (aware["distance_before"], aware["distance_after"]) == ("10000.00", "10000.00")


def test_a_tax_aware_proposal_designates_every_lot(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    payload = _tax_aware(run_po, book, all_abc, *BOOK)
    data = payload["data"]
    assert data["lot_choice"] == "solve"
    assert data["parameters"]["tax_aware"] == {
        "tax_per_dollar_moved": LAMBDA,
        "long_term_window_days": 30,
        "cost_bps": "0",
    }
    sells = [t for a in data["accounts"] for t in a["trades"] if t["side"] == "sell"]
    assert sells and all(r["relief_method"] == "spec" and r["lots"] for r in sells)
    assert data["tax_model"]["solver"] == "HIGHS"
    assert data["tax_model"]["status"] == "optimal"
    assert data["check"]["tax"].startswith("the replay's equals")


def test_po_never_writes_the_ledger_when_tax_aware(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    before = hashlib.sha256(book.read_bytes()).hexdigest()
    _tax_aware(run_po, book, all_abc, *BOOK)
    assert hashlib.sha256(book.read_bytes()).hexdigest() == before


def test_the_table_lists_what_the_solve_did(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    out = run_po(
        "--port", str(book), "--as-of", ON, "--format", "table", "propose",
        "--target", str(all_abc), "--tax-aware", "--tax-per-dollar-moved", "0.5",
        "--account", "NEAR", "--account", "LT",
    ).stdout  # fmt: skip
    assert "Tax-aware" in out
    assert "Not sold: NEAR XYZ" in out
    assert "Off target" in out


# ── issue #36: minimum trade, minimum position, most holdings ────────────────


def _limited(run_po: CliRunner, port: Path, model: Path, account: str, *args: str) -> Any:
    payload = _tax_aware(run_po, port, model, "--account", account, "--hold", "QQQ", *args)
    return payload, _accounts(payload)[account]


def test_whole_shares_and_minimum_trade_size_hold(
    run_po: CliRunner, limited: Path, tilt: Path
) -> None:
    # $250 at least: three XYZ for six ABC, $300 each way, whole shares.
    payload, w = _limited(run_po, limited, tilt, "W", "--min-trade", "250")
    assert _trades(w) == {("sell", "XYZ"): "3", ("buy", "ABC"): "6"}
    assert all(D(t["gross_amount"]) >= 250 for t in w["trades"])
    assert w["distance_after"] == "0.00"
    limits = payload["data"]["limits"]
    assert limits["min_trade"] == "250"
    assert limits["holdings"] == [{"account": "W", "before": 2, "after": 3}]
    # $500 at least: five XYZ for ten ABC, $400 off target against $600.
    _, w = _limited(run_po, limited, tilt, "W", "--min-trade", "500")
    assert _trades(w) == {("sell", "XYZ"): "5", ("buy", "ABC"): "10"}
    assert all(D(t["gross_amount"]) >= 500 for t in w["trades"])
    # $1,000 at least: ten for twenty leave $1,400 off it. Nothing moves.
    _, w = _limited(run_po, limited, tilt, "W", "--min-trade", "1000")
    assert _trades(w) == {}


def test_a_fractional_account_keeps_its_minimum_after_rounding(
    run_po: CliRunner, limited: Path, tilt: Path
) -> None:
    _, f = _limited(run_po, limited, tilt, "F", "--min-trade", "250")
    assert f["trades"]
    assert all(D(t["gross_amount"]) >= 250 for t in f["trades"])


def test_a_holding_bought_ends_at_the_minimum_position_or_nothing(
    run_po: CliRunner, limited: Path, tilt: Path
) -> None:
    # $1,000 of ABC at least leaves $1,400 off target: none is bought. QQQ,
    # $200 and held out, is under the minimum and left alone, and listed.
    payload, w = _limited(run_po, limited, tilt, "W", "--min-position", "1000")
    assert _trades(w) == {}
    assert payload["data"]["limits"]["untouched_below_min_position"] == [
        {"account": "W", "symbol": "QQQ", "value": "200.00"}
    ]


def test_an_account_ends_holding_no_more_than_the_most_allowed(
    run_po: CliRunner, limited: Path, tilt: Path
) -> None:
    # QQQ, held out, and XYZ: ABC would be a third.
    payload, w = _limited(run_po, limited, tilt, "W", "--max-holdings", "2")
    assert ("buy", "ABC") not in _trades(w)
    assert payload["data"]["limits"]["holdings"] == [{"account": "W", "before": 2, "after": 2}]


def test_holdings_held_out_beyond_the_most_allowed_are_refused(
    run_po: CliRunner, limited: Path, all_abc: Path
) -> None:
    # QQQ and XYZ held out: two, where one is allowed.
    result = _propose(
        run_po, limited, all_abc, "--tax-aware", "--tax-per-dollar-moved", LAMBDA,
        "--account", "W", "--hold", "QQQ", "--hold", "XYZ", "--max-holdings", "1",
        expect=4,
    )  # fmt: skip
    assert "more than --max-holdings 1" in result.stdout


def test_a_trade_under_the_minimum_is_a_disagreement_on_the_replay(
    limited: Path, tilt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A solve that ignored --min-trade sells three XYZ, $300, under $400: the
    # replay's Decimal check refuses it.
    real = solve_tax_model

    def careless(model: TaxModel) -> TaxSolution:
        return real(dataclasses.replace(model, min_trade=None))

    monkeypatch.setattr(proposal_tax, "solve_tax_model", careless)
    request = proposal.Request(
        accounts=("W",),
        hold=frozenset({"QQQ"}),
        tax_aware=proposal.TaxAware(tax_per_dollar_moved=D(LAMBDA), min_trade=D(400)),
    )
    with pytest.raises(ReconciliationBreakError, match="XYZ traded, at least --min-trade"):
        _service(limited, tilt, request)


def test_the_table_lists_the_limits(run_po: CliRunner, limited: Path, tilt: Path) -> None:
    out = run_po(
        "--port", str(limited), "--as-of", ON, "--format", "table", "propose",
        "--target", str(tilt), "--tax-aware", "--tax-per-dollar-moved", LAMBDA,
        "--account", "W", "--hold", "QQQ", "--min-position", "1000",
    ).stdout  # fmt: skip
    assert "Integer limits" in out
    assert "Left as it is: W QQQ" in out
    assert "Holdings by account" in out


def test_limits_without_tax_aware_are_refused(
    run_po: CliRunner, limited: Path, tilt: Path
) -> None:
    result = _propose(run_po, limited, tilt, "--min-trade", "250", expect=2)
    assert "--min-trade" in result.stdout


@pytest.mark.parametrize(
    ("limits", "message"),
    [
        ({"min_trade": D(0)}, "--min-trade must be more than 0"),
        ({"min_position": D(-1)}, "--min-position must be more than 0"),
        ({"max_holdings": 0}, "--max-holdings must be at least 1"),
    ],
)
def test_a_limit_out_of_range_is_refused(limits: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        proposal.TaxAware(tax_per_dollar_moved=D(LAMBDA), **limits)


# ── refusals ─────────────────────────────────────────────────────────────────


def test_tax_aware_needs_its_price_of_distance(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    result = _propose(run_po, book, all_abc, "--tax-aware", "--account", "LT", expect=2)
    assert "--tax-per-dollar-moved" in result.stdout


def test_tax_flags_without_tax_aware_are_refused(
    run_po: CliRunner, book: Path, all_abc: Path
) -> None:
    result = _propose(run_po, book, all_abc, "--tax-per-dollar-moved", "0.05", expect=2)
    assert "--tax-aware" in result.stdout


def test_relief_and_tax_aware_are_refused_together(book: Path, all_abc: Path) -> None:
    with pytest.raises(ValidationError, match="--tax-aware chooses"):
        proposal.Request(relief=ReliefMethod.FIFO, tax_aware=TAX_AWARE)


def test_a_price_of_distance_must_be_positive() -> None:
    with pytest.raises(ValidationError, match="more than 0"):
        proposal.TaxAware(tax_per_dollar_moved=D(0))


def test_an_average_cost_account_is_refused(loss: Path, all_abc: Path) -> None:
    with pytest.raises(ValidationError, match="average cost") as found:
        _service(loss, all_abc, proposal.Request(accounts=("AV",), tax_aware=TAX_AWARE))
    assert found.value.code == E_OPT_INPUT
