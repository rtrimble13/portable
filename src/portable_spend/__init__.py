"""`spend` -- the year's ARVA spending budget from the book. ADR 0068.

`po` decides what the sleeve holds and `pert` measures what the book earned;
`spend` says how much the book can pay out this year. Built so far:
`spend budget`, the sleeve's withdrawal and the ladder's cash flow for the
plan year, from a plan file beside the `.port` (#124, LP-1 of Operation
Longevity Planning). The floor (LP-4), TIPS in the book (LP-7) and the
confidence check (LP-8) follow (`docs/roadmap.md`).

Thin: each command parses its flags, calls one service in `portable_core`,
and lays the result out. No CLI imports another.
"""

from __future__ import annotations

from typing import Final

from portable_core import __version__

MILESTONE: Final[str] = "LP-1"

__all__ = ["MILESTONE", "__version__"]
