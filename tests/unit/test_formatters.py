"""Output formatting, and the two return rules that live here by design.

GIPS acceptance tests:
    test_subyear_return_never_annualized   (PORT-GIPS-B07)
    test_every_return_carries_method_basis_and_period  (PORT-GIPS-H04)
"""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from portable_core.disclaimer import GIPS_DISCLAIMER
from portable_core.errors import GipsRefusalError, UsageError
from portable_core.formatters import (
    Column,
    ColumnKind,
    CommandResult,
    OutputFormat,
    ReturnValue,
    Table,
    content_hash,
    render,
)
from portable_core.formatters.numbers import machine, money, probability, quantity, rate

pytestmark = pytest.mark.unit

D = Decimal
STAMP = datetime(2026, 8, 27, 12, 0, tzinfo=UTC)


def holdings_result(*, disclaimer: str | None = None) -> CommandResult:
    return CommandResult(
        command="holdings",
        table=Table(
            columns=(
                Column("symbol", "Symbol", ColumnKind.TEXT),
                Column("quantity", "Qty", ColumnKind.QUANTITY),
                Column("price", "Price", ColumnKind.PRICE),
                Column("value", "Market Value", ColumnKind.MONEY),
                Column("weight", "Weight", ColumnKind.RATE),
                Column("cost", "Cost", ColumnKind.MONEY),
            ),
            rows=(
                {
                    "symbol": "AAPL",
                    "quantity": D("100.000000"),
                    "price": D("190.50"),
                    "value": D("19050.00"),
                    "weight": D("0.6350"),
                    "cost": D("18500.00"),
                },
                {
                    "symbol": "CASH",
                    "quantity": None,
                    "price": None,
                    "value": D("10950.00"),
                    "weight": D("0.3650"),
                    "cost": None,
                },
            ),
            title="Holdings as of 2026-06-30",
        ),
        as_of=date(2026, 6, 30),
        portfolio="Demo",
        disclaimer=disclaimer,
    )


def _render(result: CommandResult, fmt: OutputFormat) -> str:
    return render(result, fmt, stream=io.StringIO(), generated_at=STAMP)


# ── json ─────────────────────────────────────────────────────────────────────


def test_json_serialises_decimal_as_a_string_never_a_float() -> None:
    """A consumer parsing a JSON number as a float loses the guarantee.

    `json.dumps(Decimal("0.1"))` cannot be made to round-trip through a JSON
    number, so every Decimal leaves as a string and the raw text is checked
    for a bare numeric literal.
    """
    text = _render(holdings_result(), OutputFormat.JSON)
    payload = json.loads(text)
    row = payload["data"]["rows"][0]

    assert row["value"] == "19050.00"
    assert isinstance(row["value"], str)
    assert '"value": 19050' not in text


def test_json_preserves_full_stored_precision() -> None:
    """No rounding in a machine format. Trailing zeros carry significance."""
    payload = json.loads(_render(holdings_result(), OutputFormat.JSON))
    assert payload["data"]["rows"][0]["quantity"] == "100.000000"
    assert payload["data"]["rows"][0]["weight"] == "0.6350"


def test_json_null_is_explicit_and_is_not_zero() -> None:
    """CLAUDE.md: never let blank and zero mean the same thing."""
    payload = json.loads(_render(holdings_result(), OutputFormat.JSON))
    cash = payload["data"]["rows"][1]
    assert cash["quantity"] is None
    assert cash["cost"] is None
    assert cash["value"] == "10950.00"


def test_the_envelope_carries_the_documented_fields() -> None:
    payload = json.loads(_render(holdings_result(), OutputFormat.JSON))
    assert set(payload) >= {
        "schema_version",
        "command",
        "generated_at",
        "as_of",
        "portfolio",
        "data",
        "warnings",
        "disclaimer",
    }
    assert payload["as_of"] == "2026-06-30"
    assert payload["command"] == "holdings"


def test_the_disclaimer_is_a_field_not_a_rendered_string() -> None:
    """A consumer who drops it has to drop a named key.

    Losing a footnote off the end of a formatted block is invisible; deleting
    `payload["disclaimer"]` is not.
    """
    payload = json.loads(
        _render(holdings_result(disclaimer=GIPS_DISCLAIMER), OutputFormat.JSON)
    )
    assert payload["disclaimer"] == GIPS_DISCLAIMER
    assert GIPS_DISCLAIMER not in json.dumps(payload["data"])


def test_a_command_with_no_disclaimer_says_so_explicitly() -> None:
    """Absent and null must not look the same to a consumer."""
    payload = json.loads(_render(holdings_result(), OutputFormat.JSON))
    assert "disclaimer" in payload
    assert payload["disclaimer"] is None


