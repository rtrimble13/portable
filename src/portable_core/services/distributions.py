"""The normal, Student-t and chi-squared distributions, in ``Decimal``. ADR 0067 §3, §5.

What `risky` reads off a distribution: the chi-squared tail its backtest's
p-values are (§6), and the quantile and the mean beyond it that parametric
VaR and CVaR are (phase 2). Nothing here is a float, so each is the same
bytes on every CPU; the tests hold each to scipy.

* The normal's tail is the complementary error function: its series below 6
  and its continued fraction above.
* Student's t takes a whole number of degrees of freedom, for which its tail
  is a finite sum (Abramowitz and Stegun 26.7.3, 26.7.4).
* A quantile is solved by Newton's method from zero. Above the median the
  tail is convex and falling, so every step lands short of the root and none
  passes it: the iteration needs no bracket and no starting guess.
"""

from __future__ import annotations

import decimal
import enum
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT

__all__ = [
    "MAX_DEGREES",
    "MIN_DEGREES",
    "Distribution",
    "UnitTail",
    "chi_squared_tail",
    "normal_quantile",
    "normal_tail",
    "student_t_quantile",
    "student_t_tail",
    "unit_tail",
]

#: The working precision of every logarithm, exponential and tail here.
_WIDE = decimal.Context(prec=60, rounding=decimal.ROUND_HALF_EVEN)
_SERIES = decimal.Context(prec=90, rounding=decimal.ROUND_HALF_EVEN)

#: pi to 100 digits: the error function's normalization needs its square root.
_PI: Final = Decimal(
    "3.141592653589793238462643383279502884197169399375105820974944592307816406286208998628034825342117068"
)

#: A Newton step this small has settled a quantile past the 34 digits reported.
_SETTLED: Final = Decimal("1E-40")

#: Student's t has a variance, and so can be scaled to one, from three degrees up.
MIN_DEGREES: Final = 3

#: Above this a Student-t is the normal in all but name, and its sum is long.
MAX_DEGREES: Final = 1000

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HALF = Decimal("0.5")


class Distribution(enum.StrEnum):
    """The shape a parametric or Monte Carlo VaR gives the returns."""

    NORMAL = "normal"
    STUDENT_T = "student_t"


# ── the error function, and chi-squared ──────────────────────────────────────


def _erfc(z: Decimal) -> Decimal:
    """The complementary error function at ``z >= 0``, to at least 40 digits."""
    if z < 0:
        raise ValueError("the tail is taken at z >= 0 only")
    if z < 6:
        # erf(z) = 2/sqrt(pi) sum (-1)^n z^(2n+1) / (n! (2n+1)). Below 6 the
        # largest term is under 1e15, so 90 digits leave 60 after cancelling,
        # and 1 - erf(6) ~ 2e-17 leaves more than 40.
        with decimal.localcontext(_SERIES):
            square = z * z
            term = z
            total = z
            n = 0
            while True:
                n += 1
                term = -term * square / n
                step = term / (2 * n + 1)
                total += step
                if abs(step) < Decimal("1E-80"):
                    break
            return 1 - 2 * total / _PI.sqrt()
    return _erfc_fraction(z)


def _erfc_fraction(z: Decimal) -> Decimal:
    """``erfc(z) = exp(-z^2)/sqrt(pi) / (z + (1/2)/(z + 1/(z + (3/2)/(z + ...))))``.

    Evaluated from the bottom: at ``z >= 6`` two hundred levels converge far
    past 60 digits, and they agree with the series below 6 to 40 (a test).
    """
    with decimal.localcontext(_WIDE):
        fraction = z
        for k in range(200, 0, -1):
            fraction = z + (Decimal(k) / 2) / fraction
        return (-(z * z)).exp() / _PI.sqrt() / fraction


def chi_squared_tail(statistic: Decimal, degrees: int) -> Decimal:
    """``P(X > statistic)`` for chi-squared *degrees* of freedom, one or two.

    One: ``erfc(sqrt(x / 2))``. Two: ``exp(-x / 2)``.
    """
    if statistic < 0:
        raise ValueError("a likelihood ratio is never below zero")
    with decimal.localcontext(_WIDE):
        if degrees == 1:
            found = _erfc((statistic / 2).sqrt())
        elif degrees == 2:
            found = (-statistic / 2).exp()
        else:
            raise ValueError(f"{degrees} degrees of freedom: only one or two are used here")
    with decimal.localcontext(PORTABLE_CONTEXT):
        return +found


# ── the normal ───────────────────────────────────────────────────────────────


def normal_tail(z: Decimal) -> Decimal:
    """``P(Z > z)`` for a standard normal, at any *z*."""
    with decimal.localcontext(_WIDE):
        if z < 0:
            return 1 - normal_tail(-z)
        return _erfc(z / Decimal(2).sqrt()) / 2


def _normal_density(z: Decimal) -> Decimal:
    with decimal.localcontext(_WIDE):
        return (-(z * z) / 2).exp() / (2 * _PI).sqrt()


# ── Student's t, with whole degrees of freedom ───────────────────────────────


