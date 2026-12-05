# ADR 0058 — Factor data is read through `duk`, and no factor engine lives here: factor attribution and factor risk wait on fafnir's factor platform

- **Status:** Accepted (2026-12-02) by the owner, as a planning decision. Nothing is built by it. Its decision stands; two premises of its Context changed on 2026-12-05. [ADR 0059](0059-linux-only.md) made `portable` Linux only. [ADR 0061](0061-po-from-first-principles.md) added numpy, scipy and CVXPY, confined to `optimize/`, and removed the C++ that ADR 0008 governed. ADR 0061 §3 is the later ADR §4 below allows for a sample covariance; a factor covariance is still read through `duk`, never estimated here
- **Date:** 2026-12-02
- **Milestone:** none in this repository. It records a dependency of v0.3 (`po`), v0.4 (`risky`) and v1.0 (attribution) on another project, the factor platform, whose master roadmap is in fafnir: [operation-fafnir-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-fafnir-master-roadmap.md)
- **Governs:** `CLAUDE.md` invariants 1, 6, 9 and 10; the placement rules for `providers/fafnir.py` and for business logic
- **Depends on:** [ADR 0008](0008-cpp-integration-and-fallback.md) (a native path keeps a Python reference, and no double crosses the boundary), [ADR 0032](0032-fafnir-through-duk-alone.md) (fafnir through `duk` alone), [ADR 0005](0005-decimal-representation-and-rounding.md) (decimals and the rounding boundaries)
- **Relates:** [ADR 0050](0050-benchmark-construction.md) (synthetic indexes for factor work, and its open question 7), [ADR 0051](0051-risk-figures.md) and [ADR 0054](0054-tracking-error-and-capture.md) (the risk figures `pert` has today)
- **R-IDs:** R7, R13, R15, R16 (the factor platform's requirement IDs, defined in its master roadmap)

## Context

### What is being built elsewhere

fafnir is gaining a factor database. A new tool, `fu`, in its own repository,
estimates a Barra-style cross-sectional equity model every trading day from
January 1999: a market factor, about 30 industries and 14 style factors.
fafnir stores and serves what it produces:

- each security's factor exposures;
- each factor's daily return;
- each security's specific return and specific risk;
- a factor covariance matrix;
- factor-mimicking index levels;
- diagnostics, and the run that produced every value.

`duk` gains a factor read API for them:
`duk factor exposures|returns|specific|covariance|indices|models|runs|diagnostics`.
Every output names the model version, the as-of date and the run ids. That
API is the platform's milestone M7.

That project asked whether `fu` should live in this repository, and whether
`portable` should gain factor-based attribution as part of it. Both answers
are no, and this ADR records why, and what `portable` will do instead.

### What `portable` has, and plans

- `pert risk` (ADR 0051, ADR 0054) computes standard deviation, Sharpe ratio,
  drawdown, tracking error, information ratio and capture from the
  portfolio's own monthly returns, in `Decimal`. None of it uses factors.
- `risky` (v0.4) plans exposure analytics, volatility and covariance. `po`
  (v0.3) needs a covariance matrix of the securities held. Neither is built.
- Brinson-Fachler attribution is a v1.0 item at P2. Attribution by factor is
  on no milestone.
- ADR 0050 says `bmk` will also build synthetic indexes for factor work, and
  leaves a long-short factor to "where the factor model lives (`risky` or
  `po`)".
- There is no regression, covariance-matrix or linear-algebra code in `src/`,
  and the only runtime dependencies are `typer` and `rich`.

### Why a factor engine does not fit here

- **Invariant 1.** A cross-sectional regression over thousands of securities
  is binary floating-point arithmetic by nature. The no-float lint rule
  accepts no marker in `services/`, which is where business logic must live.
- **ADR 0008.** A C++ engine would need a complete pure-Python reference and
  a differential test, and could pass no double across the boundary.
