# ADR 0067 — `risky`: the ex-ante risk of the book as it stands, from its securities' own history, every figure in `Decimal`, and VaR backtested before it is believed

- **Status:** Accepted (owner, 2026-12-13). Drafted at the start of
  milestone v0.4, at the owner's request, before any code. The owner accepted
  every recommendation; see Owner's answers
- **Date:** 2026-12-13
- **Milestone:** v0.4 (`risky`), epic #19
- **Governs:** issues #21 (volatility and covariance) and #22 (VaR and CVaR,
  with exception backtesting) in phase 1, and the order of #20 and #23–#26;
  `src/portable_risky/`; `CLAUDE.md` invariants 1, 6, 8, 9 and 10;
  `PORT-GIPS-H08`, `I11` and `J04` (theoretical, supplemental, never linked)
- **Depends on:**
  [ADR 0061](0061-po-from-first-principles.md) (the book, the history and the
  estimators, which `risky` shares with `po`, and §7's determinism and its
  as-built note on the CPU),
  [ADR 0050](0050-benchmark-construction.md) (a `.bmk`'s total return, which
  the history is walked from),
  [ADR 0021](0021-derived-state-as-of-a-past-date.md) (holdings as of a past date,
  for the backtest)
- **Relates:**
  [ADR 0051](0051-risk-figures.md) and [ADR 0065](0065-risk-adjusted-figures.md)
  (`pert risk`, the ex-post figures this is not),
  [ADR 0058](0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md),
  [ADR 0062](0062-economic-indicators-are-read-through-duk.md) and
  [ADR 0063](0063-forecasts-are-read-through-duk.md) (what waits on fafnir)

## Context

### What `risky` is for

`pert` measures what the portfolio earned and how its returns varied: ex
post, from its own track record, under the GIPS-modelled rules of
`docs/gips-standard.md`. `po` proposes where the portfolio should go. Neither
answers the question the owner asks before acting: **what could the book I
hold today lose, and is the model that says so any good?**

The roadmap's v0.4 lists seven things: exposure analytics, volatility and
covariance, VaR and CVaR with exception backtesting, stress testing and
historical replays, option greeks and scenario surfaces, fixed income
duration and key-rate durations, and drawdown and tail analytics. Issues
#20–#26 specify each, and epic #19 binds them.

### What already exists

`po` built most of the machinery `risky` needs, on purpose (ADR 0061 §3:
"shared with `risky` (#21)"):

- **A book** (`domain/book.py`), read by `services/optimization_inputs.py`
  from a `.port` (every account's holdings at `--as-of`, valued as a snapshot
  values them, cash as one line) or from a custom `.bmk` (its declared
  weights).
- **A history** (`optimize/estimate.History`): each asset's monthly total
  return, walked from a `.bmk`'s stored unadjusted closes, splits and
  dividends exactly as the index engine walks its level. A `.port`'s
  holdings are read from a `.bmk` that holds them.
- **Estimators**: sample, Ledoit–Wolf, OAS and EWMA covariance, with
  provenance, coverage and refusals (ragged history, too few observations,
  not positive semi-definite).
- **Tail figures in `Decimal`** (`services/tail_risk.py`): CVaR as the mean
  of the worst `(1 − a)T` losses, the last counted in part, and VaR as the
  `ceil(aT)`-th smallest, from scenarios read once as `Decimal`.
- **Scenario sets**: historical, block bootstrap and Monte Carlo, each from
  a stated seed.

### What the issues say, and what has changed since they were written

The issues were filed before ADR 0061. Two of their premises no longer hold:

- **C++.** #19, #22 and #24 name C++ hot paths under ADR 0008. ADR 0061
  superseded ADR 0008, and `portable` is pure Python. A native need starts
  with a new ADR, after a profile shows one.
- **Factor models.** #20 and #23 assume a factor model shared with `po`.
  ADR 0058 puts every factor model in fafnir, read through `duk`. Factor
  exposures and a factor replay wait on fafnir's factor platform.

Their traps all hold, and this ADR keeps every one.

### Determinism, as `po` found it

