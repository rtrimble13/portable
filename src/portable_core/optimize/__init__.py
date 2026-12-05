"""`po`'s optimizer: the one place floating point and numpy meet `portable`. ADR 0057.

The solvers work in IEEE doubles, and there is no way around that. So the
boundary is drawn here, once:

* **In:** `Decimal` inputs become arrays through :mod:`.convert`, each through
  its string, after their shape and values are checked.
* **Solved:** a :class:`.program.Program` names every constraint, and
  :func:`.program.solve` refuses any result it cannot vouch for: infeasible,
  unbounded, unconverged, inaccurate, or violating a constraint it was given.
  No time limit is ever set, and integer solves run on one thread.
* **Out:** weights come back as `Decimal` at the 1e-10 boundary
  (:func:`portable_core.decimals.quantize_weight`), and are never floats again.

Nothing outside this package imports numpy, scipy, CVXPY or a solver
(`tests/unit/test_layering.py`). Every money figure a proposal reports is
recomputed in `Decimal` elsewhere, by replaying it (ADR 0057 §6).
"""

from __future__ import annotations

from portable_core.optimize.blocks import Allocation, minimum_variance
from portable_core.optimize.convert import to_covariance, to_vector, weights_from
from portable_core.optimize.program import FEASIBILITY_TOLERANCE, Program, Solved, solve

__all__ = [
    "FEASIBILITY_TOLERANCE",
    "Allocation",
    "Program",
    "Solved",
    "minimum_variance",
    "solve",
    "to_covariance",
    "to_vector",
    "weights_from",
]
