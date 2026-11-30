# ADR 0051 — Risk figures: a three-year standard deviation from 36 calendar-month returns, Sharpe against a risk-free index built by `bmk`, and drawdown

- **Status:** Implemented (2026-11-30), released in 0.6.0. Accepted by the owner the same day: the review's six questions as answered below, and the seven open questions as recommended. See Owner's answers to the open questions, and As built
- **Date:** 2026-11-29
- **Milestone:** v0.2, issue 7 (P1); roadmap item 10
- **Governs:** `PORT-GIPS-F01` (the three-year annualized standard deviation, from monthly returns, of the portfolio and its benchmark), `F02` (disclosed when 36 monthly returns are unavailable), `F03` (matched periodicity and method), `F04` (the return basis risk figures use), `F05` (the risk-free rate named), `B07` (nothing under a year annualized); `CLAUDE.md` invariants 1, 3, 6, 9 and 10
- **Amends:** `docs/gips-standard.md`, the data-model note under `PORT-GIPS-F01` (answer 1)
- **Depends on:** [ADR 0040](0040-time-weighted-return.md) (sub-period returns), [ADR 0044](0044-estimated-returns-over-unpriced-days.md) (estimates, only on request), [ADR 0045](0045-multi-period-returns.md) (one walk, rows that stand alone, partial periods), [ADR 0050](0050-benchmark-construction.md) (a benchmark built in a `.bmk`, imported, assigned, and measured over a window)
- **Relates:** issue 11 (the one-page summary, which reads these figures), `risky` (issue 21, volatility and covariance, and issue 26, drawdown and tail analytics, which go further than this)

## Context

### What is missing

`pert` reports returns, the benchmark's return and the active return. Nothing
reports how much the returns varied, what they earned per unit of that
variation, or the worst fall from a peak. The one-page summary (issue 11)
needs all three, and the GIPS-based standard requires the first for the
portfolio and the benchmark both (`PORT-GIPS-F01`).

### The traps

Each of these produces a plausible, wrong figure.

- **Daily returns scaled by √252.** It is the easiest way to get a
  standard deviation, and it is not the figure `PORT-GIPS-F01` asks for.
  Daily returns carry autocorrelation and noise that monthly returns average
  out, so the two figures differ, and not by a fixed factor.
- **A partial month counted as a month.** A portfolio funded on 4 January
  has a January return over 28 days. Counted as one of the 36, it is a
  shorter interval weighted as a full one.
- **Months that are not consecutive.** Thirty-six returns with a gap in
  them, stitched together, are not three years of variation.
- **A benchmark measured differently.** A benchmark σ from its own daily
  series beside a portfolio σ from monthly returns is prohibited, not merely
  imprecise (`PORT-GIPS-F03`). So is a benchmark σ over months the
  portfolio's does not cover.
- **A Sharpe ratio over an unnamed rate.** "The risk-free rate" is not a
  disclosure (`PORT-GIPS-F05`). A Sharpe computed over 0% because no rate
  was supplied looks like one computed over a real rate, and is not.
- **A Sharpe over a rate measured at other dates.** A T-bill yield read
  mid-month beside portfolio returns measured month end to month end is a
  periodicity mismatch, as above.
- **Drawdown from a series that skips the trough.** Monthly closes hide a
  fall that recovers inside the month. That is a choice, and it must be
  stated, not an accident of whatever series was to hand.
- **A null rendered as zero.** A σ that cannot be computed is not 0.00%,
  and it is not a blank (`PORT-GIPS-F02`).

## Owner's answers to the review (2026-11-29)

The six questions put before drafting, and the owner's answers:

1. **The monthly series is computed, not stored.** It is a window of the
   walk `pert periods` already makes, so the same inputs give the same
   bytes.
2. **Sample standard deviation**, dividing by n − 1.
3. **The risk-free rate is an index built by `bmk`.** It is held like a
   benchmark, but is not one.
4. **Gross-of-fees** for risk figures by default.
5. **Drawdown is monthly by default, with an option for daily.**
6. **A month counts only if it is whole, measured, and in an unbroken run.**
   An estimated month counts only under `--estimate`, and marks the figure.

## Decision

### 1. The monthly series

