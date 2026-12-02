"""Portfolio-level commands: init, info, migrate, validate, rebuild, export, import."""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer

from portable_core import __version__
from portable_core.cli.context import parse_date
from portable_core.cli.runner import dry_run_note
from portable_core.domain.periods import FiscalYearEnd
from portable_core.errors import PortfolioFileError, UsageError, ValidationError
from portable_core.errors.kinds import (
    E_FISCAL_YEAR_END,
    E_INVARIANT_BROKEN,
    E_PORTFOLIO_EXISTS,
    E_REPLAY_MISMATCH,
    E_SNAPSHOT_STALE,
)
from portable_core.formatters import Column, ColumnKind, CommandResult, Table
from portable_core.persistence.connection import (
    open_portfolio,
    scratch_transaction,
    transaction,
)
from portable_core.persistence.repositories import Repositories
from portable_core.schema import migrations as M
from portable_core.services import cloning, designations, snapshots, wash_sales
from portable_core.services.replay import ReplayEngine, derived_state_digests, state_on
from portable_pt import state
from portable_pt.commands._shared import dispatch

app = typer.Typer(help="Portfolio-level operations.", no_args_is_help=True)


@app.command()
def init(
    file: Annotated[Path, typer.Argument(help="Path to the new .port file.")],
    name: Annotated[str, typer.Option("--name", help="Portfolio name.")],
    inception: Annotated[str, typer.Option("--inception", help="Inception date (YYYY-MM-DD).")],
    base_currency: Annotated[
        str, typer.Option("--base-currency", help="ISO 4217 code. USD only in v0.1.")
    ] = "USD",
    fiscal_year_end: Annotated[
        str,
        typer.Option(
            "--fiscal-year-end",
            help=(
                "MM-DD, the last day of a month (02-28 is February's, in every year). "
                "Annual boundaries derive from this, never from --as-of."
            ),
        ),
    ] = "12-31",
    description: Annotated[
        str, typer.Option("--description", help="Required on every report (PORT-GIPS-I01).")
    ] = "",
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file.")] = False,
) -> None:
    """Create a new portfolio file."""
    options = state.current_options()

    def action() -> CommandResult:
        if file.exists() and not force:
            raise PortfolioFileError(
                f"{file} already exists",
                code=E_PORTFOLIO_EXISTS,
                remedy="Choose another path, or pass --force to overwrite it.",
                path=str(file),
            )

        inception_date = parse_date(inception, what="--inception")
        assert inception_date is not None
        _fiscal_year_end(fiscal_year_end)

        if base_currency.upper() != "USD":
            raise ValidationError(
                f"base currency {base_currency!r} is not supported in v0.1",
                remedy=(
                    "USD only for now. The currency column is carried on every row so "
                    "multi-currency is an extension rather than a migration; see the "
                    "roadmap."
                ),
                currency=base_currency,
            )

        if options.dry_run:
            return dry_run_note(
                CommandResult(
                    command="init",
                    data={
                        "path": str(file),
                        "name": name,
                        "inception_date": inception_date.isoformat(),
                        "schema_version": M.CURRENT_SCHEMA_VERSION,
                    },
                )
            )

        if file.exists() and force:
            file.unlink()

        con = open_portfolio(file, must_exist=False)
        try:
            version = M.initialise(con)
            repos = Repositories(con)
            stamp = repos.clock.stamp()
            with transaction(con):
                for key, value in {
                    "portfolio_name": name,
                    "description": description,
                    "inception_date": inception_date.isoformat(),
                    "base_currency": base_currency.upper(),
                    "fiscal_year_end": fiscal_year_end,
                    "schema_version": str(version),
                    "created_at": stamp,
                    "updated_at": stamp,
                    "portable_version": __version__,
                }.items():
                    repos.meta.set(key, value)
        finally:
            con.close()

        return CommandResult(
            command="init",
            data={
                "path": str(file),
                "name": name,
                "inception_date": inception_date.isoformat(),
                "base_currency": base_currency.upper(),
                "fiscal_year_end": fiscal_year_end,
                "schema_version": version,
            },
            portfolio=name,
        )

    dispatch(action)


