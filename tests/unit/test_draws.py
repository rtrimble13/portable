"""Seeded draws in ``Decimal``, and the factor that correlates them. ADR 0067 §9."""

from __future__ import annotations

from decimal import Decimal, localcontext

import numpy as np
import pytest
from scipy.stats import kstest
from scipy.stats import t as student

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.optimize import covariance
from portable_core.optimize.draws import standard_draws
from tests.unit.test_covariance_decimal import _returns

pytestmark = pytest.mark.unit

D = Decimal

PINNED_NORMALS = [
    "0.2568975630239208765926000223836672",
    "0.8157230652573120868322131779051589",
    "0.7178852623674561751759203865593928",
    "1.426774496166911286086755378544772",
]
PINNED_SCALES = [
    "0.9082196713310927885119283212860432",
    "0.7770281763949076876799656451330563",
]


def test_a_seed_gives_the_same_bytes_for_good() -> None:
    """Invariant 6: pinned, so a new numpy or Python that moves a draw fails here."""
    drawn = standard_draws(2, 2, 7, degrees=5)
    assert drawn == standard_draws(2, 2, 7, degrees=5)
    assert [str(z) for row in drawn.normals for z in row] == PINNED_NORMALS
    assert drawn.scales is not None
    assert [str(s) for s in drawn.scales] == PINNED_SCALES


def test_a_longer_set_begins_with_a_shorter_one() -> None:
    for degrees in (None, 4, 5):
        short = standard_draws(5, 3, 11, degrees=degrees)
        long = standard_draws(9, 3, 11, degrees=degrees)
        assert long.normals[:5] == short.normals
        assert (long.scales or ())[:5] == (short.scales or ())


def test_the_draws_are_standard_normal_and_independent() -> None:
    drawn = np.array(standard_draws(10_000, 3, 1).normals, dtype=float)
    assert kstest(drawn.ravel(), "norm").pvalue > 0.01
    assert np.allclose(np.cov(drawn, rowvar=False), np.eye(3), atol=0.05)


@pytest.mark.parametrize("degrees", [4, 5])
def test_a_scaled_draw_is_a_student_t_of_unit_variance(degrees: int) -> None:
    drawn = standard_draws(10_000, 1, 2, degrees=degrees)
    assert drawn.scales is not None
    values = [float(row[0] * s) for row, s in zip(drawn.normals, drawn.scales, strict=True)]
    law = student(degrees, scale=((degrees - 2) / degrees) ** 0.5)
    assert kstest(values, law.cdf).pvalue > 0.01


def _product(lower: covariance.Matrix) -> list[list[Decimal]]:
    with localcontext(PORTABLE_CONTEXT):
        return [
            [sum((a * b for a, b in zip(x, y, strict=True)), D(0)) for y in lower]
            for x in lower
        ]


def test_the_cholesky_factor_multiplies_back() -> None:
    matrix = covariance.sample(_returns(5, 60, 6))
    lower = covariance.cholesky(matrix)
    assert all(lower[i][j] == 0 for i in range(6) for j in range(i + 1, 6))
    for got, want in zip(_product(lower), matrix, strict=True):
        assert all(abs(a - b) < D("1E-30") for a, b in zip(got, want, strict=True))


def test_a_singular_covariance_has_a_factor() -> None:
    """A holding that is the sum of two others, and one that never moves."""
    rows = tuple((a, b, a + b, D(0)) for a, b in _returns(6, 40, 2))
    matrix = covariance.sample(rows)
    for got, want in zip(_product(covariance.cholesky(matrix)), matrix, strict=True):
        assert all(abs(a - b) < D("1E-14") for a, b in zip(got, want, strict=True))


def test_what_is_not_a_covariance_has_no_factor() -> None:
    for matrix in (((D(1), D(2)), (D(2), D(1))), ((D(0), D(1)), (D(1), D(1)))):
        with pytest.raises(ValueError, match="pivot"):
            covariance.cholesky(matrix)
