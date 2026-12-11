"""`po optimize`'s service on the sample model `.bmk`. Issue #18, ADR 0061.

The book is `examples/sample_model.bmk` on 2025-12-31: ALFA .35, BRAV .25,
CHAR .20, ECHO .20, with eleven months of history behind it.
"""

from __future__ import annotations

import decimal
import shutil
from collections.abc import Iterator
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.domain.returns import TheoreticalReturn
from portable_core.errors import GipsRefusalError, PortableError, ValidationError
from portable_core.errors.kinds import E_GIPS_THEORETICAL_LINK, E_OPT_INPUT
from portable_core.optimize.estimate import CovarianceMethod, ReturnsMethod
from portable_core.optimize.problem import Objective
from portable_core.persistence.connection import open_index, open_portfolio
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.persistence.repositories import Repositories
from portable_core.services import optimization as o
from portable_core.services import optimization_inputs as inputs
from portable_core.services.returns import link
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

ON = date(2025, 12, 31)
MIN_VAR = o.Request(
    objective=Objective.MINIMUM_VARIANCE, covariance=CovarianceMethod.LEDOIT_WOLF, months=11
)
MEAN_VAR = o.Request(
    objective=Objective.MEAN_VARIANCE,
    covariance=CovarianceMethod.LEDOIT_WOLF,
    months=11,
    expected=ReturnsMethod.HISTORICAL,
    risk_aversion=D(4),
)


@pytest.fixture
def model(tmp_path: Path) -> Iterator[IndexRepositories]:
    copy = tmp_path / "sample_model.bmk"
    shutil.copyfile(ROOT / "examples" / "sample_model.bmk", copy)
    con = open_index(copy, read_only=True)
    try:
        yield IndexRepositories(con)
    finally:
        con.close()


def _run(model: IndexRepositories, request: o.Request) -> o.Optimization:
    return o.run(inputs.book_from_index(model, ON), model, request)


def test_the_target_stands_beside_the_book(model: IndexRepositories) -> None:
    found = _run(model, MIN_VAR)
    assert [(line.asset, line.current) for line in found.lines] == [
        ("ALFA", D("0.35")),
        ("BRAV", D("0.25")),
        ("CHAR", D("0.20")),
        ("ECHO", D("0.20")),
    ]
    with decimal.localcontext(PORTABLE_CONTEXT):
        assert abs(sum((line.target for line in found.lines), D(0)) - 1) <= D("1E-7")
    assert all(line.change == line.target - line.current for line in found.lines)
    # Minimum variance: the target is no riskier than the book it started from.
    assert found.target.volatility <= found.current.volatility
    assert found.current.expected_return is None


def test_volatility_is_computed_in_decimal_from_the_covariance(
    model: IndexRepositories,
) -> None:
    found = _run(model, MIN_VAR)
    cov = found.covariance
    weights = {line.asset: line.target for line in found.lines}
    with decimal.localcontext(PORTABLE_CONTEXT):
        variance = sum(
            (
                weights[a] * weights[b] * cov.matrix[i][j]
                for i, a in enumerate(cov.assets)
                for j, b in enumerate(cov.assets)
            ),
            D(0),
        )
        assert found.target.volatility == variance.sqrt()


def test_solver_diagnostics_are_surfaced(model: IndexRepositories) -> None:
    """A degenerate solve reports and does not pass quietly.

    Three months of returns for four assets: the sample covariance has rank 2
    at most, so some mix of them has no variance, and the optimum is not
    unique. The result says so; it is not presented as the only answer.
    """
    request = o.Request(
        objective=Objective.MINIMUM_VARIANCE,
        covariance=CovarianceMethod.SAMPLE,
        months=3,
        allow_fewer_observations=True,
    )
    found = _run(model, request)
    shape = found.optimized.conditioning
    assert shape.degenerate
    assert shape.risky == 4 and shape.rank < 4
    assert shape.condition is None
    assert any("more than one allocation may reach this optimum" in w for w in found.warnings)
    solved = found.optimized.solved
    assert solved is not None
    assert solved.solver == "CLARABEL" and solved.solver_version
    assert solved.status == "optimal" and solved.iterations
    assert solved.primal_residual is not None and solved.dual_residual is not None
    assert solved.duality_gap is not None


def test_a_well_posed_solve_carries_its_diagnostics_too(model: IndexRepositories) -> None:
    found = _run(model, MIN_VAR)
    assert not found.optimized.conditioning.degenerate
    assert found.optimized.conditioning.condition is not None
    assert found.warnings == ()
    solved = found.optimized.solved
    assert solved is not None and solved.max_violation <= D("1E-7")


