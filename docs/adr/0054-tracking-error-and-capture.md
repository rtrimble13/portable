# ADR 0054 — Tracking error, information ratio and capture: relative figures over `pert risk`'s 36 months, refused unless a real benchmark stands beside every one

- **Status:** Implemented (2026-12-01), released in 0.9.0. Accepted by the owner the same day: all five open questions as recommended. See Owner's answers, and As built
- **Date:** 2026-12-01
- **Milestone:** v0.2, issue 83 (P1); roadmap item 10, which ADR 0051 left unfinished
- **Governs:** `PORT-GIPS-F03` (matched periodicity and method), `F04` (the return basis risk figures use), `B07` (nothing under a year annualized), `G02` (a benchmark or a reason); `CLAUDE.md` invariants 1, 6, 9 and 10
- **Depends on:** [ADR 0045](0045-multi-period-returns.md) (one walk, partial periods), [ADR 0050](0050-benchmark-construction.md) (the benchmark beside a window, Cash (0%) by default, active return as an arithmetic difference), [ADR 0051](0051-risk-figures.md) (the 36 calendar months, the parity check, the basis)
- **Relates:** issue 6 (closed: these were in its scope and never built), issue 7 (closed without them), [ADR 0052](0052-one-page-summary.md) (the summary's risk section)

## Context

### What is missing

`pert risk` gives each side's figures on its own: the portfolio's standard
deviation, Sharpe ratio and drawdown, and the benchmark's, over the same 36
months. Nothing compares the two sides month by month. ADR 0050 moved
tracking error and capture to issue 7. ADR 0051 built that issue without
them, and it was closed without saying so. Issue 83 gives them a home.

GIPS requires none of these figures. When one is shown, `PORT-GIPS-F03`
binds it: the portfolio and the benchmark at the same periodicity, by the
same method. The standard's own list of "additional risk measures" names the
information ratio.

### What `pert risk` already has

For each row (each fiscal year end the months reach, then the latest month
end):
- the 36 calendar months to it, each counted only if it was measured whole;
- each month's portfolio return at the chosen basis;
- the benchmark's return over exactly that month's days, or why it has none;
- `require_parity`, which raises on a periodicity mismatch.

So the inputs exist. What is new is the arithmetic over the pairs, and what
counts as a pair.

### The traps

- **A month set beside Cash (0%) is not a comparison.** Before a benchmark
  is assigned, ADR 0030 sets each day beside cash at 0%. Over those months:
  - the active return is the portfolio's own return;
  - "tracking error" is the portfolio's own volatility under another name;
  - capture divides by a return of exactly zero.

  None of those numbers is false arithmetic, and every one would mislead.
  The sample shows the problem: its benchmark is Cash (0%) until 2025-01-03,
  so every 36-month window to date holds cash months.
- **Capture has several definitions in use**, and they differ by more than
  rounding over 36 months:
  - the ratio of the two sides' cumulative returns over the up (or down)
    months;
  - the ratio of their geometric mean monthly returns;
  - Morningstar's, the ratio of those means annualized;
  - the arithmetic-mean variant some tools use.

  A capture figure without its method is not comparable with anyone else's.
- **A flat benchmark month is neither up nor down.** A rule that puts
  exactly zero in either set moves the figure.
- **The information ratio needs an annualized active return**, and ADR 0050
  already defined one: the difference of the two annualized returns,
  arithmetic. A second definition here would make two "active" numbers on
  one page.
- **Account level has no benchmark** (ADR 0050, phase 3). Every relative
  figure there is refused with `PT-E-BENCHMARK-PORTFOLIO-ONLY`, as the
  benchmark side already is.

## Decision

### 1. The pairs

The months are a row's 36 counted months, exactly as ADR 0051 §1 chooses
them for the standard deviation: same series, same basis, same parity check.
No relative figure has its own month selection.

**Each month's active return is the portfolio's return less the
benchmark's, arithmetic**, at the row's basis. This is ADR 0050's definition
of active return, month by month.

**Every relative figure is refused unless each of the 36 months is set
beside an assigned benchmark: no day of any of them at Cash (0%).** A month
whose benchmark changed from one assigned index to another counts: its
return is linked across the change, as `pert twr` links it, and the
benchmark-change disclosure already covers it. The refusal is a new code,
`PT-E-RISK-BENCHMARK-DEFAULT`. It names the first month with a day at Cash
(0%) and when the real benchmark began. It is the reason the Sharpe ratio
is never computed over 0% (ADR 0051 §4), applied to the benchmark.
(Question 1.)

### 2. Tracking error

**The sample standard deviation of the 36 monthly active returns, times
√12.** It goes through ADR 0051's `annualized_deviation`, the function the
standard deviation uses, so the method is the same by construction
(`F03`).

### 3. The information ratio (question 3)

**The annualized active return over the tracking error.** The numerator is
ADR 0050's: the portfolio's return over the 36 months annualized, less the
benchmark's annualized. The row is three years long, so annualizing is
allowed (`B07`). The ratio is null with its reason when the tracking error
is zero.

### 4. Up and down capture (question 2)

- **An up month** is one where the benchmark's return is above zero. **A
  down month** is one where it is below zero. **A flat month**, exactly
  zero, is neither, and the row reports how many there were.
- **Up capture** compares the two sides over the up months. For each side,
  take its geometric mean monthly return over those months, then annualize
  it: `(product of (1 + r))^(12/n) - 1`. Up capture is the portfolio's
  figure over the benchmark's. This is Morningstar's definition, the one
  the owner sees on a fund's page. Down capture is the same over the down
  months.
- **Each is null with its reason** when there is no month of its kind.
  - `PT-E-RISK-NO-UP-MONTHS` or `PT-E-RISK-NO-DOWN-MONTHS`.
  - Never 0, and never a division by zero.
- **The annualizing is inside a ratio of two figures over the same months**,
  not a return presented on its own, so `B07` does not bind it. The output
  says "annualized geometric mean, Morningstar's method" beside each figure,
  so no reader takes it for a presented return.
- **Shown as a ratio**, `0.95`, not `95`. The formatter renders it as
  `ColumnKind.RATIO`, as the Sharpe ratio already is.

### 5. Which rows

**Each 36-month row of `pert risk`, and nothing since inception.** A
relative figure over a record that began at Cash (0%) would be refused
anyway. Over a shorter span with a real benchmark, it is not what this
issue asked for. (Question 4.)

### 6. Output

- **`pert risk`** gains, on each row, a `relative` object:
  - `tracking_error`, `information_ratio`, `up_capture` and
    `down_capture`, each beside its `*_refusal`, a value or its reason,
    never both and never neither;
  - `up_months`, `down_months` and `flat_months`;
  - `active_annualized`, the information ratio's numerator;
  - a report-level `relative` object, which states each definition.

  Published as **`risk-1.1`**. Nothing in 1.0 changes, so a 1.0 reader
  still reads it.
- **The table** gains four columns: tracking error, information ratio, up
  capture and down capture. Refusals are marked and footnoted as the other
  figures already are.
- **`pert summary`'s risk section** shows the four figures, because it
  renders `pert risk`'s own table (ADR 0052). Its JSON embeds `risk-1.1`
  data, so the summary becomes **`summary-1.2`**.
- **The basis** is `pert risk`'s: gross-of-fees by default (`F04`), and
  `--basis` chooses another. The benchmark side is the same index at every
  basis. (Question 5.)

### 7. Not now

- **Beta, Jensen's alpha, Treynor, M², Sortino.** The roadmap waits until
  something needs them. Beta and alpha need a regression, which belongs
  with `risky` (issue 21).
- **Daily tracking error.** `F03` allows it with daily benchmark returns.
  But √252 scaling is the trap `CLAUDE.md` warns against for the standard
  deviation, and monthly is what the three-year figure uses. Monthly only.
- **Batting average** (the share of months the portfolio beat the
  benchmark). Not asked for.

## Test obligations

- `test_port_gips_f03_tracking_error_is_the_deviation_of_active_returns`:
  on a constructed 36-month pair, it equals `statistics.stdev` of the
  differences times √12, computed in floating point only in the test and
  compared to a stated tolerance.
- `test_capture_by_hand`: a constructed series with known up, down and flat
  months. Each capture equals the Morningstar arithmetic done by hand, the
  flat months are counted in neither, and a series with no down month
  refuses down capture with `PT-E-RISK-NO-DOWN-MONTHS`.
- `test_port_gips_g02_a_month_at_cash_refuses_every_relative_figure`: the
  sample's rows all refuse with `PT-E-RISK-BENCHMARK-DEFAULT`, naming
  2025-01-03.
- `test_relative_figures_at_account_level_are_portfolio_only`.
- An integration test on a scratch copy of the sample with a benchmark
  assigned from inception (question 1). It recomputes the 2025 row's
  tracking error from that row's own `months` in the JSON, so the reference
  is not the code under test.
- `risk-1.1` and `summary-1.2` validated against real output, and the
  summary goldens regenerated.

## Open questions for the owner

1. **Cash months refuse everything** (§1). The alternative is to compute
   over the months with a real benchmark only. That would be fewer than 36,
   so it would not be a three-year figure, and the row would say so.
   *Recommended: refuse.* A consequence for the sample: it will show no
   relative figure until its index has covered 36 months, in 2028. The tests
   therefore use a scratch copy with a benchmark from inception. The
   sample's existing risk-free index already covers inception and can stand
   in. The other option is to rebuild the sample's index from 2021 and
   assign it from inception. That regenerates every fixture and golden, and
   it removes the Cash-to-index benchmark change the `G05` disclosure tests
   rely on. *Recommended: the scratch copy.*
2. **Capture definition**: Morningstar's annualized geometric mean (§4),
   the plain geometric mean, or the ratio of cumulative returns over the
   months. *Recommended: Morningstar's*, because it is the one you can
   cross-check against a fund's published figures.
3. **The information ratio**: the roadmap deferred it "until something needs
   it". Both its parts are computed here anyway, and a tracking error
   without the active return it bought is half a figure. *Recommended:
   include it.*
4. **Rows**: 36-month rows only (§5), or also since inception wherever a
   real benchmark covers the whole record. *Recommended: 36-month rows
   only*, for now.
5. **Basis**: gross-of-fees by default, as `pert risk` is (`F04`), the same
   `--basis` flag choosing another. *Recommended: as stated.*

## Owner's answers (2026-12-01)

All five as recommended:

1. **A month with any day at Cash (0%) refuses every relative figure.** The
   tests use a scratch copy of the sample with a benchmark from inception;
   the sample itself is not rebuilt.
2. **Capture by Morningstar's definition**, the annualized geometric mean
   over the up or down months.
3. **The information ratio is included.**
4. **36-month rows only.**
5. **Gross-of-fees by default**, with `pert risk`'s `--basis`.

## As built (2026-12-01)

Where the code settles what the text above left open:

- **Columns, not a block.** §6 had the table gain a block of its own under
  each row. That would make `pert risk` a page of two tables, and the CSV
  output holds one, so `pert risk --format csv` would be refused. The four
  figures are columns of the one table instead.
- **The information ratio's refusal** has its own code,
  `PT-E-RISK-INFORMATION-RATIO-UNDEFINED`, for a tracking error of zero.
  `active_annualized` is null with it.
- **When the benchmark began** is read from the assignment history, not
  from the row's months. A row whose months all fall before the first
  assignment would otherwise name a date one day after its own end. The
  refusal's context carries `first`, the first month at Cash (0%);
  `months`, how many there are; and `benchmark_from`, null when no
  benchmark has been assigned after them.
- **Each refused figure is footnoted once per distinct reason.** One
  BENCHMARK-DEFAULT refusal stands for all four figures.
- **The pure functions** are `active_returns`, `tracking_error`,
  `information_ratio` and `capture`. Each calls `require_parity` first, so
  a mismatched pair raises (`F03`). The information ratio's numerator goes
  through `periods.annualize`, the one annualizing function, by anniversary.
- **The tests** set the T-bill index as the benchmark from inception on a
  scratch copy. The 2024 row then has one index beside all 36 months, so
  both legs are computed outside the report: the portfolio's months by
  `time_weighted_return` and the index's from `sample_rf.bmk`'s levels.

## Consequences

- No schema change and no migration. Two output schemas gain keys:
  `risk-1.1` and `summary-1.2`. A minor release, 0.9.0.
- `services/risk.py` gains the relative figures, beside the sides it
  already computes, through the same months and the same deviation
  function.
- New error codes: `PT-E-RISK-BENCHMARK-DEFAULT`, `PT-E-RISK-NO-UP-MONTHS`,
  `PT-E-RISK-NO-DOWN-MONTHS` and `PT-E-RISK-INFORMATION-RATIO-UNDEFINED`.
- Issue 83 closes when this is built. The roadmap's item 10 records it.

## Alternatives considered

- **A separate `pert relative` command.** The figures use exactly
  `pert risk`'s months and basis. A second command would invite a second
  month selection, which `F03` exists to prevent.
- **Geometric active return** (`(1 + rp) / (1 + rb) - 1`). It is defensible,
  but ADR 0050 chose arithmetic for every active figure, and two
  definitions on one page would contradict each other.
- **Treating Cash (0%) months as a real benchmark.** The figures would be
  computable and meaningless, as Context explains: the silently plausible
  number this repository exists to refuse.
