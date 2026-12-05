"""`Decimal` into the solver's arrays, and weights back out. ADR 0057 §6.

The only conversions between `Decimal` and binary floating point in
`portable`. Each is explicit, and each line that makes one carries the no-float
rule's marker with its reason: this package is outside the money-critical
list on purpose, and it is the only one.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Final

import numpy as np
from numpy.typing import NDArray

from portable_core.decimals import quantize_weight
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT

__all__ = ["Array", "to_covariance", "to_vector", "weights_from"]

#: The solver's array type, and the reason this package exists.
Array = NDArray[np.float64]  # no-float: allow -- the solver's own array type

#: The most negative eigenvalue, relative to the largest, still read as zero:
#: a covariance computed in floating point is positive semi-definite only to
#: rounding. Anything below it is refused, never repaired (ADR 0057 §3).
PSD_TOLERANCE: Final = Decimal("1E-12")


def _float(value: Decimal, *, what: str) -> float:  # no-float: allow -- the conversion
    if not value.is_finite():
        raise ValidationError(
            f"{what} holds {value}, which no solver can be given",
            code=E_OPT_INPUT,
            remedy="Every input to an optimization is a finite number.",
            value=str(value),
        )
    # Through the string, so the conversion is the one a reader would make.
    return float(str(value))  # no-float: allow -- the solver's input, converted once


def to_vector(values: Sequence[Decimal], *, what: str) -> Array:
    """*values* as a one-dimensional array, each checked and converted once."""
    return np.array(
        [_float(v, what=what) for v in values],
        dtype=np.float64,  # no-float: allow -- the solver's own array type
    )


def to_covariance(rows: Sequence[Sequence[Decimal]], *, what: str = "the covariance") -> Array:
    """A covariance matrix, refused unless square, symmetric and positive semi-definite.

    Symmetry is checked exactly, in `Decimal`, before any conversion. Positive
    semi-definiteness is checked on the converted matrix, to
    :data:`PSD_TOLERANCE` of its largest eigenvalue. A matrix that fails either
    is refused with its reason: a repaired matrix would give a confident
    allocation from data that did not support one.
    """
    size = len(rows)
    if size == 0 or any(len(row) != size for row in rows):
        raise ValidationError(
            f"{what} is not square: {size} rows of lengths "
            f"{sorted({len(row) for row in rows})}",
            code=E_OPT_INPUT,
            remedy="A covariance has one row and one column per asset.",
        )
    for i in range(size):
        for j in range(i + 1, size):
            if rows[i][j] != rows[j][i]:
                raise ValidationError(
                    f"{what} is not symmetric: entry ({i}, {j}) is {rows[i][j]} and "
                    f"({j}, {i}) is {rows[j][i]}",
                    code=E_OPT_INPUT,
                    remedy="A covariance is symmetric. Nothing averages the two halves.",
                )
    matrix = np.array(
        [[_float(v, what=what) for v in row] for row in rows],
        dtype=np.float64,  # no-float: allow -- the solver's own array type
    )
    eigenvalues = np.linalg.eigvalsh(matrix)
    largest = Decimal(repr(float(np.max(np.abs(eigenvalues)))))  # no-float: allow -- a check
    smallest = Decimal(repr(float(np.min(eigenvalues))))  # no-float: allow -- a check
    if smallest < -PSD_TOLERANCE * max(largest, Decimal(1)):
        raise ValidationError(
            f"{what} is not positive semi-definite: its smallest eigenvalue is {smallest}",
            code=E_OPT_INPUT,
            remedy=(
                "A covariance estimated from ragged or pairwise data can fail this. "
                "It is refused, never repaired: estimate it from a common window."
            ),
            smallest_eigenvalue=str(smallest),
        )
    return matrix


def weights_from(values: Array, *, what: str = "a weight") -> tuple[Decimal, ...]:
    """The solver's weights as `Decimal`, at the 1e-10 boundary. ADR 0057 §6.

    Each value is converted exactly, then rounded once. A non-finite value is
    refused: it means the solve did not produce what it claims.
    """
    out: list[Decimal] = []
    for value in np.asarray(values).ravel():
        number = float(value)  # no-float: allow -- read from the solver, converted once
        exact = Decimal(number)
        if not exact.is_finite():
            raise ValidationError(
                f"{what} came back from the solver as {number!r}",
                code=E_OPT_INPUT,
                remedy="A solve that returns a non-finite weight is not reported.",
            )
        out.append(quantize_weight(exact))
    return tuple(out)
