# ADR 0062 — Forecasts are read through `duk`, and no forecasting engine lives here: `po` and `risky` take expected returns, volatility, VaR, CMAs and asset-class covariance from fafnir's forecast platform

- **Status:** Proposed (2026-12-06), as a planning decision. Nothing is built by it.
  It is reviewed with the forecast platform's planning set at that project's gate
  G1, and becomes Accepted when the owner accepts it
- **Date:** 2026-12-06
- **Milestone:** none in this repository. It records a dependency of v0.3 (`po`,
  estimation) and v0.4 (`risky`) on another project, fafnir's forecast platform
  ("Operation Fafnir — Forecasts"), whose master roadmap is in fafnir:
  [operation-fafnir-forecasts-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-forecasts-master-roadmap.md)
- **Governs:** `CLAUDE.md` invariants 1, 6, 9, 10 and 11; the placement rules for
  `providers/fafnir.py` and for business logic; the "supplied" expected returns of
  [ADR 0061](0061-po-from-first-principles.md) §3
- **Depends on:** [ADR 0032](0032-fafnir-through-duk-alone.md) (fafnir through
  `duk` alone), [ADR 0005](0005-decimal-representation-and-rounding.md) (decimals
  and the rounding boundaries),
  [ADR 0058](0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md)
  (the pattern this ADR follows), [ADR 0061](0061-po-from-first-principles.md)
  (`po`'s estimation, and floats confined to `optimize/`)
- **Relates:** [ADR 0048](0048-policy-allocation-and-drift.md) (declared asset
  classes), [ADR 0050](0050-benchmark-construction.md) (`.bmk`),
  [ADR 0051](0051-risk-figures.md) (the risk figures `pert` computes from the
  portfolio's own returns)
- **R-IDs:** RV5, RV13 (the forecast platform's requirement IDs, defined in its
  master roadmap)

## Context

### What is being built elsewhere

fafnir is gaining a forecast platform. A new tool, `norn`, in its own repository,
on `fu`'s pattern, computes return and volatility estimates and forecasts from
fafnir's data. fafnir stores them, scores every forecast against what actually
happened, and serves them through `duk forecast`. Phase A, which does not depend on
the factor platform, gives:

- realized estimates of return and volatility, per security and aggregate;
- volatility forecasts: EWMA as the benchmark, GARCH(1,1)-t, GJR(1,1)-skew-t and
  HAR-RV, at horizons of 1 to 252 sessions, for common stock, ETFs and funds while
  they trade;
- VaR and expected shortfall at 95% and 99% over 1 and 10 days;
- security-return benchmarks: a James–Stein shrunk mean and a CAPM-implied return,
  at 21, 63, 126 and 252 sessions, from month-end origins;
- capital market assumptions (CMAs) for asset classes at 3, 5 and 10 years, with
  bands, stated assumptions and an asset-class covariance (Ledoit–Wolf and EWMA);
- the accuracy of every forecast against its benchmark.

Phase B, after fu's factor backfill, adds factor-based security risk and
factor-implied expected returns. Phase C adds inflation and growth inputs to the
CMAs; until then those are fixed assumptions in the model's configuration.

`duk forecast models|series|runs|realized|vol|var|returns|cma|covariance|accuracy|diagnostics`
serves them, with `--as-of`, `--horizon`, `--model`, `--level`,
`--provenance live|backfilled|any` and `--run`. That is the platform's milestone
VM-A9. Every row carries its run. Every run records its model version,
configuration hash, code versions and input lineage. Every forecast is `live`
(made on its origin's night) or `backfilled` (reconstructed later). A target that
spans a delisting stays pending until fu's imputed return is loaded. Input
data-quality flags are carried on the forecast, never used to drop it.

The project lists `po` and `risky` among its consumers (its RV13), and asks
`portable` to record how they will read the forecasts, and that no forecasting
engine lives here. It changes nothing in `src/`.

### What `portable` has, and plans

- **`po`** (v0.3, [ADR 0061](0061-po-from-first-principles.md)) estimates, in
  `portable_core/optimize/estimate.py`, from the held securities' own adjusted
  returns:
  - a sample, Ledoit–Wolf, OAS or EWMA covariance;
  - historical, equilibrium and Black–Litterman expected returns;
  - "or supplied" expected returns, a source with no format yet.
- **`risky`** (v0.4) plans volatility and covariance, VaR and CVaR with exception
  backtesting, and stress tests, sharing `po`'s estimation. None of it is built.
- **`pert risk`** ([ADR 0051](0051-risk-figures.md)) computes realized figures
  from the portfolio's own monthly returns. It forecasts nothing, and this ADR does
  not touch it.
- **[ADR 0058](0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md)**
  settled the same question for factor data: read through `duk` in
  `providers/fafnir.py`, as decimal text, keyed on `security_id`; no factor
  mathematics here.

### Why a forecasting engine does not fit here

- **Invariant 1.** Fitting GARCH or HAR models is binary floating-point arithmetic.
  ADR 0061 allows floats only in `optimize/`, and only for solving and estimating
  for one optimization, not for a forecasting service.
- **A forecast needs a track record.** A forecast is worth what its record against
  realized outcomes shows, and the record needs stored, point-in-time forecasts
  scored at maturity across thousands of series. That is the platform's whole
  design (walk-forward fits, live and backfilled labels, pending targets). A model
  fitted inside `po` at optimization time has no record and cannot get one.
- **One number per question.** The same forecasts feed backtests, CMAs, research
  skills and fafnir's own reports. A second engine here would disagree with them.
- **ADR 0032.** Every fafnir read is a `duk` command. A capability `duk` lacks is
  added in fafnir.

## Decision

### 1. No forecasting engine in `portable`

`portable` does not fit volatility models and does not build capital market
assumptions or VaR models. It does not run, store or score forecasts. ADR 0061
§3's estimators stay as decided: they estimate from the held securities' own
returns for one optimization, record their source and window, and are labelled
as estimates. When a forecast from the platform is wanted, it is read, not rebuilt.

### 2. Forecasts arrive through `duk forecast`, in `providers/fafnir.py`, as decimal text

When `portable` first needs a forecast it gains reads in `providers/fafnir.py`, and
nowhere else, each a `duk -S db forecast …` command with `--json` and decimal-text
output, as ADR 0032 requires of every fafnir read and as the price and factor reads
do with `--exact`:

| What | Read | For |
|---|---|---|
| Expected returns of securities | `duk forecast returns` — Phase A's benchmarks (James–Stein shrunk mean, CAPM-implied); Phase B's factor-implied returns | `po`'s supplied expected returns |
| Capital market assumptions | `duk forecast cma` | `po`'s supplied expected returns for an allocation across asset classes |
| Asset-class covariance | `duk forecast covariance` | `po` over asset classes |
| Volatility | `duk forecast vol` | `risky` |
| VaR and expected shortfall | `duk forecast var` | `risky`, per security, beside its own portfolio figures |
| Accuracy | `duk forecast accuracy` | the track record any report built on a forecast states |

- No SQL, no database driver, no read of the forecast store's Parquet files or of
  norn's run artifacts.
- A capability `duk forecast` lacks, decimal-text output included, is added to
  `duk`, in fafnir, not worked around here.
- A security-level covariance is not among them. The platform has none of its own;
  it is ADR 0058's factor path or ADR 0061's sample estimators.

### 3. `po`'s "supplied" expected returns gain a source

ADR 0061 §3's "or supplied" gets its first defined form, a named source on the
estimate:

- **`fafnir-forecast-returns`**: `duk forecast returns`, per security. In Phase A
  the platform's two benchmarks; in Phase B its factor-implied returns, which must
  beat those benchmarks out of sample before the platform promotes them.
- **`fafnir-forecast-cma`**: `duk forecast cma`, per asset class, for an
  allocation across classes. The owner's asset classes (ADR 0048) are mapped to the
  platform's classes by a declared mapping, never by inference from names. A class
  without a mapping, or one the platform has no proxy for, is refused.

The source is chosen explicitly, never as a default. The estimate record carries
it with everything in §5.

### 4. Values are decimal text, keyed on `security_id`, converted at the one boundary

- Values are read from decimal text straight into `Decimal` at `portable_core`'s one
  conversion boundary (ADR 0005), and anything else is refused, as the price reads
  already do. A rate is a rate path under invariant 1, so a forecast is never a
  float outside `optimize/`.
- Inside `optimize/`, a forecast becomes a float only through the explicit,
  marked conversion ADR 0061 §6 prescribes, from the `Decimal`'s string.
- Security rows are keyed on fafnir's `security_id`, and an instrument is matched by
  that id, never by ticker (ADR 0058 §3). CMA and covariance rows are keyed on the
  platform's asset-class code, through the mapping in §3.
- A holding the platform does not cover has no forecast. A report says which, and
  their share of market value. It never assumes zero or borrows another security's
  (invariants 9 and 10).

### 5. Every figure keeps where it came from

Every forecast `portable` reads keeps what the platform states about it:

- the model name, version and configuration hash;
- the `run_id`;
- the origin and the horizon;
- `live` or `backfilled`;
- any data-quality flag carried on it.

The estimate record of ADR 0061 §3 carries them, and every report or proposal built
on a forecast prints them (invariant 6). `--as-of` is passed to `duk forecast
--as-of`, so no forecast with an origin after it is read. Because a later promotion
can serve another run for the same origin, the run ids read are recorded. A
reproduction pins them with `--run`.

### 6. A forecast is refused, never substituted

A forecast that is **missing**, **pending**, or **flagged** stops the command with
a precise message and a non-zero exit (invariant 9). Flagged means the platform
carries a data-quality flag on it. It is never replaced by:

- another model's forecast;
- the historical mean of ADR 0061 §3;
- the prior origin's forecast;
- zero.

Whether the owner may accept a flagged forecast by an explicit flag is for the ADR
that builds the reads. Refusal is the default, and silent substitution is never
allowed.

### 7. Outside the performance record

Forecasts, CMAs, ex-ante volatility and VaR are not performance. They are
theoretical inputs. Anything built on them is labelled theoretical supplemental
information and is never linked to the portfolio's track record (`PORT-GIPS-J04`;
ADR 0061 §10). Nothing here describes `portable`, its methods or its output in
terms of the GIPS standards, and `docs/gips-standard.md` is unchanged by this ADR
(invariant 11).

### 8. No code until the platform delivers

None of this is built before fafnir releases `duk forecast` (the platform's VM-A9)
and its history is loaded and reviewed (its VM-A11), and before `portable`'s own
milestone takes the work up: v0.3 item 1's estimation (#14) for `po`, and v0.4 for
`risky`. The forecast platform project changes this repository's roadmap,
`CLAUDE.md`'s ADR table and this ADR, and no code.

### 9. What the ADR that builds the reads must decide

Each needs an answer before code. None is answered here.

1. **Horizon.** Which served horizon matches an optimization's horizon. Whether any
   conversion between horizons is allowed, by what stated rule, or whether a
   mismatch is refused.
2. **How a float-estimated figure is shown in a `Decimal` report**, as ADR 0058
   §5.1 asks for factor data: what precision the figures carry, and where they are
   rounded.
3. **The asset-class mapping's form and where it is stored**, a `.port` table or a
   file, and how a change to it is dated.
4. **Combining per-security figures.** The platform's VaR and expected shortfall are
   per series. A portfolio VaR in `risky` is never their sum. It needs a covariance
   (ADR 0058's factor path, or ADR 0061's sample estimators) or `risky`'s own
   historical method. Which one, and how the platform's figures are shown beside it.
5. **Staleness.** How old the latest origin may be against `--as-of`, per family:
   daily for volatility, month-end for returns and CMAs.
6. **Live against backfilled, and fallbacks.** Whether a proposal may rest on
   backfilled forecasts, and how a report shows the difference in their records.
   Whether a forecast the platform's fallback rule produced is used as served or
   refused.
7. **Minimum fafnir version** for the reads, as for `duk mc`.

## Test obligations

None now: nothing is built. When the reads are added, these bind them:

- `tests/unit/test_layering.py`: nothing fafnir-shaped outside
  `providers/fafnir.py`, and no SQL in it;
- the no-float lint over `src/`, with no marker in the money-critical packages;
- a missing, pending or flagged forecast is refused with a non-zero exit, never
  substituted (a test that fails without the refusal);
- a forecast with an origin after `--as-of` is never read;
- every report or proposal built on a forecast prints its model version, run id and
  provenance.

## Consequences

- `po` gains a source of expected returns with a measured track record, and `risky`
  gains volatility and VaR forecasts for funds and ETFs as well as stocks, which the
  factor model alone does not cover.
- They cannot be built until another project delivers. Their inputs inherit that
  platform's limits, which any report built on them must state:
  - prices are not bitemporal, so backfilled forecasts saw data repaired later;
  - targets that span a delisting are pending until fu's backfill is loaded;
  - CMA inflation and real growth are fixed assumptions until Phase C;
  - long horizons have few independent observations;
  - ten-day VaR scales the one-day distribution;
  - nothing exists before 2001-01-02.
- One more `duk` capability to track: `portable` will require a minimum fafnir
  version for the forecast reads.
- ADR 0061 §3's estimators keep their place. An optimization states which source
  each estimate came from, so two proposals on different sources cannot be confused.

## Alternatives considered

- **Fit volatility models in `risky` or `po`.** No dependency on fafnir. Rejected: a
  second engine that disagrees with the warehouse, with no stored, scored track
  record, and binary floating point outside where ADR 0061 confines it.
- **Read the forecast store's tables or files directly.** Faster for bulk reads.
  Rejected by ADR 0032: every fafnir read is a `duk` command.
- **Supplied expected returns from a user file only.** Keeps `po` independent of
  the platform. Kept as possible, but not as the only source: a typed-in return has
  no provenance or record, and the platform's does.
- **Use the platform's forecasts as `po`'s default.** Convenient. Rejected: the
  source of expected returns is the most consequential choice in a mean–variance
  problem, and it is stated, never defaulted.
- **Substitute the historical mean when a forecast is missing.** Keeps a proposal
  running. Rejected by invariants 9 and 10: a plausible substitute is a wrong number
  that looks right.
- **Change nothing and write nothing.** The roadmap would still imply that `risky`
  builds its own volatility forecasts and that "supplied" returns have no source,
  and the next session would rediscover the dependency.
