"""Drawing the four forms as SVG text, in ``Decimal``. ADR 0066 §1.

No plotting library: a chart is a string built from ``<path>``, ``<rect>`` and
``<text>`` elements. Every coordinate is computed as a ``Decimal`` and written
to one decimal place, so the same chart gives the same bytes, and the
no-float rule holds here without an exception (invariants 1 and 6).

Layout is measured by hand. A text's width is estimated from its length, which
is close enough for the short labels drawn here, and every long note is
wrapped to the chart's width.
"""

from __future__ import annotations

import itertools
import textwrap
from collections.abc import Callable, Sequence
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from xml.sax.saxutils import escape, quoteattr

from portable_core.disclaimer import GIPS_DISCLAIMER, WRAP_KWARGS
from portable_core.formatters.charts.model import (
    BarChart,
    BulletChart,
    Frame,
    HeatCell,
    Heatmap,
    Line,
    LineChart,
    Scale,
)
from portable_core.formatters.numbers import NULL_TEXT

__all__ = [
    "nice_ticks",
    "percent",
    "render_bars",
    "render_bullets",
    "render_heatmap",
    "render_line",
]

# ── the theme ───────────────────────────────────────────────────────────────
# A colour-blind-checked categorical pair, a blue-to-red diverging scale around
# a grey zero, and one status red. Light only: these are read in reports and
# printed (ADR 0066 §1).

SURFACE = "#ffffff"
INK = "#191919"
INK_SECONDARY = "#666666"
GRID = "#e6e6e6"
AXIS = "#bdbdbd"
STAND_IN = "#9e9e9e"
BAND = "#eceff3"
TOTAL_FILL = "#f5f5f5"
ALERT = "#c42a2b"
#: The portfolio, then the benchmark.
SERIES = ("#257de0", "#f47230")
#: Weakest to strongest, for a loss and for a gain.
LOSS = ("#fbe3e3", "#f6b9b9", "#ee8686", "#e05252", "#c42a2b")
GAIN = ("#dbeafc", "#b6d5f8", "#84b9f3", "#519ced", "#2370cd")
ZERO_FILL = "#efefef"
DRAWDOWN_FILL = "#f6b9b9"
DRAWDOWN_LINE = "#c42a2b"
FONT = "Inter, 'Helvetica Neue', Helvetica, Arial, sans-serif"
HATCH_ID = "pt-hatch"

WIDTH = 760
_D = Decimal
_ZERO = _D(0)
_ONE = _D(1)
_TWO = _D(2)
_PIXEL = _D("0.1")
#: An average glyph's width over its font size, for estimating a text's width.
_GLYPH = _D("0.56")
_NOTE_SIZE = 10
_NOTE_LEADING = 14
_LEFT = 24
#: A month's value in the heatmap is a gain or loss at this size or more, in
#: steps of the scale.
_HEAT_EDGES = (_D("0.005"), _D("0.015"), _D("0.03"), _D("0.05"))
_HEAT_FLAT = _D("0.0005")
_HEAT_INVERT = _D("0.03")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# ── numbers ─────────────────────────────────────────────────────────────────


def coordinate(value: Decimal) -> str:
    """A coordinate to one decimal place, without a trailing ``.0``."""
    text = format(value.quantize(_PIXEL, rounding=ROUND_HALF_EVEN), "f")
    if text == "-0.0":
        return "0"
    return text[:-2] if text.endswith(".0") else text


def _minus(text: str) -> str:
    return text.replace("-", "\u2212")


def percent(value: Decimal, *, places: int | None = None, signed: bool = False) -> str:
    """A rate as a percentage for a chart: one place, or two under 1%.

    Half-even, as `pert` rounds. The minus is a typographic one. A chart rounds
    for the eye; its table carries the figure (ADR 0066 §4).
    """
    if places is None:
        hundredths = (abs(value) * 100).quantize(_D("0.01"), rounding=ROUND_HALF_EVEN)
        places = 2 if value != 0 and hundredths < 1 else 1
    shown = (value * 100).quantize(_ONE.scaleb(-places), rounding=ROUND_HALF_EVEN)
    if shown == 0:
        shown = abs(shown)
    text = format(shown, "f")
    if signed and shown > 0:
        text = "+" + text
    return _minus(text) + "%"


def _level(value: Decimal) -> str:
    return _minus(format(value.quantize(_PIXEL, rounding=ROUND_HALF_EVEN), "f"))


