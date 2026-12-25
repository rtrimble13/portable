"""The covariance estimators, in ``Decimal``. ADR 0067 §3.

Sample, Ledoit-Wolf, OAS and EWMA, each a closed form of sums, products and
quotients, computed in :data:`~portable_core.decimals.PORTABLE_CONTEXT` from
returns already held as ``Decimal``. Nothing here is a float and nothing is
summed by BLAS, so the same returns give the same bytes on every CPU, which a
covariance from ``xc.T @ xc`` does not (ADR 0061, "As built: the golden files
and the CPU").

These are the estimators :func:`portable_core.optimize.estimate.estimate_covariance`
computes for `po` and `risky` alike (#21). Ledoit-Wolf and OAS are
scikit-learn's, written out with ``assume_centered=False``, as
:func:`~portable_core.optimize.estimate.ledoit_wolf` and
:func:`~portable_core.optimize.estimate.oas` write them for numpy; a test holds
each pair together. The numpy forms remain only for resampling's draws, which
are floats from a generator (ADR 0061, #90 part 3b).

Each function takes the observations as rows (one a period) and returns the
per-period covariance, unannualized, with what the method found on the way.
:func:`cholesky` factors one, for `risky`'s Monte Carlo draws.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, localcontext

from portable_core.decimals import PORTABLE_CONTEXT

__all__ = ["Matrix", "cholesky", "ewma", "ledoit_wolf", "oas", "sample", "sample_pair"]

#: A square matrix, by rows.
Matrix = tuple[tuple[Decimal, ...], ...]

_ZERO = Decimal(0)
_ONE = Decimal(1)

#: A pivot this small beside its own variance is zero: the asset is a
#: combination of those before it, and rounding is all that is left.
_NO_PIVOT = Decimal("1E-24")


def _shape(rows: Sequence[Sequence[Decimal]]) -> tuple[int, int]:
    n = len(rows)
    if n == 0:
        raise ValueError("a covariance needs at least one observation")
    p = len(rows[0])
    if p == 0 or any(len(row) != p for row in rows):
        raise ValueError("every observation holds the same assets, one at least")
    return n, p


def _centered(rows: Sequence[Sequence[Decimal]], n: int, p: int) -> list[list[Decimal]]:
    means = [sum((row[j] for row in rows), _ZERO) / n for j in range(p)]
    return [[row[j] - means[j] for j in range(p)] for row in rows]


def _cross(xc: Sequence[Sequence[Decimal]], p: int) -> list[list[Decimal]]:
    """``xc' xc``, the upper triangle computed and mirrored, so exactly symmetric."""
    columns = [[row[j] for row in xc] for j in range(p)]
    out = [[_ZERO] * p for _ in range(p)]
    for i in range(p):
        ci = columns[i]
        for j in range(i, p):
            cj = columns[j]
            total = sum((a * b for a, b in zip(ci, cj, strict=True)), _ZERO)
            out[i][j] = out[j][i] = total
    return out


def _frozen(matrix: Sequence[Sequence[Decimal]]) -> Matrix:
    return tuple(tuple(row) for row in matrix)


def _shrunk(
    emp: Sequence[Sequence[Decimal]], shrinkage: Decimal, mu: Decimal, p: int
) -> Matrix:
    keep = _ONE - shrinkage
    return tuple(
        tuple(keep * emp[i][j] + (shrinkage * mu if i == j else _ZERO) for j in range(p))
        for i in range(p)
    )


def sample(rows: Sequence[Sequence[Decimal]]) -> Matrix:
    """The unbiased sample covariance: deviations from the mean, over n - 1."""
    with localcontext(PORTABLE_CONTEXT):
        n, p = _shape(rows)
        if n < 2:
            raise ValueError("a sample covariance needs two observations")
        cross = _cross(_centered(rows, n, p), p)
        divisor = Decimal(n - 1)
        return _frozen([[value / divisor for value in row] for row in cross])


def sample_pair(a: Sequence[Decimal], b: Sequence[Decimal]) -> Decimal:
    """The sample covariance of two series over the same periods, over n - 1."""
    with localcontext(PORTABLE_CONTEXT):
        n = len(a)
        if n < 2 or len(b) != n:
            raise ValueError("a pair's covariance needs two common observations")
        mean_a = sum(a, _ZERO) / n
        mean_b = sum(b, _ZERO) / n
        total = sum(((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True)), _ZERO)
        return total / Decimal(n - 1)


_Rows = list[list[Decimal]]


