"""The tax-aware model on its own: hand-worked books, solved by HiGHS. Issue #16.

Each book is small enough to check by hand. Prices are $100 a unit, so a
unit is $100 of value; λ is $0.05 of tax per dollar moved.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from portable_core.errors import PortableError
from portable_core.optimize.tax_aware import (
    CASH,
    AccountTerms,
    GroupTerm,
    LotTerm,
    TaxModel,
    solve_tax_model,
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
) -> TaxModel:
    return TaxModel(
        accounts=tuple(accounts),
        lots=tuple(lots),
        unit_values=UNITS,
        conflicts=conflicts or {},
        tax_per_dollar_moved=LAMBDA,
        cost_per_dollar=D(0),
        scale=D(scale),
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
