"""Global flags must work after the subcommand as well as before it.

`CLAUDE.md` requires every command to support --format, --as-of and the rest
("CLI shape"), and click only parses group-level options before the subcommand. This
is the shim, and these are the cases that keep it from changing the meaning of
anything else.
"""

from __future__ import annotations

import pytest

from portable_pt.argv import normalise_argv

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        # The case that motivated this: what a person actually types.
        (["holdings", "--format", "json"], ["--format", "json", "holdings"]),
        (
            ["--port", "p.port", "holdings", "--format", "json"],
            ["--port", "p.port", "--format", "json", "holdings"],
        ),
        # Sub-groups: the flag hops the whole path, not just the last word.
        (
            ["lot", "list", "AAPL", "--as-of", "2025-06-30"],
            ["--as-of", "2025-06-30", "lot", "list", "AAPL"],
        ),
        # Value-less flags.
        (["rebuild", "--dry-run"], ["--dry-run", "rebuild"]),
        (
            ["sell", "AAPL", "--qty", "10", "-v", "-v"],
            ["-v", "-v", "sell", "AAPL", "--qty", "10"],
        ),
        # Already correct: unchanged.
        (["--format", "json", "holdings"], ["--format", "json", "holdings"]),
        # Command options stay put.
        (
            ["buy", "AAPL", "--qty", "100", "--price", "185.64"],
            ["buy", "AAPL", "--qty", "100", "--price", "185.64"],
        ),
        # Mixed.
        (
            ["buy", "AAPL", "--qty", "100", "--format", "json", "--price", "1"],
            ["--format", "json", "buy", "AAPL", "--qty", "100", "--price", "1"],
        ),
        ([], []),
        (["--help"], ["--help"]),
    ],
)
def test_global_flags_move_ahead_of_the_subcommand(
    given: list[str], expected: list[str]
) -> None:
    assert normalise_argv(given) == expected


def test_the_equals_form_is_left_alone() -> None:
    """click already handles `--format=json` at group level, so leave it."""
    assert normalise_argv(["holdings", "--format=json"]) == [
        "holdings",
        "--format=json",
    ]


def test_nothing_after_the_end_of_options_marker_moves() -> None:
    """`--` is the conventional end of options and must stay inert."""
    assert normalise_argv(["query", "--", "--as-of", "x"]) == [
        "query",
        "--",
        "--as-of",
        "x",
    ]


def test_a_value_that_looks_like_a_global_flag_is_not_hijacked() -> None:
    """`--note --as-of` means a note whose text is "--as-of".

    Bizarre, but legal, and reinterpreting it would silently change what the
    user recorded on a ledger entry. The conservative rule leaves it alone.
    """
    assert normalise_argv(["buy", "AAPL", "--note", "--as-of"]) == [
        "buy",
        "AAPL",
        "--note",
        "--as-of",
    ]


def test_the_flag_still_moves_when_it_follows_a_known_global_flag() -> None:
    """Two globals in a row are both globals, not an option and its value."""
    assert normalise_argv(["holdings", "--dry-run", "--format", "json"]) == [
        "--dry-run",
        "--format",
        "json",
        "holdings",
    ]


# ── a subcommand's own option of a global flag's name ────────────────────────


def test_a_subcommands_own_option_is_not_taken_for_the_global_flag() -> None:
    """`pt price set --source` is the price's source, not the market-data source.

    Moved, it was read as the global flag and the price silently recorded as
    "manual"; `bmk schedule set` and `bmk event add` refused to run at all.
    """
    from portable_bmk.argv import normalise_argv as bmk_normalise

    assert normalise_argv(
        ["price", "set", "SPY", "--price", "1", "--source", "statement", "--format", "json"]
    ) == ["--format", "json", "price", "set", "SPY", "--price", "1", "--source", "statement"]
    assert bmk_normalise(["schedule", "set", "BIL", "--source", "fafnir", "--as-of", "x"]) == [
        "--as-of",
        "x",
        "schedule",
        "set",
        "BIL",
        "--source",
        "fafnir",
    ]


def test_a_global_flag_still_moves_past_a_subcommand_without_its_own() -> None:
    from portable_bmk.argv import normalise_argv as bmk_normalise

    assert normalise_argv(["price", "load", "--source", "fafnir"]) == [
        "--source",
        "fafnir",
        "price",
        "load",
    ]
    assert bmk_normalise(["refresh", "--source", "fafnir"]) == ["--source", "fafnir", "refresh"]


# ── after a subcommand's on/off flag ─────────────────────────────────────────


def test_a_global_flag_after_a_subcommands_switch_still_moves() -> None:
    """`--corrects` takes no value, so the `--yes` after it is the global flag.

    Left in place, `pt benchmark assign ... --corrects --yes` was refused with
    "No such option: --yes" (ADR 0056).
    """
    assert normalise_argv(
        ["benchmark", "assign", "X", "--reason", "r", "--corrects", "--yes"]
    ) == ["--yes", "benchmark", "assign", "X", "--reason", "r", "--corrects"]


def test_a_global_flag_after_an_unknown_option_is_still_its_value() -> None:
    assert normalise_argv(["buy", "AAPL", "--note", "--as-of"]) == [
        "buy",
        "AAPL",
        "--note",
        "--as-of",
    ]
