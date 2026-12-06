# ADR 0062 — Economic indicators are read through `duk`, as of a stated date, and no macro engine lives here

- **Status:** Proposed (2026-12-06), awaiting the owner's Gate B review of the planning set of Operation Fafnir: Economic Indicators. Nothing is built by it. Its number is proposed and is claimed when it merges
- **Date:** 2026-12-06
- **Milestone:** none in this repository. It records a possible dependency of v0.3 (`po`), v0.4 (`risky`) and `pert`'s reporting on another project, whose master roadmap is in fafnir: [operation-fafnir-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md). That project calls this repository's part milestone EI-11
- **Governs:** `CLAUDE.md` invariants 1, 6, 9 and 10; the placement rules for `providers/fafnir.py` and for business logic
- **Depends on:** [ADR 0032](0032-fafnir-through-duk-alone.md) (fafnir through `duk` alone), [ADR 0005](0005-decimal-representation-and-rounding.md) (decimals and the rounding boundaries), [ADR 0061](0061-po-from-first-principles.md) (floats confined to `optimize/`)
- **Relates:** [ADR 0058](0058-factor-data-is-read-through-duk-and-no-factor-engine-lives-here.md) (factor data, the precedent this ADR follows), [ADR 0051](0051-risk-figures.md) (the risk-free rate `pert risk` uses), [ADR 0052](0052-one-page-summary.md) (the summary's supplemental section)
- **R-IDs:** EI-R2, EI-R3, EI-R4, EI-R5, EI-R11, EI-R15 (the operation's requirement IDs, defined in its master roadmap)

## Context

### What is being built elsewhere

fafnir is gaining U.S. economic indicators. The owner's Gate A decisions
(fafnir `doc/plans/indicators-decision-brief.md`, "Gate A decisions") set
the scope:

- 27 core series and two recession labels (`USREC`, `USRECM`), from FRED and
  ALFRED first, and from BLS and BEA only where FRED lacks a series. No paid
  data.
- **Every vintage is kept**, never overwritten. A value is stored with the
  date it became available, the release time where known, and how that date
  was found (`vintage_source`: `alfred`, `observed`, `calendar`, `lag_rule`
  or `derived`).
- **Three panels**, leading, coincident and lagging, with effective-dated
  membership.
- **Three composites** in the Conference Board style (milestone EI-13),
  computed for each as-of date so that each has vintages.
- **A regime model** (EI-14): Markov switching on the composites, estimated
  in `fu` and stored in fafnir as a versioned derived series. It gives
  filtered probabilities only, from as-of panels. It classifies the present
  and does not forecast.
- **A read surface** (EI-6):
  `duk macro series|panel|obs|vintages|calendar`, the same reads over
  fafnir's HTTP API and MCP, and vendor modes (`-S fred|bls|bea`) that run
  `dismal` and store nothing.
  - A bulk read must say `as_of` or `latest`.
  - The CLI defaults to latest and says so.
  - Every answer carries a lineage block: source, agency release, vintage,
    ingestion run, landing payload and `dismal` version (EI-R4).

fafnir's proposed ADR 0032, its vintage and availability standard, sets the
default trading rule: a value published on day d is usable from the next
session after d, as fafnir's `mart.fn_risk_free` already does for Treasury
rates. A same-session opt-in may come later. That ADR is fafnir's, and is
not [this repository's ADR 0032](0032-fafnir-through-duk-alone.md).

The operation's guardrails leave fafnir's Treasury objects untouched: the
indicator registry and vintage tables sit beside `core.economic_series`, and
Treasury reads stay byte-for-byte unchanged.

Gate A asked what `portable` should do (question Q12). The answer: this ADR
and a roadmap entry, and no code.

### What `portable` has, and plans

- **No macro reads.** `providers/fafnir.py` runs six `duk` commands: `th`,
  `ph`, `ca`, `mc`, `tc` and `yc` (`DUK_COMMANDS`).
- **`po` (v0.3) names no macro source.** ADR 0061 §3 lists four sources of
  expected returns: historical, equilibrium (π = δΣw), Black–Litterman
  views, and supplied. A capital market assumption built from macro data is
  none of them.
- **`risky` (v0.4) does not ask for macro data.** The roadmap lists exposure
  analytics, VaR and CVaR, stress testing and historical replays, greeks and
  duration. The word "macro" appears in neither the roadmap nor any ADR. So
  what follows records a possibility, not a need on record.
- **`pert`'s risk-free rate is an index.** `pert risk` computes the Sharpe
  ratio over a T-bill total-return index built by `bmk` and assigned with
  `pt risk-free assign` (ADR 0051 §3). Its name travels with every figure
  (`PORT-GIPS-F05`).

**An observation, and nothing more.** `FafnirProvider.risk_free_rate()`
reads `duk -S live yc`, and nothing in `src/` calls it; only
`tests/unit/test_fafnir_through_duk.py` does. Its docstring, the module
docstring and `docs/market-data.md` say the warehouse holds no Treasury
data, which stopped being true when fafnir's ADR 0027 loaded Treasury rates
from FRED. This ADR proposes no change to that method or those texts.

### Why a macro engine does not fit here

- **Invariant 1.** Standardising a component by its own expanding-window
  volatility, cumulating a composite and fitting a Markov-switching model are
  binary floating-point arithmetic. The no-float lint rule accepts no marker
  in `services/`, where business logic lives. `optimize/` admits floats, but
  for estimating a portfolio's own inputs (ADR 0061), not for building a
  second macro model.
- **The vintages live in the warehouse.** An as-of read is only as good as
  the vintage history behind it, and that history is fafnir's, loaded
  nightly and checked by its DQ. A `.port` holds one portfolio's record.
- **More than one consumer.** The same panels, composites and regimes feed
  `fu`'s diagnostics, alpha-tango's skills and, later, `po` and `risky`. A
  composite or regime computed inside `portable` would be a second, different
  one. ADR 0058 rejected a second factor model for the same reason.

## Decision

### 1. Indicators reach `portable` only through `duk macro`, in `providers/fafnir.py`

When `portable` first needs an indicator, it gains reads in
`providers/fafnir.py`, and nowhere else. Each read is a
`duk -S db macro …` command with `--json` and exact decimal output, as
ADR 0032 requires of every fafnir read:

- **No other path.** No SQL, no database driver, no read of fafnir's tables
  or files, no `dismal`, and no request to FRED, ALFRED, BLS or BEA.
- **Never a vendor mode.** `duk -S fred|bls|bea macro …` reads live vendor
  data and stores nothing, so the answer has no vintage that can be read
  again. It cannot meet invariant 6.
- **A missing capability is added to `duk`, in fafnir.** It is not worked
  around here.
- **`DUK_COMMANDS` gains `macro`.** `portable` will require a minimum fafnir
  version for it, as it does for `duk mc`. A `duk` without it stops the run
  with its usage error, and the remedy names the version.

### 2. Every read names its as-of date, and `portable` never asks for latest

- **Every read passes the command's `--as-of`.** Every `portable` command
  already sets that date explicitly. `portable` never asks `duk` for
  `latest`, and never relies on the CLI's default, which is latest. A
  latest read changes whenever a series is revised, so the same command
  would print different bytes on different days (invariant 6).
- **The availability rule is fafnir's.** `portable` takes the rule that
  fafnir's proposed ADR 0032 defines, as fafnir applies it: by default, a
  value published on day d is usable from the next session after d. It does
  not re-derive availability, and it does not use a same-session opt-in. A
  later ADR may decide otherwise for a stated use.
- **The answer is checked against the question.** The as-of date in the
  answer's lineage block must equal the date asked for, and no row's
  availability date may fall on or after it. An answer that fails either
  check is refused, not read (invariant 9). The `yc` read already refuses a
  nearest-date fallback on the same reasoning.
- **Values dated by a lag rule stay excluded.** fafnir excludes
  `vintage_source = lag_rule` values from real-time reads by default: their
  dates are conservative, but their values are revised. `portable` keeps
  that default. Including them would take a flag on the command, and a
  disclosure on every figure built from them.

### 3. Every value carries its vintage and its lineage

A row keeps everything the read states about it:

- the series and its observation date;
- the value;
- the availability date, the release time where known, and the
  `vintage_source`;
- the lineage block;
- for a composite or a regime, the model or method version and the run that
  produced it.

Any output built on an indicator prints them: as fields in `--format json`,
and as a note in `table` and `markdown`. A figure can then be traced to the
vintage behind it.

### 4. Values cross as decimal text, parsed in one place

Indicator values enter `portable` as canonical decimal text, never as JSON
numbers (invariant 1):

- **The parse is in `providers/fafnir.py`.** Each value goes through the
  module's `_exact`, which reads it with `portable_core.decimals.from_text`,
  the same path prices and corporate actions take. Anything that is not
  decimal text is refused.
- **A missing value is `None`**, never zero (invariant 10).
- **Floats appear only in `optimize/`.** There a `Decimal` becomes a float
  through its string, with the no-float rule's marker and its reason
  (ADR 0061 §6).
- **Exact about the text, not the estimate.** A composite or a regime
  probability is a floating-point estimate in fafnir or `fu`. Reading its
  text into `Decimal` is exact about the text only, as ADR 0058 §5 question 1
  says of factor data. A report that shows one says what precision it
  carries.

### 5. Where indicators would be used, and none of it is built now

| Use | CLI | Milestone here | What it would read |
|---|---|---|---|
| Capital market assumptions: expected returns and covariances conditioned on the regime | `po` | v0.3 or later; on no item today | the regime series (EI-14) and the panels (EI-4), as of the proposal's date |
| Scenario analysis: historical replays chosen by indicator state, and macro stresses | `risky` | v0.4; on no item today | the panels, the composites (EI-13) and the recession labels, as of `--as-of` |
| Reporting context: the macro state beside a period's return | `pert` | none | the panels or the regime series, as of each period end |

- **`po`.** Regime-conditional expected returns and covariances would be a
  fifth source beside ADR 0061 §3's four. They would be estimated in
  `portable_core/optimize/estimate.py`, where floats are allowed:
  - the arithmetic is `portable`'s, and the regime is `fu`'s, read as
    published;
  - it uses the filtered probability as of the proposal's date, and never
    projects it forward with the model's transition matrix, because that
    would be a forecast (EI-R15);
  - every estimate records the regime model's version, the as-of date and
    the vintages it read, beside ADR 0061 §3's source, window, method and
    input hash;
  - a proposal stays theoretical supplemental information, never linked to
    the track record (`PORT-GIPS-J04`, `PORT-GIPS-I11`).
- **`risky`.** A historical replay may choose its windows by indicator state
  or by NBER dates. A choice made after the fact is legitimate for a replay,
  and it is still read as of `--as-of`, so it is deterministic. A stress
  through macro sensitivities would need macro betas that fafnir serves.
  None is planned: `fu`'s macro diagnostics (EI-7) run on demand and are not
  stored. That is a question for a later ADR.
- **`pert`.** Context only, in the supplemental section (`PORT-GIPS-H08`),
  kept apart from every return and risk figure.

### 6. No GIPS-modelled figure changes, and the risk-free path is unchanged

- **No indicator enters any GIPS-modelled figure.** That covers the
  time-weighted return, the money-weighted return, the benchmark and active
  return, the three-year standard deviation, the Sharpe ratio, drawdown,
  tracking error, the information ratio and capture. It also covers the
  after-tax figures, which follow the USIPC standards.
- **The risk-free rate is the series assigned with `pt risk-free assign`**
  (ADR 0051 §3), named on every figure that uses it (`PORT-GIPS-F05`). A
  bill yield or a term spread that `duk macro` serves is never accepted in
  its place.
- **Treasury reads stay byte-for-byte unchanged.** `risk_free_rate()` and
  its `duk yc` argument list are not touched by this ADR or by any read it
  allows. Under the operation's guardrail, fafnir leaves its Treasury
  objects untouched too, so `duk yc` answers as it does today.
- **No indicator is a benchmark.** A benchmark is a total-return series
  (`PORT-GIPS-G01`), and an indicator is not a return series.
- **`docs/gips-standard.md` is unchanged by this ADR.**

### 7. What `portable` will not do

- **Store indicators.** There is no indicator table in a `.port` or a `.bmk`,
  no migration and no cache. The vintages live in fafnir, and a copy would
  be a second store that can drift from it. A report or a `po` proposal may
  print the values it used, with their lineage. That is output, not storage.
- **Build a macro engine.** No composites, no standardisation, no diffusion
  index, no regime estimation and no macro betas. Estimation is `fu`'s, and
  the derived series are fafnir's. `portable` also computes no transform
  from levels: a year-on-year change must use both months as known at the
  same as-of date, and fafnir's transforms on read already do that (EI-4).
  `portable` asks `duk` for the transform it needs.
- **Forecast.** No nowcast, and no projection of an indicator, a composite
  or a regime (EI-R15).

### 8. What a later ADR must decide before any of it is built

Each is a question for the ADR that brings in the first consumer. None is
answered here.

1. **Which series, which panel, which grid.** Native frequency, month-end or
   NYSE session. How old a value may be against `--as-of` (fafnir's
   `age_days`) before the read is refused.
2. **How a regime-conditional estimate is formed.** How returns are
   weighted by the regime as known on each date, and how few observations
   in a regime are too few, which must be refused rather than estimated.
3. **How an estimated figure is shown** in a `Decimal` report: its
   precision, and where it is rounded (ADR 0005).
4. **Whether a value dated by a lag rule may ever be included,** and how it
   is disclosed.
5. **Whether a file may stand in for `duk macro`,** through `FileProvider`,
   for a machine without fafnir. The default is no: a file carries no
   vintage history.
6. **The minimum fafnir version,** and what a report says when `duk` cannot
   answer.

## Test obligations

None now: nothing is built. When the reads are added, the existing
obligations bind them, and three new ones join:

- `tests/unit/test_layering.py`: nothing fafnir-shaped outside
  `providers/fafnir.py`, and no SQL in it;
- the no-float lint over `src/`, with no marker in the money-critical
  packages;
- a value that is not decimal text is refused, and a missing one is `None`;
- **new:** an answer whose as-of date differs from the one asked, or that
  holds a row available on or after it, is refused;
- **new:** a vintage that becomes available after `--as-of` leaves every
  output at `--as-of` unchanged. This is the leakage test of EI-R3, applied
  here;
- **new:** with an indicator read in use, every GIPS-modelled figure and the
  risk-free path are unchanged. The goldens under `tests/golden/` are the
  check.

## Consequences

- `portable` stays the reader it is: `Decimal` outside `optimize/`, every
  fafnir read a `duk` command, and every output a function of its inputs and
  `--as-of`.
- Macro inputs for `po` and `risky` have a stated route and a stated place,
  where before they had neither. They cannot be built until fafnir's panels
  (EI-4) and `duk macro` (EI-6) are released, and, for regimes, until `fu`'s
  regime model (EI-14) is published and loaded.
- **An as-of read is reproducible only for vintages fafnir has loaded.** A
  late load of a vintage whose availability date precedes `--as-of` changes
  a later answer for that date. The lineage block names the ingestion runs,
  so a difference can be explained, not hidden.
- **Before 2009 to 2014 many core series rest on lag-rule dates** (fafnir's
  measurement). With the default exclusion, a long real-time history may be
  short, and a consumer must refuse a window it cannot fill.
- One more `duk` capability to track, with its minimum fafnir version.

## Alternatives considered

- **Read FRED or ALFRED directly, or through `dismal`.** No warehouse
  needed. Rejected: ADR 0032 sends `portable`'s market data through `duk`,
  and a capability `duk` lacks is added to `duk`. A direct read would also
  mean a second vintage store, and vendor keys on the owner's machine.
- **Read the vendor modes of `duk macro`.** One command, no warehouse load.
  Rejected: they store nothing, so the same command run twice can print
  different bytes (invariant 6).
- **Store indicators in the `.port`, as prices are cached.** Faster repeat
  reads. Rejected: the vintage history is fafnir's, and a copy in a
  portfolio file would drift from it with every revision.
- **Compute composites or regimes here.** No dependency on `fu`. Rejected,
  as ADR 0058 rejected a factor model here: a second model that disagrees
  with the warehouse's is worse than none.
- **Build the reads now, ahead of a consumer.** Rejected by Gate A Q12, and
  for the reason ADR 0061 gave for removing the C++: scaffolding with no
  caller is tested against no real need. The shape of the read follows from
  the first use.
- **Change nothing and write nothing.** The next session would rediscover
  the route, and might find a quicker one that breaks invariant 6.