def test_json_output_is_byte_identical_across_runs() -> None:
    """CLAUDE.md invariant 6, at the output boundary."""
    outputs = {_render(holdings_result(), OutputFormat.JSON) for _ in range(20)}
    assert len(outputs) == 1


def test_the_content_hash_ignores_the_clock_and_the_version() -> None:
    """PORT-GIPS-J01's error detection depends on this.

    Two runs of the same report must hash the same, or comparing hashes tells
    you only that time passed.
    """
    from portable_core.formatters.envelope import build_envelope

    early = build_envelope(holdings_result(), generated_at=STAMP)
    later = build_envelope(holdings_result(), generated_at=datetime(2027, 1, 1, tzinfo=UTC))
    assert early["generated_at"] != later["generated_at"]
    assert content_hash(early) == content_hash(later)


def test_the_content_hash_changes_when_a_number_changes() -> None:
    """A hash that never changed would prove nothing."""
    from portable_core.formatters.envelope import build_envelope

    baseline = build_envelope(holdings_result(), generated_at=STAMP)
    changed_result = holdings_result()
    assert changed_result.table is not None
    changed = build_envelope(
        CommandResult(
            command="holdings",
            table=Table(
                columns=changed_result.table.columns,
                rows=({**changed_result.table.rows[0], "value": D("19050.01")},),
            ),
        ),
        generated_at=STAMP,
    )
    assert content_hash(baseline) != content_hash(changed)


# ── csv ──────────────────────────────────────────────────────────────────────


def test_csv_is_rfc4180_with_a_header_and_no_formatting() -> None:
    text = _render(holdings_result(), OutputFormat.CSV)
    lines = text.split("\r\n")
    assert lines[0] == "Symbol,Qty,Price,Market Value,Weight,Cost"
    assert lines[1] == "AAPL,100.000000,190.50,19050.00,0.6350,18500.00"
    assert "," in text and "$" not in text


def test_csv_renders_null_as_empty_and_never_as_zero() -> None:
    """A spreadsheet sums an empty cell as nothing and a zero as a zero."""
    lines = _render(holdings_result(), OutputFormat.CSV).split("\r\n")
    assert lines[2] == "CASH,,,10950.00,0.3650,"


# ── markdown ─────────────────────────────────────────────────────────────────


def test_markdown_aligns_numeric_columns_right() -> None:
    text = _render(holdings_result(), OutputFormat.MARKDOWN)
    assert "| Symbol | Qty | Price | Market Value | Weight | Cost |" in text
    assert "|:---|---:|---:|---:|---:|---:|" in text
    assert "| AAPL | 100 | 190.50 | 19,050.00 | 63.50% | 18,500.00 |" in text


def test_markdown_renders_null_as_an_em_dash() -> None:
    text = _render(holdings_result(), OutputFormat.MARKDOWN)
    assert "| CASH | — | — | 10,950.00 | 36.50% | — |" in text


def test_the_wrapped_disclaimer_survives_the_lint_rule_that_protects_it() -> None:
    """The rendered form must still match the allow-listed canonical text.

    A wrap that breaks a hyphenated word defeats the match and makes the
    compliance-language rule fire on a correct report -- invisible until it
    happens. See portable_core.disclaimer.WRAP_KWARGS.
    """
    from portable_core.lint.gips_language import _DISCLAIMER_RE

    text = _render(holdings_result(disclaimer=GIPS_DISCLAIMER), OutputFormat.MARKDOWN)
    assert "> Returns are calculated" in text
    assert _DISCLAIMER_RE.search(text) is not None


# ── table ────────────────────────────────────────────────────────────────────


def test_the_table_format_degrades_to_plain_text_off_a_tty() -> None:
    """A pipe or a CI log gets plain text without anybody passing a flag."""
    text = _render(holdings_result(), OutputFormat.TABLE)
    assert "\x1b[" not in text, "no ANSI escapes when the stream is not a terminal"
    assert "AAPL" in text and "19,050.00" in text


def test_no_color_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    from portable_core.formatters import supports_color

    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    stream = Tty()
    assert supports_color(stream) is True
    assert supports_color(stream, no_color=True) is False
    monkeypatch.setenv("NO_COLOR", "1")
    assert supports_color(stream) is False


def test_an_empty_table_says_so_rather_than_printing_nothing() -> None:
    result = CommandResult(
        command="holdings",
        table=Table(columns=(Column("symbol", "Symbol"),), rows=()),
    )
    assert "(no rows)" in _render(result, OutputFormat.TABLE)


