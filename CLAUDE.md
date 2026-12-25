# CLAUDE.md — Working Agreement for `portable`

Read this before touching anything in this repository. It is the standing context for
every agent session here.

---

## What this is

`portable` is a family of standalone Python CLIs for investment portfolio analysis,
sharing one framework (`portable_core`), one on-disk portfolio format (`.port`, SQLite),
one index format (`.bmk`, SQLite, ADR 0050), and one set of output conventions. All of it is
Python, with no C++ (ADR 0061).

The owner is a CFA charterholder who uses these tools on a real, tax-aware, multi-account
portfolio, to plan trades and to cross-check the custodian. Taxes are filed from the
broker's 1099-B, not from this output, and the owner is the only reader of every report. **A silently wrong number is the worst
possible failure mode in this repo** — worse than a crash, worse than a missing feature.
When in doubt, refuse and explain.

| CLI | Purpose | Status |
|---|---|---|
| `pt` | Portfolio and account definition, transactions, history | **built** |
| `pert` | Performance, attribution, risk-adjusted returns | **partly built** — `pert twr` (ADR 0040), `pert periods` (ADR 0045) and `pert mwr` (ADR 0046), each with `--estimate` (ADR 0044), `twr` and `periods` with the benchmark and active return beside each return (ADR 0050), `pert risk`, the three-year standard deviation, Sharpe ratio and drawdown (ADR 0051), with tracking error, information ratio and capture beside the benchmark (ADR 0054) and the Sortino and Calmar ratios, beta, Jensen's alpha, the Treynor ratio and M² (ADR 0065), `pert summary`, all of it on one page (ADR 0052), `pert chart`, the report's figures drawn as SVG from the standard library, with nothing installed for them (ADR 0066), and `pert after-tax`, the USIPC pre-liquidation return, the mark-to-liquidation return in addition, and the after-tax three-year standard deviation, as supplemental information (ADR 0053, phases 1 to 3); the rest is milestone `v0.2` |
| `bmk` | Benchmark and synthetic indexes, built from units of securities in a `.bmk` file | **built** — custom, equal, cap and price weighting (ADR 0050); `pt benchmark import` copies one into a `.port` and `pt benchmark assign` makes it the portfolio's |
| `po` | Portfolio optimization: mean-variance, Black-Litterman, CVaR, risk parity and tax-aware rebalancing, over a `.port` or a `.bmk` | **partly built** — `po optimize`, minimum variance or mean-variance under a constraints file, with every estimate, constraint and solver diagnostic beside the target, and `po frontier`, the constrained efficient frontier with the book placed beside it, both labelled theoretical and never linked to a track record (#18, ADR 0061), on `portable_core/optimize/`: the book from a `.bmk` or a `.port` and estimation (#14), and constraints read from a TOML file, recorded on the result and diagnosed when infeasible (#17). `po optimize --write-to` writes a target into a custom `.bmk` as a dated reconstitution, completing #18. `po propose` gives the trades that move each account of a `.port` to a custom `.bmk`'s weights, lots designated by lineage, every figure replayed through `pt`'s engines and rolled back, and refused where the replay disagrees with its own estimate (#15). `po propose --tax-aware` chooses the trades and lots by a mixed-integer solve that weighs dollars off target against each lot's tax, harvests losses and excludes wash sales (#16). `po rebalance` moves the whole portfolio to its allocation policy or a `.bmk` by one such solve across every account, each with its own cash, a class inside its band never sold (#36, part 1), and with `--location-years` weighs each holding's tax drag from its trailing distributions, so what is taxed heavily is held in a sheltered account (#36, part 2). Both `po rebalance` and `po propose --tax-aware` take `--min-trade`, `--min-position` and `--max-holdings`, binaries in the same solve, each checked again in `Decimal` on the replay (#36, part 3). `po optimize --objective` also takes `risk_parity` (with `--risk-budgets`), `hrp` (with `--linkage`) and `maximum_diversification`, each checked against skfolio, cash held at its weight, and each asset's share of risk reported in `Decimal` (#90, part 1). `po optimize --objective minimum_cvar`, a `[cvar]` cap in the constraints file and `po frontier --risk cvar` solve the exact Rockafellar-Uryasev program over `--scenarios` (historical, seeded bootstrap or seeded Monte Carlo, with no default), at one `--confidence` (0.95 unless stated), monthly and never annualized, refused without scenarios, with the book's and target's CVaR and VaR in `Decimal` (#90, part 2). `--expected black_litterman` blends the equilibrium from a named `--prior` (`book`, or a `.bmk` recorded with its hash) with a TOML file of `--views`, He and Litterman's posterior in `Decimal` with Idzorek's variance where a view states a confidence and tau one over the months unless stated, and its returns and covariance feed every method (#90, part 3a). `--objective log_utility` maximizes the mean log growth over required `--scenarios`, `robust_mean_variance` the worst expected return in an ellipsoid sized by a stated `--robust-confidence`, its Omega the historical mean's sampling error or the Black-Litterman posterior's and refused for any other source, and `resampled_mean_variance` averages the solves of `--resamples` histories drawn from `--resample-seed`, each weight's spread reported; `po frontier --risk robust` is spaced in the worst case (#90, part 3b, completing #90). A factor covariance and forecast inputs wait on fafnir (ADR 0058, 0063) |
| `risky` | Risk and scenario analysis: the ex-ante risk of the book as it stands, over its securities' own history | **partly built** — `risky vol`, the book's ex-ante volatility, each asset's volatility, contribution and share of risk, and their correlations, over a `.port` or a custom `.bmk`, from the covariance `po` estimates, every figure in `Decimal`, fewer than 24 months and an option in the book refused, labelled theoretical (#21, ADR 0067). `risky var` gives the book's historical VaR and CVaR at each `--confidence`, daily by default over 500 sessions, one period's horizon and never scaled by time, in dollars for a `.port`, a tail of fewer than 5 losses refused; `risky backtest` tests that VaR out of sample against the hypothetical P&L of the book held before each period, with Kupiec's, Christoffersen's and the conditional-coverage test in `Decimal`, fewer than 5 expected exceptions refused. Both take `--method`: `parametric` or `monte_carlo` with a stated `--distribution` (normal, or Student-t at stated degrees of freedom) fitted through the shared covariance, or `block_bootstrap`; draws are seeded and in `Decimal`, a Monte Carlo figure carries the closed form it estimates, and the five-loss tail is asked of the window whatever the method (#22). The rest is milestone `v0.4` |
| `spend` | The year's spending budget from the book, by the annually recalculated virtual annuity (ARVA) | **partly built** — `spend budget` reads a plan file beside the `.port` and gives the sleeve's withdrawal for the plan year, f_t = w_t / Σ_{k=t..T} w_k/(1+d)^(k−t) of the sleeve's classes less a reserve, plus the ladder's cash flow as the plan states it, brought to the as-of dollars by a stated `--price-level`, every figure in `Decimal`; `d` is stated with its source and no default, a nominal or arithmetic one converted with each step printed; a class held that the plan does not place, an unpriced holding, a date outside the plan and a changed target `.bmk` are refused; pre-tax, real and theoretical (ADR 0068, LP-1 of Operation Longevity Planning, #124). The ladder outside `po`'s policy (LP-2), the floor (LP-4), TIPS in the book (LP-7) and the confidence check (LP-8) follow |
| `portable` | Commands shared by the family: `portable config show` | **built** |

**Keep this table current.** If you promote a CLI from stub to built, update it here in
the same commit.

---

## The invariants

These are not style preferences. Breaking one is a bug even if every test passes. If you
believe one is wrong, say so and propose an ADR — do not quietly work around it.

1. **No binary floating point in any money, quantity, price, or rate path.**
   `decimal.Decimal` in Python; canonical decimal `TEXT` in SQLite; never `REAL`.
   Adapters and converters are registered in exactly one place in `portable_core`.
   There is a lint rule enforcing this. Do not silence it.

2. **The transaction ledger is append-only.** Database triggers reject `UPDATE` and
   `DELETE` on `transaction`. A mistake is corrected with a reversing entry plus a new
   entry — never by editing history. This is what makes the tax trail defensible.

3. **All non-ledger state is derived and rebuildable.** Positions, lots, cash balances,
   and realized gains are materialized for speed but must be exactly reproducible by
   replaying the ledger. `pt rebuild` does this, and a test asserts that replay reproduces
   materialized state for every fixture. If you add derived state, you add it to the
   replay path and to that test in the same commit. Valuation snapshots also depend on the
   prices they recorded, which replay does not read: they are reproducible holding those
   prices fixed, kept by `pt rebuild`, removed by any ledger write that makes them stale,
   and checked by `pt validate` (ADR 0024).

4. **Cash is conserved.** For every transaction, cash effects across accounts plus the
   change in cost basis plus fees must balance. This is a property-based test. If your
   change makes it fail, your change is wrong.

5. **`sum(lot.remaining_quantity) == position.quantity`.** Always, for every position, at
   every point in history. Also property-tested.

6. **Determinism.** Same inputs → identical bytes out. No wall-clock dependence, no
   locale dependence, no unordered iteration in output. Every command takes `--as-of` and
   defaults it explicitly rather than implicitly to "now". A stamp written to a `.port`
   file (`created_at`, `updated_at`, `applied_at`) is read from the clock handed to
   `Repositories` and the migration runner, never from `datetime.now()` at the call site
   (ADR 0035). This is also what makes a report evidence: rebuilt, it is the same
   bytes — see `docs/gips-standard.md` `PORT-GIPS-J06`.

7. **Trade-date accounting**, not settlement-date. Settlement dates are recorded but do
   not drive position or P&L recognition. This is stricter than the archived T+3
   accommodation and exactly matches the current standard (`PORT-GIPS-A05`).

8. **Structured output to stdout, everything else to stderr.** `--format json` output is
   schema-stable, versioned, and validated against `schemas/` in CI.

9. **Fail loudly on ambiguity.** Unmatched lots, stale prices beyond tolerance, fractional
   shares an account cannot hold, reconciliation breaks — stop, explain precisely, exit
   non-zero. Provide an explicit flag where a human can legitimately decide. Never guess.

10. **No stubs that pretend to work.** `NotImplementedError` with a link to its issue is
    honest. A function that returns zero, an empty list, or a plausible-looking default is
    a landmine that will surface as a wrong number months later.

11. **Never claim GIPS compliance, in any form.** `portable` implements performance
    methodology *modelled on* the 2020 GIPS standards. It is not, and cannot be,
    GIPS-compliant: compliance is an entity-wide assertion and "cannot be met on a  <!-- gips-lint: allow -->
    composite, pooled fund, or portfolio basis" (GIPS for Firms 1.A.1; for Asset Owners
    21.A.1), and the standards do not apply to individuals. The phrases
    **"GIPS-compliant"**, **"GIPS-consistent"**, **"in compliance with"**, **"in accordance  <!-- gips-lint: allow -->
    with"**, and **"consistent with the GIPS standards"** are prohibited in source, docs,  <!-- gips-lint: allow -->
    templates, fixtures, and output — GIPS 1.A.9 names that last one verbatim. There is a
    lint rule. Do not silence it. The one approved disclaimer is in
    `docs/gips-standard.md` §9.3. The rule allow-lists three things and nothing else:
    `docs/gips-standard.md`, the approved disclaimer wherever it appears, and any line
    carrying an explicit `gips-lint: allow` marker — which exists so that this invariant,
    and the lint rule's own test fixture, can name the prohibited phrases in order to
    forbid them. Adding a marker anywhere else is silencing the rule.

---

## Where things go

```
src/portable_core/
  domain/        # typed domain objects — no I/O, no SQL, no business rules
  services/      # business logic: LotEngine, PositionEngine, TaxEngine,
                 # ValuationEngine, CorporateActionEngine, DisclosureEngine
  persistence/   # repositories — the only place SQL lives
  schema/        # versioned DDL files + migrations
  providers/     # MarketDataProvider interface + Fafnir/File/Null implementations
  importers/     # custodian adapters: TOML mapping files in, canonical records out
  formatters/    # table / json / markdown / csv — number presentation rules live here;
                 # charts/ draws SVG in Decimal, from no plotting library (ADR 0066)
  config/        # layered configuration resolution
  errors/        # PortableError hierarchy, stable error codes
  cli/           # shared CLI plumbing every tool builds on
  optimize/      # po's and risky's estimation, and po's solver blocks — the
                 # only place floats and numpy/CVXPY are allowed (ADR 0061);
                 # covariance.py estimates in Decimal, with no numpy, and
                 # draws.py draws in Decimal from numpy's integers (ADR 0067)
src/portable_pt/         # the pt CLI — thin
src/portable_bmk/        # the bmk CLI — thin; the index arithmetic is in portable_core
src/portable_po/          # the po CLI — thin; the solve is in portable_core
src/portable_pert/ risky/  # both partly built, both thin
src/portable_spend/       # the spend CLI — thin; the budget is in services/decumulation.py
tests/unit/ integration/ property/ fixtures/
schemas/                 # JSON Schema per command output
docs/  docs/adr/         # architecture, domain model, tax methodology, GIPS, decisions
scripts/                 # bootstrap, fixture generator, the spreadsheet-to-CSV step
.claude/skills/          # runbooks for agents: broker-import is the one that exists
```

**Placement rules:**

- Business logic goes in `services/`, never in a CLI module and never in a repository.
- If two CLIs would need the same logic, it belongs in `portable_core`. **No CLI imports
  another CLI**, ever.
- SQL appears only in `persistence/` and `schema/`. If you are writing a query elsewhere,
  you are in the wrong file.
- Domain objects have no I/O. If a domain object needs a price, it is passed one.
- Anything touching fafnir or `duk` lives in `providers/fafnir.py` and nowhere else.
  `portable` must never couple to fafnir internals outside that module, and that
  module reaches fafnir **only by running `duk`**: no SQL, no database driver, no
  fafnir config file (ADR 0032). A capability `duk` lacks is added to `duk`, in
  fafnir, not worked around here. The exceptions are outside `portable`:
  `scripts/rehearse_reconciliation.py` (for `pt` and `pert`) and
  `scripts/rehearse_index.py` (for `bmk`) read `duk` directly, on purpose,
  because each is the outside reference that `portable`'s fafnir path is
  checked against, and a reference read through the same code would check it
  against itself.
- New output formatting rules go in `formatters/`, once, not inline at call sites.
- **Valuation, cash-flow, and return logic must satisfy `docs/gips-standard.md`.** Cite the
  requirement ID (`PORT-GIPS-B02`, `PORT-GIPS-F01`, …) in the code comment and in the test
  name, so the standard doubles as a coverage map. Cash-flow classification lives in
  exactly one service function and is never re-derived at a call site.

---

## Domain glossary

Use these words precisely; the code does.

- **Portfolio** — one `.port` file. Contains everything needed for analysis. Maps to what
  GIPS calls a **total fund**.
- **Account** — holds positions and cash. All transactions happen here. Tax-aware:
  `taxable` / `tax_deferred` / `tax_exempt`, with effective-dated rate schedules.
  Tracks P&L **net of tax**.
- **Position** — a holding, possibly spanning **multiple instruments** (a spread, a
  covered call, a collar). Tracks P&L **independent of tax**. Legs bind instruments to
  a position with a role.
- **Lot** — created by an opening transaction, consumed by closing ones. The tax engine's
  atom. Carries basis, holding-period start, and a log of every basis adjustment.
- **Transaction** — an immutable ledger event. Position-aware: opening if it creates or
  adds to a position, closing if it reduces or liquidates.
- **Relief method** — how closing trades consume lots. Default **spec-ID**; also FIFO,
  LIFO, HIFO, LOFO, average cost. Per-account default, per-trade override.
- **Valuation snapshot** — per account per date: beginning MV, ending MV, accrued income,
  external cash flows and their timing. The substrate `pert` needs. Every price
  records its source and as-of timestamp.
- **External cash flow** — capital entering or leaving. **Income is not an external cash
  flow**, and an internal transfer nets to zero at portfolio level while counting at
  account level. See the trap below and `PORT-GIPS-B02`.
- **Index** — one `.bmk` file: a benchmark or synthetic index that holds **units** of
  securities, its weights following from prices between rebalances. Its total-return level
  reinvests every dividend; its price level is never a benchmark. Theoretical: never linked
  onto a portfolio's own returns (ADR 0050).
- **Return basis** — gross-of-fees, net-of-external-costs-only, or net-of-fees. Which fees
  are deducted differs by basis and is not a matter of taste (`PORT-GIPS-D01`).
- **Asset class** — declared by the owner, with `cash` built in. An instrument is
  classified from a date, into one class or split by weights summing to exactly 1, and
  never by inference. The **allocation policy** is one portfolio-level target and absolute
  band per class, effective-dated. `instrument.asset_class` is the free text before schema
  13: migration 13 seeded the classification from it, and nothing writes it now (ADR 0048).

---

## Domain traps

These are the mistakes that produce plausible, wrong numbers. Most have already bitten
somebody. Check yourself against this list when touching the tax or performance paths.

**Holding period.** Long-term requires *more than one year* measured from the **day after**
acquisition to the disposition date. The one-year-exactly boundary is short-term. Leap
years matter. There are tests on this boundary — do not "simplify" them.

**Short sales are always short-term** regardless of how long the position is held.

**Corporate actions and holding period.** A split does *not* reset the holding period. A
spinoff allocates basis by relative fair market value and the new shares inherit the
original holding period. Getting this wrong changes tax rates, not just cosmetics.

**Return of capital reduces basis**; it is not income. Once basis reaches zero it becomes
capital gain. Note it is still *not* an external cash flow for performance purposes — the
tax treatment and the flow treatment are different questions.

**Option premium.** A written call that is assigned adds premium to *proceeds* on the
stock sale. A long call that is exercised adds premium to the acquired stock's *basis*. A
written option that expires worthless is short-term gain regardless of how long it was
open. Do not treat premium as independent P&L when the option resolves into stock.

**Ex-date vs. pay-date.** Entitlement is determined on the ex-date; cash arrives on the
pay-date. Both are recorded. Accruing on the wrong one shifts returns across period
boundaries. GIPS recommends accruing dividends as of the ex-date (`PORT-GIPS-A06`).

**Adjusted vs. unadjusted prices.** fafnir keeps unadjusted OHLCV (`duk ph`) and serves
adjusted prices derived from it (`duk ph --adj`). Portfolio accounting uses **unadjusted**
prices with explicit corporate-action transactions — never adjusted prices, or you will
double-count splits. Performance and return series may use adjusted. Know which you are
asking for.

**Accrued interest is part of market value** for bonds. A bond bought between coupons pays
accrued interest to the seller; that is not basis. Accrual for interest-bearing
instruments is *required*; accrual for dividends is *recommended* (`PORT-GIPS-A06`).
A bond's quantity is its **face amount**, its price is read through its quote basis
(`Instrument.value_of`, never `price × quantity` by hand), and a bond trade states the
accrued interest it exchanges (ADR 0041).

**External cash flow classification is level-dependent, and it is the easiest way to
produce a plausible wrong return.** Income — dividends, coupons, reinvestments — is
**never** an external cash flow. A transfer between two of the owner's own accounts **is**
an external flow at account level and **is not** at portfolio level, because it nets to
zero. Treat it as external at portfolio level and a $100k shuffle between your own
accounts silently rewrites your track record. The full matrix is `PORT-GIPS-B02`; the
classification lives in one service function and is tested against that matrix verbatim.

**Large cash flow and significant cash flow are different thresholds.** A *large* flow
triggers revaluation and a sub-period return. A *significant* flow triggers temporary
removal of a portfolio from a composite. GIPS defines both terms but supplies **no
number** for either — the threshold is a stored, effective-dated policy value, and a
missing policy is an error, not a zero (`PORT-GIPS-B03`, `PORT-GIPS-E09`).

**TWR vs. MWR.** Time-weighted removes the effect of client cash flows and measures the
manager. Money-weighted includes them and measures the investor's actual experience. They
are different numbers answering different questions and neither is "more correct". Label
every return with its **method, basis, and period**. **TWR leads**: GIPS requires
time-weighted returns and permits money-weighted only in addition, and only when a
two-limb gate is met that an open-ended personal portfolio does not satisfy
(`PORT-GIPS-B01`, `PORT-GIPS-C01`). Never present MWR alone.

**Do not annualize sub-one-year returns.** This is not convention — it is an unconditional
requirement, GIPS for Firms 2.A.12 and for Asset Owners 22.A.9, and it binds the
since-inception money-weighted return too. Enforce it in the formatter so no call site can
bypass it (`PORT-GIPS-B07`, `PORT-GIPS-C03`).

**Three-year standard deviation uses 36 *monthly* returns.** Not daily scaled by √252, not
weekly. Monthly, annualized by ×√12, computed the same way for the benchmark, from the
same 36 months. When 36 months are unavailable, the absence is *disclosed*, never rendered
as a blank or a zero (`PORT-GIPS-F01`, `PORT-GIPS-F02`).

**Price-only benchmarks are prohibited.** The S&P 500 price index is far easier to obtain
than the total-return index and understates the benchmark by roughly the dividend yield
every year — flattering the portfolio by 1.5–2% annually. Benchmarks must be total-return
series, and `portable` refuses a price-only series rather than warning (`PORT-GIPS-G01`).

**Custody fees are not transaction costs.** They are administrative under the Firms
ladder and fall inside *investment management costs* under the Asset Owner ladder, which
`portable` follows — so they reduce net-of-fees returns and nothing else. Fee
classification is a stored enum, not an inference at call time (`PORT-GIPS-D01`).

**Do not double-deduct fund expenses.** ETF and mutual fund NAVs are already net of the
fund's expenses. GIPS requires those expenses to be reflected; they already are. "Correcting"
for an expense ratio on top of NAV-based returns is a silently wrong number
(`PORT-GIPS-D05`).

**Wash sales cross accounts.** The 30-day window spans *all* of the taxpayer's accounts,
including IRAs, and covers substantially identical securities and options. Replay pairs
each loss with its replacements when the later row is applied (ADR 0037). A replacement
in a sheltered account loses the loss for good; it is not deferred. "Substantially
identical" is declared, never inferred. Options, undeclared securities, in-kind lots
and short sales are not detected, and every tax report must state that list plainly.

**Nothing here is tax advice**, and this tool is not a substitute for a broker's 1099-B.
Reports say so. Separately, **after-tax performance is outside GIPS entirely** — removed at
the 2010 edition and handed to the US country sponsor. After-tax returns are supplemental
information and follow the USIPC After-Tax Performance Standards, not GIPS
(`docs/gips-standard.md` §7.1).

---

## Conventions

**Python.** 3.12+, stdlib `venv` and `pip`. `src/` layout, editable install. Typer for
CLIs, Rich for human output. ruff for lint and format. mypy strict on `portable_core`.
Type-annotate everything public.

**CLI shape.** `pt <noun> <verb>`, consistent flags. Every mutating command supports
`--dry-run` and `--yes`. Every command supports `--format`, `--as-of`, `-v/-vv`,
`--quiet`, `--no-color`. Anything that could prompt must have a flag that supplies the
answer — non-interactive operation is a requirement, not a nicety.

**Exit codes.** `0` ok · `1` generic · `2` usage · `3` portfolio/file · `4` validation
· `5` data unavailable · `6` reconciliation break. Keep `--help` and the README in sync.

**Errors.** Raise from the `PortableError` hierarchy with a stable code
(`PT-E-LOT-UNMATCHED`), a human message, and structured context. Errors render as JSON
when `--format json` is active. Never let a bare exception reach the user.

**Output.** Full precision in `json` and `csv`; formatted in `table` and `markdown`.
Every format is UTF-8 whatever the locale: a CLI's entry point calls
`portable_core.cli.streams.configure_streams()` first, because a non-UTF-8 locale
would otherwise encode a piped stdout in its own code page (invariant 6). `Decimal` serializes as a string in JSON, never as
a float. Explicit `null` — never let blank and zero mean the same thing. Every
performance report carries the disclaimer from `docs/gips-standard.md` §9.3; in
`--format json` it is an envelope field, not a rendered string, so a consumer cannot
drop it without noticing.

**Commits.** Conventional Commits, small and reviewable, message explains *why*. Tests
land with the code they test, not after.

**No C++** (ADR 0061). `portable` is pure Python, built by hatchling. A native need,
if a profile ever shows one, starts with a new ADR. `po`'s solvers
(Clarabel, HiGHS) are compiled libraries called through CVXPY, and floats are confined
to `portable_core/optimize/`; every money figure a proposal reports is recomputed in
`Decimal` by replaying it as a dry run.

---

## Running things

```bash
scripts/bootstrap.sh          # creates the venv
make lint                     # ruff check + format --check + the no-float and
                              # GIPS-language lint rules
make types                    # mypy
make test                     # full pytest suite incl. property + integration
make test-fast                # unit only — the pre-commit subset
make schemas                  # regenerate + validate JSON Schemas
make docs                     # regenerate docs/schema.md and docs/bmk-schema.md
make fixtures                 # rebuild examples/sample.port, sample_prices.csv, sample.bmk
make durations                # refresh .test_durations, which balances CI's four shards
make version                  # this branch's version, main's, the last release
make bump BUMP=minor          # set the version this branch releases (ADR 0049)
make check                    # everything CI runs, the version gate included
```

Also available: `make install`, `make format`, `make coverage`, `make clean`,
`make version-check`.

**Every version that reaches main is a release** (ADR 0049). The version is
written once, `__version__` in `src/portable_core/__init__.py`. A pull request
that changes what ships raises it with `make bump`, which also turns
`CHANGELOG.md`'s `[Unreleased]` into the release's dated section. What ships
is `src/`, `schemas/`, `pyproject.toml` and `scripts/xlsx_to_csv.py`.
Merging publishes `vX.Y.Z`. CI's `version` job is the gate:
- a migration, or a new major output schema, is a minor release at least;
- a fix that moves a reported number should be one too.

See `docs/releasing.md`. Never tag by hand.

`examples/sample.port` is **generated, not hand-crafted** — a hand-made fixture
drifts from what the code produces and quietly stops testing anything. Rebuild it
with `make fixtures`. It is deterministic: every row is stamped from a fixed clock and
freed space is zeroed, so two runs produce identical bytes. On another SQLite library
only the header field recording that library's version differs (ADR 0035).
`tests/integration/test_sample_fixture.py` holds the committed file to a fresh build.
The generator also writes `examples/sample_prices.csv`, the prices the sample was
valued at, and stores a snapshot for every account and day, so `pert twr` runs on
the committed file; `tests/integration/test_sample_returns.py` checks two of its
returns against arithmetic done by hand from that CSV.

`portable` runs on **Linux only** (ADR 0059), and so does CI. Nothing is written,
tested or documented for Windows or macOS.

**Before declaring any task done:** `make check` is green, and any new invariant has a
test that fails without your change. A change to what ships carries its version and
its `CHANGELOG.md` section, or the version gate in `make check` fails.

---

## How to work here

- **Check `docs/adr/` before redesigning anything.** Decisions have reasons, and the
  reasons are written down. If you disagree, write the next ADR — do not silently revert.
- **Check `docs/gips-standard.md` before touching valuation, cash flows, returns, risk
  measures, or benchmarks.** It is provision-traceable to the 2020 GIPS standards and each
  requirement carries its own acceptance test. If you believe a requirement there is wrong,
  the argument has to be made against the cited provision, not around it.
- **Ask before assuming** on anything material and hard to reverse. Decide, write a
  one-page ADR, surface it in your summary.
- **Check in at phase boundaries** on multi-step work, especially before a schema change.
- **Schema changes require a migration**, tested in both directions where reversible, plus
  a bump to `schema_version` and a note in `CHANGELOG.md`.
- **When this document is wrong, fix it** in the same commit that makes it wrong. A stale
  CLAUDE.md is worse than none. The same rule binds `docs/gips-standard.md`.
- **Push back.** If the design is wrong, say so and make the case. In a domain this
  fiddly, agreeable compliance is not the helpful behavior.

---

## Reference

- `docs/adr/` — **read this before redesigning anything.** The design
  decisions, each with its reasoning:

  | ADR | Decision |
  |---|---|
  | 0002 | Raw SQL behind repositories, not an ORM |
  | 0003 | Frozen dataclasses for domain objects, not Pydantic |
  | 0004 | Instrument subtype detail tables, not a JSON column |
  | 0005 | Decimal representation, storage, and the rounding boundaries (optimizer weights added by 0061) |
  | 0006 | fafnir access path — and the two capabilities it does not have |
  | 0007 | Cash-flow classification as one level-aware function |
  | 0008 | C++ optional extension, with a mandatory Python reference (superseded by 0061) |
  | 0009 | A position spans instruments; lots hang off legs |
  | 0010 | Derived state, the replay contract, and what `pt rebuild` guarantees |
  | 0011 | What the tax engine computes exactly, estimates, and refuses |
  | 0012 | Broker import is a staged pipeline with a human gate |
  | 0013 | A cash sweep vehicle is cash, not an instrument |
  | 0014 | Advisory fees paid by one account for another |
  | 0015 | In-kind transfers, and positions that predate the ledger |
  | 0016 | Out-of-order appends force a rebuild; `pt validate` compares stored state |
  | 0017 | Cutover reconstruction by roll-back, and where each basis came from |
  | 0018 | The minimum broker dataset, and capability-gated import |
  | 0019 | A migration may rebuild a table, and what that costs |
  | 0020 | Historical price import: requirements and open questions (accepted in part) |
  | 0021 | Derived state as of a past date: the corrected ledger, replayed and rolled back |
  | 0022 | Amending a shipped migration — only when both texts leave the same file |
  | 0023 | A change of grouping is a ledger row, naming positions by their opening transaction |
  | 0024 | Valuation snapshots are valued state: kept by rebuild, removed when stale, checked by validate |
  | 0025 | A config row dated into history is refused, or restated on request |
  | 0026 | A dry run is the real write, rolled back |
  | 0027 | A position label is a ledger row |
  | 0028 | An instrument with no market price is valued at zero, at level 5 |
  | 0029 | Prices through `duk ph`; identity and corporate actions through `mart` (§3–§5 superseded by 0032) |
  | 0030 | The default benchmark is cash at 0%, labelled as such |
  | 0031 | Price history is accepted against the custodian's stated prices, to the cent |
  | 0032 | fafnir through `duk` alone: identity, actions and calendar join prices |
  | 0033 | A row's identity spells its account as the portfolio does |
  | 0034 | A wrong symbol is corrected, not renamed |
  | 0035 | Every stored stamp is read from an injected clock |
  | 0036 | A lot is designated by its lineage, not by its row number |
  | 0037 | Wash sales are detected in replay, across every account |
  | 0038 | A short sale credits cash, and an option resolves in replay |
  | 0039 | Return of capital reduces basis in replay, entitled on the ex-date |
  | 0040 | Time-weighted return: daily sub-periods from stored snapshots, Modified Dietz across gaps |
  | 0041 | A bond is held at face, priced by its quote basis, and carries its accrued interest |
  | 0042 | CI runs Linux only, for now (superseded by 0059) |
  | 0043 | The pure-Python CI job skips the integration tests while nothing computes natively (superseded by 0061) |
  | 0044 | A return over unpriced days is estimated only on request, marked, and never linked into the track record |
  | 0045 | Multi-period returns: one walk, rows that stand alone, and a record that breaks where nothing was held |
  | 0046 | Money-weighted return: one solve from the walk's flows, beside the TWR, refused unless its rate is provably the only one |
  | 0047 | Lot-level sale candidates: each open lot priced, taxed and checked for a wash as if sold alone today, and nothing proposed |
  | 0048 | Policy allocation and drift: declared classes, an effective-dated target, and drift at the market value a snapshot records |
  | 0049 | Every version on main is a release: one number in source, raised by the pull request, published by the merge |
  | 0050 | Benchmarks are built, not only read: a `.bmk` file holds units of securities, and its total return is computed from their prices and every distribution |
  | 0051 | Risk figures: a three-year standard deviation from 36 calendar-month returns, Sharpe against a risk-free index built by `bmk`, and drawdown |
  | 0052 | A one-page summary: returns beside the benchmark, risk, allocation, and the notes each figure already carries |
  | 0053 | After-tax performance: the pre-liquidation return the USIPC standards require, and mark-to-liquidation beside it |
  | 0054 | Tracking error, information ratio and capture: relative figures over `pert risk`'s 36 months, refused unless a real benchmark stands beside every one |
  | 0055 | A dividend's character is declared per instrument, from a date, where the ledger row says nothing |
  | 0056 | A benchmark assignment is corrected on its own date, and the correction is disclosed as a retroactive change |
  | 0057 | A clone keeps the holdings, the ledger and what values it, and proves it replays to the same book |
  | 0058 | Factor data is read through `duk`, and no factor engine lives here: factor attribution and factor risk wait on fafnir's factor platform |
  | 0059 | `portable` runs on Linux only: what existed only for Windows is removed, and what Linux needs too is kept |
  | 0060 | Integrating `portopt` (proposed, superseded by 0061 before acceptance) |
  | 0061 | `po` from first principles: Python on CVXPY with Clarabel and HiGHS, `.port` and `.bmk` in, every proposal checked in `Decimal`, and no C++ |
  | 0062 | Economic indicators are read through `duk`, as of a stated date, and no macro engine lives here |
  | 0063 | Forecasts are read through `duk`, and no forecasting engine lives here: `po` and `risky` take expected returns, volatility, VaR, CMAs and asset-class covariance from fafnir's forecast platform |
  | 0064 | The standard binds what changes a number or prevents a false claim; what presents a report to someone else is out of scope |
  | 0065 | Beta, Jensen's alpha, Treynor, M², Sortino and Calmar: risk-adjusted figures over `pert risk`'s 36 months |
  | 0066 | Charts are SVG, written by `portable` itself from `pert`'s own figures, with nothing installed for them |
  | 0067 | `risky`: the ex-ante risk of the book as it stands, from its securities' own history, every figure in `Decimal`, and VaR backtested before it is believed |
  | 0068 | `spend`: an ARVA spending budget from the book, a TIPS ladder for the floor, `po`'s sleeve for the rest, every figure in `Decimal` (Operation Longevity Planning; `spend budget` built at LP-1) |

- `docs/architecture.md` — how the pieces fit, how to add a module
- `docs/domain-model.md` — the concepts, written for a portfolio manager
- `docs/gips-standard.md` — **the performance-measurement standard.** Provision-traceable
  to the 2020 GIPS standards (Firms and Asset Owners), numbered requirements with
  acceptance tests, the compliance boundary, and a verification register recording what
  was checked and what is still open. Binds `pert` entirely and parts of `pt`. What
  changes a number or prevents a false claim is in force; what only presents a report
  to another reader (composites, disclosures, reissue) is out of scope (§8, ADR 0064).
- `docs/tax-methodology.md` — relief methods, holding periods, basis adjustments,
  what is estimated vs. exact
- `docs/port-format.md`, `docs/schema.md` — the `.port` file
- `docs/bmk-format.md`, `docs/bmk-schema.md` — the `.bmk` index file and `bmk`: how an
  index is computed, what stops a build, where its market data comes from
- `docs/market-data.md` — provider interface, the fafnir adapter (every read a `duk`
  command), cache and staleness
- `docs/broker-import.md` — how custodian exports become ledger rows: the two
  documents any import requires, the capabilities anything further unlocks, the
  batch format, the mapping files, the refusals, and the reconciliation that
  makes an import acceptable. Custodian-neutral, with one worked example
- `.claude/skills/broker-import/SKILL.md` — the import runbook for an agent
  working with the owner: mapping files by interview, the segmented first
  import, the `--incremental` update loop, what each break means, and pricing
  the history through `duk` with files for the gaps. Real exports
  are read locally and no amount, position or account number from them goes
  into a file under version control
- `docs/output-formats.md` — JSON envelope, versioning, agent/MCP integration
- `docs/reconciliation-rehearsal.md` — issue 58's comparison rehearsed on
  sample portfolios of real securities priced from fafnir, against references
  computed outside `portable`, and the estimate tier on prices withheld
  from them: what was built, what it found, and what it cannot test. Its
  last section is the real run that closed issue 58: how far `pert` was from
  the custodian, with no returns, amounts or holdings
- `docs/roadmap.md` — what is coming and in which milestone
- `docs/releasing.md` — how a version is chosen and published (every merge that
  ships is a release), and what to run after a `git pull`
- Prior art: [fafnir](https://github.com/rtrimble13/fafnir) (market data warehouse,
  Postgres + `duk`) · [po/portopt](https://github.com/rtrimble13/po) (C++17 optimizer
  with pybind11 bindings; a feature checklist for `po`, not a dependency — ADR 0061)