def _require_degrees(degrees: int) -> None:
    if not MIN_DEGREES <= degrees <= MAX_DEGREES:
        raise ValueError(f"{degrees} degrees of freedom: {MIN_DEGREES} to {MAX_DEGREES}")


def _arctangent(x: Decimal) -> Decimal:
    """``atan(x)`` for ``x >= 0``: the argument halved four times, then the series."""
    with decimal.localcontext(_SERIES):
        for _ in range(4):
            x = x / (1 + (1 + x * x).sqrt())
        square = x * x
        power = x
        total = x
        n = 1
        while abs(power) > Decimal("1E-80"):
            power = -power * square
            n += 2
            total += power / n
        return total * 16


def student_t_tail(t: Decimal, degrees: int) -> Decimal:
    """``P(T > t)`` for Student's t with whole *degrees* of freedom, at any *t*.

    With ``cos^2 = v / (v + t^2)``, ``P(|T| <= t)`` is a sum of powers of it:
    ``v / 2`` terms when *degrees* is even, and an arctangent more when odd.
    """
    _require_degrees(degrees)
    if t < 0:
        with decimal.localcontext(_WIDE):
            return 1 - student_t_tail(-t, degrees)
    with decimal.localcontext(_SERIES):
        v = Decimal(degrees)
        cos2 = v / (v + t * t)
        sin = t / (v + t * t).sqrt()
        if degrees % 2 == 0:
            term = total = _ONE
            for k in range(2, degrees, 2):
                term = term * cos2 * (k - 1) / k
                total += term
            within = sin * total
        else:
            term = total = cos2.sqrt()
            for k in range(3, degrees, 2):
                term = term * cos2 * (k - 1) / k
                total += term
            within = 2 / _PI * (_arctangent(t / v.sqrt()) + sin * total)
        return (1 - within) / 2


def _student_t_density(t: Decimal, degrees: int) -> Decimal:
    """``G((v+1)/2) / (sqrt(v pi) G(v/2)) (1 + t^2/v)^(-(v+1)/2)``."""
    with decimal.localcontext(_WIDE):
        v = Decimal(degrees)
        # G((n+1)/2) / G(n/2), from n = 1 or 2 up by its recurrence, (n+1)/n.
        ratio = _PI.sqrt() / 2 if degrees % 2 == 0 else 1 / _PI.sqrt()
        for n in range(2 - degrees % 2, degrees, 2):
            ratio = ratio * (n + 1) / n
        base = (1 + t * t / v).sqrt()
        return ratio / (v * _PI).sqrt() / base ** (degrees + 1)


# ── quantiles ────────────────────────────────────────────────────────────────


def _quantile(
    probability: Decimal,
    tail: Callable[[Decimal], Decimal],
    density: Callable[[Decimal], Decimal],
) -> Decimal:
    """The point a symmetric distribution leaves ``1 - probability`` above."""
    if not _ZERO < probability < _ONE:
        raise ValueError(f"a probability of {probability} is not strictly between 0 and 1")
    with decimal.localcontext(_WIDE):
        if probability < _HALF:
            return -_quantile(1 - probability, tail, density)
        beyond = 1 - probability
        at = _ZERO
        for _ in range(500):
            step = (tail(at) - beyond) / density(at)
            at += step
            if abs(step) < _SETTLED:
                return at
    raise ArithmeticError(f"the quantile at {probability} did not settle")


def normal_quantile(probability: Decimal) -> Decimal:
    return _quantile(probability, normal_tail, _normal_density)


def student_t_quantile(probability: Decimal, degrees: int) -> Decimal:
    _require_degrees(degrees)
    return _quantile(
        probability,
        lambda t: student_t_tail(t, degrees),
        lambda t: _student_t_density(t, degrees),
    )


@dataclass(frozen=True, slots=True)
class UnitTail:
    """The tail of a distribution with mean zero and variance one, at one confidence.

    A loss with mean ``m`` and volatility ``s`` has VaR ``m + s x quantile``
    and CVaR ``m + s x mean_beyond``.
    """

    quantile: Decimal
    mean_beyond: Decimal


@lru_cache(maxsize=64)
def unit_tail(
    distribution: Distribution, confidence: Decimal, degrees: int | None = None
) -> UnitTail:
    """The quantile at *confidence*, and the mean beyond it, at unit variance.

    Student's t has variance ``v / (v - 2)``, so both are scaled by
    ``sqrt((v - 2) / v)``: the covariance keeps the meaning it was estimated
    with, and the degrees of freedom change only the shape.
    """
    if (distribution is Distribution.STUDENT_T) != (degrees is not None):
        raise ValueError("degrees of freedom are stated with a Student-t, and only then")
    with decimal.localcontext(_WIDE):
        if degrees is None:
            quantile = normal_quantile(confidence)
            beyond = _normal_density(quantile) / (1 - confidence)
        else:
            v = Decimal(degrees)
            t = student_t_quantile(confidence, degrees)
            scale = ((v - 2) / v).sqrt()
            quantile = scale * t
            beyond = (
                scale
                * _student_t_density(t, degrees)
                / (1 - confidence)
                * (v + t * t)
                / (v - 1)
            )
    with decimal.localcontext(PORTABLE_CONTEXT):
        return UnitTail(quantile=+quantile, mean_beyond=+beyond)
