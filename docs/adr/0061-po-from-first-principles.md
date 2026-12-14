# ADR 0061 — `po` from first principles: Python on a convex modelling layer, `.port` and `.bmk` in, every proposal checked in `Decimal`, and no C++

- **Status:** Accepted (owner, 2026-12-05). The owner asked for `po` to be
  reconsidered from first principles, with no prior ADR binding it, and
  accepted the recommendation, both answers below, and `.bmk` as the only
  allocation input
- **Date:** 2026-12-05
- **Milestone:** v0.3
- **Relates:** [ADR 0058](0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md),
  accepted on `main` while this ADR was drafted. Its decision stands: no factor
  model and no factor mathematics in `portable`, and factor data through `duk`.
  Two of its premises no longer hold. `portable` now depends on numpy and
  scipy, confined to `optimize/`. And it runs on Linux only (ADR 0059). §3
  below reconciles the two ADRs.
- **Supersedes:**
  - [ADR 0060](0060-portopt-integration.md), proposed and never accepted;
  - [ADR 0008](0008-cpp-integration-and-fallback.md): the C++ extension and
    its reference-implementation rule;
  - [ADR 0043](0043-pure-python-job-skips-integration-tests.md): the job with
    the extension off.
- **Amends:** [ADR 0005](0005-decimal-representation-and-rounding.md): a rounding boundary
  for optimizer weights (§6)
- **Governs:**
  - `src/portable_po/` and the new `src/portable_core/optimize/`;
  - the removal of `cpp/`, the build backend, and CI;
  - `CLAUDE.md` "C++" and "Where things go";
  - issues #12–#18, #36, #32 and #65.

## Context

### What `po` is for

The owner wants a capable portfolio optimizer:
- **Methods:** mean-variance, Black-Litterman views, tax efficiency, expected
  shortfall (CVaR), and the related utilities and techniques.
- **Inputs:** a `.port` file, with its accounts, lots and tax schedules, and
  an allocation alone, with no accounting behind it.
- **Constraints on the build:** C++ or Python, and reasonable open-source
  libraries are allowed.

### `portopt`, read and built on 2026-12-02