# ── the two return rules ─────────────────────────────────────────────────────


@pytest.mark.gips
@pytest.mark.parametrize(
    ("start", "days", "annualized", "allowed"),
    [
        (date(2025, 1, 1), 1, True, False),
        (date(2025, 1, 1), 30, True, False),
        (date(2025, 1, 1), 364, True, False),
        # A day short of a year: 2024 has a 29 February (ADR 0045 §5).
        (date(2023, 12, 31), 365, True, False),
        (date(2025, 1, 1), 365, True, True),
        (date(2023, 12, 31), 366, True, True),
        (date(2025, 1, 1), 1, False, True),  # not annualized: fine at any length
        (date(2025, 1, 1), 364, False, True),
    ],
    ids=[
        "1-day",
        "1-month",
        "364-days",
        "365-days-across-29-feb",
        "365-days",
        "366-days",
        "1-day-cumulative",
        "364-days-cumulative",
    ],
)
def test_subyear_return_never_annualized(
    start: date, days: int, annualized: bool, allowed: bool
) -> None:
    """PORT-GIPS-B07 -- unconditional, and enforced in the formatter.

    Firms 2.A.12 / Asset Owners 22.A.9. It binds the since-inception
    money-weighted return too, which is the one place the natural
    implementation returns an annualized rate by construction
    (PORT-GIPS-C03).

    The check lives here because anywhere else, a call site would eventually
    be added that does not call it. A year is counted by anniversary: 365 days
    from the end of 2023-12-31 is the end of 2024-12-30, a day short.
    """
    from datetime import timedelta

    value = ReturnValue(
        value=D("0.05"),
        method="twr",
        basis="net_of_fees",
        period_start=start,
        period_end=start + timedelta(days=days),
        is_annualized=annualized,
    )

    if allowed:
        assert "%" in render_return_safe(value)
    else:
        with pytest.raises(GipsRefusalError) as exc:
            render_return_safe(value)
        assert exc.value.code == "PT-E-GIPS-ANNUALIZE-SUB-YEAR"
        assert exc.value.context["requirement"] == "PORT-GIPS-B07"
        assert exc.value.exit_code == 4


def render_return_safe(value: ReturnValue) -> str:
    from portable_core.formatters import render_return

    return render_return(value)


@pytest.mark.gips
def test_every_return_carries_method_basis_and_period() -> None:
    """PORT-GIPS-H04 -- there is no way to render a bare number.

    A return without its basis is not interpretable, and a reader given one
    will assume whichever basis flatters the manager.
    """
    value = ReturnValue(
        value=D("0.0842"),
        method="twr",
        basis="net_of_fees",
        period_start=date(2024, 1, 1),
        period_end=date(2024, 12, 31),
    )
    rendered = render_return_safe(value)
    assert "8.42%" in rendered
    assert "TWR" in rendered
    assert "net-of-fees" in rendered

    payload = machine(value)
    assert isinstance(payload, dict)
    assert set(payload) >= {
        "value",
        "method",
        "basis",
        "period_start",
        "period_end",
        "is_annualized",
    }
    assert payload["value"] == "0.0842"


@pytest.mark.gips
def test_supplemental_returns_are_labelled_as_such() -> None:
    """PORT-GIPS-H08 -- after-tax, model, and backtested results, always."""
    value = ReturnValue(
        value=D("0.06"),
        method="after_tax_twr",
        basis="net_of_fees",
        period_start=date(2024, 1, 1),
        period_end=date(2024, 12, 31),
        is_supplemental=True,
    )
    assert "SUPPLEMENTAL" in render_return_safe(value)


@pytest.mark.gips
def test_an_estimated_return_cannot_be_shown_as_a_measurement() -> None:
    """ADR 0044 §2: the marker travels with the value. Every human format renders
    it, and the machine form carries it whether or not it is set."""
    measured = ReturnValue(
        value=D("0.3668"),
        method="twr",
        basis="net_of_fees",
        period_start=date(2023, 12, 31),
        period_end=date(2024, 12, 31),
    )
    estimated = ReturnValue(
        value=D("0.3668"),
        method="twr",
        basis="net_of_fees",
        period_start=date(2023, 12, 31),
        period_end=date(2024, 12, 31),
        is_estimated=True,
    )
    assert render_return_safe(estimated) == "36.68% (TWR, net-of-fees, ESTIMATED)"
    assert "ESTIMATED" not in render_return_safe(measured)
    assert machine(estimated)["is_estimated"] is True  # type: ignore[index]
    assert machine(measured)["is_estimated"] is False  # type: ignore[index]