def nice_ticks(low: Decimal, high: Decimal, count: int = 5) -> list[Decimal]:
    """Round ticks that cover *low* to *high* in about *count* steps of 1, 2, 2.5 or 5."""
    if high < low:
        low, high = high, low
    if high == low:
        pad = abs(high) / 10 if high else _D("0.01")
        low, high = low - pad, high + pad
    span = high - low
    raw = span / count
    base = _ONE.scaleb(raw.adjusted())
    step = base * 10
    for multiple in (_ONE, _TWO, _D("2.5"), _D(5), _D(10)):
        if span / (base * multiple) <= count:
            step = base * multiple
            break
    first = (low / step).to_integral_value(rounding=ROUND_FLOOR) * step
    ticks = [first]
    while ticks[-1] < high:
        ticks.append(ticks[-1] + step)
    return [tick.normalize() if tick else _ZERO for tick in ticks]


def _axis_label(value: Decimal, scale: Scale, ticks: Sequence[Decimal]) -> str:
    if scale is Scale.LEVEL:
        return _minus(format(value.normalize(), "f")) if value else "0"
    step = abs(ticks[1] - ticks[0]) if len(ticks) > 1 else _ONE
    places = 0
    while (step * 100).quantize(_ONE.scaleb(-places)) != step * 100 and places < 2:
        places += 1
    return percent(value, places=places)


def _linear(
    lower: Decimal, upper: Decimal, start: Decimal, end: Decimal
) -> Callable[[Decimal], Decimal]:
    span = upper - lower

    def at(value: Decimal) -> Decimal:
        return start + (value - lower) * (end - start) / span

    return at


def _width(text: str, size: int) -> Decimal:
    return _D(len(text)) * _D(size) * _GLYPH


# ── the canvas ──────────────────────────────────────────────────────────────


class _Canvas:
    """SVG elements in drawing order."""

    def __init__(self, width: int = WIDTH) -> None:
        self.width = width
        self.parts: list[str] = []
        self.hatched = False

    def text(
        self,
        x: Decimal | int,
        y: Decimal | int,
        content: str,
        *,
        size: int = 12,
        anchor: str = "start",
        fill: str = INK,
        bold: bool = False,
    ) -> None:
        weight = ' font-weight="600"' if bold else ""
        self.parts.append(
            f'<text x="{coordinate(_D(x))}" y="{coordinate(_D(y))}" font-size="{size}" '
            f'text-anchor="{anchor}" fill="{fill}"{weight}>{escape(content)}</text>'
        )

    def line(
        self,
        x1: Decimal | int,
        y1: Decimal | int,
        x2: Decimal | int,
        y2: Decimal | int,
        *,
        stroke: str = GRID,
        width: str = "1",
    ) -> None:
        self.parts.append(
            f'<line x1="{coordinate(_D(x1))}" y1="{coordinate(_D(y1))}" '
            f'x2="{coordinate(_D(x2))}" y2="{coordinate(_D(y2))}" '
            f'stroke="{stroke}" stroke-width="{width}"/>'
        )

    def rect(
        self,
        x: Decimal | int,
        y: Decimal | int,
        width: Decimal | int,
        height: Decimal | int,
        fill: str,
        *,
        radius: int = 0,
    ) -> None:
        if fill == "hatch":
            self.hatched = True
            fill = f"url(#{HATCH_ID})"
        rounded = f' rx="{radius}"' if radius else ""
        self.parts.append(
            f'<rect x="{coordinate(_D(x))}" y="{coordinate(_D(y))}" '
            f'width="{coordinate(max(_D(width), _ZERO))}" '
            f'height="{coordinate(max(_D(height), _ZERO))}" fill="{fill}"{rounded}/>'
        )

    def path(self, points: Sequence[tuple[Decimal, Decimal]], attributes: str) -> None:
        moves = " L".join(f"{coordinate(x)},{coordinate(y)}" for x, y in points)
        self.parts.append(f'<path d="M{moves}" {attributes}/>')

    def dot(self, x: Decimal, y: Decimal, fill: str) -> None:
        self.parts.append(
            f'<circle cx="{coordinate(x)}" cy="{coordinate(y)}" r="4" fill="{fill}" '
            f'stroke="{SURFACE}" stroke-width="2"/>'
        )

    def header(self, frame: Frame) -> None:
        self.text(_LEFT, 32, frame.title, size=17, bold=True)
        for index, line in enumerate(_wrap(frame.subtitle, self.width, 12)):
            self.text(_LEFT, 52 + 16 * index, line, size=12, fill=INK_SECONDARY)

    def legend(self, names: Sequence[str], y: int) -> None:
        x = _D(_LEFT)
        for slot, name in enumerate(names):
            self.rect(x, y - 10, 12, 12, SERIES[slot], radius=2)
            self.text(x + 18, y, name, size=12)
            x += 18 + _width(name, 12) + 24

    def notes(self, frame: Frame, top: int) -> int:
        """Write the notes from *top*; returns the height of the whole chart."""
        y = top
        for note in frame.notes:
            for line in _wrap(note, self.width, _NOTE_SIZE):
                y += _NOTE_LEADING
                self.text(_LEFT, y, line, size=_NOTE_SIZE, fill=INK_SECONDARY)
        return y + 16

    def document(self, frame: Frame, height: int) -> str:
        defs = ""
        if self.hatched:
            defs = (
                f'<defs><pattern id="{HATCH_ID}" width="6" height="6" '
                'patternTransform="rotate(45)" patternUnits="userSpaceOnUse">'
                '<rect width="6" height="6" fill="#f7f7f7"/>'
                '<line x1="0" y1="0" x2="0" y2="6" stroke="#d6d6d6" stroke-width="2"/>'
                "</pattern></defs>"
            )
        description = f"{frame.description} {GIPS_DISCLAIMER}"
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" '
            f'height="{height}" viewBox="0 0 {self.width} {height}" role="img" '
            f"font-family={quoteattr(FONT)}>\n"
            f"<title>{escape(frame.title)}</title>\n"
            f"<desc>{escape(description)}</desc>\n"
            f"{defs}"
            f'<rect width="{self.width}" height="{height}" fill="{SURFACE}"/>\n'
            + "\n".join(self.parts)
            + "\n</svg>\n"
        )


