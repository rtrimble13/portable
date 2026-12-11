"""Black-Litterman: the He-Litterman posterior, with Idzorek's confidences. Issue #90, part 3.

The prior is the equilibrium, ``pi = delta x Sigma x w``, from stated weights
and a stated delta, excess of the riskless rate. Each view is a portfolio
``p`` and the annualized excess return ``q`` the owner expects of it. With
``P`` the views' portfolios, ``Q`` their returns and ``Omega`` their
variances, the posterior is

* ``mu = pi + tau Sigma P' (P tau Sigma P' + Omega)^-1 (Q - P pi)``, and
* ``Sigma_BL = Sigma + tau Sigma - tau Sigma P' (P tau Sigma P' + Omega)^-1 P tau Sigma``,

He and Litterman's form, which holds with a view at full confidence
(``omega = 0``). ``Sigma_BL`` is ``Sigma`` plus the posterior's own
uncertainty, and it is the risk model the target is solved and measured
under.

A view's variance is He and Litterman's ``tau x p Sigma p'`` unless it
states a confidence ``c`` in (0, 1], when it is Idzorek's: the variance that
tilts the view's own unconstrained portfolio ``c`` of the way from the
prior's to the one a certain view would give. Walters (2014) shows that
variance is exactly ``(1 - c) / c x tau x p Sigma p'``, which is what is
computed; the tests check it against Idzorek's own search.

Everything here is ``Decimal``: the posterior is a figure the owner reads,
not a solver's input, and it is checked in the tests against a closed form
computed in exact fractions.
"""

from __future__ import annotations

import enum
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.errors import ValidationError
from portable_core.errors.kinds import E_OPT_INPUT
from portable_core.optimize.estimate import (
    CovarianceEstimate,
    ExpectedReturns,
    History,
    Provenance,
    ReturnsMethod,
    expected_returns,
)

__all__ = [
    "HE_LITTERMAN",
    "IDZOREK",
    "Posterior",
    "View",
    "ViewKind",
    "ViewLine",
    "black_litterman",
]

#: How each view's variance was set.
IDZOREK: Final = "idzorek"
HE_LITTERMAN: Final = "he_litterman"

#: A pivot this small, beside the largest entry, is a singular system.
_SINGULAR: Final = Decimal("1E-24")


class ViewKind(enum.StrEnum):
    #: One asset's own return.
    ABSOLUTE = "absolute"
    #: One portfolio's return over another: positive weights sum to 1, negative to -1.
    RELATIVE = "relative"


@dataclass(frozen=True, slots=True)
class View:
    """One view: a portfolio, the annualized excess return expected of it, and its standing."""

    kind: ViewKind
    #: The view's portfolio, each asset's weight, in the order stated.
    weights: tuple[tuple[str, Decimal], ...]
    #: Annualized, excess of the riskless rate, as the equilibrium is.
    value: Decimal
    #: Idzorek's confidence in (0, 1]; None for He and Litterman's variance.
    confidence: Decimal | None
    source: str
    on: date


@dataclass(frozen=True, slots=True)
class ViewLine:
    """A view as applied: its variance, and its portfolio's return before and after."""

    number: int
    view: View
    omega: Decimal
    #: :data:`IDZOREK` or :data:`HE_LITTERMAN`.
    method: str
    #: ``p' pi``: what the equilibrium expected of the view's portfolio.
    prior: Decimal
    #: ``p' mu``: what the posterior expects of it.
    posterior: Decimal


@dataclass(frozen=True, slots=True, eq=False)
class Posterior:
    """The equilibrium, the views, and the posterior returns and covariance."""

    equilibrium: ExpectedReturns
    expected: ExpectedReturns
    covariance: CovarianceEstimate
    tau: Decimal
    #: True when no tau was stated and ``1 / observations`` was used.
    tau_default: bool
    risk_aversion: Decimal
    lines: tuple[ViewLine, ...]


def _refuse(message: str, *, remedy: str, **context: object) -> ValidationError:
    return ValidationError(message, code=E_OPT_INPUT, remedy=remedy, **context)


