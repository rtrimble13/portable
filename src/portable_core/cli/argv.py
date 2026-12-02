"""Accept a CLI's global flags after the subcommand as well as before it.

**Every** command supports the global flags (``CLAUDE.md``, "CLI shape"):
``--format``, ``--as-of``, ``-v/-vv``, ``--quiet``, ``--no-color`` and, for a
CLI that has them, ``--source``, ``--offline``, ``--dry-run`` and ``--yes``.
Click parses group-level options only *before* the subcommand, so
``pt holdings --format json`` -- which is what a person types, and what an agent
generates -- fails with "No such option".

Declaring all of them on every command would work and would be one place per
command for one to be forgotten. Instead each CLI's entry point normalises
``argv`` once, moving its recognised global flags ahead of the subcommand, so
both orders behave identically. It lives here because every CLI needs it and
no CLI imports another.

The rule is deliberately conservative, and the reason is in
:func:`normalise_argv`.
"""

from __future__ import annotations

from collections.abc import Sequence, Set
from typing import Any

__all__ = ["normalise_argv", "options_declared_by", "switches_declared_by"]


def normalise_argv(
    argv: list[str],
    *,
    flags: Set[str],
    value_flags: Set[str],
    command: Any = None,
) -> list[str]:
    """Move global flags ahead of the subcommand.

    *flags* are the CLI's global flags that take no value, *value_flags* those
    that consume the following argument as their value.

    ``pt holdings --format json`` becomes ``pt --format json holdings``.

    Three rules keep this from changing the meaning of anything else:

    1. **Only exact matches** for the flags above move. ``--format=json`` is
       left alone, because click already handles the ``=`` form at group level
       and because moving it is unnecessary.
    2. **Nothing after ``--`` moves.** That is the conventional end-of-options
       marker and must stay inert.
    3. **A flag whose preceding arg is itself an unrecognised option does not
       move.** ``--note --as-of`` means a note whose text is ``--as-of``, which
       is bizarre but legal; leaving it in place preserves that meaning rather
       than silently reinterpreting it. Anybody who genuinely wants such a
       value should write ``--note=--as-of``, which rule 1 already leaves
       untouched.
    4. **A subcommand's own option is never moved.** Where *command*, the CLI's
       click command tree, is given, a global flag the subcommand being invoked
       also declares is left with it: ``pt price set X --source "statement"``
       is the price's source, not the market-data source. Moved, it was
       silently read as the global flag, and the price recorded as "manual".
    5. **After a subcommand's own on/off flag, a global flag still moves.**
       Where *command* is given, rule 3 does not apply to a flag that takes no
       value: ``pt benchmark assign ... --corrects --yes`` is two flags, and
       ``--yes`` cannot be ``--corrects``'s value.
    """
    if not argv:
        return argv

    leading: list[str] = []
    rest: list[str] = []
    index = 0
    seen_subcommand = False
    previous = ""

    while index < len(argv):
        arg = argv[index]

        if arg == "--":
            rest.extend(argv[index:])
            break

        if not seen_subcommand:
            # Before the subcommand, everything already parses correctly.
            leading.append(arg)
            if not arg.startswith("-") and previous not in value_flags:
                seen_subcommand = True
            previous = arg
            index += 1
            continue

        words = _subcommand_words(leading, rest)
        owned = options_declared_by(command, words) if command is not None else frozenset()
        switches = switches_declared_by(command, words) if command is not None else frozenset()
        movable = (arg in flags or arg in value_flags) and arg not in owned
        # Rule 3, narrowed by rule 5: an on/off flag of the subcommand takes no
        # value, so what follows it is never its value.
        preceded_by_unknown_option = (
            previous.startswith("-")
            and previous not in flags
            and previous not in value_flags
            and previous not in switches
        )

        if movable and not preceded_by_unknown_option:
            leading.insert(_insertion_point(leading), arg)
            if arg in value_flags and index + 1 < len(argv):
                leading.insert(_insertion_point(leading), argv[index + 1])
                index += 1
        else:
            rest.append(arg)

        previous = arg
        index += 1

    return [*leading, *rest]


def _subcommand_words(leading: Sequence[str], rest: Sequence[str]) -> list[str]:
    """The words from the subcommand on: the last non-flag of *leading*, then *rest*."""
    start = _insertion_point(list(leading))
    return [*leading[start:], *rest]


def _resolve(command: Any, words: Sequence[str]) -> Any | None:
    """The subcommand *words* name under the root *command*, or None for the root itself.

    *command* is a click command tree, as ``typer.main.get_command`` gives it.
    Read by attribute, not by class: Typer vendors its own click. *words* run
    from the subcommand on; each word that names a subcommand of the group
    reached so far descends into it, and the first that does not ends the
    walk. A word that is an option ends it too.
    """
    current = command
    walked = False
    for word in words:
        subcommands = getattr(current, "commands", None)
        if word.startswith("-") or not isinstance(subcommands, dict):
            break
        found = subcommands.get(word)
        if found is None:
            break
        current = found
        walked = True
    return current if walked else None


def options_declared_by(command: Any, words: Sequence[str]) -> frozenset[str]:
    """The options the subcommand *words* name declares itself (rule 4).

    Nothing is declared by the root group itself here: its options are the
    global flags.
    """
    found = _resolve(command, words)
    if found is None:
        return frozenset()
    return frozenset(
        str(opt)
        for param in found.params
        if param.param_type_name == "option"
        for opt in (*param.opts, *param.secondary_opts)
    )


def switches_declared_by(command: Any, words: Sequence[str]) -> frozenset[str]:
    """Those of the subcommand's own options that take no value: on/off flags (rule 5)."""
    found = _resolve(command, words)
    if found is None:
        return frozenset()
    return frozenset(
        str(opt)
        for param in found.params
        if param.param_type_name == "option"
        and (getattr(param, "is_flag", False) or getattr(param, "count", False))
        for opt in (*param.opts, *param.secondary_opts)
    )


def _insertion_point(leading: list[str]) -> int:
    """Just before the subcommand, which is the last non-flag arg collected."""
    for position in range(len(leading) - 1, -1, -1):
        if not leading[position].startswith("-"):
            return position
    return len(leading)
