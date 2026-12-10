"""Risk parity, HRP and maximum diversification through `optimize`. ADR 0061 §8; issue #90.

Each method is held to skfolio, an independent implementation, on a
covariance skfolio estimated itself, so the two read the same matrix:

* HRP is an algorithm with no solver in it, so it matches to the 1e-10 the
  weights are reported at, for each linkage.
* Risk parity matches to 1e-5: skfolio's own interior-point solve stops
  about there, while ours is polished by Newton's method until each asset's
  risk contribution equals its budget, which is held in `Decimal` to 1e-8.
* Maximum diversification matches to 1e-5, and its ratio is no lower than
  skfolio's.

Cash is held at its current weight by all three, and every refusal the
methods promise is made to happen once.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.constraints import Box
from portable_core.optimize.methods import Linkage
from portable_core.optimize.problem import Objective, Optimized, optimize
from portable_core.services.optimization import read_risk_budgets_file

pytestmark = pytest.mark.unit

ASSETS = tuple(f"A{i}" for i in range(6))
#: What skfolio's solve leaves between it and an exact answer.
SOLVER_CLOSE = 1e-5
#: The quantum weights are reported at, and so how close an algorithm matches.
EXACT = 1e-10


def _returns() -> Any:
    """Ten years of monthly returns on six correlated assets: the oracle's input."""
    rng = np.random.default_rng(7)
    loading = rng.normal(size=(6, 6)) * 0.02
    covariance = loading @ loading.T + np.diag(rng.uniform(1e-4, 9e-4, 6))
    return rng.multivariate_normal(np.full(6, 0.005), covariance, size=120)


def _decimal_rows(covariance: Any) -> list[list[D]]:
    """Exactly symmetric, from the upper triangle: `to_covariance` refuses asymmetry."""
    size = covariance.shape[0]
    return [
        [D(repr(float(covariance[min(i, j), max(i, j)]))) for j in range(size)]
        for i in range(size)
    ]


def _fitted(model: Any) -> tuple[list[list[D]], Any]:
    """The covariance skfolio estimated for *model*, as `Decimal` rows, and its weights."""
    model.fit(_returns())
    return _decimal_rows(model.prior_estimator_.return_distribution_.covariance), model.weights_


def _floats(found: Optimized) -> Any:
    return np.array([float(w) for w in found.weights])


def _contributions(weights: Sequence[D], sigma: Sequence[Sequence[D]]) -> list[D]:
    """Each asset's share of the variance, w_i (Σw)_i / w'Σw, in `Decimal`."""
    with localcontext() as ctx:
        ctx.prec = 40
        marginal = [
            sum((s * w for s, w in zip(row, weights, strict=True)), D(0)) for row in sigma
        ]
        total = sum((w * m for w, m in zip(weights, marginal, strict=True)), D(0))
        return [w * m / total for w, m in zip(weights, marginal, strict=True)]


# ── against the oracle ───────────────────────────────────────────────────────


def test_risk_parity_matches_skfolio() -> None:
    from skfolio import RiskMeasure
    from skfolio.optimization import RiskBudgeting

    sigma, theirs = _fitted(RiskBudgeting(risk_measure=RiskMeasure.VARIANCE))
    found = optimize(ASSETS, sigma, objective=Objective.RISK_PARITY)
    assert np.max(np.abs(_floats(found) - theirs)) < SOLVER_CLOSE
    assert found.solved is not None and found.solved.status == "optimal"
    assert dict(found.objective_parameters) == {
        "risk_budgets": "equal",
        "risk_budgets_default": "true",
    }
    for share in _contributions(found.weights, sigma):
        assert abs(share - D(1) / 6) < D("1E-8")


def test_stated_risk_budgets_match_skfolio_and_are_met() -> None:
    from skfolio import RiskMeasure
    from skfolio.optimization import RiskBudgeting

    budgets = [D("0.30"), D("0.20"), D("0.15"), D("0.15"), D("0.10"), D("0.10")]
    sigma, theirs = _fitted(
        RiskBudgeting(
            risk_measure=RiskMeasure.VARIANCE, risk_budget=np.array([float(b) for b in budgets])
        )
    )
    found = optimize(
        ASSETS,
        sigma,
        objective=Objective.RISK_PARITY,
        risk_budgets=dict(zip(ASSETS, budgets, strict=True)),
    )
    assert np.max(np.abs(_floats(found) - theirs)) < SOLVER_CLOSE
    parameters = dict(found.objective_parameters)
    assert parameters["risk_budgets"] == "stated"
    assert parameters["budget.A0"] == "0.30"
    for share, budget in zip(_contributions(found.weights, sigma), budgets, strict=True):
        assert abs(share - budget) < D("1E-8")


