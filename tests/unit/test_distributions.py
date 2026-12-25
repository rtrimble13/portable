"""The normal and Student-t distributions in ``Decimal``. ADR 0067 §9; issue #22.

Held to scipy, which nothing `portable` ships computes them with, to values a
printed table gives, and to their own symmetry.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from scipy.integrate import quad
from scipy.stats import norm
from scipy.stats import t as student

from portable_core.services.distributions import (
    Distribution,
    normal_quantile,
    normal_tail,
    student_t_quantile,
    student_t_tail,
    unit_tail,
)

pytestmark = pytest.mark.unit

D = Decimal
LEVELS = ["0.01", "0.4", "0.5", "0.95", "0.975", "0.99", "0.999", "0.999999"]


@pytest.mark.parametrize("level", LEVELS)
def test_the_normal_against_scipy(level: str) -> None:
    found = normal_quantile(D(level))
    assert float(found) == pytest.approx(norm.isf(1 - float(level)), abs=1e-9)
    # The quantile's own tail gives the level back, past what a float can say.
    assert abs(1 - normal_tail(found) - D(level)) < D("1E-38")


@pytest.mark.parametrize("degrees", [3, 4, 5, 6, 29, 30, 999, 1000])
def test_student_t_against_scipy(degrees: int) -> None:
    for level in LEVELS:
        found = student_t_quantile(D(level), degrees)
        assert float(found) == pytest.approx(student.ppf(float(level), degrees), rel=1e-8)
        assert abs(1 - student_t_tail(found, degrees) - D(level)) < D("1E-38")
    for at in ("-2.5", "0", "0.1", "3", "25"):
        assert float(student_t_tail(D(at), degrees)) == pytest.approx(
            student.sf(float(at), degrees), rel=1e-10
        )


def test_the_quantiles_a_printed_table_gives() -> None:
    assert round(normal_quantile(D("0.95")), 6) == D("1.644854")
    assert round(normal_quantile(D("0.99")), 6) == D("2.326348")
    assert round(student_t_quantile(D("0.95"), 5), 3) == D("2.015")
    assert round(student_t_quantile(D("0.99"), 4), 3) == D("3.747")


def test_a_quantile_is_antisymmetric_and_zero_at_the_median() -> None:
    assert normal_quantile(D("0.5")) == 0
    assert normal_quantile(D("0.05")) == normal_quantile(D("0.95")).copy_negate()
    assert student_t_quantile(D("0.05"), 7) == student_t_quantile(D("0.95"), 7).copy_negate()


@pytest.mark.parametrize(
    ("distribution", "degrees"),
    [
        (Distribution.NORMAL, None),
        (Distribution.STUDENT_T, 3),
        (Distribution.STUDENT_T, 5),
        (Distribution.STUDENT_T, 12),
    ],
)
@pytest.mark.parametrize("level", ["0.4", "0.95", "0.99"])
def test_the_mean_beyond_is_the_tails_integral(
    distribution: Distribution, degrees: int | None, level: str
) -> None:
    """CVaR's half, integrated numerically from the density at unit variance."""
    found = unit_tail(distribution, D(level), degrees)
    if degrees is None:
        law = norm()
    else:
        law = student(degrees, scale=((degrees - 2) / degrees) ** 0.5)
        assert law.var() == pytest.approx(1)
    start = law.ppf(float(level))
    assert float(found.quantile) == pytest.approx(start, rel=1e-9)
    total, _ = quad(lambda x: x * law.pdf(x), start, float("inf"), epsabs=1e-12)
    assert float(found.mean_beyond) == pytest.approx(total / (1 - float(level)), rel=1e-6)
    assert found.mean_beyond > found.quantile


def test_a_student_t_approaches_the_normal() -> None:
    normal = unit_tail(Distribution.NORMAL, D("0.99"))
    near = unit_tail(Distribution.STUDENT_T, D("0.99"), 1000)
    heavy = unit_tail(Distribution.STUDENT_T, D("0.99"), 4)
    assert abs(near.quantile - normal.quantile) < D("0.003")
    assert heavy.mean_beyond > near.mean_beyond > normal.mean_beyond


def test_degrees_without_a_variance_are_refused() -> None:
    for degrees in (2, 1001):
        with pytest.raises(ValueError, match="degrees of freedom"):
            student_t_quantile(D("0.95"), degrees)
