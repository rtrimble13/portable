"""`po` -- portfolio optimization, over a `.port` or a custom `.bmk`. ADR 0061.

Built so far: `po optimize` (issue #18), minimum variance or mean-variance
under the constraints of #17, with every estimate, constraint and solver
diagnostic on its result. What it reports is theoretical: an allocation no
assets earned a return on, shown beside a track record and never linked onto
it (``PORT-GIPS-J04``). The efficient frontier and writing a target back to a
`.bmk` come next in #18; methods in #90; trades and tax in #15 and #16.
"""

from __future__ import annotations

from typing import Final

from portable_core import __version__

MILESTONE: Final[str] = "v0.3"

__all__ = ["MILESTONE", "__version__"]
