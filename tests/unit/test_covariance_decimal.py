"""The covariance estimators in ``Decimal`` (ADR 0067 §3).

Each is held three ways: to exact fractions where the arithmetic allows it, to
its numpy form (which skfolio already holds to 1e-15 in ``test_estimate.py``),
and to the rule that nothing in it is summed by BLAS, so the same returns give
the same bytes on every CPU.
"""

from __future__ import annotations

import ast
import random
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from portable_core.optimize import covariance
from portable_core.optimize.estimate import _ewma, ledoit_wolf, oas

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]

#: How close a Decimal estimate and its numpy form must be, relative to the
#: largest entry: the float side's own rounding, and nothing more.
RELATIVE = 1e-13


def _returns(seed: int, n: int, p: int) -> tuple[tuple[Decimal, ...], ...]:
    rng = random.Random(seed)
    return tuple(
        tuple(Decimal(rng.randint(-900, 1100)) / Decimal(10_000) for _ in range(p))
        for _ in range(n)
    )


def _array(rows: tuple[tuple[Decimal, ...], ...]) -> np.ndarray:
    return np.array([[float(v) for v in row] for row in rows])


def _close(decimal_matrix: covariance.Matrix, float_matrix: np.ndarray) -> None:
    got = np.array([[float(v) for v in row] for row in decimal_matrix])
    scale = np.max(np.abs(float_matrix))
    assert np.max(np.abs(got - float_matrix)) <= RELATIVE * scale


def test_sample_covariance_is_exact_to_fractions() -> None:
    rows = _returns(1, 7, 3)
    n = len(rows)
    for i in range(3):
        for j in range(3):
            xi = [Fraction(r[i]) for r in rows]
            xj = [Fraction(r[j]) for r in rows]
            mi, mj = sum(xi, Fraction(0)) / n, sum(xj, Fraction(0)) / n
            deviations = ((a - mi) * (b - mj) for a, b in zip(xi, xj, strict=True))
            exact = sum(deviations, Fraction(0)) / (n - 1)
            got = Fraction(covariance.sample(rows)[i][j])
            assert abs(got - exact) <= Fraction(1, 10**30) * max(abs(exact), Fraction(1))


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_each_estimator_matches_its_numpy_form(seed: int) -> None:
    rows = _returns(seed, 60, 8)
    x = _array(rows)
    _close(covariance.sample(rows), np.cov(x, rowvar=False, ddof=1))

    matrix, shrinkage = covariance.ledoit_wolf(rows)
    expected, expected_shrinkage = ledoit_wolf(x)
    _close(matrix, expected)
    assert abs(float(shrinkage) - float(expected_shrinkage)) <= 1e-12

    matrix, shrinkage = covariance.oas(rows)
    expected, expected_shrinkage = oas(x)
    _close(matrix, expected)
    assert abs(float(shrinkage) - float(expected_shrinkage)) <= 1e-12

    _close(covariance.ewma(rows, Decimal("0.94")), _ewma(x, Decimal("0.94")))


def test_every_estimate_is_exactly_symmetric() -> None:
    rows = _returns(4, 30, 5)
    estimates = [
        covariance.sample(rows),
        covariance.ledoit_wolf(rows)[0],
        covariance.oas(rows)[0],
        covariance.ewma(rows, Decimal("0.97")),
    ]
    for matrix in estimates:
        for i in range(5):
            for j in range(5):
                assert matrix[i][j] == matrix[j][i]


def test_the_same_returns_give_the_same_bytes() -> None:
    rows = _returns(5, 40, 6)
    first = repr(covariance.ledoit_wolf(rows))
    assert repr(covariance.ledoit_wolf(tuple(tuple(r) for r in rows))) == first


def test_the_decimal_estimators_import_no_numerical_library() -> None:
    """Nothing in them is summed by BLAS, so no CPU kernel can move a digit."""
    source = (ROOT / "src/portable_core/optimize/covariance.py").read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "collections", "decimal", "portable_core"}


def test_a_pair_is_the_sample_covariance_of_its_two_columns() -> None:
    rows = _returns(6, 12, 2)
    a = [r[0] for r in rows]
    b = [r[1] for r in rows]
    assert covariance.sample_pair(a, b) == covariance.sample(rows)[0][1]


def test_too_few_observations_are_refused() -> None:
    with pytest.raises(ValueError, match="two observations"):
        covariance.sample(((Decimal(1), Decimal(2)),))
    with pytest.raises(ValueError, match="two common"):
        covariance.sample_pair([Decimal(1)], [Decimal(2)])
