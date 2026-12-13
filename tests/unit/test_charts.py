"""The chart formatter: ``Decimal`` scales, labels, refusals and bytes. ADR 0066.

Each form is drawn from values built here, not from a portfolio, so what is
tested is the drawing alone: that a refused group is never a bar, that a label
cannot break the document, and that the same chart is the same bytes.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree

import pytest

from portable_core.disclaimer import GIPS_DISCLAIMER
from portable_core.formatters.charts import (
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
    nice_ticks,
    percent,
    render,
)

pytestmark = pytest.mark.unit

D = Decimal
SVG = "{http://www.w3.org/2000/svg}"


def _frame(title: str = "A chart") -> Frame:
    return Frame(
        title, "Time-weighted, net-of-fees", ("Source: a test.",), "A chart, described."
    )


def _line() -> LineChart:
    return LineChart(
        frame=_frame("Growth of 100"),
        lines=(
            Line(
                "Portfolio",
                ((date(2021, 1, 3), D(100)), (date(2021, 1, 31), D("101.5")),
                 (date(2021, 2, 28), D("99.25")), (date(2021, 3, 31), D("104"))),
            ),
            Line(
                "Benchmark",
                ((date(2021, 1, 3), D(100)), (date(2021, 1, 31), D(100)),
                 (date(2021, 2, 28), D("100.5")), (date(2021, 3, 31), D("101"))),
                stand_in=(True, False, False),
                slot=1,
            ),
        ),
        scale=Scale.LEVEL,
        baseline=D(100),
        marker=Marker(date(2021, 2, 28), D("99.25"), "Low"),
        stand_in_label="Benchmark: Cash (0%)",
    )  # fmt: skip


def _bars(*, refused: bool = True) -> BarChart:
    return BarChart(
        frame=_frame("Trailing returns"),
        series=("Portfolio", "Benchmark"),
        groups=(
            BarGroup("YTD", None, (Bar(D("0.0151")), Bar(D("0.1436")))),
            BarGroup("3 yr", "annualized", (Bar(D("0.1112")), Bar(None))),
            BarGroup(
                "5 yr", None, (Bar(None), Bar(None)), refused="Refused" if refused else None
            ),
        ),
    )


def _parse(svg: str) -> ElementTree.Element:
    return ElementTree.fromstring(svg)


# ── numbers ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        (D(0), D("0.15"), ["0", "0.05", "0.1", "0.15"]),
        (D("-0.124"), D("0.164"), ["-0.2", "-0.1", "0", "0.1", "0.2"]),
        (D(90), D("138.7"), ["90", "100", "110", "120", "130", "140"]),
        (D("-0.151"), D(0), ["-0.2", "-0.15", "-0.1", "-0.05", "0"]),
    ],
)
def test_ticks_are_round_steps_covering_the_values(
    low: Decimal, high: Decimal, expected: list[str]
) -> None:
    ticks = nice_ticks(low, high)
    assert [format(t, "f") for t in ticks] == expected
    assert ticks[0] <= low and ticks[-1] >= high


def test_ticks_widen_a_single_value() -> None:
    ticks = nice_ticks(D(0), D(0))
    assert ticks[0] < 0 < ticks[-1]


@pytest.mark.parametrize(
    ("value", "signed", "expected"),
    [
        (D("0.15116"), True, "+15.1%"),
        (D("-0.12376"), False, "\u221212.4%"),
        (D("0.0065657"), True, "+0.66%"),
        # Two places under 1%, unless rounding reaches 1%: then one, as above it.
        (D("-0.009951"), False, "\u22121.0%"),
        (D(0), True, "0.0%"),
        # Half-even, as pert rounds.
        (D("0.00125"), False, "0.12%"),
    ],
)
def test_percent_rounds_for_the_eye(value: Decimal, signed: bool, expected: str) -> None:
    assert percent(value, signed=signed) == expected


# ── the document ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("chart", [_line(), _bars()], ids=["line", "bars"])
def test_the_same_chart_is_the_same_bytes(chart: LineChart | BarChart) -> None:
    assert render(chart) == render(chart)


def test_every_chart_carries_its_title_and_the_disclaimer() -> None:
    root = _parse(render(_line()))
    assert root.findtext(f"{SVG}title") == "Growth of 100"
    desc = root.findtext(f"{SVG}desc")
    assert desc is not None and GIPS_DISCLAIMER in desc


def test_labels_are_escaped() -> None:
    hostile = Frame("<script>&", "a < b & c", ('"quoted" & <b>',), "x > y")
    chart = BulletChart(
        hostile, (BulletRow("<x>", D("0.5"), D("0.5"), D("0.05"), "ok", False),)
    )
    svg = render(chart)
    root = _parse(svg)  # well-formed
    assert root.findtext(f"{SVG}title") == "<script>&"
    assert "<script>" not in svg


def test_coordinates_are_decimal_text_to_one_place() -> None:
    svg = render(_line())
    numbers = re.findall(r' (?:x|y|x1|y1|x2|y2|cx|cy|width|height)="([^"]+)"', svg)
    assert numbers
    for text in numbers:
        assert re.fullmatch(r"-?\d+(\.\d)?", text), text


def test_a_stand_in_stretch_is_dotted_and_labelled() -> None:
    svg = render(_line())
    assert 'stroke-dasharray="2 4"' in svg
    assert "Benchmark: Cash (0%)" in svg


# ── refusals ────────────────────────────────────────────────────────────────


def test_a_refused_group_is_hatched_and_never_a_bar() -> None:
    """PORT-GIPS-B07 and the refusal rule: a refusal is never drawn as zero."""
    refused = render(_bars(refused=True))
    assert "url(#pt-hatch)" in refused
    assert "Refused" in refused
    root = _parse(refused)
    bars = [
        rect
        for rect in root.iter(f"{SVG}rect")
        if rect.get("fill") in ("#257de0", "#f47230") and rect.get("width") != "12"
        and rect.get("width") != "8"
    ]  # fmt: skip
    # YTD's two bars and 3 yr's portfolio bar; the 3 yr benchmark and 5 yr have none.
    assert len(bars) == 3


def test_a_missing_value_is_an_em_dash_not_a_zero() -> None:
    svg = render(_bars())
    texts = [t.text for t in _parse(svg).iter(f"{SVG}text")]
    assert texts.count("—") == 3  # 3 yr benchmark, 5 yr both
    assert "0.0%" not in texts


def test_a_refused_month_is_hatched() -> None:
    chart = Heatmap(
        frame=_frame("Monthly returns"),
        columns=tuple("JFMAMJJASOND"),
        total_header="Year",
        rows=(
            HeatRow(
                "2025",
                (HeatCell(D("0.012")), HeatCell(None, refused=True)) + (None,) * 10,
                HeatCell(None, refused=True),
            ),
        ),
    )
    svg = render(chart)
    assert svg.count("url(#pt-hatch)") == 2
    assert "1.2%" in svg


def test_a_class_outside_its_band_is_marked() -> None:
    chart = BulletChart(
        _frame("Allocation"),
        (
            BulletRow("cash", D("0.3867"), D("0.35"), D("0.03"), "above its band", True),
            BulletRow("equity", D("0.55"), D("0.55"), D("0.05"), "inside its band", False),
            BulletRow("gold", D("0.06"), None, None, "no target", False),
        ),
    )
    svg = render(chart)
    assert "▲ above its band" in svg
    assert "38.7% vs 35.0%" in svg
    assert "6.0%<" in svg  # no target: no "vs"
