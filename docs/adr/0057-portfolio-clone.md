# ADR 0057 — A clone keeps the holdings, the ledger and what values it, and proves it replays to the same book

- **Status:** Accepted (2026-12-02). The owner chose what is kept; the rest is decided here and built in 0.12.0
- **Date:** 2026-12-02
- **Milestone:** v0.2
- **Governs:** `CLAUDE.md` invariants 2 (the ledger is append-only), 3 (derived state is rebuildable), 6 (determinism) and 9 (fail loudly)
- **Depends on:** [ADR 0010](0010-derived-state-and-replay.md) (replay), [ADR 0016](0016-out-of-order-appends-and-validation.md) (stored state checked against a replay), [ADR 0024](0024-valuation-snapshots-are-valued-state.md) (snapshots are valued state), [ADR 0026](0026-dry-run-rehearses-the-write.md) (dry run)

## Context

The owner asked for a copy of a portfolio that keeps only its holdings and
its transaction history. They want it for three things: a sandbox to try
trades in, a clean copy to show someone, and a fresh start that keeps the
record but none of the configuration built up around it.

`pt backup` copies everything. `pt export` and `pt import` copy every
non-derived table, and leave the valuation snapshots behind. Neither drops
the configuration.

## Decision

### 1. The command

```bash
pt --port SOURCE.port clone DEST.port --name NAME [--description TEXT]
```

`--name` is required, as for `pt init`, so the clone cannot be mistaken for
its source in a report header. The description defaults to the source's.
`DEST` must not exist. `--dry-run` builds the clone, checks it and deletes it.

### 2. What is kept

The owner chose the first six rows. The last two are kept because something
the owner chose reads them (§3).

| Kept | Tables |
|---|---|
| The accounts | `account` |
| The security master | `instrument` and its option, bond, symbol-history and substantially-identical tables |
| The ledger | `transaction`, `corporate_action`, `portfolio_event` |
| How each sale relieved its lots | `lot_designation` |
| Prices | `price` |
| Valuation snapshots | `valuation_snapshot`, `valuation_snapshot_price`, `snapshot_flow` |
| Tax rate schedules | `tax_rate_schedule`: replay reads them |
| The return policy | `return_policy`: every snapshot reads it |
| The portfolio's facts | `meta`: inception date, base currency, fiscal year end |

Row ids are kept. A designation, a correction and a snapshot flow name rows by id.

### 3. What is left behind, and the two tables that could not be

The rule: **a table is kept when the replay or a kept snapshot reads it.**
Leaving such a table behind would make the clone a different book, and §4
would refuse it. Building the first draft against the sample found two such
tables. The owner had asked to leave out the first and had not chosen the
second.

- **Tax rate schedules.** Each realized gain in a taxable account carries the
  tax estimated at the schedule in force on its date, and replay writes it.
  Without a schedule, replay refuses every sale in a taxable account, so the
  clone's lots and positions would not be the source's. The owner asked for
  them to be left behind. They are kept, and this is surfaced for the owner
  to overrule.
- **The return policy.** A snapshot flags each external flow as large or not
  under the policy in force on its date (`PORT-GIPS-B03`). The snapshots
  the owner chose to keep record those flags, and without the policy they no
  longer hold (ADR 0024). The policy is two thresholds and a date.

Left behind, at the owner's request or as configuration they did not choose:

- tax character and dividend character;
- benchmarks, their levels and assignments, and the risk-free rate;
- asset classes, classification and the allocation policy;
- statement positions and price acceptances;
- report issues, settings, and the log of `meta` changes.

What a missing table already means still applies, and the clone says which
apply:

- the benchmark is `Cash (0%)` (ADR 0030), and Sharpe has no rate;
- `pert after-tax` refuses an undeclared dividend payer (ADR 0055);
- `pert after-tax` refuses interest on an instrument until its tax
  character is declared again (ADR 0053).

`pt clone` lists each table left behind and how many rows it had.

### 4. Derived state is replayed, and proven equal

The clone's lots, positions, cash and realized gains are not copied. They
are replayed from the copied ledger (ADR 0010). The clone is then refused
unless:

- its derived state is the source's, table by table, by the digests
  `pt validate` compares (ADR 0016);
- every copied snapshot still holds against the copied ledger and prices
  (ADR 0024).

A source that does not validate cannot pass this. The refusal names the
tables that differ and says to run `pt validate` on the source.

Nothing that replay or a snapshot reads is left behind, so on a source that
validates, a refusal means a replay bug. That is the point of checking.

### 5. Built aside, then moved into place

The clone is built in a temporary file beside `DEST` and renamed onto it
only after it passes. A failed clone leaves nothing at `DEST`. Every stamp
comes from the injected clock (ADR 0035), so the same source and clock
always produce the same bytes.

### 6. Every table is accounted for

The service names every table as kept, left behind, replayed or written by
the schema. A test fails when a migration adds a table none of those lists
names. A new table then forces a decision instead of silently falling out
of every clone.

## Consequences

- A clone is a portfolio like any other. `pt validate` passes on it, and
  `pt buy`, `pt value` and the rest work in it, without touching the source.
- The clone carries real amounts, positions and account names. "Clean"
  means without configuration, not anonymous. Masking is a different
  feature, and nobody has asked for it.

## Alternatives considered

- **Copy the file and delete what is not kept.** The append-only and
  no-delete triggers refuse exactly those deletes, and should.
- **`pt export --only ...` then `pt import`.** The export leaves the
  snapshots out, and the owner asked for them.
- **Copy derived state instead of replaying it.** That is faster, but it
  proves nothing. A replay compared to the source is what makes the clone
  trustworthy.