**A month's return is `pert twr` over the calendar month**, from the close
of the previous month's last day to the close of its own. It is a window of
the one walk (ADR 0045 §1), so it equals `pert twr --from` the first of the
month `--to` its last day, at every basis.

**A month counts only if:**
- **it is whole.** A month the walk marks partial is not counted:
  inception or a restart inside it, or a termination. So the first month of
  a record is never one of the 36, unless the record began with a value at
  the previous month's close;
- **it is measured.** A month the walk refuses is not counted. A month
  needing a carried price is not counted without `--estimate`. With it, the
  month is counted and every figure over it is marked `ESTIMATED`
  (ADR 0044 §3);
- **it is inside one track record.** Two records are never linked
  (ADR 0045 §4).

**The 36 must be consecutive**, ending at the row's month end. A gap ends
the run. Thirty-six months either side of a gap are two shorter runs, and
neither gives a three-year figure.

**Not stored (answer 1).** The series is a pure function of the ledger and
the stored snapshots, which are kept and checked already (ADR 0024).
Storing it would add derived state that `pt rebuild` must reproduce, a
replay test must cover, and every ledger write must invalidate, for a figure
that computing gives byte for byte. `PORT-GIPS-F01`'s data-model note asks
for a series "materialised and rebuildable". The provision itself, AO
24.A.1.j, asks for the figure from monthly returns, not for storage. The
note is amended to say so.

### 2. The three-year standard deviation (`PORT-GIPS-F01`)

```
σ_annual = √12 × sqrt( Σ (r_m − r̄)² / (n − 1) ),   n = 36
```

- **Sample (answer 2).** Divided by n − 1, and stated as such.
- **Computed in `RETURN_CONTEXT`.** `Decimal.sqrt` is correctly rounded, so
  every step's rounding is defined and so are the bytes.
- **The benchmark's from the same 36 months**, through the same function
  (`PORT-GIPS-F03`). Each benchmark month is the benchmark's return over
  that month, read as ADR 0050 phase 3 decision 3 reads a level, and linked
  across a change of benchmark as decision 4 does.
- **One basis.** Gross-of-fees by default (answer 4, `PORT-GIPS-F04`
  recommends it), `--basis` to choose another, and the basis on every
  figure and in the disclosure.

**A row for each annual period end, and one for the latest month end.**
`PORT-GIPS-F01` asks for the figure as of each annual period end. Each fiscal
year end with 36 counted months before it has a row. The trailing 36 months
to the last month end on or before `--as-of` has one too, labelled as not
an annual period end.

**When there are not 36** (`PORT-GIPS-F02`): the figure is null, with the
reason, and never 0 or a blank:
- fewer than 36 counted months since the record began;
- a gap in the run, naming the month and why it did not count;
- for the benchmark only, a month with no benchmark return, naming the
  level that was missing.

The disclosure `PORT-GIPS-F02` requires, that σ is not presented because 36
monthly returns are not available, is emitted where the record holds at
least three annual periods. Every null has its reason either way.

### 3. The risk-free index (answer 3)

**Built in a `.bmk` file.** `bmk` builds a total return from closes and every
distribution (ADR 0050), and fafnir holds what a T-bill index needs:

| | Closes from | Distributions |
|---|---|---|
| BIL, SPDR Bloomberg 1-3 Month T-Bill ETF | 2007-05-30 | monthly |
| SGOV, iShares 0-3 Month Treasury Bond ETF | 2020-05-28 | monthly |

checked through `duk` on 2026-11-29. A custom index holding one of them at
weight 1, never rebalanced, with a monthly schedule, is a T-bill total-return
series, by the code that already builds benchmarks:

```bash
bmk init rf.bmk --name "US T-bills, 1-3 month (BIL), total return" \
    --description "SPDR Bloomberg 1-3 Month T-Bill ETF, every distribution reinvested" \
    --base-date 2007-06-01
bmk security add BIL
bmk methodology set --weighting custom --rebalance never --effective-from 2007-06-01
bmk reconstitute BIL=1 --effective-date 2007-06-01
bmk refresh --through 2025-12-31
bmk schedule propose
bmk schedule accept
bmk build
```

