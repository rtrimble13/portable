"""Black-Litterman: the posterior against three independent references. Issue #90, part 3.

* **A closed form in exact fractions.** The code computes He and Litterman's
  form, ``pi + tau Sigma P' (P tau Sigma P' + Omega)^-1 (Q - P pi)``. The
  test computes the other textbook form, the precision-weighted mean
  ``[(tau Sigma)^-1 + P' Omega^-1 P]^-1 [(tau Sigma)^-1 pi + P' Omega^-1 Q]``,
  and ``Sigma + [(tau Sigma)^-1 + P' Omega^-1 P]^-1``, in ``Fraction``, with
  its own elimination. The two agree to 1e-26, the ``Decimal`` context's
  reach after its arithmetic.
* **Idzorek's own search.** A view's confidence ``c`` sets the variance
  that tilts the view's unconstrained portfolio ``c`` of the way to where a
  certain view takes it. The test finds that variance by searching for it,
  as Idzorek did, and the closed form the code uses agrees to 1e-6.
* **skfolio's** ``BlackLitterman``, on the covariance and equilibrium it
  estimated itself, for absolute and relative views, with and without
  confidences, to 1e-12.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction
from typing import Any

import numpy as np
import pytest
from scipy.optimize import minimize_scalar

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.black_litterman import (
    HE_LITTERMAN,
    IDZOREK,
    Posterior,
    View,
    ViewKind,
    black_litterman,
)
from portable_core.optimize.estimate import (
    CovarianceEstimate,
    History,
    Provenance,
    ReturnsMethod,
)

pytestmark = pytest.mark.unit

ON = date(2025, 12, 31)
ASSETS = ("A", "B", "C")
#: Annualized, positive definite, in exact decimals.
SIGMA = (
    (D("0.0400"), D("0.0120"), D("0.0060")),
    (D("0.0120"), D("0.0225"), D("0.0045")),
    (D("0.0060"), D("0.0045"), D("0.0100")),
)
WEIGHTS = {"A": D("0.5"), "B": D("0.3"), "C": D("0.2")}
DELTA = D("2.5")
TAU = D("0.05")
MONTHS = tuple(date(2025, m, 28) for m in range(1, 13))


def _history(assets: Sequence[str] = ASSETS, riskless: frozenset[str] = frozenset()) -> History:
    return History(
        source="test",
        assets=tuple(assets),
        months=MONTHS,
        returns={a: {m: D("0.01") for m in MONTHS} for a in assets if a not in riskless},
        riskless=riskless,
    )


def _covariance(matrix: Sequence[Sequence[D]] = SIGMA, assets: Sequence[str] = ASSETS) -> Any:
    return CovarianceEstimate(
        assets=tuple(assets),
        matrix=tuple(tuple(row) for row in matrix),
        provenance=Provenance(
            source="test", method="sample", parameters=(), months=MONTHS, input_hash="0" * 64
        ),
        coverage=(),
        short=(),
    )


def _absolute(asset: str, value: str, confidence: str | None = None) -> View:
    return View(
        kind=ViewKind.ABSOLUTE,
        weights=((asset, D(1)),),
        value=D(value),
        confidence=None if confidence is None else D(confidence),
        source="the owner",
        on=date(2025, 12, 1),
    )


def _relative(
    weights: Sequence[tuple[str, str]], value: str, confidence: str | None = None
) -> View:
    return View(
        kind=ViewKind.RELATIVE,
        weights=tuple((a, D(w)) for a, w in weights),
        value=D(value),
        confidence=None if confidence is None else D(confidence),
        source="the owner",
        on=date(2025, 12, 1),
    )


def _posterior(views: Sequence[View], tau: D | None = TAU, **kwargs: Any) -> Posterior:
    return black_litterman(
        kwargs.pop("history", _history()),
        kwargs.pop("covariance", _covariance()),
        weights=kwargs.pop("weights", WEIGHTS),
        risk_aversion=DELTA,
        views=views,
        tau=tau,
        on=ON,
        prior_source="test weights",
        views_source="test views",
        **kwargs,
    )


# ── exact fractions ──────────────────────────────────────────────────────────


def _f(x: D) -> Fraction:
    return Fraction(x)


def _inverse(m: list[list[Fraction]]) -> list[list[Fraction]]:
    n = len(m)
    a = [row[:] + [Fraction(int(i == j)) for j in range(n)] for i, row in enumerate(m)]
    for c in range(n):
        p = next(r for r in range(c, n) if a[r][c] != 0)
        a[c], a[p] = a[p], a[c]
        lead = a[c][c]
        a[c] = [v / lead for v in a[c]]
        for r in range(n):
            if r != c:
                f = a[r][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c], strict=True)]
    return [row[n:] for row in a]


def _mul(a: list[list[Fraction]], b: list[list[Fraction]]) -> list[list[Fraction]]:
    inner = range(len(b))
    return [
        [sum((a[i][k] * b[k][j] for k in inner), Fraction(0)) for j in range(len(b[0]))]
        for i in range(len(a))
    ]


def _t(a: list[list[Fraction]]) -> list[list[Fraction]]:
    return [list(col) for col in zip(*a, strict=True)]


def _precision_form(
    views: Sequence[View], omegas: Sequence[Fraction]
) -> tuple[list[Fraction], list[list[Fraction]]]:
    """The posterior as the precision-weighted mean of the prior and the views."""
    sigma = [[_f(v) for v in row] for row in SIGMA]
    w = [[_f(WEIGHTS[a])] for a in ASSETS]
    pi = [[_f(DELTA) * x[0]] for x in _mul(sigma, w)]
    tau = _f(TAU)
    p = [[_f(dict(v.weights).get(a, D(0))) for a in ASSETS] for v in views]
    q = [[_f(v.value)] for v in views]
    prior_precision = _inverse([[tau * x for x in row] for row in sigma])
    omega_inverse = [
        [1 / omegas[i] if i == j else Fraction(0) for j in range(len(views))]
        for i in range(len(views))
    ]
    pt_oi = _mul(_t(p), omega_inverse)
    precision = [
        [prior_precision[i][j] + _mul(pt_oi, p)[i][j] for j in range(3)] for i in range(3)
    ]
    m = _inverse(precision)
    rhs = [[_mul(prior_precision, pi)[i][0] + _mul(pt_oi, q)[i][0]] for i in range(3)]
    mu = [row[0] for row in _mul(m, rhs)]
    sigma_bl = [[sigma[i][j] + m[i][j] for j in range(3)] for i in range(3)]
    return mu, sigma_bl


@pytest.mark.parametrize(
    "views",
    [
        [_absolute("A", "0.06")],
        [_absolute("A", "0.06"), _relative([("B", "1"), ("C", "-1")], "0.02")],
        [
            _absolute("A", "0.06", "0.4"),
            _relative([("B", "0.5"), ("C", "0.5"), ("A", "-1")], "-0.01", "0.75"),
        ],
    ],
    ids=["one absolute", "absolute and relative", "with Idzorek confidences"],
)
def test_the_posterior_equals_a_closed_form_in_exact_fractions(views: list[View]) -> None:
    found = _posterior(views)
    omegas = [_f(line.omega) for line in found.lines]
    mu, sigma_bl = _precision_form(views, omegas)
    for ours, exact in zip(found.expected.values, mu, strict=True):
        assert abs(_f(ours) - exact) <= Fraction(1, 10**26)
    for ours_row, exact_row in zip(found.covariance.matrix, sigma_bl, strict=True):
        for value, exact in zip(ours_row, exact_row, strict=True):
            assert abs(_f(value) - exact) <= Fraction(1, 10**26)


def test_the_omegas_are_he_litterman_s_or_idzorek_s_view_by_view() -> None:
    """He and Litterman: tau p Sigma p'. Idzorek at c: (1 - c) / c times that."""
    views = [_absolute("A", "0.06"), _absolute("B", "0.04", "0.25")]
    found = _posterior(views)
    first, second = found.lines
    assert (first.method, first.omega) == (HE_LITTERMAN, TAU * D("0.0400"))
    assert second.method == IDZOREK
    assert second.omega == D(3) * TAU * D("0.0225")