def _fiscal_year_end(text: str) -> FiscalYearEnd:
    """`--fiscal-year-end`, refused unless it names a month end. ADR 0045 §2.

    Annual and quarterly boundaries are derived from it (`PORT-GIPS-A04`),
    so a value that names no month end would give no boundary to derive.
    """
    try:
        return FiscalYearEnd.parse(text)
    except ValueError as exc:
        raise UsageError(
            f"--fiscal-year-end {exc}",
            code=E_FISCAL_YEAR_END,
            remedy=(
                "A fiscal year ends on the last day of a month: 12-31 for a calendar "
                "year, or 03-31, 06-30, 09-30 and so on. 02-28 is the end of February "
                "in every year, leap or not. A 52/53-week fiscal year is not "
                "supported (ADR 0045 §2)."
            ),
            value=text,
        ) from None


@app.command()
def info() -> None:
    """Summary: accounts, cash and open positions as of --as-of.

    The transaction count and the last valuation date describe the file, not
    the date: every ledger row it holds and its latest stored snapshot.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        meta = repos.meta.all()
        accounts = repos.accounts.all()

        from portable_core.decimals import money_context
        from portable_core.native import implementation

        # Cash and open positions are derived state, so they are read as they
        # stood on --as-of (ADR 0021). Read from stored state they would be
        # today's figures under a past date's label.
        def read() -> tuple[dict[int, Decimal], int]:
            balances = {
                a.account_id: repos.valuations.cash(a.account_id, currency=a.currency)[0]
                for a in accounts
            }
            return balances, len(repos.positions.all(open_only=True))

        as_of_state = state_on(repos, ctx.as_of, read)
        balances, open_positions = as_of_state.results[0]
        with money_context():
            cash = sum(balances.values(), Decimal("0.00"))

        last_valuation = max(
            (
                d
                for d in (repos.valuations.latest_snapshot_date(a.account_id) for a in accounts)
                if d is not None
            ),
            default=None,
        )

        return CommandResult(
            command="info",
            table=Table(
                columns=(
                    Column("name", "Account", ColumnKind.TEXT),
                    Column("account_type", "Type", ColumnKind.TEXT),
                    Column("custodian", "Custodian", ColumnKind.TEXT),
                    Column("cash", "Cash", ColumnKind.MONEY),
                    Column("status", "Status", ColumnKind.TEXT),
                ),
                rows=tuple(
                    {
                        "name": a.name,
                        "account_type": str(a.account_type),
                        "custodian": a.custodian,
                        "cash": balances[a.account_id],
                        "status": str(a.status),
                    }
                    for a in accounts
                ),
                title=f"{meta.get('portfolio_name', '(unnamed)')}",
            ),
            data={
                "portfolio_name": meta.get("portfolio_name"),
                "description": meta.get("description"),
                "inception_date": meta.get("inception_date"),
                "base_currency": meta.get("base_currency"),
                "fiscal_year_end": meta.get("fiscal_year_end"),
                "schema_version": M.schema_version(repos.con),
                "portable_version": __version__,
                "native_implementation": implementation(),
                "accounts": len(accounts),
                "open_positions": open_positions,
                "transactions": repos.transactions.count(),
                "total_cash": cash,
                "last_valuation": last_valuation.isoformat() if last_valuation else None,
                "as_of": ctx.as_of.isoformat(),
                # Issue #39: say so, because an offline session answers from the
                # cache and a missing price there is not an outage.
                "offline": ctx.options.offline,
            },
            warnings=tuple(as_of_state.warnings),
            as_of=ctx.as_of,
            portfolio=meta.get("portfolio_name"),
        )

    dispatch(action)


def _recovery_data(recovery: designations.Recovery) -> dict[str, object]:
    return {
        "recorded": len(recovery.rows),
        "agreed": recovery.agreed,
        "pending": [
            {
                "txn_id": row.txn_id,
                "trade_date": row.trade_date.isoformat(),
                "written": row.spec,
                "as_written": row.as_written,
                "as_read": row.as_read,
                "note": row.note,
            }
            for row in recovery.pending
        ],
    }


def _recovery_warnings(recovery: designations.Recovery) -> tuple[str, ...]:
    """Say, loudly, which old sales need the owner before replay applies them."""
    if not recovery.pending:
        return ()
    return (
        f"{len(recovery.pending)} sale(s) designated lots by id, and what those ids "
        "mean could not be settled from the ledger alone (ADR 0036). Each is refused "
        "by replay until you decide it: `pt lot designation list --pending`, then "
        "`pt lot designation resolve`.",
        *(
            f"txn {row.txn_id} ({row.trade_date.isoformat()}, {row.spec}): {row.note}"
            for row in recovery.pending
        ),
    )


@app.command()
def migrate(
    no_backup: Annotated[
        bool,
        typer.Option("--no-backup", help="Skip the automatic backup. Rarely a good idea."),
    ] = False,
) -> None:
    """Upgrade the portfolio's schema, taking a backup first."""
    options = state.current_options()

    def action() -> CommandResult:
        ctx = state.with_portfolio(check_schema=False)
        repos = ctx.require_portfolio()
        path = Path(str(ctx.config.get("port")))

        before, after, pending, backup = M.migrate(
            repos.con, path, backup=not no_backup, dry_run=options.dry_run
        )
        data: dict[str, object] = {
            "from_version": before,
            "to_version": after,
            "applied": [f"{m.version:04d}_{m.name}" for m in pending],
            "backup": str(backup) if backup else None,
        }
        if options.dry_run:
            # A migration writes a file, so its dry run reports rather than
            # rehearses on it (ADR 0026 §4). Recovery needs the migrated
            # schema, so the ledger is read from a migrated copy in memory.
            with M.rehearsed(repos.con, clock=repos.clock) as copy:
                data["old_designations"] = len(
                    designations.old_designations(
                        Repositories(copy, clock=repos.clock).transactions.in_ledger_order()
                    )
                )
            return dry_run_note(CommandResult(command="migrate", data=data))

        # ADR 0036. Record what each designation by lot id meant, then rebuild:
        # schema 10 leaves derived state empty, and replay reads the recorded
        # meanings. Run even with no migration pending, so a pass that stopped
        # part-way is finished by the next one.
        with transaction(repos.con):
            recovery = designations.recover(repos)
            outcome = ReplayEngine(repos).rebuild() if pending or recovery.rows else None
        data["designations"] = _recovery_data(recovery)
        data["rebuilt"] = outcome is not None
        return CommandResult(
            command="migrate",
            data=data,
            warnings=(
                _recovery_warnings(recovery)
                + (outcome.warnings if outcome else ())
                # ADR 0037, decision 7: said on the rebuild after migrating.
                + (wash_sales.custodian_overlaps(repos) if outcome else ())
            ),
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


@app.command()
def validate(
    strict: Annotated[
        bool, typer.Option("--strict", help="Treat warnings as failures too.")
    ] = False,
) -> None:
    """Check every invariant, and report exactly what is wrong.

    Exits 4 when an invariant is broken. This is the command to run after any
    surprising number, and after any upgrade.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        engine = ReplayEngine(repos)

        problems: list[tuple[str, str]] = []
        warnings: list[str] = []

        for problem in M.verify_checksums(repos.con):
            problems.append(("schema", problem))

        required_meta = {
            "portfolio_name",
            "inception_date",
            "base_currency",
            "fiscal_year_end",
            "schema_version",
        }
        missing = sorted(required_meta - set(repos.meta.all()))
        for key in missing:
            problems.append(("meta", f"missing required metadata key {key!r}"))

        for problem in engine.check_cash_conservation():
            problems.append(("cash conservation", problem))
        for problem in engine.check_leg_invariants():
            problems.append(("leg quantity", problem))
        # ADR 0038. Rows stored under the short-sale sign the planner used to
        # get wrong, and options the book still holds after they expired.
        for problem in engine.check_short_sale_cash():
            problems.append(("short sale", problem))
        for problem in engine.check_options_past_expiry(ctx.as_of):
            problems.append(("option expiry", problem))

        # ADR 0036. A designation by lot id is read only through the meaning
        # recorded for it, because the ids themselves are renumbered by every
        # rebuild. Replay refuses one with no record or one still pending, so
        # each is also reported as unreplayable below; this says why, and what
        # to run.
        for row in designations.unrecorded(repos):
            problems.append(
                (
                    "designation",
                    f"txn {row.txn_id} designates lots by id ({row.lot_selection!r}) "
                    "with no recorded meaning; run `pt migrate`",
                )
            )
        for waiting in repos.designations.all(pending_only=True):
            problems.append(
                (
                    "designation",
                    f"txn {waiting.txn_id}: what its designation means waits for your "
                    "decision; `pt lot designation list --pending`",
                )
            )

        # Foreign keys and CHECK constraints, asked of SQLite directly.
        for row in repos.con.execute("PRAGMA foreign_key_check"):
            problems.append(("foreign key", f"{row[0]} row {row[1]} -> {row[2]}"))
        integrity = repos.con.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            problems.append(("integrity", str(integrity)))

        # A ledger that replays to different derived state than is stored is
        # the failure this whole architecture exists to make detectable -- and
        # detecting it means digesting what is STORED before anything rebuilds
        # over it. Until ADR 0016 this rebuilt twice and compared the two, which
        # measures idempotence and cannot see the divergence at all.
        #
        # The rebuild runs inside a transaction that is always rolled back, so
        # `pt validate` leaves the file byte-identical. A command that repaired
        # what it was asked to inspect would report a break and then, on a second
        # run, a clean file -- with nothing to show which was true.
        stored_digests = derived_state_digests(repos)
        engine = ReplayEngine(repos)
        with scratch_transaction(repos.con):
            replayed = engine.rebuild()
            replayed_digests = derived_state_digests(repos)
            engine.rebuild()
            idempotent = derived_state_digests(repos) == replayed_digests

        # A ledger row replay cannot apply is an invariant break, not a note.
        # `ReplayEngine.rebuild` collects these and keeps going so that one pass
        # surfaces every problem, and its docstring has always said `pt validate`
        # is what turns them into a non-zero exit -- which this discarded.
        #
        # It is a real break because derived state is then not a function of the
        # whole ledger: an entry exists that nothing accounts for. Cash
        # conservation does not necessarily catch it, since `apply_transaction`
        # moves cash before it does the position work.
        for unreplayable in replayed.warnings:
            problems.append(("unreplayable", unreplayable))

        differing = sorted(
            table
            for table in set(stored_digests) | set(replayed_digests)
            if stored_digests.get(table) != replayed_digests.get(table)
        )
        if differing:
            problems.append(
                (
                    "replay",
                    "stored derived state does not match a replay of the ledger "
                    f"({', '.join(differing)}); run `pt rebuild`",
                )
            )
        if not idempotent:
            problems.append(("replay", "rebuilding twice produced different state"))

        # Valuation snapshots are not in the replay comparison: a replay of
        # the ledger cannot produce them, because they also depend on prices.
        # Each is re-derived from the ledger holding the prices it recorded
        # fixed, and its recorded prices are checked against their price rows
        # (ADR 0024). Read-only, like everything above.
        stale = snapshots.verify(repos)
        for problem in stale:
            problems.append(("valuation", problem))

        # ADR 0037, decision 7. A warning, not a problem: whether the custodian's
        # figure included the deferral is a fact only its lot detail holds.
        warnings.extend(wash_sales.custodian_overlaps(repos))
        if not repos.policies.all():
            warnings.append(
                "no return_policy row: pert will refuse to compute returns until one "
                "exists (PORT-GIPS-B03). Set one with `pt policy set`."
            )
        for account in repos.accounts.all():
            if account.is_taxable and not repos.accounts.rate_schedules(account.account_id):
                warnings.append(
                    f"taxable account {account.name!r} has no tax rate schedule; "
                    "`pt tax` will refuse for it."
                )

        result = CommandResult(
            command="validate",
            table=Table(
                columns=(
                    Column("check", "Check", ColumnKind.TEXT),
                    Column("problem", "Problem", ColumnKind.TEXT),
                ),
                rows=tuple({"check": c, "problem": p} for c, p in problems),
                title="Validation",
            ),
            data={"problems": len(problems), "warnings": len(warnings)},
            warnings=tuple(warnings),
            portfolio=ctx.portfolio_name(),
            as_of=ctx.as_of,
        )

        only_stale = bool(stale) and len(stale) == len(problems)
        if problems or (strict and warnings):
            raise ValidationError(
                f"{len(problems)} invariant problem(s) found"
                + (f" and {len(warnings)} warning(s)" if strict and warnings else ""),
                # A replay mismatch gets its own code: a script branching on it
                # needs to distinguish "derived state is stale, rebuild" from
                # every other invariant break, which has no such remedy.
                code=(
                    E_REPLAY_MISMATCH
                    if differing
                    else E_SNAPSHOT_STALE
                    if only_stale
                    else E_INVARIANT_BROKEN
                ),
                remedy=(
                    "Value the dates named again with `pt value`."
                    if only_stale
                    else "Run `pt rebuild` first; if problems persist, they are real."
                ),
                problems=[f"{c}: {p}" for c, p in problems],
                warnings=warnings,
            )
        return result

    dispatch(action)


@app.command()
def rebuild() -> None:
    """Replay the ledger into derived state.

    Safe to run at any time, and the standard response to any suspected
    derived-state bug: after a fix, a rebuild recovers correct state from a
    ledger that was never wrong (ADR 0010). Valuation snapshots are kept: a
    replay cannot produce them, and `pt validate` checks them (ADR 0024).
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()

        with ctx.write() as repos:
            result = ReplayEngine(repos).rebuild()

        return CommandResult(
            command="rebuild",
            data={
                "transactions_replayed": result.transactions_replayed,
                "positions_created": result.positions_created,
                "lots_created": result.lots_created,
                "dispositions_created": result.dispositions_created,
                "digest": result.digest,
            },
            warnings=result.warnings,
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)


@app.command(name="export")
def export_portfolio(
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write here instead of stdout.")
    ] = None,
) -> None:
    """Dump the whole portfolio as human-readable, diffable JSON.

    Round-trips exactly through `pt import`: export, import, export produces
    identical bytes, and there is a test asserting it.
    """

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        payload = _export_payload(repos)

        text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        if output is not None:
            output.write_text(text, encoding="utf-8")
            return CommandResult(
                command="export",
                data={"path": str(output), "bytes": len(text.encode("utf-8"))},
                portfolio=ctx.portfolio_name(),
            )
        return CommandResult(command="export", data=payload, portfolio=ctx.portfolio_name())

    dispatch(action)


