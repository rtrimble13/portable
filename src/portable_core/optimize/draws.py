"""Seeded standard normal and Student-t draws, in ``Decimal``. ADR 0067 §9, phase 2.

`po`'s Monte Carlo scenarios are numpy's ``multivariate_normal``, which
factors the covariance in LAPACK, so their last digits can follow the CPU
(ADR 0061, "As built: the golden files and the CPU"). `risky` reports what it
draws, so its draws are ``Decimal`` from the first step: numpy's PCG64 gives
whole numbers, whose sequence for a seed numpy guarantees, and everything
after them is ``Decimal`` arithmetic, rounded the same way on every machine.

* A normal pair is Marsaglia's polar method, the point accepted or refused by
  comparing whole numbers, so no rounding decides which draws are kept.
* A Student-t scenario is a normal one, every asset of it scaled by one
  ``sqrt((v - 2) / chi2_v)``: the multivariate t, whose assets fall together,
  at the variance the covariance states.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Final

import numpy as np

from portable_core.decimals import PORTABLE_CONTEXT

__all__ = ["GENERATOR", "StandardDraws", "standard_draws"]

GENERATOR: Final = "PCG64"

_WORD: Final = 2**64

#: How many raw words are read from the generator at a time.
_CHUNK: Final = 65536


@dataclass(frozen=True, slots=True)
class StandardDraws:
    """One row of independent standard normals per scenario, and its scale.

    ``scales`` holds one factor per scenario for a Student-t, and is None for
    a normal, whose every factor is one.
    """

    normals: tuple[tuple[Decimal, ...], ...]
    scales: tuple[Decimal, ...] | None


def _words(seed: int) -> Iterator[int]:
    generator = np.random.PCG64(seed)
    while True:
        yield from generator.random_raw(_CHUNK).tolist()


def _normals(words: Iterator[int]) -> Iterator[Decimal]:
    """Marsaglia's polar method, over odd whole numbers either side of zero."""
    unit = Decimal(_WORD)
    square = unit * unit
    while True:
        x = 2 * next(words) + 1 - _WORD
        y = 2 * next(words) + 1 - _WORD
        within = x * x + y * y  # Never zero: both are odd.
        if within >= _WORD * _WORD:
            continue
        s = Decimal(within) / square
        factor = (-2 * s.ln() / s).sqrt() / unit
        yield x * factor
        yield y * factor


def _chi_squared(degrees: int, words: Iterator[int], normals: Iterator[Decimal]) -> Decimal:
    """Two degrees are ``-2 ln(u)``, so a product of uniforms gives every pair at once."""
    product = Decimal(1)
    twice = Decimal(2 * _WORD)
    for _ in range(degrees // 2):
        product *= (2 * next(words) + 1) / twice
    total = -2 * product.ln()
    if degrees % 2:
        total += next(normals) ** 2
    return total


def standard_draws(
    scenarios: int, assets: int, seed: int, *, degrees: int | None = None
) -> StandardDraws:
    """*scenarios* rows of *assets* standard normals from *seed*, scaled for a t if asked.

    A row is drawn whole before the next, so a longer set begins with a
    shorter one of the same seed.
    """
    if scenarios < 1 or assets < 1 or seed < 0:
        raise ValueError(f"{scenarios} scenarios of {assets} assets from seed {seed}")
    words = _words(seed)
    rows = []
    scales = []
    with localcontext(PORTABLE_CONTEXT):
        normals = _normals(words)
        for _ in range(scenarios):
            rows.append(tuple(next(normals) for _ in range(assets)))
            if degrees is not None:
                scales.append(((degrees - 2) / _chi_squared(degrees, words, normals)).sqrt())
    return StandardDraws(tuple(rows), None if degrees is None else tuple(scales))
