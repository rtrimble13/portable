"""`po frontier`'s engine and service on the sample model `.bmk`. Issue #18, ADR 0061.

The book is `examples/sample_model.bmk` on 2025-12-31: ALFA .35, BRAV .25,
CHAR .20, ECHO .20, with eleven months of history behind it.
"""

from __future__ import annotations

import decimal
import shutil
from collections.abc import Iterator
from datetime import date
from decimal import Decimal as D
from itertools import pairwise
from pathlib import Path

import pytest

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.domain.returns import TheoreticalReturn
from portable_core.errors import GipsRefusalError, ValidationError
from portable_core.errors.kinds import E_GIPS_THEORETICAL_LINK, E_OPT_INPUT, E_OPT_UNBOUNDED
from portable_core.optimize.estimate import CovarianceMethod, ReturnsMethod
from portable_core.optimize.problem import Objective, frontier
from portable_core.persistence.connection import open_index
from portable_core.persistence.index_repositories import IndexRepositories
from portable_core.services import optimization as o
from portable_core.services import optimization_inputs as inputs
from portable_core.services.returns import link
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

ON = date(2025, 12, 31)
CLOSE = D("1E-7")
HISTORICAL = o.FrontierRequest(
    covariance=CovarianceMethod.LEDOIT_WOLF,
    months=11,
    expected=ReturnsMethod.HISTORICAL,
    points=6,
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


def _draw(model: IndexRepositories, request: o.FrontierRequest) -> o.FrontierResult:
    return o.draw_frontier(inputs.book_from_index(model, ON), model, request)


def _with(path: Path, text: str, **changes: object) -> o.FrontierRequest:
    path.write_text(text, encoding="utf-8")
    fields = {
        "covariance": CovarianceMethod.LEDOIT_WOLF,
        "months": 11,
        "expected": ReturnsMethod.HISTORICAL,
        "points": 6,
        "constraints": path,
    }
    return o.FrontierRequest(**{**fields, **changes})  # type: ignore[arg-type]


def test_points_are_even_in_expected_return_from_minimum_variance_to_maximum(
    model: IndexRepositories,
) -> None:
    found = _draw(model, HISTORICAL)
    drawn = found.frontier
    assert len(found.points) == 6
    floors = [p.floor for p in found.points]
    with decimal.localcontext(PORTABLE_CONTEXT):
        steps = {b - a for a, b in pairwise(floors)}
        assert max(steps) - min(steps) <= D("1E-30")
        assert floors[0] == drawn.lowest
        assert abs(floors[-1] - drawn.highest) <= D("1E-30")
        # Long-only and fully invested: the most any allocation can expect is
        # the best single asset's expected return, found here independently.
        assert abs(drawn.highest - max(found.expected.values)) <= CLOSE
    # The first point is the minimum-variance portfolio, solved on its own.
    alone = o.run(
        found.book,
        model,
        o.Request(
            objective=Objective.MINIMUM_VARIANCE,
            covariance=CovarianceMethod.LEDOIT_WOLF,
            months=11,
        ),
    )
    first = found.points[0]
    for line in alone.lines:
        assert abs(first.weight(line.asset) - line.target) <= D("1E-6")


def test_each_point_expects_its_floor_and_risk_rises_along_the_frontier(
    model: IndexRepositories,
) -> None:
    found = _draw(model, HISTORICAL)
    vols = [p.figures.volatility for p in found.points]
    assert vols == sorted(vols)
    for point in found.points:
        ret = point.figures.expected_return
        assert ret is not None
        assert abs(ret.value - point.floor) <= CLOSE
        with decimal.localcontext(PORTABLE_CONTEXT):
            assert abs(sum(point.optimized.weights, D(0)) - 1) <= CLOSE


def test_every_point_is_solved_under_the_same_constraints(
    model: IndexRepositories, tmp_path: Path
) -> None:
    request = _with(tmp_path / "constraints.toml", "[box]\nmax = 0.40\n")
    found = _draw(model, request)
    for point in found.points:
        assert [c.name for c in point.optimized.constraints] == ["budget", "box"]
        assert all(w <= D("0.40") + CLOSE for w in point.optimized.weights)
        solved = point.optimized.solved
        assert solved is not None and solved.status == "optimal"
        assert point.optimized.turnover is not None
    # Capped at 0.40, the most expected is 0.40 in each of the two best assets
    # and the rest in the third.
    values = sorted(found.expected.values, reverse=True)
    with decimal.localcontext(PORTABLE_CONTEXT):
        best = D("0.4") * values[0] + D("0.4") * values[1] + D("0.2") * values[2]
    assert abs(found.frontier.highest - best) <= CLOSE
    assert found.hashes.constraints is not None


def test_the_book_is_placed_by_its_own_figures(model: IndexRepositories) -> None:
    found = _draw(model, HISTORICAL)
    weights = found.book.weights
    ret = found.current.expected_return
    assert isinstance(ret, TheoreticalReturn)
    with decimal.localcontext(PORTABLE_CONTEXT):
        assert ret.value == sum(
            (weights[a] * found.expected.of(a) for a in found.covariance.assets), D(0)
        )
    assert found.current.volatility > 0


def test_a_frontier_point_is_theoretical_and_never_linked(model: IndexRepositories) -> None:
    """PORT-GIPS-J04: a point's expected return cannot be chained onto a track record."""
    point = _draw(model, HISTORICAL).points[2]
    ret = point.figures.expected_return
    assert isinstance(ret, TheoreticalReturn)
    assert ret.source.startswith("po frontier:")
    with pytest.raises(GipsRefusalError) as refused:
        link([D("0.01"), ret])  # type: ignore[list-item]
    assert refused.value.code == E_GIPS_THEORETICAL_LINK


def test_constraints_that_leave_one_return_give_one_point(
    model: IndexRepositories, tmp_path: Path
) -> None:
    pinned = (
        "[box]\nmin_by_asset = { ALFA = 0.35, BRAV = 0.25, CHAR = 0.20, ECHO = 0.20 }\n"
        "max_by_asset = { ALFA = 0.35, BRAV = 0.25, CHAR = 0.20, ECHO = 0.20 }\n"
    )
    found = _draw(model, _with(tmp_path / "pinned.toml", pinned))
    assert found.frontier.single
    assert len(found.points) == 1
    assert any("the frontier is a single point" in w for w in found.warnings)


def test_a_frontier_with_no_cap_on_return_is_refused(
    model: IndexRepositories, tmp_path: Path
) -> None:
    """Shorts allowed and no cap: the expected return has no maximum. Refused, not capped."""
    request = _with(tmp_path / "shorts.toml", "[box]\nlong_only = false\n")
    with pytest.raises(ValidationError) as refused:
        _draw(model, request)
    assert refused.value.code == E_OPT_UNBOUNDED


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"expected": None}, "expected returns have no default"),
        ({"risk_aversion": D(4)}, "only for equilibrium"),
        ({"expected": ReturnsMethod.EQUILIBRIUM}, "need a risk aversion"),
    ],
)
def test_nothing_is_defaulted(
    model: IndexRepositories, changes: dict[str, object], match: str
) -> None:
    fields: dict[str, object] = {
        "covariance": CovarianceMethod.LEDOIT_WOLF,
        "months": 11,
        "expected": ReturnsMethod.HISTORICAL,
        **changes,
    }
    with pytest.raises(ValidationError, match=match) as refused:
        _draw(model, o.FrontierRequest(**fields))  # type: ignore[arg-type]
    assert refused.value.code == E_OPT_INPUT