def _export_payload(repos: Repositories) -> dict[str, Any]:
    """Every non-derived table, in a stable order.

    Derived state is deliberately excluded: it is reproducible from the ledger,
    including it would double the file size, and a round-trip that carried it
    could hide a replay bug rather than expose one (ADR 0010).
    """
    payload: dict[str, Any] = {"format": "portable-export", "format_version": 1}
    for table in Repositories.EXPORTABLE_TABLES:
        payload[table] = repos.export_table(table)
    return payload


@app.command(name="import")
def import_portfolio(
    source: Annotated[Path, typer.Argument(help="A file produced by `pt export`.")],
    into: Annotated[
        Path | None,
        typer.Option("--into", help="Create this new .port file instead of using --port."),
    ] = None,
) -> None:
    """Read a `pt export` dump back into an identical portfolio."""
    options = state.current_options()

    def action() -> CommandResult:
        payload = json.loads(source.read_text(encoding="utf-8"))
        if payload.get("format") != "portable-export":
            raise ValidationError(
                f"{source} is not a portable export",
                remedy="Use a file produced by `pt export`.",
                path=str(source),
            )

        target = into or (Path(str(state.current_options().port)) if options.port else None)
        if target is None:
            raise ValidationError(
                "no destination for the import",
                remedy="Pass --into NEW.port, or --port EXISTING.port.",
            )

        if options.dry_run:
            counts = {k: len(v) for k, v in payload.items() if isinstance(v, list)}
            return dry_run_note(
                CommandResult(command="import", data={"target": str(target), **counts})
            )

        con = open_portfolio(target, must_exist=False)
        try:
            M.initialise(con)
            repos = Repositories(con)
            with transaction(con):
                counts = repos.import_tables(payload)
            with transaction(con):
                # ADR 0036: an export written before schema 10 carries
                # designations by lot id and no record of what they meant.
                recovery = designations.recover(repos)
                outcome = ReplayEngine(repos).rebuild()
        finally:
            con.close()

        return CommandResult(
            command="import",
            data={
                "target": str(target),
                **counts,
                "designations": _recovery_data(recovery),
            },
            warnings=_recovery_warnings(recovery) + outcome.warnings,
        )

    dispatch(action)


