# Roadmap

What exists, what is coming, and in which milestone. Every item below has, or
will have, a GitHub issue; the labels are `area:core`, `area:pt`, `area:pert`,
`area:po`, `area:risky`, `area:cpp`, `area:data`, `area:docs`.

---

Milestones name stages of this roadmap. They are not version numbers. Every
merge that changes what ships is a release (ADR 0049), so `portable` 0.2.0
shipped long before milestone v0.2 was done, and the two will not line up.

## v0.1 — core + `pt` · **built**

`portable_core`, the `.port` format, and a production-usable `pt`.

- The domain model: portfolios, accounts, positions spanning instruments, lots,
  the append-only ledger.
- All six relief methods, the corporate-action engine, the tax engine, the
  valuation engine, and cash-flow classification.
- Four output formats, published JSON Schemas, layered configuration, the
  `PortableError` hierarchy.
- Three market data providers, with a price cache carrying full provenance.
- C++ scaffolding proven end to end, with the pure-Python fallback contract.
- Both project lint rules, and CI: across Linux and Windows at v0.1, on Linux
  only since [ADR 0042](adr/0042-ci-runs-linux-only.md).

---

## v0.2 — onboarding, then `pert`

**Three items block everything else in this milestone**, in this order:

1. **`PORT-GIPS-J05`** — the compliance-language lint. *Landed in v0.1.*
2. **`PORT-GIPS-D01`** — the `fee_class` schema change. *Landed in v0.1.*
3. **`PORT-GIPS-B02`** — cash-flow classification in one service function,
   audited against the matrix. *Landed in v0.1.*

All three were pulled forward into v0.1 precisely because retrofitting them
after returns exist would mean restating every published number.

**Then broker import, ahead of the return engine.** Pulled forward from v1.0 for
the plainest of reasons: there is nothing to compute a return on until the real
portfolio is in the file, and a return engine validated only against generated
fixtures has been validated against the easy case. Designed in
`docs/broker-import.md`; decided in ADRs 0012–0015.

0. **The replay defect** ([ADR 0016](adr/0016-out-of-order-appends-and-validation.md))
   — *done*. A back-dated append left derived state disagreeing with the ledger,
   and `pt validate` could not see it because it rebuilt before it compared. Every
   live append now goes through `apply_or_rebuild`, and `pt validate` compares
   stored state against a replay in a rolled-back transaction.
1. **Import prerequisites** — *done*. `source` on every write path; `--ref` on
   all twenty ledger-writing commands; a `taxes_withheld` path with the
   reclaimable split and its refusals; schema **0002**, `UNIQUE (account_id,
   external_ref)` with `PT-E-DUPLICATE-REF` on every writer and a migration
   precondition that names the offending rows; and `pt reconcile` comparing per
   account and including cash, resolving by symbol, CUSIP or ISIN.
2. **The batch format** — *done*. `schemas/import-batch-1.0.json` published and
   implemented, `pt import batch` with a dry run that is the real commit rolled
   back, source-document hash checking, and refusal by name for the transaction
   types a batch cannot carry in version 1.
3. **In-kind transfers** ([ADR 0015](adr/0015-in-kind-transfers-and-opening-positions.md))
   — *done*. `transfer_in` / `transfer_out` in schema **0003**, so a position
   that predates the ledger enters it without inventing the cash flow that
   would rewrite the track record. `pt transfer in` / `pt transfer out`. Two
   numbers travel on the row and are kept apart by construction: the market
   value on the transfer date, which is the flow, and the delivering
   custodian's basis and acquisition date, which are what the tax engine uses.
   Getting the migration there needed
   [ADR 0019](adr/0019-migrations-that-rebuild-a-table.md) first — SQLite
   cannot alter a `CHECK` constraint, so a new `txn_type` value means
   rebuilding the ledger table.
3a. **Cutover reconstruction** ([ADR 0017](adr/0017-cutover-reconstruction-and-basis-provenance.md))
   — *done*. `pt import reconstruct` derives the opening position set and each
   block's basis provenance; `lot.basis_source` is `NOT NULL` with no default;
   `pt import broker` turns the reconstruction into a batch of `transfer_in`
   rows, the cash held at the cutover, and the history after it; and `pt tax`
   and `pt pnl` mark every reported figure with the rung it rests on, state the
   share of reported basis that is not this portfolio's own arithmetic, and
   **exclude an `unavailable` disposition from every total**, listing it
   separately with proceeds only and marking the year incomplete. **The
   pipeline runs end to end and reconciles to the custodian's own snapshot** —
   `docs/broker-import.md` §9, which is the only thing standing behind the
   reconstruction. The `report_issue` row of §2b is not planned: report
   issuance (`PORT-GIPS-J01`/`J02`) is out of scope
   ([ADR 0064](adr/0064-the-standard-binds-what-changes-a-number.md)).
4. **The generic tabular adapter** ([ADR 0018](adr/0018-minimum-broker-dataset.md))
   — *done*. Two required documents (a holdings snapshot with cash, and a
   transaction history), everything beyond them a declared capability whose
   absence is a named refusal rather than a quiet degradation. A custodian with
   plain tabular exports is two TOML mapping files and a fixture, no Python;
   `pt import inspect` reads them and reports the capability set with what each
   absence costs. Six named checks earn a capability, and a capability that
   fails its check does not merely go unreported — the data behind it is not
   read.