[`rtrimble13/po`](https://github.com/rtrimble13/po) is well made, and its
diagnostics, input hashes and typed errors are worth copying. But it is one
hand-written solver: Nesterov-accelerated projected gradient over a budget and
box constraints. Everything else is fitted around that solver:
- **Group limits** are soft penalties, so a group may end slightly over its cap.
- **Tracking error** is an outer loop on a Lagrange multiplier, not a
  constraint.
- **Minimum CVaR** is a ridge-smoothed approximation, not the
  Rockafellar–Uryasev linear program.
- **There is no integer support,** so whole shares, minimum trade sizes and
  cardinality are out of reach.

The problem that makes `po` worth having is lot-level, multi-account,
tax-aware optimization. It is linear in sales, partly integer, and its
constraints are specific to this book. In `portopt`, every new kind of
constraint is new solver code in C++.

### What size the problems are

A personal portfolio has tens to hundreds of assets and thousands of lots. A
CVaR program over 2,500 scenarios and 200 assets is a linear program an
interior-point solver finishes in seconds. Speed is not a reason for C++ here.
The mature solvers are already compiled: Clarabel is Rust, HiGHS is C++.

## Decision

### 1. Python, on a convex modelling layer and proven solvers

| Layer | Choice | Licence | Role |
|---|---|---|---|
| Modelling | **CVXPY** | Apache-2.0 | Every problem is written as objective and constraints. CVXPY verifies convexity (DCP) or that the program is a valid MIP, then hands it to a solver |
| Continuous | **Clarabel** | Apache-2.0 | The default. Interior point for LP, QP, SOCP and exponential cones (log utility). Accurate and deterministic |
| Integer | **HiGHS** (`highspy`) | MIT | Whole shares, minimum trade size, cardinality, wash-sale exclusion. Run single-threaded so the answer does not depend on scheduling |
| Fallback | OSQP, SCS | Apache-2.0, MIT | Installed with CVXPY. Never chosen silently: a fallback is named on the result |
| Numerics | numpy, scipy | BSD | Linear algebra, hierarchical clustering for HRP |
| Test references | **skfolio**, Riskfolio-Lib | BSD | Development dependencies only. Independent implementations of mean-variance, CVaR, risk parity, HRP and Black-Litterman, used as oracles in the tests |

MOSEK or Gurobi plug into CVXPY unchanged if the owner ever licenses one.
Nothing depends on that.

### 2. Two inputs: `.port` and `.bmk`

One **holdings model** is loaded from either file. (As built in #14, it is
`domain/book.py`, read by `services/optimization_inputs.py`: see below.)

- **From a `.port`:**
  - accounts and their tax status;
  - open lots, with basis, holding-period start and quantity;
  - cash per account;
  - rate schedules, and wash-sale history and declared substantially
    identical securities;
  - the policy allocation and the assigned benchmark.
- **From a `.bmk`:** the weights a custom-weighted index declares on a date.
  These are its membership, so no build is needed. Prices and levels are read
  only when history is wanted. There is no other allocation format.
  - A model portfolio is written with `bmk init` and `bmk reconstitute`.
  - `bmk reconstitute --from weights.csv` reads weights from a file into a
    `.bmk`, for anyone who prefers to type them. The CSV is an input to `bmk`,
    not a format `po` reads.

What the input supports decides what can be asked:

| Input | Gives | Refuses, with its reason |
|---|---|---|
| `.bmk` | A target allocation, which `po` can write back as a new, dated reconstitution of the same `.bmk` | Trades, tax, accounts, lots, whole shares |
| `.port` | A target allocation **and** the trades, per account and per lot, that reach it | Nothing for lack of data. Each method states its own data needs (§3) |

Because a model is a `.bmk`, a target `po` proposes can be built, imported
with `pt benchmark import`, assigned, and measured against the real portfolio
by `pert`.

### 3. Estimation, recorded with what it came from

`portable_core/optimize/estimate.py`, shared with `risky` (#21):

- **Returns** come from **adjusted** prices: correct for return estimation,
  wrong for valuation, which keeps unadjusted prices. (As built in #14, they
  are computed from a `.bmk`'s stored unadjusted closes, splits and
  dividends, as its total-return level is, and no adjusted series is read:
  see below.)
  - From fafnir they come through a separately named provider method backed
    by `duk ph --adj`, so the choice stays visible at the call site.
  - From a file, they come through the file provider.
- **Covariance:** sample, Ledoit–Wolf, OAS or EWMA (λ stated), estimated from
  the held securities' own returns. This is the "later ADR" that
  [ADR 0058](0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md)
  §4 left `po` item 2's sample covariance to.
  - A **factor** covariance is never estimated here (ADR 0058 §1). When
    fafnir's factor platform is released, it is assembled from the factor
    covariance, exposures and specific risk read through `duk`, as decimal
    text, keyed by `security_id` (ADR 0058 §2–§3).
  - A holding the factor model does not cover is reported, not given zero
    exposure.
- **Expected returns:**
  - historical;
  - equilibrium, π = δΣw, from market or benchmark weights;
  - Black–Litterman, the He–Litterman posterior with optional Idzorek
    confidences, from a views file;
  - or supplied.
- **Scenarios for CVaR:** historical, block bootstrap, or Monte Carlo from a
  stated seed.

Every estimate records its source, window, method, parameters and a hash of
its input. An instrument with too little history is reported, never dropped
and never zero-filled. A covariance that is not positive semi-definite is
refused, never repaired.

### 4. Problems built from tested blocks

`portable_core/optimize/blocks/` holds small functions, each returning CVXPY
expressions and constraints, each with its own tests:

- **Risk:**
  - variance;
  - tracking error against a benchmark: a `.bmk`, or the `.port`'s assigned
    benchmark;
  - CVaR (Rockafellar–Uryasev, exact);
  - semi-variance;
  - risk budgets.
- **Return and utility:**
  - mean–variance;
  - log utility (Kelly);
  - maximum diversification;
  - risk parity (Spinu's convex form);
  - HRP, which is an algorithm, not a program: scipy's clustering, made
    deterministic.
  - Robust mean–variance with an ellipsoidal uncertainty set, and resampled
    mean–variance with a stated seed.
- **Costs:** transaction costs (linear and quadratic) and **tax** (§5).
- **Constraints:**
  - budget, box, group (hard), turnover;
  - per-account cash, so cash never crosses accounts without a stated
    transfer;
  - long-only by default;
  - whole shares, minimum position and trade size, and cardinality, which are
    integer.

A method is a composition of blocks. The resolved set of blocks, with every
parameter, is recorded on the result: an optimization cannot be read without
the constraints that produced it.

### 5. The tax model

For a `.port`, the decision variables are **the quantity sold from each open
lot** and **the quantity bought of each asset in each account**.

- **Tax is linear in those sales:**
  - each lot's sale × (price − basis per unit) × its rate;
  - the rate depends on whether the lot is short-term or long-term **on the
    proposal's date**, and on the account's schedule;
  - a sheltered account's rate is 0.
  - A loss is a negative tax, so loss harvesting is part of the same
    objective, not a separate feature.
- **Wash sales:** a loss sale of an instrument excludes a purchase of it, or of
  anything declared substantially identical, in any account within the
  window, whether in the proposal or in the ledger's last 30 days.
  - These are binary constraints, for HiGHS.
  - The limits of detection (ADR 0037) are stated on every proposal, as on
    every tax report.
- **Lots near the long-term threshold** carry a stated penalty for being sold
  before it.
- **Asset location** follows from holdings variables per account.
- **The objective** is expected return, less a risk penalty, less transaction
  cost, less tax, all over the value of the portfolio.
- **Rebalancing (#36) is a special case of this:**
  - the target is the policy allocation, or a `.bmk`;
  - the objective is distance to the target plus tax plus cost;
  - cash-flow-driven rebalancing forbids sales.

  It lives in `po`, not in `pt` or a fifth CLI.

### 6. Optimize in floating point, then check exactly in `Decimal`

The solvers work in IEEE doubles; there is no way around that. Invariant 1
holds because no money figure `po` reports comes from the solver:

- **Floats live in `portable_core/optimize/` only.**
  - The no-float rule's list of money-critical packages is unchanged, and
    `optimize/` is not on it.
  - Every conversion there is explicit, made through the `Decimal`'s string,
    and carries the rule's marker with its reason.
  - A layering test holds every other module to importing neither numpy nor
    CVXPY.
- **Weights cross back as `Decimal`, quantized to 1e-10.** That is a new
  rounding boundary in ADR 0005's list. A weight is never used as a float
  afterwards.
- **Trades are made in `Decimal`:**
  - quantities from weights, values and prices, rounded to whole shares where
    the account requires it;
  - lots designated by lineage, as `pt sell --lots` takes them.
- **Every proposal is replayed before it is shown.** The trades are applied
  to the real ledger and rolled back, [ADR 0026](0026-dry-run-rehearses-the-write.md)'s dry run, through the same
  engines `pt` uses. That yields exactly:
  - the realized gains, each lot's holding period, and the tax;
  - the wash sales;
  - the cash per account, and the resulting weights.

  These exact figures are what the proposal reports. Where they differ from
  the optimizer's own estimate by more than a stated tolerance, the proposal
  is refused, with the difference, rather than shown with either number.
- **Every solve is checked:**
  - the solver status;
  - the primal and dual residuals;
  - each constraint re-evaluated on the returned point.

  Infeasible, unbounded, unconverged and inaccurate results are refused with
  their reason, and never rounded into an answer (invariant 9).
- **`po` never writes the ledger.** A proposal is a file, and the trades are
  recorded when their fills are imported from the broker.

### 7. Determinism

- Solver versions are pinned in `constraints.txt` and recorded on every
  result, with the solver's name and tolerances.
- No time limit is set on any solve, so the answer never depends on the
  clock.
- Integer solves run single-threaded.
- Every seed is a stated parameter, recorded on the result.
- Output is rounded at stated boundaries, so noise below them rarely changes
  a byte. Rarely, not never: a figure near a boundary rounds either way, and
  the same solve on two CPUs differs below it. See "As built: the golden files
  and the CPU" below.

A solver upgrade that moves an answer appears in the pinned-solve golden
files, in the pull request that bumps it.

### 8. How it is checked

The C++ era's rule, a pure-Python reference for every native path, has
nothing left to apply to. In its place:

- **Closed forms:**
  - the unconstrained minimum-variance portfolio, w = Σ⁻¹1 ⁄ 1′Σ⁻¹1;
  - the tangency portfolio;
  - mean–variance with only the budget constraint;
  - the Black–Litterman posterior;
  - CVaR of a fixed portfolio over a fixed scenario set.

  Each is computed in `Decimal` in the tests.
- **Oracles:** skfolio and Riskfolio-Lib on the same problems, within a
  stated tolerance.
- **Hand-worked tax cases:** a lot sold short-term against long-term, a loss
  harvested, a wash sale excluded, and a sheltered account. Each is checked
  against `pt tax` on the replayed proposal.
- **Pinned solves:** golden files of weights and trades for a set of
  problems, so a change in any library shows.

### 9. No C++

`cpp/`, `portable_native`, scikit-build-core, pybind11, Catch2, `make cpp`,
and the CI jobs that build or skip the extension are removed. The wheel is
pure Python, built by a pure-Python backend. #65's acceptance is met
trivially: an install needs no compiler. A future native need, if a profile
ever shows one, starts with a new ADR.

### 10. Rounding, output and the standards

- **Theoretical results are supplemental.** A backtest, a frontier or a
  model's history is theoretical (`PORT-GIPS-J04`, `I11`). It is labelled
  so, and is never linked to the portfolio's track record. The chain-linking
  code refuses it structurally.
- **Every output** is a versioned JSON schema in `schemas/`.
- **Every proposal carries** the tax disclaimer and the list of wash sales
  not detected.

## Phases

1. **Foundation** (#13, #14, #17, #18):
   - the solver stack, `portable_core/optimize/` and the solve-and-check
     step, with `cpp/` removed;
   - the holdings model, read from a `.bmk`, and estimation;
   - long-only mean–variance with budget, box, group, turnover and tracking
     error;
   - `po optimize`, the efficient frontier, and writing a target back to a
     `.bmk`;
   - `bmk reconstitute --from`.

   The closed forms and oracles land with it.
2. **Methods** (new issue): Black–Litterman with a views file, CVaR and
   expected shortfall (objective and constraint), risk parity, HRP, maximum
   diversification, log utility, robust and resampled mean–variance.
3. **`.port` and tax** (#15, #16):
   - the holdings model, read from a `.port`;
   - trades from weights;
   - the lot-level tax objective, with loss harvesting and wash-sale
     exclusion;
   - the `Decimal` replay check, and the proposal file and its schema.
4. **Many accounts** (#36):
   - asset location;
   - rebalancing to a policy or a `.bmk`;
   - cash-flow-driven rebalancing;
   - whole shares, minimum trade size and cardinality.

Each phase is a minor release, with its own as-built section here.

## As built: #13, the foundation (2026-12-05)

Where the code settles what the text above left open:

- **The build is hatchling.** The wheel is `py3-none-any`, with every SQL
  migration in it. `editables` joins the development requirements, because
  `make install` builds without isolation. `PORTABLE_BUILD_*` variables are
  still not read as configuration, so a shell that sets one is not told it
  set a setting. `pt info` no longer reports a `native_implementation`.
- **Python 3.12 is the floor** (the owner, 2026-12-05). numpy 2.5 and scipy
  1.18 need it, so `requires-python`, ruff's and mypy's targets, the bootstrap
  and CI moved from 3.11 to 3.12. CI tests 3.12 and 3.13, with coverage
  measured on 3.12. Ruff's 3.12 target turned four generics into type
  parameters. `constraints.txt` is now a full `pip freeze`, as its header
  always said.
- **Riskfolio-Lib is not installed yet.** skfolio is the oracle for #13.
  Riskfolio-Lib joins with #90, if a method there needs a second one.
- **The refusals** are `PT-E-OPT-INPUT`, `-INFEASIBLE`, `-UNBOUNDED`,
  `-UNCONVERGED` and `-CONSTRAINT-VIOLATED`, each a validation error (exit 4).
  - An inaccurate status is unconverged.
  - **The feasibility tolerance is 1e-7.** Every named constraint is
    re-evaluated on the returned point, and the largest violation is
    recorded on the result.
  - **An iteration cap is allowed** (deterministic); a time limit is not, and a
    test holds the options of both solvers to that.
- **The covariance is checked before it is used:**
  - symmetry exactly, in `Decimal`, before any conversion;
  - positive semi-definiteness to 1e-12 of the largest eigenvalue.

  **It is solved scaled to its mean diagonal.** The skfolio oracle found this:
  on monthly variances near 4e-5, Clarabel's absolute tolerances stopped it
  1e-5 short of the optimum, in relative terms. Scaling changes no argmin, and
  closes the gap.
- **The oracle test compares two things:** the variance (ours no worse than
  skfolio's) and the weights, to 1e-4. Where two assets are close
  substitutes the optimum is nearly flat, and two correct solvers differ
  along it by more than their tolerance at the same variance.

## As built: #14, the book and estimation (2026-12-05)

The owner settled four questions before it was built, and the code settled
the rest:

- **Returns come from the `.bmk`'s stored inputs, not `duk ph --adj`** (the
  owner). Each security's monthly total return is walked over the file's
  sessions as the index engine walks its total-return level: a split
  multiplies the shares at the open of its ex-date, a spinoff's received
  shares are held at their close that day, and a dividend is reinvested at
  its ex-date close. So one computation of total return serves `bmk` and
  `po`, the provider keeps no adjusted path, and a `.port`'s holdings are
  estimated from a `.bmk` that holds them, matched by fafnir id where both
  record one and by symbol otherwise. The cost: the history reaches back only
  to the `.bmk`'s base date. A missing close inside a security's history, or
  a delisting or merger before the window's end, is refused.
- **Monthly, 60 months, annualized x12** (the owner). The window is the
  calendar months to the last month end on or before the date asked, and the
  `.bmk`'s calendar must reach past that month end. Fewer observations than
  assets is refused unless accepted on purpose, which the result records.
- **Ledoit-Wolf is the covariance `po` will default to** (the owner); the
  estimator itself takes no default, so the command (#18) states it on its
  output. Sample, OAS and EWMA (lambda stated, no default) are the others.
  Ledoit-Wolf and OAS are scikit-learn's closed forms written out, held to
  skfolio's to 1e-15.
- **Expected returns have no default** (the owner): historical, equilibrium
  (pi = delta x Sigma x w, delta stated, computed in `Decimal`, and excess of
  the riskless rate) or supplied, named every time.
- **The book is a domain object, read in `services/`.** `optimize/` imports
  only itself, `errors` and `decimals`, so it cannot read a file: the book is
  `domain/book.py`, the loaders and the returns are
  `services/optimization_inputs.py`, and `services/` may now import
  `optimize/`, a leaf below it (`tests/unit/test_layering.py`,
  `docs/architecture.md` §1). `optimize/estimate.py` holds the `History` type
  the services build and every estimator.
- **A `.bmk` book is a custom index's declared membership.** An index
  weighted by cap, equally or by price is refused as a book: its weights
  follow from prices. `examples/sample_model.bmk`, generated beside the
  cap-weighted sample over the same inputs, is the custom one the tests
  read. A `.bmk` book refuses lots, accounts, tax, trades and whole shares
  with that reason; a `.port` book raises `NotImplementedError` naming #15
  for them until phase 3.
- **A `.port` book is `pt holdings` at the date**, by instrument across
  accounts: a bond's accrued interest is part of its value, an accrued
  dividend is cash, and every account's cash is one `cash` line, never
  dropped. A holding that cannot be valued refuses the book.
- **Cash is riskless:** its price never moves, so its variance and every
  covariance with it are exactly zero, and it is left out of shrinkage. Its
  return is its interest, which no price history holds, so a historical mean
  or a scenario set that includes it needs that rate stated.
- **Ragged history** is refused until a policy is named: `common`
  truncates every asset to the months all have; `pairwise` is the sample
  covariance only, and a result that is not positive semi-definite is
  refused. The assets with fewer months than the window are listed on the
  result, with each one's count and first month.
- **Provenance** is a source, a method, its parameters as text (shrinkage
  intensity, lambda, seed, the numpy version), the months read and a
  SHA-256 of the input. Scenarios are monthly, drawn with PCG64 from a stated
  seed.
- **`bmk reconstitute --from weights.csv`** turns each row into the same
  `SYMBOL=WEIGHT/FLOAT` the command line takes, so the two cannot differ; a
  test holds them to the same stored membership.

## As built: #17, constraints (2026-12-06)

The owner settled three questions before it was built, and the code settled
the rest:

- **Turnover is one-way, ½ x sum |w - w0|, over every asset with cash
  included, and it is the hard cap** (the owner). It is convex, so the cap
  is exact. Deploying or raising cash counts. The alternative the owner
  weighed, min(bought, sold) between securities, is not convex and ignores
  deploying or raising cash. It is reported beside the one-way figure as
  `rotation`, with cash excluded, and never constrained.
- **A no-trade band pins inside and pulls to the edge** (the owner). An
  asset within the width of its target is held at its current weight; one
  outside must end inside [t - x, t + x]. Each asset's line reports its
  target, current and achieved weights, its distance from target, and
  whether it was held, so a result is never read as having reached its
  targets when it reached only the band.
- **A tracking-error benchmark is always a named `.bmk`** (the owner). A
  custom index gives its declared weights. Any other gives its built
  composition at its last close on or before the date. An asset the index
  does not hold is 0 by its full membership. An index asset the book lacks
  is refused unless the book is first extended by it at weight 0
  (`assets_named`, `extend`); it is never dropped. For a `.port`, the
  named file must be the assigned benchmark, with the same name and with
  levels whose source is `bmk:` and its inputs hash, unless the file says
  `assigned = false`. The cash-at-0% default (ADR 0030) is refused as a
  tracking-error benchmark. Tracking error is a second-order cone,
  ||L(w - b)||₂ ≤ cap, where L is a square root of the annual covariance.
- **Constraints are `optimize/constraints.py` and `optimize/problem.py`, not
  a `blocks/` package.** `blocks.py` keeps the objective's pieces. Each
  constraint is a spec that expands into rows, one scalar condition each,
  with a label (`box: ALFA <= 0.45`). The budget (sum = 1) and a long-only
  box are added, marked `default`, when the set names neither, so the
  result says which constraints the owner stated. Group members count at a
  stated share, so an instrument split across asset classes counts at its
  weight in each.
- **The record.** Every constraint is on the result with its kind, its
  parameters as text, and each row's bound, its value at the solution and
  whether it is active (within 1e-6 of its bound).
- **Infeasibility is diagnosed.** An infeasible set is solved again with a
  nonnegative slack on every row, minimizing their sum, to show how far
  each row would have to give. A deletion filter then drops each
  constraint, and then each row, that the rest stay infeasible without. The
  rows left are a minimal conflict, named in `PT-E-OPT-INFEASIBLE` with the
  constraints they belong to and each row's slack. Neither an empty result
  nor the unconstrained answer is returned. The sample shows it: on
  2025-06-30 the model book sits on its targets, so a 0.10 band holds ALFA
  at 0.40 and BRAV at 0.25, and a 0.55 cap on the two together is named as
  the conflict with the band.
- **Mean-variance** maximizes mu'w/s - (delta/2) w'(Sigma/s)w, where s is
  Sigma's mean diagonal, which leaves the optimum unchanged. Risk aversion
  has no default.
- **The file is TOML**, the schema in
  `services/optimization_constraints.py`. It is parsed with
  `parse_float=Decimal`, so 0.1 is exactly 0.1. A key it does not know is
  refused, because a misspelt `mx` would otherwise drop a cap silently.
  Groups name `members`, an `asset_class` (ADR 0048, cash in `cash`), or a
  `sector`. The last two read a `.port` only, and an unclassified holding
  refuses the group rather than being left out of it.
- **A fix to #14's matching:** a `.bmk` book's security id is used only
  while the history's `.bmk` records the same symbol under it, since the
  history may be read from another index whose ids are its own.

## As built: #18, part 1, `po optimize` (2026-12-06)

The owner split #18 into three releases: `po optimize` with the J04 guard,
then the frontier, then writing a target back to a `.bmk`. This is the
first.

- **The J04 guard is a type, not a flag.** `TheoreticalReturn`
  (`domain/returns.py`) carries a value and what produced it, and is not a
  `Decimal`, so nothing that does arithmetic on returns takes it unawares.
  `services.returns.link` is the one linker: `pert risk`'s linking now goes
  through it. It refuses a series that mixes a theoretical return with an
  earned one, in either order, with `PT-E-GIPS-THEORETICAL-LINK`, naming
  what produced each theoretical one; mypy refuses the mix too. A wholly
  theoretical series links to a `TheoreticalReturn`. An index's own
  returns stay `Decimal`: they are linked into the index's series and set
  beside the portfolio's, never chained onto them (ADR 0050).
- **The command.** `po --bmk MODEL.bmk optimize` reads a custom index's
  declared weights; `po --port FILE.port optimize --history FILE.bmk` reads
  a portfolio's holdings, with the returns from a `.bmk` that holds them.
  One of the two, never both. `--objective` has no default, and neither do
  `--expected` and `--risk-aversion` for mean-variance. `--covariance`
  defaults to Ledoit-Wolf, the owner's choice, and the result says so
  (`covariance.is_default`). `--expected supplied --expected-file` reads a
  CSV of exactly `symbol,expected_return`, and the source is the file's
  name and SHA-256; fafnir's forecasts join as a named source when that
  platform delivers (ADR 0063).
- **Figures beside the target**, for the book and the target: the
  volatility, computed in `Decimal` from the covariance, and for
  mean-variance the expected return, a `TheoreticalReturn` labelled ex ante.
- **Diagnostics.** CVXPY does not pass Clarabel's residuals through, so `po`
  solves through a subclass of CVXPY's Clarabel interface, registered under
  its own name, that keeps the solver's own solution. The result carries
  the primal and dual residuals and the duality gap beside the status,
  iterations, worst violation and tolerance. The covariance's rank, over
  the assets with variance and at 1e-10 of the largest eigenvalue, and its
  condition number are reported; a singular one is `degenerate`, and a
  warning says more than one allocation may reach the optimum. Residuals
  are rounded to two significant figures and the condition number to
  three, the stated boundaries of §7.
- **Hashes** of the book, the history, the expected returns, the
  constraints file and the parameters, so two results can be told apart or
  proven the same.
- **No GIPS disclaimer.** `po` reports no return a portfolio earned, so the
  envelope's `disclaimer` is null. The theoretical statement takes its
  place: a field in JSON (`theoretical.is_supplemental`, always true) and
  the first footnote in `table` and `markdown`, and the table's title says
  "theoretical, ex ante".
- **Golden files** pin one solve on the sample model, mean-variance at a
  risk aversion of 4 with historical expected returns over eleven months,
  in all four formats. Eleven months of a synthetic history put it in a
  corner, all in ECHO; the point is that any library change shows.
- **Still to come in #18**, decided by the owner: a write-back to a named
  `--write-to` custom `.bmk` with a `--reason`, rounded to 1e-4 by largest
  remainder so the weights sum to exactly 1, as a reconstitution dated after
  the file's latest. Built in part 3.

## As built: #18, part 2, `po frontier` (2026-12-07)

- **Even in expected return, from minimum variance to maximum return** (the
  owner). The constrained minimum-variance portfolio sets the lowest
  expected return. A linear solve of the expected return under the same
  constraints sets the highest. `--points` floors, 20 by default and 2 to
  200, are spaced evenly between them in `Decimal`. Each point minimizes
  variance under the owner's constraints with one more row, its expected
  return at least its floor. On the efficient side of the minimum that row
  binds, so each point expects its floor, and the first point is the
  minimum-variance portfolio. The added row is not one of the owner's and
  is not in the constraint record.
- **One setup, many solves.** `optimize/problem.py` now builds the assets,
  the risk model and the constraint rows once (`_setup`). It solves under
  them (`_solve`, which diagnoses an infeasible set as before) and records
  each solution before the next moves it (`_finish`). `optimize()` and
  `frontier()` share all three, so a point carries the same record a target
  does: weights, active rows, turnover from the book, bands, diagnostics.
- **What a frontier refuses:**
  - Constraints that cap nothing, shorts allowed and no upper bound, leave
    the expected return without a maximum. The linear solve's
    `PT-E-OPT-UNBOUNDED` is the refusal; no cap is invented.
  - Constraints that leave one expected return, within 1e-9, give a frontier
    of one point, the minimum-variance portfolio, with a warning; it is not
    padded to the number asked for.
  - Expected returns have no default. A risk aversion is read only for
    equilibrium returns, which need one: on any other frontier it would
    change nothing, so naming one is refused rather than ignored.
- **The book is placed by its own figures**, expected return and
  volatility ex ante, beside the points. No extra solve compares it with the
  frontier at its expected return.
- **The output.** One row per point, with its expected return, volatility
  and a `weight:ASSET` column per asset. `points` repeats them with each
  point's floor, active constraints, turnover, bands and diagnostics.
  `frontier` holds the two ends and the maximum-return solve. The
  constraints are listed once. Like `po optimize`, it is labelled
  theoretical and supplemental in every format, with a null GIPS
  disclaimer.
- **The worst violation is rounded to two significant figures** when it is
  reported, as the residuals are (§7). It is checked against the tolerance
  before rounding.

## As built: #18, part 3, the write-back (2026-12-07)

- **`po optimize --write-to MODEL.bmk --reason TEXT`** (the owner). The
  target becomes a custom `.bmk`'s full membership from a close:
  `--effective-date`, `--as-of` by default. Nothing is written without a
  named file and a reason, and `--reason`, `--effective-date` and
  `--precision` are refused without `--write-to`.
- **Largest remainder to 1e-4** (the owner). The solver's weights, to 1e-10,
  are stated to `--precision` by `portable_core.decimals.allocate`, the
  apportionment that already splits fees across lots. Ties go by asset
  name, and the written weights sum to exactly 1, as
  `bmk reconstitute` requires. A precision is a power of ten from 0.01 to
  1e-10. A weight that rounds to nothing leaves the membership. The output
  lists it as dropped when the solver held it above its feasibility
  tolerance, 1e-7; a weight within that of zero was not held. Each member
  shows its written weight, the solver's and the move between them, with
  the largest move.
- **Added after the file's history, never over it.** The date must fall
  after the file's latest membership, so every earlier one stays as it was.
  It must not precede `--as-of`: a target estimated from history through
  a close cannot be a membership from an earlier one. The file must be
  custom-weighted on that date. To correct a membership already there,
  use `bmk reconstitute --corrects`, by hand.
- **What a write-back refuses**, with nothing written:
  - a short beyond the solver's tolerance, which a `.bmk` cannot hold (a
    weight a hair below zero is zero);
  - weights that do not sum to 1 within 1e-6;
  - cash left in the target, which a `.bmk` cannot hold; constrain it to
    nothing first;
  - an asset the file does not hold. It is found by fafnir id where the
    book knows one, as a `.port`'s instrument does, and by symbol
    otherwise. A symbol that happens to match is never a fallback for an
    id the file does not hold.
- **The row says where it came from.** The reconstitution's note carries the
  reason, the objective, the book and its date, and the hashes of the
  parameters, the book, the history, the expected returns and the
  constraints. The weights are a `.bmk`'s like any other: the index is
  theoretical (ADR 0050) and `bmk build` carries it forward. Until then,
  `bmk levels` and `bmk validate` report the build stale, and the output
  says to run it.
- **`--dry-run` and `--yes` are `po`'s global flags now.** A dry run is the
  real write, rolled back (ADR 0026), and leaves the file byte-identical. The
  savepoint that rehearses a write was written out twice, in `pt`'s context
  and `bmk`'s. It is now one function, `persistence.connection.write_or_rehearse`,
  which all three CLIs use. Nothing prompts: the named file and the reason
  are the confirmation, as `bmk reconstitute` takes none.
- **`po-optimize-1.1`** adds `write_back`, null unless a target was written,
  and each row's `written` weight; nothing in 1.0 changed. `po frontier`
  writes nothing.

## As built: #15, `po propose` (2026-12-07)

- **`po --port BOOK.port propose --target MODEL.bmk`** (the owner). The
  target is a custom `.bmk`'s membership on `--as-of`, read as `po optimize`
  reads a `.bmk` book. Each security is matched to an instrument of the
  `.port` by fafnir id, then by symbol, and a symbol is never a fallback for
  an id that disagrees. A target that names a bond, an option or an
  instrument nothing prices is refused: a proposal trades shares and fund
  units. Its weights sum to exactly 1, or it is refused.
- **Each account moves to the target on its own** (the owner). Its value,
  less what `--hold` keeps as it is, less `--cash-weight` of it (default
  0), is spread over the target's weights. Cash is never pooled, and nothing
  needs a transfer (#36). An account that holds whole shares trades whole
  shares: a buy is floored, and a sale is rounded up, so as never to sell
  more than is held. The residual, each asset's replayed weight less its
  target, is reported and never refused. Buys never spend more than the
  cash an account has once its own sales settle; where a receivable or a
  cent of rounding leaves too little, they are scaled down and the account
  is marked. An account whose cash is operating cash is refused; `--account`
  names the others.
- **What a proposal cannot trade is refused, or held** (the owner). A bond,
  an option, a short or multi-leg position, or an instrument nothing prices
  stops the proposal unless `--hold SYMBOL` keeps it as it is. The sample's
  taxable account holds a Treasury, so its proposal needs
  `--hold T-4.25-2030`. A bond's trade states its accrued interest to
  settlement (ADR 0041), which a proposal cannot know, so selling one is
  left to a person.
- **Sales name their lots by a named rule** (the owner). The rule is
  `--relief`, or the account's own. Specific identification has no rule to
  choose by, so an account whose default it is is refused a sale unless
  `--relief` names one. Each sale's lots are chosen by `LotEngine.select`
  and designated by lineage (`@key:qty`, ADR 0036), as `pt sell --lots`
  takes them; at average cost nothing is designated. The rule is recorded
  on each sale and each account.
- **Lots are designated in the replay, so the trades have an order.** A loss
  sold in one account can make part of a lot in another its replacement, and
  the wash sale splits that lot under a new key (ADR 0037). A designation
  made before the replay could name a lot that no longer exists. So each
  sale's lots are chosen from the lots open when the replay applies it.
  Every sale goes first, account by account, then every buy, and the output
  lists the trades in that order: the order they are entered in.
- **The estimate, then the replay** (the owner). Before the replay, each
  account's cash after its trades and each asset's weight are computed in
  `Decimal` from the quantities and prices: the proposal's own estimate.
  Each trade is then planned and committed through `TradingService`, the
  path `pt buy` and `pt sell` take, inside ADR 0026's rehearsal. A rollback
  the service makes itself, whatever happens, keeps nothing. The cash,
  weights, realized gains with their holding periods, the estimated tax and
  every wash-sale pairing are read back before the rollback, and those are
  what the proposal reports. Cash must agree with the estimate to the cent,
  and each weight within `--tolerance` (default 1e-4). Otherwise the
  proposal is refused, `PT-E-PROPOSAL-DISAGREES` (exit 6), with every
  difference, and neither number is shown. This is #15's check against
  "the optimizer's estimate": until #16 brings a solve that trades, the
  estimate is the proposal's own arithmetic.
- **A refusal from the ledger's engines is the proposal's refusal.** A
  taxable account with no rate schedule cannot estimate its tax, and a sale
  of more than a designation names cannot be planned. The replay raises
  what `pt` would raise, and the proposal stops.
- **A proposal is made on the book as it stands.** A ledger row dated after
  `--as-of` refuses it. Each trade is priced at the price its instrument is
  valued at on `--as-of`, within the staleness tolerance. No commission or
  fee is modelled, and every output says so.
- **`po-propose-1.0`**, to stdout. It carries every trade, every account's
  cash, weights and lots sold, the wash sales, the check, the tax disclaimer
  as the envelope's `disclaimer`, and the wash sales not detected. A table
  for reading lists the trades, then cash, weights and lots sold.
- **`po` never writes the ledger.** The `.port` is byte-identical after a
  proposal, and after a refused one. The trades are recorded when their
  fills are imported. `Book.require` no longer refuses a `.port`'s lots,
  accounts, tax and trades as not yet read.

## As built: #16, the tax-aware proposal (2026-12-08)

- **`po propose --tax-aware`** (the owner). The same command, the same
  `--target` `.bmk`, the same replay and check; only the choice of trades
  and lots changes. Without the flag a proposal is #15's, pro rata under a
  named rule, and its output is unchanged but for the fields below.
- **The objective is distance to the target, not §5's mean-variance**
  (the owner). It is λ × the dollars each account is off its target, plus
  each lot's tax, plus cost, all over the portfolio's value. An account's
  distance is half the sum, over its assets and its cash, of the absolute
  difference between value and target: the dollars that would have to move.
  Risk and expected return enter only through the target, which `po
  optimize` can write. This is §5's rebalancing case brought forward from
  #36, and it is a departure from §5's objective: wash sales need binaries
  and whole shares need integers, and HiGHS, the only mixed-integer solver
  CVXPY reaches here, refuses a quadratic objective with either. So the
  problem is a mixed-integer linear program, and a risk term waits on a
  solver that can carry it.
- **λ is `--tax-per-dollar-moved`, required, with no default** (the owner).
  It is what a dollar closer to the target is worth in tax: at 0.05, a sale
  is made only where it costs less than 5¢ of tax per dollar it moves. A
  default would be a preference the owner never stated. `--cost-bps`
  (default 0) adds a cost per dollar traded to the solve only; nothing
  replayed is charged it, and no commission is modelled. A tie-break of
  1e-6 per dollar traded makes the solve prefer not trading where two
  answers are otherwise equal.
- **The variables are §5's.** In a taxable account, the quantity sold from
  each open lot; in every account, the quantity bought of each target asset.
  A lot's tax per unit is `pt lot candidates`' arithmetic (ADR 0047): the
  lot sold alone and in full by `LotEngine.realize` at the as-of price, its
  holding period on the as-of date, the federal rate for that period plus
  state plus NIIT from `TaxEngine.rate_in_force`. A loss is a negative tax,
  so harvesting is the same objective. In a sheltered account no lot changes
  the tax, so there is one variable per holding, and its lots are named
  oldest first. Where an account holds whole shares the quantities are
  integers.
- **Lots near long-term are forbidden, not penalised** (the owner, a
  departure from §5's "stated penalty"). A gain lot that turns long-term
  within `--long-term-window` days (default 30; 0 turns it off) is not
  sold, and is listed. A penalty would be a second λ with no natural unit;
  a window is a date the owner can read. A loss lot in the window may be
  sold: harvesting it short-term is the better result.
- **Wash sales are excluded three ways.**
  - Within the proposal, by a binary per loss asset: either its loss lots
    are sold, or nothing declared substantially identical to it is bought,
    in any account. Never both.
  - Against the ledger's last 30 days, before the solve: a loss lot whose
    sale `wash_sales.plan_matches` would wash against an earlier purchase
    is not sold, and is listed (`washed_by_ledger`).
  - **A gap in §5, found and closed:** a purchase washes a loss the ledger
    realized in the 30 days before it, too. §5 named only a sale against
    the ledger's purchases. A buy of anything substantially identical to
    such a loss is excluded, and listed (`would_wash_ledger_loss`), by
    `wash_sales.losses_a_purchase_would_wash`.

  Any wash the replay still records in a tax-aware proposal is a
  disagreement, and the proposal is refused. The limits of detection
  (ADR 0037) are stated, as on every proposal.
- **Every sale designates its lots** by lineage (ADR 0036), as specific
  identification: the solve chose them. `--relief` with `--tax-aware` is a
  usage error.
- **Refused, not guessed:** an account or instrument relieved at average
  cost, whose lots cannot be designated; a taxable lot whose basis is
  unavailable; a taxable account with no rate schedule. `--hold` or
  `--account` keeps each out.
- **The check grows by tax.** As in #15, the replay's cash must agree with
  the estimate to the cent and each weight within `--tolerance`. In
  addition, each account's replayed tax must equal, to the cent, the tax
  the sale path estimates from the same lots, and the solve's own tax,
  computed in floating point, must be within a cent per lot sold of it.
  Otherwise `PT-E-PROPOSAL-DISAGREES` (exit 6).
- **Distance before and after** is reported for every account, in both
  modes, so a pro rata proposal and a tax-aware one can be set side by side:
  what each moved, and what tax each cost.
- **`po-propose-1.1`**, additive over 1.0: each account's distance, replayed,
  estimated and model tax; `parameters.tax_aware`; `lot_choice`, `rule` or
  `solve`; `tax_model`, the solve's diagnostics, the instruments whose
  losses were harvested and those deferred for a purchase, and every excluded lot and buy with its reason; `check.tax`.
  The relief method may now be `spec`.

## As built: #36, part 1, `po rebalance` (2026-12-09)

Issue #36 is built in three parts (the owner): this one, the portfolio-level
solve with its bands and cash flows; then asset location by tax drag; then
minimum trade size, minimum position size and cardinality.

- **`po rebalance --to policy|MODEL.bmk`, a command of its own** (the owner).
  `po propose` moves each account to a target alone. A rebalance moves the
  portfolio. Its target is the allocation policy in force on `--as-of`
  (ADR 0048), with its classes, targets and bands, or a custom `.bmk`'s
  membership, each member a class of its own. Every open account counts
  toward it. The accounts `--account` names, all by default, trade.
- **One solve across the accounts, each with its own cash** (the owner). #16's
  model gains groups. A class's value is its share of every account's
  holdings, weighted by the classification, plus every account's cash for the
  cash class, plus what no trade can change:
  - the accounts not traded;
  - what `--hold` keeps;
  - accrued interest.

  Distance is half the sum of each class's gap to its target, in dollars.
  Each account's cash still has its own floor, and nothing is transferred. So
  a sale is made where it costs least, a sheltered account's before a taxable
  one's, and a short-term gain is left where an IRA can do the same work.
- **Bands** (the owner). A class inside its band before the trades is never
  sold, and is bought only up to its target. Its holdings are listed as
  excluded, `in_band`, and its rise in value is bounded at its target less its
  value. A class outside its band is moved toward its target as far as λ says
  the tax is worth. It may end still outside, and is shown so. Cash is the
  residual and is never frozen.
  - The owner rejected a strict freeze. Proceeds from an overweight class
    could not then go to an underweight class still inside its band, and a
    contribution could not be invested in one either.
  - A `.bmk` has no bands. `--band` gives every class one, 0 by default.
- **Vehicles** (the owner). For the policy, what a class may be bought
  through is named by `--vehicle CLASS=SYMBOL`, in every account, or by
  `--vehicle ACCOUNT:CLASS=SYMBOL`, in one. A vehicle must be classified into
  its class on the date. A blend counts toward each of its classes by its
  weights. A class under its target that no trading account may buy is
  refused, never guessed. For a `.bmk`, its members are the vehicles.
- **Cash flows.**
  - A contribution is cash the ledger already records. `--no-sales` sells
    nothing, so it goes to what is underweight.
  - `--raise ACCOUNT=AMOUNT` leaves that much more cash in the account for a
    withdrawal. The account's floor rises by it, the target is the portfolio
    less it, and a raise the account cannot reach is refused.
- **Refused, not guessed:**
  - a holding no classification covers on the date;
  - a class held that the policy has no target for;
  - `--band` or `--cash-weight` with the policy;
  - `--vehicle` with a `.bmk`;
  - #16's own refusals.
- **The check grows by class.** Each account is held to #16's check:
  - cash to the cent;
  - weights within `--tolerance`;
  - tax against the sale path, with no wash sale.

  In addition, each class's replayed weight must agree with the proposal's own
  estimate within `--tolerance`. Otherwise the result is
  `PT-E-PROPOSAL-DISAGREES` (exit 6).
- **`po-rebalance-1.0`**, to stdout. It carries:
  - the trades;
  - each class's target, band, value and weight before, its status, whether it
    was inside its band and how far it could rise, its vehicles, and its
    estimated and replayed weight after;
  - the portfolio's value and dollars off target before and after;
  - each account's cash and lots sold;
  - the accounts counted but not traded;
  - #16's tax model.

  `po` writes nothing.

## As built: #36, part 2, asset location (2026-12-09)

- **Opt-in, over a stated horizon** (the owner). `po rebalance
  --location-years N` adds N years of each holding's **drag** to the
  objective, undiscounted. Drag is the tax a dollar of the holding is expected
  to owe on its distributions in a year, in the account that holds it. The
  objective's other terms are one-off dollars, and a yearly figure has no
  natural weight against them without a horizon. N has no default. Without
  it, where a holding sits is not weighed, and `po rebalance` answers as
  0.22.0 did.
- **The drag** is the trailing twelve months' distributions per share over
  the price today, split by kind. Each kind is taxed at the rate the account's
  schedule in force on `--as-of` sets for it, by the after-tax return's own
  rate function (ADR 0053):
  - a qualified dividend;
  - an ordinary dividend;
  - a fund's long-term or short-term gain distribution;
  - interest.

  A declared federal or state exemption applies to dividends and interest.
  A sheltered account's drag is zero. The model's term is linear: drag × N ×
  each holding's value after the trades, in each taxable account.
- **Where the trailing year comes from** (the owner):
  1. **The ledger**, where some account held the instrument on every day of
     the year. The year is read from that account. The ledger is replayed once
     across the year (`replay.over_dates`) for the shares held at the close
     before each ex-date. Each distribution is divided by those shares. A
     dividend's character is the row's own, else the declaration in force on
     its ex-date (ADR 0055).
  2. **Otherwise a `.bmk`**: the target itself, or `--distributions
     FILE.bmk` under the policy. It gives its stored cash dividends per share
     over the year, at the character the `.port` declares, over its own close
     on `--as-of`. A `.bmk` refused here:
     - has closes that do not reach back a year;
     - has no close within the staleness tolerance;
     - shows a split in the year.
  3. **Otherwise it is refused**, every instrument named with why. A part year
     is never scaled up to a whole one, and no yield is assumed.
- **What needs a year:** every instrument a taxable account may sell or buy
  in the solve. A sheltered account's holdings need none. Nor does anything no
  trade can move (`--hold`, an untraded account), since its drag is the same
  whatever is proposed.
- **Refused:**
  - a split, merger or other change of shares inside the year, from either
    source, since a distribution per share before it is not one after it;
  - a bond held directly, whose interest accrues by its coupon, which
    location does not model yet.

  Cash's interest is not counted, and the report says so.
- **Bands hold; `--relocate` lifts them for location only** (the owner). By
  default, location steers only the trades the rebalance makes anyway: which
  account sells, which buys, and where new cash goes. `--relocate` lets a
  class inside its band be sold in one account and bought in another. The
  class's cap becomes net: what its trades add, less what they sell, lies
  between nothing and its target less its value. So the class is never
  reduced and is raised no further than its target. In part 1, nothing inside
  a band was sold, so the net cap reproduces part 1 exactly. `--relocate`
  requires `--location-years` and refuses `--no-sales`.
- **Reported, as an estimate.** `po-rebalance-1.1` adds `location`, null
  without the flag. It carries:
  - each holding's trailing year: its source, the account or `.bmk` it was
    read from, each distribution with its kind and its row, and the yield by
    kind;
  - each taxable account's drag per dollar, with its rate by kind;
  - each taxable holding's drag in dollars a year, before and replayed after;
  - the solve's own drag over the horizon.

  The figures are the replay's values times the drag. No ledger event checks
  the drag itself, so it is labelled an estimate: next year's distributions
  are not last year's.

## As built: #36, part 3, integer limits (2026-12-09)

- **Three limits, each opt-in, on both commands** (the owner). `po propose
  --tax-aware` and `po rebalance` share the tax-aware solve, so they share its
  limits. Each has no default; without them both answer as 0.23.0 did.
  - `--min-trade DOLLARS`: each account's buy or sale of an instrument, all
    its lots together, is nothing or at least that many dollars.
  - `--min-position DOLLARS`: a holding the trades buy or sell ends at nothing
    or at least that many dollars. A holding no trade touches is left alone,
    however small, and listed, since selling it only to satisfy the minimum
    would be a trade the target did not ask for.
  - `--max-holdings N`: each account the solve trades ends holding at most N
    instruments, cash not counted. What `--hold` keeps counts toward N. Where
    it alone is more than N the request is refused before the solve, since no
    trade could satisfy it.
- **Binaries, per account and instrument.** One says the instrument is sold,
  one that it is bought, one that it is held after the trades:
  - a sale or buy is at most its largest possible size times its binary, and,
    with `--min-trade`, at least the minimum times it; an account never both
    sells and buys one instrument;
  - holding is counted in units, not value, so a holding valued at nothing
    (ADR 0028) still counts;
  - with `--min-position`, the value after is at least the minimum where the
    holding is held and touched; untouched, the bound falls away.

  Each bound is the instrument's own largest sale or buy, so no constant is
  guessed.
- **Rounding.** A whole-share account's units are integers, so its values are
  exact multiples of a price. An account that holds fractions trades to a
  millionth of a unit, rounded down for a buy: each minimum carries a margin
  of one millionth of a unit's value so that rounding never takes a trade or
  a holding under it.
- **Checked in `Decimal`.** After the replay every limit is checked again on
  the replayed trades: each account's trade in an instrument against
  `--min-trade`, each touched holding's replayed value against
  `--min-position`, and each account's holdings against `--max-holdings`. A
  breach is a disagreement, reported as any other (exit 6), and nothing is
  shown. It would mean the solve and the ledger part.
- **Reported.** `po-propose-1.2` and `po-rebalance-1.2` add `limits`, null
  where none is asked for. It carries the limits, each traded account's
  holdings before and after, and the holdings under `--min-position` that no
  trade touched.

## As built: #90, part 1, risk parity, HRP and maximum diversification (2026-12-10)

- **Three objectives on `po optimize`**, each read from risk alone, in
  `optimize/methods.py`, with no expected returns and no risk aversion:
  - `risk_parity`: Spinu's convex form, minimize `y'Σy / 2 - b' log y` over
    `y > 0`, `w = y / sum(y)`, solved by Clarabel through its exponential
    cone. An interior-point solve leaves the risk shares equal to about
    1e-5, so Newton's method on the optimality condition `Σy = b / y`
    polishes it, halving any step that would take `y` to zero or below, until the
    condition holds to 1e-13 of its largest term; it is refused as
    unconverged otherwise. Budgets are equal unless `--risk-budgets` names a
    CSV of `symbol,budget` (the owner): one per asset with variance, none for
    cash, each positive, summing to exactly 1 in `Decimal`, and never
    rescaled. Which was used is recorded, and the file's SHA-256.
  - `hrp`: López de Prado's algorithm. Correlation distance
    `sqrt((1 - ρ) / 2)`, scipy's agglomerative clustering with `--linkage`
    (`single`, `complete`, `average` or `ward`; `single` by default, stated
    on the result, the owner), the leaves in the tree's order with no
    optimal reordering, and recursive bisection of that list, each half
    weighted by `1 - v / (v_left + v_right)` of its inverse-variance
    portfolio. No program is solved, so `solved` is null and every solver
    field in the output is null; the leaf order is recorded.
  - `maximum_diversification`: the diversification ratio
    `sum(w_i σ_i) / sqrt(w'Σw)` maximized by Dinkelbach's method. Each step
    maximizes `σ'w - t ‖Rw‖` (`R'R = Σ`, from `eigh`) for the ratio `t` the
    last reached, starting at 0, a convex program under the owner's rows,
    until a step gains less than 1e-10 of the ratio, within 50 steps. The
    steps are recorded.
- **Risk parity and HRP take no constraints file** (the owner). Their answer
  is exact only fully invested and long-only, so the defaults alone apply and
  a file is refused naming why, rather than accepted and silently not
  imposed. Their weights are placed, not solved, and then checked against
  the budget and long-only rows like any solve. Maximum diversification takes
  the full constraints file.
- **Cash is held at its current weight** (the owner). Each method spreads
  what is left over the assets with variance and records the cash held. An
  asset other than cash with no variance is refused by name: it takes no
  share of risk. A book with nothing left to spread is refused.
- **Figures in `Decimal`.** Each asset's share of the target's variance,
  `w_i (Σw)_i / w'Σw`, summing to 1, and for maximum diversification the
  book's and the target's ratios, are computed in the service from the
  `Decimal` weights and covariance, never read back from the solver.
- **Oracle.** skfolio, on a covariance it estimated itself
  (`tests/unit/test_risk_methods.py`): HRP for each linkage to the 1e-10
  quantum, with skfolio's seriation told not to reorder leaves; risk parity
  and maximum diversification to 1e-5, about where skfolio's own solve
  stops, with our risk shares equal to their budgets to 1e-8 in `Decimal`
  and our ratio no lower than skfolio's. Stated budgets are checked the same
  way. HRP's sample output is a golden file, since only scipy can move it.
- **Output.** `po-optimize-1.2` adds the three names, `objective.findings`,
  `objective.risk_budgets_source`, `risk` with each asset's share and the
  ratios, and each row's `risk_share`; HRP's solver fields may be null. The
  parameter hash of a request that states no budgets and no linkage is what
  it was.
- **What part 1 leaves.** CVaR and expected shortfall (part 2), and
  Black-Litterman, log utility and robust and resampled mean-variance
  (part 3), remain for #90. `po frontier` is unchanged.

## As built: #90, part 2, CVaR (2026-12-11)

- **Three uses, one program** (the owner). CVaR appears in three places,
  all built from the same Rockafellar-Uryasev block in `optimize/blocks.py`:
  - `po optimize --objective minimum_cvar`;
  - a `[cvar] max` cap in the constraints file, beside any solved objective;
  - the mean-CVaR frontier, `po frontier --risk cvar`.

  The block is `zeta + sum(u) / k` with `u >= -Rw - zeta` and `u >= 0` over
  the scenario rows `R`. Minimized, it is the CVaR exactly. Under a cap that
  does not bind, `zeta` and `u` may stay loose, so the expression's value
  is only an upper bound. A cap's record therefore reads the CVaR of the
  weights found, from the losses sorted, never the program's variable.
  - The tail holds `k = (1 - a) T` scenarios, worked out in `Decimal`, so
    0.95 of 100 is exactly 5. When `k` is not whole, the last scenario
    counts by its fraction.
  - A row may now carry constraints that define its expression, which are
    never relaxed when an infeasible set is diagnosed. While this was being
    built, the solve keyed constraints by row label. A definition therefore
    replaced the condition it defined, and a CVaR cap would not have been
    imposed. Each definition now has a name of its own, and a test fails
    without that.
- **Scenarios and nothing else** (#90's acceptance). There are three
  scenario sets, from #14's estimator:
  - `historical`: the months themselves;
  - `block_bootstrap`: needs `--scenario-count`, `--block-length` and
    `--seed`;
  - `monte_carlo`: needs `--scenario-count` and `--seed`, and expected
    returns.

  `--scenarios` has no default. Minimum CVaR, a `[cvar]` cap and
  `--risk cvar` are each refused without it, and nothing falls back to a
  normal approximation from the covariance. A flag a set does not read is
  refused, and so is a scenario flag without `--scenarios`. Expected returns
  are allowed with any objective when Monte Carlo draws from them.
- **One confidence** (the owner, and a choice made here). `--confidence` is
  0.95 unless stated, and the result says when the default was used. Any
  value strictly between 0 and 1 may be stated. The one value serves the
  objective, a `[cvar]` cap (whose table takes only `max`) and the reported
  figures, so the CVaR solved for and the CVaR shown cannot be measured
  differently.
- **Monthly, never annualized** (the owner). The scenarios are monthly, and
  so are CVaR, VaR and a cap. Scaling a tail loss by sqrt(12) would assume
  the normal distribution CVaR is used to avoid.
- **Figures in `Decimal`.** With `--scenarios`, any objective reports the
  book's and the target's monthly CVaR and VaR, and a frontier reports each
  point's. They are computed in `services/tail_risk.py` from each scenario's
  return, read once as `Decimal`:
  - CVaR is the mean of the worst `k` losses, the last counted in part.
  - VaR is the `ceil(a T)`-th smallest loss.
  - A `[cvar]` cap is checked again on the reported weights, and a target
    over its cap by more than the feasibility tolerance is refused.
  - A tail of less than one scenario is warned of: CVaR and VaR are then
    both the single worst loss.
- **Oracle.** `tests/unit/test_cvar.py` checks minimum CVaR three ways:
  - against skfolio's `MeanRisk(risk_measure=CVAR)` at 0.9, 0.95 and
    0.975;
  - against the same linear program written out by hand and solved by
    `scipy.optimize.linprog` with HiGHS, without CVXPY;
  - against a hand computation in `Decimal` of a fixed portfolio over ten
    fixed scenarios, for a whole tail, a fractional one and one under a
    single scenario.

  CVaR agrees to 1e-8, and the weights to 1e-6, where the minimizer is
  unique. Each frontier point is solved again by `linprog` with its floor.
- **Riskfolio-Lib left out** (the owner). #90 names it beside skfolio, and
  the plan above listed it as a development dependency. Installing it
  brings in some sixty packages, among them numba and llvmlite (about
  170 MB), astropy, matplotlib, plotly, Jupyter, vectorbt, statsmodels and
  arch. The check it would add is already made by an independent
  implementation (skfolio) and by the bare linear program, so it was not
  added.
- **Output.** `po-optimize-1.3` adds:
  - `minimum_cvar`, with the confidence and horizon as its parameters;
  - `tail_risk`: the scenario set's provenance and tail size, the
    confidence and whether it was the default, and the CVaR and VaR of each
    side;
  - `hashes.scenarios`.

  `po-frontier-1.1` adds `risk`, `tail_risk`, each point's `tail`, and the
  rows' `cvar` and `var`. Each new field is null without scenarios, and the
  parameter hash of a request that names no scenarios is what it was.
- **What part 2 leaves.** Black-Litterman, log utility and robust and
  resampled mean-variance (part 3) remain for #90. Expected shortfall is
  CVaR under another name, so nothing is left of it.

## As built: #90, part 3a, Black-Litterman (2026-12-11)

- **Two releases** (the owner). Part 3 is split: Black-Litterman here, and
  log utility and robust and resampled mean-variance next, in a release of
  their own.
- **The posterior** is He and Litterman's, computed in `Decimal` in
  `optimize/black_litterman.py`:
  - `mu = pi + tau Sigma P' (P tau Sigma P' + Omega)^-1 (Q - P pi)`;
  - `Sigma_BL = Sigma + tau Sigma - tau Sigma P' (P tau Sigma P' + Omega)^-1 P tau Sigma`.

  This form inverts `P tau Sigma P' + Omega`, never `Omega`, so a view held
  with certainty (`Omega` = 0) is applied exactly and its portfolio's
  posterior return is its own. Two such views that cannot be told apart
  are refused as singular. The solve is Gauss-Jordan elimination with
  partial pivoting at 34 digits, and the posterior covariance is made
  exactly symmetric from its upper triangle.
- **Omega, view by view** (the owner). A view that states a confidence `c`
  in (0, 1] takes Idzorek's variance, in Walters' closed form,
  `(1 - c) / c x tau p Sigma p'`. A view that states none takes He and
  Litterman's, `tau p Sigma p'`. A confidence of 0 is refused, where
  skfolio replaces it with an epsilon. The output says which was used for
  each view.
- **tau** (the owner) defaults to one over the months the covariance read,
  and the output says it was the default. `--tau` states another.
- **The prior is named, never defaulted** (the owner). `--prior book` reads
  the book's own weights; `--prior FILE.bmk` reads a custom index's declared
  weights, or another index's built composition, on the book's date, and
  records the file's SHA-256. A prior index's assets extend the book at
  weight 0, as a tracking-error benchmark's do. `pi = delta Sigma w`, with
  `--risk-aversion` its delta, which has no default.
- **Views** live in a TOML file of `[[view]]` tables, read by
  `services/optimization_views.py`, absolute (`asset`) or relative
  (`weights`, longs summing to 1 and shorts to -1). Each states:
  - its `return`, annualized and in excess of the riskless rate, the
    equilibrium's basis;
  - its `source` and its `date`, which may not be after the book's;
  - optionally its `confidence`.

  Every key must be known and every number is read as `Decimal`. A view on
  an asset the book (as extended) does not hold, or on cash, is refused. A
  file with no view is refused, and the owner is pointed at
  `--expected equilibrium`.
- **The posterior feeds every method** (#90). Black-Litterman is an
  `--expected` method, and its posterior covariance replaces the estimate
  as the risk model of the solve and of every figure reported. Within it:
  - mean-variance and the frontier read its returns;
  - minimum variance, risk parity, HRP and maximum diversification read its
    covariance;
  - Monte Carlo scenarios are drawn from both.

  Minimum CVaR over historical or bootstrapped scenarios reads neither, so
  it is refused. The estimate is still reported as the covariance, and the
  posterior as a block of its own. `--views`, `--prior` and `--tau` are
  refused without Black-Litterman.
- **A view's posterior need not lie between its equilibrium and its
  return.** When views share assets, or are on correlated assets, one view
  can move another's portfolio past its equilibrium, away from what that
  view says. In the sample, a view lifting ALFA lifts ECHO more than BRAV,
  so a view that BRAV will beat ECHO ends further below its equilibrium.
  This is the posterior, not an error. Each view's equilibrium and
  posterior returns are reported, so it can be seen.
- **Oracle.** `tests/unit/test_black_litterman.py` checks the posterior
  three ways:
  - **Exact fractions.** Against the precision-weighted form,
    `[(tau Sigma)^-1 + P' Omega^-1 P]^-1 [(tau Sigma)^-1 pi + P' Omega^-1 Q]`
    and `Sigma + [(tau Sigma)^-1 + P' Omega^-1 P]^-1`, computed in exact
    fractions with its own elimination. Agreement is to 1e-26.
  - **Idzorek's search.** Against his numerical search for the variance
    that moves a view's unconstrained portfolio `c` of the way to where a
    certain view takes it. Agreement is to 1e-6.
  - **skfolio.** Against skfolio's `BlackLitterman`, on the covariance and
    equilibrium skfolio estimated, for absolute and relative views, with
    and without confidences. Agreement is to 1e-12.
- **Output.** `po-optimize-1.4` and `po-frontier-1.2` add `black_litterman`,
  which holds:
  - delta, tau and whether tau was the default;
  - the prior, with each asset's weight and, for a `.bmk`, its file and
    SHA-256;
  - the equilibrium;
  - each view as written, with its omega and its method, and its
    portfolio's equilibrium and posterior returns;
  - the posterior returns;
  - the posterior covariance with its provenance.

  `hashes` adds `views` and `prior`. A `po optimize` row adds `equilibrium`
  and `posterior`. Every new field is null without Black-Litterman, and the
  parameter hash of a request without it is what it was. A target written
  back with `--write-to` records the views' and prior's hashes in its note.
- **What part 3a leaves.** Log utility (Kelly) and robust and resampled
  mean-variance are part 3b. The posterior's returns and covariance feed
  them as they feed the methods here.

## As built: #90, part 3b, log utility, robust and resampled mean-variance (2026-12-12)

- **Log utility (Kelly)** maximizes the mean of `ln(1 + R_t w)` over monthly
  scenarios, the exact objective, never a mean-variance approximation of it.
  - **Scenarios are required** (the owner), as minimum CVaR's are, and
    expected returns and a risk aversion are refused. Log utility's risk
    aversion is one, and no fractional Kelly is offered.
  - **Clarabel's tolerance is 1e-12** for this objective. Gap and
    feasibility tolerances at the default 1e-8 left the weights 3e-5 from
    the closed form, and at 1e-12 they agree within 1e-9. The tolerance is
    recorded in the solve's options, and a tolerance given to HiGHS is
    refused.
  - **Growth is reported in `Decimal`**, monthly and never annualized, for
    the book and the target. A scenario in which the book loses everything
    or more leaves its growth undefined. The book's figure is then null,
    with a warning, and is never shown as a large negative number.
  - **Oracle.** The coin with p = 0.7 at even odds has f* = 0.4, matched
    within 1e-8. SciPy's SLSQP on six assets, three of them held, matches
    within 1e-6.
- **Robust mean-variance** maximizes the worst expected return in an
  ellipsoid, less the variance term:
  `mu'w - kappa ||F w|| - delta/2 w' Sigma w`, with `F` the symmetric root
  of `Omega`.
  - **`kappa` comes from a stated `--robust-confidence`** (the owner), with
    no default: `kappa = sqrt(chi2.ppf(p, dof))`, where dof counts the
    assets whose expected return is uncertain (`Omega_ii > 0`). Cash has no
    dof.
  - **Omega is read from the expected returns' source** (the owner), and is
    never invented:
    - **Historical:** the sample mean's sampling covariance, in annual
      units. The annual mean is `12 m_bar`, and
      `Var(12 m_bar) = 144 Sigma_m / T = 12 Sigma / T` in the annualized
      `Sigma`, so `Omega = 12 Sigma / T`, not `Sigma / T`. A pairwise
      history reads a different `T` for each pair and is refused.
    - **Black-Litterman:** the posterior covariance less the estimate. This
      is exactly the posterior's uncertainty in its mean, computed in
      `Decimal`.
    - **Equilibrium and supplied** returns state no error, so robust
      mean-variance refuses them.
  - **The worst case is reported in `Decimal`** for the book and the target,
    and a negative quadratic form, from rounding, is clamped to 0.
  - **Precision.** Tightening the tolerance on this second-order cone
    program gives "optimal_inaccurate", so the default is kept. The
    objective agrees with SLSQP within 1e-10, and the weights within 1e-4.
    The same bound applies to maximum diversification in part 1. Omega near
    zero reproduces mean-variance.
- **The robust frontier** (`po frontier --risk robust`, the owner) spaces
  its floors evenly in the worst-case expected return.
  - **The bottom is the minimum-variance solve**, as in the variance
    frontier.
  - **The top reuses the maximum worst-case solve**, and the frontier's
    note says so. At that floor the cone constraint has no interior, and
    solving it again as a floor gave "optimal_inaccurate".
  - **Interior points** hold `gain >= floor`, recorded as
    `worst_case_expected_return_at_least`.
  - **Each point reports its worst case beside its expected return**, and
    the ends are given in the worst case. The expected-return ends are
    null, because the floors are not in expected return.
- **Resampled mean-variance** (Michaud) averages mean-variance targets
  solved on simulated histories.
  - **`--resamples` (2 to 10,000) and `--resample-seed` are both stated**
    (the owner), and neither has a default.
  - **The seed is its own flag, not `--seed`.** A shared seed would draw
    the first resample from the same PCG64 stream as Monte Carlo scenarios,
    so the two would read the same months.
  - **Each draw** has T months, T being the months the covariance read. It
    is drawn from the multivariate normal at the stated expected returns and
    covariance, both de-annualized, over the assets with variance. Cash
    keeps its expected return and has no variance.
  - **Each draw is estimated by the same estimators** (the owner): the
    sample mean, and the requested covariance method with its lambda,
    annualized. This holds whatever the source of the stated returns: the
    draws are centred on them, then estimated again.
  - **The target is the average of the draws' solves.** Each solve is
    under the same constraints, through one compiled problem with
    parameters for the draw. An infeasible draw is diagnosed as a single
    solve is. The average is checked against every constraint row by row.
    Each weight's spread is its standard deviation across the draws
    (ddof = 1).
  - **The solver fields of `diagnostics` are null.** The fewest and most
    iterations and the worst violation are in `resampling` instead.
  - **Oracle.** A hand-written replication of the draws and solves matches
    within 1e-6. With T = 1,000,000 the average converges to the single
    solve within 0.01.
- **Output.** `po-optimize-1.5` adds:
  - `robust`: kappa, dof, the Omega source and method, Omega itself, and
    the worst case for the book and the target;
  - `log_utility`: the scenario count, and the growth of the book and the
    target;
  - `resampling`: the count, seed, generator, observations and estimators,
    each weight's spread, and the solves' diagnostics;
  - each row's `spread`.

  `po-frontier-1.3` adds `robust`, each point's
  `worst_case_expected_return`, and the frontier's worst-case ends. Every
  new field is null where it does not apply. The parameter hash of a
  request that states none of the new flags is unchanged.
- **#90 is complete** with this part. What remains of `po` waits on fafnir:
  a factor covariance (ADR 0058) and forecast inputs (ADR 0063).

## As built: the golden files and the CPU (2026-12-13)

CI's `test_the_robust_target_matches_its_golden_file[json]` and
`test_the_resampled_target_matches_its_golden_file[json]` failed on some
runs and passed on others, with no change between them.

- **Cause.** numpy and scipy each bundle OpenBLAS built with `DYNAMIC_ARCH`,
  which picks its kernels by the CPU it finds. The SkylakeX kernels an
  AVX-512 machine gets and the Haswell kernels an AVX2 machine gets sum in
  different orders, so the same solve differs in its last digits. GitHub's
  runners are not all one CPU, and the golden files had been written on an
  AVX-512 machine. On one machine, with `OPENBLAS_CORETYPE` set to each
  kernel, exactly those two tests failed under Haswell and Zen and passed
  under SkylakeX. Zen and Haswell give the same bytes.
- **How far apart.** Clarabel's interior point carries the difference
  through its iterations, so it reaches about 1e-11 in a weight of the
  robust solve, not one unit in the last place. The JSON's unrounded fields
  (a constraint's value, the expected return and volatility, the worst case)
  differ there, and the robust target's BRAV weight rounds to 0.8402114867
  under one kernel and 0.8402114868 under the other: §7's rounding boundary
  does not absorb it.
- **Fix.** Every test run uses one kernel. `tests/conftest.py` sets
  `OPENBLAS_CORETYPE=Haswell` unless it is already set, so `make test`,
  CI and a bare `pytest` all pin it, and every CLI a test starts inherits it.
  Any x86-64 CPU with AVX2 runs Haswell's kernels. The two golden files were
  regenerated under it, and `PORTABLE_REGENERATE_GOLDEN=1` refuses to write
  a golden file under any other kernel. Only tests changed; `po` itself
  sets nothing.
- **What this leaves open.** Invariant 6 holds for `po` on one CPU kernel,
  not across machines: the owner's `po optimize` on an AVX-512 machine and
  on an AVX2 one can differ in the last digits of a float and, rarely, in
  the last reported digit of a weight. Making `po`'s output
  identical across CPUs, for example by pinning the kernel inside `po` or
  rounding what is now reported unrounded, would be a decision of its own.

## As built: the covariance in `Decimal` (2026-12-13)

[ADR 0067](0067-risky-ex-ante-risk-of-the-book.md) §3, accepted by the
owner, moved the covariance estimators of §3 to `Decimal`, in
`optimize/covariance.py`, for `po` and `risky` alike. A covariance is no
longer summed by OpenBLAS, so it is the same bytes on every CPU; the
solves that read it are not, so the section above still holds for them. `po`'s golden files moved in the sixteenth
digit of unrounded fields, and no reported weight moved. Resampling's
draws keep the numpy estimators. ADR 0067's as-built section has the
detail.

## As built: the tax model's scale, and a solve held to its bound (2026-12-13)

`po rebalance --to policy --tax-per-dollar-moved 0.05` on a two-account
household of 386,666.00 sold the IRA's whole BRAV, a class already under its
target, and took the book from 30,135.70 off target to 110,614.70, with
status optimal and "-4 iterations". `po propose --tax-aware` did the same on
another target. The replay agreed with the solve, because the replay checks
the trades against the solve's own estimate, not against the optimum.

- **Cause.** §5 put the objective "over the value of the portfolio", and
  `optimize/tax_aware.py` divided it by the book's value. On this book a
  dollar off target at λ = 0.05 then cost 6.5e-8 and the tie-break 1.5e-10 a
  unit: under HiGHS's own tolerances (1e-7 for a cost, its log warns of
  "excessively small costs"). HiGHS's presolve reduced the program to nothing,
  claimed a bound of 2.5e-4, and postsolved to a point that costs 1.4e-2,
  with a gap reported as 0. The same captured program with presolve off, or
  through SciPy's HiGHS, gives 7.3e-4, the true optimum. Every HiGHS from
  1.11 to 1.16.1 does the same, and so does the model read straight from its
  MPS file, so CVXPY's interface is not the cause.
- **Presolve off is not the fix.** With the costs divided by a further 100,
  a book of about $39 million, presolve off also returns a point that is
  not optimal. The tie-break, too, sat under the tolerances on every book,
  so it never separated anything: `po rebalance --max-holdings 1` in
  `tests/integration/test_po_rebalance.py` had bought a hundred BND where
  sixty leave the same $4,000 off target and trade less.
- **Fix: the objective is solved in dollars.** Every term already is a
  dollar figure; it is no longer divided. A tolerance of 1e-7 is then a
  ten-thousandth of a cent, on any size of book. The objective the proposal
  reports was always in dollars and does not change. `TaxModel.scale` stays,
  to refuse a book worth nothing.
- **Guard 1, in `program.solve`: an integer solve is held to its own dual
  bound.** The objective is evaluated by CVXPY on the returned point, not
  read from HiGHS, and must be within the gap HiGHS is told to close of the
  bound it reports: `mip_rel_gap` 1e-4 and `mip_abs_gap` 1e-6, HiGHS's
  defaults, now set and recorded among the options. The allowance is
  measured against the objective's size or one, whichever is larger, so it
  is never tighter than HiGHS's own rule. A solve outside it is refused,
  `PT-E-OPT-NOT-OPTIMAL`. This catches the defect above.
- **Guard 2, in `solve_tax_model`: never worse than not trading.** Where
  not trading breaks no constraint (no account under its cash floor, no
  class bounded below nothing, no account already over `--max-holdings`),
  its objective is worked in `Decimal` from the model's own inputs: λ times
  the dollars off target the book stands at, plus its drag. A solve whose
  objective is above it by more than the same allowance is refused,
  `PT-E-OPT-NOT-OPTIMAL`. It does not read the solver's bound, so it holds
  where the bound is wrong.
- **Iterations.** HiGHS marks a method it never ran -1, and CVXPY summed
  those in: "-4 iterations" was four methods not run. The count is now the
  sum of the methods that ran.
- **What moved.** On the household above: 7,390.30 off target after, with
  428 BRAV bought from idle cash and the 300 CHAR bought on 2025-12-01 sold
  at a loss of 189.00. The `--max-holdings 1` test now buys sixty BND. A
  fractional buy and its sale can come back a millionth apart, as `_quantity`
  floors the one and rounds the other; the test that held them equal now
  holds them within a millionth.
- **What this leaves open.** The defect in HiGHS's presolve, on a badly
  scaled program, is not reported upstream from here. A tie-break of 1e-6 a
  dollar on an instrument priced under ten cents is still under 1e-7 a unit,
  and is not separated; the guards above bound what that can cost.

## Consequences

- **`portable` becomes pure Python.** The build, CI and `CLAUDE.md` lose
  their C++ sections. "Some tools are Python front-ends over C++ back-ends"
  stops being true.
- **New runtime dependencies:** CVXPY, Clarabel, HiGHS, numpy and scipy, for
  `po` only. They are installed with `portable` and imported only by
  `optimize/`.
- **New development dependencies:** skfolio. Riskfolio-Lib was planned and
  left out (see "As built: #90, part 2").
- **`risky`'s covariance (#21)** comes from `optimize/estimate.py` and is not
  written twice.
- **`rtrimble13/po` is not a dependency.** Its feature list and good habits
  are carried over: diagnostics on every result, input hashes, typed errors,
  and an "explain" of active constraints.

## Alternatives considered

- **Integrate `portopt`** (ADR 0060). Its solver cannot express the tax
  model, hard group limits or integer constraints without new C++ for each,
  and its CVaR is approximate.
- **Write the optimizer in C++ from scratch.** That rebuilds what Clarabel and
  HiGHS already are, for no speed the problem sizes need.
- **Adopt Riskfolio-Lib, PyPortfolioOpt or skfolio as the engine.** Each
  covers the textbook methods, but none models lots, accounts, tax schedules
  or wash sales. The tax problem would end up as constraints injected into
  another library's CVXPY problem, coupled to its internals. They are more
  valuable as independent oracles than as the thing being checked.
- **A separate weights file as the allocation input.** It would be a second
  format, with no history, no prices, and no path to being a benchmark.
  `.bmk` already holds dated, validated weights.
- **Keep the C++ toolchain against a future need.** That would mean scaffolding
  with no caller, a compiler on every install, and CI jobs proving it builds.
  A real need, when measured, can bring it back with its own ADR.