**What it is not.** A fund's total return is net of its expense ratio, about
0.14% a year for BIL. So the rate is understated by that much, and every
Sharpe ratio over it is overstated by that much over σ. That is disclosed with
the rate. A yield-accruing series, which would have no such drag, would need
a T-bill yield in the warehouse, and fafnir has none: `duk yc` reads the FMP
API only. Adding one is a change to fafnir, not to `portable` (ADR 0032), and
is question 3 below.

**Held like a benchmark, not as one.** The index is copied into the `.port`
by `pt benchmark import`, unchanged: the same levels, the same source hash,
the same restatement log. A new, effective-dated assignment says which
series is the portfolio's risk-free rate:

```bash
pt benchmark import rf.bmk --yes
pt risk-free assign "US T-bills, 1-3 month (BIL), total return" \
    --effective-from 2021-01-04 --reason "The cash alternative" --yes
pt risk-free show
```

**Schema 15, additive.** `risk_free_assignment(benchmark_id, effective_from,
reason, created_at)`, which names a `benchmark` row. Its levels are that row's
`benchmark_level`. A series may be both a benchmark and the risk-free rate:
a T-bill benchmark for a cash sleeve is legitimate. Assigning a series as the
risk-free rate does not make it the benchmark, and the reverse.

**No default.** With no risk-free rate assigned over a window, its Sharpe
ratio is null, with the reason. It is never computed over 0%. This differs
from the benchmark's default, Cash (0%) (ADR 0030), on purpose: a benchmark
is required beside every return (`PORT-GIPS-G02`), and a default that says
what it is meets that. No figure requires a Sharpe ratio, and one over an
assumed rate is the trap above.

### 4. The Sharpe ratio (`PORT-GIPS-F03`, `F05`)

Over the same 36 counted months as σ:

```
e_m    = r_m − rf_m
Sharpe = √12 × ē / s(e)
```

- **rf_m** is the risk-free index's return over the same calendar month,
  read at the same month-end closes as the benchmark's (§2).
- **s(e)** is the sample standard deviation of the excess returns, as
  Sharpe defined the ex-post ratio (1994). The common alternative divides by
  the portfolio's own σ. That is question 1 below.
- **ē × 12 over s(e) × √12**, which is √12 × ē / s(e). The mean is the
  arithmetic mean, as a ratio of a mean to a deviation must use.
- **The benchmark's Sharpe** is computed by the same function over the same
  months and the same rf (`PORT-GIPS-F03`).
- **The rate is named** wherever a ratio is shown: the index's name, its
  description, the holding it is built from, that it is total return net of
  the fund's expenses, its levels' source hash, and the assignment's date
  (`PORT-GIPS-F05`).

The ratio is annualized, as σ is: the mean excess return × 12 over the
deviation × √12. `PORT-GIPS-B07` forbids annualizing only a period under a
year, and a ratio is shown only over 36 months.

### 5. Drawdown (answer 5)

**Maximum drawdown** over a window: the largest fall of the cumulative
return index from a running peak to a later trough.

```
W_t = Π (1 + r_i) up to t,     DD = min over t of ( W_t / max_{s ≤ t} W_s − 1 )
```

- **Monthly by default**, at the same month-end closes as σ, so a figure and
  its benchmark's are read at the same dates.
- **`--drawdown daily`** reads the walk at every valuation day instead: each
  daily sub-period's close, and each Modified Dietz bridge's ends. These are
  the days the portfolio was valued, which is not every trading day. The
  output says how many there were. The benchmark is read at the same days,
  as its levels allow.
- **Reported with its dates:** the peak, the trough, and the recovery, the
  first close back at the peak, or null when not recovered. A depth is ≤ 0
  and is a return, labelled with its basis and its periodicity.
- **Over each row's window**, the same 36 months as σ, and **since
  inception** over the current track record.
- **Daily applies to drawdown only.** σ and the Sharpe ratio are monthly by
  `PORT-GIPS-F01` and `F03`, whatever `--drawdown` says. That is question 5
  below.

### 6. The command

**`pert risk`**, a new command, `risk-1.0`. The figures are not period
returns, and `pert periods`' table is already wide.

```
pert risk [--basis gross_of_fees] [--drawdown monthly|daily] [--estimate MAX_SHARE]
          [--account NAME] [--as-of DATE]
```

