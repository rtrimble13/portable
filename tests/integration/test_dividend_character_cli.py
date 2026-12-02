"""`pt instrument dividend-character`, through the real CLI (ADR 0055).

And the option named like a global flag that `pt price set` declares itself:
its `--source` is the price's, not the market-data source.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration.conftest import CliRunner

pytestmark = pytest.mark.integration


def _with_ko(run_pt: CliRunner, portfolio: Path) -> str:
    port = str(portfolio)
    run_pt("--port", port, "instrument", "add", "KO", "--type", "equity", "--yes")
    return port


def test_adr_0055_a_dividend_character_is_declared_shown_and_corrected(
    run_pt: CliRunner, portfolio: Path
) -> None:
    port = _with_ko(run_pt, portfolio)
    set_ = ("instrument", "dividend-character", "set", "KO", "--effective-from", "2024-01-02")
    declared = run_pt(
        "--port", port, *set_, "--qualified-share", "0", "--reference", "Owner", "--yes"
    )
    assert declared.data == {
        "symbol": "KO",
        "effective_from": "2024-01-02",
        "qualified_share": "0",
        "source": "Owner",
        "corrects": False,
    }
    refused = run_pt(
        "--port", port, *set_, "--qualified-share", "1", "--reference", "x", "--yes", expect=4
    )
    assert "already declared" in refused.stdout + refused.stderr
    run_pt(
        "--port",
        port,
        *set_,
        "--qualified-share",
        "1",
        "--reference",
        "1099-DIV 2024, box 1b / 1a",
        "--yes",
        "--corrects",
    )
    shown = run_pt("--port", port, "instrument", "dividend-character", "show")
    assert shown.data["rows"] == [
        {
            "symbol": "KO",
            "effective_from": "2024-01-02",
            "qualified_share": "1",
            "source": "1099-DIV 2024, box 1b / 1a",
        }
    ]


def test_price_set_records_its_own_source_not_the_market_data_flag(
    run_pt: CliRunner, portfolio: Path
) -> None:
    """Was recorded as "manual": the global --source took the value."""
    port = _with_ko(run_pt, portfolio)
    set_price = run_pt(
        "--port", port, "price", "set", "KO", "--price", "60.00", "--date", "2024-01-03",
        "--source", "broker statement", "--yes",
    )  # fmt: skip
    assert set_price.data["source"] == "broker statement"
