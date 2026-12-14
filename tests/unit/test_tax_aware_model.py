"""The tax-aware model on its own: hand-worked books, solved by HiGHS. Issue #16.

Each book is small enough to check by hand. Prices are $100 a unit, so a
unit is $100 of value; λ is $0.05 of tax per dollar moved.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D
from typing import Any

import pytest

from portable_core.errors import PortableError
from portable_core.optimize.tax_aware import (
    CASH,
    AccountTerms,
    GroupTerm,
    LotTerm,
    TaxModel,
    _check_against_standing,
    solve_tax_model,
    standing_objective,
)

LAMBDA = D("0.05")
UNITS = {"XYZ": D(100), "XYZ2": D(100), "ABC": D(100)}


def account(
    name: str,
    *,
    cash: str = "0",
    targets: dict[str, str],
    buyable: dict[str, str],
    whole: bool = True,
) -> AccountTerms:
    return AccountTerms(
        name=name,
        whole=whole,
        cash=D(cash),
        receivable=D(0),
        cash_floor=D(0),
        targets={k: D(v) for k, v in targets.items()},
        buyable={k: D(v) for k, v in buyable.items()},
    )


def lot(
    name: str,
    asset: str,
    units: str,
    tax: str,
    *,
    at: int = 0,
    loss: bool = False,
    sellable: str | None = None,
) -> LotTerm:
    return LotTerm(
        name=name,
        account=at,
        asset=asset,
        sellable=D(units if sellable is None else sellable),
        quantity=D(units),
        tax_per_unit=D(tax),
        is_loss=loss,
    )


def model(
    accounts: list[AccountTerms],
    lots: list[LotTerm],
    *,
    conflicts: dict[str, frozenset[str]] | None = None,
    scale: str = "10000",
    min_trade: str | None = None,
    min_position: str | None = None,
    max_holdings: int | None = None,
) -> TaxModel:
    return TaxModel(
        accounts=tuple(accounts),
        lots=tuple(lots),
        unit_values=UNITS,
        conflicts=conflicts or {},
        tax_per_dollar_moved=LAMBDA,
        cost_per_dollar=D(0),
        scale=D(scale),
        min_trade=None if min_trade is None else D(min_trade),
        min_position=None if min_position is None else D(min_position),
        max_holdings=max_holdings,
    )


def _switch(tax_per_unit: str) -> TaxModel:
    """100 XYZ, a $25 gain a unit; the target is all ABC."""
    return model(
        [account("B", targets={"ABC": "10000", CASH: "0"}, buyable={"ABC": "200"})],
        [lot("B/XYZ/1", "XYZ", "100", tax_per_unit)],
    )


def test_short_term_gain_is_penalised_more_than_long_term() -> None:
    # Long-term at 15%: $3.75 of tax a unit, 3.75¢ a dollar sold, under λ.
    long_term = solve_tax_model(_switch("3.75"))
    assert long_term.sold == {"B/XYZ/1": D(100)}
    assert long_term.bought == {(0, "ABC"): D(100)}
    # Short-term at 37%: $9.25 a unit, 9.25¢ a dollar, over λ: nothing moves.
    short_term = solve_tax_model(_switch("9.25"))
    assert short_term.sold == {}
    assert short_term.bought == {}


def test_a_loss_lot_is_sold_before_a_gain_lot() -> None:
    # 150 XYZ in two lots; the target keeps 100. Either lot could go: the
    # loss is a negative tax, so it goes.
    found = solve_tax_model(
        model(
            [
                account(
                    "B",
                    targets={"XYZ": "10000", "ABC": "5000", CASH: "0"},
                    buyable={"ABC": "150"},
                )
            ],
            [
                lot("B/XYZ/gain", "XYZ", "100", "5"),
                lot("B/XYZ/loss", "XYZ", "50", "-5", loss=True),
            ],
            scale="15000",
        )
    )
    assert found.sold == {"B/XYZ/loss": D(50)}
    assert found.bought == {(0, "ABC"): D(50)}
    assert found.tax == D(-250)


def test_a_loss_sale_excludes_a_substantially_identical_purchase_in_any_account() -> None:
    # B harvests XYZ (a $5 loss a unit) and switches to ABC; the IRA wants
    # XYZ2, declared identical to XYZ. Harvesting is worth $500 of tax and
    # $500 of distance; the IRA's buy, $500 of distance. Not both.
    found = solve_tax_model(
        model(
            [
                account("B", targets={"ABC": "10000", CASH: "0"}, buyable={"ABC": "200"}),
                account(
                    "IRA",
                    cash="10000",
                    targets={"XYZ2": "10000", CASH: "0"},
                    buyable={"XYZ2": "100"},
                ),
            ],
            [lot("B/XYZ/1", "XYZ", "100", "-5", loss=True)],
            conflicts={"XYZ": frozenset({"XYZ", "XYZ2"})},
            scale="20000",
        )
    )
    assert found.sold == {"B/XYZ/1": D(100)}
    assert (1, "XYZ2") not in found.bought
    assert found.harvested == frozenset({"XYZ"})


def test_a_purchase_wins_where_the_loss_is_worth_less() -> None:
    # A 50¢ loss a unit: harvesting is worth $50 and B's switch, $500 of
    # distance either way, so B stays; the IRA's buy is worth $500.
    found = solve_tax_model(
        model(
            [
                account("B", targets={"XYZ": "10000", CASH: "0"}, buyable={"XYZ": "200"}),
                account(
                    "IRA",
                    cash="10000",
                    targets={"XYZ2": "10000", CASH: "0"},
                    buyable={"XYZ2": "100"},
                ),
            ],
            [lot("B/XYZ/1", "XYZ", "100", "-0.5", loss=True)],
            conflicts={"XYZ": frozenset({"XYZ", "XYZ2"})},
            scale="20000",
        )
    )
    assert found.sold == {}
    assert found.bought == {(1, "XYZ2"): D(100)}
    assert found.deferred == frozenset({"XYZ"})


def test_sheltered_account_sales_are_untaxed() -> None:
    # The same switch as the short-term case, at no tax: it all moves.
    found = solve_tax_model(
        model(
            [account("IRA", targets={"ABC": "10000", CASH: "0"}, buyable={"ABC": "200"})],
            [lot("IRA/XYZ", "XYZ", "100", "0")],
        )
    )
    assert found.sold == {"IRA/XYZ": D(100)}
    assert found.bought == {(0, "ABC"): D(100)}
    assert found.tax == 0


def test_an_excluded_lot_is_not_sold() -> None:
    found = solve_tax_model(
        model(
            [account("B", targets={"ABC": "10000", CASH: "0"}, buyable={"ABC": "200"})],
            [lot("B/XYZ/1", "XYZ", "100", "0", sellable="0")],
        )
    )
    assert found.sold == {}


def test_buys_never_take_cash_below_its_floor() -> None:
    found = solve_tax_model(
        model(
            [
                account(
                    "IRA",
                    cash="550",
                    targets={"ABC": "10000", CASH: "0"},
                    buyable={"ABC": "200"},
                )
            ],
            [],
            scale="550",
        )
    )
    assert found.bought == {(0, "ABC"): D(5)}


def test_a_fractional_account_trades_to_a_millionth() -> None:
    found = solve_tax_model(
        model(
            [
                account(
                    "F",
                    cash="550",
                    targets={"ABC": "550", CASH: "0"},
                    buyable={"ABC": "200"},
                    whole=False,
                )
            ],
            [],
            scale="550",
        )
    )
    assert found.bought == {(0, "ABC"): D("5.5")}


def test_nothing_to_trade_is_refused() -> None:
    with pytest.raises(PortableError, match="holds anything to sell or may buy anything"):
        solve_tax_model(model([account("B", targets={CASH: "0"}, buyable={})], [], scale="1"))


def test_the_model_marks_cash_as_the_book_does() -> None:
    # optimize/ may not import the domain, so it spells the key itself.
    from portable_core.domain.book import CASH as BOOK_CASH

    assert CASH == BOOK_CASH


# ── a portfolio-level target: the accounts solved together (issue #36) ───────


def _household(*, most_bought: str | None = None) -> TaxModel:
    """A, taxable, and IRA each hold 100 XYZ; the target is half XYZ, half ABC.

    A's XYZ is a short-term gain, $7.40 of tax a unit; IRA's is untaxed.
    """
    groups = (
        GroupTerm("equity", D(10000), {(0, "XYZ"): D(1), (1, "XYZ"): D(1)}),
        GroupTerm(
            "other",
            D(10000),
            {(0, "ABC"): D(1), (1, "ABC"): D(1)},
            most_bought=None if most_bought is None else D(most_bought),
        ),
        GroupTerm(CASH, D(0), {}, holds_cash=True),
    )
    return TaxModel(
        accounts=(
            account("A", targets={}, buyable={"ABC": "200"}),
            account("IRA", targets={}, buyable={"ABC": "200"}),
        ),
        lots=(lot("A/XYZ/1", "XYZ", "100", "7.40"), lot("IRA/XYZ", "XYZ", "100", "0", at=1)),
        unit_values=UNITS,
        conflicts={},
        tax_per_dollar_moved=LAMBDA,
        cost_per_dollar=D(0),
        scale=D(20000),
        groups=groups,
    )


def test_a_portfolio_target_sells_where_it_costs_no_tax() -> None:
    # Either account's XYZ moves the portfolio to its target; only IRA's is free.
    solution = solve_tax_model(_household())
    assert solution.sold == {"IRA/XYZ": D(100)}
    assert solution.bought == {(1, "ABC"): D(100)}
    assert solution.tax == 0
    assert solution.distance == 0


def test_a_class_is_bought_no_further_than_it_may_be() -> None:
    # ABC may rise by $5,000 at most, so $5,000 of the target is out of reach.
    # Selling 50 XYZ or 100 leaves the same $5,000 off target, in XYZ or in
    # cash, so only the bound is the solve's to keep.
    solution = solve_tax_model(_household(most_bought="5000"))
    assert solution.bought == {(1, "ABC"): D(50)}
    assert solution.distance == pytest.approx(5000)


def test_accounts_and_groups_are_not_both_targets() -> None:
    both = _household()
    mixed = TaxModel(
        accounts=(account("A", targets={"ABC": "1"}, buyable={}), *both.accounts[1:]),
        lots=both.lots,
        unit_values=UNITS,
        conflicts={},
        tax_per_dollar_moved=LAMBDA,
        cost_per_dollar=D(0),
        scale=D(20000),
        groups=both.groups,
    )
    with pytest.raises(PortableError, match=r"each account.s targets and a portfolio.s groups"):
        solve_tax_model(mixed)


def _located(*, bond_tax: str = "0", ira_buys_bonds: bool = True) -> TaxModel:
    """A, taxable, holds 100 BND; IRA holds 100 XYZ. Both classes sit at target.

    A dollar of BND in A is to owe 5 cents of tax over the horizon, a dollar
    of XYZ there half a cent; nothing in the IRA owes any. Each class is
    inside its band: never reduced, and raised by nothing.
    """
    units = {"XYZ": D(100), "BND": D(100)}
    groups = (
        GroupTerm("bonds", D(10000), {(0, "BND"): D(1), (1, "BND"): D(1)}, most_bought=D(0)),
        GroupTerm("equity", D(10000), {(0, "XYZ"): D(1), (1, "XYZ"): D(1)}, most_bought=D(0)),
        GroupTerm(CASH, D(0), {}, holds_cash=True),
    )
    return TaxModel(
        accounts=(
            account("A", targets={}, buyable={"XYZ": "200"}),
            account("IRA", targets={}, buyable={"BND": "200"} if ira_buys_bonds else {}),
        ),
        lots=(lot("A/BND", "BND", "100", bond_tax), lot("IRA/XYZ", "XYZ", "100", "0", at=1)),
        unit_values=units,
        conflicts={},
        tax_per_dollar_moved=LAMBDA,
        cost_per_dollar=D(0),
        scale=D(20000),
        groups=groups,
        drag={(0, "BND"): D("0.05"), (0, "XYZ"): D("0.005")},
    )


def test_drag_draws_a_heavily_taxed_asset_to_the_sheltered_account() -> None:
    # Swapping saves $450 of drag, costs no tax, and leaves both classes where
    # they were: the bonds go to the IRA and the equity to A.
    solution = solve_tax_model(_located())
    assert solution.sold == {"A/BND": D(100), "IRA/XYZ": D(100)}
    assert solution.bought == {(0, "XYZ"): D(100), (1, "BND"): D(100)}
    assert solution.distance == pytest.approx(0)
    assert solution.drag == pytest.approx(50)


def test_drag_saved_does_not_outweigh_the_tax_of_moving() -> None:
    # $1,000 of tax to save $450 of drag: nothing moves.
    solution = solve_tax_model(_located(bond_tax="10"))
    assert solution.sold == {}
    assert solution.bought == {}
    assert solution.drag == pytest.approx(500)


def test_a_class_inside_its_band_is_never_reduced() -> None:
    # Nothing can buy the bonds back, so A may not sell them, whatever the drag.
    solution = solve_tax_model(_located(ira_buys_bonds=False))
    assert "A/BND" not in solution.sold


# Issue #36, part 3: integer constraints. Every lot below is untaxed, so λ
# times the distance is all there is to weigh.


def _tilt(
    *,
    whole: bool = True,
    min_trade: str | None = None,
    min_position: str | None = None,
    max_holdings: int | None = None,
) -> TaxModel:
    """100 XYZ; the target moves $300 of it to ABC."""
    return model(
        [
            account(
                "B",
                targets={"XYZ": "9700", "ABC": "300", CASH: "0"},
                buyable={"ABC": "100"},
                whole=whole,
            )
        ],
        [lot("B/XYZ/1", "XYZ", "100", "0")],
        min_trade=min_trade,
        min_position=min_position,
        max_holdings=max_holdings,
    )


def test_a_trade_is_nothing_or_at_least_the_minimum() -> None:
    assert solve_tax_model(_tilt()).bought == {(0, "ABC"): D(3)}
    # $500 at least: five units leave $400 off target, none $600.
    found = solve_tax_model(_tilt(min_trade="500"))
    assert found.sold == {"B/XYZ/1": D(5)}
    assert found.bought == {(0, "ABC"): D(5)}
    # $1,000 at least: ten units leave $1,400 off target. Nothing moves.
    found = solve_tax_model(_tilt(min_trade="1000"))
    assert found.sold == {}
    assert found.bought == {}


def test_the_minimum_trade_holds_after_rounding_to_a_millionth() -> None:
    found = solve_tax_model(_tilt(whole=False, min_trade="500"))
    bought = found.bought[(0, "ABC")]
    sold = found.sold["B/XYZ/1"]
    assert bought * UNITS["ABC"] >= D(500)
    assert sold * UNITS["XYZ"] >= D(500)
    # A buy is floored and a sale rounded to the nearest millionth, so the
    # solver's last digits can leave them a millionth apart, never more.
    assert abs(sold - bought) <= D("0.000001")


def _position(*, xyz: str, abc: str, abc_target: str, min_position: str) -> TaxModel:
    return model(
        [
            account(
                "B",
                targets={"XYZ": str(10000 - int(abc_target)), "ABC": abc_target, CASH: "0"},
                buyable={"XYZ": "100", "ABC": "100"},
            )
        ],
        [lot("B/XYZ/1", "XYZ", xyz, "0"), lot("B/ABC/1", "ABC", abc, "0")],
        min_position=min_position,
    )


def test_a_holding_bought_ends_at_nothing_or_at_least_the_minimum() -> None:
    # Two units would hit the target; $500 at least costs $600 off it, none $400.
    found = solve_tax_model(_position(xyz="100", abc="0", abc_target="200", min_position="500"))
    assert found.bought == {}
    # $300 at least: three units, $200 off target.
    found = solve_tax_model(_position(xyz="100", abc="0", abc_target="200", min_position="300"))
    assert found.bought == {(0, "ABC"): D(3)}


def test_a_holding_sold_down_ends_at_nothing_or_at_least_the_minimum() -> None:
    # 50 ABC sold down to a $200 target: two units would be left. Under the
    # $500 minimum, all fifty go ($400 off target) rather than 45 ($600).
    found = solve_tax_model(_position(xyz="50", abc="50", abc_target="200", min_position="500"))
    assert found.sold == {"B/ABC/1": D(50)}
    # Into XYZ or left as cash: $400 off target either way.
    assert D(48) <= found.bought[(0, "XYZ")] <= D(50)


def test_a_small_holding_the_trades_leave_alone_is_left_alone() -> None:
    # $200 of ABC, on target: under the minimum, but nothing trades it.
    found = solve_tax_model(_position(xyz="98", abc="2", abc_target="200", min_position="500"))
    assert found.sold == {}
    assert found.bought == {}


def _spread(*, max_holdings: int | None = None, fixed: int = 0) -> TaxModel:
    return TaxModel(
        accounts=(
            AccountTerms(
                name="B",
                whole=True,
                cash=D(0),
                receivable=D(0),
                cash_floor=D(0),
                targets={"XYZ": D(5000), "ABC": D(3000), "XYZ2": D(2000), CASH: D(0)},
                buyable={"ABC": D(100), "XYZ2": D(100)},
                fixed_holdings=fixed,
            ),
        ),
        lots=(lot("B/XYZ/1", "XYZ", "100", "0"),),
        unit_values=UNITS,
        conflicts={},
        tax_per_dollar_moved=LAMBDA,
        cost_per_dollar=D(0),
        scale=D(10000),
        max_holdings=max_holdings,
    )


def test_an_account_ends_holding_no_more_than_the_most_allowed() -> None:
    assert solve_tax_model(_spread()).bought == {(0, "ABC"): D(30), (0, "XYZ2"): D(20)}
    # Two at most: XYZ and ABC, the larger target; XYZ2's $2,000 is left off.
    # The distance is the same anywhere from 30 to 50 units of ABC.
    found = solve_tax_model(_spread(max_holdings=2))
    assert set(found.bought) == {(0, "ABC")}
    assert D(30) <= found.bought[(0, "ABC")] <= D(50)
    # One held out of the model: XYZ alone.
    found = solve_tax_model(_spread(max_holdings=2, fixed=1))
    assert found.bought == {}


def test_holdings_held_out_beyond_the_most_allowed_are_refused() -> None:
    with pytest.raises(PortableError, match="cannot trade, more than --max-holdings 2"):
        solve_tax_model(_spread(max_holdings=2, fixed=3))


@pytest.mark.parametrize(
    ("limits", "message"),
    [
        ({"min_trade": "0"}, "--min-trade must be more than 0"),
        ({"min_position": "-1"}, "--min-position must be more than 0"),
        ({"max_holdings": 0}, "--max-holdings must be at least 1"),
    ],
)
def test_an_integer_limit_out_of_range_is_refused(limits: dict[str, Any], message: str) -> None:
    with pytest.raises(PortableError, match=message):
        solve_tax_model(_tilt(**limits))


# ── the scale of the objective, and not trading as the floor ─────────────────


def _two_accounts() -> TaxModel:
    """The household on which HiGHS's presolve returned a point worse than not trading.

    A taxable account and an IRA, growth and value equity, 386,666.00 in all;
    value is 30,135.70 under its target and cash 22,745.40 over it. Divided by
    the book's value, as the objective once was, a dollar off target cost
    6.5e-8, under HiGHS's tolerances: the solve sold the IRA's whole BRAV and
    took the book to 110,614.70 off target, and was called optimal.
    """

    def holding(name: str, at: int, asset: str, units: str, sellable: str, tax: str) -> LotTerm:
        return LotTerm(
            name=name,
            account=at,
            asset=asset,
            sellable=D(sellable),
            quantity=D(units),
            tax_per_unit=D(tax),
            is_loss=tax.startswith("-"),
        )

    def held(name: str, cash: str, brav: str) -> AccountTerms:
        return AccountTerms(
            name=name,
            whole=True,
            cash=D(cash),
            receivable=D(0),
            cash_floor=D(0),
            targets={},
            buyable={"BRAV": D(brav)},
        )

    return TaxModel(
        accounts=(held("Brokerage", "25132.00", "3368"), held("IRA", "36280.00", "2829")),
        lots=(
            holding("Brokerage/ALFA/@3", 0, "ALFA", "1500", "0", "3.65484"),
            holding("Brokerage/BRAV/@4", 0, "BRAV", "500", "500", "4.71282"),
            holding("Brokerage/CHAR/@5", 0, "CHAR", "1000", "0", "-1.15416"),
            holding("Brokerage/CHAR/@7", 0, "CHAR", "300", "300", "-0.28854"),
            holding("Brokerage/ECHO/@6", 0, "ECHO", "1000", "0", "1.82742"),
            holding("IRA/ALFA", 1, "ALFA", "1000", "0", "0"),
            holding("IRA/BRAV", 1, "BRAV", "1000", "1000", "0"),
        ),
        unit_values={
            "ALFA": D("59.68"),
            "BRAV": D("72.31"),
            "CHAR": D("27.23"),
            "ECHO": D("32.19"),
        },
        conflicts={},
        tax_per_dollar_moved=LAMBDA,
        cost_per_dollar=D(0),
        scale=D("386666.00"),
        groups=(
            GroupTerm(
                "growth",
                D("173999.70"),
                {(0, "ALFA"): D(1), (0, "ECHO"): D(1), (1, "ALFA"): D(1)},
                most_bought=D(0),
            ),
            GroupTerm(
                "value",
                D("173999.70"),
                {(0, "BRAV"): D(1), (0, "CHAR"): D(1), (1, "BRAV"): D(1)},
            ),
            GroupTerm(CASH, D("38666.60"), {}, holds_cash=True),
        ),
    )


def test_a_large_book_is_solved_to_its_optimum_not_past_its_tolerances() -> None:
    household = _two_accounts()
    found = solve_tax_model(household)
    # The IRA's BRAV is not sold. Value is bought with the idle cash: from 428
    # units on, value and cash are both at or under target, 7,390.30 off, the
    # growth class's excess, which may not be sold. The tie-break buys no more.
    assert "IRA/BRAV" not in found.sold
    assert sum(found.bought.values()) == D(428)
    assert found.distance.quantize(D("0.01")) == D("7390.30")
    # The CHAR bought on 2025-12-01 is sold at a loss: it moves no dollar off
    # target that the BRAV does not put back, and saves 86.56 of tax.
    assert found.sold == {"Brokerage/CHAR/@7": D(300)}
    standing = standing_objective(household)
    assert standing is not None
    assert found.objective < standing
    assert found.solved.iterations is None or found.solved.iterations >= 0


def test_not_trading_is_worked_from_the_models_own_inputs() -> None:
    # 30,135.70 off target at λ = 0.05, and no drag.
    assert standing_objective(_two_accounts()) == D("1506.7850")
    # One account's targets: 100 XYZ against a target of all ABC, $10,000 off.
    assert standing_objective(_switch("0")) == D("500.00")


def test_not_trading_is_no_floor_where_it_breaks_a_constraint() -> None:
    # Cash under its floor: cash is to be raised, so something must be sold.
    switch = _switch("0")
    short = replace(switch.accounts[0], cash_floor=D(1))
    assert standing_objective(replace(switch, accounts=(short,))) is None
    # More holdings than allowed.
    spread = _spread(max_holdings=1)
    crowded = replace(spread, lots=(*spread.lots, lot("B/ABC/1", "ABC", "1", "0")))
    assert standing_objective(crowded) is None
    assert standing_objective(replace(crowded, max_holdings=2)) is not None


def test_a_solve_worse_than_not_trading_is_refused() -> None:
    household = _two_accounts()
    # The objective the wrong solve reached, in dollars: λ x 110,614.70 - 86.56.
    with pytest.raises(PortableError) as refused:
        _check_against_standing(household, D("5444.18"))
    assert refused.value.code == "PT-E-OPT-NOT-OPTIMAL"
    assert "worse than not trading" in str(refused.value)
    # Within the gap HiGHS is given, it stands.
    _check_against_standing(household, D("1506.80"))