# ── number rules ─────────────────────────────────────────────────────────────


def test_negatives_use_a_leading_minus_consistently() -> None:
    """One convention, chosen and applied. A lone ')' at a line break is worse."""
    assert money(D("-1234.5")) == "-1,234.50"
    assert rate(D("-0.05")) == "-5.00%"


def test_small_returns_render_in_basis_points() -> None:
    """ "0.03%" and "3 bps" are the same number; only one reads in a column."""
    assert rate(D("0.0003")) == "3.0 bps"
    assert rate(D("0.05")) == "5.00%"


def test_a_whole_share_count_is_not_padded_to_six_places() -> None:
    """Padding reads as a precision claim nobody made."""
    assert quantity(D("100.000000")) == "100"
    assert quantity(D("100.5")) == "100.5"
    assert quantity(D("1234567")) == "1,234,567"


def test_a_sub_penny_price_does_not_floor_to_zero() -> None:
    """A back-adjusted series and a deep OTM option genuinely trade there."""
    from portable_core.formatters import price

    assert price(D("0.0003123")) == "0.0003123"
    assert price(D("190.5")) == "190.50"


@pytest.mark.gips
def test_a_return_in_csv_is_its_value_with_the_marks_that_must_stay() -> None:
    """A spreadsheet gets a number, at full precision. A supplemental figure
    (PORT-GIPS-H08) and an estimate (ADR 0044 §2) keep their mark in the cell,
    where no header can lose it."""
    from portable_core.formatters.renderers import _csv_value

    def value(*, supplemental: bool = False, estimated: bool = False) -> ReturnValue:
        return ReturnValue(
            value=D("0.015116379517053181739202770147680"),
            method="twr",
            basis="net_of_fees",
            period_start=date(2024, 12, 31),
            period_end=date(2025, 12, 31),
            is_supplemental=supplemental,
            is_estimated=estimated,
        )

    assert _csv_value(value()) == "0.015116379517053181739202770147680"
    assert _csv_value(value(supplemental=True)).endswith(" SUPPLEMENTAL")
    assert _csv_value(value(estimated=True)).endswith(" ESTIMATED")


@pytest.mark.gips
def test_port_gips_b07_binds_the_machine_formats_too() -> None:
    """JSON and CSV do not go through render_return, so each checks for itself."""
    from portable_core.formatters.renderers import _csv_value

    annualized = ReturnValue(
        value=D("0.05"),
        method="twr",
        basis="net_of_fees",
        period_start=date(2023, 12, 31),
        period_end=date(2024, 12, 30),
        is_annualized=True,
    )
    for machine_format in (machine, _csv_value):
        with pytest.raises(GipsRefusalError) as refused:
            machine_format(annualized)
        assert refused.value.code == "PT-E-GIPS-ANNUALIZE-SUB-YEAR"


# ── a page of sections (ADR 0052) ────────────────────────────────────────────


def _page() -> CommandResult:
    def section(title: str, value: str) -> Table:
        return Table(
            columns=(Column("name", "Name"), Column("value", "Value", ColumnKind.RATE)),
            rows=({"name": title.lower(), "value": Decimal(value)},),
            title=title,
            footnotes=(f"{title} footnote.",),
        )

    return CommandResult(
        command="summary",
        sections=(section("First", "0.01"), section("Second", "0.02")),
        notes=("A note for the page.",),
        disclaimer=GIPS_DISCLAIMER,
    )


@pytest.mark.parametrize("fmt", [OutputFormat.TABLE, OutputFormat.MARKDOWN])
def test_sections_render_in_order_with_their_footnotes_then_the_page_notes(
    fmt: OutputFormat,
) -> None:
    text = _render(_page(), fmt)
    order = [
        text.index(marker)
        for marker in (
            "First",
            "1.00%",
            "First footnote.",
            "Second",
            "2.00%",
            "Second footnote.",
            "A note for the page.",
            "Returns are calculated",
        )
    ]
    assert order == sorted(order)


def test_a_page_of_sections_is_not_one_csv() -> None:
    with pytest.raises(UsageError, match="several tables"):
        _render(_page(), OutputFormat.CSV)


def test_a_probability_is_never_shown_as_zero() -> None:
    """A p-value below 0.0001 says so: ``0.0000`` would claim a certainty no test gives."""
    assert probability(Decimal("0.6775866262921265")) == "0.6776"
    assert probability(Decimal("1")) == "1.0000"
    assert probability(Decimal("0")) == "0.0000"
    assert probability(Decimal("2.1E-17")) == "< 0.0001"
    assert probability(None) == "—"