def _checked(view: View, number: int, history: History, on: date) -> None:
    where = f"view {number} ({view.source})"
    if not view.source.strip():
        raise _refuse(f"view {number} names no source", remedy="Say where the view came from.")
    if view.on > on:
        raise _refuse(
            f"{where} is dated {view.on.isoformat()}, after the date {on.isoformat()}",
            remedy="A view is held from its date; one from after the date was not yet held.",
        )
    names = [asset for asset, _ in view.weights]
    if not names or len(set(names)) != len(names):
        raise _refuse(f"{where} names no asset, or one twice", remedy="Name each asset once.")
    for asset in names:
        if asset not in history.assets:
            raise _refuse(
                f"{where} is on {asset}, which the book does not hold",
                remedy="A view is on the book's assets, or the prior's.",
                asset=asset,
            )
        if asset in history.riskless:
            raise _refuse(
                f"{where} is on {asset}, which is riskless",
                remedy="A riskless asset's return is stated, not a view.",
                asset=asset,
            )
    values = [w for _, w in view.weights]
    with localcontext(PORTABLE_CONTEXT):
        if view.kind is ViewKind.ABSOLUTE:
            if values != [Decimal(1)]:
                raise _refuse(
                    f"{where} is absolute, so it is on one asset at a weight of 1",
                    remedy="An absolute view names one asset.",
                )
        else:
            long = sum((w for w in values if w > 0), Decimal(0))
            short = sum((w for w in values if w < 0), Decimal(0))
            if long != 1 or short != -1 or any(w == 0 for w in values):
                raise _refuse(
                    f"{where} is relative, and its weights sum to {long} long and "
                    f"{short} short",
                    remedy="A relative view's positive weights sum to exactly 1 and its "
                    "negative weights to exactly -1: one portfolio over another.",
                )
    if view.confidence is not None and not Decimal(0) < view.confidence <= Decimal(1):
        raise _refuse(
            f"{where} has a confidence of {view.confidence}, outside (0, 1]",
            remedy="Idzorek's confidence is a fraction above 0 and at most 1. Leave it out "
            "for He and Litterman's variance; a view held with none is left out.",
        )


def _solve(a: list[list[Decimal]], b: list[list[Decimal]]) -> list[list[Decimal]]:
    """``a^-1 b`` by Gauss-Jordan elimination with partial pivoting, in ``Decimal``."""
    size = len(a)
    columns = len(b[0])
    m = [list(a[i]) + list(b[i]) for i in range(size)]
    scale = max((abs(v) for row in a for v in row), default=Decimal(0))
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(m[r][col]))
        if scale == 0 or abs(m[pivot][col]) <= scale * _SINGULAR:
            raise _refuse(
                "the views cannot be told apart: P tau Sigma P' + Omega is singular",
                remedy="Two views at full confidence on the same mix of assets, or views "
                "whose portfolios are combinations of one another, leave no unique "
                "posterior. Drop one, or state a confidence below 1.",
            )
        m[col], m[pivot] = m[pivot], m[col]
        lead = m[col][col]
        m[col] = [v / lead for v in m[col]]
        for r in range(size):
            if r != col and m[r][col] != 0:
                factor = m[r][col]
                m[r] = [v - factor * p for v, p in zip(m[r], m[col], strict=True)]
    return [row[size : size + columns] for row in m]


def _canonical(views: Sequence[View]) -> str:
    return "\n".join(
        f"{v.kind}|{','.join(f'{a}={w}' for a, w in v.weights)}|{v.value}|"
        f"{'' if v.confidence is None else v.confidence}|{v.source}|{v.on.isoformat()}"
        for v in views
    )


