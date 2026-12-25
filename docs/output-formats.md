# Output formats

Every command speaks four formats and is usable by a human at a terminal *and*
by an agent parsing stdout.

**Structured results go to stdout; logs, warnings, and progress go to stderr.**
That is what makes `pt holdings --format json | jq` work while `-v` is on.

A result's warnings are part of it where the format can carry them: the JSON
envelope's `warnings` field, and a **Warnings** section in Markdown. Table and
CSV cannot, so each warning is written to stderr as a `warning: ...` line,
`DRY RUN: nothing was written to the portfolio.` included. `--quiet` suppresses
those lines.

---

## The JSON envelope

```json
{
  "schema_version": "1.0",
  "portable_version": "0.1.0",
  "command": "holdings",
  "generated_at": "2026-08-27T12:00:00Z",
  "as_of": "2025-06-30",
  "portfolio": "Sample Portfolio",
  "data": { "columns": [...], "rows": [...], "total_market_value": "103372.30", "is_complete": true },
  "warnings": [],
  "disclaimer": null
}
```

Published as JSON Schema under [`schemas/`](../schemas/) and validated in CI
against **real command output**, not hand-written examples.

### Pin against `schema_version`

Not against `portable_version`. A patch release that changes nothing in the
output must not look like a breaking change to a consumer.

### `Decimal` is always a string

`"19050.00"`, never `19050.00`.

A JSON number cannot round-trip a decimal, and a consumer that parses one as a
float has silently lost the guarantee the entire codebase is built on. The
schema says `"type": "string"` for exactly this reason, so a generated client
gets it right without being told.

**Full stored precision, never rounded.** `"100.000000"` stays six places
because the trailing zeros carry the significance the source asserted.

### Null is explicit, and is never zero

| Format | A missing value |
|---|---|
| `json` | `null` |
| `csv` | empty cell |
| `table` / `markdown` | `—` |

A blank and a zero must never look the same. An unpriced holding reports
`"market_value": null` — not `"0.00"`, which would say the position is worthless.
Nor may an empty list look like a missing one: in `table` and `markdown` an empty
list or object reads `(none)`, never `—`. A wash-sale check that found nothing
and a figure nobody supplied are different facts.

### `disclaimer` is a field, not a footer

Always **present**, and `null` when the command emits no return. Absent and null
must not look the same to a consumer: one means "this command has no
disclaimer", the other means it went missing.

Carrying it as a named key rather than a rendered string means a consumer who
drops it has to delete `payload["disclaimer"]`, which shows up in their code. A
footnote at the end of a formatted block can be lost by accident.

`pt holdings` (`holdings-2.0`) values as a snapshot does, so its
`total_market_value` is what `pt mark` gives for the same accounts, accrued
income included. A total of the part that could be priced is not the
portfolio's, so when any line cannot be valued:
- the total and every weight are null, and `is_complete` is `false`;
- `valued_market_value` gives what could be valued, under its own name;
- `unvalued` names each missing line and its error code.

The schema enforces all three.

`bmk levels` (`bmk-levels-1.0`, ADR 0050) is refused unless the index's
build is current, and carries the hash of the inputs it was built from. Its
`return_types` labels `total_return_level` `total_return` and `price_level`
`price_only`, and `is_theoretical` is fixed `true`, so a consumer cannot take
the price level for a benchmark or the index for a track record unawares.
`bmk holdings` (`bmk-holdings-1.0`) gives each security's units, close,
points and weight on a built day.

`pt allocation drift` (`allocation-drift-1.0`, ADR 0048) values as
`pt holdings` does, so its `total_market_value` is the snapshot market value
too. It never states a weight over a part of the portfolio, so a holding it
cannot value refuses the command rather than nulling the weights. Two flags
say how far to trust what it does state:
- `is_complete` is `false` while anything is unclassified, or a class held
  has no target. Each is named, in `unclassified` and `no_target`, and the
  schema holds a complete report to both being empty.
- `is_estimated` is `true` exactly when `--estimate` carried a price, and
  `estimate` then lists each one with its date and age; otherwise it is
  `null`.

A `no_target` row has a null target, band and difference, never a zero.

`pt tax` requires a non-empty disclaimer **in the schema**, and a
`wash_sales.not_detected` list with at least one entry (`tax-2.0`, ADR 0037).
Removing the statement of what wash-sale detection does not cover therefore
breaks CI rather than a filing.

`pt lot candidates` requires both too (`lot-candidates-1.0`, ADR 0047).
Each row is one lot sold alone, so the rows are alternatives, and
`is_additive` is fixed `false` for a consumer that would sum them.
`data.rows` is the table. `data.candidates` holds each row's full detail in
the same order:
- the price with its date, source, age and status;
- the wash check, with each replacement and whether it defers the loss,
  loses it for good, or is left for manual handling;
- the estimate and its rates;
- `unstated`, the reason for every null.

The schema enforces that a null gain has a null tax and a stated reason, and
that a long-term lot has no days to long-term.

`pert twr` requires a non-empty disclaimer in its schema too (`twr-3.0`,
ADR 0040). Each of its four returns names its method, basis and period. Its
`is_annualized` is fixed `false`, and `is_supplemental` is `true` for
`net_of_all_costs` and for no other basis. A consumer cannot take a
supplemental figure for a GIPS basis without the schema noticing.

Every return also carries `is_estimated`, and `data.estimate` says what was
estimated (ADR 0044). Both are required from `twr-2.0` on, so a consumer
reads them before it reads a value.

From `twr-3.0` every return has its benchmark beside it, or the reason it
has none (ADR 0050, phase 3, `PORT-GIPS-G02`):

- **`data.benchmark`** holds the benchmark's `return` over exactly the
  return's days, with method `index` and basis `total_return`. Its `label`
  names each benchmark in turn. `segments` gives each benchmark in effect,
  its days and the levels read, with `Cash (0%)` where none was assigned.
  `disclosures` is what the report must say about it (`G04`, `G05`).
- **No return, a reason.** `return` is null exactly when `refusal` says why:
  `PT-E-BENCHMARK-LEVEL-MISSING` when a boundary has no level,
  `PT-E-BENCHMARK-PORTFOLIO-ONLY` for an account's return. The schema
  enforces the pairing.
- **`data.active_returns`** gives, at each basis, the portfolio's return less
  the benchmark's: arithmetic, method `active`, with the portfolio return's
  basis, period and flags. It is null when the benchmark has no return.