def test_every_input_is_hashed_and_the_hashes_are_stable(model: IndexRepositories) -> None:
    first = _run(model, MIN_VAR).hashes
    again = _run(model, MIN_VAR).hashes
    assert first == again
    assert len(first.book) == len(first.history) == len(first.parameters) == 64
    assert first.expected is None and first.constraints is None
    other = _run(model, MEAN_VAR).hashes
    assert other.parameters != first.parameters
    assert other.history == first.history
    assert other.expected is not None


def test_an_expected_return_is_theoretical_and_never_linked(model: IndexRepositories) -> None:
    """PORT-GIPS-J04: what po estimates cannot be chained onto a track record."""
    found = _run(model, MEAN_VAR)
    expected = found.target.expected_return
    assert isinstance(expected, TheoreticalReturn)
    assert "ex ante" in expected.source
    with decimal.localcontext(PORTABLE_CONTEXT):
        by_hand = sum(
            (line.target * found.expected.of(line.asset) for line in found.lines),  # type: ignore[union-attr]
            D(0),
        )
    assert expected.value == by_hand
    with pytest.raises(GipsRefusalError) as refused:
        link([D("0.01"), expected])  # type: ignore[list-item]
    assert refused.value.code == E_GIPS_THEORETICAL_LINK


@pytest.mark.parametrize(
    ("request_", "match"),
    [
        (
            o.Request(
                objective=Objective.MEAN_VARIANCE,
                covariance=CovarianceMethod.LEDOIT_WOLF,
                months=11,
                risk_aversion=D(4),
            ),
            "no default",
        ),
        (
            o.Request(
                objective=Objective.MEAN_VARIANCE,
                covariance=CovarianceMethod.LEDOIT_WOLF,
                months=11,
                expected=ReturnsMethod.HISTORICAL,
            ),
            "risk aversion",
        ),
        (
            o.Request(
                objective=Objective.MINIMUM_VARIANCE,
                covariance=CovarianceMethod.LEDOIT_WOLF,
                months=11,
                expected=ReturnsMethod.HISTORICAL,
            ),
            "reads no expected returns",
        ),
    ],
)
def test_nothing_is_defaulted(
    model: IndexRepositories, request_: o.Request, match: str
) -> None:
    with pytest.raises(ValidationError, match=match) as refused:
        _run(model, request_)
    assert refused.value.code == E_OPT_INPUT


def test_supplied_expected_returns_name_their_file(
    model: IndexRepositories, tmp_path: Path
) -> None:
    path = tmp_path / "views.csv"
    path.write_text(
        "symbol,expected_return\nALFA,0.08\nBRAV,0.06\nCHAR,0.05\nECHO,0.07\n", encoding="utf-8"
    )
    values, source = o.read_expected_file(path)
    assert values["ALFA"] == D("0.08")
    assert source.startswith("file views.csv, sha256 ")
    request = o.Request(
        objective=Objective.MEAN_VARIANCE,
        covariance=CovarianceMethod.LEDOIT_WOLF,
        months=11,
        expected=ReturnsMethod.SUPPLIED,
        risk_aversion=D(4),
        supplied=values,
        supplied_source=source,
    )
    found = _run(model, request)
    assert found.expected is not None
    assert found.expected.provenance.source == source


def test_a_supplied_file_with_a_wrong_header_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "views.csv"
    path.write_text("symbol,mu\nALFA,0.08\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="not symbol and expected_return"):
        o.read_expected_file(path)


def test_a_constraints_file_is_applied_hashed_and_recorded(
    model: IndexRepositories, tmp_path: Path
) -> None:
    path = tmp_path / "constraints.toml"
    path.write_text("[box]\nmax = 0.30\n\n[turnover]\nmax = 0.40\n", encoding="utf-8")
    request = o.Request(
        objective=Objective.MINIMUM_VARIANCE,
        covariance=CovarianceMethod.LEDOIT_WOLF,
        months=11,
        constraints=path,
    )
    found = _run(model, request)
    assert all(line.target <= D("0.30") + D("1E-7") for line in found.lines)
    assert found.hashes.constraints is not None
    assert [c.name for c in found.optimized.constraints] == ["budget", "box", "turnover"]
    assert "box" in found.optimized.active
    assert found.optimized.turnover is not None


def test_a_port_book_needs_a_history_that_holds_it(tmp_path: Path) -> None:
    """The sample portfolio's holdings are not in the model's `.bmk`: refused, never dropped."""
    port = tmp_path / "sample.port"
    shutil.copyfile(ROOT / "examples" / "sample.port", port)
    bmk = tmp_path / "sample_model.bmk"
    shutil.copyfile(ROOT / "examples" / "sample_model.bmk", bmk)
    con = open_portfolio(port, read_only=True)
    index = open_index(bmk, read_only=True)
    try:
        repos = Repositories(con)
        book = inputs.book_from_portfolio(repos, ON, name="sample", staleness_tolerance_days=5)
        with pytest.raises(PortableError):
            o.run(book, IndexRepositories(index), MIN_VAR, repos=repos)
    finally:
        con.close()
        index.close()