def test_a_view_held_with_certainty_is_met_exactly() -> None:
    """At a confidence of 1, omega is 0 and the posterior gives the view's portfolio its q."""
    view = _relative([("A", "1"), ("C", "-1")], "0.03", "1")
    (line,) = _posterior([view]).lines
    assert line.omega == 0
    assert abs(line.posterior - D("0.03")) <= D("1E-30")


def test_the_prior_and_the_posterior_of_each_view_are_reported() -> None:
    found = _posterior([_absolute("A", "0.08")])
    (line,) = found.lines
    assert (
        line.prior
        == found.equilibrium.of("A")
        == DELTA * (D("0.0400") * D("0.5") + D("0.0120") * D("0.3") + D("0.0060") * D("0.2"))
    )
    assert line.prior < line.posterior < D("0.08")


def test_tau_defaults_to_one_over_the_months_and_says_so() -> None:
    found = _posterior([_absolute("A", "0.06")], tau=None)
    with localcontext(PORTABLE_CONTEXT):
        assert (found.tau, found.tau_default) == (D(1) / 12, True)
    assert ("tau_default", "true") in found.expected.provenance.parameters
    assert found.expected.provenance.method == str(ReturnsMethod.BLACK_LITTERMAN)
    assert _posterior([_absolute("A", "0.06")]).tau_default is False