- **Only under `--estimate MAX_SHARE`.** Without the flag `is_estimated` is
  always `false` and `estimate` always `null`. With it, they stay so unless
  a day the period needs could not be priced. Then the day is valued at
  carried prices, and `estimate` is an object.
- **What the object holds.** The `limit` given; the `peak` share and its
  day; the counts of carried `holdings` and the `oldest_age_days`; and
  `days`. Each day has the level's `value`, the carried `share` of it, and
  every holding carried. A holding gives its account, symbol, quantity, the
  `price` carried and the `last_known_price` it came from, its
  `price_date` and `age_days`, and its `source`, which is `price`, `fill`
  or `reinvestment`, with that row's id. It also gives `lowered_by`, the
  distributions per unit taken off since, and its `value` and `share`.
- **The schema ties the marks together.** When `estimate` is an object,
  every return must say `is_estimated: true`, and when it is `null`, none
  may. A consumer that drops one mark fails validation. Each `--daily`
  sub-period carries `is_estimated` too.
- **In `table` and `markdown`** an estimated return reads
  `… (TWR, net-of-fees, ESTIMATED)`. The title begins `ESTIMATED`. A
  footnote, repeated as a warning on stderr, states the days, holdings,
  peak share, limit and the oldest price's age.

A track record ends where nothing is held, and `pert twr` never links one
record to the next (ADR 0045 §4, `PORT-GIPS-H06`). Two refusals follow:

- **`PT-E-RETURN-BREAK`**: the period spans one record's end and the next
  one's beginning. Its context names both dates.
- **`PT-E-RETURN-NOTHING-HELD`**: nothing was held at all in the period.

A period that starts or ends in days with nothing held is moved to the
record. `period.start` and `period.end` are what was measured, beside
`requested_start` and `requested_end`. `nothing_held_before` and
`nothing_held_after` name the days set aside. `twr-2.0` dropped `1.0`'s
`subperiods.idle_days`, since a measured period no longer holds such a day.

`pert periods` (`periods-2.0`, ADR 0045) carries every period as a row.

- **The rows.** `data.summary` holds month, quarter and year to date, 1, 3,
  5 and 10 years, and since inception. `data.fiscal_years` holds every
  fiscal year, oldest first. `data.track_records` lists the records they
  are clipped to.
- **Returns or a refusal, never both.** A row has either `returns` or a
  `refusal`, never both and never neither, and the schema enforces it. A
  refusal is the same object an error envelope carries.
- **A row says when it was clipped.** It names the period requested and
  the period measured. `partial` says why the two differ: `inception`,
  `restart` or `termination` (`PORT-GIPS-H02`).
- **Annualized or the reason it isn't.** Each basis has `cumulative`, and
  either `annualized` or `not_annualized`, the reason it has none: under a
  year, `PORT-GIPS-B07`, or a total loss.
- **Its own disclosures, and its own estimate.** Every row has its own
  `disclosures`, `twr-3.0`'s object for its own window. Under `--estimate`
  each row is estimated or not on its own (ADR 0044 §3). A row that could
  be measured is measured, with `estimate: null`. A row that needed a
  carried price has `twr-3.0`'s estimate object, and every figure in it is
  marked, which the schema enforces. A refused row has neither.
- **Its own benchmark** (`periods-2.0`, ADR 0050). A measured row has
  `benchmark`, `pert twr`'s object over its dates, with `annualized` or
  `not_annualized` beside it. Each basis has `active_cumulative` and
  `active_annualized`. The annualized active return is the difference of
  the two annualized rates, for a row of a year or more only
  (`PORT-GIPS-B07`). `data.benchmark_disclosures` is the table's.

In `table` and `markdown` the rows are shown at one basis, `--basis`,
net-of-fees by default. Each row's detail stays in JSON, and footnotes give
what a reader needs: why each null or partial row is so, any break, and any
holding valued at zero.

`pert mwr` (`mwr-1.0`, ADR 0046) carries the money-weighted return, with the
time-weighted return over the same days beside it.

- **Never alone.** `data.twr` is required. A period the time-weighted return
  refuses is refused, with the same error (`PORT-GIPS-C01`).
- **Annualized from a year, by anniversary.** `period.is_annualized` fixes
  every money-weighted value's `is_annualized`. Under a year the figure is
  cumulative and `twr.annualized` holds only nulls (`PORT-GIPS-B07`, `C03`).
  The schema enforces both.
- **Since inception, or a period.** `period.is_since_inception` is true when
  the period starts where a track record does. Anything else is a period MWR,
  and says so.
- **The solve and the proof.** Each basis records its `solve`: the steps,
  the bracket and the residual. It also records `only_rate`: compounded at
  the rate, the lowest balance before the end and its day. A rate that
  cannot be shown to be the only one is refused with `PT-E-MWR-NOT-UNIQUE`,
  and a period with no rate in the bracket with `PT-E-MWR-NO-CONVERGENCE`
  (`PORT-GIPS-C04`).
- **Estimates.** `is_estimated` marks the money-weighted return when its
  beginning or ending value was carried, and nothing else does. The
  time-weighted return is marked on its own, and `twr.estimate` is
  `twr-2.0`'s estimate object.

`pert risk` (`risk-1.2`, ADR 0051, 0054 and 0065) carries the three-year
standard deviation, the Sharpe, Sortino and Calmar ratios and maximum
drawdown, for the portfolio and its benchmark, and the portfolio against the
benchmark.

- **The rows.** Each fiscal year end the months reach, then the latest month
  end, each over the 36 calendar months to it. `months_counted` is the run
  of whole, measured months ending there.
- **A value or its reason, never both and never neither,** for each figure
  of each side: `deviation` and `deviation_refusal`, `sharpe` and
  `sharpe_refusal`, `drawdown` and `drawdown_refusal`. The schema enforces
  the pairing, and that a row with 36 months has the portfolio's deviation.
  A row without 36 has `PT-E-RISK-TOO-FEW-MONTHS`, and its `disclosure` where
  `PORT-GIPS-F02` asks for one.
- **How each is computed** travels with it: `deviation` (sample, monthly, 36,
  `sqrt(12)`), `sharpe` (excess over the risk-free rate, the deviation of the
  excess returns), `basis` (gross-of-fees by default, `F04`) and
  `drawdown_periodicity`.
- **The rate.** `risk_free` lists each rate a ratio was computed over, and
  `risk_free_disclosures` names each in full (`F05`). With none assigned,
  every ratio is null with `PT-E-RISK-NO-RISK-FREE`.
