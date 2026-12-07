"""A theoretical return is never linked onto returns the portfolio earned. PORT-GIPS-J04.

The guard is structural: a :class:`TheoreticalReturn` is not a ``Decimal``,
so arithmetic cannot absorb it, and :func:`link`, the one place returns are
chained, refuses a series that mixes it with earned returns.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from portable_core.domain.returns import TheoreticalReturn
from portable_core.errors import GipsRefusalError
from portable_core.errors.kinds import E_GIPS_THEORETICAL_LINK
from portable_core.services.returns import link

pytestmark = pytest.mark.unit

MODEL = TheoreticalReturn(D("0.02"), source="po optimize: expected return, ex ante")


def test_theoretical_cannot_chain_to_actual() -> None:
    """PORT-GIPS-J04's acceptance test, verbatim: linking one to a live series raises."""
    with pytest.raises(GipsRefusalError) as refused:
        # The type checker refuses the mix too; this proves the run time does.
        link([D("0.01"), MODEL, D("-0.005")])  # type: ignore[list-item]
    error = refused.value
    assert error.code == E_GIPS_THEORETICAL_LINK
    assert error.context["requirement"] == "PORT-GIPS-J04"
    assert error.context["sources"] == ["po optimize: expected return, ex ante"]


def test_order_does_not_matter() -> None:
    with pytest.raises(GipsRefusalError):
        link([MODEL, D("0.01")])  # type: ignore[list-item]


def test_a_wholly_theoretical_series_links_to_a_theoretical_return() -> None:
    other = TheoreticalReturn(D("0.03"), source="a backtest")
    linked = link([MODEL, other])
    assert isinstance(linked, TheoreticalReturn)
    assert linked.value == D("0.0506")
    assert linked.source == "po optimize: expected return, ex ante; a backtest"


def test_earned_returns_still_link_as_before() -> None:
    assert link([D("0.1"), D("0.1")]) == D("0.21")
    assert link([]) == D(0)


def test_a_theoretical_return_is_not_arithmetic() -> None:
    with pytest.raises(TypeError):
        _ = MODEL + D(1)  # type: ignore[operator]


def test_a_float_is_refused() -> None:
    with pytest.raises(TypeError, match="float"):
        link([D("0.1"), 0.1])  # type: ignore[list-item]  # no-float: allow -- the refusal under test


def test_a_theoretical_return_names_its_source() -> None:
    with pytest.raises(ValueError, match="names what produced it"):
        TheoreticalReturn(D("0.01"), source="")