4a. **The grammar the first custodian needed** — *done*. Measured against the
   reference custodian's traps, the mapping files could not express four of
   them without Python: transaction rows carrying names rather than symbols, one
   activity word naming several events, sweep bookkeeping that had to be dropped
   by a rule which could not also swallow a real movement, and both legs of an
   internal transfer reported once per account. Each is general, so each became
   grammar (`docs/broker-import.md` §6): a crosswalk, a note key, a
   cash-equivalent whitelist, and a pairing rule. Alongside them, the two
   things a periodic update needs: rows already in the ledger are skipped at
   extract and shown as such, and `pt import broker --incremental` extends an
   account rather than seeding it twice.
4b. **The maintenance loop, and the skill that runs it** — *done*. A sale
   the custodian's lot report covers relieves exactly the lots it names
   (`lots` on the batch row); `pt reconcile --realized` ties every
   disposition to that report per sale; `scripts/xlsx_to_csv.py` opens a
   spreadsheet export at the CSV boundary; and
   `.claude/skills/broker-import/SKILL.md` is the runbook an agent follows
   with the owner — authoring the mapping files by interview, importing in
   segments around corporate actions, updating `--incremental`, and
   explaining every break before accepting. No custodian-specific Python
   anywhere.
5. **The first custodian**, as an instance of that adapter, accepted on
   reconciliation rather than on parser tests — *done*: the William Blair
   adapter, three accounts, four years of history, positions and cash
   reconciled and realized gains tied per sale. **A second custodian is the
   only real test of item 4** — the first one always fits.