def test_a_riskless_asset_keeps_a_return_of_zero_and_no_variance() -> None:
    assets = ("A", "B", "CASH")
    matrix = (
        (D("0.04"), D("0.012"), D(0)),
        (D("0.012"), D("0.0225"), D(0)),
        (D(0), D(0), D(0)),
    )
    found = black_litterman(
        _history(assets, frozenset({"CASH"})),
        _covariance(matrix, assets),
        weights={"A": D("0.6"), "B": D("0.3"), "CASH": D("0.1")},
        risk_aversion=DELTA,
        views=[_absolute("A", "0.07")],
        tau=TAU,
        on=ON,
        prior_source="t",
        views_source="t",
    )
    assert found.expected.of("CASH") == 0
    assert all(v == 0 for v in found.covariance.matrix[2])


# ── Idzorek's own search ─────────────────────────────────────────────────────


@pytest.mark.parametrize("confidence", ["0.1", "0.5", "0.9"])
def test_idzorek_s_closed_form_is_his_search_s_answer(confidence: str) -> None:
    """Idzorek: find omega so the view's unconstrained weights move c of the way."""
    sigma = np.array([[float(v) for v in row] for row in SIGMA])
    w_mkt = np.array([float(WEIGHTS[a]) for a in ASSETS])
    delta, tau = float(DELTA), float(TAU)
    pi = delta * sigma @ w_mkt
    p = np.array([[0.0, 1.0, -1.0]])
    q = np.array([0.02])

    def weights(omega: float) -> Any:
        a = tau * p @ sigma @ p.T + omega
        mu = pi + tau * sigma @ p.T @ np.linalg.solve(a, q - p @ pi)
        return np.linalg.solve(delta * sigma, mu)

    certain = weights(0.0)
    target = w_mkt + float(confidence) * (certain - w_mkt)
    searched = minimize_scalar(
        lambda log_omega: float(np.sum((weights(np.exp(log_omega)) - target) ** 2)),
        bounds=(-30, 5),
        method="bounded",
        options={"xatol": 1e-12},
    )
    (line,) = _posterior([_relative([("B", "1"), ("C", "-1")], "0.02", confidence)]).lines
    assert float(line.omega) == pytest.approx(np.exp(searched.x), rel=1e-6)


# ── skfolio ──────────────────────────────────────────────────────────────────


def _returns() -> Any:
    rng = np.random.default_rng(5)
    loading = rng.normal(size=(4, 4)) * 0.03
    covariance = loading @ loading.T + np.diag(rng.uniform(1e-4, 9e-4, 4))
    return rng.multivariate_normal(np.full(4, 0.006), covariance, size=60)


