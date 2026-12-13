"""`risky` -- the ex-ante risk of a book, from its securities' own history. ADR 0067.

`po` proposes where a portfolio should go and `pert` measures what it earned;
`risky` measures what the book held today could lose. Built so far:
`risky vol`, the book's ex-ante volatility, each asset's and its part of the
book's, and their correlations (#21). VaR, CVaR and their backtest follow
(#22), then the rest of milestone `v0.4` (`docs/roadmap.md`).

Thin, like `po`: each command parses its flags, calls one service in
`portable_core`, and lays the result out. No CLI imports another.
"""

from __future__ import annotations

from typing import Final

from portable_core import __version__

MILESTONE: Final[str] = "v0.4"

__all__ = ["MILESTONE", "__version__"]