@app.command(name="clone")
def clone_portfolio(
    destination: Annotated[Path, typer.Argument(help="The new .port file. Must not exist.")],
    name: Annotated[
        str, typer.Option("--name", help="The clone's name, so it is not taken for its source.")
    ],
    description: Annotated[
        str | None,
        typer.Option("--description", help="The clone's description; the source's by default."),
    ] = None,
) -> None:
    """Copy the portfolio's holdings and history into a new file. ADR 0057.

    Keeps the accounts, instruments, the whole ledger, lot designations,
    prices and valuation snapshots. Leaves behind tax rates, tax and dividend
    character, benchmarks, the risk-free rate, the return policy, allocation,
    statement positions, price acceptances and settings. Lots, positions and
    cash are replayed in the clone, which is refused unless they come out as
    the source's.
    """
    options = state.current_options()

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        made = cloning.clone(
            repos,
            destination,
            name=name,
            description=description,
            clock=repos.clock,
            portable_version=__version__,
            dry_run=options.dry_run,
        )
        result = CommandResult(
            command="clone",
            table=Table(
                columns=(
                    Column("table", "Table", ColumnKind.TEXT),
                    Column("rows", "Rows", ColumnKind.INTEGER),
                    Column("treatment", "Treatment", ColumnKind.TEXT),
                ),
                rows=tuple(
                    {"table": t, "rows": n, "treatment": treatment}
                    for treatment, counts in (
                        ("kept", made.kept),
                        ("kept (valued state)", made.snapshots),
                        ("left behind", made.left_behind),
                    )
                    for t, n in counts.items()
                    if n
                ),
                title=f"Clone: {made.name}",
            ),
            data={
                "path": str(made.path),
                "name": made.name,
                "kept": dict(made.kept),
                "snapshots": dict(made.snapshots),
                "left_behind": dict(made.left_behind),
                "transactions_replayed": made.transactions_replayed,
            },
            warnings=made.warnings,
            portfolio=ctx.portfolio_name(),
        )
        return dry_run_note(result) if options.dry_run else result

    dispatch(action)


@app.command()
def backup(
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Backup path.")] = None,
) -> None:
    """Copy the portfolio file, checkpointing the WAL first.

    The checkpoint matters: without it, a plain file copy of a WAL database can
    miss recent commits, which would be a backup that silently omits your most
    recent trades.
    """
    options = state.current_options()

    def action() -> CommandResult:
        ctx = state.with_portfolio()
        repos = ctx.require_portfolio()
        path = Path(str(ctx.config.get("port")))
        destination = output or M.backup_path(path)

        if options.dry_run:
            return dry_run_note(
                CommandResult(command="backup", data={"destination": str(destination)})
            )

        repos.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        shutil.copy2(path, destination)
        return CommandResult(
            command="backup",
            data={
                "source": str(path),
                "destination": str(destination),
                "bytes": destination.stat().st_size,
            },
            portfolio=ctx.portfolio_name(),
        )

    dispatch(action)