def test_equilibrium_returns_draw_a_frontier_with_their_delta(model: IndexRepositories) -> None:
    request = o.FrontierRequest(
        covariance=CovarianceMethod.LEDOIT_WOLF,
        months=11,
        expected=ReturnsMethod.EQUILIBRIUM,
        risk_aversion=D(3),
        points=4,
    )
    found = _draw(model, request)
    assert found.expected.provenance.method == "equilibrium"
    assert len(found.points) == 4


@pytest.mark.parametrize("points", [1, 201])
def test_a_count_of_points_out_of_range_is_refused(points: int) -> None:
    with pytest.raises(ValidationError, match="a frontier of") as refused:
        frontier(["A", "B"], [[D("0.04"), D(0)], [D(0), D("0.09")]], expected=[D(0)] * 2,
                 points=points)  # fmt: skip
    assert refused.value.code == E_OPT_INPUT


def test_hashes_are_stable_and_name_the_points(model: IndexRepositories) -> None:
    first = _draw(model, HISTORICAL).hashes
    assert first == _draw(model, HISTORICAL).hashes
    other = o.FrontierRequest(
        covariance=CovarianceMethod.LEDOIT_WOLF,
        months=11,
        expected=ReturnsMethod.HISTORICAL,
        points=7,
    )
    assert _draw(model, other).hashes.parameters != first.parameters
