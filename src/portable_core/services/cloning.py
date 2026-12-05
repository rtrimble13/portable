"""A portfolio cloned to its holdings, its ledger and what values it. ADR 0057.

The clone keeps the accounts, the security master, the ledger and the lot
designations, which together are the holdings and how they came to be, and
the prices and valuation snapshots that value them. The configuration built
up around them is left behind. Derived state is not copied: the clone
replays its own ledger, and is refused unless that replay comes out as the
source's stored state, table by table, and every copied snapshot still holds.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from portable_core.clock import Clock
from portable_core.errors import PortfolioFileError, ValidationError
from portable_core.errors.kinds import E_CLONE_DIVERGED, E_PORTFOLIO_EXISTS
from portable_core.persistence.connection import create_portfolio, transaction
from portable_core.persistence.repositories import Repositories
from portable_core.services import snapshots
from portable_core.services.replay import ReplayEngine, derived_state_digests

__all__ = [
    "CLONED_META",
    "KEPT",
    "LEFT_BEHIND",
    "REPLAYED",
    "SCHEMA_OWNED",
    "SNAPSHOTS",
    "Clone",
    "clone",
]

#: Copied row for row, ids and all, in an order no foreign key objects to.
KEPT: Final[tuple[str, ...]] = (
    "account",
    # Replay reads it: every realized gain in a taxable account carries the
    # tax estimated at the schedule in force (ADR 0057 §3).
    "tax_rate_schedule",
    "instrument",
    "instrument_symbol_history",
    "instrument_option",
    "instrument_bond",
    "instrument_equivalence",
    "price",
    "corporate_action",
    "portfolio_event",
    "transaction",
    "lot_designation",
    # A snapshot reads it: each flow is flagged large under the policy in
    # force on its date (PORT-GIPS-B03), so the snapshots kept need it.
    "return_policy",
)

#: Copied after the replay: valued state, kept as `pt rebuild` keeps it (ADR 0024).
SNAPSHOTS: Final[tuple[str, ...]] = (
    "valuation_snapshot",
    "valuation_snapshot_price",
    "snapshot_flow",
)

#: Not copied. Configuration and the records of checks, which the owner did
#: not choose to keep, and which neither the replay nor a snapshot reads
#: (ADR 0057 §3). A table either of those reads belongs in KEPT.
LEFT_BEHIND: Final[tuple[str, ...]] = (
    "instrument_tax_character",
    "instrument_dividend_character",
    "benchmark",
    "benchmark_component",
    "benchmark_level",
    "benchmark_composition",
    "benchmark_level_restatement",
    "portfolio_benchmark",
    "risk_free_assignment",
    "asset_class",
    "classification",
    "classification_part",
    "allocation_policy",
    "allocation_target",
    "statement_position",
    "price_acceptance",
    "report_issue",
    "settings",
    "meta_change_log",
)

#: Rebuilt by the clone's own replay of its ledger (ADR 0010).
REPLAYED: Final[tuple[str, ...]] = (
    "position",
    "position_leg",
    "lot",
    "lot_basis_adjustment",
    "lot_disposition",
    "realized_gain",
    "wash_sale",
    "cash_balance",
)

#: Written by the schema itself, or by the clone from the source's facts.
SCHEMA_OWNED: Final[tuple[str, ...]] = ("meta", "schema_migration")

#: The `meta` keys the clone takes from its source. Its name and description
#: are the owner's; its stamps, version and schema are its own.
CLONED_META: Final[tuple[str, ...]] = ("inception_date", "base_currency", "fiscal_year_end")


@dataclass(frozen=True, slots=True)
class Clone:
    """What a clone kept, what it left behind, and the digest it replayed to."""

    path: Path
    name: str
    kept: Mapping[str, int]
    snapshots: Mapping[str, int]
    left_behind: Mapping[str, int]
    transactions_replayed: int
    warnings: tuple[str, ...]


def clone(
    source: Repositories,
    destination: Path,
    *,
    name: str,
    description: str | None,
    clock: Clock,
    portable_version: str,
    dry_run: bool = False,
) -> Clone:
    """Clone *source* to *destination*, or refuse and leave nothing there.

    Built in a temporary file beside *destination* and renamed onto it only
    once it passes (ADR 0057 §5). Under *dry_run* it is built, checked and
    deleted, so a dry run refuses exactly what the real one would.

    Raises:
        PortfolioFileError: *destination* exists.
        ValidationError: the source names a table this module does not
            account for, or the clone does not replay to the source's state
            (``PT-E-CLONE-DIVERGED``).
    """
    if destination.exists():
        raise PortfolioFileError(
            f"{destination} already exists",
            code=E_PORTFOLIO_EXISTS,
            remedy="Choose a path that does not exist. A clone never overwrites a file.",
            path=str(destination),
        )
    if not name.strip():
        raise ValidationError(
            "a clone needs a name of its own",
            remedy="Pass --name, so a report from the clone cannot be taken for its source.",
        )
    _refuse_unaccounted(source)

    building = destination.with_name(destination.name + ".partial")
    if building.exists():
        building.unlink()
    try:
        result = _build(
            source, building, destination, name, description, clock, portable_version
        )
        if dry_run:
            building.unlink()
        else:
            building.replace(destination)
    except BaseException:
        if building.exists():
            building.unlink()
        raise
    return result


def _refuse_unaccounted(source: Repositories) -> None:
    """A table nothing here names would fall out of every clone unnoticed (§6)."""
    known = {*KEPT, *SNAPSHOTS, *LEFT_BEHIND, *REPLAYED, *SCHEMA_OWNED}
    unknown = sorted(set(source.table_names()) - known)
    if unknown:
        raise ValidationError(
            f"the portfolio has tables a clone does not account for: {', '.join(unknown)}",
            remedy=(
                "This build of portable does not know whether a clone keeps them. "
                "Upgrade portable, or report it: services/cloning.py must name every table."
            ),
            tables=unknown,
        )


def _build(
    source: Repositories,
    building: Path,
    destination: Path,
    name: str,
    description: str | None,
    clock: Clock,
    portable_version: str,
) -> Clone:
    con, version = create_portfolio(building, clock=clock)
    try:
        if str(version) != source.meta.get("schema_version"):
            raise ValidationError(
                f"the source is at schema {source.meta.get('schema_version')}, "
                f"this build writes {version}",
                remedy="Run `pt migrate` on the source first.",
            )
        target = Repositories(con, clock=clock)
        with transaction(con):
            # Rows arrive by id, table by table; an option may name an
            # underlying, or a row a correction, that a later row supplies.
            # The keys are checked when the transaction commits.
            con.execute("PRAGMA defer_foreign_keys = ON")
            _write_meta(source, target, name, description, version, portable_version)
            kept = {table: target.copy_rows_from(source, table) for table in KEPT}
            replayed = ReplayEngine(target).rebuild()
            copied = {table: target.copy_rows_from(source, table) for table in SNAPSHOTS}
        _refuse_divergence(source, target, replayed.warnings)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()

    return Clone(
        path=destination,
        name=name,
        kept=kept,
        snapshots=copied,
        left_behind={table: source.row_count(table) for table in LEFT_BEHIND},
        transactions_replayed=replayed.transactions_replayed,
        warnings=_consequences(source),
    )


def _write_meta(
    source: Repositories,
    target: Repositories,
    name: str,
    description: str | None,
    version: int,
    portable_version: str,
) -> None:
    stamp = target.clock.stamp()
    values = {key: source.meta.get(key) for key in CLONED_META}
    missing = sorted(key for key, value in values.items() if value is None)
    if missing:
        raise ValidationError(
            f"the source has no {', '.join(missing)}",
            remedy="Run `pt validate` on the source; it names what is missing.",
        )
    for key, value in {
        "portfolio_name": name,
        "description": (source.meta.get("description") or "")
        if description is None
        else description,
        **values,
        "schema_version": str(version),
        "created_at": stamp,
        "updated_at": stamp,
        "portable_version": portable_version,
    }.items():
        assert value is not None
        target.meta.set(key, value)


def _refuse_divergence(
    source: Repositories, target: Repositories, unreplayable: tuple[str, ...]
) -> None:
    """The clone's book must be the source's book (ADR 0057 §4)."""
    stored = derived_state_digests(source)
    cloned = derived_state_digests(target)
    differing = sorted(t for t in set(stored) | set(cloned) if stored.get(t) != cloned.get(t))
    stale = snapshots.verify(target)
    if not (differing or unreplayable or stale):
        return
    raise ValidationError(
        "the clone does not replay to the source's book",
        code=E_CLONE_DIVERGED,
        remedy=(
            "Run `pt validate` on the source. A source that validates and still "
            "cannot be cloned is a bug in portable: report it."
        ),
        differing=differing,
        unreplayable=list(unreplayable),
        snapshots=stale[:20],
    )


def _consequences(source: Repositories) -> tuple[str, ...]:
    """What leaving the configuration behind does, said once (ADR 0057 §3)."""
    notes: list[str] = []
    if source.row_count("portfolio_benchmark"):
        notes.append("The benchmark was left behind: the clone's is Cash (0%) (ADR 0030).")
    if source.row_count("risk_free_assignment"):
        notes.append("The risk-free rate was left behind: a Sharpe ratio has no rate.")
    if source.row_count("instrument_tax_character"):
        notes.append(
            "Tax characters were left behind: `pert after-tax` refuses interest on an "
            "instrument until its character is declared (ADR 0053)."
        )
    if source.row_count("instrument_dividend_character"):
        notes.append(
            "Dividend characters were left behind: `pert after-tax` refuses a dividend "
            "payer until it is declared (ADR 0055)."
        )
    return tuple(notes)