- **The months.** `months` holds every calendar month's return at the basis,
  the benchmark's, whether it counted, and why not.
- **Relative to the benchmark** (new in 1.1): each row's `relative` holds:
  - `tracking_error`, `information_ratio`, `up_capture` and
    `down_capture`, each with its `*_refusal`, paired as the other figures
    are;
  - `active_annualized`;
  - `up_months`, `down_months` and `flat_months`.

  Every figure is refused with `PT-E-RISK-BENCHMARK-DEFAULT` while any of
  the 36 months has a day at Cash (0%). The report-level `relative` object
  states each definition.
- **Risk-adjusted figures** (new in 1.2, ADR 0065).
  - Each side gains:
    - `downside_deviation` and `sortino`, measured below the risk-free
      return month by month;
    - `annualized_return`, the row's 36 months annualized;
    - `calmar`, that return over the size of the row's drawdown.
  - Each row's `relative` gains:
    - `beta` and `jensens_alpha`, regressed on excess returns, alpha the
      intercept x 12;
    - `treynor`, refused at a beta of zero or below;
    - `m_squared`, with `benchmark_m_squared`, the benchmark's own.
  - Each figure is paired with its `*_refusal`, as the others are;
    `annualized_return` and `benchmark_m_squared` have no refusal of their
    own.
  - Without a risk-free rate, every figure that reads one is null with
    `PT-E-RISK-NO-RISK-FREE`. Calmar needs no rate and is still given.
  - The CAPM four need a benchmark beside every month, as the relative
    figures do, and an account's are refused with
    `PT-E-BENCHMARK-PORTFOLIO-ONLY`.
  - The report-level `risk_adjusted` object states each definition. Alpha
    and M² are arithmetic annualized figures, not compounded returns.

`pert after-tax` (`after-tax-1.2`, ADR 0053) is the pre-liquidation
after-tax return over every period of `pert periods`, set beside the
net-of-fees return it is taken from, with the mark-to-liquidation return in
addition.

- **Supplemental.** Every after-tax return has basis
  `after_tax_pre_liquidation` and `is_supplemental: true`, so it cannot be
  read as a GIPS basis (`PORT-GIPS-H08`).
- **A row has its figures or its refusal, never both and never neither,**
  and the schema enforces it. A row the before-tax return refuses carries
  that refusal. A row whose taxes cannot be stated carries the after-tax
  refusal: `PT-E-TAX-NO-RATE-SCHEDULE`,
  `PT-E-AFTER-TAX-DIVIDEND-UNDECLARED` or
  `PT-E-AFTER-TAX-INTEREST-UNDECLARED`.
- **`realized_taxes` and `taxes_by_kind`** are each row's taxes at full
  precision. Interest accrues unrounded.
- **`years`** holds each fiscal year's unrealized gains and their share of
  value, the rate on ordinary income and the harvesting benefit. Each is
  null when it does not apply, never 0.
- **Each year's `deviation`** (new in 1.1) holds the three-year standard
  deviation after tax, before tax and of the benchmark, with `months` and
  `is_estimated`. These are USIPC A.4.h's figures, over `pert risk`'s 36
  months. Each is a value or its refusal, never both and never neither. The
  top-level `deviation` states the method, and `benchmark_disclosures`
  explains the benchmark.
- **Each row's `mark_to_liquidation`** (new in 1.2) holds the
  mark-to-liquidation return, cumulative and annualized, with basis
  `after_tax_mark_to_liquidation` and `is_supplemental: true`. It is null
  beside `mark_to_liquidation_refusal`, never both and never neither. A
  refusal is the row's own, or `PT-E-AFTER-TAX-NOT-LIQUIDATED` (an
  instrument with no market price, a lot with no basis, securities moved in
  kind, an estimated return), a price code, or `PT-E-TAX-NO-RATE-SCHEDULE`.
  The top-level `mark_to_liquidation` states the method. `pert summary`
  carries `after-tax-1.0` rows, without it.
- **What it rests on travels with it:**
  - `rates` gives each taxable account's schedules and relief method;
  - `sheltered_accounts` lists the accounts that owe nothing here;
  - `tax_disclaimer` and `wash_sales_not_detected` are required and
    non-empty, as on every tax report.

`pert summary` (`summary-1.3`, ADR 0052) is one page for the portfolio.

- **Each section is its command's object.** `returns` holds `periods-2.0`
  rows, `risk` is `risk-1.2`'s data (from summary 1.3), `allocation`'s classes are
  `allocation-drift-1.0` rows, and `money_weighted` holds `mwr-1.0`'s two
  values over the same days.
- **A section or its refusal.** `risk`, `allocation` and `money_weighted`
  are each null exactly when their `*_refusal` says why. The schema
  enforces the pairing. Only the returns section refuses the whole page.
- **`valuation`** holds the level-5 share at the latest fiscal year end and
  at `--as-of`: zero is `"0"`, and null only beside its refusal
  (`PORT-GIPS-H05`).
- **`supplemental`** holds only returns marked supplemental
  (`PORT-GIPS-H08`).
- **`after_tax`** (new in 1.1) holds `pert after-tax`'s rows for since
  inception and the latest fiscal year:
  - each entry's `row` is an `after-tax-1.0` row;
  - `shown` is the one return the page prints;
  - the tax disclaimer and the wash-sale list are carried beside them;
  - it is null exactly when `after_tax_refusal` says why.

  Nothing in 1.0 changed.
- **`notes`** is every note on the page, each once.
- **`csv` is refused:** the page is several tables. In `table` and
  `markdown` the sections are titled tables in order, with the notes and the
  disclaimer once.

`pert chart` (`chart-1.0`, ADR 0066) writes SVG files and reports them.

- **The charts are files, the report is stdout.** Each chart is written to
  `--out-dir` as `KIND.svg`; stdout carries the envelope, with the
  disclaimer, as every `pert` command's does.
- **Each entry of `charts` is drawn or refused.** Drawn: `file`, `sha256`
  and `bytes` of what was written, and `data`, the values plotted in full
  precision. Refused: `refusal`, and every other field null. The schema
  enforces the pairing. The command fails only when every chart asked for is
  refused.
- **`data` is the commands' own figures.** A trailing or fiscal-year group is
  a `pert periods` row, `is_annualized` only past a year; a monthly cell is a
  `pert risk` month; the growth `points` are those months linked over the
  current track record, ending at `cumulative`; `deepest` is `pert risk`'s
  since-inception drawdown at `risk_basis`; allocation rows are
  `allocation-drift-1.0`'s. `cash_default` marks Cash (0%).