On 2026-12-13 `po`'s golden files failed on some CI runners and passed on
others (ADR 0061, "As built: the golden files and the CPU"; PR #116).
OpenBLAS picks its kernels by the CPU, and two kernels sum in different
orders. A covariance from `xc.T @ xc` is exactly such a sum. `po` lives with
it because a solver is floating point by nature, and pins one kernel in the
tests. `risky` has no solver, and nothing it reports needs to be a float.

## Decision

### 1. `risky` measures the book as it stands, ex ante, and says so

- **The subject is a book on a date:** the `.port`'s holdings at `--as-of`,
  or a custom `.bmk`'s weights, read by the same functions `po` reads them
  with. `risky` reports what that book would have done over its securities'
  own history. It does not report what the portfolio did; that is `pert`.
- **Every figure is theoretical supplemental information**
  (`PORT-GIPS-H08`, `I11`). It is never linked onto, placed in, or compared
  as if it were the portfolio's track record (`J04`). The output carries
  `po`'s `theoretical` block (`is_supplemental`, always true) and a first
  footnote saying the figures are ex ante and hypothetical, and the
  envelope's `disclaimer` is null, as `po`'s is, because no return the
  portfolio earned is shown.
- **`risky`'s volatility is not `pert`'s three-year standard deviation.**
  `PORT-GIPS-F01`'s figure is ex post, from the portfolio's 36 monthly TWRs.
  `risky`'s is ex ante, from today's weights over the securities' history.
  They are different numbers answering different questions, and neither
  command prints the other's. The labels say "ex ante" and "ex post".

### 2. One estimation, shared with `po`, in `portable_core`

- **The book and the history** are read by `services/optimization_inputs.py`,
  unchanged in what it reads. No second reader of a `.port` or a `.bmk` is
  written.
- **The covariance** is `optimize/estimate.estimate_covariance`, called by
  both CLIs. #21's acceptance, "`po` and `risky` produce identical
  covariance for identical inputs", is a test that calls both commands on
  the same files and compares the bytes.
- **No CLI imports another.** `portable_risky` is thin, as `portable_po` is:
  it parses, calls `services/`, and formats.
- **The figures** live in new `services/` modules, `Decimal` only:
  `services/ex_ante_risk.py` (volatility, contributions, correlation),
  `services/value_at_risk.py` (VaR and CVaR, extending `tail_risk.py` rather
  than repeating it), and `services/var_backtest.py`.
- **Imports stay lazy.** `risky --help` and `risky --version` import nothing
  beyond the standard library and Typer; numpy is imported only inside the
  estimator, when a command that needs it runs.

### 3. Every figure `risky` reports is computed in `Decimal`

The figures of phase 1 are sums, products, square roots, sorts and
logarithms. None needs a float:

- **Book volatility** is `sqrt(w′Σw)`, from the `Decimal` covariance and
  weights.
- **Each asset's contribution** is `w_i (Σw)_i / σ`. The contributions sum
  to σ exactly, up to the one square root, and that is tested.
- **Historical VaR and CVaR** are sorts and means of each scenario's book
  return, `Σ w_i r_i,t`, read from the `Decimal` history (§5).
- **The backtest statistics** are logarithms of counts (§6). The χ² p-values
  are computed in `Decimal` by series, and held to `scipy.stats.chi2` in the
  tests.

What is left is the covariance itself, which `estimate.py` computes in numpy
and converts to `Decimal`. That conversion carries the CPU's kernel into
every figure built on it (see Context). The recommendation, put to the owner
as question 5, is to **compute the sample, Ledoit–Wolf, OAS and EWMA
covariance in `Decimal`** in `estimate.py`, for both CLIs. Each is a closed
form of sums and products. `po` converts the result to floats at its solver's
boundary, as it does now. The positive-semi-definite check stays an
eigenvalue in numpy, to its stated tolerance: it decides a refusal, and is
not a reported figure.

Then `risky`'s output is the same bytes on every CPU, and invariant 6 holds
for it without a pinned kernel. `po`'s golden files may move in their last
digits once, in the pull request that makes the change.

### 4. Frequency is stated, and never mixed

- **Two frequencies:** `monthly`, as `po` estimates now, and `daily`, one
  return per session of the `.bmk`'s calendar. The history gains a frequency
  and its period ends; the total-return walk is the one #14 wrote, sampled at
  every session instead of every month end. `po` stays monthly, as the owner
  chose for it.
- **Every figure is at one frequency**, which the result records (#21's
  `test_periodicity_is_recorded_on_the_result`). A daily and a monthly figure
  are never combined, compared or placed in one table.
- **The horizon is one period.** A daily VaR is a one-day VaR, and a monthly
  VaR a one-month VaR. **No square-root-of-time scaling** is offered: it
  assumes independent, identically distributed returns, which #22 forbids
  using without saying so, and the safest way to say so is not to do it. A
  longer horizon, if one is wanted later, is measured from non-overlapping
  returns over that horizon.
- **Annualization** applies to monthly volatility only, ×√12, as `po`'s
  covariance is ×12. A daily volatility is reported daily. A 252-day year is
  a convention, not a fact of the `.bmk`'s calendar, and is not assumed.
- **The defaults** (question 1): `risky vol` monthly over 60 months, as `po`;
  `risky var` and `risky backtest` daily over 500 sessions. Every default is
  stated on the result as a default.

### 5. VaR and CVaR: historical simulation of today's book

- **Scenarios** are the history's periods. In each, the book's return is
  `Σ w_i r_i,t`, with today's weights. That is the standard historical
  simulation: today's holdings, revalued under each past period's moves.
- **CVaR beside every VaR.** VaR says nothing of a breach's size; CVaR does
  (#22). Both are computed by `tail_risk.py`'s definitions, so `po`'s CVaR
  and `risky`'s CVaR of the same weights over the same scenarios are the
  same number, and a test says so. CVaR ≥ VaR for every sample, and a
  property test holds it.
- **Labelled in full**, every time: method, confidence, horizon, frequency,
  window and number of observations (#22's
  `test_var_result_carries_horizon_confidence_method_and_sample_size`).
  "One-day 99% historical VaR, 500 sessions to 2026-12-11", never "VaR".
- **In money and in percent.** For a `.port`, the loss is also stated in
  dollars: the percent times the book's market value at `--as-of`, in
  `Decimal`, to the cent. A `.bmk` has no money, so percent only.
- **Confidence** is 0.95 unless stated, as in `po`, and the result says when
  the default was used. Several may be stated at once (`--confidence 0.95
  --confidence 0.99`).
- **Cash** is riskless, as in `po`: its return in each period is the stated
  `--riskless-rate` over the period, and a book holding cash is refused
  without one. Zero may be stated; it is never assumed.
- **What phase 1 refuses**, with its issue in the remedy:
  - **an option** in the book. A linear weight on an option misstates its
    loss in exactly the tail VaR measures (#22, #24). It is revalued in a
    later phase, or the book is refused;
  - **a bond** the `.bmk` does not hold, as `po` refuses any asset it cannot
    find. Bond revaluation is #25's;
  - **a short history** (§7).

  Parametric (normal and Student-t) and Monte Carlo VaR follow in phase 2,
  each from the same covariance, Monte Carlo from a stated seed.

### 6. The backtest: exceptions counted, and two tests of them

A VaR model that has never been backtested is an assertion (#22).

- **Rolling, out of sample.** For each period `t` of the backtest window,
  VaR is estimated from the `W` periods before `t`, with the book as it was
  held at the close before `t`, and compared with that book's loss over `t`.
  An **exception** is a loss greater than the VaR.
- **The realized side is the hypothetical P&L** (question 3): the book held
  at the start of each period, under that period's returns, with no trading,
  fees or flows inside it. That is what the VaR forecast, so it is the fair
  test of the model. For a `.port`, the book at each date is its holdings as
  of that date, rolled back as ADR 0021 does; for a `.bmk`, the membership in
  force. The portfolio's actual return, with its trades and fees, is
  `pert`'s, and is not mixed in here.
- **Kupiec's proportion-of-failures test**: the likelihood ratio of the
  observed exception rate against `1 − a`, χ² with one degree of freedom.
- **Christoffersen's independence test**: whether an exception makes the next
  more likely, from the four transition counts, χ² with one degree of
  freedom; and the conditional-coverage test, their sum, with two.
- **Each reported with** the number of periods, the expected and observed
  exceptions, each statistic, its p-value, and the dates of every exception.
  The verdict is the owner's: `risky` reports the statistics at the stated
  significance and does not call a model "accepted".
- **Pinned values.** Both tests are checked against hand-worked series and
  against an independent computation in the tests (#22's
  `test_kupiec_and_christoffersen_against_known_series`). The edge cases are
  stated, not guessed: no exceptions and all exceptions have closed forms
  (`0 ln 0 = 0`), and a series with no exception after an exception leaves
  Christoffersen's test undefined, reported as null with the reason.

### 7. A short sample is refused, not estimated

#21 and #22: a short window is a different estimator, and a 99% VaR from
100 observations is a guess from one point. The minimums, put to the owner
as question 4:

- **VaR and CVaR:** the tail holds at least **5 observations**,
  `(1 − a) T ≥ 5`. So 95% needs 100 periods and 99% needs 500.
- **The backtest:** at least **5 expected exceptions**, `(1 − a) N ≥ 5`,
  the usual condition for a χ² approximation to hold. So 95% needs 100
  periods tested and 99% needs 500, each after its own estimation window.
- **Volatility and covariance:** `po`'s rule, at least as many observations
  as assets, refused below it unless accepted on purpose and recorded, and
  a floor of 24 observations for any volatility.

This is why §4 recommends daily for VaR. Sixty months at 95% hold three
losses in the tail, and are refused; a monthly backtest at 95% over five
years expects three exceptions, which no test can tell from chance.

### 8. Commands and output

| Command | Reports | Schema |
|---|---|---|
| `risky vol` | the book's ex-ante volatility, each asset's volatility and contribution, and the correlation matrix | `risky-vol-1.0` |
| `risky var` | historical VaR and CVaR at each confidence, in percent and dollars; from phase 2 by any `--method` | `risky-var-1.0`, then `1.1` |
| `risky backtest` | the exceptions, Kupiec, Christoffersen and conditional coverage | `risky-backtest-1.0`, then `1.1` |

- Each takes the book as `po` does (a `.port`, or `--model MODEL.bmk`), the
  history's `--history HISTORY.bmk`, `--as-of`, `--frequency`, `--window`,
  and the covariance method where one is used, which, as in `po`, has no
  default at the estimator and is stated on the result.
- Every command has `--format table|json|markdown|csv`, `-v`, `--quiet` and
  `--no-color`, and reads nothing it does not report the hash of: the book,
  the history and the parameters, as `po` does.
- Errors are `PT-E-RISKY-*`, apart from `pert`'s `PT-E-RISK-*`:
  `PT-E-RISKY-SHORT-SAMPLE` and `PT-E-RISKY-UNSUPPORTED-INSTRUMENT`, each a
  validation error (exit 4), and `po`'s `PT-E-OPT-INPUT` for anything the
  shared readers refuse.
- `risky` writes nothing. It is read-only on both files.

### 9. Phases

Each is a minor release with its own as-built section here.

1. **Volatility, historical VaR and CVaR, and the backtest** (#21, #22 in
   part): daily history; the covariance in `Decimal` (if question 5 is
   accepted); `risky vol`, `risky var`, `risky backtest`. Released in two
   parts if the owner prefers: `vol` first, then `var` and `backtest`.
2. **The rest of #22:** parametric (normal, Student-t) and Monte Carlo VaR,
   and bootstrapped scenarios, from `po`'s scenario sets.
3. **Exposure** (#20) without factors: asset class (ADR 0048's declared
   classification), sector, industry and country as stored, concentration
   (largest lines, Herfindahl, effective number), gross and net. Unknown
   look-through is reported as unknown.
4. **Drawdown and tail** (#26) of the book's hypothetical history, and
   **stress tests** (#23): user-defined shocks and replays of the securities'
   own returns over a stored, named window, labelled as a security replay.
   A factor replay waits on fafnir.
5. **Options** (#24) and **fixed income** (#25), each with revaluation under
   every scenario, and the inputs they need named: implied volatility as an
   input, a curve with its source.

**Waiting on fafnir, and not in any phase here:** factor exposures and
factor risk (ADR 0058), forecast volatility, VaR and expected shortfall
(ADR 0063), and macro scenarios (ADR 0062).

## Questions for the owner

1. **Frequency.** Daily for VaR and its backtest, monthly for volatility, as
   §4 recommends? Or monthly everywhere, accepting that VaR then needs eight
   years of history at 95% and the backtest has almost no power?
2. **Ex ante.** `risky` measures today's book over its securities' history
   (§1), and leaves the portfolio's realized returns to `pert`. Agreed?
3. **The backtest's realized side.** The hypothetical P&L of the book held
   at each period's start (§6), or the portfolio's actual return, or both
   side by side?
4. **The minimums.** Five observations in the tail and five expected
   exceptions (§7)? Basel's 99% VaR over 250 days, with 2.5 in the tail,
   would be refused under this rule.
5. **The covariance in `Decimal`** (§3), for both CLIs, so `risky` is the
   same bytes on every CPU and `po`'s golden files move once? Or `po`'s
   float estimator as it is, with `risky`'s figures rounded at a stated
   boundary and the same "rarely, not never" that ADR 0061 now records?
6. **Phase 1 in one release, or two** (`vol` first)?

## Owner's answers (2026-12-13)

The owner accepted all six recommendations:

1. **Frequency:** daily for VaR and its backtest, monthly for volatility, as
   §4 says.
2. **Ex ante:** today's book over its securities' history; the realized
   returns stay `pert`'s.
3. **The backtest's realized side:** the hypothetical P&L of the book held
   at each period's start.
4. **The minimums:** five observations in the tail, five expected
   exceptions, and §7's floor for volatility.
5. **The covariance in `Decimal`,** for both CLIs.
6. **Two releases.** The question carried no recommendation of its own, so
   the split was chosen here: part 1 moves the shared covariance to
   `Decimal`, which moves `po`'s golden files, and adds `risky vol`; part 2
   adds `risky var` and `risky backtest`.

## As built: phase 1, part 1 (2026-12-13), 0.31.0

The covariance in `Decimal`, and `risky vol`. Where the code settles what
the text above left open:

- **`optimize/covariance.py`** holds the sample, Ledoit–Wolf, OAS, EWMA and
  pairwise estimators as closed forms in `PORTABLE_CONTEXT`, 34 digits. It
  imports nothing but the standard library and `portable_core`, and a test
  holds it to that. `estimate_covariance` calls it for `po` and `risky`
  alike; the upper triangle is computed and mirrored, so the matrix is
  exactly symmetric. 200 assets over 60 months take 0.35 s.
  - **The numpy forms stay for resampling's draws** (ADR 0061, #90 part
    3b), which are floats from a generator, not a `History`. A test holds
    each `Decimal` estimator to its numpy form within 1e-13 of the largest
    entry, and the sample covariance to exact fractions within 1e-30.
  - **`po`'s golden files moved** in the sixteenth digit of unrounded
    fields: a constraint's value, an expected return. No reported weight
    moved. The shrinkage is reported at its full precision, and the
    covariance's parameters record `arithmetic: decimal` in place of
    numpy's version, since numpy no longer computes it. The positive
    semi-definite check is still numpy's eigenvalue, to its tolerance: it
    decides a refusal and reports nothing.
- **One variance.** `services/ex_ante_risk.variance` is `w′Σw` for both
  CLIs: `po`'s book and target volatility call it, and `Book.digest()` is
  the book hash both record. A unit test and an integration test (`po
  optimize` beside `risky vol` on the same files) hold the two to the same
  bytes.
- **`risky vol` is monthly only** in this release. The daily history moves
  to part 2, where VaR needs it, and `--frequency` arrives with it, so no
  flag is offered that only one value of would work.
- **The floor of 24 months** is checked on the months the covariance read:
  the window, or under `pairwise` the fewest any asset had. It is checked
  after estimation, so a ragged or too-short window is refused first by the
  shared estimator, with its own reason.
- **Cash** is the estimator's riskless asset: zero variance, a contribution
  and share of exactly 0, and no row or column in the correlations.
- **An option** in a `.port`'s book is refused before the history is read
  (`PT-E-RISKY-UNSUPPORTED-INSTRUMENT`, exit 4). A bond is measured when
  the history's `.bmk` holds it by symbol, as §5 says; otherwise the shared
  matcher refuses it.
- **`csv`** renders the asset table alone, since a CSV is one table; `table`
  and `markdown` add the correlations as a second.
- **Startup.** `risky --help` imports no numerical library: the command
  module imports the service, and numpy with it, when it runs.
- **Tests.** The sample indexes hold eleven months, under the floor. The
  integration tests build a three-year `.bmk` of the sample portfolio's
  five holdings from seeded random walks
  (`tests/integration/risky_history.py`), which serves both as a `.bmk`
  book and as `examples/sample.port`'s history. Its golden files in four
  formats are in `tests/golden/risky/`.

## As built: phase 1, part 2 (2026-12-14), 0.34.0

Daily history, `risky var` and `risky backtest`, completing phase 1. Where
the code settles what the text above left open:

- **The daily walk is the monthly one.** `optimization_inputs` holds one
  share of each security session by session (`_Walk`): a split at the open
  of its ex-date, a dividend reinvested at its ex-date close, a spinoff's
  shares at their close. A monthly return is that walk sampled at month
  ends, computed exactly as before, so `po`'s figures did not move; a test
  compounds a month's daily returns to its monthly one within 1e-25.
- **`History` gains a frequency** and, for a daily one, the session its
  first return is measured from. A monthly history hashes as it did before,
  so `po`'s recorded input hashes stand. Every estimate refuses a daily
  history, since each annualizes ×12; `risky vol` stays monthly, and
  `--frequency` is on `var` and `backtest` only.
- **The window** is the last `--window` sessions of the history `.bmk`'s
  calendar on or before `--as-of`, read with the session before them. A
  calendar that ends before `--as-of` is a warning on the result, and the
  label names the last session, so the window is never silently stale.
  Monthly has no default window: at 95% it needs 100 months.
- **One tail definition.** `tail_risk.losses` and `tail_risk.of_losses` are
  the arithmetic `po` reports CVaR by, and `risky` calls them. `po`'s
  historical scenarios are read into its solver through floats, and its
  reported CVaR from those floats' shortest text; `risky` reads the
  `Decimal` returns themselves. On returns a float holds exactly, the two
  give the same bytes, and a test says so; on others they agree to a
  float's precision. Reading `po`'s scenarios in `Decimal` too is a
  follow-up, not done here, because it moves `po`'s golden files again.
- **Cash** earns the stated `--riskless-rate`: a twelfth a month, as `po`
  accrues it, or the rate times the calendar days since the session before
  over 365, a session. No 252-day year is assumed. A book with no weight in
  cash needs no rate.
- **An asset without a return in every period** a book reads is refused
  (`PT-E-RISKY-SHORT-SAMPLE`), never dropped or zero-filled. No `--ragged`
  policy is offered for VaR: a scenario is every asset in one period, and a
  shorter `--window` is the stated remedy.
- **Dollars** for a `.port` are each fraction times the book's market value
  on its date, rounded half-even to the cent at presentation (ADR 0005).
- **The backtest** reads `--window` + `--periods` periods (500 + 250
  sessions by default) and tests the last `--periods`. The book held
  through period `t` is the one at the end of `t − 1`: a `.port`'s holdings
  rolled back and valued there by `book_from_portfolio`, as a snapshot
  values them, or a `.bmk`'s declared membership in force. So a `.port`
  must be priced at every period end of the span: the sample portfolio,
  priced about monthly, is refused with the valuation's own reason and a
  remedy naming the backtest, and the tests price a copy daily. A `.bmk`'s
  declared weights are held constant between reconstitutions; its drift
  with prices would need a build, and is not modelled.
- **The statistics are `Decimal`.** Logarithms and exponentials at 60
  digits; the chi-squared tail with one degree by the complementary error
  function, its series below 6 at 90 digits and its continued fraction
  above, which agree to 40 digits where they meet; with two degrees,
  `exp(−x/2)`. They match scipy to its own precision, and the hand-worked
  series in the tests to the float formula.
- **Christoffersen's test is undefined** when either row of the transition
  matrix is empty: no period follows an exception (which includes a span
  with none, or one only at its end), or none follows a period without
  one. It is reported as null with that reason, and so is the conditional
  coverage. Kupiec's test has its closed forms at no exceptions and at
  every period one.
- **Each test's p-value is set beside `--significance`** (0.05 unless
  stated) as `rejected`. Not rejecting is reported as `false`, never as
  "accepted".
- **A p-value in `table` and `markdown`** is shown to four places, and as
  `< 0.0001` below that (`ColumnKind.PROBABILITY`), so no p-value reads as
  zero. JSON and CSV carry it whole.
- **Tests.** The three-year history of part 1 serves again: a `.bmk` book's
  backtest over 500 sessions after a 250-session window, recounted in the
  test with numpy's inverted-CDF quantile; the statistics against scipy;
  and a `.port` priced daily over 2025. Golden files in four formats for
  each command are in `tests/golden/risky/`.

## As built: phase 2 (2026-12-25), 0.35.0

Parametric, Monte Carlo and block-bootstrap VaR, by `--method` on `risky var`
and `risky backtest` alike, completing #22. Where the code settles what the
text above left open:

- **One model, two commands.** `services/var_models.py` holds the method and
  everything it needs stated, and a `Forecaster` that both commands hand the
  same window. A test takes an exception's VaR from the backtest and asks
  `risky var` for it on the session before: the same bytes, by every method.
  `services/historical_var.py` is renamed `value_at_risk.py`, the name §2
  gave it, since it no longer measures only one.
- **The covariance** is the shared estimator's, over one period of either
  frequency and never annualized (`estimate.period_covariance`). A monthly
  one, ×12, is `po`'s and `risky vol`'s to the byte. Ledoit–Wolf is the
  default, as it is for `risky vol`, and stated as one. It reads only the
  assets held at a weight other than zero, and only the window.
- **The distribution has no default.** A normal understates a fat tail and a
  Student-t's degrees of freedom are a judgment, so `--distribution` is
  required, and `--degrees-of-freedom` with `student_t`: a whole number from
  3, below which it has no variance, to 1,000. They are not estimated from
  the window. The window's skewness and excess kurtosis are reported beside
  the fit, with the degrees of freedom that kurtosis implies, so the owner
  can see whether the shape assumed is the shape observed.
- **The Student-t keeps the covariance's variance.** It is scaled by
  `sqrt((v − 2) / v)`, so its degrees of freedom change the tail's shape and
  not the volatility. Under Monte Carlo it is the multivariate t: one scale
  for every asset in a scenario, so they fall together.
- **The mean** is the book's over the window by default, as historical
  simulation implies, so the methods differ in shape alone. `--mean zero`
  takes no drift from the window; cash earns its stated rate either way.
- **In `Decimal`, the draws included.** `po`'s Monte Carlo set is numpy's
  `multivariate_normal`, factored in LAPACK, whose last digits can follow the
  CPU. `risky` reports what it draws, so §3 rules that out:
  `optimize/draws.py` takes whole numbers from the same PCG64, whose stream
  for a seed numpy guarantees, and makes normals of them in `Decimal` by the
  polar method; `covariance.cholesky` correlates them. This departs from §9's
  "from `po`'s scenario sets" for Monte Carlo alone: one seed gives `po` and
  `risky` different draws of the same distribution. Pinned draws in the tests
  fail if a numpy release ever moves the stream.
- **Monte Carlo adds nothing to a linear book, and says so.** Every holding
  `risky` accepts is linear in its price, so the simulated figure has an exact
  answer: the parametric one from the same fit. Each measure carries it as
  `closed_form`, which makes the simulation's error a stated number. The
  method earns its place in phase 5, when options are revalued under each
  scenario (#24) and no closed form exists. There is still no C++: 10,000
  scenarios of 30 assets are drawn in 5 s, and a backtest draws once.
- **The bootstrap** resamples the window's periods in runs, by the rows `po`
  draws for the same seed and block length. Over one period it stays near the
  historical figure.
- **The five-loss tail is asked of the window, whatever the method** (§7). A
  curve through 99 returns, or 10,000 draws from it, adds no observations to
  them. A simulation's own tail holds five scenarios too. Fewer periods than
  assets are refused, as `po` refuses them.
- **A flag the method does not read is refused**, never ignored: ignored, it
  would label a figure with a setting that did not make it. So is one the
  method needs and was not given, each naming the flag. `--scenario-count`
  and `--seed` have no default, as in `po`.
- **Options** are refused under every method, before any fit
  (`PT-E-RISKY-UNSUPPORTED-INSTRUMENT`), until #24 revalues them.
- **Quantiles in `Decimal`** (`services/distributions.py`): Newton's method on
  the normal's and Student-t's tails, the latter a finite sum for whole
  degrees of freedom, held to scipy and to their own inverse at 1e-38. The
  chi-squared tail moved there from the backtest.
- **Schemas** `risky-var-1.1` and `risky-backtest-1.1` add `model` and
  `simulation`, and `risky var`'s add `fit`, `simulated_tail_size` and
  `closed_form`: all null for historical simulation, which stays the default.
  Its figures, labels and hashes did not move.

## Test obligations

- `po` and `risky` give the same covariance, byte for byte, on the same
  files (#21).
- `test_short_window_is_refused_not_estimated`,
  `test_non_psd_matrix_is_refused_not_repaired` (already `po`'s, run through
  `risky`), `test_periodicity_is_recorded_on_the_result` (#21).
- `test_var_result_carries_horizon_confidence_method_and_sample_size`,
  `test_short_sample_var_is_refused`, `test_cvar_is_at_least_var` as a
  property test, `test_kupiec_and_christoffersen_against_known_series` (#22).
- An option in the book is refused, not linearised (#22's
  `test_parametric_var_refuses_or_revalues_with_material_optionality`, in
  its phase 1 form).
- Book volatility against a hand computation in exact fractions; the
  contributions sum to it.
- VaR and CVaR of the sample model against `po`'s `tail_risk` figures over
  the same scenarios.
- The output is labelled theoretical and ex ante in every format, and its
  disclaimer is null.
- With question 5 accepted: the covariance is the same bytes under
  `OPENBLAS_CORETYPE=Haswell` and `SkylakeX`.
- Every schema validated against real output; golden files in all four
  formats.

## Consequences

- `risky` stops being a stub in phase 1, and `CLAUDE.md`'s table, the README
  and `risky --help` change with it.
- The history gains a daily frequency, which `po` does not use.
- If question 5 is accepted, `estimate.py`'s covariance becomes `Decimal`
  arithmetic, slower than BLAS: for 200 assets over 500 days, some 20
  million `Decimal` products, a few seconds. That is measured before it is
  accepted, and the alternative is kept in mind.
- The epic and issues #19–#26 still name C++ and a shared factor model.
  They are amended to point here when phase 1 opens.

## Alternatives considered

- **Ex post, from the portfolio's own returns.** The portfolio's realized
  VaR is a figure about the past book, not today's, and `pert` already owns
  the realized series. It would measure what the owner held, not what they
  hold.
- **Monthly only, to match `po`.** Simpler, and one frequency fewer. But
  §7's minimums refuse monthly VaR on any history a `.bmk` is likely to
  hold, and a monthly backtest has no power.
- **A second covariance in `risky`, in `Decimal`, leaving `po`'s alone.**
  Two implementations would be what #21 forbids, and the day they disagree
  an optimizer solves against a different risk model from the one the risk
  report shows.
- **√t scaling to a ten-day horizon**, as many risk systems do. Offered by
  nobody here who would have to defend the assumption; refused (§4).