def black_litterman(
    history: History,
    covariance: CovarianceEstimate,
    *,
    weights: Mapping[str, Decimal],
    risk_aversion: Decimal,
    views: Sequence[View],
    tau: Decimal | None,
    on: date,
    prior_source: str,
    views_source: str,
) -> Posterior:
    """The posterior returns and covariance from the equilibrium of *weights* and *views*.

    *tau* is ``1 / observations`` of the covariance when not stated, and the
    result says so. *prior_source* and *views_source* name where the weights
    and the views came from, for the record.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for no views, a view dated after
            *on*, on an asset the history does not hold or a riskless one, of
            the wrong shape or confidence; a tau that is not positive; or
            views that leave no unique posterior.
    """
    if not views:
        raise _refuse(
            "Black-Litterman was asked for with no views",
            remedy="With no views the posterior is the equilibrium: name "
            "--expected equilibrium instead, or state a view.",
        )
    for number, view in enumerate(views, start=1):
        _checked(view, number, history, on)
    observations = covariance.provenance.observations
    if tau is not None and tau <= 0:
        raise _refuse(
            f"a tau of {tau} is not positive",
            remedy="tau scales the prior's uncertainty: a positive number.",
        )
    if tau is None and observations < 1:
        raise _refuse(
            "tau defaults to 1 / the months the covariance read, and it read none",
            remedy="State --tau.",
        )
    equilibrium = expected_returns(
        history,
        ReturnsMethod.EQUILIBRIUM,
        covariance=covariance,
        weights=weights,
        risk_aversion=risk_aversion,
    )
    assets = history.assets
    index = {a: i for i, a in enumerate(assets)}
    n = len(assets)
    sigma = covariance.matrix
    pi = equilibrium.values
    with localcontext(PORTABLE_CONTEXT):
        t = Decimal(1) / observations if tau is None else tau
        p = [[Decimal(0)] * n for _ in views]
        for k, view in enumerate(views):
            for asset, w in view.weights:
                p[k][index[asset]] = w
        scaled = [[t * sigma[i][j] for j in range(n)] for i in range(n)]
        # V = tau Sigma P', n x K.
        v = [
            [
                sum((scaled[i][j] * p[k][j] for j in range(n)), Decimal(0))
                for k in range(len(views))
            ]
            for i in range(n)
        ]
        # P tau Sigma P', K x K.
        pv = [
            [sum((p[k][i] * v[i][m] for i in range(n)), Decimal(0)) for m in range(len(views))]
            for k in range(len(views))
        ]
        omegas: list[Decimal] = []
        methods: list[str] = []
        for k, view in enumerate(views):
            if view.confidence is None:
                omegas.append(pv[k][k])
                methods.append(HE_LITTERMAN)
            else:
                omegas.append((1 - view.confidence) / view.confidence * pv[k][k])
                methods.append(IDZOREK)
        a = [
            [pv[k][m] + (omegas[k] if k == m else Decimal(0)) for m in range(len(views))]
            for k in range(len(views))
        ]
        prior_of = [
            sum((p[k][i] * pi[i] for i in range(n)), Decimal(0)) for k in range(len(views))
        ]
        gap = [[views[k].value - prior_of[k]] for k in range(len(views))]
        x = _solve(a, gap)
        mu = tuple(
            pi[i] + sum((v[i][k] * x[k][0] for k in range(len(views))), Decimal(0))
            for i in range(n)
        )
        # Y = (P tau Sigma P' + Omega)^-1 V', K x n; Sigma_BL = Sigma + tau Sigma - V Y.
        y = _solve(a, [[v[i][k] for i in range(n)] for k in range(len(views))])
        upper = {
            (i, j): sigma[i][j]
            + scaled[i][j]
            - sum((v[i][k] * y[k][j] for k in range(len(views))), Decimal(0))
            for i in range(n)
            for j in range(i, n)
        }
        posterior_sigma = tuple(
            tuple(upper[(min(i, j), max(i, j))] for j in range(n)) for i in range(n)
        )
        posterior_of = [
            sum((p[k][i] * mu[i] for i in range(n)), Decimal(0)) for k in range(len(views))
        ]

    digest = hashlib.sha256(
        f"{equilibrium.provenance.input_hash}\n{_canonical(views)}\n{t}".encode()
    ).hexdigest()
    common = (
        ("risk_aversion", str(risk_aversion)),
        ("tau", str(t)),
        ("tau_default", "true" if tau is None else "false"),
        ("prior", prior_source),
        ("views", views_source),
        ("view_count", str(len(views))),
    )
    expected = ExpectedReturns(
        assets=assets,
        values=mu,
        provenance=Provenance(
            source=history.source,
            method=str(ReturnsMethod.BLACK_LITTERMAN),
            parameters=(
                *common,
                ("covariance", covariance.provenance.method),
                ("covariance_input_hash", covariance.provenance.input_hash),
                ("excess_of", "the riskless rate"),
            ),
            months=covariance.provenance.months,
            input_hash=digest,
        ),
    )
    posterior = CovarianceEstimate(
        assets=assets,
        matrix=posterior_sigma,
        provenance=Provenance(
            source=history.source,
            method="black_litterman_posterior",
            parameters=(*common, ("of", covariance.provenance.method)),
            months=covariance.provenance.months,
            input_hash=hashlib.sha256(
                f"{covariance.provenance.input_hash}\n{digest}".encode()
            ).hexdigest(),
        ),
        coverage=covariance.coverage,
        short=covariance.short,
    )
    lines = tuple(
        ViewLine(
            number=k + 1,
            view=view,
            omega=omegas[k],
            method=methods[k],
            prior=prior_of[k],
            posterior=posterior_of[k],
        )
        for k, view in enumerate(views)
    )
    return Posterior(
        equilibrium=equilibrium,
        expected=expected,
        covariance=posterior,
        tau=t,
        tau_default=tau is None,
        risk_aversion=risk_aversion,
        lines=lines,
    )