- **Dependencies and platform.** The engine needs NumPy and SciPy at least.
  `portable` installs with two small packages and must run on the owner's
  Windows machine. `fu` is Linux only and runs beside the warehouse.
- **Data volume.** The model reads every security's history, about 38 million
  security-days. `portable` reads only what one portfolio holds.
- **More than one consumer.** The same exposures and factor returns feed
  fafnir's own store, research skills, and later `po` and `risky`. A model
  estimated inside `portable` would be a second, different model.

## Decision

### 1. No factor model, and no factor mathematics, in `portable`

`portable` does not estimate exposures, factor returns, covariances or
specific risk, and does not re-derive them from prices. Invariant 1, ADR 0008
and the dependency rule stand unchanged. This ADR asks for no exception.

### 2. Factor data arrives through `duk`, in `providers/fafnir.py`, as decimal text

When `portable` first needs factor data it gains reads in
`providers/fafnir.py`, and nowhere else, each one a `duk -S db factor …`
command with `--json --exact`, as ADR 0032 requires of every fafnir read:

- no SQL, no database driver, and no read of fafnir's Parquet files;
- values are read from decimal text straight into `Decimal`, and anything
  else is refused, as the price reads already do;
- a capability the factor API lacks is added to `duk`, in fafnir, not worked
  around here;
- every row keeps what the API states about it: model name and version,
  as-of date and run id. A report built on it prints them (invariant 6, and
  so that a number can be traced to the run that produced it).

### 3. The join key is fafnir's `security_id`

Factor rows are keyed by fafnir's `security_id`. An instrument is matched to
them by that id and never by ticker. An instrument with no fafnir id, or one
the model does not cover, has no exposures:

- funds, ETFs and secondary share classes are outside the first model;
- so are bonds, options, cash, and anything added by hand or from a file.

A report says which holdings had none and what share of market value they
are. It does not assume zero exposure and does not borrow another
security's (invariants 9 and 10).

### 4. What depends on the factor platform, and where it sits

| Capability | CLI | Milestone here | Needs from fafnir |
|---|---|---|---|
| Covariance of the securities held, from factor covariance, exposures and specific risk | `po` | v0.3, item 2 | `duk factor covariance`, `exposures`, `specific` |
| Factor exposures of the portfolio, and risk split into factor and specific parts | `risky` | v0.4 | the same three reads |
| Return attributed to factors and to specific return | `pert` | v1.0, beside Brinson-Fachler, P2 | `duk factor exposures`, `returns`, `specific` |

