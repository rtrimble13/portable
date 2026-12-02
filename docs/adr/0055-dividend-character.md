# ADR 0055 — A dividend's character is declared per instrument, from a date, where the ledger row says nothing

- **Status:** Implemented (2026-12-02), released in 0.11.0. Accepted by the owner the same day: all four open questions as recommended. See Owner's answers, and As built
- **Date:** 2026-12-02
- **Milestone:** v0.2, roadmap item for ADR 0053 (after-tax performance)
- **Governs:** `CLAUDE.md` invariants 2 (append-only ledger), 9 (fail loudly on ambiguity) and 10 (no stubs that pretend to work); USIPC After-Tax Performance Standards A.1.c (income taxed by its character)
- **Depends on:** [ADR 0053](0053-after-tax-performance.md) §4 (a dividend of unknown character is refused, never assumed), [ADR 0025](0025-config-rows-dated-into-history.md) (effective-dated reference rows, corrected on their own date), migration 16 (`instrument_tax_character`, the model this follows)
- **Relates:** [ADR 0012](0012-broker-import-pipeline.md) (the importer records an unknown character as unknown), [ADR 0039](0039-return-of-capital-reduces-basis-in-replay.md) (a reclassified dividend is reversed and re-entered)

## Context

### What refuses today

`pert after-tax`, and the summary's after-tax column, tax a dividend at the
qualified-dividend rate or the ordinary rate according to its ledger row's
`is_qualified`. A row with no character is refused, naming it
(`PT-E-AFTER-TAX-DIVIDEND-UNDECLARED`, ADR 0053 §4). That is right: a guess
in either direction is a silently wrong after-tax number.

On the owner's real file, every dividend the broker import recorded has no
character, because the custodian's activity export does not carry one. In
the taxable account that is 584 live dividends from 57 instruments, 2022 to
2026. The after-tax return is therefore refused for every period.

### Why the ledger cannot carry it

The ledger is append-only (invariant 2). A character cannot be added to a
row already recorded; the row would have to be reversed and entered again.
For 584 rows that is about 1,170 ledger entries, none of which records a new
event. Every monthly import would bring more rows with no character, and each
would need the same treatment.

### Where a dividend's character really comes from

The 1099-DIV reports it per payer, per year: box 1b's qualified dividends
inside box 1a's total. A stock's ordinary dividends are usually all
qualified. A bond fund's or a money-market fund's are not. An equity fund's
are often partly qualified, by a share that changes each year. So the
character is a fact about an instrument over a period, not about one
payment. That is the shape of `instrument_tax_character` (migration 16),
which already declares the exempt share of an instrument's income from a
date.

### The owner's decision on this file

On 2026-12-02 the owner chose to treat every dividend as non-qualified.
That is conservative: an ordinary dividend is taxed at the short-term rate,
so the after-tax return is understated wherever a dividend was in fact
qualified. It is not checked against the 1099-DIVs. The declaration records
it as the owner's own decision, with that source, so the after-tax report can
say so.

The 18 dividends that are marked qualified are BX's and RYAN's, re-entered by
hand on 2026-10-15 after a return-of-capital split (ADR 0039). They are
qualified only because `pt income dividend` then defaulted to qualified, the
default 0.9.0 removed. They were not declared.

## Decision

### 1. A declaration per instrument, from a date

A new reference table, `instrument_dividend_character`, the same shape as
`instrument_tax_character`:

| column | |
|---|---|
| `instrument_id` | the payer |
| `effective_from` | the first ex-date it covers |
| `qualified_share` | decimal, 0 to 1: the share of each ordinary dividend taxed as qualified |
| `source` | required: "1099-DIV 2024, box 1b / 1a", or "Owner: treated as non-qualified, not checked against the 1099-DIV" |
| `note`, `created_at`, `corrects_dividend_character_id` | as migration 16 |

It is effective-dated, never edited, and corrected on its own date with a row
that names the one it replaces (ADR 0025). Replay does not read it; nothing
derived depends on it. Migration 17 is additive: one table, its indexes and
its no-update and no-delete triggers.

**A share, not a flag**, because a fund's 1099-DIV reports a part. 0 is
fully non-qualified, 1 fully qualified. A share between them taxes each
dividend in two parts. Without that, a partly qualified fund would need two
rows per payment, which is what the import cannot produce.

### 2. The row wins where it says something

The after-tax return reads a dividend's character in this order:

1. the ledger row's `is_qualified`, where it is not null: a character stated
   when the dividend was entered is the most specific statement;
2. otherwise the instrument's declaration in force on the dividend's ex-date
   (the entitlement date, where ADR 0053 taxes it);
3. otherwise it refuses, as today, naming the dividend. The message now
   names the command that declares it.