def _wrap(text: str, width: int, size: int) -> list[str]:
    room = int((_D(width - 2 * _LEFT) / (_D(size) * _GLYPH)).to_integral_value(ROUND_FLOOR))
    return textwrap.wrap(text, room, **WRAP_KWARGS) or [""]  # type: ignore[arg-type]


def _header_height(frame: Frame, width: int) -> int:
    return 52 + 16 * (len(_wrap(frame.subtitle, width, 12)) - 1)


# ── a line chart ────────────────────────────────────────────────────────────


def render_line(chart: LineChart) -> str:
    """Lines over dates, each named at its end, with the baseline drawn darker."""
    canvas = _Canvas()
    canvas.header(chart.frame)
    top = _header_height(chart.frame, canvas.width) + 28
    plot = 250 if not chart.area else 170
    left, right = 64, (128 if chart.end_labels else 40)
    bottom = top + plot
    values = [value for line in chart.lines for _, value in line.points] + [chart.baseline]
    low, high = min(values), max(values)
    pad = (high - low) / 20 if high > low else _ZERO
    ticks = nice_ticks(low - pad if low < chart.baseline or not chart.area else low, high)
    if chart.area:
        ticks = [tick for tick in ticks if tick <= chart.baseline] or [chart.baseline]
        if ticks[-1] < chart.baseline:
            ticks.append(chart.baseline)
        if len(ticks) == 1:
            ticks.insert(0, chart.baseline - _D("0.01"))
    y = _linear(ticks[0], ticks[-1], _D(bottom), _D(top))
    dates = [on for line in chart.lines for on, _ in line.points]
    first, last = min(dates), max(dates)
    x = _linear(
        _D(first.toordinal()), _D(max(last.toordinal(), first.toordinal() + 1)),
        _D(left), _D(canvas.width - right),
    )  # fmt: skip

    def at(on: date) -> Decimal:
        return x(_D(on.toordinal()))

    for tick in ticks:
        canvas.line(left, y(tick), canvas.width - right, y(tick))
        canvas.text(
            left - 8, y(tick) + 4, _axis_label(tick, chart.scale, ticks),
            size=11, anchor="end", fill=INK_SECONDARY,
        )  # fmt: skip
    _date_axis(canvas, first, last, at, bottom)
    if chart.area and chart.lines:
        line = chart.lines[0]
        shape = [(at(line.points[0][0]), y(chart.baseline))]
        shape += [(at(on), y(value)) for on, value in line.points]
        shape.append((at(line.points[-1][0]), y(chart.baseline)))
        canvas.path(shape, f'fill="{DRAWDOWN_FILL}" fill-opacity="0.75"')
    canvas.line(left, y(chart.baseline), canvas.width - right, y(chart.baseline), stroke=AXIS)
    stand_in_at: tuple[Decimal, Decimal] | None = None
    for line in reversed(chart.lines):
        colour = DRAWDOWN_LINE if chart.area else SERIES[line.slot]
        weight = "1.5" if chart.area else ("2.5" if line.slot == 0 else "2")
        for run, stand_in in _runs(line):
            points = [(at(on), y(value)) for on, value in run]
            if stand_in:
                canvas.path(
                    points,
                    f'fill="none" stroke="{STAND_IN}" stroke-width="2" '
                    'stroke-dasharray="2 4" stroke-linecap="round"',
                )
                if stand_in_at is None:
                    stand_in_at = points[0]
            else:
                canvas.path(
                    points,
                    f'fill="none" stroke="{colour}" stroke-width="{weight}" '
                    'stroke-linejoin="round" stroke-linecap="round"',
                )
    if chart.stand_in_label is not None and stand_in_at is not None:
        canvas.text(
            stand_in_at[0] + 8, stand_in_at[1] + 16, chart.stand_in_label,
            size=10, fill=INK_SECONDARY,
        )  # fmt: skip
    if chart.end_labels:
        _end_labels(canvas, chart, at, y)
    if chart.marker is not None:
        mx, my = at(chart.marker.on), y(chart.marker.value)
        canvas.dot(mx, my, DRAWDOWN_LINE if chart.area else INK)
        label_width = _width(chart.marker.label, 11)
        if mx + 10 + label_width > canvas.width - right:
            canvas.text(mx - 10, my + 4, chart.marker.label, size=11, anchor="end", bold=True)
        else:
            canvas.text(mx + 10, my + 4, chart.marker.label, size=11, bold=True)
    height = canvas.notes(chart.frame, bottom + 30)
    return canvas.document(chart.frame, height)


