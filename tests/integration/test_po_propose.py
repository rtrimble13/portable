"""`po propose`: trades from a target, replayed in `Decimal`. Issue #15, ADR 0061 §5-§6.

The portfolio is built here, small enough to work by hand. On 2025-12-01
XYZ is at 80 and ABC at 50:

* **B**, taxable, FIFO, whole shares: XYZ 100 bought at 100 on 2025-11-03
  and 50 at 90 on 2025-11-10, both at a loss, and 425,500.00 in cash. Worth
  437,500.00.
* **IRA**, tax-deferred, FIFO, whole shares: 50,000.00 in cash.
* **F**, tax-exempt, FIFO, fractional shares: 10,000.00 in cash.

The target, a custom `.bmk`, is XYZ 1% and ABC 99%. So B sells XYZ at a loss
and the IRA and F buy it back the same day: a wash sale the replay finds and
the proposal reports.
"""

from __future__ import annotations

import hashlib
import shutil
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from portable_core.decimals import money_context
from portable_core.domain.enums import ReliefMethod, TransactionType
from portable_core.errors import ReconciliationBreakError, ValidationError
from portable_core.errors.kinds import E_OPT_INPUT, E_PROPOSAL_DISAGREES
from portable_core.persistence.connection import open_index, open_portfolio
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import proposal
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
SCHEMA = "po-propose-1.1.json"


def _build_port(run_pt: CliRunner, portfolio: Path) -> None:
    port = str(portfolio)

    def pt(*args: str) -> None:
        run_pt("--port", port, *args)

    for symbol in ("XYZ", "ABC"):
        pt("instrument", "add", symbol, "--type", "equity")
    pt("account", "add", "--name", "IRA", "--type", "tax_deferred",
       "--opened", "2024-01-02", "--relief-method", "fifo")  # fmt: skip
    pt("account", "add", "--name", "F", "--type", "tax_exempt",
       "--opened", "2024-01-02", "--relief-method", "fifo", "--allows-fractional")  # fmt: skip
    pt("cash", "transfer", "--from", "B", "--to", "IRA", "--amount", "50000",
       "--date", "2024-01-02")  # fmt: skip
    pt("cash", "transfer", "--from", "B", "--to", "F", "--amount", "10000",
       "--date", "2024-01-02")  # fmt: skip
    pt("buy", "XYZ", "--qty", "100", "--price", "100", "--date", "2025-11-03", "-a", "B")
    pt("buy", "XYZ", "--qty", "50", "--price", "90", "--date", "2025-11-10", "-a", "B")
    pt("price", "set", "XYZ", "--price", "80", "--date", ON)
    pt("price", "set", "ABC", "--price", "50", "--date", ON)


@pytest.fixture(scope="module")
def port_template(tmp_path_factory: pytest.TempPathFactory, portfolio_template: Path) -> Path:
    return build_template(tmp_path_factory, _build_port, start_from=portfolio_template)


@pytest.fixture
def port(port_template: Path, portfolio: Path) -> Path:
    return stack_template(port_template, portfolio)


@pytest.fixture
def model(tmp_path: Path) -> Path:
    """The target: XYZ 1%, ABC 99%, from 2025-01-02."""
    path = tmp_path / "model.bmk"
    bmk = _module_runner("portable_bmk", tmp_path)
    bmk("init", str(path), "--name", "Model", "--description", "test",
        "--base-date", "2025-01-02")  # fmt: skip
    for symbol in ("XYZ", "ABC"):
        bmk("--bmk", str(path), "security", "add", symbol, "--type", "equity")
    bmk("--bmk", str(path), "methodology", "set", "--weighting", "custom",
        "--rebalance", "never", "--effective-from", "2025-01-02")  # fmt: skip
    bmk("--bmk", str(path), "reconstitute", "XYZ=0.01", "ABC=0.99",
        "--effective-date", "2025-01-02")  # fmt: skip
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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