@pytest.mark.parametrize("linkage", list(Linkage))
def test_hrp_matches_skfolio_for_each_linkage(linkage: Linkage) -> None:
    """skfolio's seriation is told not to reorder the leaves, as López de Prado's does not."""
    from skfolio import RiskMeasure
    from skfolio.cluster import HierarchicalClustering, LinkageMethod
    from skfolio.optimization import HierarchicalRiskParity
    from skfolio.seriation import HierarchicalSeriation

    seriation = HierarchicalSeriation(
        hierarchical_clustering_estimator=HierarchicalClustering(
            linkage_method=LinkageMethod(str(linkage))
        ),
        optimal_ordering=False,
    )
    sigma, theirs = _fitted(
        HierarchicalRiskParity(risk_measure=RiskMeasure.VARIANCE, seriation_estimator=seriation)
    )
    found = optimize(ASSETS, sigma, objective=Objective.HRP, linkage=linkage)
    assert np.max(np.abs(_floats(found) - theirs)) <= EXACT
    assert found.solved is None
    assert dict(found.objective_parameters) == {
        "linkage": str(linkage),
        "linkage_default": "false",
    }
    order = dict(found.findings)["leaf_order"].split(",")
    assert sorted(order) == sorted(ASSETS)


def test_hrp_defaults_to_single_linkage_and_says_so() -> None:
    sigma, _ = _fitted(_oracle_hrp())
    defaulted = optimize(ASSETS, sigma, objective=Objective.HRP)
    stated = optimize(ASSETS, sigma, objective=Objective.HRP, linkage=Linkage.SINGLE)
    assert defaulted.weights == stated.weights
    assert dict(defaulted.objective_parameters) == {
        "linkage": "single",
        "linkage_default": "true",
    }


def _oracle_hrp() -> Any:
    from skfolio import RiskMeasure
    from skfolio.optimization import HierarchicalRiskParity

    return HierarchicalRiskParity(risk_measure=RiskMeasure.VARIANCE)


def test_maximum_diversification_matches_skfolio() -> None:
    from skfolio.optimization import MaximumDiversification

    sigma, theirs = _fitted(MaximumDiversification())
    found = optimize(ASSETS, sigma, objective=Objective.MAXIMUM_DIVERSIFICATION)
    assert np.max(np.abs(_floats(found) - theirs)) < SOLVER_CLOSE
    matrix = np.array([[float(x) for x in row] for row in sigma])

    def ratio(w: Any) -> float:
        return float(np.sqrt(np.diag(matrix)) @ w / np.sqrt(w @ matrix @ w))

    assert ratio(_floats(found)) >= ratio(np.asarray(theirs)) * (1 - 1e-9)
    assert int(dict(found.findings)["dinkelbach_steps"]) >= 2


# ── cash, constraints and refusals ───────────────────────────────────────────


def _with_cash(sigma: Sequence[Sequence[D]]) -> list[list[D]]:
    """*sigma* with a cash row and column of zeros appended."""
    return [[*row, D(0)] for row in sigma] + [[D(0)] * (len(sigma) + 1)]


def _current(cash: D) -> Mapping[str, D]:
    with localcontext() as ctx:
        ctx.prec = 28
        each = (1 - cash) / 6
    weights = dict.fromkeys(ASSETS, each)
    weights["CASH"] = cash
    return weights


@pytest.mark.parametrize(
    "objective", [Objective.RISK_PARITY, Objective.HRP, Objective.MAXIMUM_DIVERSIFICATION]
)
def test_cash_is_held_at_its_weight_and_the_rest_spread(objective: Objective) -> None:
    sigma, _ = _fitted(_oracle_hrp())
    alone = optimize(ASSETS, sigma, objective=objective)
    held = optimize(
        (*ASSETS, "CASH"),
        _with_cash(sigma),
        objective=objective,
        current=_current(D("0.1")),
        cash=frozenset({"CASH"}),
    )
    assert held.weight("CASH") == D("0.1")
    for asset in ASSETS:
        assert abs(held.weight(asset) - alone.weight(asset) * D("0.9")) < D("1E-5")
    assert dict(held.objective_parameters)["cash_held.CASH"] == "0.1"


def test_an_asset_other_than_cash_without_variance_is_refused() -> None:
    sigma, _ = _fitted(_oracle_hrp())
    with pytest.raises(ValidationError, match="FLAT has no variance") as caught:
        optimize((*ASSETS, "FLAT"), _with_cash(sigma), objective=Objective.RISK_PARITY)
    assert caught.value.code == E_OPT_INPUT


def test_cash_without_current_weights_is_refused() -> None:
    sigma, _ = _fitted(_oracle_hrp())
    with pytest.raises(ValidationError, match="current weight"):
        optimize(
            (*ASSETS, "CASH"),
            _with_cash(sigma),
            objective=Objective.HRP,
            cash=frozenset({"CASH"}),
        )


