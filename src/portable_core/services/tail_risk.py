"""Monthly CVaR and VaR of an allocation over a scenario set, in ``Decimal``. Issue #90.

The solver finds weights; this module states what those weights risk, in
``Decimal``, from the scenarios themselves, so a reported figure never rests
on the program's own variables. Each scenario's return is read once, through
its shortest round-trip text, and every loss, sum and quotient after that is
``Decimal``.

With ``T`` equally likely scenarios at confidence ``a``, the tail holds
``(1 - a) T`` of them, worked out in ``Decimal``:

* **CVaR** is the mean loss in the tail: the worst ``floor((1 - a) T)``
  losses in full and the next by the fraction left, over ``(1 - a) T``. It
  is the quantity Rockafellar and Uryasev's program minimizes.
* **VaR** is the smallest loss ``l`` with at least ``a`` of the scenarios at
  or below it: the ``ceil(a T)``-th smallest loss.

Both are monthly, as the scenarios are, and never annualized: a monthly tail
loss scaled by sqrt(12) would assume the normal distribution CVaR is used to
avoid. A loss is a negative return, so a positive figure is a loss.
"""

from __future__ import annotations

import decimal
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Final

from portable_core.decimals import PORTABLE_CONTEXT
from portable_core.optimize.blocks import Tail, tail
from portable_core.optimize.estimate import Scenarios

__all__ = ["DEFAULT_CONFIDENCE", "TailFigures", "TailSetting", "figures", "setting"]

#: The confidence when a request states none; the result says it was the default.
DEFAULT_CONFIDENCE: Final = Decimal("0.95")


@dataclass(frozen=True, slots=True)
class TailFigures:
    """One allocation's monthly tail loss: positive is a loss."""

    cvar: Decimal
    var: Decimal


@dataclass(frozen=True, slots=True, eq=False)
class TailSetting:
    """A scenario set and the one confidence a request measures CVaR at."""

    scenarios: Scenarios
    confidence: Decimal
    #: True when the request stated no confidence and the default was used.
    confidence_default: bool
    tail: Tail
    #: Each scenario's returns, in the scenarios' asset order, read once as ``Decimal``.
    rows: tuple[tuple[Decimal, ...], ...]

    @property
    def count(self) -> int:
        return len(self.rows)

    @property
    def under_one(self) -> bool:
        """The tail is less than one scenario: CVaR is then the worst loss alone."""
        return self.tail.size < 1


def setting(scenarios: Scenarios, confidence: Decimal | None) -> TailSetting:
    """*scenarios* at *confidence*, or at :data:`DEFAULT_CONFIDENCE` when none is stated.

    Raises:
        ValidationError: ``PT-E-OPT-INPUT`` for a confidence not strictly
            between 0 and 1, or no scenarios.
    """
    chosen = DEFAULT_CONFIDENCE if confidence is None else confidence
    rows = tuple(
        tuple(Decimal(repr(value)) for value in row) for row in scenarios.values.tolist()
    )
    return TailSetting(
        scenarios=scenarios,
        confidence=chosen,
        confidence_default=confidence is None,
        tail=tail(chosen, len(rows)),
        rows=rows,
    )


def figures(weights: Mapping[str, Decimal], found: TailSetting) -> TailFigures:
    """The monthly CVaR and VaR of *weights* over *found*'s scenarios, in ``Decimal``."""
    held = [weights[asset] for asset in found.scenarios.assets]
    cut = found.tail
    with decimal.localcontext(PORTABLE_CONTEXT):
        losses = sorted(
            -sum((w * r for w, r in zip(held, row, strict=True)), Decimal(0))
            for row in found.rows
        )
        worst = losses[::-1]
        total = sum(worst[: cut.whole], Decimal(0))
        if cut.fraction > 0:
            total += cut.fraction * worst[cut.whole]
        cvar = total / cut.size
        at = int((found.confidence * found.count).to_integral_value(rounding=ROUND_CEILING))
        var = losses[max(at, 1) - 1]
    return TailFigures(cvar=cvar, var=var)
