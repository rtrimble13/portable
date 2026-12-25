# Changelog

All notable changes to `portable` are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Two rules specific to this repository:

- **A schema change gets an entry here and a `schema_version` bump**, in the
  same commit as its migration (`CLAUDE.md`).
- **A change to a `PORT-GIPS-xxx` requirement gets an entry here either way**,
  and an ADR if it changes an implementation obligation
  (`docs/gips-standard.md` §13).
- **Every version that reaches main is a release** (ADR 0049). A pull request
  that changes what ships raises the version, and `make bump` turns
  `[Unreleased]` into the release's dated section. CI refuses a raised version
  without one, and the section becomes the text of the GitHub release.

## [Unreleased]

## [0.36.0] - 2026-12-25

### Added

- **`spend`, a new CLI, and `spend budget`: the year's ARVA spending budget**
  ([ADR 0068](docs/adr/0068-spend-the-arva-budget.md), #124, LP-1 of
  Operation Longevity Planning).
  - **What it computes.** The sleeve pays out the fraction
    `f_t = w_t / sum_{k=t..T} w_k / (1 + d)^(k - t)` of what it is worth, less
    a reserve, in plan year t of T. Add the ladder's cash flow for the year,
    and that is the budget.
  - **Inputs.** A TOML plan file kept beside the `.port`, its SHA-256
    printed on every output. The sleeve is the book's holdings in the
    classes the plan names for it, valued as `pt mark` values them.
  - **`d`.** Stated with its source, and never defaulted. A nominal or
    arithmetic `d` is converted, with each step printed.
  - **The ladder.** Its cash flows are stated in the plan, in the dollars of
    `plan.dollars_of`. Another month's dollars need `--price-level`, and are
    never assumed equal to today's.
  - **Accuracy.** Every figure is `Decimal`. The paper's Table D1 reproduces
    (7.46%, 13.26% and 22.75% for 100% stock at 6.9% over 30, 10 and 5
    years), and so does the closed-form annuity-due payment.
  - **What it refuses**, each with a stable `PT-E-SPEND-*` code:
    - a class held that the plan does not place, or an unclassified holding;
    - an unpriced holding;
    - a date outside the plan;
    - a target `.bmk` whose hash has changed.
  - **Labelling.** Pre-tax, real and theoretical. RMDs and account rules are
    outside it (#33), and it is not advice.
  - New output schema `spend-budget-1.0`.

## [0.35.0] - 2026-12-25

### Added

- **`risky var --method`: parametric, Monte Carlo and bootstrapped VaR and
  CVaR** ([ADR 0067](docs/adr/0067-risky-ex-ante-risk-of-the-book.md) §9,
  phase 2, completing #22). Historical simulation stays the default, and its
  figures did not move.
  - **`parametric`**: a stated `--distribution`, `normal` or `student_t` with
    its `--degrees-of-freedom`, in closed form from the covariance `po` and
    `risky vol` estimate, over one period (`--covariance`, Ledoit-Wolf unless
    stated) and the window's mean (`--mean zero` for none). The window's own
    skewness and excess kurtosis are reported beside it.
  - **`monte_carlo`**: `--scenario-count` scenarios drawn from that same fit
    with a stated `--seed`, in `Decimal`, so a seed gives the same bytes on
    every CPU. Each figure carries the exact one it estimates.
  - **`block_bootstrap`**: the window's periods redrawn in runs of
    `--block-length`, by `po`'s rows for the same seed.
  - **Refused:** a window whose tail holds fewer than 5 losses, by every
    method; an option; and a flag the method needs and was not given, or was
    given and does not read.
- **`risky backtest --method`**: any of them tested out of sample, by the
  same flags and the same code.
- **Output schemas** `risky-var-1.1` and `risky-backtest-1.1` add `model` and
  `simulation`, and `risky var`'s `fit`, `simulated_tail_size` and
  `closed_form`, all null for historical simulation.

## [0.34.0] - 2026-12-14

### Added

- **`risky var`: historical VaR and CVaR of a book**
  ([ADR 0067](docs/adr/0067-risky-ex-ante-risk-of-the-book.md) §5, #22).
  - **The book as it stands**, as `risky vol` reads it, revalued under each
    period of its securities' own total returns: daily by default, one
    return per session of the history `.bmk`'s calendar, over 500 sessions;
    or `--frequency monthly` with a `--window` stated.
  - **At each `--confidence`** (0.95 unless stated, and more than one may
    be): VaR and CVaR, positive for a loss, by the definitions `po`
    reports CVaR by, from the same code; for a `.port` also in dollars, to
    the cent. Every figure is labelled with its horizon, confidence,
    method, window and last period.
  - **One period's horizon.** Nothing is scaled by the square root of time.
  - **Cash** earns the stated `--riskless-rate`, required when the book
    holds cash; zero may be stated and is never assumed.
  - **Refused, not estimated:** a tail of fewer than 5 losses, and an asset
    without a return in every period (`PT-E-RISKY-SHORT-SAMPLE`); an
    option. Output schema `risky-var-1.0`.
- **`risky backtest`: that VaR tested out of sample** (ADR 0067 §6, #22).
  - Each of the last `--periods` periods (250 sessions by default) against
    the VaR of the book held at the end of the period before it, estimated
    from the `--window` periods before it (500): a `.port`'s holdings rolled
    back and valued that day, or a `.bmk`'s membership in force. The
    realized side is that book's hypothetical P&L.
  - **Kupiec's proportion of failures, Christoffersen's independence and
    the conditional coverage**, each with its likelihood ratio and p-value
    in `Decimal` and whether it falls below `--significance` (0.05 unless
    stated), and every exception's date, loss and VaR. Christoffersen's
    test is null, with the reason, where it is undefined. Not rejecting is
    never called acceptance.
  - **Refused:** fewer than 5 expected exceptions (`PT-E-RISKY-SHORT-SAMPLE`),
    and a `.port` that cannot be valued at a period end of the span. Output
    schema `risky-backtest-1.0`.
- **Daily total returns** from a `.bmk`, by the walk the monthly ones are
  sampled from, so a month's daily returns compound to its monthly return.
- **`ColumnKind.PROBABILITY`**: a p-value in `table` and `markdown`, to four
  places, and `< 0.0001` below that, never `0.0000`.

### Changed

- `po`'s CVaR and `risky`'s VaR read one tail definition
  (`tail_risk.of_losses`). Nothing `po` reports moved.
- ADR 0067 records phase 1, part 2 as built, completing phase 1.

## [0.33.0] - 2026-12-14

### Fixed

- **`po rebalance` and `po propose --tax-aware` could return trades worse
  than not trading, labelled optimal**
  ([ADR 0061](docs/adr/0061-po-from-first-principles.md), "the tax model's
  scale"). On a two-account household of 386,666.00, `po rebalance --to
  policy --tax-per-dollar-moved 0.05` sold an IRA's whole position in a class
  already under its target and took the book from 30,135.70 off target to
  110,614.70. The objective was divided by the book's value, which put a
  dollar off target (6.5e-8) under HiGHS's tolerances, and HiGHS's presolve
  returned a point far from its own bound with status optimal. The replay
  check passed, because it checks the replay against the solve, not the
  solve against the optimum. **This moves reported trades.**
  - The tax model's objective is solved in dollars. On that household the
    answer is now 7,390.30 off target. The tie-break of 1e-6 a dollar traded,
    which had sat under the tolerances on every book, now separates trades
    that cost the same: `--max-holdings` can buy less where buying more
    leaves the same distance.
  - Every integer solve is held to HiGHS's own dual bound, its objective
    evaluated on the returned point, within the gap HiGHS is given
    (`mip_rel_gap` 1e-4 and `mip_abs_gap` 1e-6, its defaults, now set and
    recorded among the options). A tax-aware solve is also held to the
    objective of not trading, worked in `Decimal` from its inputs, wherever
    not trading is allowed. Either failing is refused with the new code
    `PT-E-OPT-NOT-OPTIMAL`.
  - A HiGHS solve's iterations count only the methods it ran: "-4
    iterations" was four methods it never ran, each marked -1.

## [0.32.0] - 2026-12-13

### Fixed

- **`pert mwr` no longer reports a lowest balance a hair below zero**
  ([ADR 0046](docs/adr/0046-money-weighted-return.md) §3, as built;
  `PORT-GIPS-C04`). The test that a money-weighted rate is the only one
  compounds the flows forward at the rate and counts a balance within its
  rounding floor as zero. It did not refuse such a balance, but it reported
  it as computed: after a withdrawal of nearly everything, at a very high
  rate, a balance truly about 2e-9 came out as -7e-11, and
  `only_rate.lowest_balance` gave that negative figure. A balance within the
  floor is now reported as `0`. No rate, refusal or other figure changes;
  the only figure that moves is `lowest_balance`, and only where it was
  within rounding of zero; where several balances now count as zero, its
  date is the first of them. The property
  test found it, and pins the example.

## [0.31.0] - 2026-12-13

### Added

- **`risky vol`: the ex-ante volatility of a book**
  ([ADR 0067](docs/adr/0067-risky-ex-ante-risk-of-the-book.md), #21). The
  first `risky` command; milestone v0.4 starts here.
  - **The book as it stands:** a `.port`'s holdings at `--as-of`, or a custom
    `.bmk`'s weights, read as `po` reads them, over the securities' monthly
    total returns from a `.bmk` that holds them (`--history`).
  - **Reports** the book's volatility, annualized and over one month, each
    asset's volatility, its contribution to the book's (the contributions
    sum to it) and its share of the risk, and the correlations of the assets
    with variance. Cash is riskless: no variance and no correlation.
  - **The covariance `po` estimates**, from the same files and the same code,
    so the two CLIs measure the same book the same way; a test calls both.
  - **Refused, not estimated:** fewer than 24 months
    (`PT-E-RISKY-SHORT-SAMPLE`), and an option in a `.port`'s book
    (`PT-E-RISKY-UNSUPPORTED-INSTRUMENT`), whose risk a weight misstates
    until it is revalued under each scenario (#24).
  - **Theoretical**, labelled so in every format, never linked to a track
    record, and not `pert risk`'s ex-post three-year standard deviation.
    Output schema `risky-vol-1.0`.
  - `risky --help` imports no numerical library; the command imports it when
    it runs.

### Changed

- **The covariance is estimated in `Decimal`, for `po` and `risky` alike**
  (ADR 0067 §3). The sample, Ledoit-Wolf, OAS, EWMA and pairwise estimates
  are closed forms in `portable_core/optimize/covariance.py`, which imports
  no numerical library, so the same returns give the same bytes on every
  CPU. A covariance summed by OpenBLAS differed in its last digits between
  CPU kernels (ADR 0061). `po`'s outputs move in the sixteenth digit of
  unrounded fields; no reported weight moved. The shrinkage intensity is
  reported to full precision, and the covariance's parameters record
  `arithmetic: decimal` in place of numpy's version. Resampling's draws,
  floats from a generator, keep the numpy form, held to the `Decimal` one
  by a test.
- **ADR 0067 accepted**: `risky`'s scope and first phase, with the owner's
  answers. VaR, CVaR and their backtest follow in the next release.

## [0.30.1] - 2026-12-13

### Changed

- **The test suite forks each CLI call from a server that has already
  started Python.** Nothing that ships changes but the coverage settings in
  `pyproject.toml`, which now measure forked children (`patch` adds `fork`
  and `_exit`). Each call is still a process of its own, and every one of
  the integration tests' 2,504 calls gives the same exit code and bytes as a
  real subprocess. The suite takes 96 s instead of 334 s on four cores, and
  257 s instead of 536 s under coverage (`tests/forkserver.py`,
  `CONTRIBUTING.md`).

## [0.30.0] - 2026-12-13

### Added

- **`pert chart`: the report's figures drawn as SVG**
  ([ADR 0066](docs/adr/0066-charts-are-svg-drawn-here.md)). Requested for
  alpha-tango's `portfolio-analytics` skill, whose report embeds the charts.
  - **Six charts**: the growth of 100 beside the benchmark; the drawdown from
    the running peak, its deepest point marked; the trailing returns and the
    fiscal-year returns beside the benchmark, with each value tabled under
    the axis; the monthly returns by fiscal year with each year's return;
    and the allocation against its targets and bands.
  - **Written from the standard library**, by `portable_core/formatters/charts/`.
    Nothing is installed for them and nothing is imported until the command
    runs. Every coordinate is a `Decimal`, so the same inputs give the same
    bytes, and the six SVGs of the sample are golden files.
  - **The figures are the commands' own.** Each chart reads what `pert periods`,
    `pert risk` or `pt allocation drift` reports. The growth line is linked
    from `pert risk`'s months in `RETURN_CONTEXT` and ends at the
    since-inception return. Its deepest drawdown is `pert risk`'s figure.
  - **What binds a table binds a chart.** A refused period is drawn hatched,
    never as zero. Only a period longer than a year is annualized
    (PORT-GIPS-B07), and a partial one is marked (H02). Cash (0%) is marked
    and drawn dotted. Two track records are never linked (H06), and an
    account is drawn without a benchmark.
  - **`--format json` is `chart-1.0`**: each chart's file, SHA-256, size and
    plotted values in full precision, or its refusal. A chart that cannot be
    drawn writes no file, and the command fails only when every chart asked
    for is refused.

## [0.29.1] - 2026-12-13

### Changed

- **A `pert` command checks each stored snapshot once.** Before a return
  uses a snapshot it re-derives it from the ledger, holding its recorded
  prices fixed (ADR 0024), and every walk over the days did so again:
  `pert summary` walks them four times, and `pert after-tax` twice. The
  answer is now kept for as long as the file is unchanged, keyed by a token
  any write moves, on this connection or another, and a read that rewinds
  derived state in a scratch savepoint does not. Every figure, refusal and
  problem is what it was; `pert summary` on the sample portfolio takes 2.1 s
  instead of 7.5 s.
- **Every CLI builds its command tree once per run.** The entry point built
  it to read the global flags against it, and Typer then built it again to
  run it. A short `pt` command takes about 0.30 s instead of 0.36 s.

With both, the test suite takes 334 s instead of 401 s without coverage, and
536 s instead of 627 s with it, on four cores.

## [0.29.0] - 2026-12-12

### Added

- **Risk-adjusted figures in `pert risk` and `pert summary`**
  ([ADR 0065](docs/adr/0065-risk-adjusted-figures.md)). alpha-tango's
  `portfolio-analytics` skill requested them. Each is computed in `Decimal`
  over the row's 36 months, and the portfolio and the benchmark go through
  the same function (PORT-GIPS-F03).
  - **The Sortino ratio and downside deviation.** The minimum acceptable
    return is the assigned risk-free rate, month by month. The deviation is
    over every month, and the numerator is the Sharpe ratio's. Computed for
    the portfolio, the benchmark and an account.
  - **The Calmar ratio**: the row's return annualized, over the size of the
    row's own maximum drawdown, at `--drawdown`'s periodicity. Computed for
    the portfolio, the benchmark and an account.
  - **Beta and Jensen's alpha**, regressed on excess returns over the
    risk-free rate. Alpha is the intercept times 12, arithmetic.
  - **The Treynor ratio**, refused at a beta of zero or below.
  - **M²**, levered by the benchmark's excess-return deviation, so it
    agrees with `pert`'s Sharpe ratio. The benchmark's own M² is reported
    beside it.
  - **Refusals.** Beta, alpha, Treynor and M² need a benchmark beside
    every month, as tracking error does, and are the portfolio's only.
    Every figure that reads a rate is refused without one; nothing is
    computed over 0%.
  - **Output schemas** `risk-1.2` and `summary-1.3` add the figures, each
    with its refusal, and a `risk_adjusted` object stating every
    definition. Nothing in `risk-1.1` changed.

## [0.28.0] - 2026-12-12

### Added

- **Log utility, robust and resampled mean-variance in `po optimize`, and a
  robust `po frontier`** (issue #90, part 3b,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)). This completes
  #90.
  - **`--objective log_utility`** (Kelly) maximizes the mean log growth over
    monthly `--scenarios`, which are required. It takes no expected returns
    and no risk aversion. The book's and target's growth are reported in
    `Decimal`, monthly and never annualized. The book's growth is null, with
    a warning, when a scenario loses the whole book. It matches the coin's
    closed form within 1e-8.
  - **`--objective robust_mean_variance`** maximizes the worst expected
    return in an ellipsoid around the estimate, less the variance term.
    - **`--robust-confidence`** sizes the ellipsoid, as the root of the
      chi-square quantile with one degree of freedom per uncertain asset.
      It has no default.
    - **Omega is read from the expected returns' source.** For historical
      returns it is the mean's sampling error, 12 Sigma / T. For
      Black-Litterman it is the posterior's uncertainty in its mean.
      Equilibrium and supplied returns state no error and are refused.
    - **The worst case** for the book and the target is reported in
      `Decimal`.
  - **`--objective resampled_mean_variance`** (Michaud) averages the
    mean-variance targets of `--resamples` simulated histories, drawn from
    `--resample-seed`. Both are required. Each history is estimated again
    by the same estimators and solved under the same constraints, and each
    weight's spread across the draws is reported. The seed is separate from
    `--seed`, so resampling never repeats the Monte Carlo scenarios' draws.
  - **`po frontier --risk robust`** spaces its points evenly in the
    worst-case expected return, from minimum variance to the highest worst
    case, and gives each point's worst case.
  - **Output schemas** `po-optimize-1.5` and `po-frontier-1.3` add
    `robust`, `log_utility`, `resampling`, each row's `spread`, and the
    frontier's worst-case fields. They are null where they do not apply, and
    a request that states none of the new flags hashes as before.

## [0.27.0] - 2026-12-11

### Added

- **Black-Litterman in `po optimize` and `po frontier`** (issue #90, part 3a,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)):
  `--expected black_litterman`, He and Litterman's posterior, computed in
  `Decimal`.
  - **`--views`** names a TOML file of `[[view]]` tables, `absolute` on one
    asset or `relative` across several. Each states its return (annualized,
    in excess of the riskless rate), its source and its date, and
    optionally a `confidence`. Every key must be known, and a view dated
    after `--as-of`, on an asset the book does not hold, or on cash is
    refused.
  - **A view's variance** is He and Litterman's, tau p Sigma p', or
    Idzorek's (Walters' closed form) where it states a confidence in
    (0, 1]. A view at a confidence of 1 is met exactly. The output says
    which variance each view took.
  - **`--prior`** names the weights the equilibrium pi = delta Sigma w is
    read from, and has no default. `book` reads the book's own weights. A
    `.bmk` gives a custom index's declared weights or another index's built
    composition; its assets extend the book, and its SHA-256 is recorded.
  - **`--tau`** defaults to one over the months the covariance read, and
    the output says when the default was used.
  - **The posterior feeds every method.** Its returns feed mean-variance,
    the frontier and Monte Carlo scenarios. Its covariance is the risk model
    of the solve and of every figure, for minimum variance, risk parity,
    HRP and maximum diversification too. Minimum CVaR over historical or
    bootstrapped scenarios reads neither, and is refused.
  - **Checked three ways.** The posterior matches the precision-weighted
    closed form computed in exact fractions to 1e-26, and skfolio's
    `BlackLitterman` to 1e-12. Each Idzorek variance matches Idzorek's own
    numerical search to 1e-6.
  - **Output schemas** `po-optimize-1.4` and `po-frontier-1.2` add
    `black_litterman`, which holds:
    - the prior with its weights;
    - delta, and tau with whether it was the default;
    - the equilibrium;
    - each view with its omega and its portfolio's equilibrium and
      posterior returns;
    - the posterior returns and covariance.

    They also add `hashes.views` and `hashes.prior`, and each `po optimize`
    row's `equilibrium` and `posterior`. The new fields are null without
    Black-Litterman.

## [0.26.0] - 2026-12-11

### Added

- **CVaR in `po optimize` and `po frontier`** (issue #90, part 2,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)). Each is the exact
  Rockafellar-Uryasev program over monthly scenarios, with no normal
  approximation.
  - **`--objective minimum_cvar`**: the least mean loss in the worst
    `1 - confidence` of the scenarios.
  - **A `[cvar]` cap** (`max = ...`, a monthly loss) in the constraints
    file, beside any solved objective. Its record reads the exact CVaR of
    the target, and it is checked again in `Decimal`.
  - **`po frontier --risk cvar`**: the mean-CVaR frontier, each point the
    least CVaR for its expected return.
  - **`--scenarios`** names the scenario set. It has no default, and minimum
    CVaR, `[cvar]` and `--risk cvar` are each refused without it. The sets
    are:
    - `historical`: the months themselves;
    - `block_bootstrap`: needs `--scenario-count`, `--block-length` and
      `--seed`;
    - `monte_carlo`: needs `--scenario-count`, `--seed` and `--expected`.
  - **`--confidence`** is one value for the objective, the cap and the
    report. It is 0.95 unless stated, and the result says when the default
    was used.
  - With `--scenarios`, any objective reports the book's and the target's
    monthly CVaR and VaR, and a frontier reports each point's. They are
    computed in `Decimal`, positive when they are a loss, and never
    annualized. A tail of less than one scenario is warned of.
  - Minimum CVaR matches skfolio, and the same linear program solved by
    HiGHS without CVXPY, to 1e-8 at three confidence levels. A fixed
    portfolio's CVaR and VaR equal a hand computation exactly.
  - Output schemas `po-optimize-1.3` (`minimum_cvar`, `tail_risk`,
    `hashes.scenarios`) and `po-frontier-1.1` (`risk`, `tail_risk`, each
    point's `tail`, and the rows' `cvar` and `var`). The new fields are null
    without scenarios.

## [0.25.0] - 2026-12-10

### Added

- **`po optimize --objective risk_parity`, `hrp` and
  `maximum_diversification`** (issue #90, part 1,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)). Each reads risk
  alone, holds cash at its current weight and spreads the rest over the
  assets with variance, and reports each asset's share of the target's
  variance, computed in `Decimal`.
  - **Risk parity**: Spinu's convex form, polished by Newton's method until
    each asset's share of risk equals its budget. Budgets are equal unless
    `--risk-budgets` names a CSV of `symbol,budget`, one per asset with
    variance, each positive, summing to exactly 1, never rescaled.
  - **HRP**: López de Prado's hierarchical risk parity, with `--linkage`
    `single` (the default, stated), `complete`, `average` or `ward`. It
    solves nothing, so its solver diagnostics are null.
  - **Maximum diversification**: the diversification ratio maximized by
    Dinkelbach's method under the constraints file; both sides' ratios are
    reported.
  - Risk parity and HRP refuse a constraints file: they are exact only fully
    invested and long-only, and a constraint they ignored would be reported
    as held. An asset other than cash with no variance is refused.
  - Each matches skfolio: HRP to 1e-10 for every linkage, risk parity and
    maximum diversification to 1e-5.
  - Output schema `po-optimize-1.2` adds the three objectives,
    `objective.findings`, `objective.risk_budgets_source`, `risk` and each
    row's `risk_share`. For HRP the solver fields are null. Nothing changes
    for minimum variance or mean-variance but the new fields, null or empty.

## [0.24.0] - 2026-12-09

### Added

- **`--min-trade`, `--min-position` and `--max-holdings` on `po rebalance`
  and `po propose --tax-aware`** (issue #36, part 3,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)). Each is a binary
  per account and instrument in the same mixed-integer solve, and each has no
  default: without them nothing changes.
  - **`--min-trade DOLLARS`**: each account's buy or sale of an instrument,
    all its lots together, is nothing or at least that much.
  - **`--min-position DOLLARS`**: a holding the trades touch ends at nothing
    or at least that much. One no trade touches is left alone and listed.
  - **`--max-holdings N`**: each traded account ends holding at most N
    instruments, cash not counted, what `--hold` keeps included; refused
    where that alone is more than N.
  - Every limit is checked again in `Decimal` on the replayed trades, and a
    breach is a disagreement (exit 6). An account that holds fractions keeps
    a margin of a millionth of a unit, so rounding never breaks a minimum.
  - Output schemas `po-propose-1.2` and `po-rebalance-1.2` add `limits`: the
    limits, each account's holdings before and after, and the small holdings
    no trade touched.

## [0.23.0] - 2026-12-09

### Added

- **`po rebalance --location-years N`: asset location by tax drag** (issue
  #36, part 2, [ADR 0061](docs/adr/0061-po-from-first-principles.md)). Each
  holding's drag is the tax a dollar of it is expected to owe on its
  distributions in a year where it is held. It is the trailing twelve months'
  distributions per share over today's price, each kind (qualified or
  ordinary dividend, long- or short-term gain distribution, interest) at the
  account's rate in force, and zero in a sheltered account. N years of it are
  weighed in the solve against the tax of moving, so what is taxed heavily is
  bought, and kept, in a sheltered account. No default: without the flag
  nothing changes.
  - **The trailing year** comes from the ledger, where some account held the
    instrument every day of it, else from a `.bmk`'s stored dividends (the
    target, or `--distributions FILE.bmk`), each at its declared character
    (ADR 0055). With neither, it is refused, named; so is a year across a
    split or merger, and a bond held directly.
  - **`--relocate`**: a class inside its band may be sold in one account and
    bought in another, its weight never reduced and raised no further than
    its target, where the drag saved beats the tax. Without it, bands hold.
  - Output schema `po-rebalance-1.1` adds `location`: each yield with its
    distributions, each taxable account's drag by kind, and each holding's
    drag a year before and, replayed, after. Drag is labelled an estimate.

## [0.22.0] - 2026-12-09

### Added

- **`po rebalance`: the whole portfolio to its policy or a `.bmk`, by one
  tax-aware solve across every account** (issue #36, part 1,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)). `--to policy` moves
  each declared asset class toward the allocation policy in force on
  `--as-of`; `--to MODEL.bmk` treats each member of a custom index as a class,
  with `--band` and `--cash-weight`. The solve is `po propose --tax-aware`'s,
  with the distance measured on the portfolio's classes rather than each
  account's weights, so a sale is made where it costs least: a gain in an IRA
  before a gain in a taxable account. Each account keeps its own cash; nothing
  moves between accounts.
  - **Bands:** a class inside its band is never sold and is bought only up to
    its target. A class outside it is moved as far as λ says, and may end
    outside it, listed with its status before and after.
  - **Vehicles:** `--vehicle CLASS=SYMBOL`, or `ACCOUNT:CLASS=SYMBOL` for one
    account, names what a class is bought through. Any holding in a class may
    be sold. An underweight class with no vehicle is refused.
  - **Cash flows:** `--no-sales` invests a contribution without selling;
    `--raise ACCOUNT=AMOUNT` leaves that much cash in an account for a
    withdrawal, refused if what it may sell cannot cover it.
  - **Checked:** every account replayed through `pt`'s engines and rolled back,
    as `po propose` is, and each class's replayed weight against its estimate.
    Nothing is written. Output schema `po-rebalance-1.0`.

## [0.21.0] - 2026-12-08

### Added

- **`po propose --tax-aware`: lot-level tax, loss harvesting and wash-sale
  exclusion** (issue #16, [ADR 0061](docs/adr/0061-po-from-first-principles.md)).
  The same proposal, the same `--target` and the same replay, with the trades
  and lots chosen by a mixed-integer solve (HiGHS) rather than pro rata. It
  weighs `--tax-per-dollar-moved` λ, required and without a default, times the
  dollars each account is off its target, against each lot's tax: `pt lot
  candidates`' arithmetic, the lot sold alone at the as-of price, at the rate
  for its holding period. A loss is a negative tax, so harvesting is the same
  objective. `--cost-bps` adds a cost to the solve only.
  - **Kept, and listed:** a gain lot that turns long-term within
    `--long-term-window` days (default 30, 0 for none); a loss sale the
    ledger's last 30 days would wash; a buy that would wash a loss the ledger
    realized in the last 30 days.
  - **Never both** a loss sale and a purchase of anything declared
    substantially identical, in any account. A wash the replay still finds
    refuses the proposal.
  - **Sales are specific identification**, every lot designated by lineage.
    A sheltered account's lots are named oldest first. `--relief` with
    `--tax-aware` is a usage error.
  - **Refused:** an account or instrument at average cost, a taxable lot
    with no basis, a taxable account with no rate schedule.
  - **The check grows by tax:** the replayed tax must equal the sale path's
    estimate to the cent, and the solve's own within a cent per lot sold, or
    `PT-E-PROPOSAL-DISAGREES` (exit 6).
- **Every proposal reports each account's distance from its target**, before
  and after, in dollars, with or without `--tax-aware`.
- **`po-propose-1.1`**, additive over 1.0: the distances, the replayed,
  estimated and model tax, `lot_choice`, `parameters.tax_aware`, `tax_model`
  with its exclusions, and `check.tax`.

## [0.20.0] - 2026-12-07

### Added

- **`po propose`: the trades that move a `.port` to a target** (issue #15,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)).
  `po --port BOOK.port propose --target MODEL.bmk` reads a custom `.bmk`'s
  membership on `--as-of` and moves each account to it on its own: whole
  shares where the account holds whole shares, cash never pooled, and buys
  never past the cash an account has after its own sales. `--cash-weight`
  leaves a share in cash, `--hold` keeps an instrument as it is, and
  `--account` names the accounts. Sales designate their lots by lineage, as
  `pt sell --lots` takes them, chosen by `--relief` or the account's own
  rule; an account that relieves by specific identification is refused a
  sale unless `--relief` names one.
  - **Every figure is the replay's.** The trades are applied to the ledger
    through `pt`'s engines and rolled back. The cash, weights, realized
    gains, holding periods, estimated tax and wash sales reported, washes
    between the proposal's own accounts included, are what the replay
    recorded. Where the replay's cash differs from the proposal's own
    estimate by a cent, or a weight by more than `--tolerance` (a basis
    point by default), nothing is shown: `PT-E-PROPOSAL-DISAGREES`, exit 6.
  - **Refused, not guessed:** a bond, an option, a short or multi-leg
    position, or an unpriced instrument not named in `--hold`; a target
    instrument the `.port` does not hold an instrument for; a ledger row
    after `--as-of`; operating cash.
  - **`po-propose-1.0`**, with the tax disclaimer and the wash sales not
    detected. No commission is modelled, and the proposal says so.
  - **`po` never writes the ledger:** the `.port` is byte-identical after a
    proposal, refused or not.

## [0.19.0] - 2026-12-07

### Added

- **Mark-to-liquidation in `pert after-tax`** (issue #10, phase 2,
  [ADR 0053](docs/adr/0053-after-tax-performance.md) §3 and its phase 2
  as-built section). Issue #10 is complete.
  - **What it is.** Every period now shows the mark-to-liquidation return
    beside the pre-liquidation return, in addition (USIPC B.3.a), never
    instead of it. It answers "what if I sold everything?". It replaces the
    post-liquidation return issue 10 first asked for: the standard's
    guidance says that cannot be linked across periods.
  - **Liquidation value.** Each month end's market value, less the tax every
    open lot in a taxable account would owe if sold that day. The lots are
    sold through the sale path's own arithmetic and nothing is stored: the
    account's relief method, the rate in force for each lot's holding period,
    a short lot short-term, a loss credited in full. That is
    `pt lot candidates`' estimate, without its wash-sale check, since the
    sale never happens. A sheltered account's liquidation value is its
    market value.
  - **The return.** The guidance's Modified Dietz formula with liquidation
    values in place of market values. Cash flows count at face. It runs
    from one month end to the next, composed exactly from the daily walk,
    and the months are linked. The guidance's Example 1, 30.7% against a
    pre-liquidation 28.2%, is a unit test. So is its identity: with no
    flows, the gain is the pre-liquidation gain less the change in embedded
    tax.
  - **Refused, never guessed:** a month in which securities moved in kind
    across a taxable account; an instrument with no market price; a lot
    with no basis; a return estimated over unpriced days. Each refusal is
    `PT-E-AFTER-TAX-NOT-LIQUIDATED`. A missing or stale price and a missing
    rate schedule refuse under their own codes.
  - **`after-tax-1.2`**, additive: each row's `mark_to_liquidation` or
    `mark_to_liquidation_refusal`, and a top-level `mark_to_liquidation`
    stating the method. `pert summary` is unchanged.

## [0.18.1] - 2026-12-07

### Changed

- **Coverage measures the CLIs the integration tests run as subprocesses**
  (issue #40). `[tool.coverage.run]` sets `patch = ["subprocess"]`, so every
  `pt`, `pert`, `bmk` and `po` command module reports what the tests run,
  rather than 0%. The total moves from 74% to 92%. Only `pyproject.toml`'s
  coverage table changes; nothing of it is in the wheel, and no command's
  behaviour or output changes.
- **`docs/gips-standard.md` binds what changes a number or prevents a false
  claim** (issue #64,
  [ADR 0064](docs/adr/0064-the-standard-binds-what-changes-a-number.md)). The
  owner is the only reader of every report, so the requirements that govern
  only what a report presents to someone else are out of scope, under a new
  profile, OUT: composites (§6.E), `H01`, `H03`, `H05`, `H07`, the disclosures
  of §6.I except `I11` and `I16`, and `J01` and `J02`, materiality and report
  reissue. `H02`, `H04`, `H06`, `H08` and `I11` stay in force: each changes a
  number or prevents a false claim. Nothing is deleted or renumbered, no test or
  lint rule is removed, and all three return bases are kept. §8 gives each
  area's scope and why. Documentation only; nothing that ships changes.

## [0.18.0] - 2026-12-07

### Added

- **`po optimize --write-to`: a target written back to a custom `.bmk`**
  (issue #18, part 3, [ADR 0061](docs/adr/0061-po-from-first-principles.md),
  its as-built section for #18). #18 is complete.
  - **A dated reconstitution, after the file's history.** The target becomes
    the index's full membership from `--effective-date`'s close (`--as-of` by
    default), refused unless that date is after the file's latest
    membership, not before `--as-of`, and custom-weighted. Nothing earlier is
    rewritten. `--reason` is required, and is kept on the row with the hashes
    of every input.
  - **Weights to 1e-4 by largest remainder**, so they sum to exactly 1
    (`--precision`, a power of ten from 0.01 to 1e-10). A weight that rounds
    to nothing leaves the membership. Each member is reported beside the
    solver's weight, with what dropped and the largest move.
  - **Refused, with nothing written:** a short, cash, weights that do not
    sum to 1, and an asset the file does not hold. A `.port`'s asset is
    matched by fafnir id, never by a symbol that happens to match.
  - **`--dry-run` and `--yes`** join `po`'s global flags. A dry run does the
    write and rolls it back, leaving the file byte-identical.
  - **`po-optimize-1.1`**: `write_back`, null unless a target was written, and
    each row's `written` weight. Nothing in 1.0 changed.

### Changed

- **One rehearsal of a write.** The savepoint that makes `--dry-run` the
  real write rolled back (ADR 0026) is one function,
  `persistence.connection.write_or_rehearse`, used by `pt`, `bmk` and `po`,
  instead of two copies.

## [0.17.0] - 2026-12-07

### Added

- **`po frontier`, the constrained efficient frontier** (issue #18, part 2,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md), its as-built section
  for #18).
  - **Points evenly spaced in expected return** (`--points`, 20 by
    default, 2 to 200), from the constrained minimum-variance portfolio to the
    constrained maximum-return one. Each is the least variance for at least
    its expected return, under the same constraints file as `po optimize`.
  - **The book is placed beside it** by its own expected return and
    volatility, ex ante.
  - **Expected returns have no default**; a risk aversion is read only for
    equilibrium returns, which need it.
  - **Refusals, not stand-ins:** constraints that cap nothing (shorts
    allowed, no upper bound) are refused as unbounded, and constraints that
    leave one expected return give a one-point frontier with a warning.
  - **Each point carries its own diagnostics**, its active constraints, its
    turnover from the book and its bands; the maximum-return solve is
    reported too. Labelled theoretical and supplemental in every format.
    `po-frontier-1.0` publishes the JSON. Golden files pin the sample's
    frontier in all four formats.

### Changed

- **`po optimize` reports the worst constraint violation to two
  significant figures**, as it does the residuals (ADR 0061 §7). It is
  still checked against the tolerance at full precision.

## [0.16.0] - 2026-12-06

### Added

- **`po optimize`, the first `po` command** (issue #18, part 1,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md), its as-built section
  for #18). `po` is no longer a stub.
  - **The book** is a custom `.bmk`'s declared weights (`--bmk`) or a
    `.port`'s holdings (`--port`), never both, and the history is read from
    a `.bmk` (`--history`, required for a `.port`).
  - **Minimum variance or mean-variance**, under a constraints file. The
    objective, the expected returns and the risk aversion have no default.
    The covariance defaults to Ledoit-Wolf, and the output says it did.
    `--expected supplied --expected-file` reads a CSV of
    `symbol,expected_return`, named on the result with its hash.
  - **Beside the target:** each side's expected return and volatility, ex
    ante, computed in `Decimal`; every constraint, its rows and which bind;
    the turnover; the solver's status, iterations, residuals, duality gap and
    worst violation; the covariance's rank and condition number, with a
    warning when it is singular and the optimum may not be unique; and a
    hash of every input. `po-optimize-1.0` publishes the JSON.
  - **Golden files** of a pinned solve on the sample model, in all four
    formats.
- **A theoretical return cannot be linked to an earned one**
  (`PORT-GIPS-J04`, `PORT-GIPS-I11`). `TheoreticalReturn` is a type of its
  own, not a `Decimal`, and the one linker, `services.returns.link`, refuses
  a series that mixes the two with `PT-E-GIPS-THEORETICAL-LINK`. `pert
  risk`'s linking now goes through it.

### Changed

- **Solver diagnostics are rounded at stated boundaries** (ADR 0061 §7):
  residuals and the duality gap to two significant figures, the condition
  number to three, so noise below them cannot change a byte of the output.

## [0.15.0] - 2026-12-06

### Added

- **Constraints for `po`** (issue #17,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md), its as-built section
  for #17). Still no `po` command: that is #18.
  - **Budget, box, group, turnover, tracking error and a no-trade band**
    (`optimize/constraints.py`), each hard, each a spec of labelled rows.
    The budget and a long-only box are added, marked as defaults, when the
    set names neither.
  - **Turnover is one-way**, ½ x sum |change| with cash included, and is
    the cap; the rotation between securities, min(bought, sold), is
    reported beside it and never constrained.
  - **A no-trade band** holds an asset within its width of target at its
    current weight and pulls one outside to the band's edge, and reports
    achieved weights beside targets.
  - **Tracking error against a named `.bmk`**: a custom index's declared
    weights, or any other's built composition at its last close on or
    before the date. For a `.port`, it must be the assigned benchmark
    unless the file says otherwise.
  - **Minimum variance or mean-variance** (`optimize/problem.py`) under the
    set, with every constraint, its parameters and its active rows on the
    result.
  - **An infeasible set is diagnosed, never defaulted**: an elastic solve
    shows how far each row must give, and a deletion filter names the
    constraints that conflict in `PT-E-OPT-INFEASIBLE`.
  - **A constraints file** in TOML (`services/optimization_constraints.py`),
    numbers read as `Decimal`, unknown keys refused, groups by members,
    asset class or sector.

### Fixed

- A `.bmk` book's history read from another `.bmk` matches its securities
  by symbol, not by the first file's ids.

## [0.14.0] - 2026-12-05

### Added

- **What `po` optimizes, and what it estimates from** (issue #14,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md), its as-built section
  for #14). Still no `po` command: that is #18.
  - **A book** (`domain/book.py`): the weights a custom-weighted `.bmk`
    declares on a date, with no build; or a `.port`'s holdings at a date, by
    instrument, valued as `pt holdings` values them, with cash one line and
    never dropped. A `.bmk` book refuses a request for tax, lots, accounts,
    trades or whole shares with its reason.
  - **Monthly total returns** from a `.bmk`'s stored unadjusted closes,
    splits and dividends, computed as its total-return level is. No adjusted
    price series is read. A `.port`'s holdings are read from a `.bmk` that
    holds them.
  - **Estimation** (`optimize/estimate.py`): the sample covariance,
    Ledoit-Wolf, OAS or EWMA, annualized x12; expected returns, historical,
    equilibrium or supplied, none a default; scenarios, historical, block
    bootstrap or Monte Carlo, from a stated seed. Each records its source,
    months, method, parameters and an input hash. Short history is reported,
    ragged history needs a stated policy, and a covariance that is not
    positive semi-definite is refused.
- **`bmk reconstitute --from weights.csv`**: a membership typed in a file,
  stored exactly as the same members on the command line are.
- **`examples/sample_model.bmk`**, a custom-weighted model portfolio over the
  sample index's stocks, built by `make fixtures`.

### Changed

- `portable_core.services` may import `portable_core.optimize`
  (`docs/architecture.md` §1).

## [0.13.0] - 2026-12-05

### Added

- **`portable_core.optimize`, the foundation `po` is built on** (issue #13,
  [ADR 0061](docs/adr/0061-po-from-first-principles.md)). It has no command
  yet; `po` stays a stub until #14–#18.
  - **The one place floating point and numpy meet `portable`.** `Decimal`
    inputs become arrays through their strings. Weights come back as `Decimal`
    at a new 1e-10 rounding boundary (`decimals.quantize_weight`). A layering
    test keeps numpy, CVXPY and the solvers out of every other package.
  - **Every solve is checked.** An infeasible, unbounded, unconverged or
    inaccurate result is refused, with `PT-E-OPT-*` codes. So is a point that
    breaks a named constraint when re-evaluated.
  - **Deterministic:** no solve sets a time limit, and integer programs run on
    one thread. The solver, the versions and the options are recorded on the
    result.
  - **Minimum variance**, held to its closed form, computed in `Decimal`, and
    to skfolio, an independent optimizer.
  - CVXPY, Clarabel, HiGHS, numpy and scipy are new runtime dependencies.
    skfolio is test-only.

### Changed

- **Python 3.12 or later is required**, raised from 3.11, so that numpy and
  scipy can follow their current releases. CI tests 3.12 and 3.13, with no
  3.11 job left.
- **`portable` is pure Python** ([ADR 0061](docs/adr/0061-po-from-first-principles.md)).
  - **Removed with the C++ extension, which nothing called:** `cpp/`,
    `portable_core.native`, pybind11, scikit-build-core, `make cpp`, and the
    `cpp` and `no-native` CI jobs.
  - **The build:** hatchling builds the wheel, which is `py3-none-any`, so an
    install needs no compiler.
  - **One output change:** `pt info` no longer reports `native_implementation`.
  - **Pins:** `constraints.txt` is now a full `pip freeze`.
- **`portable` runs on Linux only** ([ADR 0059](docs/adr/0059-linux-only.md),
  superseding ADR 0042). What existed only for Windows is removed:
  - `scripts/bootstrap.ps1` and the instructions that pointed to it;
  - the `Makefile`'s Windows branch;
  - the MSVC flags in `cpp/`;
  - `tests/unit/test_ci_workflow.py`;
  - the test harness's `.cmd` shim and `USERPROFILE` entries;
  - `.ps1` and `.bat` from the GIPS-language lint's file list;
  - the Windows notes in the docs.

  What Linux needs too stays: UTF-8 output whatever the locale (its tests now
  use a Latin-1 stdout), a missing home directory meaning no user config,
  batched `duk` calls, and LF line endings. The package declares
  `Operating System :: POSIX :: Linux`. No command's output changes.
## [0.12.0] - 2026-12-02

### Added

- **A benchmark assignment is corrected on its own date**
  ([ADR 0056](docs/adr/0056-benchmark-assignment-correction.md)).
  `pt benchmark assign NAME --effective-from DATE --change-type retroactive
  --reason TEXT --corrects` replaces the benchmark assigned from exactly that
  date, over every day it covered. Before, a second assignment on a taken
  date was refused, so a benchmark could only be replaced from the day
  after, leaving a day of the old one in every since-inception return. The
  replaced row is kept and no longer read. The change is disclosed as
  retroactive (`PORT-GIPS-G04`), naming the benchmark it replaced, and
  `pt benchmark show` lists each replaced row.

- **`pt clone NEW.port --name NAME`** ([ADR 0057](docs/adr/0057-portfolio-clone.md)):
  a new portfolio with the holdings and the history, for a what-if sandbox, a
  copy to show someone, or a fresh start. It keeps the accounts, the
  instruments, the whole ledger, lot designations, prices and valuation
  snapshots. It also keeps the tax rate schedules and the return policy,
  because the replay and the snapshots read them. It leaves behind
  benchmarks, the risk-free rate, tax and dividend character, allocation,
  statement positions, price acceptances and settings. The clone replays its
  own lots and positions, and is refused (`PT-E-CLONE-DIVERGED`) unless they
  come out as the source's, table by table, and every snapshot still holds.
  It is built aside and moved into place, so a refused clone leaves nothing
  behind, and it never overwrites a file.

### Changed

- **Schema 18.** `portfolio_benchmark.corrects_id` names the row a
  correction replaces. Triggers hold a correction to the same date, to a
  retroactive change, and to one per row, and refuse any update or delete of
  an assignment. Additive: run `pt migrate`.

### Fixed

- **A global flag after a subcommand's on/off flag** is moved ahead of the
  subcommand again. `pt benchmark assign ... --corrects --yes` was refused
  with "No such option: --yes".

## [0.11.0] - 2026-12-02

### Added

- **A dividend's character is declared per instrument, from a date**
  ([ADR 0055](docs/adr/0055-dividend-character.md)). A broker's activity
  export does not say whether a dividend is qualified, so an imported
  dividend did not either, and `pert after-tax` refused every period of an
  imported ledger (`PT-E-AFTER-TAX-DIVIDEND-UNDECLARED`). The ledger is
  append-only, so giving each row a character meant reversing and entering
  it again. The 1099-DIV reports the character per payer and year, and it is
  now declared that way:
  - `pt instrument dividend-character set SYMBOL --qualified-share SHARE
    --effective-from DATE --reference TEXT [--corrects]`, and `show`.
  - A share from 0 to 1, because a fund's dividends are often partly
    qualified. A share between 0 and 1 taxes each dividend in two parts, the
    qualified part rounded to the cent.
  - A ledger row that states its own character keeps it. The declaration
    covers cash and reinvested dividends from their ex-date. A fund's
    capital-gain distributions keep their own term.
  - With neither, the refusal stands, and it now names the command.
  - The after-tax notes name every payer taxed by a declaration, with its
    source, so a character the owner decided is not read as one the
    1099-DIV stated.

### Changed

- **Schema 17** (migration `0017_instrument_dividend_character`): one new
  table, `instrument_dividend_character`, effective-dated, never edited, and
  corrected on its own date (ADR 0025). Additive, so no rebuild. `pt
  migrate` takes a backup first.

### Fixed

- **A subcommand's own option is no longer taken for a global flag of the
  same name.** `pt`, `pert` and `bmk` move global flags written after the
  subcommand to before it. That included `--source`, which `pt price set`,
  `bmk schedule set` and `bmk event add` also declare for themselves:
  - `pt price set X --source "statement"` recorded the price's source as
    "manual", silently, and read "statement" as the market-data source.
  - `bmk schedule set` and `bmk event add` refused to run: their required
    `--source` was missing.

  A flag the invoked subcommand declares now stays with it. Those three are
  the only subcommands affected. The owner's file holds no hand-set price,
  so no stored source was wrong.
- **`pt benchmark show` no longer says "No benchmark has been assigned"
  beside a benchmark that is.** Once one is assigned, the default's line
  says that only the days before the first assignment are set beside
  Cash (0%), as `pert`'s reports already did.

## [0.10.1] - 2026-12-02

### Fixed

- **`pt --dry-run migrate` no longer crashes on a file older than schema 12.**
  The dry run counted the sales that designate lots by id by reading the
  ledger through the current mapper before anything had migrated, and that
  mapper names `accrued_interest`, which schema 12 adds. On the owner's
  schema-9 file it stopped with `IndexError: No item with that key`. It now
  migrates an in-memory copy and reads that (`migrations.rehearsed`), so the
  file is still untouched (ADR 0026 §4) and the count no longer depends on
  which columns a later migration adds. The real migration was never
  affected: it reads the ledger after migrating.

### Documentation

- **Issue 58 is closed: `pert twr` reconciles to the custodian on the
  owner's portfolio.** Net-of-fees TWR per account and calendar year, from
  funding in 2022 to 2025: 6 of 12 account-years within ±1 bp of the
  custodian's reported return, all within ±8 bp, the residuals accepted by
  the owner. `docs/reconciliation-rehearsal.md` records the run without
  returns, amounts or holdings; `docs/roadmap.md` marks it done.

## [0.10.0] - 2026-12-01

### Added

- **The after-tax three-year standard deviation in `pert after-tax`**
  (issue 10, phase 3, [ADR 0053](docs/adr/0053-after-tax-performance.md)).
  USIPC A.4.h requires it as of each annual period end. Each fiscal year now
  gives three figures over the 36 calendar months `pert risk` counts, each
  the sample deviation annualized by √12:
  - the after-tax monthly returns' deviation;
  - beside it, the same months net of fees before tax;
  - the benchmark's deviation.

  How it is decided:
  - A month whose after-tax return cannot be stated ends the run, with the
    reason.
  - The benchmark is the before-tax index, with its disclosures. No
    after-tax benchmark is computed.
  - Net of fees, the after-tax return's own basis.

  JSON as **`after-tax-1.1`**: each year's `deviation`, a top-level
  `deviation` and `benchmark_disclosures`. Nothing in 1.0 changed.

## [0.9.0] - 2026-12-01

### Added

- **Tracking error, the information ratio, and up and down capture in
  `pert risk`** (issue 83, [ADR 0054](docs/adr/0054-tracking-error-and-capture.md)).
  Each 36-month row now sets the portfolio against its benchmark:
  - **Tracking error:** the sample deviation of the monthly active returns
    (portfolio less benchmark, arithmetic), annualized by √12, through the
    standard deviation's own function (`PORT-GIPS-F03`).
  - **Information ratio:** the annualized active return over the tracking
    error.
  - **Up and down capture:** Morningstar's annualized geometric mean over
    the months the benchmark rose or fell, portfolio over benchmark. A flat
    month counts in neither, and the counts are reported.
  - **Refused, never zero:**
    - every figure, when any of the 36 months has a day at Cash (0%):
      against 0% there is nothing to compare;
    - capture, over months of a kind the benchmark never had;
    - the information ratio, over a tracking error of zero;
    - every figure at account level, which has no benchmark.
  - The sample has a benchmark only from 2025-01-03, so it shows the reason
    on every row.
  - JSON as **`risk-1.1`** (each row's `relative`), and **`summary-1.2`**,
    whose risk section is `risk-1.1`'s. Nothing in the earlier versions
    changed.

### Changed

- **`pt income dividend` requires `--qualified` or `--non-qualified`**
  ([ADR 0053](docs/adr/0053-after-tax-performance.md), as built). It used to
  record a dividend as qualified unless told otherwise. Since 0.8.0 the
  after-tax return taxes a qualified dividend at the long-term rate, so a
  non-qualified dividend entered without the flag was taxed at the wrong rate
  and nothing said so. A dividend without either flag is now refused (exit
  2), and so is one with `--reinvest-units`. **A script that records
  dividends without the flag must add it.** Rows already in a ledger keep
  the character they were recorded with.

## [0.8.0] - 2026-12-01

### Added

- **`pert after-tax`: the after-tax, pre-liquidation return** (issue 10,
  phase 1, [ADR 0053](docs/adr/0053-after-tax-performance.md)). It follows
  the USIPC After-Tax Performance Standards (revised 2011), not GIPS, and is
  supplemental information on every figure (`PORT-GIPS-H08`).
  - **Every period of `pert periods`**, set beside the net-of-fees return it
    is taken from, with the taxes realized in it by kind. A row whose taxes
    cannot be stated keeps its place with its reason.
  - **Each tax in the period of its event**, at the account's schedule in
    force that day, combined as federal + state + NIIT:
    - a realized gain or loss on the trade date, at exactly `pt tax`'s
      estimate, a net loss credited in full;
    - a dividend on its ex-date, by its recorded character;
    - bond interest as it accrues, less its declared exemption.
  - **Refused, never guessed:**
    - a day with no rate schedule;
    - a dividend whose character was never recorded;
    - a bond whose exemption is not declared.
  - **At each fiscal year end:** unrealized gains as a share of value, the
    dollar-weighted rate on ordinary income, and the tax-loss-harvesting
    benefit in a year of net losses.
  - **Every report states:**
    - the USIPC method sentence, the owner's rates and the lot-relief
      convention;
    - that sheltered accounts owe nothing here;
    - that fees are treated as not deductible;
    - what is not modelled;
    - the tax disclaimer and the wash sales not detected.
  - JSON output as **`after-tax-1.0`**.
- **`pt instrument tax-character set` and `show`**, which declare how much
  of an instrument's income is exempt from federal and from state tax, from
  a date, with `--reference` naming where it was read. The sample declares
  its Treasury state-exempt.

### Changed

- **`pert summary`'s supplemental section carries the after-tax return**
  since inception and over the latest fiscal year, from the same walk as
  the page's returns, with its disclosures. JSON as **`summary-1.1`**: new
  keys `after_tax` and `after_tax_refusal`. Nothing in 1.0 changed.
- **`docs/gips-standard.md` §7.1** now quotes the USIPC standards' status as
  read from the text, and register item G7 is resolved. No `PORT-GIPS-xxx`
  requirement changed.

### Schema

- **`schema_version` 15 → 16**, migration `0016_instrument_tax_character`
  (ADR 0053 §4, accepted by the owner). Additive: one new table and no rebuild.
  - **`instrument_tax_character`** declares the share of an instrument's
    income exempt from federal tax (and so the NIIT) and from state tax, from
    a date, with where it was read.
  - It is never edited: a declaration entered wrongly is replaced on its own
    date with `--corrects`, and kept.
  - `pt migrate` applies it, and `pt export` carries it.

## [0.7.0] - 2026-11-30

### Added

- **`pert summary`: one page for the portfolio** (issue 11,
  [ADR 0052](docs/adr/0052-one-page-summary.md)), as of one date.
  - **Returns** over every period and every fiscal year, beside the
    benchmark and the active return, with ending value and accounts. Each
    row has one return: annualized for more than a year, cumulative
    otherwise, each labelled. Net-of-fees by default.
  - **Risk**, as `pert risk` gives it, gross-of-fees by default.
  - **Allocation** against the policy, with each class outside its band
    marked.
  - **The level-5 share** at the latest fiscal year end and at the date,
    shown even at 0% (`PORT-GIPS-H05`).
  - **In addition:** the money-weighted return since inception, beside the
    time-weighted return over the same days (`PORT-GIPS-C01`).
  - **Supplemental information:** the net-of-all-costs return, kept apart
    and labelled (`PORT-GIPS-H08`).

  Each section is what its own command gives on the same date, and a test
  holds every one to it. A section that cannot be computed keeps its place
  with its reason; only the returns section refuses the page. Each note is
  printed once, and the disclaimer closes the page. `summary-1.0` is its
  JSON; `csv` and `--account` are refused.
- **The formatters render a page of sections:** several titled tables in
  order, then the page's notes.

### Changed

- **Issue 11 is rewritten to match ADR 0052.** Its `DisclosureEngine`, with
  the seventeen `PORT-GIPS-I*` IDs, is withdrawn, as the roadmap's
  2026-11-12 review decided: the owner is the only reader, and each note is
  already generated by the code that computed its figure.

## [0.6.0] - 2026-11-30

### Added

- **`pert risk`: the three-year standard deviation, the Sharpe ratio and
  maximum drawdown** (issue 7, [ADR 0051](docs/adr/0051-risk-figures.md)),
  for the portfolio and its benchmark, as of each fiscal year end and the
  latest month end. `risk-1.0` is its JSON.
  - **The standard deviation** is the sample deviation of 36 consecutive
    calendar-month time-weighted returns, × √12, never daily returns scaled
    by √252 (`PORT-GIPS-F01`). A month counts only if it is whole and
    measured, so a partial first month, an unmeasured one, or an estimate
    without `--estimate` ends the run. Without 36, the figure is null with
    its reason and, where the record holds three annual periods, the
    disclosure `PORT-GIPS-F02` requires, never zero.
  - **The benchmark's** comes from the same months through the same
    function. A series read at other dates raises (`PORT-GIPS-F03`).
  - **The Sharpe ratio** is √12 × the mean monthly excess return over the
    sample deviation of the excess returns, against the risk-free rate,
    which is named in full beside it (`PORT-GIPS-F05`). With none assigned,
    there is no ratio: it is never computed over an assumed 0%.
  - **Maximum drawdown** is monthly by default and daily with
    `--drawdown daily`, with its peak, trough and recovery, over each row's
    months and since inception.
  - **Gross-of-fees** by default, `--basis` to choose another, and stated
    on every report (`PORT-GIPS-F04`).
  - The monthly series is computed from the same walk every return is,
    not stored; `docs/gips-standard.md`'s `F01` data note is amended to say
    so.
- **`pt risk-free assign` and `pt risk-free show`.** The risk-free rate is
  an index built by `bmk`, typically a T-bill fund held alone, copied in
  with `pt benchmark import`. Assigning it does not make it the benchmark.
  A price-only series, a date before its first level, and a second rate on
  one date are refused.
- **The sample has a risk-free rate:** `examples/sample_rf.bmk`, a
  fictional T-bill fund, generated as `sample.bmk` is and assigned by
  `examples/sample.port` from inception. `make fixtures` writes it.
- **The index rehearsal checks BIL**, the T-bill fund a real risk-free
  index is built from: its total return matched its closes and 17
  distributions from `duk` within 1e-32.
- **A `ratio` column kind** in `formatters/`, two places in a table and
  whole in JSON and CSV.

### Fixed

- **`docs/roadmap.md` stated item 7's last sentence twice.**

### Schema

- **`schema_version` 14 → 15**, migration `0015_risk_free_assignment`
  (ADR 0051, accepted by the owner). Additive: one new table and no rebuild.
  `risk_free_assignment` says which imported index is the portfolio's
  risk-free rate from which date, and why. `pt migrate` applies it, and
  `pt export` carries it.

## [0.5.0] - 2026-11-29

### Added

- **A `.bmk` index as the portfolio's benchmark** (issue 6,
  [ADR 0050](docs/adr/0050-benchmark-construction.md), phase 3).
  - **`pt benchmark import FILE.bmk`** copies the index's total-return levels
    and its weights at each fiscal year end into the `.port`, sourced from the
    index file's inputs hash. Run again, it adds the new days. A level it
    would change is refused (`PT-E-BENCHMARK-RESTATEMENT`) unless
    `--restate REASON`, which logs each one. The index file is only read.
  - **`pt benchmark assign NAME --effective-from D --change-type
    prospective|retroactive --reason TEXT`** makes it the portfolio's
    benchmark from a date (`PORT-GIPS-G04`). It is refused before the index's
    first level, for a price-only series (`PORT-GIPS-G01`), and on a date
    that already has one.
- **The benchmark and active return in `pert twr` and `pert periods`.** Each
  benchmark in effect is measured over its own days and linked, with
  `Cash (0%)` where none was assigned (ADR 0030). A daily index is read at its
  last level on or before a day, inside its span; past it, a return has no
  benchmark return and says why (`PT-E-BENCHMARK-LEVEL-MISSING`). An account's
  return has none, since a benchmark is the portfolio's
  (`PT-E-BENCHMARK-PORTFOLIO-ONLY`). The active return is arithmetic, at each
  basis. Annualized, it is the difference of the two annualized returns, for a
  year or more only (`PORT-GIPS-B07`). Each change is disclosed for as long as
  `PORT-GIPS-G04` requires, with each benchmark's description and withholding
  (`PORT-GIPS-G05`).

- **The sample portfolio has a benchmark.** `examples/sample.bmk` now runs
  through 2025-12-31, the portfolio's last day, with the year's remaining
  holidays and dividends. `examples/sample.port` imports it and assigns it
  from 2025-01-03, so `pert periods` on the sample shows a benchmark and
  active return. The portfolio's generator builds the index itself, and a
  test holds its levels to the committed file's.

### Changed

- **`pert twr` emits `twr-3.0`** and **`pert periods` emits `periods-2.0`**,
  new majors: every return carries its benchmark and active return, or the
  reason it has none (`PORT-GIPS-G02`). The table gains an active column and a
  benchmark row in `pert twr`, and benchmark and active columns, cumulative
  and annualized, in `pert periods`. `twr-2.0` and `periods-1.0` stay
  published for documents already written.
- **A portfolio with no benchmark assigned now shows its benchmark**,
  `Cash (0%)`, beside every return, where before it was only named by
  `pt benchmark show`. No portfolio return moves.

### Schema

- **`schema_version` 13 → 14**, migration `0014_benchmark_composition` (ADR 0050,
  phase 3, accepted by the owner). Additive: two new tables and no rebuild.
  - **`benchmark_composition`** holds an index benchmark's weights at each annual
    period end, copied from its `.bmk`, for `PORT-GIPS-G03`. The existing
    `benchmark_component` cannot: each of its rows names a `.port` instrument or
    another benchmark.
  - **`benchmark_level_restatement`** logs each benchmark level a later import
    changed, with the reason. Append-only.
  - `pt migrate` applies it, and `pt export` carries both tables.

## [0.4.0] - 2026-11-27

### Added

- **`bmk`, a fifth CLI: benchmark and synthetic indexes** (issue 6,
  [ADR 0050](docs/adr/0050-benchmark-construction.md), phases 1 and 2). An
  index is a `.bmk` file, SQLite with its own versioned schema, documented
  in `docs/bmk-format.md` and `docs/bmk-schema.md`.
  - **It holds units, not weights.** On a rebalance or reconstitution close
    the method's targets become units, and between them the weights drift
    with prices.
  - **Weighting:** `custom`, `equal`, `cap` (with a declared free float) and
    `price` (one unit each, with a divisor).
  - **Rebalancing:** daily; monthly, quarterly, semi-annual or annual, on
    the period's last session; a drift band; or never. A reconstitution
    is a dated, full membership.
  - **Two levels.** The total-return level reinvests every dividend across
    the index at its ex-date close, and each one is a stored row. The price
    level is price-only and is never a benchmark (`PORT-GIPS-G01`).
  - **Splits move neither level.** A declared delisting or merger is valued
    at what it paid and reinvested. A spinoff's shares are held until the
    next rebalance.
  - **Inputs** come from fafnir by security id (`duk ph`, `duk ca`, `duk tc`,
    and `duk mc` for point-in-time market caps), or from files.
  - **A refresh never silently changes a stored input.** A corrected close,
    a dividend the source drops or restates, or a session no longer listed is
    refused unless restated with a reason, and then logged.
  - **Nothing guessed.** A build stops, naming the security and the day:
    - for a missing close, or a member that stops trading with nothing
      declared;
    - for a missing cap, or two classes of one issuer;
    - for a security with no declared distribution schedule, or a gap
      between dividends longer than its schedule allows.

    `bmk schedule propose` reads each security's history, and `bmk schedule
    accept` declares the proposals, marked as proposed and accepted.
  - **Commands:** `init`, `security add/list`, `methodology set/show`,
    `reconstitute`, `event add`, `schedule propose/accept/set`, `refresh`,
    `build`, `levels`, `holdings`, `show` and `validate`. Each writer takes
    `--dry-run`.
  - **JSON:** `bmk-levels-1.0`, refused unless the build is current and
    carrying the inputs hash, and `bmk-holdings-1.0`.
  - **The sample:** `examples/sample.bmk`, generated by `make fixtures`,
    byte-identical across runs, and checked by hand.
- **`FileProvider` reads a calendar and market caps** (`calendar_file`,
  `cap_file`), so an index can be built from files.
- **`FafnirProvider` reads `duk mc`**, fafnir's daily market cap, with the
  filing behind each count.

### Changed

- **`pt` refuses a file with a schema but no ledger.** A `.bmk` read as a
  `.port` at version 1 would have been offered `pt migrate`, which would
  apply the portfolio's migrations to an index.
- **ADR 0006 §1 is amended**: a synthetic index built from its constituents'
  closes and every dividend they paid, audited and guarded by declared
  schedules, is a total return. fafnir still serves no index levels.

### Fixed

- **Every release's notes now say `make install`.** They said it only when
  dependencies or `cpp/` changed. But every release changes the version, and
  both pip's record and the built native extension keep the old number until
  pip runs again. `make check` holds both to the source, so following the
  0.3.0 notes as written left two version tests failing.

## [0.3.0] - 2026-11-25

### Added

- **`pt allocation`** (issue 61, ADR 0048): policy allocation and drift. It
  proposes no trade.
  - **Classes and classification.** `pt allocation class add NAME
    --description TEXT` adds one of the owner's classes, beside the built-in
    `cash`, and `class list` shows them.
    `pt allocation classify SYMBOL CLASS` classifies an instrument from
    `--effective-from`. `CLASS=WEIGHT ...` splits it, the weights summing to
    exactly 1.
  - **The policy.** `pt allocation target set CLASS=TARGET:BAND ...` sets one
    portfolio-level target and absolute band per class, from a date, cash
    included, summing to 1. `target show` shows the policy in force and every
    one recorded.
  - **Effective-dated, never edited.** A row entered wrongly is replaced on
    its own date with `--corrects`, and kept as history (ADR 0025).
  - **`pt allocation drift`** gives each class's target, band, value, weight
    and difference on `--as-of`, against the policy in force that day, and
    whether it is inside, above or below its band. A weight exactly on the
    edge is inside. Each account's own mix and its contribution to every
    portfolio weight are shown, so an internal transfer moves contributions
    and no portfolio weight. `--account` shows one account's mix.
  - **Valued as `pt mark` values the accounts.** The total is the snapshot
    market value. A bond's accrued interest is in its class, and a declared
    dividend is in `cash` with the cash, net of any margin loan. Operating
    cash is left out.
  - **Nothing guessed.**
    - A holding that cannot be valued leaves every weight unknown, so drift
      refuses it (`PT-E-ALLOCATION-UNPRICED`, exit 5). `--estimate
      MAX_SHARE` instead values it at a carried price (ADR 0044) within that
      share of the total, and marks the report estimated.
    - Unclassified holdings are named, counted in the total and in no class.
    - A held class with no target is shown without one. Either leaves the
      report incomplete.
    - A missing policy is an error, `PT-E-ALLOCATION-NO-POLICY`, not a zero.
    - Weights that do not sum to 1 are refused, `PT-E-ALLOCATION-WEIGHTS`.
    - A class not declared is refused, `PT-E-ALLOCATION-UNKNOWN-CLASS`.
  - **JSON** is the new `allocation-drift-1.0`, at full precision.
- **The sample** declares `us_equity` and `us_treasury`, classifies every
  instrument from inception, and sets a policy, so `pt allocation drift` runs
  on the committed file. `tests/integration/test_sample_allocation.py` checks
  two of its weights against hand arithmetic from `sample_prices.csv`.

### Changed

- **`pt holdings --by asset-class` reads the declared classification**, as
  drift does (ADR 0048, answer 5). A split holding puts each class its weight
  of the holding's market value, cost and unrealized gain. An
  `accrued_dividend` line now groups under `cash`, no longer under the paying
  security, so the two reports agree. An unclassified holding groups as
  `(unclassified)`.
- **`pt instrument add` and `pt instrument update` refuse `--asset-class`**
  (exit 2), with a pointer to `pt allocation classify`. The free text is
  undated and read by nothing that computes. Two places to say what a
  holding is would give two answers. `pt instrument show` gives the
  classification in force on `--as-of` in place of the free text.

### Fixed

- **`make bump` failed wherever the native extension was built.** Its check
  that every version agrees asked the compiled module, which carries the
  number it was built with until the next `make install`. That test is now
  one of those `make bump` leaves to the fresh install, as it already left
  pip's record. CI and the release workflow install first, so they still run
  it.

### Schema

- **`schema_version` 12 → 13**, migration `0013_policy_allocation` (ADR 0048,
  accepted by the owner). Additive: five new tables and no rebuild.
  - **The tables.** `asset_class` holds the owner's classes, with `cash` built
    in, undeletable and never renamed. `classification` and
    `classification_part` say which class or classes an instrument belongs to
    from a date, by weights that sum to 1. `allocation_policy` and
    `allocation_target` hold the portfolio's target and band for each class.
  - **Effective-dated and never edited.** Triggers refuse an update or delete,
    and a row entered wrongly is corrected on its own date (ADR 0025).
  - **Seeded from the free-text `instrument.asset_class`.** Each distinct value
    becomes a class, and each instrument that has one is classified into it at
    weight 1 from the portfolio's inception. An instrument with none is left
    unclassified, not guessed. The column is kept.
  - **Stamped from the runner's clock.** A migration may now write
    `:applied_at`, bound to the runner's clock (ADR 0035), so the rows it
    seeds and its own record carry one stamp.
  - `pt migrate` applies it, and `pt export` carries the new tables.

## [0.2.0] - 2026-11-25

### Added

- **Releases** (ADR 0049, the model of rtrimble13/fafnir, dorq and
  alpha-tango). Every version that reaches `main` is a release.
  - **A pull request that changes what ships raises the version.**
    `make bump BUMP=patch|minor|major` (`scripts/release.py`) sets it, counted
    from `main`'s, and turns `[Unreleased]` here into the release's section.
  - **CI's `version` job holds the pull request to the rules**
    (`scripts/check_version.py`, part of `check`):
    - the version never goes down;
    - a change to `src/`, `schemas/`, `cpp/` or `pyproject.toml` raises it;
    - an added migration, or a new major output schema, is a minor release
      at least;
    - a raised version has its own dated, non-empty section here.
  - **Merging publishes the release.** `.github/workflows/release.yml`
    installs the merge commit and checks that the source, the metadata, the
    native extension and all five CLIs report the number. Then it creates the
    tag `vX.Y.Z` and the GitHub release. The notes say what to run after
    `git pull` (`make install`, `pt migrate`), then carry the section from
    here.
  - **`make version`** reports this branch's version, `main`'s, and the last
    release. **`make check`** now runs the gate against `origin/main`, as CI
    does. See `docs/releasing.md`.

- **`pt lot candidates`** (issue 62, ADR 0047): every open long lot in a
  taxable account, each as if sold alone, all of it, on `--as-of`. It is
  read-only and proposes nothing.
  - **The sale path's own arithmetic, never stored.** Proceeds at the newest
    price `ValuationEngine.price_status` allows under the configured
    `staleness_tolerance_days`, valued by `Instrument.value_of`. The
    disposition from `LotEngine` under specific identification, and the
    estimate from `TaxEngine.estimate`. A test makes every kind of row's
    sale for real, on a copy of the file, and holds the proceeds, gain,
    holding period, estimated tax and disallowed loss to what `pt tax` then
    reports.
  - **The holding period** if sold that day, the first day it is long-term
    (`long_term_from`, new in `domain/dates.py`, held to `is_long_term`), and
    the days to it. For a short-term lot, what waiting until then changes, at
    today's price and at the rate in force on each day.
  - **The wash-sale check for a loss.** The replacements already bought, in
    any account, are exactly those the matcher would pair the sale with: the
    choice is now one public function, `wash_sales.plan_matches`, which both
    call. Shares that already washed an earlier loss wash nothing more. A
    replacement in a sheltered account is shown as losing the loss for good,
    apart from a deferral. Each loss row gives the date the window clears,
    and the date through which buying again would wash it.
  - **Null with a reason, never a zero.** That covers no price, a stale one,
    an instrument with no market price, a basis that cannot be derived
    (ADR 0017), and an account with no rate schedule
    (`PT-E-TAX-NO-RATE-SCHEDULE`). A reconstructed or custodian basis is
    computed and marked approximate.
  - **Not listed, but counted.** Short lots, lots in sheltered accounts, and
    holdings sold under average cost, which are named with the reason.
  - **No totals.** The rows are alternatives: two loss lots can each be
    washed by the same recent shares. `is_additive` is `false`.
  - **`--losses`**, and **`--sort`** by `acquired` (the default),
    `tax-per-dollar`, `days-to-long-term` or `gain`. Each row carries its
    `--lots @key:qty` designation.
  - **The output.** JSON is `lot-candidates-1.0`, with the tax disclaimer and
    `wash_sales.{detected, not_detected}` required, as in `tax-2.0`. The
    schema holds an unknown gain to an unknown tax, and both to a stated
    reason. Each bond row carries what is not computed for a bond.
- **`pert mwr`** (issue 4, ADR 0046): the money-weighted return, beside the
  time-weighted return over the same days.
  - **One solve from the walk's flows.** At portfolio level the flows are
    every account's together, with transfers between them netted out
    (`PORT-GIPS-C05`). Inflows count from the start of their day and
    outflows from its end, years are counted by anniversary, and each of
    the four bases undoes its fees as outflows.
  - **Never alone** (`PORT-GIPS-C01`). A period the time-weighted return
    refuses is refused, with its error.
  - **Annualized only from a year** (`PORT-GIPS-B07`, `C03`). A period that
    does not start a track record is labelled a period MWR.
  - **Only a rate that is provably the only one** (`PORT-GIPS-C04` as
    amended). It is solved for ln(1 + R) by Newton guarded by bisection.
    The bracket is computed from the flows so that it provably holds a
    rate, and the bracket, the steps and the residual are recorded. A rate is
    returned only if, compounded at it, the balance never goes negative
    before the end. Otherwise it is refused, naming the withdrawal
    (`PT-E-MWR-NOT-UNIQUE`). Interleaved deposits and withdrawals, which the
    old sign-change rule would have refused, are measured.
  - **Under `--estimate`** it is marked only when its beginning or ending
    value was carried.
  - **The output.** JSON is `mwr-1.0`. The schema ties the annualized and
    estimated marks to the period and requires the time-weighted return.
  - **Rehearsed on fafnir's prices.** Every level's since-inception rate
    matches an IRR solved outside `portable` to 0.0000 bp. That includes
    portfolio D at every basis, with its deposit, sale, withdrawal and
    custody fee. Counting inflows from the end of their day fails the
    rehearsal.

- **`pert twr --estimate MAX_SHARE` and `pert periods --estimate MAX_SHARE`**
  (issue 60, ADR 0044): a return over days that cannot be priced, as an
  estimate, marked so.
  - **What is estimated.** A holding valuation could not price, or priced
    more than five days old, is valued at its last known price: the newest
    stored price, fill or untaxed reinvestment. That price is never carried
    across a corporate action. It is lowered by each cash distribution
    since, from the day the snapshot holds it, so nothing is counted twice.
    Nothing else is estimated: a missing snapshot, a failed accrual, an
    unrecorded coupon and an ADR 0031 block refuse as before.
  - **Only where the measured return is refused.** The period's ends, and
    within a gap the Modified Dietz bridge cannot cross, the days it needs:
    each month end, and the valuations a large flow requires. Everything
    else is measured, and a period that can be measured is measured. With
    nothing to estimate, the output is byte for byte the run without the
    flag.
  - **How much.** No day may carry more than `MAX_SHARE` of its value. The
    value is required and has no default, and a day worth nothing or less
    has no share. Both refuse with `PT-E-ESTIMATE-LIMIT`.
  - **Marked, and never linked into the track record.** Every figure reads
    `ESTIMATED`, and so does the title. A footnote, repeated on stderr,
    gives the days, the holdings, the peak share against the limit, and
    the oldest price's age. In `pert periods` each row is estimated or not
    on its own.
  - **JSON.** `estimate` is specified in `twr-2.0` and `periods-1.0`, which
    always allowed an object there. Both schemas now reject an estimate
    whose returns are not all marked, and a mark with no estimate. Each
    `--daily` sub-period gains `is_estimated`, not required.
  - **`PORT-GIPS-A09`** names `pert periods --estimate` beside
    `pert twr --estimate`, and the days a carried price may value.

- **A rehearsal of issue 58's reconciliation, on samples priced from fafnir**
  (`scripts/rehearse_reconciliation.py`, `docs/reconciliation-rehearsal.md`).
  - **What it builds.** Portfolios of real securities are built through `pt`.
    Prices come through `portable`'s fafnir provider, and splits and dividends
    through `pt ca sync`.
  - **What it compares.** Every `pert periods` row is set beside a reference
    computed from `duk` directly: fafnir's dividend-adjusted series, raw
    prices and dividends, and a day-by-day computation for flows and a fee.
  - **The result.** Through 2025-12-31, 152 period returns matched to 0.0004
    bp. The inputs included NVDA's two splits, AGG's monthly income, a mutual
    fund, dividends in cash and reinvested, a deposit, a sale, a withdrawal
    and a custody fee. Counting inflows at the end of their day instead of
    the start fails it.
  - **Not in CI.** It needs `duk` and the warehouse, and writes no vendor
    price to the repository.
  - **The estimate tier too** (portfolio E, ADR 0044). SPY's and VFIAX's
    prices are withheld across the 2024 year end. The periods that do not
    reach the gap equal a priced twin's, with and without `--estimate`. The
    24 that do are refused without it, and estimated with it on
    2024-12-31 alone. The carried prices are the rules' to the digit, and
    the returns match `duk` to 0.0001 bp. Without the dividend lowering, a
    year moves 13.76 bp and the rehearsal fails.

- **`pert periods`** (issue 5, ADR 0045): the time-weighted return over every
  period from one walk of the history.
  - **The rows.** Month, quarter and year to date; 1, 3, 5 and 10 years;
    since inception; and every fiscal year from the stored fiscal year end
    (`PORT-GIPS-H01`, `A04`). A complete year's row is the same bytes
    whatever day the table ends on.
  - **Each row is `pert twr` over its dates.** It has the same value or the
    same refusal, and `tests/integration/test_pert_periods_cli.py` holds
    every row of the sample to it.
  - **Clipped to its track record.** A row is clipped to the track record it
    belongs to and labelled partial when it is (`PORT-GIPS-H02`), so a table
    never links two records (`H06`).
  - **A fixed-length row is never shortened.** A 3-year row over a younger
    record is null with **`PT-E-PERIOD-OUTSIDE-RECORD`**. The sample's 5-year
    row is one: the sample began three days into the five years.
  - **Never zero.** A row that cannot be measured is null with its reason,
    never zero, and gets a warning. The command fails only when no row can
    be measured.
  - **Annualized from a year.** A row of a year or more is shown cumulative
    and annualized, and a shorter one cumulative only (`PORT-GIPS-B07`).
  - **Assets beside each row.** Each row carries the ending value and the
    accounts holding value then (`PORT-GIPS-H03`).

  JSON is `schemas/periods-1.0.json`, with every basis and every row's
  disclosures. `table` and `markdown` show one basis (`--basis`, net-of-fees
  by default) with footnotes, not the JSON detail. The sample's table is
  held to golden files in all four formats, under `tests/golden/periods/`.

- **Annualising, by anniversary** (ADR 0045 §5): `services.periods.annualize`.
  The rate is `exp(ln(1 + R) / N) − 1` in the return engine's decimal
  context. N counts whole anniversaries, plus the part year left over
  against the year it falls in, so a 3-year period is exactly 3 however
  many 29 Februaries it holds. `exp` and `ln` are correctly rounded and a
  non-integral power is not, so the bytes are fixed.
  - Over exactly one year, the rate is the cumulative return itself.
  - Under a year, it is refused with `PT-E-GIPS-ANNUALIZE-SUB-YEAR`.
  - At −100% or below, it is refused with the new **`PT-E-RETURN-TOTAL-LOSS`**.

  `pert periods` will be its first caller.

- **`pt account update` and `pt instrument update`** (issue 38).
  - **`pt account update`** changes an account's custodian, alias or note.
    Four other fields are accepted only so that each can be refused with its
    reason:
    - the **name**, because it is part of every imported row's identity
      (ADR 0033), and the next `--incremental` import would append the
      custodian's rows a second time;
    - the **default relief method**, because replay relieves every sale
      recorded without a method by it, so past gains would change;
    - the **cash treatment** and **fractional shares**, because valuation and
      replay read them and they have no effective date.

    Issue 38 said only the wiring was missing. The whole allow-list would have
    shipped three ways to rewrite history.
  - **`pt instrument update`** corrects the fields `pt instrument sync` lists
    differences in, and the classification `pt holdings --by` groups on: name,
    exchange, CUSIP, ISIN, FIGI, sector, industry, asset class and country.
    Before this there was no way to act on what sync reported. An identifier
    another instrument already holds is refused, since resolution falls back
    to identifiers and would become ambiguous. `InstrumentRepository.update`
    is new: issue 38 assumed it existed.
  - In both, an empty value clears a field (stored as null), the output names
    what changed, and nothing in the ledger moves.

- **`pt trade correct`** (issue 38). It reverses a trade and records the one
  it should have been, both or neither, and `--dry-run` shows both. Each
  option not given keeps the original's value, and the output lists what
  changed. Three values are not simply carried over:
  - **the reference**, which stays with the original;
  - **the relief method and the lot designation**, which travel together, so
    restating either drops both;
  - **the settlement date and a bond's accrued interest**, which are dropped
    when the date changes.

  The corrected trade is planned after the original drops out of replay, so a
  corrected sale relieves the lots the wrong one had consumed. Only the four
  trades can be corrected; anything else is reversed and recorded again by
  its own command.
  - **`pt trade reverse` refuses an entry already reversed.** A second
    reversal did nothing, and read as though it did something.
  - `pt income reinvest`, listed in issue 38, already exists:
    `pt income dividend --reinvest-units` and `pt income capital-gain
    --reinvest-units` record the reinvestment as one row. No second verb is
    added.

- **`portable config show`** (issue 38). `portable` stops being a stub. It
  prints each setting a command reads, its value, and where it came from: a
  flag, a `PORTABLE_*` variable, `./portable.toml`, `~/.portablerc`, or the
  default. Secrets are redacted. It writes nothing, and it takes the family's
  global flags in either position.
  - **It lists only what takes effect.** Eight settings are read from
    configuration. The other eight keys in `DEFAULTS`, such as `format`,
    `quiet`, `offline` and `yes`, are taken by every command from its own flags
    alone, and always were. A value a file or variable gives one of them does
    nothing, so it is reported as a warning naming where it was set, and not
    listed. A key no command reads, usually a typo, is reported the same way.
    Whether those keys should be honoured from a file is left open
    (`docs/architecture.md` §6).
  - `action_file` is now declared in `DEFAULTS`. The file provider always read
    it, but `config show` could not have listed it. A test now holds the
    declared keys to the `config.get(...)` calls in the source.
  - `PORTABLE_PORT` is reported as coming from the environment. `pt` reads it
    through its `--port` flag, so a naive report would have said "flag".
  - `PORTABLE_BUILD_*` variables are installer options, and are no longer read
    as configuration.

- **`examples/sample.port` produces a time-weighted return** (issue 59).
  `pert twr` refused the committed sample: it held year-end prices only, and
  no snapshots. The generator now prices every instrument it holds at each
  month end, on the day of every external cash flow and the trading day
  before it, and either side of the split and the spinoff, on NYSE trading
  days only. Between those days the price moves in a straight line between
  anchors, the anchors being every trade the ledger records and the old
  marks, which are unchanged. It stores a snapshot for every account and every
  day, so `pert twr` runs at every level with nothing run first, and links
  daily sub-periods with Modified Dietz bridges. `pt validate` finds nothing.
  The file grows from 0.5 MB to 1.6 MB.
  - **`examples/sample_prices.csv` is generated**, beside the fixture, so it
    cannot disagree with it. It now holds 300 prices, not 27.
  - **Two returns are checked against hand arithmetic** from that CSV,
    reading no snapshot: a month with no flow (Roth IRA, March 2022), and a
    month with a deposit on a valued day (Rollover IRA, January 2022), which
    a Modified Dietz bridge across the deposit would have missed by 0.4 bp.
  - **The generator refuses to build an inconsistent sample**: a trade at a
    price other than its path's on that day, a valuation day left
    incomplete, or a price asked for between a cum and an ex price.
  - `examples/walkthrough.md` gains a step that runs `pert twr`.

- **`pert twr`: the time-weighted return** (ADR 0040, accepted by the
  owner). `pert` stops being a stub. It reads the snapshots `pt value`
  stored, checks each one first, and writes nothing.
  - **One formula.** Modified Dietz in calendar days, with an inflow counted
    at the start of its day and an outflow at the end. Over one day that is
    the exact daily return, so the funding day and a full withdrawal are both
    defined. Across days that cannot be valued, it is the gap fallback
    `PORT-GIPS-B06` permits. The method of every sub-period is on the result
    (`PORT-GIPS-B05`), and the sub-periods link geometrically in a fixed
    34-digit Decimal context (`PORT-GIPS-B04`).
  - **Levels.** `--account` gives account level; the default is the
    portfolio, where a transfer between the owner's accounts is no flow at
    all (`PORT-GIPS-B02`). An account funded only by a transfer starts on
    that transfer.
  - **Bases.** Net-of-fees leads. Net-of-external-costs-only and
    gross-of-fees sit beside it, shown once when equal, and net of all costs
    is labelled supplemental (`PORT-GIPS-D01`). Each fee a basis does not
    deduct is undone as an outflow at the end of its day, read from its
    stored class. Margin interest is deducted at every basis whatever its
    class. A cash fee classed as a fund's embedded expense is refused
    (`PT-E-FEE-EMBEDDED-IN-CASH`, `PORT-GIPS-D05`).
  - **Refusals, never a plausible number:**
    - a day with no stored snapshot (`PT-E-SNAPSHOT-MISSING`, naming the
      `pt value` that fills it);
    - a snapshot that no longer re-derives (`PT-E-SNAPSHOT-STALE`);
    - no return policy in force (`PT-E-GIPS-NO-FLOW-POLICY`);
    - a gap across a month end or a large flow (`PT-E-GIPS-VALUATION-GAP`);
    - an unresolved statement line (`PT-E-RETURN-BLOCKED`, ADR 0031);
    - a cash trade in an instrument valued at zero
      (`PT-E-RETURN-UNPRICED-TRADE`);
    - a denominator that is not positive (`PT-E-RETURN-UNDEFINED`).
  - **Output.** JSON validates against `schemas/twr-1.0.json`, with the
    disclaimer as an envelope field. Returns are cumulative and never
    annualized. The notes say whether the large-flow threshold bound, which
    fees each basis deducts, and what was estimated, stale, at level 5 or
    valued at zero. `--daily` emits every sub-period.
- `portable_core.cli` gains `make_options` and `resolve_date`, which `pt`
  and `pert` now share.
- `pert` writes UTF-8 whatever the console's code page, as `pt` does
  (`portable_core.cli.streams`). A report's disclaimer carries a `®`, which a
  cp1252 console would otherwise write as a byte no UTF-8 reader accepts.

- **Bonds are held at face, priced by their quote basis, and carry their
  accrued interest** (ADR 0041, accepted by the owner). Before, the stored
  quote basis was never read and every bond was valued at price × quantity.
  A bond quoted at 99.50 percent of par was valued at 99.50 per unit of
  quantity, whatever the unit was.
  - **Quantity is face amount**, as custodians report it.
    `Instrument.value_of` is the one product of a price and a quantity, used
    by valuation, trades, replay, P&L and price acceptance. A bond quantity
    that is not whole bonds is refused (`PT-E-BOND-DENOMINATION`).
    `pt instrument add` takes `--quote-basis` and `--first-coupon`.
  - **A bond trade states its accrued interest.** `--accrued-interest` on
    `pt buy` and `pt sell`, and an `accrued_interest` column in the batch
    format, are required on a coupon bond (`PT-E-ACCRUED-INTEREST-REQUIRED`).
    The amount moves cash and is neither basis nor proceeds. With a
    settlement date, a stated figure is checked against the one computed to
    settlement. A short bond is refused (`PT-E-BOND-UNSUPPORTED`).
  - **Snapshots accrue a bond's interest to their date**, from the schedule
    stepped back from maturity. ACT/ACT is actual days over the coupon
    period's actual days. A coupon is entitled on its scheduled date and is a
    receivable until it is paid. `pt income coupon` records that date, by
    default or with `--coupon-date`. A coupon the account was owed and that
    no row records makes the snapshot incomplete (`PT-E-COUPON-UNRECORDED`).
    So does a date inside a first coupon period, which starts from a dated
    date that is not stored (`PT-E-ACCRUAL-UNAVAILABLE`).
  - **The tax report says what it does not compute for bonds** in any year
    one was held: premium amortization, market discount, OID, and coupon
    interest with the purchased accrued interest that reduces it. This
    appears in the footnotes and in a `bonds` field, null otherwise.
  - **The sample fixture's bond** is now $50,000 of face at 101.24 percent
    of par. It pays the 565.92 of accrued interest its purchase owed, and
    every coupon it was owed through 2025-11-15. Before, it was 50 bonds at
    a per-bond price under a percent-of-par label, held two of nine coupons,
    and dated a first coupon that would have made 2021 an odd period.
  - Not built: an `accrued_interest` field in the activity mapping grammar.
    A bond trade from a custodian export is refused at the batch until it
    states one.

- **Snapshots record what the time-weighted return will read** (ADR 0040
  §13, accepted by the owner). Stored snapshots made before this re-derive
  differently, so `pt validate` names them, and `pt value` over their dates
  values them again.
  - **Dividends accrue from the ex-date** (`PORT-GIPS-A06`). A distribution
    entitled and not yet paid is a receivable in ending value, at what will
    arrive: gross less tax withheld. This covers dividends, reinvested
    dividends, return of capital and capital-gain distributions. Before, the
    price fell on the ex-date and the cash came on the pay-date, so a period
    boundary between the two moved return from one period into the next.
  - **Entering a distribution removes the stored snapshots from its
    ex-date**, not its pay-date, because those are the snapshots that accrue
    it.
  - **`income_amount` and `fees_amount` are filled.** They hold the day's
    income paid, gross of withholding, and its fees and commissions. They
    were always `0.00`, which read as zero. Margin interest is a financing
    cost and counts in neither.
  - **Flows are stored at both levels.** `snapshot_flow` held account-level
    flows only. A portfolio-level return weights each flow by its own sign,
    which the day's portfolio total cannot give back.

- **Wash sales are detected, across every account** (ADR 0037, accepted by
  the owner with the recommended answers).
  - **Matching.** Replay pairs each loss on a long lot in a taxable account
    with replacement shares acquired within 30 days before or after it. A
    replacement is a buy, a reinvestment, units taken, or stock acquired by an
    option, in any account. Pairing happens when the later of the two rows is
    applied, so a rebuild and a live entry agree.
  - **Deferral.** The disallowed loss goes into the replacement's basis, and
    the replacement's holding period absorbs the sold shares'. A replacement
    in a sheltered account loses the loss for good (Rev. Rul. 2008-5), and
    its purchase says so.
  - **Lot keys.** Matched shares become their own lot, keyed
    `<replacement>~<sale>.<sold lot>`, so nothing is renumbered.
  - **Manual handling.** A replacement disposed of before the loss sale is
    reported for manual handling, and its year is marked incomplete.
  - **Notices.** A purchase that restates a past year says which year.
- **A designation that a later wash-sale split divided is refused**
  (`PT-E-LOT-DESIGNATION-DIVIDED`, ADR 0037 answer 2). The owner chose the
  reversal route: the row is reversed and entered again against the lots as
  they now stand. Only a back-dated loss sale can cause this, and its own
  result now says so. Every back-dated entry now reports the rows its
  rebuild could not apply, rather than leaving them for `pt validate`.
- **`pt validate` and `pt migrate` name a reconstructed or estimated block**
  beside a replacement replay deferred a loss into (ADR 0037, decision 7).
  The custodian's stated basis may already include that deferral; its lot
  detail says whether it does.
- **`pt reconcile --realized` labels a break that is a deferral from another
  account** (ADR 0037, decision 7). A custodian adjusts a replacement's
  basis only for a loss in the same account. Where a break equals the
  deferral the sold shares carry from a loss elsewhere, the line says so in
  a new `note`. It is still a break.
- **`pt instrument equivalent A B --reason`** declares two instruments
  substantially identical, and `pt instrument equivalents` lists every
  declaration. `portable` never infers it. A declaration applies to every
  pairing, and one that changes a recorded gain is refused unless
  `--restate` (ADR 0025).
- **`pt tax wash-candidates`** lists, for each loss in a year, what is in its
  window but not matched automatically: other instruments, options on the
  same underlying, and lots transferred in or seeded from a custodian.
  Proposed, never applied; `--type` filters it for reading.

- **`pt instrument correct-symbol`: a symbol recorded in error is corrected,
  not renamed** (ADR 0034). Every period of the instrument's symbol history
  that carried the wrong ticker carries the right one, with no period opened
  or closed and no ledger row written, because nothing happened to the
  security. The change is logged with its required reason. Refused when
  another instrument carries the new ticker over the same days, and when the
  instrument has any stored price, since each was found under the wrong
  ticker. A rename the master never recorded is a correction followed by
  `pt ca symbol-change`. The William Blair crosswalk's four wrong symbols
  were corrected against the custodian's statements (ARSMX→ARIMX,
  FZAMX→FIDFX, TRPUX→TGIPX, WSMRX→WBCRX), and the three the statements
  confirmed are marked verified.

- **`pt trade check`: each recorded fill against the day's trading** (ADR
  0020 R10, the trade-price check). A stock's fill is checked within the
  day's raw low and high, read through `duk ph --hlc` (a new `daily_range`
  capability) and never stored. A fund's fill is checked against the NAV
  held for the day, to the cent. Options and bonds are listed, not checked.
  Flags are for review, with a note saying by how much; the command exits 0.

- **`pt price gaps`: every held trading day with no price** (ADR 0020 R3,
  R9). Each day an account held an instrument is checked against its venue's
  trading calendar, so a holiday is not a gap and a missing session is. A gap
  surfaced before only as one incomplete account-day at a time, and the
  staleness tolerance hid most. Calendars come from fafnir's
  `ref.trading_calendar` (a new `trading_calendar` capability), with NASDAQ's
  for a venue that has none. Days outside a calendar's span are listed as
  unchecked. A report: exit 0.

- **A tax rate schedule or return policy entered wrongly can be corrected on
  its own date** (ADR 0025, decision 5). `pt account tax-rates set
  --corrects` and `pt policy set --corrects` record a row in place of the one
  in force on that date. The wrong row is kept as history and never read
  again. Before, a date took one row, so a rate mistyped for 2024-01-01 could
  be overridden only from 2024-01-02, and a sale on 2024-01-01 kept the wrong
  rate. A correction that changes a recorded figure still needs `--restate`.
  `pt account show` and `pt policy show` list each corrected row with the id
  of its replacement.

- **Price history is accepted against the custodian's statements** (ADR 0031,
  answering ADR 0020 R10). `pt reconcile --against STATEMENT --as-of DATE`
  now reconciles a past statement against the book as it stood that day, and
  checks each position's price against the statement's market value, to the
  cent a unit. `--record` keeps the statement's lines; `pt price check`
  re-checks them whenever prices change and exits 6 on a break or an unpriced
  line; `pt price accept` records the owner's reason for one disagreement,
  which holds only while its figures are unchanged. An unresolved line blocks
  the account's returns from its date, and `pt value` says so.

- **The default benchmark is `Cash (0%)`** (ADR 0030, answering ADR 0020 R8;
  `PORT-GIPS-G02`, `G04`). A date with no benchmark assigned is set beside a
  return of zero, labelled as exactly that: not a Treasury-bill series, and a
  return above it is the portfolio's own. Leaving it is a disclosed benchmark
  change. `pt benchmark show` prints the benchmark in effect, its history and
  each disclosure. Assigning one waits for the owner's benchmark tool.

- **`pt price load --file PATH`** fills what fafnir does not hold from a CSV
  or JSON price file (ADR 0029, answering ADR 0020 R1). It loads the
  instruments the file names over the days they were held, the range defaulting
  to the file's own, and reports file rows it did not load and why.
- **Two sources disagreeing on a price is refused** (`PT-E-PRICE-CONFLICT`,
  exit 4). A valuation uses the price written last, so a file price and a
  warehouse price that differed for one day were settled by the order the
  commands ran in. `pt price load` now stores nothing for an instrument any of
  whose prices another source already gives differently, and lists each
  disagreement; `--on-conflict keep` or `replace` is the person's decision.

- **An instrument nothing quotes can be marked so** (ADR 0028, answering
  ADR 0020 R7). `pt instrument market-price SYMBOL --none`, or `pt instrument
  add --no-market-price`. A holding of one is valued at zero as a level-5
  valuation, recorded in the snapshot with that provenance, and the snapshot is
  complete. Before, one such holding -- the CVR -- left every snapshot of its
  account incomplete, and so blocked returns for the whole account. Refused for
  an instrument that has ever had a price; a marked instrument takes no price;
  changing the mark restates stored snapshots only with `--restate`.
  `docs/gips-standard.md` `PORT-GIPS-A02` records the level-5 treatment.
- **`pt position label N "text"`**, and `--clear` (ADR 0027). `position.label`
  existed from the first schema and nothing wrote it. A label is a
  `position_label` ledger row, so it survives every rebuild, can change over a
  position's life, and is undone with `pt trade reverse`. `pt position list`
  shows it.
- **The mapping grammar the first custodian actually needed, and the
  incremental import.** Measured against the reference custodian's traps
  (`docs/broker-import.md` §12), the two mapping files of ADR 0018 could not
  express four of them without per-custodian Python. Each is general, so each
  is now grammar rather than a post-pass:
  - **`instruments.toml`, the crosswalk.** Declared per document
    (`crosswalk = "instruments.toml"`); every identifier in that document
    resolves through it and a name it does not carry is refused as
    `PT-E-INSTRUMENT-UNMAPPED` naming the row. No fuzzy matching. The
    cash-equivalent set is checked against the resolved identifier, so a sweep
    vehicle is declared once, by symbol.
  - **A second key on the note.** A rule may carry `note = "<regex>"` and then
    applies only where the row's note matches. Once any rule for an activity is
    keyed on the note, every rule for it must be — an un-keyed rule beside keyed
    ones would be a default arm — and a row matching none or two of the
    patterns is refused naming them.
  - **`cash_equivalent_only`.** A rule restricted to the account's declared
    cash-equivalent identifiers; anything else under that activity stops the
    import. This is how sweep bookkeeping is dropped without a blanket rule
    that could swallow a real movement (ADR 0013).
  - **`[activity.pair]`, on a `transfer`.** Both legs of an internal transfer,
    reported once per account, become one ledger row with a counter account
    and one skip naming it (ADR 0014). Legs pair on date, magnitude, opposite
    direction and different accounts; `counterpart` reads the other account
    from the note; `unpaired_out` / `unpaired_in` declare what a leg with no
    counterpart becomes when the other side is outside the portfolio, and a
    leg naming an account that *is* in the export but has no matching row
    refuses as a hole in the history. ADR 0014 is accepted as implemented.
  - **`cash = "inverted"`**, for a column whose sign is authoritative and
    backwards.
  - **`pt import broker --incremental`.** Every import after the first. No
    seed; a row the ledger already carries is written as a
    `ledger:already-recorded` skip naming the reference (the overlap that
    `docs/broker-import.md` §5 designed and nothing implemented); a row on or
    before the account's first ledger date is a `ledger:before-inception`
    skip. An initial extract into an account that already has rows, and an
    incremental one into an account that has none, are both refused by name.
  - The example adapter exercises all of it and still reconciles to zero
    breaks, before and after an incremental update.
- **What the reference custodian's real exports then needed.** Read against
  the actual files rather than the description of them, the grammar above
  needed five more things, each general:
  - **`identifiers`**, a third rule key on the identifier's class
    (`cash_equivalents` or `securities`), replacing the boolean whitelist. One
    activity word means income into cash on the sweep and income plus a lot
    on a fund, and only the class tells them apart. All-or-none, like the
    note key.
  - **`value = "positive"`**, reading the amount column as what an event was
    worth where it moved no cash — a reinvested distribution, an in-kind
    receipt — and never as both cash and value.
  - **`window_days`** on a pairing rule, because the receiving leg of a
    cross-account fee is dated three days before the paying one; nearest date
    wins, a tie refuses. **`[account_aliases]`** in `source.toml`, so a note
    that names accounts by number pairs on the two digits that tell them
    apart and the number is in no mapping file.
  - **`attach = "taxes_withheld"`**, folding a custodian's separate foreign-tax
    line into the same-day income row on the same instrument as
    `taxes_withheld` (`PORT-GIPS-A06`: tax, not a fee), carried as a skip
    naming the row.
  - **A reinvested distribution is one ledger row.** `TransactionType
    .DIVIDEND_REINVEST` has a service path: the gross is the income earned
    and the cost of the units, the row opens a lot, and no cash moves.
    `pt income dividend --reinvest-units`, and the batch carries the type.
  - **The lots a sale consumed, from the custodian's own report.** Where the
    realized document covers a sale, the batch row carries `lots` — acquired
    date, units and cost of each lot the custodian says went — and relieves
    by specific identification of exactly those. The commit resolves each to
    the ledger's lot opened that day (two on one day are told apart by what
    they cost; a lot acquired before the ledger begins resolves to its seed)
    and refuses `PT-E-LOT-SELECTION-INVALID` rather than relieve something
    else. Found by tying the first real import's realized gains to the
    custodian's lot report: the sums agreed and twelve sales did not, every
    one a FIFO pick where the adviser had designated a different lot.
  - A cash line the snapshot states as a balance with no share count takes
    the balance as its quantity (ADR 0013); a cutover price the table lacks
    is taken from the custodian's same-day in-kind receipt and recorded as
    such on the seed row; and rows dated after the snapshot are set aside by
    the roll-back and named, rather than subtracted from a state they are
    not in.

- **`pt reconcile --realized <adapter>`: realized gains tied per sale.**
  Acceptance check 2 (`docs/broker-import.md` §9) as a command: every
  disposition's proceeds, basis and gain against the custodian's lot-level
  report for the same account, instrument and day, read through the adapter
  so the crosswalk applies. Exit 6 on a break; a disposition of a lot with
  `unavailable` basis is shown as unreportable, a disposition the report
  lacks that realized nothing is shown and not a break. Either flag alone is
  a complete run; with `--against` too, breaks from both count.
- **`[account_aliases]` resolves the account column of every document**, not
  only the token a note uses. The reference custodian upper-cases account
  names in its holdings export and not in its activity export; the same
  table maps both spellings, and no file is edited.
- **`scripts/xlsx_to_csv.py`**, the step that opens a spreadsheet export at
  the CSV boundary: every cell as text, numeric columns named and refused if
  they carry binary noise, files with one header concatenated, a report's
  total line dropped only when asked. Nothing interpreted; a numeric date is
  carried as written because day-first or month-first is the custodian's
  convention, declared in `source.toml`.
- **`.claude/skills/broker-import/SKILL.md`**, the runbook written for an
  agent working with the owner: the interview that produces mapping files
  rather than code, the segmented first import, the update loop, what each
  kind of break means, and the rule that no amount from the exports reaches
  a file under version control.
- **`pt import broker` — the extract stage, and the pipeline runs end to end.**
  ADR 0012's first stage, which turns a custodian's exports plus a cutover
  reconstruction into the reviewable batch the other two stages already
  understood. `inspect` → `reconstruct` → `broker` → `batch` → `reconcile`.
  - **It reconciles.** Against the worked example, the imported portfolio
    matches the custodian's own snapshot exactly — positions *and* cash, zero
    breaks. `docs/broker-import.md` §9 is the only thing standing behind the
    reconstruction, and there is now an integration test that runs the whole
    pipeline and asserts it. The MSFT block, solved backwards under FIFO from
    the 11,240 the custodian states, arrives back at exactly 11,240.
  - **A seeded row keeps the two numbers apart.** `amount` is the market value
    on the cutover date — the flow; `original_basis` is what was paid. A
    missing cutover price is **refused** (exit 5) naming the instruments, and
    the remedy says why the basis cannot stand in for it: the value establishes
    the account's beginning market value, so substituting would make the first
    period's return wrong by the whole unrealized gain at cutover.
  - **The cash held at the cutover is seeded too.** Found by running the
    pipeline: without it every account starts from zero cash and goes negative
    by exactly its opening balance, and the reconciler reports it as a break.
    Recorded as a `deposit` on the cutover date — a `withdrawal` where the
    rolled-back balance is negative, which is a margin loan and not a
    contribution — on ADR 0015's reasoning that a flow on the opening date
    establishes beginning market value rather than a flow into the period.
  - **Every closing trade states FIFO relief** rather than taking the account
    default. ADR 0017 §2a solved each seeded basis under that assumption, and a
    block solved for FIFO then relieved spec-ID yields a basis the solve never
    computed. Written into the batch so a reviewer can see it, change it, and
    understand that changing it invalidates the solve.
  - Seed references are synthesized deterministically, so re-committing an
    extract is refused as a duplicate rather than doubling every position.
  - A type the batch cannot carry — a split, an option assignment — becomes a
    `skip` row naming itself, never a silent drop, and the command warns that
    they must be recorded by hand or quantities will not reconcile.
  - The batch format gains `transfer_in` / `transfer_out` with
    `original_basis`, `original_acquired_date`, `basis_source` and
    `basis_assumption` (ADR 0015), plus `relief_method`; `dump_batch` is the
    inverse of `load_batch` and a test round-trips through the published
    schema. 26 tests.
  - `MappedTransaction` in `domain/import_records.py` is the seam that keeps
    `services` from depending on `importers`: the adapter owns the activity map
    and resolves the activity, and the batch builder never learns what a
    custodian calls things.
- **`pt tax` and `pt pnl` disclose where each basis came from** — ADR 0017 §3,
  the half that makes the provenance ladder protect something rather than
  merely record it.
  - **A disposition resting on an `unavailable` lot is excluded from every
    total.** That lot was seeded at cutover market value so cash conservation
    would close and the position engine had a lot to relieve; the difference
    between that seed and the proceeds is the change since an arbitrary date
    wearing the units of a gain. It is reported separately with **proceeds
    only** — basis and gain are `null`, never zero, because a zero is read as a
    figure — and the year is marked `is_complete: false`. The same treatment
    `valuation_snapshot.is_complete` gives a snapshot built from a position
    that could not be priced.
  - **Everything reported is labelled.** A per-disposition "Basis from" column,
    a per-rung breakdown that sums exactly to the reported basis, and the share
    of reported basis that is not this portfolio's own arithmetic. The share is
    measured on **cost basis** and not on gain, deliberately: the basis is the
    approximate input, and a proportion of a signed total near zero misleads
    more than it informs. `null` when nothing was reported, `0` when everything
    was exact — different claims.
  - `RealizedGain` carries `basis_source`, joined from the lot at read time
    rather than duplicated onto `realized_gain`. It travels **with the gain**
    for the reason the flow classification travels with the flow: a report
    holding the number but not its provenance has to go back for the second
    one, and the one that gets skipped is always the provenance.
  - `schemas/tax-1.0.json` requires `is_complete`, `basis_provenance` and
    `unreportable`, and requires the excluded rows' `cost_basis` and `gain` to
    be **null** — so a consumer cannot receive an incomplete report shaped like
    a whole one.
  - Not implemented, and stated rather than stubbed: §2b's `report_issue` row.
    Report issuance is its own feature (`PORT-GIPS-J01`/`J02`) and nothing
    writes that table yet; the incompleteness is carried in the output instead.
  - 22 tests.

- **`pt import broker --until DATE`**, so a history with corporate actions is
  imported in segments: extract through the day before a split or a
  conversion, commit, record the action with its typed command, and continue
  `--incremental`. Rows left for a later segment are counted in the report.
- **The optional third document: a realized gain and loss report at lot
  level.** `[documents.realized]` in `source.toml`. For every lot the
  custodian closed since the cutover it states the acquisition date and the
  cost, so a cutover block disposed of after the cutover is seeded
  `custodian_asserted` with the custodian's own basis rather than
  `unavailable` with none (ADR 0017 §2b, now supplied), and a block whose
  post-cutover sales the report attributes entirely to later purchases is
  proved untouched rather than assumed consumed under FIFO. A report that
  does not cover what the history disposed of is named in a finding and not
  used. The seed row now carries the block's earliest acquisition date where
  the custodian states one (the snapshot's open date, or the report's).
- **Fund capital-gain distributions.** `TransactionType.CAPITAL_GAIN_LT` and
  `CAPITAL_GAIN_ST`: income for flow purposes (never external,
  `PORT-GIPS-B02`), and the character is the type, because a distribution
  summed into dividends is a wrong number in a taxable account's tax year.
  Either may carry reinvested units, as a reinvested dividend does.
  `pt income capital-gain SYMBOL --term long|short`, and the batch carries
  both. Closes the open item in `docs/broker-import.md` §10.

- **`pt ca convert SYMBOL --to NEW --units N -a ACCOUNT`** — a share-class
  conversion, a fund merger, a stock-for-stock exchange the custodian reports
  as one incoming row. Every open lot becomes one new lot carrying exactly its
  basis, its acquisition date, its holding period and its provenance rung;
  nothing is realised. The units received are what the custodian stated, in
  total, allocated across the old lots in proportion, so the exchange ratio is
  derived from the two counts and never assumed. Recorded as a `merger_stock`
  ledger row plus a `merger` reference row, and reproduced by `pt rebuild`.

### Schema

- **`holdings-2.0`** supersedes `holdings-1.0` for `pt holdings --format json`.
  - **`total_market_value` is null** when any line cannot be valued, and so
    is every row's `weight`. The schema enforces both.
  - **New required fields:** `valued_market_value`, `is_complete`, `unvalued`,
    `excluded_operating_cash`, `grouped_by`, `stale_instruments` and
    `staleness_tolerance_days`.
  - **New row roles:** `accrued_interest` and `accrued_dividend` (and
    `margin_loan` for an account holding operating cash).
  - **The output names its schema** in `$schema`.
- **`schema_version` 11 → 12**, migration `0012_bond_accrued_interest`
  (ADR 0041, accepted by the owner). It adds one nullable column,
  `transaction.accrued_interest`: the interest accrued to settlement that a
  bond trade pays or receives, signed like cash. The column is additive, with
  no rebuild, and the append-only triggers bind it as they bind every column.
  `pt migrate` applies it; no existing row changes.
- **`schema_version` 10 → 11**, migration `0011_wash_sales` (ADR 0037).
  - `lot_disposition` and `realized_gain` are recreated empty for
    `pt migrate` to rebuild. The gain gains `wash_sale_disallowed`, the
    Form 8949 code W adjustment, and the disposition's `wash_sale_deferred`
    now holds what its name says.
  - A new derived table, `wash_sale`, records each pairing.
  - A new reference table, `instrument_equivalence`, records the pairs
    declared substantially identical. `pt export` carries it.
  - Valuation snapshots are kept.
- **`schema_version` 9 → 10**, migration `0010_lot_lineage_keys` (ADR 0036).
  `lot` is recreated with `lot_key`, a lot's lineage (`NOT NULL UNIQUE`), and
  derived state is cleared for `pt migrate` to rebuild. Valuation snapshots
  are kept. New reference table `lot_designation` records what each
  designation written before schema 10 meant, by key; a pending row is
  decided once, and triggers refuse every other change and every delete.
  `pt export` carries it. `pt migrate` now records those meanings and ends
  with a rebuild.
- **`schema_version` 8 → 9**, migration `0009_config_row_corrections`
  (ADR 0025). A rebuild of `tax_rate_schedule` and `return_policy`
  (ADR 0019) that adds `corrects_rate_id` and `corrects_policy_id`. Each
  table's `UNIQUE` date constraint becomes a partial unique index over
  originals, plus one letting each row be corrected once, and a trigger keeps
  a correction to its row's account and date. Every row and id is kept.
- **`schema_version` 7 → 8**, migration `0008_price_acceptance` (ADR 0031).
  Additive: `statement_position`, the custodian's stated quantity and market
  value per account, date and instrument; and `price_acceptance`, a reason for
  one disagreement with the figures it accepted. Neither is derived; `pt
  rebuild` leaves both alone and `pt export` carries both.
- **`schema_version` 6 → 7**, migration `0007_no_market_price` (ADR 0028).
  Additive: `instrument.has_market_price`, default 1, with a `CHECK`. Every
  existing instrument stays quoted.
- **`schema_version` 5 → 6**, migration `0006_position_label` (ADR 0027). A
  rebuild of `"transaction"` (ADR 0019) that admits `txn_type =
  'position_label'` and adds `label`, with `CHECK`s binding both to that type:
  a label names a position by the transaction that opened it, and names no
  instrument, moves no quantity and no cash. All 34 existing columns are copied,
  by name; tested on a v5 file in which every column carries a value. Not
  reversible, like every rebuild: restore the backup `pt migrate` takes.
- **`schema_version` 4 → 5**, migration `0005_position_regroup` (ADR 0023). A
  rebuild of `"transaction"` (ADR 0019) that admits `txn_type =
  'position_regroup'` and adds `strategy_type`, with `CHECK`s binding both to
  that type: a regroup names an instrument, moves no quantity and no cash, and
  only a regroup carries a strategy. All 33 existing columns are copied, by
  name; tested on a v4 file with every column set. Not reversible, like every
  rebuild: restore the backup `pt migrate` takes.
- **`schema_version` 3 → 4**, migration `0004_capital_gain_distributions`.
  A rebuild of `"transaction"` (ADR 0019) that changes only the `txn_type`
  CHECK, admitting `capital_gain_lt` and `capital_gain_st`. Every row is
  preserved and nothing else moves.

### Changed

- **One version, written once** (ADR 0049).
  - **`__version__` in `src/portable_core/__init__.py`** is now the only
    literal. Before, it was written in five places: `pyproject.toml`, three
    packages and the C++ extension.
  - **`pt`, `pert`, `po` and `risky` re-export it.** `pyproject.toml` reads it
    through scikit-build-core's regex provider, and `cpp/CMakeLists.txt` reads
    it for the extension.
  - **`po --version` and `risky --version` answer** instead of printing their
    help.
- **`examples/sample.port` is stamped `0.0.0+sample`**, in
  `meta.portable_version` and in each migration's `applied_by`, instead of
  the version that built it. A release no longer rewrites the committed file
  (ADR 0049 §5). `migrations.initialise` takes `applied_by` for it.
- **`PORT-GIPS-C04` no longer refuses an MWR for more than one sign change
  in its flows** (ADR 0046 §3). It refuses one whose rate cannot be shown to
  be the only one: compounded at the rate found, the balance goes negative
  before the end.
  - **Why.** A sign change bounds the number of rates but does not count
    them. Every withdrawal followed by a later deposit adds two, so the old
    rule refused nearly every real portfolio.
  - **The test** now refuses a three-rate series shaped like a portfolio,
    naming the withdrawal responsible. A two-rate series is refused by the
    solver, since it cannot be bracketed. Interleaved flows with a single
    rate must be measured.

- **`pert` measures a return only with prices at most five days old**, whatever
  `staleness_tolerance_days` a snapshot was built under (ADR 0044 §1).
  - **Before**, raising the tolerance made `pt value` build complete
    snapshots on months-old prices, and `pert` measured returns on them,
    unmarked. One `.port` file also gave different returns on machines
    configured differently.
  - **Now** such a day is refused with `PT-E-PRICE-STALE`, naming the
    price's age, the five days and the configured tolerance.
  - **The statement-line check** ADR 0031 makes in `pert` uses five days too.
  - **Unchanged for most files.** A file valued at the default tolerance,
    five, cannot hold such a price, so nothing changes for it. `pt value`
    and `pt holdings` keep reading the configuration.
- **JSON and CSV refuse an annualized return under a year, as `table` and
  `markdown` always did** (`PORT-GIPS-B07`). They render a `ReturnValue`
  without going through `render_return`, so they skipped its guard. Nothing
  annualized before `pert periods`, so nothing changes.
- **A command can keep its detail out of `table` and `markdown`**
  (`CommandResult.human_data`). `pert periods` does. Its JSON carries every
  row's disclosures, about 90 KB on the sample, and its table carries the
  rows and the footnotes a reader needs.
- **A track record is never read from a missing or stale snapshot.** A
  stretch that reads such a snapshot does not count as holding nothing,
  however its values sum. A zero there may be a missing value, and a false
  break would clip every row of a table to a record that never began. Any
  period over the stretch was already refused for the snapshot, so `pert twr`
  is unchanged.
- **A year is counted by anniversary, not as 365 days** (ADR 0045 §5,
  `PORT-GIPS-B07`). The formatter's guard let any period of 365 days or more
  be annualised. The period from the end of 2023-12-31 to the end of
  2024-12-30 is 365 days and one day short of a year, because 2024 has a 29
  February, so it would have passed. Nothing annualises yet, so no output
  changes.
  - The guard reads `portable_core.domain.periods.at_least_a_year`, the one
    test of a year wherever it is made.
  - A return period runs month end to month end: the end of February goes
    to the end of February.
  - The tax holding period keeps its own rule, calendar date to calendar
    date, and a test pins the difference.
- **`pt init` refuses a fiscal year end that is not the last day of a month**
  (ADR 0045 §2, `PORT-GIPS-A04`), with **`PT-E-FISCAL-YEAR-END`** and exit 2.
  It stored any string: `06-15`, `02-29` and `banana` were all accepted, and
  annual boundaries were to be derived from them.
  - `02-28` means the end of February in every year, leap or not.
  - A file created before this keeps what it has. `pert` checks a stored
    value when it first reads one, with `pert periods`.
- **`pt init`'s `--fiscal-year-end` help** says it must be a month end.
- **`pert twr` breaks a track record where nothing was held, and never links
  across the gap** (ADR 0045 §4, `PORT-GIPS-H06`). It skipped days with
  nothing held and nothing moving and linked straight across them (ADR 0040
  §4). That printed three wrong things:
  - two separate stints, one up 10% and one down 10%, as a single −1.00%;
  - 0.00% for a period in which nothing was held at all;
  - a return labelled as running two weeks past the day the account emptied.

  Now:
  - a period across the gap is refused with **`PT-E-RETURN-BREAK`**, naming
    where the record ended and where it began again;
  - one with nothing held is refused with **`PT-E-RETURN-NOTHING-HELD`**;
  - one that starts or ends in such days is moved to the record, and carries
    the requested dates beside the measured ones (`PORT-GIPS-H02`).

  The rule is the same for an account and for the portfolio, which holds
  nothing only when every account does. Nothing changes on the sample,
  whose accounts are never empty. `tests/integration/test_track_record_breaks.py`
  works each case by hand.
- **`pert twr` publishes `twr-2.0`**, the one major version ADR 0044 and
  ADR 0045 share. `twr-1.0.json` stays published for consumers pinned to
  it.
  - `period` gains `requested_end`, `nothing_held_before` and
    `nothing_held_after`.
  - Every return gains `is_estimated` and `data` gains `estimate`. Both are
    required, so a consumer reads them before ADR 0044's `--estimate` can
    set them. Until then they are `false` and `null`, which is true: nothing
    is estimated without the flag.
  - `subperiods.idle_days` is removed. A measured period no longer holds
    such a day.
  - The envelope's `as_of` is the requested end, as it was before an end
    could move.
- **A return marked estimated reads `ESTIMATED`** in `table` and `markdown`,
  wherever it is rendered (ADR 0044 §2). The formatter adds the word, so no
  call site can drop it. `--estimate` sets the mark (above).
- **Four `PORT-GIPS` requirements say more**, under ADR 0044 and ADR 0045,
  accepted 2026-11-23. Nothing computes differently yet; each line records
  an obligation the code takes on as the ADRs are built.
  - **`PORT-GIPS-A04`**: the fiscal year ends at a month end, and quarters
    step back from it.
  - **`PORT-GIPS-A09`**: a price carried forward mechanically is not the
    best approximation the provision allows. It enters a return only under
    `pert twr --estimate`, marked `ESTIMATED`.
  - **`PORT-GIPS-B07`**: the test counts a year by anniversary. The period
    from the end of 2023-12-31 to the end of 2024-12-30 is 365 days and one
    day short of a year, so the old parametrisation, which treated 365 days
    as always a year, was wrong.
  - **`PORT-GIPS-H06`**: the break applies to each account as well as the
    portfolio, and a return over days with nothing held is refused, never
    shown as 0%.
- **The time-weighted return is computed from one walk and its windows**
  (ADR 0045 §1). `walk` reads and checks a level's days once, and `window`
  gives the return over any stretch of them. `pert twr` is a walk over its
  period and that walk's one window, so no number, refusal or byte of
  output changes. Multi-period reporting will take every row from one walk,
  rather than repeating the snapshot check that is 86% of a run.
  `tests/integration/test_twr_windows.py` holds each window of one long walk
  to `pert twr` over the same dates alone, on 501 windows at three levels
  and on the sample. That portfolio is built to reach every refusal a window
  can meet. `snapshots.verify_between` is replaced by
  `snapshots.problems_between`, which keys each problem by account and day.
- **CI runs on Linux only** (ADR 0042, at the owner's request). The suite
  takes more than ten minutes a run, and it ran on Linux and Windows × three
  Pythons, with Catch2 on both. Every job is now `ubuntu-latest`; the Python
  matrix, the pure-Python job and the `check` gate stay. Windows-only breaks
  (PowerShell exit codes, cp1252 stdout, MSVC's `__cplusplus`) are no longer
  caught in CI. `tests/unit/test_ci_workflow.py` keeps its one-command rule
  for when Windows returns and no longer requires a Windows job to exist.

- **The suite runs in parallel** (pytest-xdist, `-n auto`). It spends 97% of
  its time in integration tests that start `pt` once per CLI call, on one
  core: 13m41s serially, 3m48s on four workers, every test passing.
  `make test`, `make coverage`, `make test-fast`, the pre-commit hook and CI
  all pass `-n auto`. Coverage is collected by pytest-cov, since
  `coverage run` measures only the controller process, which runs no tests.
  To debug one test under pdb, run pytest without `-n`.

- **CI no longer runs the same tests twice.** The test job re-ran the JSON
  Schema validation and the ledger-replay property as steps of their own
  after the full suite had run both; those steps are gone, and `make check`
  drops its matching `schemas` prerequisite (`make schemas` remains).
  Coverage is measured on Python 3.11 only: nothing in `src/` branches on
  the version, and tracing made the 3.12 job the slowest in the matrix. 3.12
  and 3.13 run the suite without it.

- **The pure-Python CI job runs the unit and property tests only** (ADR
  0043), in seconds rather than the 11m49s of its last full run. No
  production path computes through the native extension yet, so the
  integration tests run the same Python with it built or not, and the test
  matrix runs them. `tests/unit/test_layering.py` holds that premise: it
  fails when code outside `portable_core/native/` imports more than
  `HAVE_NATIVE`, `implementation()` or `build_info()` from it, and the job
  then runs the whole suite again.

- **Integration fixtures build each portfolio once and copy it.** Before
  every test, fixtures rebuilt the same portfolio through the CLI: 518 of
  the 756 seconds the integration tests took, four `pt` calls for
  `portfolio` and up to a dozen for the fixtures stacked on it. Each now
  builds a template once per module (per session for `portfolio`) and
  copies the file into each test: `make test` runs the suite in 1m46s on
  four workers, from 4m12s. A template is refused if a SQLite sidecar is left
  beside it or a stored value names the directory it was built in, the two
  ways a copy could differ from building in place. A stacked copy is refused
  unless `portfolio` is still the untouched base, since replacing the file
  would discard what another fixture wrote to it.
  `tests/integration/test_templates.py` compares a copy with an in-place
  build, row for row, apart from the wall-clock stamps. The full suite runs
  with `--dist loadfile`, which keeps a test file on one worker so each
  template is built once.

- **The sample's spinoff is recorded at fair market values the prices agree
  with.** The parent's was 48.00 against a split-adjusted price near 27, so
  the basis allocation and the market value disagreed. It is now 24.40, the
  ACME price on the ex-date; NEWCO's 12.00 is unchanged and is NEWCO's first
  price. NEWCO now receives 10.9% of the ACME basis, not 5.9%, and the
  sample's tax and P&L figures for both move accordingly.
- **The sample's reinvested dividends buy at the day's price**, not at a flat
  240.00 that left each new lot worth more or less than the dividend that
  bought it, a difference a return counted as gain or loss.

- **The v0.2 roadmap is reordered by what drives a decision** (project review,
  2026-11-12). After `pert twr`: reconcile it to the custodian, make the sample
  produce a return, decide an estimate tier, then period returns, benchmarks,
  money-weighted return, allocation drift, lot-level sale candidates, a cut-down
  set of risk figures, and a one-page summary. Attribution and position-level
  analysis move to v1.0; rebalancing trades move to v0.3 beside `po`.
  Composites, retirement-account rules and the open glossary gaps are closed as
  not planned. `CLAUDE.md` now says the tool is used for planning and
  cross-checking, not filing.

- **`PORT-GIPS-D01`'s acceptance tests say "for the sub-period it is charged
  in".** A fee a basis undoes leaves that sub-period's return unchanged, exactly;
  later sub-periods are measured on the capital actually left (ADR 0040 §8,
  amended). The data-model lines of `B05`, `D01` and `H08` no longer describe a
  `return_result` table: results are computed on demand (ADR 0040 §10).
- **BREAKING for a file that holds bonds:** a bond's quantity is now its
  face amount, and its price is read through its quote basis (ADR 0041). A
  bond entered under the old reading, as a number of bonds priced per bond
  under the default `percent_of_par`, values a hundredth of what it should,
  and its stored snapshots no longer re-derive; `pt validate` names them.
  Reverse such rows and enter them again at face. The owner's file holds no
  bonds.
- **`pt tax` reports wash sales (schema `tax-2.0`).**
  - Totals are the allowed gains: Schedule D's column (h).
  - Each disposition carries `wash_sale_disallowed` and `allowed_gain`.
  - `data.wash_sales` states what was detected, what was not, the total
    disallowed and the part disallowed permanently, and any pairings left
    for manual handling.
  - `excludes_wash_sales` is gone. The disclaimer now says precisely what is
    not detected.
  - `pt tax` became a group. With no subcommand it is still the report.
- **`pt pnl` counts a deferred loss once.** Its realized P&L adds back a loss
  a wash sale deferred into a replacement's basis, because that loss is now
  in the replacement's unrealized P&L. A loss lost to a sheltered
  replacement stays realized: it is a real loss.

- **Option lifecycle rows are recorded on the option** (ADR 0038).
  - `option_assignment`, `option_exercise` and `option_expiration` rows name
    the option, with contracts as their quantity and the strike as their
    price. An exercise was a `buy` of the stock before.
  - An assignment recorded on the underlying stock, the old shape, is
    refused by replay with `PT-E-OPTION-ROW-INVALID`, and `pt validate`
    reports it as unreplayable. It is to be reversed and entered again.
  - `pt option assign` and `pt option exercise` report `net_cash_effect`.
    For a put, assignment reports `strike_cost` and `stock_basis` in place
    of `strike_proceeds` and `total_proceeds`.
  - `pt option expire` refuses a date before the expiry, and reports each
    disposition it produced.
- **`pt cover` reports `short_proceeds_relieved` and `cost_basis`** in place of
  `cost_basis_relieved`. The relieved figure is what the short sale received,
  so calling it basis restated the inversion this release fixes.
- **`pt validate` checks two more things** (ADR 0038):
  - a short sale stored as paying cash, or a cover as receiving it;
  - an option still open after its expiry, which an unrecorded expiration
    leaves, and so does an exercise recorded before this release.

- **fafnir is read through `duk` alone** (ADR 0032, decided by the owner;
  completes ADR 0029). The ticker history and security master
  (`duk th`), corporate actions (`duk ca --exact`) and the trading calendar
  (`duk tc`) join prices (`duk ph --exact`): `portable` holds no SQL against
  fafnir and imports no database driver, and `test_layering.py`'s SQL rule no
  longer exempts the adapter. Each stretch of a ticker's history is named to
  `duk` by `sid:<security_id>` instead of ISIN, CUSIP or CIK, so a security
  with none of those -- dead issuers among them -- is now priced rather than
  refused, and two share classes under one CIK are no longer ambiguous;
  `provider_ref` reads `via=sid:…`. The rule deciding which security a ticker
  named on a day is unchanged. Corporate actions are exact decimal text end
  to end, as prices were.
- **A run reads every ticker's history in one `duk` call** (ADR 0032 §2).
  `price load`, `ca sync` and `instrument sync` tell the provider which tickers
  they will ask about (`MarketDataProvider.prefetch`, a hint the file and null
  providers ignore), and the fafnir adapter reads them all with one
  `duk th` -- in batches of 200 -- instead of one process per ticker. The
  answers are unchanged.
- **An empty answer from `duk` may be `[]`** as well as its older "No data
  found" sentence; both are read as nothing found (ADR 0032 §8).
- **`duk` finds the warehouse; `portable` reads no fafnir configuration**
  (ADR 0032 §6). `duk` reads `FAFNIR_DSN` and `~/.dukrc` itself.
  `fafnir_dsn` / `PORTABLE_FAFNIR_DSN` remain, as an override handed to
  `duk` as `FAFNIR_DSN`; `~/.fafnirrc`, which `duk` never read, is no longer
  consulted.
- **Every fafnir capability needs `duk`**: without it, `instrument sync`,
  `ca sync` and `price gaps` against fafnir are refused naming `duk`, as
  prices already were.
- **Source labels** for what fafnir supplies besides prices: an instrument
  looked up reads `fafnir:duk th` (was `fafnir:mart.v_security_profile`) and
  a calendar `fafnir:duk tc` (was `fafnir:ref.trading_calendar`). Prices keep
  `fafnir:duk ph`.

- **fafnir prices come through `duk`, and nothing reads `core`** (ADR 0029,
  decided by the owner; supersedes ADR 0006's price path). Over the owner's
  SSH tunnel the role is in `fafnir_app`, which cannot see fafnir's `core`
  schema, and every query the adapter made named it -- so `pt price load`,
  `pt instrument sync` and `pt ca sync` against fafnir could not have worked
  there. Prices are now `duk -S db ph <identifier> --close --json --exact`:
  raw, from the warehouse, named by ISIN, CUSIP or CIK so a reused ticker
  cannot answer for another issuer, and printed by duk as the warehouse's
  stored decimals, so no price passes through a float anywhere. That needs a
  duk with `--exact` (rtrimble13/fafnir#177); an older one is refused by
  name. Anything that is not exact decimal text is refused. Symbol history, the
  security master and corporate actions are read from `mart` views over the
  same DSN, which duk is given too. Corporate actions need
  `mart.v_corporate_action`, added by fafnir migration 0033
  (rtrimble13/fafnir#175); on a warehouse not yet migrated to it,
  `pt ca sync -S fafnir` says so. Prices are recorded with source
  `fafnir:duk ph`; `provider_ref` no longer carries the ingestion run, which
  `mart` does not expose.

- **`--dry-run` is the real write, rolled back** (ADR 0026, decided by the
  owner). Most commands returned before writing, so a dry run could not say
  that a back-dated entry would rebuild derived state or remove valuation
  snapshots, and it accepted what the real run refuses at write time: a tax
  rate that restates history, a duplicate `--ref`. Every mutating command now
  writes through `CommandContext.write()`, which under `--dry-run` is a
  savepoint in one transaction that is never committed. The result is the
  real result, marked `"dry_run": true`, with every warning the real run would
  give; a refusal is raised exactly as the real run raises it. A dry run no
  longer asks for confirmation. Commands that write files (`init`, `export`,
  `backup`, `migrate`) keep their own dry run.
- **`pt ca split`, `spinoff` and `convert` write in one transaction.** Each
  updated lots, opened positions and appended its ledger row in separate
  transactions, so a refusal partway through -- a duplicate `--ref` on the
  ledger row, say -- left the lots changed with no ledger row behind them.
- **`pt cash-flows` nets a reversed entry and its reversal out**, as snapshots
  do (ADR 0021, decided by the owner). It listed the ledger as booked: a
  reversed deposit appeared as +X on its own date and −X on the reversal's,
  and a reversal dated after `--to` left +X standing alone, while snapshots
  showed neither. The two series the return engine reads disagreed in timing,
  which is what a money-weighted return is sensitive to. A test now holds them
  equal. `pt activity` still lists both rows. `cash_flow.classify_reversal`,
  used only here, is removed.
- **Valuation snapshots are a class of their own: kept by `pt rebuild`, removed
  when a ledger write makes them stale, and checked by `pt validate`**
  (ADR 0024). They depend on the prices they recorded as well as the ledger, so
  a replay cannot produce them, and they are no longer part of the replay
  comparison. `pt validate` re-derives each one from the ledger as of its date,
  holding its recorded prices fixed. It also checks every recorded price
  against its price row, which is the `PORT-GIPS-A09` case of a final price
  replacing an estimate. When valuation problems are all it found, it exits 4
  with the new code `PT-E-SNAPSHOT-STALE`, and its remedy is `pt value`.
  `docs/gips-standard.md` `PORT-GIPS-A09` said `pt rebuild` revalued snapshots;
  it never did, and the text now says what does.
- **`pt price load` and `pt ca sync` default to what was held, when it was held**
  (ADR 0020 R2). They defaulted to every *active* instrument over the whole
  range -- loading what was never owned and leaving out every position since
  sold. With no symbols they now cover each instrument held in the range over
  the days it was held, read from the ledger, with a lead-in of the staleness
  tolerance before each held stretch; every request asks for the ticker the
  instrument carried on those days.
- **`ReplayEngine.rebuild()` no longer takes `until`.** It had no caller, and
  it answered "the ledger as booked through D" — with a reversal dated after D
  not yet netting its original out — which is not the state as of D
  (ADR 0021). Ask `ReplayEngine.walk` or `replay.state_on` instead.
- **A synthesized `external_ref` no longer depends on the row's position in
  the batch.** ADR 0012's ordinal is now counted among identical source rows
  rather than taken from the batch index, so the same custodian row gets the
  same reference in the initial extract and in every incremental one — which is
  what lets an overlapping export be recognised as an overlap rather than
  refused as a duplicate. References synthesized by the previous extract differ
  from these; no portfolio built from a real export exists yet, and a portfolio
  built from the example fixture should be re-extracted.

### Removed

- **Citations of the bootstrap prompt.** About fifty places, in code, tests,
  ADRs, `CLAUDE.md` and `docs/gips-standard.md`, cited
  `portable_bootstrap_prompt.md` by section. The file was never in the
  repository, so none of those citations could be checked. Each now cites the
  document in the repository that states the rule (a `CLAUDE.md` invariant or
  section, `docs/architecture.md`, `docs/market-data.md`, an ADR), or states
  it directly. No rule changed. The three comments in migration
  `0001_initial.sql` still cite it: a shipped migration's text is
  checksummed into every `.port` file, and ADR 0022 allows amending one only
  to fix a defect. `docs/schema.md` is generated from that file, so it keeps
  the same citations.

- **`psycopg`.** The `portable[fafnir]` extra installs nothing now, and is kept
  so that an existing install command still works. What fafnir needs is a
  `duk` with `th`, `ca` and `tc` (fafnir's release after 3.0.5).

### Fixed

- **`pt holdings` gave weights over part of the portfolio, and a total short of
  its market value.** It now values as a snapshot does, so its total is what
  `pt mark` gives for the same accounts.
  - **Weights over the priced part only.** A holding with a missing or stale
    price was left out of the total, so every other weight rose, and the
    column still summed to 100%. The sum of the rest was shown as
    `total_market_value`, and as a group's value under `--by`.
    - **Now** a line that cannot be valued leaves the total, every weight,
      and the value of any group holding it null, with `is_complete: false`.
    - **What could be valued** is `valued_market_value`, under its own name,
      and `unvalued` names each line and its error code.
  - **Accrued income left out** (`PORT-GIPS-A06`). A bond was valued at its
    clean price with none of its accrued interest, and declared dividends were
    missing. On the sample at 2025-12-31 the total was 819,411.48, against
    `pt mark`'s 819,681.51: the Treasury's 270.03 of accrued interest.
    - **Now** each is a line of its own, `accrued_interest` or
      `accrued_dividend`, beside what it accrues on, and grouped with it.
    - **The bond's own line stays clean**, so its unrealized gain is against
      a basis that holds no accrued interest (ADR 0041).
    - **A coupon the ledger does not record**, or interest that cannot be
      accrued, leaves the line null and the report incomplete, as it leaves
      the snapshot incomplete.
  - **Operating cash was counted.** It is shown, and now left out of the
    total and every weight, as the snapshot leaves it out (`PORT-GIPS-A07`),
    and is listed in `excluded_operating_cash`.
  - **An instrument nothing quotes** was shown unpriced. It is now held at
    zero, at level 5, as the snapshot holds it (ADR 0028).
  - **One statement of value.** The valuation is now `services/holdings.py`,
    and calls the snapshot's own functions: `price_holding`, and
    `snapshots.accrued_income`, which a behaviour-neutral refactor took out of
    `snapshots.build` so that both share it.

- **`pt pnl` valued unrealized P&L at a price however old.** It took the newest
  cached price on or before `--as-of` with no age check. A holding priced once,
  months earlier, added its gain at that price to the unrealized total, a
  plausible figure that nothing current supports, with no warning.
  - **Now** a price older than `staleness_tolerance_days` is treated as no
    price, the rule `pt value` applies (`PORT-GIPS-A09`). The holding is left
    out of `unrealized` and named in a warning with the price's date and age.
  - **In JSON**, it is listed under `stale_instruments` (symbol, price date,
    days old) beside `unpriced_instruments`, with the
    `staleness_tolerance_days` applied.
  - **The rule is stated once**, as `ValuationEngine.price_status`, which
    `price_holding` enforces and `pt pnl` now reads.
- **`pt holdings` valued a holding at a price however old, too.** It showed
  each row's price but no date. A stale price's market value went into the
  total and the weights.
  - **Now** such a row shows the price and, in a new **Priced** column, its
    date, with a null market value, unrealized gain and weight. It is left
    out of the total, as a missing price always was, and named in a warning.
  - **In JSON**, `stale_instruments` and `staleness_tolerance_days` sit beside
    `total_market_value`, and each row carries `price_date`. `holdings-1.0`
    allows both, so the schema is unchanged.

- **`PT-E-PRICE-STALE` and `docs/market-data.md` named a `--staleness-tolerance`
  flag that does not exist.** Both now name `staleness_tolerance_days` in
  configuration, and say that `pert` measures with five days whatever it is.
- **`pert twr --format csv` wrote Python dict reprs in its return cells.**
  `{'value': '0.0151...', 'method': 'twr', ...}` is not even JSON, and a
  spreadsheet could do nothing with it. A return in CSV is now its value at
  full precision, with ` SUPPLEMENTAL` or ` ESTIMATED` appended when it is
  either. The column header names its method and basis.
- **`--lots` was ignored on an account whose default relief is not
  spec-ID.** Lot selection reads a designation only under specific
  identification. So `pt sell XYZ --lots 2:50` on a FIFO account stored the
  designation and then relieved FIFO, and live state and replay agreed, so
  `pt validate` saw nothing. With lots at 50 and 60 and a sale of 50 at 70,
  the gain was 1,000.00 where the designation said 500.00. A designation now
  records `spec` on the row, as a batch row's `lots` always did, and `--lots`
  with another `--method` is refused (`PT-E-LOT-SELECTION-INVALID`). A row
  written before this fix still carries no method, so replay still relieves it
  by the account's default. In an account whose default is not spec-ID, any
  sale whose `pt trade show` has a `lot_selection` was relieved by the default,
  unless it was entered with `--method spec`. `pt trade correct` re-enters
  one with its designation.

- **`pert` accepts its global flags after the subcommand** (issue 63, part 1).
  `pert twr --as-of 2025-06-30` was refused with "No such option", though
  `CLAUDE.md` says every command takes the global flags anywhere, and the
  walkthrough says so too. The `argv` normaliser moves from `portable_pt` into
  `portable_core.cli.argv`. Each CLI passes it its own list of flags, and a
  test holds each list to the options that CLI's root actually declares, and
  tries every flag in both positions.

- **A bond was held in the role `long_stock`** (issue 63, part 2). The role
  enum always had `bond`; nothing assigned it, because a new leg's role was
  read from the trade alone. `leg_role_for` now reads the instrument, and all
  five places that open a leg ask it: an opening trade, and the new shares of
  a spinoff or a conversion, both as the command writes them and as replay
  rebuilds them. Every other role is unchanged, and a test pins each one.
  - **A file holding a bond fails `pt validate` until `pt rebuild`**, with
    `PT-E-REPLAY-MISMATCH` on `position_leg`. The role is derived state, and
    a replay now labels the leg differently from the stored row. `pt rebuild`
    relabels it and keeps the valuation snapshots (ADR 0024). No migration
    is needed, because the schema has allowed `bond` since 0001.
  - `examples/sample.port` is regenerated, and its Treasury note is a `bond`.

- **Nested figures printed as Python structures** (issue 63, part 3). Under
  its table, `pt tax` printed `basis_provenance`, `bonds` and `wash_sales` as
  Python dicts and lists. On a terminal, where the colour path renders, it
  printed `Decimal('15250.68')`. Markdown did the same, and so did an error's
  context, which is how `pt validate` listed its problems. One renderer,
  `formatters/nested.py`, now serves the three human formats and errors on
  stderr. Each structure prints as indented key and value lines
  (`docs/output-formats.md`).
  - Keys are sorted at every depth, as `--format json` sorts them. An empty
    list reads `(none)` and null reads `—`, so a wash-sale check that found
    nothing no longer looks the same as a missing figure.
  - A list of dates or symbols runs together, wrapped at a fixed width. On
    the sample, the 261 stale-price days of `pert twr` take 44 lines rather
    than one to a line.
  - **A return inside `data` goes through the return rules**
    (`PORT-GIPS-B07`, `PORT-GIPS-H04`). `pert twr` printed its `returns` as
    bare 34-digit fractions, and the guard against annualizing under a year
    never saw them. They now read `36.68% (TWR, net-of-fees)`.
  - The colour path escapes Rich markup in values and footnotes, so a
    bracket in a figure is printed rather than read as a style.
  - `--format json` and `--format csv` are unchanged.

- **`pt info --as-of` reported today's cash and open positions under a past
  date's label.** It read stored derived state, the defect ADR 0021 fixed in
  every other report. It now reads both as they stood on `--as-of`, and agrees
  with `pt holdings` for the same date. The transaction count and the last
  valuation date still describe the file, and the help says so.

- **A return of capital never reduced basis** (ADR 0039).
  - What happened: `pt income roc` recorded the cash, and replay stopped at
    the row because it carries no quantity. The engine function that
    reduces basis had no caller. 200.00 returned on shares bought for
    5,000.00 left the basis at 5,000.00, and the later sale's gain was
    200.00 too small.
  - What replay does now: it reduces the basis of the shares in the account
    before the ex-date, on the pay-date, with the total allocated by
    quantity. A lot's part beyond its basis is capital gain at the lot's
    own holding period.
  - What is refused: shares disposed of between the ex-date and the
    pay-date, and a return of capital with none held, with
    `PT-E-ROC-ENTITLEMENT`.
  - `pt income roc` takes `--ex-date`.
  - Any file with a return-of-capital row reports a replay mismatch until
    `pt rebuild`, which restates the later gains. The sample portfolio's VTI
    lots change accordingly.
  - `docs/broker-import.md` §9 said to record a reclassified distribution
    with `pt income roc` alone, which counts its cash twice when it was
    already a dividend. It now says to reverse the dividend first.
- **Short sales were booked as purchases** (ADR 0038). Cash was wrong on both
  trades:
  - `pt short` and imported short sales debited cash instead of receiving
    it, and covers credited cash instead of paying it.
  - A short lot's basis added the commission rather than deducting it.

  The gain was inverted: shorting 100 at 100.00 and covering at 80.00
  reported a short-term **loss** of 2,000.00 rather than a gain. A short
  position was also valued as an asset. Now:
  - a short sale receives its gross less costs;
  - the cover's disposition reports the short sale's credit as proceeds and
    the cover's cost as basis, which is Form 8949's shape;
  - a short leg is valued, held in `pt holdings` and `pt position list`, and
    reconciled as a negative quantity.

  A cover now relieves short lots only, and a sale long ones. A short sale
  against a long holding (a constructive sale, IRC §1259) and a buy against
  a short one are refused with `PT-E-POSITION-DIRECTION`. Every written
  option is a short sale and inherited all of this.
- **`pt rebuild` erased every option assignment, expiration and exercise**
  (ADR 0038). The commands derived their effects themselves, and replay had
  no branch for their rows, so `pt validate` failed straight after each one.
  After a covered call was assigned, a rebuild deleted 2,420.00 of long-term
  gain and reopened the 100 shares. Every back-dated entry, reversal and
  `--incremental` import rebuilds (ADR 0016). Each event is now one ledger row
  on the option, and replay derives the option's side and the stock's.
- **Exercising a call charged its premium to cash a second time and left it
  out of the stock's basis.** Assignment likewise credited the premium again.
  The premium entered cash when the option was opened; at the event, cash is
  the strike alone, and the premium is in the stock's basis or proceeds.
- **Exercising a long put bought stock.** It is now refused with
  `PT-E-OPTION-UNSUPPORTED`. Buying a put can restart the stock's holding
  period (IRC §1233(b)), and which case applies is not recorded. A written
  put's assignment, refused before by accident, now buys the stock at the
  strike with the premium deducted from its basis.
- **The sample portfolio's covered call never closed.** Its docstring said it
  was assigned, but no row recorded it, and it stayed open past its 2024-01-19
  expiry. The generator now records it expiring worthless, which is what
  AAPL's close below the strike that day means.
- **The `portable` command failed with `ModuleNotFoundError` on every run.**
  `pyproject.toml` has declared `portable = "portable_core.cli.portable_cmd:main"`
  since the scaffold, and the module never existed, so every install created
  a command that crashed the first time it ran. The command is planned, not
  dropped: it is where `portable config show` goes (`docs/architecture.md`
  §6, issue #38). So it is now a stub like `pert`, `po` and `risky`: it says
  it is not built, links the issue, writes nothing to stdout and exits 1. A
  unit test now imports every `[project.scripts]` target and checks it is
  callable, so a command declared with nothing behind it fails CI rather
  than its first user.

- **On Windows, a command whose output held a character outside cp1252
  crashed after doing its work.** Python encodes stdout in the console's code
  page once it is a pipe or a file: a redirect, `| jq`, an agent, a test
  harness. `pt ca convert` (whose title is `FUNDI → FUNDR`), `pt import
  broker` (`unpaired → …` rule labels) and `pt lot show` (`Basis Δ`) raised
  `UnicodeEncodeError` in every format, JSON included, because the envelope
  carries the table title. A mutating command had already committed, so the
  crash also hid what it wrote. Characters cp1252 does have came out as
  different bytes: `—`, the null placeholder, was `0x97` on Windows and
  UTF-8 elsewhere, so output depended on the locale (invariant 6). `pt` now
  sets stdout and stderr to UTF-8 at its entry point, for every character
  and every format, whatever `PYTHONIOENCODING` says. JSON bytes are the
  same on every platform; line endings stay the platform's. `errors="replace"`
  was rejected because it rewrites JSON data silently, and an ASCII fallback
  because it covers only the characters on its list and never a custodian's
  instrument names.

- **CI reported the Windows test jobs as passing while tests failed.** The
  step ran `coverage run -m pytest` and then `coverage report`, and on
  Windows a step runs in PowerShell, which reports only its last command's
  exit code: "4 failed, 1115 passed" went green. Each step in the test job
  now runs one command, the dependency install included, which had the same
  shape. `tests/unit/test_ci_workflow.py` fails any Windows-capable step
  that runs more than one command, unless it sets `shell: bash`.

- **Table and CSV output never showed a command's warnings.** Not even a dry
  run's `DRY RUN: nothing was written to the portfolio.`, so in the default
  format a dry run and the real write looked the same; nor rebuild notices,
  snapshot removals, or `pt migrate`'s pending designations. Each warning is
  now written to stderr as a `warning: ...` line, from the one place every
  result is written, so stdout still carries only the result. JSON keeps
  them in the envelope and Markdown in its section, as before. `--quiet`
  suppresses them.

- **On Windows, `make docs` truncated `docs/schema.md`.** The recipe
  redirected the generator's stdout into the file, and Python encodes a
  redirected stdout in the ANSI code page, cp1252. The generator wrote each
  `—` as byte `0x97`, then raised `UnicodeEncodeError` at the first `─`,
  which cp1252 lacks, leaving a file cut short after its first 1,755 bytes.
  A schema whose comments held only characters cp1252 has would have exited
  0 and written cp1252 bytes. The generator now encodes the reference as
  UTF-8 with LF line endings itself, so stdout and the new `--out PATH`
  carry the same bytes whatever the code page. `make docs` uses `--out`,
  because a redirect empties the file before Python starts and `--out` opens
  it only once the document is complete. The generator cannot use `pt`'s
  stream set-up, because `portable_core.schema` may not import
  `portable_core.cli`. `tests/integration/test_schema_reference.py` runs it
  under `PYTHONIOENCODING=cp1252` and holds both outputs to the committed
  file. A DDL comment edited without `make docs` now fails that test too.

- **A spec-ID sale could be moved onto a different lot by a later entry,
  silently** (ADR 0036). A sale recorded its designated lots by lot id, and
  every rebuild renumbers lots. A back-dated buy turned a designated 500.00
  loss into a 500.00 gain; reversing an unrelated earlier buy made it a
  1,500.00 loss. No error was raised, and `pt validate` could not see it,
  because stored state and replay read the ids the same way. Every
  back-dated import, reversal and `--incremental` update that sorts before
  an existing row rebuilds, and broker import designates every sale the
  custodian's lot report covers. A sale now records each lot by its lineage
  key, the transaction that opened it, or the corporate action and parent
  that derived it, which `pt lot list` shows. `pt sell --lots` still takes
  ids, or keys as `@key:qty`. Old sales keep their text. `pt migrate` replays
  the rows that existed when each was written to recover which lots its ids
  named then, and records it where today's reading agrees. Where it does not,
  or cannot be established (a batch import that interleaved with later-dated
  rows), the sale is refused with `PT-E-LOT-DESIGNATION-UNRESOLVED` until
  `pt lot designation resolve` decides it; `pt lot designation list
  --pending` shows the gain under each reading. `pt ca spinoff` now gives
  the spun lots and position the spinoff's transaction, as replay always
  did, so `pt validate` no longer fails after one. `pt trade show` reports a
  row's designation.

- **`make fixtures` gave a different `examples/sample.port` on every run**
  (ADR 0035). The generator pinned `created_at` on ledger rows only. Every
  other write stamped the wall clock: the policy, account, instrument,
  tax-rate, corporate-action and price rows, and each migration's
  `applied_at`. Stamps are now read from a clock handed to `Repositories` and
  to the migration runner, defaulting to the wall clock. The generator hands
  over a fixed one, so two runs produce the same bytes. The services and `pt`
  commands that stamped ledger rows themselves now read the same clock.
  `examples/sample.port` is regenerated, and only its stamps changed. The
  generator also zeroes freed space (`PRAGMA secure_delete`). Ubuntu's SQLite
  does that by default and other builds do not, and the stale bytes left
  behind made the same rows differ in 24 pages between them. New tests hold
  every stamp to the generator's, two builds to one another byte for byte,
  and the committed file to a fresh build, row for row and byte for byte.
  Only the header field naming the SQLite library that wrote the file is set
  aside, so the comparison runs on every platform.

- **An account re-cased between exports re-identified every overlapping row**
  (ADR 0033). A synthesized `external_ref` hashed the account cell verbatim,
  so an export that wrote `BROKERAGE` where the last one wrote `Brokerage` --
  the case `[account_aliases]` exists for -- gave every row already in the
  ledger a new reference, and `--incremental` appended the whole overlap a
  second time with nothing at commit to refuse it. The account cell now enters
  the identity spelled as the portfolio spells it. A row whose cell already
  read as the portfolio's name keeps the reference it had.
- **A JSON price, action or benchmark file lost digits past a float's
  precision.** `FileProvider` parsed JSON numbers as floats and then took
  their text: `150.12345678901234567` was stored as `150.12345678901235`.
  Numbers are now read as decimals from their text (`CLAUDE.md` invariant 1).
- **A price file's `source` column was documented as recorded and was
  ignored.** It is now the price's `provider_ref`.

- **Commands left the portfolio open.** No command closed the connection it
  opened. A process exiting closes it, so nothing failed on Python 3.11 or
  3.12, but Python 3.13 reports it as a `ResourceWarning`, which the suite
  treats as an error, and on Windows an open handle keeps the file locked.
  Every command now closes what it opened, whether it succeeded or failed;
  so do `pt init` and `pt import` on an error, and a file refused as too old.
  The test helpers that leaked are fixed too, and CI now runs Python 3.13.
- **A file that is not a database reached the user as an unexpected error.**
  `open_portfolio` caught only `OperationalError`, and SQLite reports "file is
  not a database" as its base class. It is now `PT-E-PORTFOLIO-CORRUPT`,
  exit 3, with the handle closed.
- **A tax rate dated before a recorded sale did not change the sale's
  estimated tax** (ADR 0025). The schedule was stored and the estimate was
  not, so `pt tax` went on reporting tax at the old rate, with no warning,
  until something else rebuilt. A return policy did the same to the
  large-flow flags of stored snapshots. Both commands now refuse such a row
  with `PT-E-RESTATES-HISTORY`, naming the figures and the change.
  `--restate` records it and restates them in the same transaction: tax by
  replaying the ledger, snapshots by deriving them again with the prices they
  recorded. A second row for a date that already has one is refused by name;
  it was an unexpected `IntegrityError`.
- **Every valued portfolio failed `pt validate`, and the remedy it named deleted
  the valuation history** (ADR 0024). Validate compared `valuation_snapshot`
  with a replay of the ledger, which produces none, and exited 4 with
  `PT-E-REPLAY-MISMATCH`. `pt rebuild`, and every back-dated append, import or
  reversal, which rebuild, deleted every snapshot of every account. A valued
  portfolio now validates, and a rebuild keeps its snapshots.
- **Valuing the days before a stored snapshot left its beginning value
  behind.** A snapshot valued alone begins from zero, having no day before.
  Backfilling the days before it gave it one, and `pt validate` then reported
  the stale beginning value. `pt value` now derives the stored snapshot on the
  day after the range again, with the prices it recorded, and says so
  (ADR 0024).
- **An entry dated on or before a stored snapshot left that snapshot wrong.** A
  deposit dated after the ledger's last row but before a valuation date was
  applied incrementally, and the snapshot kept the cash it had before.
  `TransactionRepository.append` now removes every snapshot the row changes:
  the accounts it touches, from its date onward, and for a reversal from the
  date of the entry it reverses. The command says which snapshots it removed
  and gives the `pt value` command that restores them. A dry-run
  `pt import batch`, which rehearses the commit, says what it would remove.
  Other accounts, and earlier dates, are kept. A position regroup removes
  nothing.
- **Valuing a day a second time could file its price set and flows under
  another snapshot.** `save_snapshot` took the snapshot's id from `lastrowid`
  after an upsert. On the update path, SQLite leaves that at the previous
  insert on the connection, usually another snapshot's price or flow row. The
  snapshot then either overwrote that one's record or failed with a
  foreign-key error. `pt price set` had the same defect and reported another
  row's id when it replaced a price. Both now look the id up by the key they
  upserted on. Run `pt validate` once on a file valued before this change: it
  names any snapshot affected.
- **A rebuild undid every position grouping** (ADR 0023). `pt position group`
  edited derived state directly, so the next rebuild -- any back-dated import,
  reversal or `--incremental` update -- split a covered call back into a stock
  and a short call, and `pt validate` failed the moment a grouping was made. A
  regroup is now a `position_regroup` row in the ledger, replayed like a trade,
  checked against the state on its own date before it is written, and undone
  with `pt trade reverse`. `pt position ungroup` is new.
- **`pt buy --position N` was recorded and ignored**, and wrote a derived
  position id -- which a rebuild renumbers -- into the ledger. It now records
  the trade and a regroup row together, naming the position by the transaction
  that opened it. `--new-position`, also accepted and ignored, is honoured when
  the trade opens a new position anyway and refused when the account already
  holds the instrument (one instrument in two positions in one account is not
  modelled).
- **An older `.port` file was read as if it were current.** A file at an earlier
  schema version failed on the first column it lacked, reported as an
  unexpected error. It is now refused with `PT-E-SCHEMA-TOO-OLD` (exit 3), which
  was defined and never raised, until `pt migrate` -- which takes a backup --
  brings it up to date.
- **Two stocks grouped by hand were labelled `single`.** Strategy inference
  named any set of legs sharing one role `single`; two or more legs sharing a
  role are now `custom`.
- **fafnir priced a range from the security its ticker named on the last day.**
  `FafnirProvider.eod_prices` and `corporate_actions` resolved the ticker once,
  as of the range's end, so across a reused ticker every earlier date came back
  with another issuer's bars (ADR 0020 R5). A range now resolves through
  `core.symbol_xref` segment by segment, and a day the ticker named nothing is
  refused by name. The non-point-in-time fallback to `primary_symbol` is gone,
  `lookup_security` requires its date (it defaulted to `date.today()`), and
  fafnir's `asset_type = 'other'` is refused rather than called an equity.
- **`risk_free_rate(on)` labelled the live curve with any date asked**, parsed it
  through binary floats, and looked tenors up under names the curve does not use
  (`3M` as `month3m`). It now reads the row observed on that date or refuses,
  naming the nearest earlier observation, and parses straight to `Decimal`.
- **Provider commands turned an outage into success.** `pt price load`,
  `pt ca sync` and `pt instrument sync` caught every exception per symbol and
  exited 0, so an unreachable warehouse "succeeded" with an empty table. A
  symbol with no data is still a warning; a provider that cannot be reached is
  exit 5, and so is a run that loaded nothing at all.
- **`--offline` was accepted and ignored** (issue #39). The configured provider
  is no longer built under `--offline`; fetching commands are refused at once
  with `PT-E-OFFLINE-CACHE-MISS`, and `pt info` reports `offline`.
- **`pt instrument sync` titled its output "Hydrated from …" and wrote nothing**
  (invariant 10). It is now a comparison: each instrument ever held, looked up as
  of the last day it was held under the ticker it carried then, with every field
  the provider states differently listed. It still writes nothing, and says so.
- **Migration 0004 could not upgrade a portfolio holding an in-kind
  transfer** (ADR 0022). Its rebuild of `"transaction"` copied the column list
  from 0003, which predates 0003's own four columns (`original_basis`,
  `original_acquired_date`, `basis_source`, `basis_assumption`). So the copy
  wrote `NULL` into a `transfer_in`'s `basis_source`, the `CHECK` refused it,
  and the file stayed at v3. That covers every portfolio seeded by
  `pt import broker` or `pt transfer in`. Nothing was lost anywhere: only a
  `transfer_in` carries those columns, so no file that did upgrade had a value
  in them. 0004 is amended in place. The text that first shipped is kept as a
  test fixture, a test applies both texts and finds the same schema and the
  same rows, and its checksum is still accepted, so v4 files keep passing
  `pt validate`.
- **A rebuild migration could lose an index unnoticed.** The runner compared
  triggers across a rebuild but not indexes; it now refuses a rebuild that does
  not restore every explicitly created index (ADR 0019's open item).
- **`docs/schema.md` described every version of a rebuilt table.** It listed
  the v1 ledger, two `transaction_new` tables, two `lot` tables, an index 0002
  dropped, and not the unique index 0002 created, and it rendered wrapped
  `CHECK`s as `CHECK (`. `make docs` now describes the schema the migrations
  produce, and a test holds it to a migrated file.
- **`examples/sample.port` was still at schema 3**; regenerated at 4.
- **A report for a past date read today's book** (ADR 0021). `pt value`,
  `pt mark`, and `pt holdings` / `pt pnl` / `pt lot list` under `--as-of` read
  *current* positions, lots and cash and labelled them with the earlier date.
  So `pt value --date 2024-06-30` priced positions bought in 2025 at 2024
  prices, added today's cash balance, and stored the result as a **complete**
  snapshot: the substrate the return engine reads. It went unnoticed only
  because old prices were missing, and ADR 0020 sets out to load them. State
  as of a date is now one forward replay of the ledger in a savepoint that is
  rolled back (`ReplayEngine.walk`), skipped when nothing is dated after that
  date. **Snapshots of past dates written before this fix are wrong wherever a
  later ledger row exists: re-run `pt value` over the range.**
- **A transfer's receiving account recorded no inflow** (ADR 0007,
  `PORT-GIPS-B02`). At account level a transfer is two flows, `-amount` for the
  source and `+amount` for the destination, but `classify` answers only for
  the row's own account, which is the source, and nothing produced the
  destination's half. So the receiving account's snapshot showed its cash
  rising with no external flow, and its account-level return counted the
  transfer as investment gain: 20,000 into a 50,000 account read as +40% on
  the day. `pt cash-flows --level account` omitted the same half.
  `cash_flow.classify_for_account` now answers for either side, and
  `classify_reversal` takes the side too, so reversing a transfer reverses
  both halves. Portfolio level is unchanged: still no flow at all.
- **A reversed entry left a phantom flow in the snapshot.** Snapshot flows
  counted a reversed deposit on its own date while replay, and so snapshot
  value, had netted it out. That is a contribution that never reached market
  value. Flows now come from the same reversal-netted rows as value, defined
  once in `replay.effective_ledger`. `pt cash-flows` still lists the reversed
  entry and its reversal on their own dates; ADR 0021 records that as open,
  to be settled before the money-weighted return consumes either series.
- **Two in-kind transfers on one date collided.** `record_transfer_in` and
  `record_transfer_out` set `seq = 0` where every other write path assigns it
  from the ledger, so the second transfer on a given day failed
  `UNIQUE (trade_date, seq)`. Seeding a cutover puts dozens on a single date —
  the case the transaction type exists for — so this would have broken on first
  real use. Found by a smoke test, not by the suite.
- **`machine()` did not recurse.** Only a top-level `Decimal` became a string,
  so any command putting a nested structure in `data` raised `Object of type
  Decimal is not JSON serializable`. Call sites had begun hand-stringifying
  around it, which is worse than it looks: `str(Decimal("1E+2"))` is `"1E+2"`
  where the canonical form is `"100"` — the exact trap ADR 0005 names and
  `formatters.quantity` already documents. Fixed in the formatter, once, and
  the workarounds in `pt import reconstruct` removed.
- **The human `data` block rendered nested values as reprs**, printing
  `Decimal('6000.00')` to somebody reading a terminal. It now goes through the
  same presentation path as everything else.

### Schema

- **`schema_version` 2 → 3**, migration `0003_in_kind_transfers_and_basis_source`.
  **The first migration that rebuilds a table** ([ADR 0019](docs/adr/0019-migrations-that-rebuild-a-table.md)).
  - **`transfer_in` / `transfer_out`** on `txn_type`, plus `original_basis`,
    `original_acquired_date`, `basis_source` and `basis_assumption` on
    `"transaction"` — bound by `CHECK` to those two types (ADR 0015).
  - **`lot.basis_source NOT NULL`, no default** (ADR 0017). No writer can add a
    lot without answering where the basis came from; a default would defeat the
    column. `lot` is dropped and recreated rather than altered, because it is
    derived state and SQLite cannot add a `NOT NULL` column with no default
    anyway. A migrated file has no lots until `pt rebuild` — reported by
    `pt validate`, not silent.
  - **Why a rebuild at all, measured rather than asserted.** SQLite cannot
    alter a `CHECK` constraint, and the obvious statement of the problem is
    wrong: the tables holding foreign keys into the ledger — `lot`, `position`,
    `realized_gain` — are all derived, so a migration can clear them first. The
    actual blocker is the ledger's **self-references**, `related_txn_id` and
    `reverses_txn_id`, which are ledger data and cannot be cleared. With the
    rebuild marker removed, 0003's own SQL succeeds on a file with no
    reversals and fails with `FOREIGN KEY constraint failed` on one with a
    single reversal. That asymmetry is the worst shape a bug can have — green
    on the fixture and on every new file, broken on the owner's real portfolio
    — and there is a test pinning it.
  - Migrations declare a rebuild with a `-- portable:rebuild` marker inside the
    checksummed text, so one cannot be quietly promoted after being applied.
    Rebuild mode sets `PRAGMA foreign_keys = OFF` **outside** the transaction
    (it is a documented no-op inside one, which is why the runner had to change
    first) and restores it in a `finally` — connection state left off would
    make every later write on that connection skip referential integrity.
  - The enforcement switched off is **reinstated, not skipped**:
    `PRAGMA foreign_key_check` runs inside the transaction before commit, and
    the trigger inventory is compared across the rebuild. A file that lost
    `trg_transaction_no_update` would look entirely fine and no longer be
    append-only, and no test of the migration's *data* would catch it.

### Added

- **In-kind transfers: `pt transfer in` / `pt transfer out`** (ADR 0015).
  Securities crossing the portfolio boundary without being bought or sold — an
  account funded in kind from a previous custodian, a gift of stock, a position
  that predates every available record.
  - **Two numbers travel on the row and must not be conflated.** `--value` is
    the market value on the transfer date: the flow amount (`PORT-GIPS-C02`).
    `--basis` is what the owner paid at the delivering custodian: the tax
    number. Swap them and neither error announces itself — value as basis makes
    every future sale report the gain since the transfer, and basis as value
    makes the period's return wrong by the entire unrealized gain.
  - **The holding period is preserved, not restarted.** `--acquired` becomes
    the lot's open date and holding-period start: a change of custodian is not
    a disposition, and restarting it would convert long-term gains into
    short-term ones on the next sale.
  - **No cash moves.** That is the whole argument for a transaction type rather
    than a back-dated `buy`, which would invent an outflow and then need an
    invented deposit to fund it — an external cash flow, which is how a track
    record gets silently rewritten (ADR 0007).
  - `classify` gains an arm: **`EXTERNAL` and in-kind at *both* levels**, unlike
    `transfer`, which is external at account level and no flow at all at
    portfolio level. ADR 0015's opening-day exception needs the account and the
    return engine, so it is stated in the code and implemented nowhere rather
    than half-implemented (invariant 10).
  - `transfer out` takes `--method` and `--lots`, because which lots leave is
    the same question a sale asks. Found by a test: the seeded account defaults
    to spec-ID and the command had no way to answer it.
  - `BasisSource` refusals with `PT-E-BASIS-SOURCE-INVALID`: a transferred
    lot's basis can never be `derived`; `unavailable` carries no figure and is
    refused one; the three approximate rungs must state their assumption; an
    acquisition date after the transfer is impossible.
  - 50 tests.

### Added

- **The cutover reconstruction, and `pt import reconstruct`** — the opening
  position set derived by rolling a custodian's history back from its dated
  snapshot (ADR 0017). `src/portable_core/services/reconstruction.py`.
  - **Quantities come back exactly** — arithmetic on numbers the custodian
    stated, nothing assumed. Cash rolls back the same way and is reported per
    account, because it is the reconciliation anchor's other half: quantities
    that reconcile and cash that does not is the signature of a sign error or a
    dropped row.
  - **The basis ladder.** One formula serves the top two rungs: the custodian's
    present basis is `surviving_block * unit_cost + cost of surviving
    additions`, so the unit cost is what is left when the additions come out,
    divided by what survives. Untouched since the cutover →
    `reconstructed`; partly consumed → `estimated` under an assumed FIFO
    relief, recorded as an assumption on every lot it touches.
  - **A block with no anchor gets no number.** Today's basis constrains the
    block only through what survives of it, so a block fully consumed — or a
    position liquidated entirely — has no equation to solve under FIFO or any
    other method. Those are `unavailable` with a **null** basis, not a zero and
    not a plausible figure: null says the evidence supports no number, zero
    would claim a basis of nothing. Seeding them at cutover market value is a
    later step and is explicitly not a basis claim (ADR 0017 §2b).
  - **The roll-back is also the completeness check.** A position that rolls back
    below zero proves the history is missing an event — usually a corporate
    action — which is what makes that gap *detectable* rather than something to
    take on trust. Reported by instrument, and distinguished from the sub-share
    residue that comes of a custodian stating transaction and holding
    quantities to different precisions.
  - **Dispositions inside the first year after the cutover are enumerated, not
    counted** (ADR 0017 §4). Beyond a year the character is certain whatever the
    seeded date says; inside it the seeded date is the block's *earliest*
    acquisition and biases toward long-term, which is the wrong direction to be
    relaxed about.
  - `BasisSource` in `domain/enums.py`; `schemas/import-reconstruct-1.0.json`
    published and validated in CI. Every position, its basis source and the
    assumption behind it are carried in `data`, not only in the rendered table:
    a consumer reading `--format json` must be able to see *which* position
    rests on which rung, and the ladder's caveats are an envelope field for the
    same reason the performance disclaimer is one.
  - 34 tests (546 in the suite). Nothing is written to a portfolio.

### Changed

- **`HoldingRecord` and `TransactionRecord` move to
  `portable_core.domain.import_records`** from `portable_core.importers`. ADR
  0018 §5 has the reconstruction, the batch builder and the reconciler
  operating on these with no knowledge of adapters — so a service importing its
  input type from `importers` had the dependency the wrong way round. They
  re-export from `portable_core.importers` unchanged.
- **`portable_core.importers` gains a layering rule**, which it had never had:
  `domain`, `errors`, `decimals` and itself. That gap is why nothing caught the
  reversed dependency until a service tripped over it. An adapter that could
  reach a repository would be able to write, and the point of the three-stage
  pipeline (ADR 0012) is that extraction cannot.

### Added

- **The generic tabular adapter, and `pt import inspect`** — a custodian whose
  exports are plain tabular files is now two TOML mapping files and a fixture,
  with no Python (ADR 0018). `src/portable_core/importers/`.
  - **Two documents are required and nothing else is** — a holdings snapshot
    carrying cash, and a transaction history. Everything beyond them is a
    declared capability. Cash on the snapshot is required rather than optional
    because cash reconciliation is the only check that catches a sign error, a
    dropped row or a double-counted transfer; an account whose custodian
    genuinely reports no cash line is listed in `allow_missing_cash`, so the
    exception is on the record rather than silent.
  - **A capability is declared on validated data, not on a present column.**
    Six named checks — `populated`, `unique`, `matches`,
    `not_before_trade_date`, `history_since`, `activity_covers` — run over the
    parsed rows, and a capability is declared only if its check passes. The
    reference custodian's settlement column, most of whose populated cells
    precede their own trade dates, is the case this exists for.
  - **A withheld capability's data is not read.** Not merely unreported: if
    `settlement_date` fails its check the records carry no settlement dates,
    rather than carrying the dates that failed. A capability that labels data
    which flows through anyway is a comment, not a safeguard.
  - **`activity_map.toml` has no default arm.** An activity string the map does
    not name stops the import and quotes the row. Everything wrong with a
    mapping is refused when the file *loads* — two rules for one string, a fee
    with no `fee_class` (`PORT-GIPS-D01`), a skip with no reason, an unknown
    type or check name — because a map is reviewed once and used for every row
    after.
  - **Sign conventions are declared per activity**, then normalised to one
    canonical convention: positive is cash in, negative is out. Custodians are
    not consistent even with themselves, and taking an amount column at face
    value is how a sign error gets in.
  - **A date pattern must carry a whole date.** `%Y-%m` parses without
    complaint and silently returns the first of the month; a round-trip check
    at load refuses it, along with bogus directives that would otherwise not
    surface until six thousand rows into an import.
  - Spreadsheets are refused by name with the remedy. The runtime dependencies
    stay Typer and Rich; a workbook parser for a file the custodian also emits
    as CSV is a large dependency for no capability (invariant 10).
  - `pt import inspect <directory>` reads both documents and reports the
    capability set with **what each absence costs**, before anything is
    written. `schemas/import-inspect-1.0.json` published and validated in CI.
  - `examples/importers/example-brokerage/` — a worked example, exercised by
    the suite so it cannot drift from the code.
  - 71 tests.

### Fixed

- **The error-code registry had never been tested, and had drifted.**
  `errors/kinds.py` said `tests/unit/test_errors.py` asserted its codes were
  unique; that file did not exist. `PT-E-WITHHOLDING-INVALID`,
  `PT-E-DUPLICATE-REF` and `PT-E-MIGRATION-BLOCKED` were raised in production
  and absent from `ERROR_CODES`, so `pt introspect` under-reported the failures
  a consumer has to handle. All three are published, `tests/unit/
  test_error_codes.py` now asserts every declared constant appears — reading
  the module source, so a constant added to the file and forgotten in the tuple
  fails — and the docstring names a file that exists.

### Schema

- **`schema_version` 1 → 2**, migration `0002_external_ref_unique`.
  `UNIQUE (account_id, external_ref)` on `transaction`, where a reference is
  present, replacing the non-unique lookup index it supersedes.
  - **Scoped per account, not globally.** `pt ca split --ref X` with no
    `--account` writes one ledger row per holding account, all naming one
    corporate action; global uniqueness would refuse a correct command and force
    invented suffixes. Imported rows are unaffected either way — ADR 0012's
    synthesized key already hashes the account in.
  - **Partial.** A row with no reference is the ordinary hand-entered case and
    stays unconstrained.
  - **`source` is deliberately not part of the key.** A hand-entered row and an
    imported row claiming one reference in one account *should* collide: that is
    exactly the case where somebody typed in a transaction the importer is about
    to add again.
  - `TransactionRepository.append` refuses a duplicate with
    `PT-E-DUPLICATE-REF`, naming the transaction that already holds it. Being in
    `append` rather than a service is what covers the corporate-action and
    options commands, which build their rows directly — before this they
    surfaced the raw `IntegrityError` as `PT-E-GENERIC: unexpected error … this
    is a bug`, at exit 1, for what is a user-fixable duplicate.
    `TradingService.check_external_ref` runs the same check earlier so
    `--dry-run` refuses rather than planning a trade that could never commit.
  - `pt import` scans an export's ledger before its first insert, so a payload
    carrying duplicates leaves no half-written file behind.

### Fixed

- **Migrations can state a data precondition**, checked before the transaction
  opens. A migration is pure SQL and cannot branch, so a constraint added over
  existing data either applies or fails with whatever SQLite says — and
  `_apply`'s remedy, *restore the backup*, would reproduce the same data and the
  same failure. For the one operation that can lose a ledger that is not good
  enough. 0002's precondition names every offending `(account, reference,
  transaction ids)` group and a remedy that works.
- **`meta.schema_version` is updated by a migration.** It is a required key that
  `pt validate` checks and `pt export` carries, and nothing had ever updated it —
  which never showed, because 0001 was the only migration there had ever been.
  Every upgraded file would otherwise have reported forever the version it was
  created at.

### Added

- **The import batch format, and `pt import batch`** — the reviewable artifact
  between extracting a custodian's export and committing it (ADR 0012).
  - `schemas/import-batch-1.0.json`, published and validated in CI. The first
    schema here that describes an **input**, so it does not extend the output
    envelope. A test asserts that anything the runtime loader accepts also
    validates against it; the loader checks by hand because `jsonschema` is a
    development dependency and a hand-written check can name the row index, the
    field and the remedy — which a batch under human review needs.
  - **A row states what happened, not what follows from it.** No
    `net_cash_effect` in a batch: the cash effect, the lot relief and the tax
    are derived through the same services a typed command uses, so an
    unclassified fee, a sale with no matching lot, a duplicate reference and an
    unknown instrument are refused for an import exactly as at the keyboard.
    Committed rows carry `source = 'import'`.
  - **Version 1 carries trades, cash and income** — the types with a service
    behind them. Corporate actions and the options lifecycle are refused by
    name rather than half-supported (`CLAUDE.md` invariant 10): they need
    position context a typed command gathers, and an importer deriving basis by
    a second, unreviewed route is the failure that avoids.
  - Rows are appended in **trade-date order** whatever order the file lists
    them in — a sale's relief has to see the purchase earlier in the same batch
    — then the ledger is replayed once (ADR 0016), because a historical batch is
    back-dated relative to whatever the file already holds.
  - **`--dry-run` is the real commit, rolled back.** Checking each row against
    the state before the batch would refuse a batch that commits perfectly well.
    A first attempt did exactly that and was caught in a smoke test; running it
    for real inside `scratch_transaction` is the only dry run that answers the
    question asked.
  - **Source documents are hash-checked** where they sit next to the batch: a
    review approves particular rows against a particular export. A file that
    cannot be found is reported rather than refused, so "verified" and "not
    checked" stay distinct.
  - Rows are reported grouped by `(action, rule)`, because a review is per rule
    and a thousand-row batch read one row at a time is not reviewed.
  - 38 tests.

### Changed

- **`pt import` is a noun with verbs** (ADR 0012). The export round trip moves
  from `pt import <file>` to `pt import portfolio <file>`, alongside the new
  `pt import batch <file>`. A breaking change to a v0.1 command, taken now
  because the surface ADR 0012 designed needs the noun.

### Added

- **`pt reconcile` compares per account, and compares cash** — the last of the
  `v0.2` import prerequisites, and the acceptance criterion every other one
  exists to serve (`docs/broker-import.md` §9).
  - **Per account.** It previously summed every account into one namespace when
    `--account` was omitted, so two accounts holding the same fund reconciled as
    a total: an overstatement in one cancelled an understatement in the other
    and the line balanced. There is a test for exactly that.
  - **Cash.** It previously compared quantities only, which passes on a sign
    error, a dropped row, and a double-counted transfer — every failure that
    leaves the share counts right and the money wrong. A cash line is now
    rendered for every account even when the statement is silent, because
    "they agree" and "nobody checked" must not look the same. A margin loan
    nets against cash, as a statement presents it.
  - **Cash equivalents are cash.** A custodian reports its sweep as a position
    and `portable` holds it as cash, so the statement's sweep lines fold into
    its cash figure before comparison (ADR 0013). This is the one place that
    decision has to be undone, and doing it here keeps it out of the ledger.
  - **Identifiers.** A line may be stated by `symbol`, `cusip` or `isin`. New
    `InstrumentRepository.find` is `resolve` for a caller whose job is to report
    what does not match, so one unknown line no longer abandons the comparison;
    ambiguity still raises, since two instruments answering to one identifier is
    a question only a person can settle.
  - **Refusals** rather than guesses: a line that cannot be attributed to an
    account when several are in scope, a statement naming an account not being
    reconciled, cash stated both by `--cash` and by a file row, and `--as-of`,
    which reconcile cannot honour because there is no as-of position query —
    accepting it would answer a question nobody asked.
  - The comparison moved to `services/reconciliation.py`; the command parses and
    renders. 21 tests.

- **Provenance and withholding on every ledger write** — the first three of the
  `v0.2` import prerequisites (`docs/broker-import.md` §10). No schema change:
  every column involved already existed and had no way to be set.
  - `TradeIntent.source`, `record_cash(source=)` and `record_income(source=)`
    carry where a row came from. The CLI still defaults to `manual`; the point is
    that an importer can now say `import`, so a figure is traceable to the
    document that produced it (`PORT-GIPS-J03`).
  - `--ref` on **all twenty** ledger-writing commands, up from three. Defined
    once as `RefOpt` in `commands/_shared.py`. Each of those commands writes at
    most one row per account per invocation, so a single `--ref` stays
    unambiguous under the `(account_id, external_ref)` uniqueness still to come.
  - `TradingService.record_income` — new, and the home for the withholding
    arithmetic that was previously absent and would otherwise have landed in a
    CLI module. `gross_amount` stays the income the instrument paid and
    `net_cash_effect` is what actually landed, because a report needs both: the
    return is earned on the gross and the cash balance moved by the net.
    Reclaimable and non-reclaimable withholding are stored separately, since
    reclaimable is accrued while non-reclaimable reduces return
    (`PORT-GIPS-A06`) and one combined figure cannot answer both.
  - `--withheld` and `--reclaimable` on `pt income dividend` and `pt income
    coupon`. Deliberately **not** on `pt income roc`: a return of capital is not
    income, so withholding against one is a different event needing its own
    reasoning rather than a shared flag.
  - `PT-E-WITHHOLDING-INVALID` refuses a split that cannot be true — negative
    withholding, withholding above the gross (the likeliest real mistake, passing
    the net as `--amount`), or a reclaimable portion above what was withheld,
    which would accrue a receivable that does not exist.
  - `pt trade show` reports `source`, `taxes_withheld` and
    `withholding_reclaimable`, so the new facts are readable rather than merely
    stored.
  - 25 tests: `tests/unit/test_income_and_provenance.py` and
    `tests/integration/test_provenance_cli.py`.

- Repository scaffolding: `pyproject.toml` (scikit-build-core), pinned
  `requirements*.txt` plus `constraints.txt`, `Makefile`, pre-commit hooks, and
  `scripts/bootstrap.{sh,ps1}` for Linux and Windows.
- **Both project lint rules**, before there was any prose to police:
  - `no-float-in-money-paths` — flags float literals, `float` annotations and
    casts in `src/`, and `REAL`/`FLOAT`/`DOUBLE`/`NUMERIC` SQL column types.
    `NUMERIC` is included deliberately: SQLite's affinity silently stores it as
    `REAL`. A `# no-float: allow` marker requires a stated reason and has **no
    effect at all** inside a money-critical package.
  - `no-GIPS-compliance-language` (`PORT-GIPS-J05`) — allow-lists exactly three
    things: `docs/gips-standard.md`, the approved disclaimer wherever it
    appears, and a line carrying `gips-lint: allow`.
- `portable_core.disclaimer` — the single approved form of words, with the
  wrapping constraint that keeps it recognisable to the lint rule that protects
  it.
- C++ scaffolding: CMake + pybind11 + Catch2 matching `rtrimble13/po`'s
  conventions, a `portable_native` proof-of-concept module, and the
  native/Python fallback dispatch with differential tests.
- Stub CLIs for `pert`, `po`, and `risky` that print what they will do and exit
  non-zero. No function returns a plausible default.
- CI: lint/types/project rules, the suite across Linux and Windows × Python
  3.11/3.12, a pure-Python job proving `PORTABLE_BUILD_NATIVE=OFF` still works,
  and the C++ build with Catch2 on both platforms.
- Documentation: `docs/architecture.md`, `docs/domain-model.md`, and eleven
  ADRs covering the open design decisions.
- `docs/broker-import.md` — the design for turning custodian exports into ledger
  rows: the three-stage pipeline, the canonical batch format, the activity and
  instrument maps as reviewed data files, the refusal list, and reconciliation as
  the acceptance criterion. **Design only; nothing is implemented.**
- Five ADRs for the decisions that design rests on:
  - **0012** — import is a staged pipeline with a reviewable batch file between
    extraction and commit, because the ledger is append-only and the cheap place to
    catch a bad row is before it is written.
  - **0013** — a cash sweep vehicle is cash. Its transfer rows are discarded at
    import (a third of the sample export), its income is income on the cash
    balance, and `account.sweep_instrument_id` is dropped rather than left as a
    column no code reads.
  - **0014** — an adviser fee billed to one account and settled from another is a
    `transfer` plus a `fee`, never two fees; an unpaired settlement to an account
    outside the portfolio is a `withdrawal`, never a fee.
  - **0015** — `transfer_in` / `transfer_out` for securities crossing the portfolio
    boundary, carrying the lot's original basis and acquisition date separately
    from the market value that forms the flow. This is how a position acquired
    before the ledger begins enters it without inventing a cash flow.
  - **0016** — a back-dated append forces a full rebuild in the same transaction,
    and `pt validate` digests stored derived state *before* rebuilding so that it
    compares stored against replayed rather than one rebuild against another.
  - **0017** — the opening position set is reconstructed by rolling the
    transaction export backwards from the dated holdings snapshot, and every lot
    carries a `basis_source` (`derived` · `reconstructed` · `estimated` ·
    `custodian_asserted`), `NOT NULL` with no default, which `pt tax` and
    `pt pnl` disclose. Written after it was established that no further broker
    report is obtainable: it **amends ADR 0015**, whose flat refusal on averaged
    basis would, on that evidence, have declined to build the portfolio at all
    rather than declining to guess. The rule is now that approximation is
    permitted and concealment is not. The relief-method assumption is FIFO, and
    the ADR records how little any such assumption reaches: of 70 positions held
    at the sample cutover, 38 are exactly reconstructed, FIFO anchors 6 more, and
    26 have no surviving remainder to anchor against and so get
    `basis_source = 'unavailable'`. Those are excluded from every `pt tax` total
    and reported separately with the year marked incomplete, rather than shown as
    a gain measured from an arbitrary date.
  - **0018** — the generalisation. Any import requires exactly two documents: a
    holdings snapshot carrying cash, and a transaction history. Everything else —
    cost basis, acquisition dates, lot detail, transaction identifiers, symbols,
    settlement dates, a flows report, history reaching inception — is an
    `ImportCapability` the adapter declares, mirroring `providers.Capability`, and
    its absence is a refusal that names the missing input rather than a quiet
    degradation. A capability is declared only on **validated** data: a column is
    not a capability, and a custodian emitting a settlement-date column full of
    impossible dates has not supplied settlement dates. Adapters are two TOML
    mapping files plus a fixture, with Python reserved for data that needs logic a
    mapping cannot express; ADRs 0013 and 0014 are re-scoped accordingly, and
    `account.sweep_instrument_id` becomes a declared *set* of cash-equivalent
    identifiers, since one nullable column does not survive an account that sweeps
    to two vehicles.

### Fixed

- **A back-dated ledger append left derived state disagreeing with the ledger**
  (ADR 0016, now implemented). `ReplayEngine.apply_transaction` derives against
  state as it currently stands, which equals a replay only when the appended row
  sorts last; a back-dated entry sorted ahead of rows already applied and so
  consumed the wrong lots. Reproduced with a three-transaction portfolio whose
  realized gain — and the tax estimated on it — changed on the next `pt rebuild`.

  Every live append now goes through `ReplayEngine.apply_or_rebuild`, which
  rebuilds in the same database transaction when the row does not sort last, and
  says so: `rebuilt` in the result payload and a warning, because a back-dated
  entry re-deriving the book can change a figure already reported.

- **`pt validate` could not detect that divergence** — the failure `CLAUDE.md`
  invariant 3 exists to make detectable. It called `rebuild()` twice and compared
  the two, but `rebuild()` drops derived state before re-deriving it, so the
  stored state was destroyed before anything could be compared against it. The
  command measured idempotence, and reported a clean file on a book that was
  demonstrably wrong.

  It now digests **stored** state first, replays inside a transaction that is
  always rolled back, and compares — so it detects the divergence, names the
  tables that differ, exits 4 with `PT-E-REPLAY-MISMATCH`, and leaves the file
  byte-identical. Idempotence is kept as a separate check with its own message.
  A command that repaired what it was asked to inspect would report a break and
  then, on a second run, a clean file, with nothing to show which was true.

- **`pt validate` discarded the ledger rows a replay could not apply.**
  `ReplayEngine.rebuild` collects one message per such row and keeps going, so
  that a single pass surfaces every problem; its docstring has always said
  `pt validate` is what turns those into a non-zero exit, and `validate` threw
  them away. A row that produces no derived state is a real invariant break —
  derived state is then not a function of the *whole* ledger — and cash
  conservation does not reliably catch it, because `apply_transaction` moves
  cash before it does the position work.

  `validate` now reports each as a problem under `unreplayable` and exits 4.
  `pt rebuild` still renders the same facts as warnings and still succeeds: it
  rebuilds and reports, `validate` judges. `ReplayResult.warnings` documents
  both audiences at the point it is defined.

- **The derived-state digest was blind to relationships.** It excluded every
  column whose name ended in `_id`, which dropped the surrogate keys a rebuild
  legitimately reassigns and also `account_id` and `instrument_id` — so a lot's
  quantity and basis were hashed and *which instrument it belonged to* was not.
  Foreign keys are now resolved to their natural keys (account name, instrument
  symbol) and hashed; surrogate keys stay excluded; `txn_id` is hashed as it
  stands, since the ledger is never rebuilt.

### Added

- `Repositories.transactions.count_after` — how many ledger rows sort after a
  given `(trade_date, seq)`. Zero is the only case in which incremental
  derivation equals a replay.
- `persistence.connection.scratch_transaction` — a transaction that always rolls
  back, for a command that must rewrite derived state to answer a question about
  it and leave the file untouched.
- `services.replay.derived_state_digests` — the digest per derived table, so a
  mismatch can name what differs rather than reporting "something".
- `services.trading.CommitResult` — `TradingService.commit` now returns the
  stored transaction *and* whether committing it rebuilt.
- `tests/unit/test_replay_ordering.py` and
  `tests/integration/test_validate_replay.py` — 18 tests, each of which fails
  without the corresponding part of the fix, including the ADR's reproduction
  asserted as the realized gain a person would read, and the split between
  `pt rebuild` reporting an unreplayable row and `pt validate` failing on it.

### Changed

- `CLAUDE.md` invariant 11 carries `gips-lint: allow` markers on the three lines
  that name the prohibited phrases in order to forbid them. This is the case the
  marker exists for, and `CLAUDE.md` says so itself.
- `docs/roadmap.md` — broker import pulled forward from v1.0 to the head of v0.2,
  ahead of the return engine, because there is nothing to compute a return on
  until the real portfolio is loaded.
- `docs/broker-import.md` — reworked once it was established that no further
  broker report is available. Reporting inception becomes the transaction
  export's first date rather than the date the accounts were funded; the
  capital-flows export contributes no ledger rows and becomes `portfolio_event`
  documentation plus a cross-check; §4 records what the reconstruction recovers
  exactly (position quantities, and about 83% of pre-cutover cost basis) and what
  it can only estimate. Then restructured to lead with the custodian-neutral
  contract — required documents, capabilities, canonical records, the adapter
  contract, the reconstruction, refusals, acceptance — with the reference
  custodian moved into a worked example that declares four of the nine
  capabilities and notes, per trap, which ones generalise.

## [0.1.0] — never published

Never tagged or released. 0.2.0, the first release (ADR 0049), contains it.

Initial release: `portable_core`, the `.port` format, and `pt`.

### Core

- **Domain model** — portfolios, accounts, positions that span instruments,
  lots, and an append-only transaction ledger. Frozen dataclasses with a
  runtime guard that rejects a `float` in any money field.
- **Schema**, 30 tables, including all ten `PORT-GIPS` §5.1 objects in the first
  version rather than retrofitted. `UPDATE` and `DELETE` on `transaction` abort
  by trigger; a fee with a `NULL` `fee_class` is rejected;
  `benchmark.return_type` is `NOT NULL` with no default.
- **Decimal boundary** — canonical `TEXT` storage, one arithmetic context, and
  largest-remainder allocation so a split total never loses a cent.
- **Services** — `LotEngine` (six relief methods), `PositionEngine`,
  `TaxEngine`, `CorporateActionEngine`, `ValuationEngine`, `ReplayEngine`, and
  cash-flow classification as one level-aware function.
- **Formatters** — `table`, `json`, `markdown`, `csv`, with the two return rules
  (`PORT-GIPS-B07`, `H04`) enforced where no call site can bypass them.
- **Providers** — `FafnirProvider` (unadjusted prices only, no benchmark
  capability), `FileProvider`, `NullProvider`, with capability protocols so a
  partial provider's gaps are visible.
- **Config** — five layers with provenance and secret redaction.
- **Errors** — 38 stable codes and seven exit codes.

### `pt`

Portfolio, account, instrument, trading, cash, income, corporate action,
options-lifecycle, pricing, valuation, position, lot, policy, reporting, query
and introspect commands. Global flags work before *or* after the subcommand.

### Documentation

`architecture.md`, `domain-model.md`, `tax-methodology.md`, `port-format.md`,
`schema.md` (generated), `market-data.md`, `output-formats.md`, `roadmap.md`,
eleven ADRs, and a worked `examples/walkthrough.md` whose every command was run
and whose output was checked.

### Known gaps

Tracked as issues, not hidden: wash-sale detection (v0.2, P0), several planned
`pt` commands (issue #38), and `--offline` not yet enforced in the provider
path.