def _runs(line: Line) -> list[tuple[list[tuple[date, Decimal]], bool]]:
    """The line cut where it changes between drawn and stand-in."""
    points = line.points
    flags = line.stand_in or tuple(False for _ in points[1:])
    runs: list[tuple[list[tuple[date, Decimal]], bool]] = []
    for index, flag in enumerate(flags):
        step = [points[index], points[index + 1]]
        if runs and runs[-1][1] == flag:
            runs[-1][0].append(points[index + 1])
        else:
            runs.append((step, flag))
    if not runs and points:
        runs.append(([points[0]], False))
    return runs


def _end_labels(
    canvas: _Canvas,
    chart: LineChart,
    at: Callable[[date], Decimal],
    y: Callable[[Decimal], Decimal],
) -> None:
    ordered = sorted(chart.lines, key=lambda line: y(line.points[-1][1]))
    placed: list[Decimal] = []
    for line in ordered:
        wanted = y(line.points[-1][1])
        placed.append(max(wanted, placed[-1] + 30) if placed else wanted)
    for label_y, line in zip(placed, ordered, strict=True):
        on, value = line.points[-1]
        end_x = at(on)
        stand_in = bool(line.stand_in) and line.stand_in[-1]
        canvas.dot(end_x, y(value), STAND_IN if stand_in else SERIES[line.slot])
        canvas.text(end_x + 10, label_y - 2, line.name, size=12, bold=True)
        shown = _level(value) if chart.scale is Scale.LEVEL else percent(value)
        canvas.text(end_x + 10, label_y + 13, shown, size=11, fill=INK_SECONDARY)


