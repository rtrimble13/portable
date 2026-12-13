"""Charts for `pert`'s reports, as SVG written from the standard library. ADR 0066.

A command maps its report onto one of the forms in
:mod:`portable_core.formatters.charts.model`, and :func:`render` draws it.
Nothing here computes a figure.
"""

from __future__ import annotations

from portable_core.formatters.charts.model import (
    Bar,
    BarChart,
    BarGroup,
    BulletChart,
    BulletRow,
    Frame,
    HeatCell,
    Heatmap,
    HeatRow,
    Line,
    LineChart,
    Marker,
    Scale,
)
from portable_core.formatters.charts.svg import (
    nice_ticks,
    percent,
    render_bars,
    render_bullets,
    render_heatmap,
    render_line,
)

__all__ = [
    "Bar",
    "BarChart",
    "BarGroup",
    "BulletChart",
    "BulletRow",
    "Chart",
    "Frame",
    "HeatCell",
    "HeatRow",
    "Heatmap",
    "Line",
    "LineChart",
    "Marker",
    "Scale",
    "nice_ticks",
    "percent",
    "render",
]

#: Any of the four forms.
Chart = LineChart | BarChart | Heatmap | BulletChart


def render(chart: Chart) -> str:
    """The chart as a complete SVG document: same chart, same bytes."""
    match chart:
        case LineChart():
            return render_line(chart)
        case BarChart():
            return render_bars(chart)
        case Heatmap():
            return render_heatmap(chart)
        case BulletChart():
            return render_bullets(chart)