def _empirical(rows: Sequence[Sequence[Decimal]]) -> tuple[_Rows, _Rows, int, int]:
    n, p = _shape(rows)
    xc = _centered(rows, n, p)
    emp = [[value / n for value in row] for row in _cross(xc, p)]
    return xc, emp, n, p


def ledoit_wolf(rows: Sequence[Sequence[Decimal]]) -> tuple[Matrix, Decimal]:
    """Ledoit-Wolf shrinkage toward mu x I, and its intensity, capped at 1.

    scikit-learn's ``ledoit_wolf`` with ``assume_centered=False``: the
    empirical covariance divides by n.
    """
    with localcontext(PORTABLE_CONTEXT):
        xc, emp, n, p = _empirical(rows)
        trace = sum((emp[i][i] for i in range(p)), _ZERO)
        mu = trace / p
        # sum((x2' x2)_ij) / n, with x2 = xc ** 2: each row's sum of squares, squared.
        beta_ = sum((sum((v * v for v in row), _ZERO) ** 2 for row in xc), _ZERO) / n
        # sum((xc' xc) ** 2) / n ** 2 = sum(emp ** 2).
        delta_ = sum((v * v for row in emp for v in row), _ZERO)
        beta = (beta_ - delta_) / (p * n)
        delta = (delta_ - 2 * mu * trace + p * mu * mu) / p
        beta = min(beta, delta)
        shrinkage = _ZERO if beta == 0 else beta / delta
        return _shrunk(emp, shrinkage, mu, p), shrinkage


def oas(rows: Sequence[Sequence[Decimal]]) -> tuple[Matrix, Decimal]:
    """Oracle approximating shrinkage toward mu x I, and its intensity.

    scikit-learn's ``oas`` (1.3 and later) with ``assume_centered=False``.
    """
    with localcontext(PORTABLE_CONTEXT):
        _, emp, n, p = _empirical(rows)
        alpha = sum((v * v for row in emp for v in row), _ZERO) / (p * p)
        mu = sum((emp[i][i] for i in range(p)), _ZERO) / p
        mu_squared = mu * mu
        numerator = alpha + mu_squared
        denominator = (n + 1) * (alpha - mu_squared / p)
        shrinkage = _ONE if denominator == 0 else min(numerator / denominator, _ONE)
        return _shrunk(emp, shrinkage, mu, p), shrinkage


def ewma(rows: Sequence[Sequence[Decimal]], lam: Decimal) -> Matrix:
    """Weights lambda^(n-1-t), summing to 1; deviations from the weighted mean."""
    with localcontext(PORTABLE_CONTEXT):
        n, p = _shape(rows)
        raw = [lam ** (n - 1 - t) for t in range(n)]
        total = sum(raw, _ZERO)
        weights = [w / total for w in raw]
        means = [
            sum((w * row[j] for w, row in zip(weights, rows, strict=True)), _ZERO)
            for j in range(p)
        ]
        dev = [[row[j] - means[j] for j in range(p)] for row in rows]
        out = [[_ZERO] * p for _ in range(p)]
        for i in range(p):
            for j in range(i, p):
                value = sum((w * d[i] * d[j] for w, d in zip(weights, dev, strict=True)), _ZERO)
                out[i][j] = out[j][i] = value
        return _frozen(out)


def cholesky(matrix: Matrix) -> Matrix:
    """The lower-triangular ``L`` with ``L L' = matrix``.

    A singular covariance, one asset a combination of others, has a zero
    pivot: its column is zero, and what the others leave of it is rounding.

    Raises:
        ValueError: when a pivot is below zero past rounding, or a zero one
            leaves a covariance unexplained: *matrix* is not a covariance.
    """
    size = len(matrix)
    lower = [[_ZERO] * size for _ in range(size)]
    with localcontext(PORTABLE_CONTEXT):
        for j in range(size):
            row = lower[j]
            variance = matrix[j][j]
            pivot = variance - sum((v * v for v in row[:j]), _ZERO)
            rounding = _NO_PIVOT * variance
            if variance < 0 or pivot < -rounding:
                raise ValueError(f"pivot {j} is {pivot}: not positive semi-definite")
            root = _ZERO if pivot <= rounding else pivot.sqrt()
            row[j] = root
            for i in range(j + 1, size):
                left = matrix[i][j] - sum(
                    (a * b for a, b in zip(lower[i][:j], row[:j], strict=True)), _ZERO
                )
                if root != 0:
                    lower[i][j] = left / root
                elif left * left > 4 * _NO_PIVOT * variance * matrix[i][i]:
                    raise ValueError(f"pivot {j} is zero with {left} left in row {i}")
        return _frozen(lower)
