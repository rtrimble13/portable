# ADR 0065 — Beta, Jensen's alpha, Treynor, M², Sortino and Calmar: risk-adjusted figures over `pert risk`'s 36 months

- **Status:** Accepted (2026-12-12). The owner chose the scope and answered
  the three definition questions as recommended (see Owner's answers).
- **Date:** 2026-12-12
- **Milestone:** v0.2 (`pert`), requested by alpha-tango's
  `portfolio-analytics` skill (its roadmap, "Possible requests to portable")
- **Governs:** `PORT-GIPS-F03` (matched periodicity and method), `F04` (the
  basis risk figures use), `F05` (the risk-free rate named), `B07` (nothing
  under a year annualized); `CLAUDE.md` invariants 1, 6, 9 and 10
- **Depends on:** [ADR 0051](0051-risk-figures.md) (the 36 calendar months,
  the risk-free index, the Sharpe ratio, drawdown),
  [ADR 0054](0054-tracking-error-and-capture.md) (the relative figures and
  the refusal at Cash (0%))

## Context

ADR 0051 built the three-year standard deviation, the Sharpe ratio and
drawdown. ADR 0054 added tracking error, the information ratio and capture.
Both deferred the rest of the standard risk-adjusted figures "until something
needs them". ADR 0054 §7 also expected beta and alpha to wait for `risky`.

Something now needs them. alpha-tango's `portfolio-analytics` skill reports
on a portfolio kept here, to a CFA-charterholder standard, and computes no
figure itself. It lists what `pert risk` lacks: beta, Jensen's alpha, the
Sortino ratio and downside deviation, the Treynor ratio, M², the Calmar
ratio, and volatility over windows other than 36 months.

`docs/gips-standard.md` already binds the first six. `F03` requires one
periodicity and one method for the portfolio and the benchmark. `F05`
requires the risk-free rate to be named wherever one is used.

### The traps

- **Each figure has more than one definition in use.**
  - Beta can be regressed on raw returns or on excess returns.
  - Sortino's minimum acceptable return can be zero, a stated target, or
    the risk-free rate. Its downside deviation can divide by every month
    or only by the months that fell short.
  - M² can lever by the deviation of returns or of excess returns.
  - Calmar's drawdown can be monthly, daily, or since inception.

  A figure without its definition cannot be compared with anyone else's.
- **Treynor over a negative beta ranks backwards.** A portfolio with a
  negative beta and a negative excess return gets a positive Treynor ratio.
- **Over Cash (0%), every regression on the benchmark is meaningless.** The
  benchmark's excess return is then minus the risk-free rate. That is ADR
  0054's trap again.

## Decision

### 1. Where they are computed

**In `services/risk.py`, in `Decimal`, over each row's 36 counted months**,
the months ADR 0051 §1 chooses. These are short closed forms: a slope, a mean,
a deviation and a ratio. None of them needs a solver or a float, so none of
them waits for `risky`. ADR 0054 §7's expectation is overtaken: an OLS slope
of one regressor is not the factor regression `risky` is for.

### 2. Beta and Jensen's alpha (answer 2)

- **Regressed on monthly excess returns**: each side less the same month's
  risk-free return, as the CAPM is stated.
  - `beta` is the least-squares slope.
  - `alpha` is the intercept times 12: `12 x (mean portfolio excess - beta x
    mean benchmark excess)`. This is arithmetic, as the Sharpe ratio's mean
    is.
- **With no risk-free rate assigned over the months**, both are refused with
  `PT-E-RISK-NO-RISK-FREE`, as the Sharpe ratio is. Neither is ever computed
  over 0%.
- **A benchmark whose excess return never varies** gives no beta
  (`PT-E-RISK-BETA-UNDEFINED`).

### 3. Treynor

- **The mean monthly excess return times 12, over beta.**
- **Refused when beta is zero or below** (`PT-E-RISK-TREYNOR-UNDEFINED`). A
  negative beta turns the ranking upside down, and showing such a ratio
  would mislead.

### 4. M²

- **Modigliani and Modigliani's risk-adjusted return**: the mean risk-free
  return times 12, plus the portfolio's Sharpe ratio times the benchmark's
  risk.
- **The benchmark's risk is the deviation the Sharpe ratio divides by**: the
  sample deviation of its excess returns, times √12.
  - With a constant rate this is the textbook form, `r_f + Sharpe x
    sigma_B`.
  - With a varying rate it keeps M² consistent with `pert`'s Sharpe ratio.
    The benchmark's own M² is then its mean monthly return times 12, and
    the gap between the two is `(Sharpe - benchmark Sharpe) x benchmark
    risk`.
- **Both figures are reported**: `m_squared`, and `benchmark_m_squared` beside
  it.
- **The figure is arithmetic and annualized, not a compounded return.** The
  output says so, so that no reader sets it beside a time-weighted annual
  return.

### 5. Sortino and downside deviation (answer 3)

- **The minimum acceptable return is the risk-free index**, month by month:
  the rate the Sharpe ratio uses, so the two ratios differ only in what
  counts as risk.
- **The downside deviation** is
  `sqrt(sum of min(excess, 0)^2 / 36) x sqrt(12)`.
  - It is taken over every month, as Sortino and Price define the target
    semideviation.
  - A month at or above the rate is a shortfall of zero, not a missing
    month.
- **The Sortino ratio** is the Sharpe ratio's numerator, the mean excess
  return times 12, over the downside deviation.
- **With no month short of the rate**, the deviation is 0 and the ratio is
  refused (`PT-E-RISK-SORTINO-UNDEFINED`).
- **Both are computed for the portfolio and for the benchmark**, by the same
  function (`F03`), and for an account.

### 6. Calmar (answer 4)

- **The row's 36-month return annualized, over the size of the row's maximum
  drawdown.** The return is linked and annualized by anniversary, as every
  annual return here is.
- **The drawdown is the row's own**, at `pert risk`'s periodicity: monthly
  unless `--drawdown daily`. The output names that periodicity.
- **No fall gives no ratio** (`PT-E-RISK-CALMAR-UNDEFINED`). A refused
  drawdown refuses the ratio with the same reason.
- **The annualized return is reported beside it** (`annualized_return`).
- **Computed for the portfolio, the benchmark and an account.**

### 7. Which side, which level

| Figure | Portfolio | Benchmark | Account |
|---|---|---|---|
| Sortino, downside deviation, Calmar | yes | yes, same function | yes |
| Beta, Jensen's alpha, Treynor, M² | yes | M² only (its own) | refused, `PT-E-BENCHMARK-PORTFOLIO-ONLY` |

- **Beta, Jensen's alpha, Treynor and M² compare the portfolio with its
  benchmark.** They are therefore under ADR 0054's rule: all are refused with
  `PT-E-RISK-BENCHMARK-DEFAULT` unless a real benchmark stands beside every
  one of the 36 months.

### 8. Output

- **`risk-1.2`**:
  - **Each side** gains `downside_deviation`, `sortino`, `annualized_return`
    and `calmar`, each with its `*_refusal`.
  - **Each row's `relative`** gains `beta`, `jensens_alpha`, `treynor`,
    `m_squared` and `benchmark_m_squared`, with their refusals.
  - **A report-level `risk_adjusted` object** states every definition.
  - Nothing in 1.1 changes, so a 1.1 reader still reads 1.2.
- **The table** gains nine columns: Sortino, the benchmark's Sortino, the
  downside deviation, Calmar, the benchmark's Calmar, beta, Jensen's alpha,
  Treynor and M². Each refusal is marked once.
- **`pert summary`** renders `pert risk`'s own table and embeds its data, so
  it becomes **`summary-1.3`**.

### 9. Not now (answer 1)

**Volatility over windows other than 36 months.** These are 12-month and
60-month deviations, or one since inception. Each needs new rows or windows in
`pert risk`, and `F01`'s three-year figure must stay the one presented.
alpha-tango's roadmap lists it; it waits until it is asked for on its own.

## Owner's answers (2026-12-12)

1. **Scope:** all of them but volatility over other windows.
2. **Beta and alpha:** regressed on excess returns over the risk-free index.
3. **Sortino's minimum acceptable return:** the risk-free index, each month.
4. **Calmar's drawdown:** the row's own 36-month drawdown, at the periodicity
   `pert risk` uses.

## Test obligations

- `tests/unit/test_risk_adjusted.py` checks each function against a
  reference outside the code:
  - beta and alpha against exact fractions and `scipy.stats.linregress`;
  - the benchmark's beta on itself is exactly 1;
  - Treynor refused at a beta of zero and below;
  - M² against the textbook form at a constant rate, and its gap from the
    benchmark's as the Sharpe gap times the risk;
  - the downside deviation by hand;
  - Sortino sharing the Sharpe numerator, and refused with no shortfall;
  - Calmar against a compounded return computed apart, and refused with no
    drawdown.
- `_capm`, the path `pert risk` takes, gives each CAPM figure from the
  functions above on a benchmark that varies. It refuses a beta across
  periodicities (`F03`).
- Through the CLI, on the sample:
  - Sortino, the downside deviation and Calmar are recomputed from the
    row's own `months` and the rate's index file;
  - every CAPM figure is refused with `PT-E-RISK-BENCHMARK-DEFAULT`, since
    the benchmark is Cash (0%) before 2025;
  - the benchmark's Calmar ratio is refused because its index never fell.
- On ADR 0054's scratch copy, whose benchmark from inception is the
  risk-free index itself:
  - the benchmark's excess return is zero every month, so beta, alpha and
    Treynor are refused with `PT-E-RISK-BETA-UNDEFINED`;
  - M² is exactly the mean rate x 12;
  - with the rate removed, only the figures that read it are refused.

  No committed index other than the rate covers 36 months, so a computed
  beta is checked in the unit tests, not through the CLI.
- Account level gives Sortino and Calmar, and refuses the CAPM figures with
  `PT-E-BENCHMARK-PORTFOLIO-ONLY`.
- `risk-1.2` and `summary-1.3` are validated against real output, and the
  goldens are regenerated.