- **An SVG's bytes are fixed by its inputs**, and each carries its title and,
  in `<desc>`, the §9.3 disclaimer.

`po optimize` (`po-optimize-1.5`, ADR 0061) is a target allocation beside
the book it started from: `rows` give each asset's current weight, target
and change.

- **Theoretical.** `theoretical.is_supplemental` is fixed `true` and
  `theoretical.statement` says what the target is. `disclaimer` is null: this
  is not a performance report. An expected return is an ex ante estimate,
  never an earned one, and `portable` refuses to link it to a track record
  (`PORT-GIPS-J04`).
- **What produced it travels with it:**
  - `objective`, `covariance` and `expected_returns`, each with its method,
    parameters, months and input hash; `covariance.is_default` says whether
    the method was the default, Ledoit-Wolf, or named;
  - `constraints`, each with its rows, their bounds and values at the target,
    and which are `active`; `turnover` and `bands`;
  - `diagnostics`: the solver, its version, status and iterations, the worst
    constraint violation against the tolerance, the primal and dual
    residuals and the duality gap (to two significant figures), and the
    covariance's rank and condition number. `degenerate` is `true`, and a
    warning says so, when more than one allocation may reach the optimum;
  - `hashes` of the book, the history, the expected returns, the constraints
    and the parameters.
- **Weights are to 1e-10**, the solver's rounding boundary. A weight at a
  bound may sit a few units of 1e-10 past it, within the stated tolerance,
  so a long-only target can show `-0.0000000001`.
- **`write_back`** (new in 1.1) is null unless `--write-to` wrote the target
  into a custom `.bmk`. It then gives the file, the index's name, the
  `effective_date` the membership holds from and the `previous_membership`,
  the `reason`, the `reconstitution_id`, and the `precision` the weights
  were stated to by `largest_remainder`. `members` holds each member's
  written `weight` beside its `solver_weight` and the `move` between them.
  `dropped` lists the assets the solver held that rounded to nothing, and
  `largest_move` the largest move. `note` is what the row records, and
  `build_required` is fixed `true`: `bmk build` carries the index forward.
  Each row then carries `written`. Under `--dry-run`, `dry_run` is `true` and
  the file is unchanged.