@pytest.mark.parametrize(
    ("ours", "theirs", "confidences"),
    [
        ([_absolute("W", "0.01")], ["W == 0.01"], None),
        (
            [_absolute("W", "0.01"), _relative([("X", "1"), ("Y", "-1")], "0.004")],
            ["W == 0.01", "X - Y == 0.004"],
            None,
        ),
        (
            [
                _absolute("W", "0.01", "0.3"),
                _relative([("X", "1"), ("Z", "-1")], "-0.002", "0.8"),
            ],
            ["W == 0.01", "X - Z == -0.002"],
            [0.3, 0.8],
        ),
    ],
    ids=["absolute", "absolute and relative", "Idzorek"],
)
def test_the_posterior_matches_skfolio(
    ours: list[View], theirs: list[str], confidences: list[float] | None
) -> None:
    """On skfolio's own covariance and equilibrium, in its monthly units."""
    from skfolio.moments import EquilibriumMu
    from skfolio.prior import BlackLitterman, EmpiricalPrior

    assets = ("W", "X", "Y", "Z")
    weights = {"W": D("0.4"), "X": D("0.3"), "Y": D("0.2"), "Z": D("0.1")}
    model = BlackLitterman(
        views=theirs,
        prior_estimator=EmpiricalPrior(
            mu_estimator=EquilibriumMu(
                risk_aversion=float(DELTA),
                weights=np.array([float(weights[a]) for a in assets]),
            )
        ),
        tau=float(TAU),
        view_confidences=confidences,
        # The assets are named by a group of one each, so no DataFrame is needed.
        groups=[list(assets)],
    ).fit(_returns())
    prior = model.prior_estimator_.return_distribution_.covariance
    matrix = [[D(repr(float(prior[min(i, j), max(i, j)]))) for j in range(4)] for i in range(4)]
    found = _posterior(
        ours,
        history=_history(assets),
        covariance=_covariance(matrix, assets),
        weights=weights,
    )
    posterior = model.return_distribution_
    ours_mu = np.array([float(v) for v in found.expected.values])
    assert np.max(np.abs(ours_mu - posterior.mu)) < 1e-12
    ours_sigma = np.array([[float(v) for v in row] for row in found.covariance.matrix])
    assert np.max(np.abs(ours_sigma - posterior.covariance)) < 1e-12


# ── refusals ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("views", "match"),
    [
        ([], "with no views"),
        ([_absolute("Q", "0.05")], "which the book does not hold"),
        ([_relative([("A", "1"), ("B", "-0.5")], "0.01")], "is relative"),
        ([_relative([("A", "1"), ("A", "-1")], "0.01")], "or one twice"),
        (
            [View(ViewKind.ABSOLUTE, (("A", D("0.5")),), D("0.05"), None, "x", ON)],
            "at a weight of 1",
        ),
        ([_absolute("A", "0.05", "0")], "outside (0, 1]"),
        ([_absolute("A", "0.05", "1.5")], "outside (0, 1]"),
        (
            [View(ViewKind.ABSOLUTE, (("A", D(1)),), D("0.05"), None, "x", date(2026, 1, 2))],
            "after the date",
        ),
        ([View(ViewKind.ABSOLUTE, (("A", D(1)),), D("0.05"), None, " ", ON)], "no source"),
        (
            [_absolute("A", "0.05", "1"), _absolute("A", "0.06", "1")],
            "the views cannot be told apart",
        ),
    ],
)
def test_a_view_that_cannot_be_applied_is_refused(views: list[View], match: str) -> None:
    with pytest.raises(ValidationError) as refused:
        _posterior(views)
    assert refused.value.code == E_OPT_INPUT
    assert match in refused.value.message


def test_a_view_on_a_riskless_asset_is_refused() -> None:
    assets = ("A", "CASH")
    with pytest.raises(ValidationError) as refused:
        black_litterman(
            _history(assets, frozenset({"CASH"})),
            _covariance(((D("0.04"), D(0)), (D(0), D(0))), assets),
            weights={"A": D("0.9"), "CASH": D("0.1")},
            risk_aversion=DELTA,
            views=[_absolute("CASH", "0.01")],
            tau=TAU,
            on=ON,
            prior_source="t",
            views_source="t",
        )
    assert "riskless" in refused.value.message


def test_a_tau_that_is_not_positive_is_refused() -> None:
    with pytest.raises(ValidationError) as refused:
        _posterior([_absolute("A", "0.06")], tau=D(0))
    assert "not positive" in refused.value.message


def test_the_estimator_refuses_black_litterman_and_names_where_it_is_computed() -> None:
    from portable_core.optimize.estimate import expected_returns

    with pytest.raises(ValidationError) as refused:
        expected_returns(_history(), ReturnsMethod.BLACK_LITTERMAN, covariance=_covariance())
    assert "from views" in refused.value.message