def _accounts(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {a["account"]: a for a in payload["data"]["accounts"]}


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


# ── issue #15's acceptance ───────────────────────────────────────────────────


def test_po_never_writes_the_ledger(
    run_po: CliRunner, run_pt: CliRunner, port: Path, model: Path
) -> None:
    """The `.port` is byte-identical after any `po` command, proposed or refused."""
    before = _digest(port)
    ledger = run_pt("--port", str(port), "trade", "list").data["rows"]
    _propose(run_po, port, model)
    assert _digest(port) == before
    # Refused before the replay, and refused by it (no rate schedule for a
    # taxable account's sale): the rollback holds on the way out too.
    _propose(run_po, port, model, "--hold", "XYZ", expect=4)
    _propose(run_po, port, model, "--account", "Nobody", expect=4)
    assert _digest(port) == before
    assert run_pt("--port", str(port), "trade", "list").data["rows"] == ledger
    run_pt("--port", str(port), "validate")


def test_proposal_figures_come_from_the_replay_not_the_solver(
    run_po: CliRunner, run_pt: CliRunner, port: Path, model: Path, tmp_path: Path
) -> None:
    """Enter the proposal's trades through `pt` for real: the ledger agrees with it."""
    payload = _propose(run_po, port, model)
    entered = tmp_path / "entered.port"
    shutil.copyfile(port, entered)
    for t in payload["data"]["rows"]:
        lots = ("--lots", t["lots"]) if t["lots"] else ()
        run_pt("--port", str(entered), t["side"], t["symbol"], "--qty", t["quantity"],
               "--price", t["price"], "--date", ON, "-a", t["account"], *lots)  # fmt: skip
    con = open_portfolio(entered, read_only=True)
    try:
        repos = Repositories(con)
        for account in repos.accounts.all():
            reported = _accounts(payload)[account.name]
            cash, margin = repos.valuations.cash(account.account_id)
            assert D(reported["cash_after"]) == cash - margin
            gains = {
                g.disposition_id: g
                for g in repos.lots.realized_gains(account_id=account.account_id)
            }
            recorded = [
                {
                    "lot_key": repos.lots.get(d.lot_id).lot_key,  # type: ignore[union-attr]
                    "quantity": d.quantity,
                    "gain": d.realized_gain,
                    "wash_sale_disallowed": d.wash_sale_deferred,
                    "estimated_tax": gains[d.disposition_id].estimated_tax,
                }
                for d in repos.lots.dispositions(account_id=account.account_id)
            ]
            assert recorded == [
                {
                    "lot_key": r["lot_key"],
                    "quantity": D(r["quantity"]),
                    "gain": D(r["gain"]),
                    "wash_sale_disallowed": None
                    if r["wash_sale_disallowed"] is None
                    else D(r["wash_sale_disallowed"]),
                    "estimated_tax": None
                    if r["estimated_tax"] is None
                    else D(r["estimated_tax"]),
                }
                for r in reported["realized"]
            ]
    finally:
        con.close()
    held = run_pt("--port", str(entered), "--as-of", ON, "holdings").data["rows"]
    with money_context():
        for name, reported in _accounts(payload).items():
            values = {r["symbol"]: D(r["market_value"]) for r in held if r["account"] == name}
            total = sum(values.values(), D(0))
            for w in reported["weights"]:
                asset = "CASH" if w["asset"] == "cash" else w["asset"]
                assert D(w["replayed"]) == values.get(asset, D(0)) / total, (name, asset)


def test_a_proposal_the_replay_disagrees_with_is_refused(
    port: Path, model: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cent of difference between the estimate and the replay, and nothing is shown."""
    before = _digest(port)
    honest = proposal.estimate

    def a_cent_off(plan: Any) -> proposal.Estimate:
        found = honest(plan)
        return proposal.Estimate(found.cash_after + D("0.01"), found.weights)

    monkeypatch.setattr(proposal, "estimate", a_cent_off)
    with pytest.raises(ReconciliationBreakError) as refused:
        _service(port, model, proposal.Request())
    assert refused.value.code == E_PROPOSAL_DISAGREES
    assert refused.value.exit_code == 6
    rows = refused.value.context["disagreements"]
    assert {r["figure"] for r in rows} == {"cash"}
    assert {r["difference"] for r in rows} == {"-0.01"}
    assert _digest(port) == before


def test_a_weight_beyond_the_tolerance_is_refused_and_within_it_is_not(
    port: Path, model: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    honest = proposal.estimate

    def nudged(plan: Any) -> proposal.Estimate:
        found = honest(plan)
        weights = dict(found.weights)
        weights["ABC"] += D("0.0002")
        return proposal.Estimate(found.cash_after, weights)

    monkeypatch.setattr(proposal, "estimate", nudged)
    with pytest.raises(ReconciliationBreakError) as refused:
        _service(port, model, proposal.Request())
    assert {r["figure"] for r in refused.value.context["disagreements"]} == {"weight of ABC"}
    found = _service(port, model, proposal.Request(tolerance=D("0.0003")))
    assert found.largest_difference == D("0.0002")


def test_proposal_respects_account_cash(
    run_po: CliRunner, run_pt: CliRunner, port: Path, model: Path
) -> None:
    """Cash is each account's own, and buys never pass it, even on a margin loan."""
    pt = ("--port", str(port))
    run_pt(*pt, "account", "add", "--name", "M", "--type", "taxable",
           "--opened", "2024-01-02", "--relief-method", "fifo")  # fmt: skip
    run_pt(*pt, "cash", "transfer", "--from", "B", "--to", "M", "--amount", "1000",
           "--date", "2024-01-02")  # fmt: skip
    run_pt(*pt, "account", "tax-rates", "set", "-a", "M", "--short", "0.37", "--long", "0.20",
           "--effective-from", "2024-01-01")  # fmt: skip
    # 2,000.00 bought with 1,000.00: M is on a margin loan of 1,000.00.
    run_pt(
        *pt, "buy", "XYZ", "--qty", "20", "--price", "100", "--date", "2025-11-03", "-a", "M"
    )
    accounts = _accounts(_propose(run_po, port, model))
    for name, a in accounts.items():
        sold = sum((D(t["gross_amount"]) for t in a["trades"] if t["side"] == "sell"), D(0))
        bought = sum((D(t["gross_amount"]) for t in a["trades"] if t["side"] == "buy"), D(0))
        assert D(a["cash_after"]) == D(a["cash_before"]) + sold - bought, name
        assert bought <= D(a["cash_before"]) + sold, name
    # M is worth 600.00 on a loan of 1,000.00. XYZ's 1% is 6.00, under a
    # share at 80, so all 20 are sold for 1,600.00, leaving 600.00: ABC's 99%
    # is 11.88 shares at 50.00, and 11 are bought for 550.00.
    m = accounts["M"]
    assert D(m["cash_before"]) == D("-1000.00")
    assert [(t["side"], t["symbol"], t["quantity"]) for t in m["trades"]] == [
        ("sell", "XYZ", "20"),
        ("buy", "ABC", "11"),
    ]
    assert D(m["cash_after"]) == D("50.00")
    assert accounts["B"]["buys_capped_to_cash"] is False


def test_fractional_target_is_rounded_and_reported(
    run_po: CliRunner, port: Path, model: Path
) -> None:
    accounts = _accounts(_propose(run_po, port, model))
    # B: 437,500.00. XYZ's 1% is 54.6875 shares; 96 of 150 are sold, leaving 54.
    # ABC's 99% is 8,662.5 shares; 8,662 are bought.
    b = accounts["B"]
    assert [(t["side"], t["symbol"], t["quantity"]) for t in b["trades"]] == [
        ("sell", "XYZ", "96"),
        ("buy", "ABC", "8662"),
    ]
    weights = {w["asset"]: w for w in b["weights"]}
    total = D("437500.00")
    with money_context():
        assert D(weights["XYZ"]["replayed"]) == D("4320.00") / total
        by_hand = {
            "XYZ": (D("4320.00") - D("4375")) / total,
            "ABC": (D("433100.00") - D("433125")) / total,
            "cash": D("80.00") / total,
        }
        for asset, residual in by_hand.items():
            w = weights[asset]
            assert D(w["residual"]) == D(w["replayed"]) - D(w["target"])
            assert abs(D(w["residual"]) - residual) < D("1E-30"), asset
        residuals = sum((D(w["residual"]) for w in b["weights"]), D(0))
    assert abs(residuals) < D("1E-30")
    # F holds fractions: XYZ's 1% of 10,000.00 is 1.25 shares, exactly.
    f = accounts["F"]
    assert [(t["side"], t["symbol"], t["quantity"]) for t in f["trades"]] == [
        ("buy", "ABC", "198"),
        ("buy", "XYZ", "1.25"),
    ]
    assert D(f["cash_after"]) == D("0.00")
    assert all(D(w["residual"]) == 0 for w in f["weights"])


def test_sells_designate_lots_by_lineage(
    run_po: CliRunner, run_pt: CliRunner, port: Path, model: Path
) -> None:
    """FIFO takes the first lot, LIFO the last; each named by its key, as `pt sell --lots`."""
    lots = run_pt("--port", str(port), "--as-of", ON, "lot", "list", "XYZ").data["rows"]
    first, second = (r["lot_key"] for r in lots if r["account"] == "B")
    fifo = _accounts(_propose(run_po, port, model))["B"]
    sale = next(t for t in fifo["trades"] if t["side"] == "sell")
    assert sale["relief_method"] == "fifo"
    assert sale["lots"] == f"@{first}:96"
    assert [r["lot_key"] for r in fifo["realized"]] == [first]
    lifo = _accounts(_propose(run_po, port, model, "--relief", "lifo"))["B"]
    sale = next(t for t in lifo["trades"] if t["side"] == "sell")
    assert sale["relief_method"] == "lifo"
    assert sale["lots"] == f"@{second}:50;@{first}:46"
    assert lifo["relief_method"] == "lifo"


def test_an_account_relieving_by_specific_identification_is_refused_a_sale_unless_named(
    run_po: CliRunner, run_pt: CliRunner, port: Path, model: Path
) -> None:
    pt = ("--port", str(port))
    run_pt(*pt, "account", "add", "--name", "S", "--type", "taxable",
           "--opened", "2024-01-02", "--relief-method", "spec")  # fmt: skip
    run_pt(*pt, "cash", "transfer", "--from", "B", "--to", "S", "--amount", "1000",
           "--date", "2024-01-02")  # fmt: skip
    run_pt(*pt, "account", "tax-rates", "set", "-a", "S", "--short", "0.37", "--long", "0.20",
           "--effective-from", "2024-01-01")  # fmt: skip
    run_pt(*pt, "buy", "XYZ", "--qty", "10", "--price", "100",
           "--date", "2025-11-03", "-a", "S")  # fmt: skip
    refused = _propose(run_po, port, model, "--account", "S", expect=4).json()
    assert refused["error"]["code"] == E_OPT_INPUT
    assert "specific identification" in refused["error"]["message"]
    found = _accounts(_propose(run_po, port, model, "--account", "S", "--relief", "hifo"))
    assert found["S"]["relief_method"] == "hifo"


def test_a_wash_sale_the_proposal_makes_is_reported(
    run_po: CliRunner, port: Path, model: Path
) -> None:
    """B sells XYZ at a loss; the IRA and F buy it back the same day."""
    data = _propose(run_po, port, model)["data"]
    accounts = _accounts({"data": data})
    assert {(w["account"], w["symbol"]) for w in data["wash_sales"]} >= {("IRA", "XYZ")}
    (sold,) = accounts["B"]["realized"]
    assert D(sold["gain"]) == D("-1920.00")
    # 96 shares of the first lot are sold at a loss of 20.00 each. Replacing
    # them: the 50 B bought on 2025-11-10, 21 days before and still held, the
    # IRA's 6 and F's 1.25 the same day. 57.25 x 20.00 = 1,145.00 is
    # disallowed: deferred into B's lot, lost in the two sheltered accounts.
    assert D(sold["wash_sale_disallowed"]) == D("1145.00")
    assert data["wash_sales_not_detected"]
    assert data["tax_disclaimer"]


def test_a_holding_a_proposal_cannot_trade_is_refused_unless_held(
    run_po: CliRunner, port: Path, model: Path, tmp_path: Path
) -> None:
    """The sample's taxable account holds a bond: refused, then kept as it is with --hold."""
    sample = tmp_path / "sample.port"
    shutil.copyfile(Path(__file__).parents[2] / "examples" / "sample.port", sample)
    target = tmp_path / "sample_target.bmk"
    bmk = _module_runner("portable_bmk", tmp_path)
    bmk("init", str(target), "--name", "Sample target", "--description", "test",
        "--base-date", "2025-01-02")  # fmt: skip
    for symbol in ("AAPL", "VTI"):
        bmk("--bmk", str(target), "security", "add", symbol, "--type", "equity")
    bmk("--bmk", str(target), "methodology", "set", "--weighting", "custom",
        "--rebalance", "never", "--effective-from", "2025-01-02")  # fmt: skip
    bmk("--bmk", str(target), "reconstitute", "AAPL=0.4", "VTI=0.6",
        "--effective-date", "2025-01-02")  # fmt: skip
    as_of = ("--port", str(sample), "--as-of", "2025-12-31", "propose", "--target", str(target))
    refused = run_po(*as_of, expect=4).json()["error"]
    assert "T-4.25-2030" in refused["message"]
    assert "--hold" in refused["remedy"]
    payload = run_po(*as_of, "--hold", "T-4.25-2030").json()
    taxable = _accounts(payload)["Taxable Brokerage"]
    assert taxable["held"] == ["T-4.25-2030"]
    # The bond and its accrued interest stay as they are, at their weight.
    assert D(taxable["held_value"]) == D("49840.03")
    assert all(t["symbol"] != "T-4.25-2030" for t in taxable["trades"])


def test_ledger_rows_after_the_date_refuse_a_proposal(
    run_po: CliRunner, run_pt: CliRunner, port: Path, model: Path
) -> None:
    run_pt("--port", str(port), "cash", "deposit", "-a", "B", "--amount", "1",
           "--date", "2025-12-02")  # fmt: skip
    refused = _propose(run_po, port, model, expect=4).json()["error"]
    assert "after 2025-12-01" in refused["message"]


def test_the_table_shows_the_trades_the_check_and_what_is_not_modelled(
    run_po: CliRunner, port: Path, model: Path
) -> None:
    out = run_po("--port", str(port), "--as-of", ON, "propose", "--target", str(model),
                 fmt="table").stdout  # fmt: skip
    assert "Trades: Test to Model, 2025-12-01" in out
    assert "po never writes the ledger" in out
    assert "cash agrees with the proposal's own estimate to the cent" in out
    assert "No commission or fee is modelled" in out
    assert "Wash sales not detected" in out
    assert "Wash sale, IRA XYZ" in out


# ── refusals and average cost, in process ───────────────────────────────────


def _target(tmp_path: Path, *members: str) -> Path:
    path = tmp_path / "other.bmk"
    bmk = _module_runner("portable_bmk", tmp_path)
    bmk("init", str(path), "--name", "Other", "--description", "test",
        "--base-date", "2025-01-02")  # fmt: skip
    for member in members:
        bmk("--bmk", str(path), "security", "add", member.split("=")[0], "--type", "equity")
    bmk("--bmk", str(path), "methodology", "set", "--weighting", "custom",
        "--rebalance", "never", "--effective-from", "2025-01-02")  # fmt: skip
    bmk("--bmk", str(path), "reconstitute", *members, "--effective-date", "2025-01-02")
    return path


@pytest.mark.parametrize(
    ("request_", "match"),
    [
        (proposal.Request(hold=frozenset({"XYZ"})), "held out with --hold"),
        (proposal.Request(accounts=("Nobody",)), "no open account named Nobody"),
    ],
)
def test_a_request_the_book_cannot_meet_is_refused(
    port: Path, model: Path, request_: proposal.Request, match: str
) -> None:
    before = _digest(port)
    with pytest.raises(ValidationError, match=match) as refused:
        _service(port, model, request_)
    assert refused.value.code == E_OPT_INPUT
    assert _digest(port) == before


def test_a_target_the_portfolio_holds_no_instrument_for_is_refused(
    port: Path, tmp_path: Path
) -> None:
    other = _target(tmp_path, "XYZ=0.5", "QQQ=0.5")
    with pytest.raises(ValidationError, match="no single instrument for QQQ") as refused:
        _service(port, other, proposal.Request())
    assert refused.value.context["unmatched"] == ["QQQ"]


def test_operating_cash_is_refused_and_left_out_with_account(
    run_pt: CliRunner, port: Path, model: Path
) -> None:
    run_pt("--port", str(port), "account", "add", "--name", "Ops", "--type", "taxable",
           "--opened", "2024-01-02", "--cash-treatment", "operating")  # fmt: skip
    run_pt("--port", str(port), "cash", "transfer", "--from", "B", "--to", "Ops",
           "--amount", "100", "--date", "2024-01-02")  # fmt: skip
    with pytest.raises(ValidationError, match="operating cash"):
        _service(port, model, proposal.Request())
    found = _service(port, model, proposal.Request(accounts=("B", "IRA")))
    assert [a.account.name for a in found.accounts] == ["B", "IRA"]


def test_an_empty_account_is_skipped_and_said_so(
    run_pt: CliRunner, port: Path, model: Path
) -> None:
    run_pt("--port", str(port), "account", "add", "--name", "Empty", "--type", "taxable",
           "--opened", "2024-01-02", "--relief-method", "fifo")  # fmt: skip
    found = _service(port, model, proposal.Request())
    assert ("Empty", "worth 0.00: nothing to invest") in found.skipped
    assert "Empty" not in {a.account.name for a in found.accounts}
    with pytest.raises(ValidationError, match="no account has anything to invest"):
        _service(port, model, proposal.Request(accounts=("Empty",)))


def test_average_cost_designates_no_lot(port: Path, model: Path) -> None:
    found = _service(port, model, proposal.Request(relief=ReliefMethod.AVERAGE))
    (b,) = (a for a in found.accounts if a.account.name == "B")
    (sale,) = (t for t in b.trades if t.side is TransactionType.SELL)
    assert sale.relief_method is ReliefMethod.AVERAGE
    assert sale.lots is None
    # Average cost: 96 of 150 shares at (10,000 + 4,500) / 150 = 96.666... each.
    (sold,) = b.realized
    assert sold.quantity == 96
    assert [t.side for t in found.trades][:1] == [TransactionType.SELL]


def test_what_nothing_prices_is_refused_or_kept_as_it_is(
    run_pt: CliRunner, port: Path, model: Path
) -> None:
    """A contingent value right, valued at zero (ADR 0028): never priced, never traded."""
    pt = ("--port", str(port))
    run_pt(*pt, "instrument", "add", "CVR", "--type", "equity")
    run_pt(
        *pt, "buy", "CVR", "-a", "B", "--qty", "10", "--price", "1.00", "--date", "2025-11-03"
    )
    run_pt(*pt, "instrument", "market-price", "CVR", "--none")
    with pytest.raises(ValidationError, match="CVR") as refused:
        _service(port, model, proposal.Request())
    assert refused.value.context["untradeable"] == ["CVR"]
    found = _service(port, model, proposal.Request(hold=frozenset({"CVR"})))
    (b,) = (a for a in found.accounts if a.account.name == "B")
    assert b.held == ("CVR",)
    assert b.held_value == 0
    assert all(t.symbol != "CVR" for t in b.trades)
    (cvr,) = (w for w in b.weights if w.asset == "CVR")
    assert cvr.target == cvr.estimated == cvr.replayed == 0