- **Risk methods** (new in 1.2, issue #90). `objective.name` may be
  `risk_parity`, `hrp` or `maximum_diversification`. `objective.parameters`
  then records the risk budgets (`equal` or `stated`, each `budget.ASSET`,
  and whether they were the default), HRP's `linkage` and whether it was the
  default, and each `cash_held.ASSET` weight. `objective.findings` records
  HRP's `leaf_order` or maximum diversification's `dinkelbach_steps`, and is
  `{}` for the others; `objective.risk_budgets_source` names a stated
  budgets file and its SHA-256, else null. `risk`, null for minimum variance
  and mean-variance, gives each asset's `share` of the target's variance,
  computed in `Decimal` and summing to 1, and for maximum diversification the
  `diversification_ratio` of the book and the target. Each row then carries
  `risk_share`. HRP solves no program, so every solver field of
  `diagnostics` is null for it; `conditioning` is always given.
- **CVaR** (new in 1.3, issue #90).
  - `objective.name` may be `minimum_cvar`. Its `objective.parameters`
    give the `confidence` and the `horizon`, which is always `monthly`.
  - `tail_risk` is null unless `--scenarios` was named. When it is given,
    it holds:
    - `scenarios`: the scenario set's method, parameters, months, input
      hash, `count`, and `tail_size`, which is `(1 - confidence) x count`
      in `Decimal`;
    - the `confidence`, and `confidence_default`, true when 0.95 was used
      because none was stated;
    - `horizon`, fixed `monthly`, and `annualized`, fixed `false`;
    - the `current` and `target` `cvar` and `var`.
  - Each `cvar` and `var` is a monthly loss, positive when it is a loss,
    computed in `Decimal` from the weights over the scenarios.
  - A constraint of kind `cvar` caps the target's CVaR at the same
    confidence.
  - `hashes.scenarios` is the scenario set's input hash, null without one.
- **Black-Litterman** (new in 1.4, issue #90). `black_litterman` is null
  unless `--expected black_litterman` was named. Every return in it is
  annualized and in excess of the riskless rate (`basis`). It holds:
  - `risk_aversion`, delta, and `tau`, with `tau_default` true when it
    was one over the months the covariance read;
  - `prior`: `kind` (`book` or `index`), its `source`, and for a `.bmk` its
    `index`, `file` and `sha256`, null for the book. `weights` gives one
    per asset of the book as extended, 0 where the prior holds none;
  - `equilibrium`, pi = delta Sigma w, one `value` per asset;
  - `views_file`, its name and SHA-256, and `views`, each as written:
    `kind`, `weights`, `return`, `confidence` (null when none was stated),
    `source` and `date`. Each view also gives its `omega` and
    `omega_method` (`he_litterman` or `idzorek`), and its portfolio's
    `prior_value` and `posterior_value`;
  - `posterior`, the posterior expected returns, which `expected_returns`
    also gives;
  - `posterior_covariance`, with its provenance, `assets` and `matrix`.
    This is the risk model the solve and every figure were computed on.
    `covariance` remains the estimate it came from.

  Each row then carries `equilibrium` and `posterior`. `hashes.views` is the
  views file's SHA-256 and `hashes.prior` a prior `.bmk`'s, each null
  otherwise. A view's `posterior_value` need not lie between its
  `prior_value` and its `return`: other views on correlated assets move it
  too.
- **Log utility, robust and resampled mean-variance** (new in 1.5, issue
  #90). `objective.name` may be `log_utility`, `robust_mean_variance` or
  `resampled_mean_variance`.
  - `log_utility` is null unless the objective is log utility. It gives:
    - `measure`, the mean of ln(1 + R_t w) over the scenarios, with
      `horizon` fixed `monthly` and `annualized` fixed `false`;
    - the scenario count;
    - the `current` and `target` growth in `Decimal`. `current` is null
      when a scenario loses the whole book or more, and a warning says so.

    `tail_risk` gives the scenarios.
  - `robust` is null unless the objective is robust mean-variance. It
    gives:
    - the `confidence`;
    - `kappa`, the root of the chi-square quantile, and `dof`, the assets
      whose expected return is uncertain;
    - `omega_source` (`historical` or `black_litterman`), with
      `omega_method` describing it, and `observations`, the months behind
      a historical Omega (null otherwise);
    - `omega` itself, annualized;
    - `worst_case_expected_return` for the `current` book and the `target`,
      in `Decimal`.

    `objective.parameters` repeats the confidence, kappa and dof.
  - `resampling` is null unless the objective is resampled mean-variance.
    It gives:
    - the `count` and `seed`, the `generator` (PCG64), the `observations`
      in each draw, and the `distribution`;
    - the `covariance` method, its `ewma_lambda`, and `expected`, fixed
      `sample mean`: the estimators applied to each draw;
    - each asset's `spread`, its weight's standard deviation across the
      draws;
    - the solver, its version and modeller, the `fewest` and `most`
      iterations, and the worst violation over the draws and at the
      average.

    Each row then carries `spread`. Many solves stand behind the target,
    so every solver field of `diagnostics` is null and `conditioning` is
    given.

`po frontier` (`po-frontier-1.3`, ADR 0061) is the constrained efficient
frontier for the book's assets, with the book beside it.

- **`rows`** hold one point each: `point`, `expected_return`, `volatility`
  and a `weight:ASSET` per asset. **`points`** repeat them with each point's
  `floor`, the expected return it was held at or above, and its active
  constraints, turnover from the book, bands and solver diagnostics.
- **`frontier`** gives the spacing, `even_in_expected_return`, the two ends,
  the maximum-return solve's diagnostics, and `single_point`. That is true
  when the constraints leave one expected return; a warning then says so.
- **`current`** places the book by its own expected return and volatility.
- **Theoretical**, as `po optimize` is: `theoretical.is_supplemental` is
  fixed `true`, each point's `expected_return_source` says it is ex ante,
  and `disclaimer` is null. The covariance, expected returns, constraints
  (once, without rows), conditioning and hashes have `po optimize`'s shapes.
- **CVaR** (new in 1.1, issue #90).
  - `risk` is `variance` or `cvar`: what each point has least of.
  - With `cvar`, each point is the least monthly CVaR for at least its
    floor, and the lowest point is the constrained minimum-CVaR portfolio.
  - `tail_risk` has `po optimize`'s shape and gives the book's figures;
    its `target` is null.
  - Each point's `tail`, and each row's `cvar` and `var`, are that point's.
  - All of these are null or absent without `--scenarios`.
- **Black-Litterman** (new in 1.2, issue #90). `black_litterman` has
  `po optimize`'s shape, and is null without `--expected black_litterman`.
  With it, every point is solved and measured on the posterior's
  covariance. `hashes` adds `views` and `prior`.
- **Robust** (new in 1.3, issue #90). `risk` may be `robust`: each point
  then has the least variance for at least its floor in the worst-case
  expected return.
  - `frontier.spacing` is `even_in_worst_case_expected_return`, and its
    ends are `lowest_worst_case_expected_return` and
    `highest_worst_case_expected_return`. `lowest_expected_return` and
    `highest_expected_return` are null.
  - Each point's `worst_case_expected_return`, and each row's `worst_case`,
    are that point's.
  - `robust` has `po optimize`'s shape and gives the book's worst case; its
    `target` is null.
  - Each of these is null or absent without `--risk robust`.

`po propose` (`po-propose-1.2`, ADR 0061, issues #15, #16 and #36) is the trades that move
each account of a `.port` to a target, a custom `.bmk`'s membership on
`--as-of`.

- **`rows`** list every trade in the order the replay applied them, every
  sale and then every buy, which is the order they are entered in: the
  account, `side`, `symbol`, `quantity`, the `price` and `price_date` it is
  valued at, and `gross_amount` to the cent. A sale carries the
  `relief_method` its lots were chosen by and `lots`, the designation by
  lineage that `pt sell --lots` takes (`@key:qty;...`), or null at average
  cost.
- **`accounts`** give each account's `market_value`, what `--hold` keeps
  (`held`, `held_value`), what was `investable`, `cash_before`, and
  `cash_after` beside `estimated_cash_after`. `weights` give each asset's
  `target`, `estimated` and `replayed` weight, the `residual` whole shares
  leave against the target, and the `difference` the check measures.
  `realized` lists every lot sold, with its gain, holding period, any
  `wash_sale_disallowed` and the `estimated_tax`. `buys_capped_to_cash` is
  `true` where the buys were scaled down to the cash after the account's own
  sales.
- **Every figure is the replay's.** The trades were applied to the ledger
  through `pt`'s engines and rolled back. `check` states that cash agreed to
  the cent and gives the largest weight difference against `tolerance`. A
  proposal that fails the check has no output here: it is an error,
  `PT-E-PROPOSAL-DISAGREES` (exit 6), with every disagreement in its context.
- **`wash_sales`** are what the replay's pairing said, including washes the
  proposal makes between its own accounts. `disclaimer` is the tax
  disclaimer, also `tax_disclaimer`, beside `wash_sales_not_detected`.
  `commissions_modelled` is fixed `false`, and `is_proposal` fixed `true`:
  nothing is written, and the `.port` is byte-identical afterwards.
- **`distance_before` and `distance_after`** are each account's dollars off
  its target before and after the trades: half the sum of the absolute
  differences between each asset's value, and cash's, and its target.
  `replayed_tax` is the tax the replay recorded, and `estimated_tax` the tax
  the sale path estimates from the same lots.
- **`--tax-aware`** (issue #16) chooses the trades and lots by a solve that
  weighs `--tax-per-dollar-moved` (λ, required) against each lot's tax.
  `lot_choice` is then `solve` rather than `rule`, every sale's
  `relief_method` is `spec`, and `parameters.tax_aware` records λ,
  `long_term_window` and `cost_bps`. Each account adds `model_tax`, the
  solve's own figure, and `lots_sold`. `tax_model` gives the solve's status
  and diagnostics, the instruments whose losses were `harvested` and those
  `deferred` so that something substantially identical could be bought, and
  `excluded_lots` and `excluded_buys`, each with its `reason`:
  `near_long_term`, `washed_by_ledger` or `would_wash_ledger_loss`.
  `check.tax` states that replayed tax agreed with the estimate to the
  cent, and the model's within a cent per lot sold. Without `--tax-aware`
  these are null.
- **`limits`** (1.2, issue #36) is null unless `--min-trade`,
  `--min-position` or `--max-holdings` is given, each with `--tax-aware`. It
  records the three limits, null where not given; `holdings`, each traded
  account's instruments `before` and `after`, cash not counted; and
  `untouched_below_min_position`, each holding under `--min-position` that no
  trade touched, with its `value`. Every limit is checked again on the
  replay, and a breach is `PT-E-PROPOSAL-DISAGREES` (exit 6).

A worked example (`tests/integration/test_po_propose_tax.py`). An account
holds one lot, 100 shares bought at 80 six months ago and worth 100 now, and
the target is all of another stock. `distance_before` is 10000.00. The gain
is $2,000, short-term, at 37%. Pro rata sells the lot and buys the target:
`distance_after` 0.00, `replayed_tax` 740.00. With `--tax-aware
--tax-per-dollar-moved 0.05`, that sale would cost 7.4¢ of tax per dollar it
moves, against the 5¢ a dollar is worth, so nothing is traded and
`distance_after` stays 10000.00. Bought a year and a half ago, the same lot
is long-term, 3¢ a dollar at 15%, and is sold.

`po rebalance` (`po-rebalance-1.2`, ADR 0061, issue #36) is the trades that
move the whole portfolio to a portfolio-level target, by one tax-aware solve
across every account that trades, each keeping its own cash.

- **`target`** is `kind` `policy`, the allocation policy in force on
  `--as-of` (its `policy_id` and `effective_from`), or `index`, a custom
  `.bmk`'s membership, each member a class of its own.
- **`classes`** give each class's `target` and `band`, its `value_before`,
  `weight_before` and `status_before` (`inside`, `above` or `below`, as
  `pt allocation drift` judges it), and `inside_band_before`. Such a class is
  never reduced, and `most_bought` is how far its value could rise: to its
  target, never past it. It is never sold either, unless `--relocate` moves
  it between accounts, its weight held. `vehicles` are what it could be bought through, as
  `ACCOUNT:SYMBOL`. Then `estimated_weight`, and the replay's `value_after`,
  `weight_after` and `status_after`. A class may end outside its band where
  moving it would cost more tax than λ allows, and says so.
- **`portfolio`** gives `total_before` and `total_after`, both less what
  `--raise` leaves in cash (`raised`), and `distance_before` and
  `distance_after`: half the sum of each class's gap to its target, in dollars.
- **`accounts`** give each trading account's cash before and after, what it
  `raised`, its trades, its weights estimated and replayed, the lots sold, and
  the replayed, estimated and model tax. `counted` names the accounts counted
  toward the target and not traded, with why.
- **`location`** is null unless `--location-years` is given (1.1). It
  carries:
  - `years` and `relocate`;
  - `yields`: each instrument a taxable account may trade, with its trailing
    year. That is `source` (`ledger`, or the `.bmk`'s name), the `account` it
    was read from, `after` and `through`, the `price` it is over, the `yield`
    and its `by_kind` parts (`qualified_dividend`, `ordinary_dividend`,
    `long_term_distribution`, `short_term_distribution`,
    `instrument_interest`), and each of its `distributions` per share, with
    the row or `.bmk` dividend it came from;
  - `drags`: each taxable account's tax `per_year` on a dollar of each
    instrument, with the yield and rate of each part;
  - `holdings`: each taxable holding's value and drag in dollars a year,
    before and replayed after;
  - `drag_before`, `drag_after` and the solve's own `model_drag` over the
    horizon.

  Drag is an estimate, from last year's distributions, and the `statement`
  says so.
- **`limits`** (1.2) is `po propose`'s: `--min-trade`, `--min-position` and
  `--max-holdings`, each account's holdings before and after, and the small
  holdings no trade touched. Null where none is given.
- **`tax_model`** is `po propose --tax-aware`'s, its objective with
  `location_years x drag` added, and `excluded_lots` may carry `in_band`.
  `parameters` record:
  - λ, the long-term window and the cost;
  - the vehicles, `band` and `cash_weight`;
  - `no_sales` and `raises`;
  - the tolerance;
  - `location_years` and `relocate`.
- **The check** is `po propose`'s, by account, and each class's replayed
  weight against its estimate too. A disagreement is
  `PT-E-PROPOSAL-DISAGREES` (exit 6), with no output here. Nothing is
  written.

`risky vol` (`risky-vol-1.0`, ADR 0067) is the ex-ante volatility of a book:
a `.port`'s holdings at `--as-of` or a custom `.bmk`'s weights, over the
securities' monthly total returns.

- **`rows`** hold one asset each, `asset`, `weight`, `volatility`
  (annualized), `contribution` and `share`, and a last row, `book`, whose
  volatility is the book's. The contributions sum to it. **`assets`**
  repeat them with `riskless`.
- **`volatility`** gives the book's `annualized` and `monthly` figures and
  its `variance_annualized`. `frequency` is `monthly` and `annualized_by`
  `sqrt(12)`.
- **`correlation`** gives the assets with variance and their matrix. Cash
  has none: a correlation with a constant is undefined, not zero.
- **`covariance`** has `po optimize`'s shape, from the same estimator, and
  its `parameters` record `arithmetic: decimal`. **`sample`** gives the
  months read and the minimum, 24; fewer are refused with
  `PT-E-RISKY-SHORT-SAMPLE`. An option in a `.port`'s book is refused with
  `PT-E-RISKY-UNSUPPORTED-INSTRUMENT`.
- **Theoretical**, as `po`'s output is: `theoretical.is_supplemental` is
  fixed `true`, its statement is the table's first footnote, and
  `disclaimer` is null. It is not `pert risk`'s ex-post three-year standard
  deviation.
- **`hashes`** of the book, the history and the parameters.
- In `table` and `markdown` the correlations are a second table. `csv` is
  the asset table alone.

`risky var` (`risky-var-1.1`, ADR 0067 §5 and §9) is the VaR and CVaR of
the same book, revalued under each period of its securities' own total
returns: daily by default, over 500 sessions, or `--frequency monthly` with
a `--window` stated. `--method` is `historical` unless stated.

- **`rows`** and **`measures`** hold one confidence each (`--confidence`,
  0.95 unless stated, and it may be given more than once): its `tail_size`,
  `(1 - a) T`, its `var` and `cvar`, positive for a loss, and for a `.port`
  `var_amount` and `cvar_amount` in dollars, to the cent; null for a `.bmk`.
  Each carries its full `label`: "One-session 95% historical VaR, 500
  sessions to 2025-12-31".
- VaR is the `ceil(a T)`-th smallest loss and CVaR the mean of the worst
  `(1 - a) T`, the last by its fraction: the definitions `po` reports CVaR
  by, from the same code. **`horizon`** is one period, and
  **`scaled_by_time`** is fixed `false`.
- **`method`** says how they were read. `historical simulation` reads them
  from the window's losses; `parametric` from a distribution fitted to it,
  in closed form; `monte carlo simulation` from scenarios drawn from that
  same fit; `block bootstrap` from the window's periods redrawn in runs.
- **`model`** is the distribution asked for: `normal` or `student_t` with
  its `degrees_of_freedom`, neither with a default; its `mean`
  (`historical`, or `zero`) and `covariance` (`ledoit_wolf` unless stated),
  each with `is_default`. **`fit`** is what the window gave: the `mean` and
  `volatility` over one period, never annualized, and the window's own
  `sample_skewness` and `sample_excess_kurtosis`, with the degrees of
  freedom that kurtosis implies, reported and never used. Both are null for
  a method that fits nothing.
- **`simulation`** gives the `scenarios`, `seed`, `generator` and
  `block_length`: the same four, the same bytes. Null where nothing is drawn.
  Each measure's `simulated_tail_size` counts the scenarios in its tail,
  beside `tail_size`, which is the window's whatever the method.
- **`closed_form`**, on a Monte Carlo measure, is the exact `var` and
  `cvar` it estimates, the parametric figure from the same fit: the gap is
  the simulation's error. In `table`, `markdown` and `csv` they are two
  columns, there for that method alone.
- **`window`** gives the periods, whether they were the default, the first
  and last, the session the first daily return is measured from, and the
  source. **`worst`** and **`best`** are the book's largest and smallest
  loss in one period of it.
- **`riskless_rate`** is the annual rate cash earns, as stated with
  `--riskless-rate`; a book holding cash is refused without it. Cash earns
  a twelfth of it a month, or the days since the session before over 365 a
  session.
- **Refused, by every method:** a window whose tail holds fewer than 5
  losses, or a simulation's fewer than 5 scenarios, and an asset without a
  return in every period, with `PT-E-RISKY-SHORT-SAMPLE`; an option with
  `PT-E-RISKY-UNSUPPORTED-INSTRUMENT`; a flag the method needs and was not
  given, or does not read, with `PT-E-OPT-INPUT`. Theoretical, as
  `risky vol` is.

`risky backtest` (`risky-backtest-1.1`, ADR 0067 §6 and §9) tests that VaR
out of sample, by the same `--method` and its flags, given in `method`,
`model` and `simulation` as above. For each of the last `--periods` periods to `--as-of` (250 sessions
by default), VaR is estimated from the `--window` periods before it (500)
over the book held at the end of the period before it: a `.port`'s holdings
rolled back to that date and valued there, or a `.bmk`'s membership in
force. It is compared with that book's hypothetical loss over the period.

- **`rows`** and **`results`** hold one confidence each: the `periods`
  tested, the exceptions `expected`, `(1 - a) N`, and `observed`, and the
  four `transitions`. **`kupiec`**, **`independence`** (Christoffersen's)
  and **`conditional_coverage`** each give their `degrees_of_freedom`,
  likelihood-ratio `statistic`, `p_value` and whether it is `rejected` at
  the stated `significance` (0.05 unless stated). Not rejecting is not
  acceptance, and `risky` calls no model accepted.
- Christoffersen's test is null, with `undefined_because`, where no period
  follows an exception or none follows a period without one; so then is the
  conditional coverage. Kupiec's has closed forms with no exceptions and
  with every period one.
- **`exceptions`** list every period whose loss exceeded its VaR, with both.
  In `table` and `markdown` they are a second table; `csv` is the result
  table alone. p-values are shown to four places in a human format, and as
  `< 0.0001` below that, never as zero.
- **Refused:** fewer than 5 expected exceptions, or a window whose tail
  holds fewer than 5, with `PT-E-RISKY-SHORT-SAMPLE`; a `.port` not valued
  on a date a book is read, with the code of the valuation's refusal.
- **`hashes`** of every book held (its date and digest), the history and
  the parameters.

`spend budget` (`spend-budget-1.0`, ADR 0068) is the year's ARVA spending
budget from a `.port` and a plan file.

- **`rows`** give each class of the sleeve, the sleeve, the reserve, what is
  left to spend, the sleeve's withdrawal and its rate f_t, the ladder's cash
  flow when the plan holds a ladder, and the budget. `rate` is null on every
  row but the withdrawal's.
- **`plan`** gives the file's path and SHA-256, its start, its years T, its
  weights and `dollars_of`. **`year`** gives the plan year t, the years left
  with this one, and the dates it runs between.
- **`rate`** gives `d` as stated (`value`, `source`, `basis`, `form`, and
  `inflation` or `volatility` where one is needed), `d` as used (real,
  geometric, annual), and each conversion in `steps`.
- **`classes`** give each class the plan names, its part (`sleeve` or
  `ladder`) and what the book holds of it. **`sleeve`** gives its value, the
  reserve in the dollars of `--as-of`, what is spendable, the withdrawal, and
  the target `.bmk` with its hash, or null.
- **`ladder`** gives the value its classes hold (held to maturity, and never
  spent at f_t), the year's cash flow as the plan states it, and that cash
  flow in the dollars of `--as-of`. It is null for a plan with no ladder.
  **`price_level`** gives the level used and whether `--price-level` stated
  it.
- **Theoretical:** `theoretical.is_supplemental` is always `true`, its
  statements are the first footnotes, and `disclaimer` is null.
- **Refused:**
  - `PT-E-SPEND-NO-RATE`: no `d`, or no source for it;
  - `PT-E-SPEND-OUTSIDE-PLAN`: a date before the start or after year T;
  - `PT-E-SPEND-UNASSIGNED`: an unclassified holding, or a class held that
    the plan names for neither part;
  - `PT-E-SPEND-UNPRICED`: a holding that can't be valued;
  - `PT-E-SPEND-PRICE-LEVEL`: amounts in another month's dollars and no
    `--price-level`;
  - `PT-E-SPEND-INPUT-CHANGED`: a target whose hash has changed;
  - `PT-E-SPEND-PLAN`: a plan file `spend` cannot honour.

### Errors are JSON too

Under `--format json` a failure writes a well-formed envelope to **stdout** and
exits with its code:

```json
{ "error": { "code": "PT-E-GIPS-NO-FLOW-POLICY", "message": "...",
             "exit_code": 4, "remedy": "...", "context": {...} },
  "data": null, "warnings": [] }
```

A consumer parsing stdout gets structured JSON whether the command succeeded or
failed, rather than needing a special case for "the output is not JSON today".

**Branch on `code`, never on `message`.** Codes are stable; messages get
improved. `pt introspect` publishes the full list.

### Determinism

Same inputs, identical bytes. Keys are sorted; nothing depends on dict insertion
order, the locale, or unordered iteration.

**Every format is UTF-8, whatever the locale**, stdout and stderr both. Python
would otherwise encode a redirected or piped stdout in the locale's encoding.
Under a Latin-1 locale that crashes on a `→` and writes a `—` as a different
byte. `pt` sets both streams to UTF-8 before it writes anything, whatever
`PYTHONIOENCODING` says (`portable_core/cli/streams.py`). Line endings are LF,
except CSV rows, which end in CRLF as RFC 4180 specifies.

`generated_at` is the one wall-clock value, and it is **excluded from the content
hash** along with `portable_version` — neither is part of what the command
*computed*. That is what makes `PORT-GIPS-J01`'s error detection work: rebuild a
report, hash it, compare. Including the clock would mean the hash only ever told
you that time had passed.

---

## The other three

**`csv`** — RFC 4180, one logical table per invocation, header row, no
formatting, full precision. A spreadsheet is where somebody re-does the
arithmetic, and handing it a rounded number guarantees their total disagrees
with yours. A return is its value, and its column header names the method,
basis and whether it is annualized. Two marks stay in the cell itself,
because no header can carry them for one row: ` SUPPLEMENTAL`
(`PORT-GIPS-H08`) and ` ESTIMATED` (ADR 0044). A cell a spreadsheet cannot
read as a number is better than an estimate it takes for a measurement.

**`markdown`** — GitHub-flavored tables with numeric columns right-aligned, for
pasting into notes or an LLM context window.

**`table`** — the human default. Rich-rendered and colour-aware; degrades to
plain text automatically on a non-TTY or under `NO_COLOR`, so piping into a file
yields clean text without anybody remembering a flag.

**Nested data, in `table` and `markdown`.** A command's `data` often holds
structures: `pt tax` carries a list of per-rung provenance rows, the bonds it
held, and what its wash-sale check does not detect. An error's context can hold
a list of problems. All of these render through
`formatters/nested.py`, once, as indented key and value lines. In `markdown`
they render as a nested list. They never print as a Python `repr`:

```text
basis_provenance
  - basis_source  derived
    gain          15250.68
bonds
  held          T-4.25-2030
  not_computed
    - bond premium amortization (IRC §171)
unreportable      (none)
```

- Keys are sorted at every depth, as `json` sorts them. Lists keep their order.
- A list holds one item to a line. The exception is a list where every item is a
  single token, such as a date or a symbol. Those items run together, separated
  by commas, and wrap at a fixed 76 columns. The width is never read from the
  terminal, so the output stays deterministic. An item containing a space or a
  comma is never joined this way.
- A scalar is its canonical text (`6000.00`, never `Decimal('6000.00')`). A
  return goes through the return rules below, so a return nested in `data` is
  labelled and cannot be annualized under a year.
- `json` keeps the structure exactly. This rendering is for reading only.

---

## Number presentation

All of it lives in `formatters/numbers.py`, once, and not inline at call sites.

| | `table` / `markdown` | `json` / `csv` |
|---|---|---|
| Currency | `1,234,567.89` | `"1234567.89"` |
| Negative | `-1,234.50` — leading minus | `"-1234.50"` |
| Quantity | `100`, trimmed | `"100.000000"` |
| Sub-penny price | `0.0003123` | `"0.0003123"` |
| Small return | `3.0 bps` | `"0.0003"` |
| Null | `—` | `null` / empty |

Two choices worth explaining. Negatives take a **leading minus** rather than
parentheses: both are defensible and consistency is what matters, and the minus
survives being copied into a spreadsheet or a narrow terminal, where a lone `)`
at a line break becomes ambiguous. And a **sub-penny price does not floor to
`0.00`** — a back-adjusted series or a deep out-of-the-money option genuinely
trades there, and rendering it as zero says something false. This mirrors
`duk`'s behaviour, so the two tools show the same number.

---

## The two return rules

These live in the formatter **so that no call site can bypass them**.

**A return for a period shorter than one year is never annualized.**
`PORT-GIPS-B07` — unconditional, from Firms 2.A.12 and Asset Owners 22.A.9.
Attempting it raises `PT-E-GIPS-ANNUALIZE-SUB-YEAR`, in every format: JSON
and CSV check it as `table` and `markdown` do. A year is counted by
anniversary, not as 365 days (ADR 0045 §5). It binds the
since-inception money-weighted return too, which is the one place the natural
implementation returns an annualized rate by construction and must be
de-annualized or refused (`PORT-GIPS-C03`).

**Every rendered return carries its method, basis, and period.**
`PORT-GIPS-H04`. There is no shape in this API that carries a bare number: a
`ReturnValue` cannot be constructed without all three, and `render_return`
takes only a `ReturnValue`. A return without its basis is not interpretable, and
a reader given one will assume whichever basis flatters the manager.

```json
{ "value": "0.0842", "method": "twr", "basis": "net_of_fees",
  "period_start": "2024-01-01", "period_end": "2024-12-31",
  "period_days": 365, "is_annualized": false, "is_supplemental": false }
```

---

## Agent and MCP integration

The hooks are built; the server is backlog (P1).

```bash
pt introspect --format json
```

Emits the complete command tree — commands, arguments, types, defaults, help
text, the exit-code table, and every stable error code — **sufficient for a
generator to produce MCP tool definitions without parsing `--help`**. Anything
derived from help text is a scraper, and a scraper breaks silently the first
time the help is reworded.

Everything else an agent needs is already true:

- every command is **non-interactive-capable** — anything that could prompt has
  a flag that supplies the answer, and refuses rather than blocking on a
  non-TTY;
- `--dry-run` on every mutating command prints the exact effects, because it is
  the real write, rolled back, rather than a separate estimate (ADR 0026);
- exit codes are meaningful and documented;
- output is deterministic, so a diff of two runs shows the change and nothing
  else.

---

## Do not double-deduct fund expenses

Worth stating on this page because it is a presentation-layer temptation: ETF
and mutual fund NAVs are **already net** of the fund's expenses.
`PORT-GIPS-D05` requires those expenses to be reflected, and they are.
"Correcting" for an expense ratio on top of a NAV-based return double-counts it
— a silently wrong number of exactly the class this repository fears most.
