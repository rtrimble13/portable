"""The four forms a chart can take, as values and labels. ADR 0066 §2.

Nothing here knows what a return is. A command maps its report onto one of
these, as it maps a report onto a :class:`~portable_core.formatters.Table`,
and :func:`~portable_core.formatters.charts.render` draws it. Every number is
a ``Decimal``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

__all__ = [
    "Bar",
    "BarChart",
    "BarGroup",
    "BulletChart",
    "BulletRow",
    "Frame",
    "HeatCell",
    "HeatRow",
    "Heatmap",
    "Line",
    "LineChart",
    "Marker",
    "Scale",
]


class Scale(StrEnum):
    """How a value axis is labelled."""

    #: A level, such as the growth of 100: 100, 110, 120.
    LEVEL = "level"
    #: A rate, drawn as a percentage: 0%, 5%, 10%.
    PERCENT = "percent"


@dataclass(frozen=True, slots=True)
class Frame:
    """What every chart carries around its plot."""

    title: str
    #: Method, basis and period: the labels PORT-GIPS-H04 requires.
    subtitle: str
    #: Under the plot, in order: marks explained, refusals, the source.
    notes: tuple[str, ...]
    #: The chart described in words, for `<desc>`.
    description: str


@dataclass(frozen=True, slots=True)
class Line:
    """One series of a line chart, dated."""

    name: str
    #: The first point is the base the rest are measured from.
    points: tuple[tuple[date, Decimal], ...]
    #: One flag per step between points: True draws that step as a stand-in,
    #: dotted and grey, as Cash (0%) is where no benchmark is assigned.
    stand_in: tuple[bool, ...] = ()
    #: 0 for the first series' colour, 1 for the second's.
    slot: int = 0


@dataclass(frozen=True, slots=True)
class Marker:
    """One point called out, with its label."""

    on: date
    value: Decimal
    label: str


@dataclass(frozen=True, slots=True)
class LineChart:
    frame: Frame
    lines: tuple[Line, ...]
    scale: Scale
    #: The value the axis is anchored at and drawn darker: 100, or 0.
    baseline: Decimal
    #: Fill between the first line and the baseline, as a drawdown is drawn.
    area: bool = False
    #: Name each line at its last point.
    end_labels: bool = True
    marker: Marker | None = None
    #: A note on the plot itself, beside the first stand-in stretch.
    stand_in_label: str | None = None


@dataclass(frozen=True, slots=True)
class Bar:
    value: Decimal | None


@dataclass(frozen=True, slots=True)
class BarGroup:
    """One category: a bar per series, or why there are none."""

    label: str
    #: A second line under the label, such as "annualized".
    sublabel: str | None
    #: In series order. A None is a bar not drawn.
    bars: tuple[Bar, ...]
    #: Set when the whole group was refused: drawn hatched, never as zero.
    refused: str | None = None


@dataclass(frozen=True, slots=True)
class BarChart:
    frame: Frame
    #: The series' names, in slot order: the legend.
    series: tuple[str, ...]
    groups: tuple[BarGroup, ...]


@dataclass(frozen=True, slots=True)
class HeatCell:
    value: Decimal | None
    #: A mark after the value, such as ◦ for a partial month.
    mark: str = ""
    #: True when the cell's value was refused: drawn hatched.
    refused: bool = False


@dataclass(frozen=True, slots=True)
class HeatRow:
    label: str
    #: One per column. None is a cell outside what was measured: left blank.
    cells: tuple[HeatCell | None, ...]
    #: The row's own figure, drawn in the last column.
    total: HeatCell | None


@dataclass(frozen=True, slots=True)
class Heatmap:
    frame: Frame
    columns: tuple[str, ...]
    total_header: str
    rows: tuple[HeatRow, ...]


@dataclass(frozen=True, slots=True)
class BulletRow:
    """A weight against its target and band."""

    label: str
    value: Decimal
    #: None when nothing is targeted: no band, no target drawn.
    target: Decimal | None
    band: Decimal | None
    status: str
    #: Drawn in the alert colour, with a mark: outside its band.
    alert: bool


@dataclass(frozen=True, slots=True)
class BulletChart:
    frame: Frame
    rows: tuple[BulletRow, ...]
