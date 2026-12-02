# ADR 0056 — A benchmark assignment is corrected on its own date, and the correction is disclosed as a retroactive change

- **Status:** Accepted (2026-12-02), with every recommendation below. Built in 0.12.0
- **Date:** 2026-12-02
- **Milestone:** v0.2
- **Governs:** `PORT-GIPS-G04` (the date and description of any benchmark change, a retroactive one disclosed for at least a year); `CLAUDE.md` invariants 6 (determinism) and 9 (fail loudly on ambiguity)
- **Depends on:** [ADR 0030](0030-default-benchmark-is-cash-at-zero.md) (Cash (0%) until a benchmark is assigned), [ADR 0050](0050-benchmark-construction.md) (an index built by `bmk`, imported and assigned), [ADR 0025](0025-config-rows-dated-into-history.md) (a row entered wrongly is replaced on its own date, and kept)

## Context

On 2026-12-02 the owner assigned the S&P 500 (SPY) total-return index as the
portfolio's benchmark, retroactively from inception (2022-05-18). The same
day they decided the benchmark should be a blend that reflects what the
portfolio holds: 70% VTI, 20% VXUS, 10% AGG, rebalanced monthly. It should
apply from inception too, and SPY should leave the record.

Nothing can do that today:

- `pt benchmark assign` only adds a row. A second assignment from
  2022-05-18 is stored, but `benchmarks.history` then refuses every report:
  "two benchmarks are assigned from 2022-05-18". That refusal is right,
  because one date cannot carry two benchmarks.
- There is no way to withdraw an assignment, and there should not be one.
  Configuration dated into history is never deleted (ADR 0025). An assignment
  is what a report's disclosures are built from.
- Assigning the blend from 2022-05-19 would leave one day of SPY in the
  record, for no reason except the tool. That is a wrong number made to fit.

ADR 0025 already settled this question for every other effective-dated row
(rate schedules, classifications, tax characters, dividend characters). A
row entered wrongly is replaced on its own date by a row that names it, and
the replaced row is kept and not read. Benchmark assignments predate that
rule and never adopted it.

## Decision

### 1. A correction names the assignment it replaces (schema 18)

Migration 18 adds a nullable `corrects_id` to `portfolio_benchmark`, naming
the row it replaces. It is additive (`ADD COLUMN`), so nothing is rebuilt.
Three rules are enforced by triggers and indexes, as in migration 16:

- a correction names a row with the **same `effective_from`**;
- a row is corrected **at most once**, and a correction may itself be corrected;
- no row is updated or deleted.

`benchmarks.history` reads only rows that no later row corrects. The
replaced benchmark leaves every return, every active return and every risk
figure.

### 2. The command

```bash
pt benchmark assign NAME --effective-from 2022-05-18 --change-type retroactive \
    --reason "..." --corrects --yes
```

`--corrects` replaces the assignment in force from exactly that date. It is
refused if nothing is assigned from that date. It is also refused with
`--change-type prospective`: replacing a benchmark over days already reported
is retroactive by definition.

### 3. What is disclosed (`PORT-GIPS-G04`)

The change is disclosed as any retroactive change is, from the day it is
recorded, for at least a year. It also names what it replaced:

> Benchmark changed on 2022-05-18 from Cash (0%) to Blend 70% VTI, 20% VXUS,
> 10% AGG, total return (retroactive): REASON. It replaces S&P 500 (SPY),
> total return, assigned from the same date on 2026-12-02.

followed by the sentence every retroactive change carries, saying when it was
recorded.

Naming the replaced benchmark is what makes the correction defensible. Any
report printed before it showed SPY, and a reader holding one can see why the
benchmark figures changed. `pt benchmark show` lists the corrected row in its
history, marked as replaced.

### 4. Not now

- **The risk-free assignment** (`risk_free_assignment`, schema 15) has the
  same gap. It gets the same column when someone needs it. Nobody does yet.
- **A correction on a different date** is not a correction. Moving the date
  of a change is a new assignment on the new date.

## On the owner's file, once built

1. `bmk` builds `var/blend-70-20-10.bmk`: custom weights 0.7, 0.2 and 0.1,
   rebalanced monthly, base date 2021-12-31, every distribution reinvested.
   This is already done; it needs no code change. Its calendar-year total
   returns agree with a hand blend of the three funds' published returns.
2. `pt benchmark import var/blend-70-20-10.bmk --yes`.
3. `pt benchmark assign "Blend 70% VTI, 20% VXUS, 10% AGG, total return"
   --effective-from 2022-05-18 --change-type retroactive --reason "..."
   --corrects --yes`.

## Test obligations

- Migration 18 up, and down by dropping the column (a table rebuild), with no
  row changed. The triggers refuse a correction on another date, a second
  correction of one row, an update and a delete.
- `history` skips a corrected row. A correction of a correction resolves to
  the last one.
- The refusals: `--corrects` with nothing on the date, and with
  `--change-type prospective`.
- The disclosure names the replaced benchmark and its recorded date, and
  expires like any retroactive change.
- `pert periods` on a scratch copy of the sample: after a correction, every
  benchmark return is the new index's, and nothing of the old one remains.

## The owner's answers (2026-12-02)

1. **Name the replaced benchmark in the disclosure** (§3): yes.
2. **`--corrects` must be retroactive** (§2): yes, refused otherwise, by the
   service and by a trigger.
3. **The risk-free assignment** (§4): later.
4. **Release:** 0.12.0, a minor release for the migration.

## As built

- `BenchmarkRepository.assignment_rows` and `assignments` read live rows
  only: a row no other row's `corrects_id` names. `assignment_rows(
  include_corrected=True)` returns every row with the id of the one that
  corrected it.
- `benchmarks.assign(..., corrects=True)` refuses, before any write: nothing
  assigned from the date; a prospective change; and the benchmark already in
  force from that date. Without `--corrects`, the refusal of a taken date now
  names `--corrects` as the remedy.
- `benchmarks.replaced_assignments` lists every replaced row, by whom and
  when. `pt benchmark show` prints each as a footnote and returns them as
  `replaced` in its JSON.
- **A limit:** the table's `UNIQUE (effective_from, benchmark_id)` stands. A
  correction cannot put back, on the same date, a benchmark that date already
  held, even one since replaced. Correcting back to it needs the table
  rebuilt, which nobody needs yet.
- **The CLI's argument normaliser** moved a global flag to the front only
  after a word it knew took no value. `--corrects --yes` left `--yes` behind
  the subcommand, which then refused it. Rule 5 of `portable_core.cli.argv`:
  after a subcommand's own on/off flag, a global flag still moves.

## Consequences

- A benchmark can be replaced over the whole record without a gap, a hack or
  a refusal, and the trail shows what it replaced.
- Every effective-dated configuration row now follows ADR 0025, except the
  risk-free assignment.

## Alternatives considered

- **Delete the SPY assignment.** It is simplest, but a report already printed
  would then disagree with the file, with nothing to say why. Rejected (ADR 0025).
- **Assign the blend from the day after inception.** One day of SPY would stay
  in every since-inception benchmark return. Rejected.
- **Assign the blend prospectively from 2026-12-01.** This works today, but SPY
  then stays the benchmark for 2022 to 2026, which is not what the owner
  wants. Rejected by the owner.