def _date_axis(
    canvas: _Canvas, first: date, last: date, at: Callable[[date], Decimal], bottom: int
) -> None:
    """Years when the span is two or more of them; months otherwise."""
    if (last - first).days >= 600:
        bounds = [first] + [
            date(year, 1, 1) for year in range(first.year + 1, last.year + 1)
        ]  # fmt: skip
        bounds.append(last)
        for start, end in itertools.pairwise(bounds):
            canvas.line(at(end), bottom, at(end), bottom + 5, stroke=AXIS)
            if at(end) - at(start) >= 30:
                canvas.text(
                    (at(start) + at(end)) / _TWO, bottom + 18, str(start.year),
                    size=11, anchor="middle", fill=INK_SECONDARY,
                )  # fmt: skip
        return
    month = date(first.year, first.month, 1)
    while month <= last:
        if month >= first:
            canvas.line(at(month), bottom, at(month), bottom + 5, stroke=AXIS)
            label = _MONTHS[month.month - 1]
            if month.month == 1:
                label += f" {month.year}"
            canvas.text(
                at(month), bottom + 18, label, size=11, anchor="middle", fill=INK_SECONDARY
            )
        month = date(month.year + month.month // 12, month.month % 12 + 1, 1)


# ── a grouped bar chart ─────────────────────────────────────────────────────


def render_bars(chart: BarChart) -> str:
    """Bars by group beside each other, with the values tabled under the axis."""
    canvas = _Canvas()
    canvas.header(chart.frame)
    legend_y = _header_height(chart.frame, canvas.width) + 22
    if len(chart.series) > 1:
        canvas.legend(chart.series, legend_y)
    top = legend_y + 18
    plot = 210
    left, right = 92, 24
    bottom = top + plot
    values = [
        bar.value for group in chart.groups for bar in group.bars if bar.value is not None
    ]
    ticks = nice_ticks(min([*values, _ZERO]), max([*values, _ZERO]))
    y = _linear(ticks[0], ticks[-1], _D(bottom), _D(top))
    for tick in ticks:
        canvas.line(left, y(tick), canvas.width - right, y(tick))
        canvas.text(
            left - 8, y(tick) + 4, _axis_label(tick, Scale.PERCENT, ticks),
            size=11, anchor="end", fill=INK_SECONDARY,
        )  # fmt: skip
    slot = (_D(canvas.width - right) - _D(left)) / _D(max(len(chart.groups), 1))
    count = _D(max(len(chart.series), 1))
    bar = min(slot * _D("0.62") / count, _D(34))
    label_y = bottom + 18
    rows_y = label_y + (30 if any(g.sublabel for g in chart.groups) else 18)
    for index, group in enumerate(chart.groups):
        centre = _D(left) + slot * index + slot / _TWO
        if group.refused is not None:
            canvas.rect(centre - bar * count / _TWO, top, bar * count, plot, "hatch", radius=2)
            canvas.text(centre, (top + bottom) // 2, "Refused", size=11, anchor="middle",
                        fill=INK_SECONDARY, bold=True)  # fmt: skip
        else:
            for position, found in enumerate(group.bars):
                if found.value is None:
                    continue
                x = centre - bar * count / _TWO + bar * position
                zero, end = y(_ZERO), y(found.value)
                canvas.rect(
                    x + 1, min(zero, end), bar - 2, max(abs(zero - end), _D("0.5")),
                    SERIES[position], radius=2,
                )  # fmt: skip
        canvas.text(centre, label_y, group.label, size=11, anchor="middle")
        if group.sublabel:
            canvas.text(centre, label_y + 13, group.sublabel, size=9, anchor="middle",
                        fill=INK_SECONDARY)  # fmt: skip
        for position in range(len(chart.series)):
            cell = group.bars[position] if position < len(group.bars) else None
            shown = (
                percent(cell.value, signed=True)
                if cell is not None and cell.value is not None and group.refused is None
                else NULL_TEXT
            )
            canvas.text(centre, rows_y + 16 * position, shown, size=10, anchor="middle")
    canvas.line(left, y(_ZERO), canvas.width - right, y(_ZERO), stroke=AXIS)
    for position, name in enumerate(chart.series):
        row = rows_y + 16 * position
        canvas.rect(_LEFT, row - 8, 8, 8, SERIES[position], radius=1)
        canvas.text(_LEFT + 12, row, name, size=10, fill=INK_SECONDARY)
    height = canvas.notes(chart.frame, rows_y + 16 * (len(chart.series) - 1) + 12)
    return canvas.document(chart.frame, height)


# ── a heatmap ───────────────────────────────────────────────────────────────


def _heat(value: Decimal) -> str:
    size = abs(value)
    if size < _HEAT_FLAT:
        return ZERO_FILL
    step = sum(1 for edge in _HEAT_EDGES if size >= edge)
    return (GAIN if value > 0 else LOSS)[step]


def render_heatmap(chart: Heatmap) -> str:
    """A grid of rates, blue for a gain and red for a loss, with each row's total."""
    canvas = _Canvas()
    canvas.header(chart.frame)
    top = _header_height(chart.frame, canvas.width) + 40
    left, cell_w, cell_h = 76, _D(50), _D(30)
    for index, name in enumerate(chart.columns):
        canvas.text(_D(left) + cell_w * index + cell_w / _TWO, top - 8, name, size=11,
                    anchor="middle", fill=INK_SECONDARY)  # fmt: skip
    total_x = _D(left) + cell_w * len(chart.columns) + 8
    canvas.text(total_x + cell_w / _TWO + 4, top - 8, chart.total_header, size=11,
                anchor="middle", fill=INK_SECONDARY, bold=True)  # fmt: skip
    for row_index, row in enumerate(chart.rows):
        row_y = _D(top) + cell_h * row_index
        canvas.text(left - 10, row_y + cell_h / _TWO + 4, row.label, size=12, anchor="end",
                    bold=True)  # fmt: skip
        for index, cell in enumerate(row.cells):
            if cell is None:
                continue
            x = _D(left) + cell_w * index
            _cell(canvas, cell, x + 1, row_y + 1, cell_w - 2, cell_h - 2, coloured=True)
        if row.total is not None:
            _cell(canvas, row.total, total_x, row_y + 1, cell_w + 8, cell_h - 2, coloured=False)
    height = canvas.notes(chart.frame, int(_D(top) + cell_h * len(chart.rows) + 8))
    return canvas.document(chart.frame, height)


def _cell(
    canvas: _Canvas,
    cell: HeatCell,
    x: Decimal,
    y: Decimal,
    width: Decimal,
    height: Decimal,
    *,
    coloured: bool,
) -> None:
    middle_x, middle_y = x + width / _TWO, y + height / _TWO + 4
    if cell.refused or cell.value is None:
        canvas.rect(x, y, width, height, "hatch", radius=3)
        canvas.text(middle_x, middle_y, NULL_TEXT + cell.mark, size=10, anchor="middle",
                    fill=INK_SECONDARY)  # fmt: skip
        return
    fill = _heat(cell.value) if coloured else TOTAL_FILL
    canvas.rect(x, y, width, height, fill, radius=3)
    ink = SURFACE if coloured and abs(cell.value) >= _HEAT_INVERT else INK
    canvas.text(
        middle_x, middle_y, percent(cell.value, signed=not coloured) + cell.mark,
        size=10, anchor="middle", fill=ink, bold=not coloured,
    )  # fmt: skip


# ── a bullet chart ──────────────────────────────────────────────────────────


def render_bullets(chart: BulletChart) -> str:
    """Each weight as a bar, its band shaded and its target marked."""
    canvas = _Canvas()
    canvas.header(chart.frame)
    top = _header_height(chart.frame, canvas.width) + 34
    labels = max((_width(row.label, 12) for row in chart.rows), default=_D(60))
    left = int(max(_D(110), labels + _LEFT + 16))
    right, row_h = 160, 44
    reach = [row.value for row in chart.rows]
    reach += [row.target + row.band for row in chart.rows if row.target is not None
              and row.band is not None]  # fmt: skip
    ticks = nice_ticks(_ZERO, max([*reach, _D("0.01")]))
    x = _linear(_ZERO, ticks[-1], _D(left), _D(canvas.width - right))
    bottom = top + row_h * len(chart.rows)
    for tick in ticks:
        canvas.line(x(tick), top - 6, x(tick), bottom)
        canvas.text(x(tick), bottom + 16, _axis_label(tick, Scale.PERCENT, ticks), size=11,
                    anchor="middle", fill=INK_SECONDARY)  # fmt: skip
    for index, row in enumerate(chart.rows):
        middle = _D(top) + _D(row_h) * index + _D(row_h) / _TWO
        canvas.text(left - 12, middle + 4, row.label, size=12, anchor="end", bold=True)
        if row.target is not None and row.band is not None:
            low = max(row.target - row.band, _ZERO)
            canvas.rect(x(low), middle - 12, x(row.target + row.band) - x(low), 24, BAND,
                        radius=3)  # fmt: skip
        canvas.rect(x(_ZERO), middle - 5, x(row.value) - x(_ZERO), 10,
                    ALERT if row.alert else SERIES[0], radius=2)  # fmt: skip
        if row.target is not None:
            canvas.line(x(row.target), middle - 14, x(row.target), middle + 14, stroke=INK,
                        width="2")  # fmt: skip
        side = canvas.width - right + 14
        figure = percent(row.value)
        if row.target is not None:
            figure += f" vs {percent(row.target)}"
        canvas.text(side, middle, figure, size=12, bold=True)
        canvas.text(side, middle + 14, ("▲ " if row.alert else "") + row.status, size=11,
                    fill=ALERT if row.alert else INK_SECONDARY)  # fmt: skip
    height = canvas.notes(chart.frame, bottom + 26)
    return canvas.document(chart.frame, height)