None of the three starts before the factor read API is released (the
platform's M7) and the full history is loaded and reviewed (its M9). None is
part of the factor platform project: that project changes this repository's
roadmap and adds this ADR, and no code.

Until then `po` item 2 may use a sample covariance of the held securities'
own returns, if a later ADR decides so. That is a separate decision.

### 5. What the later project must decide before any of it is built

Each is a question for its own ADR, and none is answered here.

1. **How a float-estimated figure is shown in a `Decimal` report.** Exposures
   and factor returns are regression estimates, stored by fafnir as binary
   floats and printed by `duk --exact` as decimal text. Reading that text
   into `Decimal` is exact about the text, not about the estimate. The
   report must say what precision the figures carry, where they are rounded
   (ADR 0005 names the rounding boundaries), and that an attribution's parts
   are summed in `Decimal` from those inputs.
2. **Whether attribution arithmetic is done here or by `fu`.** `fu` carries
   tested attribution and risk-decomposition functions so that every
   consumer reports the same numbers. `portable` can ask for the result
   through a `duk` or `fu` command and present it, or recompute it in
   `Decimal` from exposures and factor returns. The first keeps one
   implementation; the second keeps `portable` free of a tool that does not
   run on Windows. Either way the parts must reconcile to the portfolio's
   own return from `pert`, or the report refuses (invariant 9).
3. **Which return the factor model explains.** Factor returns explain daily
   total returns of securities at t from exposures at the close of t−1.
   `pert`'s portfolio return is time-weighted, on a chosen basis, with fees
   and cash. The difference (cash, fees, trading during the day, uncovered
   holdings) must be a named residual line and never spread across factors.
4. **A typed link to fafnir's security.** Today the id is carried in free
   text, `provider_ref = "security_id=<n>"`. A join that every factor report
   depends on wants a typed, validated column on `instrument`. That is a
   schema migration, with its own minor release (ADR 0049).
5. **Where the output sits relative to the performance reports.** Attribution
   and factor risk are outside GIPS entirely: the standard requires neither
   and does not define them. They are supplemental information, labelled as
   such, kept apart from the time-weighted record, and they cite the
   practitioner literature and the factor model's own methodology document.
   `docs/gips-standard.md` is unchanged by this ADR.
6. **Benchmarks.** Active exposures need the benchmark's holdings. A `.bmk`
   index holds units of securities keyed by `fafnir_sid`, so the join exists.
   A benchmark set as Cash (0%) has no exposures, and the report says so.
7. **ADR 0050's open question 7.** A long-short factor return will come from
   fafnir's factor returns and mimicking indexes, which exist for the
   purpose. Whether `bmk` still needs synthetic factor legs is to be
   revisited then.
8. **Staleness.** Which model version a report may use, how old the latest
   factor date may be against `--as-of`, and what is refused beyond that.

## Test obligations

None now: nothing is built. When the reads are added, the existing
obligations bind them without a new rule:

- `tests/unit/test_layering.py`: nothing fafnir-shaped outside
  `providers/fafnir.py`, and no SQL in it;
- the no-float lint over `src/`, with no marker in the money-critical
  packages;
- a holding with no exposures is reported, never zero-filled (invariant 10);
- attribution parts reconcile to the portfolio return, or the command exits
  non-zero.

## Consequences

- `portable` stays a `Decimal`, two-dependency, Windows-capable CLI family.
- Factor attribution and factor risk have a stated dependency and a stated
  place on the roadmap, where before they had neither.
- They cannot be built until another project delivers, and their inputs
  inherit that model's limits, which any report built on them must state:
  history from 1999, delisting returns imputed from the recorded reason,
  market cap that steps at filing dates with no float adjustment, industries
  from SEC-assigned SIC codes, and no exposures for funds, ETFs and secondary
  share classes.
- A portfolio held mostly in funds and ETFs, as a personal portfolio often
  is, will have a large uncovered share. A factor report on it may say little
  until the model covers funds (by look-through or otherwise). That is the
  factor platform's roadmap, not this one.
- One more `duk` capability to track: `portable` will require a minimum
  fafnir version for the factor reads, as it does for `duk mc`.

## Alternatives considered

- **Host `fu` here as a sixth CLI.** One repository and one release. Rejected
  for the reasons under Context: it breaks invariant 1 where the rule allows
  no marker, ADR 0008, the dependency rule and the Windows requirement, and
  it would tie a warehouse-side batch job to a desktop tool's releases.
- **Add a factor attribution report to `pert` in the same project.** Wanted
  eventually. Rejected for now: the eight questions above are unanswered,
  attribution was already deferred to v1.0 behind what drives a decision
  (the 2026-11-12 review), and the data it needs does not exist yet.
- **A small in-house model in `Decimal`** (a few style tilts from returns the
  portfolio already holds). No dependency on fafnir. Rejected: a second
  model that disagrees with the warehouse's is worse than none, and a
  regression in `Decimal` over a real universe is neither fast nor better
  conditioned than one in doubles.
- **Read fafnir's factor files or tables directly.** Faster for bulk reads.
  Rejected by ADR 0032: every fafnir read is a `duk` command.
- **Change nothing and write nothing.** The roadmap would then still imply
  that `risky` and `po` build their own covariance from scratch, and the next
  session would have to rediscover the dependency.