The declaration covers cash and reinvested dividends (`dividend`,
`dividend_reinvest`). A fund's capital-gain distributions keep their own term
and are not affected. It is read for any account, but only a taxable
account's dividends are taxed.

### 3. Commands

```bash
pt instrument dividend-character set SYMBOL --qualified-share 0 \
    --effective-from 2022-05-18 --source "..." [--note ...] [--corrects]
pt instrument dividend-character show [SYMBOL]
```

These follow `pt instrument tax-character`. There is no bulk form. Each
payer is declared on its own row, and a new payer's first dividend is refused
until it is declared. An assumption made once for a whole portfolio would be
the default ADR 0053 §4 forbids.

### 4. Disclosure

The after-tax report lists the instruments whose dividends were taxed by a
declaration, with each source. One line covers a declaration whose source is
the owner's own assumption, and says that the after-tax return is understated
wherever a dividend was in fact qualified.

### 5. On this file, once built

- Declare each of the 57 instruments non-qualified (share 0) from the first
  ex-date it covers, with the owner's source above. These are reference rows,
  not ledger rows.
- Correct the 18 BX and RYAN dividends marked qualified by the old default.
  Each is reversed and entered again `--non-qualified`, with the same amount,
  ex-date and pay-date. That is 36 ledger rows. It uses only today's
  commands and is rehearsed on a copy first.

## Test obligations

- Migration 17 up, the triggers refusing an update and a delete, and a
  correction naming a row of the same instrument and date.
- Precedence: a row's own character beats a declaration; a declaration
  applies only from its ex-date; with neither, the refusal stands.
- A share of 0.4 taxes 40% of a dividend at the qualified rate and 60% at the
  ordinary rate, to the cent, against hand arithmetic.
- A reinvested dividend is covered; a capital-gain distribution is not.
- The disclosure names each declared instrument and its source.
- The sample: a declaration on one of its payers, so the after-tax golden
  exercises it.

## Open questions for the owner

1. **A share, or a flag?** *Recommended: a share*, as the 1099-DIV reports it.
2. **Does the row win?** *Recommended: yes.* The alternative is that a
   declaration overrides every row from its date. That would correct the 18
   old-default rows without 36 ledger entries, but it would also silently
   override a character someone stated on purpose.
3. **The 18 BX and RYAN rows:** reverse and re-enter them as non-qualified
   (*recommended*, since that is your decision for every dividend), or keep
   them qualified. BX's and RYAN's ordinary dividends are in fact largely
   qualified.
4. **Release:** a migration makes this a minor release, 0.11.0.

## Owner's answers (2026-12-02)

All four as recommended:

1. **A share**, from 0 to 1.
2. **The row wins** where it states a character.
3. **The 18 BX and RYAN rows are reversed and re-entered as non-qualified**,
   on the owner's file, with today's commands.
4. **A minor release, 0.11.0.**

## As built (2026-12-02)

Where the code settles what the text above left open:

- **`--reference`, not `--source`.** §3 named the option `--source`. `pt`
  already has a global `--source` (the market-data source), and
  `pt instrument tax-character set` takes `--reference` for the same reason.
  The new command follows it. The column is still `source`.
- **The disclosure is a note.** §4's list is one line per share and source,
  naming every payer taxed by it, in the after-tax notes of `pert after-tax`
  and `pert summary`. Those notes are already in `--format json` as `notes`,
  so neither schema changed.
- **The sample is unchanged.** Every sample dividend states its own
  character, as `pt income dividend` requires. A declaration on one of its
  payers would never be read. The tests use their own files instead: unit
  tests of the precedence, the ex-date and the split, and a CLI test of
  `set`, `--corrects` and `show`.
- **A bug fixed on the way.** `pt price set --source` was moved to the
  global flag and recorded as "manual" (CHANGELOG 0.11.0). The argv
  normaliser now leaves a flag with a subcommand that declares it.

## Consequences

- The after-tax return can be computed on an imported ledger without
  rewriting it.
- A later move from the owner's assumption to the 1099-DIVs is one correction
  per payer and year, not a ledger change.
- A new payer's dividends are refused until declared, so every monthly import
  can stop the after-tax report until its new payers are declared. That is
  the intended behaviour: the refusal names each one.

## Alternatives considered

- **Reverse and re-enter every dividend.** It works today, but adds about
  1,170 ledger rows that record no event, and every month brings more.
  Rejected.
- **A portfolio-wide default character.** It is simple, but it is an
  assumption applied to payers nobody has looked at, which is what ADR 0053 §4
  refuses. Rejected.
- **The importer maps a character.** The custodian's activity export does not
  carry one. A mapping rule that set it would be the same blanket default,
  applied earlier. Rejected.
- **A column on `instrument_tax_character`.** It is the same shape, but a
  different fact read by different rules: an exemption applies to interest,
  a character does not. Keeping them apart keeps each table's checks simple.
  Rejected.