def test_a_book_held_all_in_cash_is_refused() -> None:
    """Cash held at its weight of 1 leaves nothing for the method to spread."""
    sigma, _ = _fitted(_oracle_hrp())
    with pytest.raises(ValidationError, match="leaves 0 to spread"):
        optimize(
            (*ASSETS, "CASH"),
            _with_cash(sigma),
            objective=Objective.RISK_PARITY,
            current={**dict.fromkeys(ASSETS, D(0)), "CASH": D(1)},
            cash=frozenset({"CASH"}),
        )


@pytest.mark.parametrize("objective", [Objective.RISK_PARITY, Objective.HRP])
def test_risk_parity_and_hrp_take_no_constraints(objective: Objective) -> None:
    sigma, _ = _fitted(_oracle_hrp())
    with pytest.raises(ValidationError, match="takes no constraints") as caught:
        optimize(ASSETS, sigma, [Box(default_upper=D("0.3"), name="cap")], objective=objective)
    assert caught.value.context["constraints"] == ["cap"]


def test_maximum_diversification_takes_constraints() -> None:
    sigma, _ = _fitted(_oracle_hrp())
    free = optimize(ASSETS, sigma, objective=Objective.MAXIMUM_DIVERSIFICATION)
    assert max(free.weights) > D("0.25")
    capped = optimize(
        ASSETS,
        sigma,
        [Box(default_upper=D("0.25"), name="cap")],
        objective=Objective.MAXIMUM_DIVERSIFICATION,
    )
    assert max(capped.weights) <= D("0.25") + D("1E-8")
    assert "cap" in capped.active


@pytest.mark.parametrize(
    ("budgets", "message"),
    [
        ({a: D("0.2") for a in ASSETS}, "sum to 1.2, not 1"),
        ({a: D(1) / 6 for a in ASSETS[:5]}, "none for A5"),
        ({**{a: D("0.25") for a in ASSETS[:4]}, "A4": D("0"), "A5": D("0")}, "not positive"),
        ({**{a: D(1) / 6 for a in ASSETS}, "CASH": D(0)}, "CASH not among them"),
    ],
)
def test_risk_budgets_that_do_not_fit_are_refused(budgets: dict[str, D], message: str) -> None:
    sigma, _ = _fitted(_oracle_hrp())
    with pytest.raises(ValidationError, match=message):
        optimize(ASSETS, sigma, objective=Objective.RISK_PARITY, risk_budgets=budgets)


def test_a_parameter_of_another_method_is_refused() -> None:
    sigma, _ = _fitted(_oracle_hrp())
    with pytest.raises(ValidationError, match="risk parity's"):
        optimize(
            ASSETS,
            sigma,
            objective=Objective.HRP,
            risk_budgets=dict.fromkeys(ASSETS, D(1) / 6),
        )
    with pytest.raises(ValidationError, match="HRP's"):
        optimize(ASSETS, sigma, objective=Objective.RISK_PARITY, linkage=Linkage.WARD)


@pytest.mark.parametrize(
    "objective", [Objective.RISK_PARITY, Objective.HRP, Objective.MAXIMUM_DIVERSIFICATION]
)
def test_the_same_book_gives_the_same_weights(objective: Objective) -> None:
    sigma, _ = _fitted(_oracle_hrp())
    first = optimize(ASSETS, sigma, objective=objective)
    second = optimize(ASSETS, sigma, objective=objective)
    assert first.weights == second.weights
    assert first.findings == second.findings


# ── the risk budgets file ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("symbol,weight\nA0,1\n", "not symbol and budget"),
        ("symbol,budget\nA0,half\n", "'half' is not a number"),
        ("symbol,budget\nA0,NaN\n", "'NaN' is not a number"),
        ("symbol,budget\nA0,0.5\nA0,0.5\n", "empty or repeated"),
        ("symbol,budget\n", "names no asset"),
    ],
)
def test_a_risk_budgets_file_that_cannot_be_read_is_refused(
    tmp_path: Path, text: str, message: str
) -> None:
    path = tmp_path / "budgets.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValidationError, match=message):
        read_risk_budgets_file(path)


def test_a_risk_budgets_file_is_read_as_written_and_named(tmp_path: Path) -> None:
    path = tmp_path / "budgets.csv"
    path.write_text("symbol,budget\nA0,0.70\nA1,0.30\n", encoding="utf-8")
    budgets, source = read_risk_budgets_file(path)
    assert budgets == {"A0": D("0.70"), "A1": D("0.30")}
    assert str(budgets["A0"]) == "0.70"
    assert source.startswith("file budgets.csv, sha256 ")