**Each row:** its as-of month end; whether it is an annual period end; the
months counted; and, for the portfolio and the benchmark, σ, Sharpe and
drawdown, each a value or null with its reason.

**The table's notes:**
- the basis (`PORT-GIPS-F04`);
- that σ is the sample deviation of 36 calendar-month returns × √12;
- the risk-free index, named in full (`PORT-GIPS-F05`);
- the drawdown's periodicity;
- every F02 disclosure;
- the §9.3 disclaimer, as an envelope field in JSON.

**At account level** the benchmark's figures are null, as its return is
(`PT-E-BENCHMARK-PORTFOLIO-ONLY`). The portfolio's risk-free rate applies to
an account's Sharpe ratio: the rate is the alternative to holding anything
at all, which does not depend on the account.

## Test obligations

Each cites its requirement, so `docs/gips-standard.md` doubles as the
coverage map:

- `test_port_gips_f01_stddev_is_from_36_monthly_returns_times_root_12`: the
  sample's σ, recomputed by hand from 36 month returns read off `pert twr`,
  and `statistics.stdev` over the same `Decimal`s as an outside reference.
- `test_port_gips_f01_benchmark_stddev_from_the_same_months`.
- `test_missing_stddev_emits_disclosure` (`F02`): a record of 35 months, a
  gap, and a benchmark month with no level, each null with its reason.
- `test_risk_measure_periodicity_parity` (`F03`): asking for portfolio and
  benchmark figures at different periodicities raises.
- `test_risk_free_rate_named_in_output` (`F05`).
- The `F04` disclosure line, in the golden file.
- A partial first month, an estimated month with and without `--estimate`,
  a break in the record, and a change of benchmark inside the 36.
- Drawdown: peak, trough and recovery by hand, monthly and daily; an
  unrecovered drawdown is null, not the last date.
- Schema 15 up and down, `pt risk-free assign`'s refusals, and the sample
  carrying a risk-free index.

A rehearsal on fafnir, as for ADR 0050: build the BIL index through `bmk`,
and check its monthly returns against BIL's closes and distributions read
from `duk` directly.

## Open questions for the owner

1. **Sharpe's denominator.** The deviation of the excess returns (Sharpe
   1994, recommended), or of the portfolio's returns. The two differ when the
   rate varies, which it did from 2022.
2. **Which rows.** Each fiscal year end with 36 months, plus the latest
   month end (recommended). Or only the latest. Or every month end, a rolling
   series, which is more than the summary needs.
3. **The risk-free series.** BIL, with its ~0.14% expense drag disclosed
   (recommended now, since it needs nothing new). SGOV starts in 2020, so it
   cannot cover a record begun earlier. A yield-accruing T-bill series later,
   if fafnir comes to store yields: that would be a `rate` security type in
   `bmk` and a `duk` command, and its own ADR.
4. **No rate, no ratio** (recommended), rather than Sharpe over 0%.
5. **Daily for drawdown only** (recommended). Or daily for the Sharpe ratio
   too, annualized by √252, which `PORT-GIPS-F03` allows only if the
   benchmark is computed daily as well, and which is the trap σ avoids.
6. **A new `pert risk` command** (recommended), or columns in `pert periods`.
7. **One phase or two.** σ and drawdown first, with no schema change, then
   the risk-free assignment (schema 15) and the Sharpe ratio. Or both at
   once. Recommended: two, checking in before schema 15.

## Owner's answers to the open questions (2026-11-30)

All seven as recommended, after the owner asked for two to be explained and
confirmed that σ and the Sharpe ratio are annualized (§2, §4):

1. **Sharpe's denominator** is the deviation of the excess returns.
2. **The rows** are each fiscal year end, and the latest month end.
3. **The risk-free series** is a BIL index built by `bmk`, its expense drag
   disclosed.
4. **No rate, no ratio.**
5. **Daily applies to drawdown only.**
6. **A new command**, `pert risk`.
7. **Two phases**, checking in before schema 15. Both ship in one release,
   so `risk-1.0` is published whole.

## As built (2026-11-30)

Both phases, in one release. Where the code settles what the text above
left open, or differs from it:

1. **A whole month** is one whose track record began on or before its first
   calendar day and ran to its last. §1 said a record must hold a value at
   the previous month's close. A record that begins on the 1st, funded at
   the start of that day, holds the whole month too, so it counts. The test
   is the one `pert periods` makes for a partial row (ADR 0045).
2. **Three annual periods** (`PORT-GIPS-F02`) are counted as fiscal year ends
   the record holds, not anniversaries. A record begun on 2021-01-04 holds
   three by 2023-12-31, and the disclosure is made there. Read that way, it
   is made more often, never less.
3. **Every fiscal year end the months reach has a row**, with its figures or
   the reason for each null, not only those with 36 months. The latest month
   end has a row when it is not a fiscal year end.
4. **The rate over a month** is read at the same month-end closes as the
   benchmark, and linked across a change of rate as a benchmark is. A month
   with no rate assigned leaves both sides' Sharpe ratio null
   (`PT-E-RISK-NO-RISK-FREE`). Excess returns that never vary have no ratio
   (`PT-E-RISK-SHARPE-UNDEFINED`).
5. **A ratio is shown to two places** in the table, through a new column
   kind, `ratio`, in `formatters/`. JSON and CSV carry it whole.
6. **`pt risk-free assign` and `show`.** No change type: `PORT-GIPS-G04`'s
   prospective and retroactive apply to benchmarks. The rate in force over
   each row is named in full beside every ratio, with its levels' source hash.
7. **The sample's risk-free index** is fictional, since no vendor's price is
   committed: `examples/sample_rf.bmk`, a T-bill fund, BILL, closing at
   100.00 on every weekday of a fictional calendar and distributing a twelfth
   of a yearly rate each month, 0.05% in 2021 and 4-5% from 2023. The
   portfolio's generator builds it, imports it and assigns it from
   inception. Its 2024 benchmark Sharpe ratio, −9.49, is the sample's Cash
   (0%) benchmark before 2025 against a positive rate: the arithmetic is
   right, and the benchmark disclosure says why.
8. **Rehearsed on fafnir** (`scripts/rehearse_index.py`): a BIL index built
   through `bmk`, 2024-01-02 to 2025-06-30, matched BIL's closes and its 17
   distributions compounded by hand from `duk` within 9e-33, and `duk ph
   --adj` within its rounding.

## Consequences

- **A new command**, `pert risk`, and a new output schema, `risk-1.0`: a
  minor release.
- **Schema 15** for the risk-free assignment: a migration, and a minor
  release in any case.
- **`docs/gips-standard.md` amended:** `PORT-GIPS-F01`'s data-model note says
  the series is computed from the walk, not stored.
- **The sample** gains a fictional risk-free index, generated as
  `sample.bmk` is, since no vendor's price is committed. Its record begins
  on 2021-01-04, so January 2021 is partial and 2023's year end has 35
  counted months: a null with its reason, on the committed file. 2024's and
  2025's year ends have rows. Its benchmark is Cash (0%) before 2025
  (ADR 0050, phase 3), so the benchmark's σ there is over 24 months of zero,
  which the table says.
- **`CLAUDE.md`'s table** says `pert` reports risk figures.

## Phasing

1. **σ and drawdown**, portfolio and benchmark, `pert risk` and `risk-1.0`.
   No schema change.
2. **The risk-free rate:** schema 15, `pt risk-free assign` and `show`, the
   Sharpe ratio, and the sample's risk-free index.

## Alternatives considered

- **Store the monthly series** (`PORT-GIPS-F01`'s data-model note). Rejected
  in answer 1: derived state with no gain in reproducibility.
- **Daily returns, scaled by √252, for σ.** Prohibited by `PORT-GIPS-F01`.
- **The population deviation**, dividing by n. Rejected in answer 2. Over 36
  months the two differ by a factor of √(36/35), about 1.4%.
- **The risk-free rate as a stored table of yields** in the `.port`, entered
  or imported from a file. Rejected in answer 3: `bmk` already builds a total
  return from what fafnir holds, with every distribution audited and every
  input hashed, and a second path for the same kind of series would need its
  own checks.
- **The risk-free rate as the benchmark.** It is a different question: a
  benchmark is what the portfolio is measured against, and the rate is what
  holding nothing would have earned. One series may be both, but one
  assignment does not imply the other.