Then, **historical price import**
([ADR 0020](adr/0020-historical-price-import.md), accepted in part): a price on
every instrument ever held, for every account-day since inception. Nothing below
computes a return until that history is priced and reconciled. The owner has
decided the source (fafnir through `duk`, files for the rest, ADR 0032) and,
for now, the benchmark (cash at 0%, ADR 0030). The warehouse exists, and `duk`
reaches it from the owner's machine over an SSH tunnel. Issue 58 answered what
it carries on the real portfolio: most of the funds held, not all, and its fund
NAVs can lag its equities; the rest are priced from files
([docs/reconciliation-rehearsal.md](reconciliation-rehearsal.md#the-real-run-issue-58-closed-2026-12-02)).

Then:

1. **Daily time-weighted return engine** — *done*: `pert twr`. Chain-linked sub-period returns from
   `valuation_snapshot`, Modified Dietz as the gap-day fallback, method recorded
   on every result. `PORT-GIPS-B01`–`B07`. Designed in
   [ADR 0040](adr/0040-time-weighted-return.md), accepted: three snapshot
   prerequisites in `pt` come first (accrued interest, dividends accrued
   from the ex-date, the day's income and fees). Note the 2020 provisions specify the
   required *outcome* and never name a method: cite the archived 2011 Guidance
   Statement on Calculation Methodology for the formula, not a provision number.
2. **Reconcile `pert twr` to the custodian's reported performance**, on the
   real portfolio (issue 58, P0) — *done* 2026-12-02. Net-of-fees TWR per
   account and calendar year, 2022 (from funding) to 2025, against the
   custodian's: 6 of 12 account-years within ±1 bp, all within ±8 bp, and the
   residuals accepted by the owner. Net of fees is the custodian's basis.
   First *rehearsed* on samples of real securities priced from fafnir:
   - 152 period returns matched references computed outside `portable` to
     0.0004 bp, through splits, monthly income, a mutual fund, flows and a fee;
   - a deliberately broken flow timing fails the rehearsal.

   Both are in [docs/reconciliation-rehearsal.md](reconciliation-rehearsal.md).
3. **The sample must produce a return** (issue 59) — *done*. The generator
   prices every instrument at each month end, at every external flow and the
   day before it, and either side of each corporate action, writes those
   prices to `examples/sample_prices.csv`, and stores the snapshots, so
   `pert twr` runs on the committed file. Two of its returns are checked
   against hand arithmetic from the CSV.
4. **An estimate tier for days that cannot be priced** (issue 60) — *Done*,
   in [ADR 0044](adr/0044-estimated-returns-over-unpriced-days.md). A
   carried price, only under `pert twr --estimate MAX_SHARE` or
   `pert periods --estimate MAX_SHARE` (the owner works with `0.05`), only
   on the days the measured path refuses and the bridge needs, marked
   `ESTIMATED` on every return and never linked into the track record. A
   judged estimate (`pt price set --estimate`) already counts, as
   `PORT-GIPS-A09` allows; a carried price is not one. It did not shorten
   issue 58, which measured the track record (item 2).
5. **Multi-period reporting** (issue 5) — MTD, QTD, YTD, 1/3/5/10-year,
   since-inception, calendar-year table. Sub-one-year returns are never
   annualized — a requirement, not a convention (`PORT-GIPS-B07`). *Done*:
   `pert periods`, in [ADR 0045](adr/0045-multi-period-returns.md):
   - one walk, with every row equal to `pert twr` over its window;
   - a row that cannot be measured is null with its reason, rather than
     refusing the table;
   - a year is counted by anniversary, not as 365 days.

   It also amends ADR 0040 §4. `pert twr` no longer links across days on
   which nothing was held, nor prints 0.00% for a period that holds only
   such days. It shares `twr-2.0` with item 4. A fiscal year end must be a
   month end.
6. **Benchmarks** (issue 6) — blends with explicit rebalancing rules, active
   return. **Total-return series only** (`PORT-GIPS-G01`). Accepted as
   [ADR 0050](adr/0050-benchmark-construction.md): benchmarks are built in a
   `.bmk` file by a new CLI, `bmk`, which also builds synthetic indexes for
   factor work. Tracking error and capture move to item 10.
   - *Phases 1 and 2 done*: `bmk` builds custom, equal, cap and price-weighted
     indexes from fafnir or files. Caps come from `duk mc`. Every dividend is
     reinvested and audited, and a schedule guards against a missing one
     ([docs/bmk-format.md](bmk-format.md)).
   - *Phase 3 done*: `pt benchmark import` copies a `.bmk` into a portfolio
     and `pt benchmark assign` makes it the portfolio's benchmark. `pert twr`
     and `pert periods` set the benchmark and active return beside every
     return (`twr-3.0`, `periods-2.0`).
   - *Deferred*: the warning in `pt allocation drift` when the policy
     benchmark's weights differ from the targets.
7. **Money-weighted return (XIRR)** (issue 4) — annualized since-inception,
   daily external cash flows, Newton with a bisection fallback, and an explicit
   refusal on pathological flow patterns rather than a plausible root.
   Portfolio-level MWR is solved from **aggregated** flows, never
   asset-weighted from per-account solves. `PORT-GIPS-C01`–`C05`. *Done*:
   `pert mwr`, in [ADR 0046](adr/0046-money-weighted-return.md).
   - It is always shown beside the time-weighted return over the same days.
   - It is solved for ln(1 + R) by Newton guarded by bisection.
   - It is returned only when the rate is provably the only one.
     `PORT-GIPS-C04`'s refusal on more than one sign change, which would
     refuse nearly every real portfolio, is replaced by that proof.
8. **Policy allocation and drift** (issue 61) — an asset class on every
   instrument, an effective-dated target, and target against actual with
   bands. Proposes no trades. *Done*: `pt allocation`, in
   [ADR 0048](adr/0048-policy-allocation-and-drift.md). Drift values what
   `pt mark` values, refuses over a holding it cannot value unless
   `--estimate` carries its price, and names what is unclassified. The sample
   carries a policy, and a test checks two of its weights by hand.
9. **Lot-level sale candidates** (issue 62) — per open lot: unrealized gain,
   days to long-term, estimated tax if sold, and whether a loss would be a
   wash sale. The first tax-aware decision support, ahead of the optimizer.
   *Done*: `pt lot candidates`, in
   [ADR 0047](adr/0047-lot-level-sale-candidates.md). Each row is one lot
   sold alone today, and a test holds every kind of row to the sale
   `pt sell --lots` makes, read back through `pt tax`.
10. **Risk figures** (issue 7), cut to what informs a decision: the three-year
    ex-post standard deviation from **36 monthly returns** annualized ×√12,
    computed identically for the benchmark from the same months
    (`PORT-GIPS-F01`–`F03`), Sharpe, and drawdown. Sortino, information ratio,
    Treynor, Jensen's alpha, beta and M² wait until something needs them.
    *Done*: `pert risk`, in [ADR 0051](adr/0051-risk-figures.md):
    - the sample deviation of 36 consecutive whole, measured calendar months,
      for the portfolio and its benchmark over the same months, or null with
      its reason and the `F02` disclosure;
    - the Sharpe ratio over a risk-free index built by `bmk` from a T-bill
      fund and assigned with `pt risk-free assign`, named in full (`F05`),
      and never computed over 0%;
    - maximum drawdown, monthly or daily, with its peak, trough and recovery.

    Gross-of-fees by default (`F04`). The monthly series is computed from
    the walk, not stored.

    *Also done*, in [ADR 0054](adr/0054-tracking-error-and-capture.md)
    (issue 83): tracking error, the information ratio, and Morningstar's up
    and down capture, over the same 36 months. Each is refused unless a
    benchmark, not Cash (0%), stands beside every month.

    *Also done*, in [ADR 0065](adr/0065-risk-adjusted-figures.md), at the
    request of alpha-tango's `portfolio-analytics` skill: the Sortino ratio
    and downside deviation below the risk-free rate, and the Calmar ratio
    over the row's own drawdown, each for the portfolio and the benchmark;
    beta and Jensen's alpha regressed on excess returns, the Treynor ratio
    and M², each refused as the relative figures are. Volatility over
    windows other than 36 months waits until it is asked for on its own.
11. **A one-page summary** (issue 11) — period returns beside the benchmark,
    the risk figures, allocation, and the §9.3 disclaimer. The owner is the
    only reader, so there is no generated disclosure block. *Done*:
    `pert summary`, in [ADR 0052](adr/0052-one-page-summary.md): returns
    beside the benchmark and the active return, risk, allocation, the
    level-5 share even at 0%, the money-weighted return in addition, and a
    supplemental section. Each section is what its own command gives on the
    same date; one that cannot be computed keeps its place with its reason,
    and each note is printed once.

    *Also done*, in [ADR 0066](adr/0066-charts-are-svg-drawn-here.md), for
    alpha-tango's `portfolio-analytics` skill: `pert chart`, six charts as SVG
    written from the standard library (growth of 100 and drawdown, trailing
    and fiscal-year returns beside the benchmark, the monthly returns, the
    allocation against policy), each from the figures its own command
    reports, a refused period hatched and never drawn as zero. After-tax and
    rolling-risk charts wait until a report asks for them.
12. **After-tax performance** (issue 10, P2) — following the **USIPC After-Tax
    Performance Standards**, not GIPS, which removed after-tax at the 2010
    edition. Always supplemental information. Three phases, in
    [ADR 0053](adr/0053-after-tax-performance.md). *Phase 1 done*:
    `pert after-tax`, the pre-liquidation return over every period, with
    each tax counted on the day of its event:
    - gains at `pt tax`'s estimate, losses credited in full;
    - dividends on the ex-date, by their row's character or the share
      declared qualified with `pt instrument dividend-character` (schema 17,
      [ADR 0055](adr/0055-dividend-character.md)), so an imported ledger
      can be measured;
    - bond interest as it accrues, less the exemption declared with
      `pt instrument tax-character` (schema 16).

    Beside it at each year end: the unrealized-gain share, the tax rate on
    ordinary income, and the harvesting benefit. The summary carries it too.
    *Phase 3 done*: the after-tax three-year standard deviation at each
    fiscal year end (USIPC A.4.h). It sits beside the before-tax figure and
    the benchmark's, over `pert risk`'s 36 months. *Phase 2 done*:
    mark-to-liquidation beside every pre-liquidation return, month end to
    month end, from the tax every open lot would owe if sold that day.

This order follows the project review of 2026-11-12: what drives a decision
comes before what describes a result. Brinson-Fachler attribution and
position- and security-level analysis moved to v1.0.

**Also v0.2, and P0:** wash-sale detection. Built in ADR 0037: losses paired
with replacements across every account, in replay. Not detected, and listed on
every tax report: options, undeclared substantially identical securities,
in-kind lots and short sales.

---

## v0.3 — `po`, optimization

**Status (2026-12-21): built.** Every item below is done and its issue closed
(#13 to #18, #36 and #90, under the epic #12); the last, #90's part 3b, shipped in
0.28.0. What `po` still waits on is fafnir's: a factor covariance and forecast inputs
([ADR 0058](adr/0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md),
[ADR 0063](adr/0063-forecasts-are-read-through-duk.md)).

Decided in [ADR 0061](adr/0061-po-from-first-principles.md): Python on CVXPY,
with Clarabel for continuous problems and HiGHS for integer ones. `.port` and
`.bmk` are the inputs. Every proposal is checked in `Decimal` by replaying it
as a dry run, and there is no C++. `rtrimble13/po` (`portopt`) is a feature
checklist, not a dependency.

1. **Foundation**:
   - the solver stack, `portable_core/optimize/` and the solve-and-check step,
     with `cpp/` removed (#13). *Done*: the wheel is pure Python, and minimum
     variance is solved and checked against its closed form and skfolio;
   - the holdings model, `.bmk` first, and estimation (#14). *Done*: a book
     read from a custom `.bmk` or a `.port`, monthly total returns from a
     `.bmk`'s stored inputs, and covariance, expected returns and scenarios,
     each with its provenance. Sample-based
     covariance estimators of the securities held come first (ADR 0061). A
     factor covariance, built from exposures and specific risk, is read from
     fafnir's factor model through `duk` once that platform is released, and
     is never estimated here ([ADR 0058](adr/0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md);
     see [the dependency below](#depends-on-fafnirs-factor-platform));
     expected returns and an asset-class covariance can also be read from
     fafnir's forecast platform through `duk forecast`, as a named source of
     "supplied" returns, once it is released, and are never forecast here
     ([ADR 0063](adr/0063-forecasts-are-read-through-duk.md); see
     [the dependency below](#depends-on-fafnirs-forecast-platform));
   - constraints (#17). *Done*: budget, box, group, one-way turnover,
     tracking error against a named `.bmk` and a no-trade band, read from a
     TOML file, recorded on the result with the rows active, and an
     infeasible set diagnosed down to the constraints that conflict;
   - `po optimize`, the frontier, and writing a target back to a `.bmk` (#18).
     *`po optimize` done*: minimum variance or mean-variance, with every
     estimate, constraint and solver diagnostic beside the target, and a
     theoretical return that `portable` refuses to link to a track record.
     *`po frontier` done*: points even in expected return from the
     constrained minimum-variance portfolio to the maximum-return one, with
     the book beside them. *Write-back done*: `po optimize --write-to`
     states the target to 1e-4 by largest remainder and adds it to a custom
     `.bmk` as a dated reconstitution after its latest, with its reason and
     the hashes of its inputs. #18 is complete.
2. **Methods**: Black-Litterman, CVaR and expected shortfall, risk parity,
   HRP, maximum diversification, log utility, robust and resampled
   mean-variance (#90). *Part 1 done*: `po optimize --objective`
   `risk_parity` (Spinu, polished by Newton until each risk share equals its
   budget, `--risk-budgets` from a CSV), `hrp` (`--linkage`, single by
   default and stated) and `maximum_diversification` (Dinkelbach, under the
   constraints file), each matching skfolio within a stated tolerance, cash
   held at its weight, and each asset's share of risk reported in `Decimal`.
   *Part 2 done*: `po optimize --objective minimum_cvar`, a `[cvar]` cap in
   the constraints file, and `po frontier --risk cvar`, each the exact
   Rockafellar-Uryasev program over `--scenarios` (historical, a seeded
   block bootstrap or seeded Monte Carlo) and refused without them. CVaR is
   at one `--confidence`, 0.95 unless stated, and is monthly. Minimum CVaR
   matches skfolio and the same linear program solved by HiGHS directly,
   and the book's and target's CVaR and VaR are reported in `Decimal`.
   Expected shortfall is the same measure, so nothing of it remains.
   *Part 3a done*: `--expected black_litterman`, He and Litterman's
   posterior in `Decimal` from a TOML file of `--views`, absolute or
   relative, each with its source and date, Idzorek's variance where a view
   states a confidence. The equilibrium is read from a named `--prior`
   (`book`, or a `.bmk` recorded with its hash), and tau is one over the
   months unless stated. The posterior's returns and covariance feed every
   method above, and it matches a closed form in exact fractions, Idzorek's
   own search and skfolio. *Part 3b done*: `--objective log_utility`
   (Kelly) over required scenarios, its growth in `Decimal`, at a solver
   tolerance of 1e-12; `robust_mean_variance` with an ellipsoid sized by a
   stated `--robust-confidence`, its Omega read from the expected returns'
   source (the historical mean's sampling error, or the Black-Litterman
   posterior's) and refused for the rest; `resampled_mean_variance`
   (Michaud) with `--resamples` and `--resample-seed` stated, each draw
   estimated again by the same estimators, and each weight's spread
   reported; and `po frontier --risk robust`, spaced in the worst case.
   #90 is complete.
3. **`.port` and tax**:
   - trades from weights, the `Decimal` replay check and the proposal file
     (#15). *Done*: `po propose --target MODEL.bmk` moves each account to a
     custom `.bmk`'s membership on its own, in whole shares where the
     account holds whole shares, its sales designating lots by lineage under
     a named rule. The trades are replayed through `pt`'s engines and rolled
     back; the cash, weights, realized gains, tax and wash sales reported are
     the replay's, and a replay that differs from the proposal's own estimate
     by a cent or a basis point is refused. `po` never writes the ledger;
   - the lot-level tax objective, loss harvesting and wash-sale exclusion
     (#16). *Done*: `po propose --tax-aware --tax-per-dollar-moved λ`
     chooses each lot sold and each buy by a mixed-integer solve that
     weighs λ × the dollars an account is off its target against each
     lot's tax, a loss counting as negative tax. A gain lot within
     `--long-term-window` days of long-term is kept; a loss sale and a
     purchase of anything substantially identical are never both made, and
     neither is a sale or a purchase the ledger's last 30 days would wash.
     The replay's tax must agree with the estimate to the cent.
4. **Many accounts** (#36), in three parts:
   - rebalancing to a policy or a `.bmk`, band-based and cash-flow-driven.
     *Done*: `po rebalance --to policy|MODEL.bmk` solves every account
     together, each with its own cash, so a sale is made where it costs
     least. A class inside its band is never sold and is bought only up to
     its target; `--vehicle` names what a class is bought through;
     `--no-sales` invests a contribution and `--raise` leaves cash for a
     withdrawal;
   - asset location, by each holding's tax drag from its trailing
     distributions. *Done*: `po rebalance --location-years N` weighs N years
     of each holding's drag where it is held, its trailing year read from the
     ledger or a `.bmk`, and `--relocate` moves a class inside its band
     between accounts where the drag saved beats the tax;
   - minimum trade size, minimum position size and cardinality. *Done*:
     `--min-trade`, `--min-position` and `--max-holdings`, on `po rebalance`
     and `po propose --tax-aware`, are binaries in the same solve, and each
     is checked again in `Decimal` on the replay; whole shares already held.

**Theoretical results are never linked to the actual track record**
(`PORT-GIPS-J04`), and are labelled theoretical supplemental information.

**Macro inputs are on no item here.** Regime-conditional expected returns
and covariances would be a fifth source beside ADR 0061 §3's four.
[ADR 0062](adr/0062-economic-indicators-are-read-through-duk.md)
records how they would be read; see
[the dependency below](#depends-on-fafnirs-economic-indicators).

---

## v0.4 — `risky`, risk and scenarios

Exposure analytics · volatility and covariance · VaR and CVaR with exception
backtesting · stress testing and historical replays · option greeks and scenario
surfaces · fixed income duration and key-rate durations · drawdown and tail
analytics.

Python with numpy and scipy, sharing `po`'s estimation (ADR 0061). There is no C++.

[ADR 0067](adr/0067-risky-ex-ante-risk-of-the-book.md), accepted, sets the scope and
the first phase: the ex-ante volatility, historical VaR and CVaR of the book
as it stands, and the backtest of that VaR.

*Done* in 0.31.0: `risky vol`, the book's ex-ante volatility, each asset's
contribution and the correlations, from the covariance `po` estimates, now
computed in `Decimal` for both (#21). *Done* in 0.34.0: daily history,
`risky var`, historical VaR and CVaR at each confidence, and `risky
backtest`, the exceptions against the book's hypothetical P&L with Kupiec's,
Christoffersen's and the conditional-coverage test (#22, in part), completing
ADR 0067's phase 1. *Done* in 0.35.0: parametric (normal or Student-t), Monte
Carlo and block-bootstrap VaR and CVaR, each backtested by the same command,
completing #22 and phase 2. *Next*: phase 3, exposure without factors (#20).

Factor exposures of the portfolio, and risk split into factor and specific
parts, read fafnir's factor data and estimate nothing here; see
[the dependency below](#depends-on-fafnirs-factor-platform).

Macro scenarios are not on this list. If a later decision adds them, the
indicators are read through `duk` as of `--as-of`, as
[ADR 0062](adr/0062-economic-indicators-are-read-through-duk.md)
records; see [the dependency below](#depends-on-fafnirs-economic-indicators).

Volatility, VaR and expected-shortfall forecasts of the securities held are read
from fafnir's forecast platform through `duk forecast`, and no forecasting model
is fitted here; see
[the dependency below](#depends-on-fafnirs-forecast-platform).

---

## Operation Longevity Planning — `spend`, a TIPS ladder and the annual budget

**Decisions approved 2026-12-19 (G0), recorded in [ADR 0068](adr/0068-spend-the-arva-budget.md) at LP-0 (2026-12-25). LP-1, `spend budget`, is built (0.36.0).** A retirement-income
plan on the ARVA framework (Waring and Siegel 2015, extended by
[Sharkansky 2025](https://doi.org/10.1080/0015198X.2025.2541567)): a ladder of TIPS
held to maturity pays for essential spending, a risky sleeve pays for the rest, and
the sleeve pays out a fraction of its value each year,
`f_t = w_t / Σ_{k=t..T} w_k / (1 + d)^(k − t)`. The project spans portable, beans,
fit, fafnir and alpha-tango, and its master roadmap is in fafnir:
[operation-longevity-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-longevity-master-roadmap.md).
Its issues carry `project:longevity` and an `LP-` milestone.

What it means for portable:

- **A new thin CLI, `spend`**, reads a plan file kept beside the
  `.port` and gives the ladder target, the split between ladder and sleeve, and the
  year's budget. Its arithmetic lives in `portable_core`, in `Decimal`; no solver
  and no floats are needed.
- **`po` keeps the risky sleeve**: what it holds, the tax-aware trades, and
  `po rebalance --raise` to fund each year's budget. The ladder sits outside the
  allocation policy and is never sold.
- **portable calls neither beans nor fit.** alpha-tango's portfolio-management skill
  chains the tools, and `spend` reads beans' schedule and fit's ladder as files,
  printing their hashes. fafnir is still read through `duk` alone (ADR 0032).
- **TIPS in the book stay here.** The index ratio, adjusted principal, coupons,
  accrued interest, the par floor and the yearly taxable accretion are computed in
  `Decimal`. fit does the analytics (real yields, building a ladder), and fafnir
  holds the data. Until LP-7, TIPS cannot be held correctly: `InstrumentType.BOND`
  is nominal, and a TIPS entered as one misstates value, accrual and tax.
- **The discount rate `d` is a stated input with no default**: real, geometric and
  annual, read from `duk forecast cma` once it exists. The budget is pre-tax, and
  RMDs and account rules stay out of scope (#33).

| Milestone | Scope | Depends on |
|---|---|---|
| LP-0 | [ADR 0068](adr/0068-spend-the-arva-budget.md): the scope, `spend`, the plan file, what is refused, the line against #33. *Done* 2026-12-25 | G0 |
| LP-1 ([#124](https://github.com/rtrimble13/portable/issues/124)) | `spend budget` over a stated ladder schedule and the sleeve's classes in the `.port`, with a stated `d` and its source, `po`'s target `.bmk` recorded by its hash; goldens on `PMT` and the paper's Table D1. *Built* in 0.36.0 | LP-0; after #22 |
| LP-2 ([#125](https://github.com/rtrimble13/portable/issues/125)) | The ladder outside `po`'s allocation policy, never traded by `po rebalance` or `po propose` | LP-1 |
| LP-4 ([#126](https://github.com/rtrimble13/portable/issues/126)) | The floor: beans' schedule and fit's ladder read as files; the floor gap, the ladder target and the sleeve | LP-1; beans#56 (LP-3) |
| LP-7 ([#127](https://github.com/rtrimble13/portable/issues/127)) | Inflation-indexed bonds in the book (a migration): replay, the rebuild test, Treasury's index ratios as goldens, cross-checked against fit | fafnir LP-5 ([fafnir#505](https://github.com/rtrimble13/fafnir/issues/505)); fit LP-6 ([fit#12](https://github.com/rtrimble13/fit/issues/12)) |
| LP-8 ([#128](https://github.com/rtrimble13/portable/issues/128)) | The confidence check and `d` from fafnir: a block bootstrap of the sleeve's history, the split at a confidence, horizons from a mortality table | LP-1; forecasts VM-A11 |

---

## v1.0 and cross-cutting

| Item | Priority |
|---|---|
| Multi-currency — FX as first-class data, base vs. local decomposition | P1 |
| MCP server, generated from `pt introspect` and the published schemas | P1 |
| A second custodian through the tabular adapter, and OFX/QFX if one needs it | P1 |
| Corporate action auto-ingestion from fafnir | P1 |
| Transaction cost analysis using fafnir intraday data | P2 |
| Brinson-Fachler attribution — outside GIPS entirely; cite the practitioner literature and an ADR | P2 |
| Position- and security-level analysis — contribution, turnover, win rate | P2 |
| Factor-based performance attribution — return split into factor contributions and specific return, from fafnir's factor data. Outside GIPS entirely, supplemental, and beside Brinson-Fachler. [Depends on fafnir's factor platform](#depends-on-fafnirs-factor-platform) | P2 |

### Depends on fafnir's factor platform

fafnir is gaining a factor database: a Barra-style equity model estimated
daily from 1999 by a separate tool, `fu`, and served by `duk factor …`. Its
master roadmap is in fafnir:
[operation-fafnir-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md).
[ADR 0058](adr/0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md)
decides how `portable` uses it: factor data is read through `duk` in
`providers/fafnir.py`, as decimal text, joined on fafnir's `security_id`.
No factor model and no factor mathematics live here.

Three items wait on it. None is part of that project, which adds no code
here, and none starts before its factor read API is released (its milestone
M7) and its full history is loaded and reviewed (M9).

| Item | Where | Needs from fafnir |
|---|---|---|
| Covariance of the securities held | v0.3, `po`, item 2 | `duk factor covariance`, `exposures`, `specific` |
| Portfolio factor exposures; risk split into factor and specific parts | v0.4, `risky` | the same three reads |
| Factor-based performance attribution | v1.0, `pert`, P2 | `duk factor exposures`, `returns`, `specific` |

Before any of them is built, an ADR answers the questions ADR 0058 lists:
how a float-estimated figure is shown in a `Decimal` report, whether the
attribution arithmetic is `fu`'s or done here, the residual between the
factor model's return and `pert`'s, a typed link to fafnir's `security_id`
(a migration), and where the output sits beside the performance reports.
The first model covers common stocks only, so funds and ETFs have no
exposures and a report must say what share of the portfolio that is.

### Depends on fafnir's economic indicators

**Milestone EI-11 of Operation Fafnir: Economic Indicators. Status:
approved at Gate B, 2026-12-06; no code in this operation.** fafnir is
gaining U.S. leading, coincident and lagging indicators with every vintage
kept, three composites, and a business-cycle regime estimated by `fu`, all read as of a
date through `duk macro`. The operation's master roadmap is in fafnir:
[operation-fafnir-indicators-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-indicators-master-roadmap.md).
[ADR 0062](adr/0062-economic-indicators-are-read-through-duk.md)
decides how `portable` would use them:

- read through `duk macro` in `providers/fafnir.py`, and nowhere else;
- always as of the command's `--as-of`, never latest, with strict
  real-time reads, under fafnir's next-session availability rule;
- as decimal text, with each value's vintage and lineage kept and printed;
- stored nowhere in a `.port` or `.bmk`, with no macro engine and no
  forecasting here.

No GIPS-modelled figure uses an indicator, and the risk-free path is
unchanged: `pert risk` keeps the series assigned with `pt risk-free assign`
(ADR 0051), and the `duk yc` read is untouched.

The operation adds this entry and ADR 0062 to this repository, and no code.
Nothing here asks for macro data today, so the items below are
possibilities, not needs on record.

| Item | Where | Needs from fafnir and `fu` |
|---|---|---|
| Regime-conditional expected returns and covariances | `po`, v0.3 or later | the regime series (`fu` EI-14, loaded by fafnir) and the panels (fafnir EI-4), through `duk macro` (EI-6) |
| Historical replays chosen by indicator state, and macro stresses | `risky`, v0.4 | the panels, the composites (EI-13) and the recession labels, through `duk macro` (EI-6) |
| The macro state beside a period's return, as supplemental context | `pert` | the panels or the regime series, through `duk macro` (EI-6) |

None starts before fafnir's panels (EI-4) and `duk macro` (EI-6) are
released; a regime use also waits for `fu`'s first regime model version
(EI-14), which the owner reviews before it is published. Before any is
built, the ADR that brings in the first consumer answers ADR 0062 §8's
questions.

#### Draft issue, not yet filed

Not filed, and no milestone is created for it. Gate B approved this plan
on 2026-12-06, and the issue stays a draft here until a consumer above is
decided: it is filed when v0.3's (`po`) or v0.4's (`risky`) work needs it,
in that milestone.

**providers: read `duk macro` panels as of a stated date (when `po` or
`risky` needs them)**

- **Goal.** `FafnirProvider` reads indicator panels, series, vintages and
  regime probabilities through `duk -S db macro …` in JSON, as exact
  decimal text, as of the caller's date, keeping each value's vintage and lineage,
  so that the first consumer has one tested route to them
  ([ADR 0062](adr/0062-economic-indicators-are-read-through-duk.md) §1–§4).
- **Acceptance criteria.**
  - Every read passes an as-of date. No code path asks `duk` for `latest`
    or relies on its default.
  - An answer whose lineage block names another as-of date or a
    strictness other than `strict`, or that holds a row available on or
    after the date asked, is refused with
    `PT-E-PROVIDER-UNAVAILABLE` or a new stable code, and the read stops.
  - Values are parsed by `_exact` and `decimals.from_text`. A JSON number or
    malformed text is refused, and a missing value is `None`.
  - Every read is strict (fafnir ADR 0032 §4): a `lag_rule` row is
    excluded for as-of dates before its `realtime_start` and read like any
    vintage after it. An answer holding a value with `dated_by_rule` true
    is refused.
  - Each row keeps the series, observation date, value, availability date,
    release time, `vintage_source`, `dated_by_rule`, the lineage block
    and, for a regime,
    the model version and run id.
  - A `duk` without `macro` stops the run with its usage error, and the
    remedy names the minimum fafnir version.
  - Tests: unit tests on a faked `duk`, as `test_fafnir_through_duk.py`
    does today; the leakage check (a vintage available after the as-of
    date changes nothing at it); the goldens under `tests/golden/` and the
    `duk yc` argument list unchanged; `test_layering.py` green.
  - `make check` is green, and the version is raised (a new capability is a
    minor release, ADR 0049).
- **Dependencies.** fafnir EI-4 (panels) and EI-6 (`duk macro`); for
  regimes, `fu` EI-14 and fafnir's load of the regime series; the ADR of
  the first consumer, in `po` or `risky`, answering ADR 0062 §8.
- **Milestone.** That of the first consumer: v0.3 (`po`) or v0.4
  (`risky`). Deferred until then.
- **R-IDs.** EI-R2, EI-R3, EI-R4, EI-R5, EI-R10, EI-R15.
- **Files likely touched.** `src/portable_core/providers/fafnir.py`
  (`DUK_COMMANDS`, the reads, the parse);
  `src/portable_core/providers/base.py` (a capability and a record type);
  `tests/unit/test_fafnir_through_duk.py`.
- **Docs to update.** `docs/market-data.md` (a section on indicators);
  ADR 0062 (an as-built section); `CHANGELOG.md`; this roadmap.
- **Labels.** `area:data`, `area:core`.

### Depends on fafnir's forecast platform

fafnir is gaining a forecast platform: return and volatility estimates and
forecasts computed by a separate tool, `norn`, stored point in time with the run
that made them, scored against what happened, and served by `duk forecast …`.
Its master roadmap is in fafnir:
[operation-fafnir-forecasts-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-forecasts-master-roadmap.md).
[ADR 0063](adr/0063-forecasts-are-read-through-duk.md) decides how `portable`
uses it, on ADR 0058's pattern: forecasts are read through `duk` in
`providers/fafnir.py`, as decimal text, keyed on fafnir's `security_id` (or an
asset class, through a declared mapping), each with its model version, run id
and provenance. A forecast that is missing, pending or flagged is refused, never
substituted. No forecasting engine lives here.

Two items wait on it. Neither is part of that project, which adds no code here,
and neither starts before `duk forecast` is released (its milestone VM-A9) and its
history is loaded and reviewed (VM-A11).

| Item | Where | Needs from fafnir |
|---|---|---|
| Expected returns as a named "supplied" source; CMAs and an asset-class covariance for allocations across classes | v0.3, `po`, item 1 (estimation, #14) | `duk forecast returns` (Phase A benchmarks; Phase B factor-implied), `cma`, `covariance` |
| Volatility, VaR and expected shortfall of the securities held | v0.4, `risky` | `duk forecast vol`, `var`, and `accuracy` for their track record |

Before either is built, an ADR answers the questions ADR 0063 lists: matching
horizons, how a float-estimated figure is shown in a `Decimal` report, the form
of the asset-class mapping, how per-security VaR is combined (never summed), how
stale a forecast may be, and whether backfilled forecasts and fallbacks are used.

---

## Things deliberately not planned

- **A GUI.** `portable` is a CLI family with machine-readable output; a UI
  belongs on top of that, not inside it.
- **Real-time data.** The domain is portfolio accounting, and end-of-day is the
  right granularity for it.
- **Composites, retirement-account rules, and report disclosures.** Closed as
  not planned in the 2026-11-12 review (issues 33, 34, 37): one portfolio, one
  reader, and a tool used for planning, not filing. `docs/gips-standard.md`
  marks their requirements out of scope, with report reissue (#64,
  [ADR 0064](adr/0064-the-standard-binds-what-changes-a-number.md)); what
  changes a number or prevents a false claim stays in force. Operation Longevity
  Planning's spending budget is not a retirement-account rule: it is planning
  arithmetic on the book, and it leaves contribution limits, RMDs and penalties
  out, saying so in every report.
- **An investment policy statement command.** The IPS is written by
  alpha-tango's `investment-policy` skill, as an `ips/1.0` TOML file kept
  beside the `.port` (alpha-tango ADR 0007, 2026-12-14). `portable` already
  stores what of an IPS changes a number: the allocation policy, targets and
  absolute bands (ADR 0048), and the assigned benchmark (ADR 0050, 0056); its
  `po` constraints file carries the tactical ranges and limits, and `po` and
  `risky` measure the policy benchmark. The rest of an IPS is prose and owner
  judgement, outside what `portable` computes. Revisit when a second consumer
  needs IPS validation that a skill cannot give it. Two smaller requests are
  deferred until the skill shows a need for them: a reference from the `.port`
  to the IPS that governs it (its version and hash), and the tactical ranges
  shown in `pt allocation drift` beside each class's band.
- **A compliance claim.** Not a roadmap item at any version. Compliance is an
  entity-wide assertion that cannot be made for a single portfolio or by an
  individual, and a lint rule enforces the language.
