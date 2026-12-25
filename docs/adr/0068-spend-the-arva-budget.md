# ADR 0068 — `spend`: an ARVA spending budget from the book, a TIPS ladder for the floor, `po`'s sleeve for the rest, every figure in `Decimal`

- **Status:** Accepted (owner, 2026-12-19, at G0 of Operation Longevity
  Planning). Written at LP-0 on 2026-12-25 to record the decisions taken then,
  before any code
- **Date:** 2026-12-25
- **Milestone:** Operation Longevity Planning, LP-0; it governs LP-1, LP-2,
  LP-4, LP-7 and LP-8 here
- **Governs:** a new CLI, `src/portable_spend/`; a new service,
  `src/portable_core/services/decumulation.py`; the plan file; how `po`'s
  allocation policy treats a ladder (LP-2); inflation-indexed bonds in the book
  (LP-7, which takes its own ADR before code); `CLAUDE.md` invariants 1, 6, 8, 9
  and 10
- **Depends on:**
  [ADR 0041](0041-bonds-at-face-with-accrued-interest.md) (a bond at face, which
  a TIPS extends),
  [ADR 0048](0048-policy-allocation-and-drift.md) (classes and the allocation
  policy, which name the ladder and the sleeve),
  [ADR 0050](0050-benchmark-construction.md) (the custom `.bmk` that holds the
  sleeve's target),
  [ADR 0061](0061-po-from-first-principles.md) (`po`, which keeps the sleeve),
  [ADR 0063](0063-forecasts-are-read-through-duk.md) (the CMAs `d` is read from)
- **Relates:**
  [ADR 0032](0032-fafnir-through-duk-alone.md) (fafnir through `duk` alone),
  [ADR 0064](0064-the-standard-binds-what-changes-a-number.md) (the 2026-11-12
  review that closed retirement-account rules, #33),
  [ADR 0067](0067-risky-ex-ante-risk-of-the-book.md) (`risky`, whose phase 2
  comes first in the queue)
- **Master roadmap:** fafnir's
  [operation-longevity-master-roadmap.md](https://github.com/rtrimble13/fafnir/blob/main/doc/plans/operation-longevity-master-roadmap.md)

## Context

### The question

The owner asked how much the portfolio can pay out each year in retirement
without running out, and how to hold it so that essential spending is safe.
The usual answers are a fixed withdrawal rate (Bengen's 4%) or guardrails
(Guyton and Klinger). A fixed rate can deplete the portfolio, and far more
often leaves a large legacy the owner never meant to leave. Guardrails break
the budget constraint: today's floor is paid for by tomorrow's income.

### The method

Sharkansky (2025), "The Only Other Spending Rule Article You Will Ever Need",
*Financial Analysts Journal* 81:4, 59–83
([doi:10.1080/0015198X.2025.2541567](https://doi.org/10.1080/0015198X.2025.2541567)),
extends Waring and Siegel's (2015) annually recalculated virtual annuity
(ARVA). A ladder of TIPS held to maturity pays a known real income for up to 30
years. A risky sleeve is spent down like an annuity, and pays out each year the
fraction

    f_t = w_t / Σ_{k=t..T} w_k / (1 + d)^(k − t)

of its value then. `w_k` are the target weights of each year to the final year
`T`, and `d` is the sleeve's expected real return. With constant weights this is
the annuity-due payment, Excel's `PMT(d, n, 1, 0, 1)` with `n = T − t + 1`. The
sleeve is spent exactly at `T` and never before: income varies, but cannot run
out. The paper also gives a linear rule for the split between ladder and sleeve
at a stated confidence, four cases for the TIPS yield, time-varying weights and
four treatments of longevity.

### What the paper's evidence is worth

The mechanics are sound. The evidence is thinner than it looks. Its 1,470
rolling windows from 1871 to 2023 hold about five independent 30-year periods,
all of them US. Its discount rate, 6.9%, is the same data's geometric mean, so
it is fitted in sample. Its conclusion that the sleeve should be 100% US stock
compares stocks only with 10-year Treasury bond funds, and leans on mean
reversion. None of that is adopted here as a default.

### What already exists here

- The book's value as of a date, from `ValuationEngine` and stored snapshots,
  every price with its source (ADR 0024).
- Classes and an effective-dated allocation policy with bands (ADR 0048).
- `po`: the sleeve's composition, `po optimize --write-to` into a custom
  `.bmk`, and `po rebalance --raise ACCOUNT=AMOUNT`, which raises cash for a
  withdrawal across accounts, tax-aware, with wash sales excluded. `--hold`
  keeps an instrument from trading but still counts it toward the policy.
- Bonds at face with accrued interest (ADR 0041). `InstrumentType.BOND` is
  nominal: `BondDetail` has no reference CPI, no index ratio and no par floor,
  and ADR 0041 leaves OID out of the tax engine.
- `po`'s expected returns: arithmetic means of monthly returns, annualized by
  12, nominal (`optimize/estimate.py`).

### What sits outside portable

- **beans** keeps the owner's household books and an economic balance sheet:
  income, benefits, spending and obligations to come. Today it gives present
  values only. beans#56 adds the schedule by year, with each spending row and
  obligation marked `need`, `want` or `wish`. That is the same feature as the
  master roadmap's LP-3, and is built once.
- **fit** is a C++ fixed-income toolkit in IEEE doubles (fit ADR 0006). Its
  roadmap's M3 lists inflation-linked bonds; LP-6 adds a ladder builder.
- **fafnir** will hold TIPS reference data, prices and real yields, and CPI-U NSA
  as first published (LP-5), read through `duk`.
- **alpha-tango**'s portfolio-management domain runs the tools in turn (LP-9).

## Decision

### 1. A new thin CLI, `spend`

`spend` reads a plan and gives the ladder target, the split between ladder and
sleeve, and the year's budget. It is a CLI of its own, not a `po` command: it
solves nothing and needs no floats, and its question is income, not weights.
Like every CLI here it is thin; the arithmetic lives in
`portable_core/services/decumulation.py`, and no CLI imports another.

### 2. `po` keeps the sleeve; the ladder sits outside its policy

`po` chooses what the sleeve holds, writes it to a custom `.bmk`, and keeps
tax-aware security selection. `po rebalance --raise` funds the sleeve's part of
each year's budget. The ladder pays out by maturing and is never sold.

ARVA never rebalances between ladder and sleeve, and the ladder shrinks every
year by design. Under ADR 0048 that reads as drift, and `po rebalance` would
trade against it. LP-2 therefore lets the allocation policy apply to the
sleeve, with the ladder's classes declared as held to maturity: counted in the
portfolio's value, excluded from the policy's base, never traded by
`po rebalance` or `po propose`. How that is stored is LP-2's to settle; a
schema change takes a migration in the usual way.

### 3. The plan file

A TOML file kept beside the `.port`, as `po`'s constraints file is. It states:

- the plan's start date and final year `T`;
- the weight shape: constant, or stated year by year (later, a shape
  computed from survival or Blanchett's spending smile, LP-8);
- `d`, and its source (§5);
- the classes that make up the sleeve and the ladder;
- any legacy reserve, in today's dollars;
- the ladder's real cash flow by year, until LP-7 reads it from holdings;
- from LP-4, the paths of beans' schedule and fit's ladder files.

`spend` prints the SHA-256 of the plan file and of every file it reads. Since
the plan is not in the `.port`, LP-1 and LP-4 need no migration.

### 4. What `spend` reads, and what it does not call

portable does not call beans or fit, and adds no provider for them. `duk`
stays the only route to fafnir's data (ADR 0032). The alpha-tango skill chains
the tools: beans writes its schedule, fit builds the ladder, `po` sets the
sleeve, `spend` reads those outputs as files given by path, and
`po rebalance --raise` funds the budget. A file that does not parse, names
another as-of date, or carries a float where a decimal is expected is refused.

Financial capital comes from the `.port` alone. beans supplies only what is off
the book (pay, benefits, spending, obligations), so the portfolio is never
counted twice.

### 5. `d` is stated, real, geometric and annual, with no default

`d` is a required input with a named source: a number written in the plan, or
a CMA read through `duk forecast cma` by model and run (LP-8, once the
forecasts' VM-A11 has loaded its history). The CMA's geometric form less its
stated inflation is used. If a figure is arithmetic or nominal, the conversion
is computed in `Decimal` and printed beside it. Amortizing at a `d` above the
sleeve's true return front-loads spending, so a missing or unlabelled `d` is
refused, never assumed.

### 6. The budget

For year `t`:

- the sleeve's withdrawal is `f_t` times the sleeve's market value at
  `--as-of`, valued as a snapshot values it;
- the ladder's cash flow is the year's real amount (until LP-7), or, from LP-7,
  the coupons and maturities of the TIPS held, at their index ratios;
- the budget is their sum. Guaranteed income from beans (pay, pensions, Social
  Security) is shown beside it, never added into it.

`f_t` is computed in `Decimal` under `money_context`, with integer powers only.
The plan's year `t` and the years left are printed, so a mid-year `--as-of`
says which year it used. `t` after `T` is refused.

### 7. The floor (LP-4)

The floor gap is `need` spending less guaranteed income, by year, in today's
dollars, from beans#56's schedule. The ladder is sized to cover it through
year 30, the longest TIPS. Its cost comes from fit's ladder file, priced at
today's TIPS real yields, never from beans' own discount rate. The sleeve is the
`.port`'s value less the ladder's cost and any legacy reserve. The paper's
confidence rule is a check on that split (§9), not the sizing.

### 8. TIPS in the book (LP-7)

TIPS mathematics is split by purpose. The book of record is computed here, in
`Decimal`:

- the reference CPI and index ratio under Treasury's rules (31 CFR 356,
  Appendix B);
- inflation-adjusted principal and coupons;
- accrued interest;
- the par floor at maturity;
- the yearly accretion, taxed in taxable accounts.

All of it goes into replay and the rebuild test (invariant 3), with Treasury's
published index ratios as goldens. fit does the analytics (real yield and
price, a real curve, building a ladder), and its cash flows are the
cross-check. fit cannot keep this book: it computes in doubles, and invariant 1
forbids them here. LP-7 takes its own ADR before any code. It changes the
instrument model and the tax engine, so it starts with a migration and a check
at the phase boundary.

Until LP-7, a TIPS entered as `InstrumentType.BOND` misstates value, accrual and
tax, because the index ratio is missing. So until then `spend` never reads the
ladder from holdings: the plan states the ladder's real cash flows (§3), and the
ladder's classes are excluded from the sleeve's value.

### 9. The confidence check (LP-8)

The average and worst withdrawal at a stated confidence come from paths built
from fafnir, not from the paper's 1871 series. The sleeve's own history since
1999 is resampled in blocks into 30-year paths and recentred on `d`. That is
less than one independent 30-year period, so every percentile is printed with
the count of independent periods behind it. A sleeve whose youngest holding
has less than the stated minimum history is refused. The paper's split for a
target minimum and average, and its four TIPS-yield cases, are computed from
those paths. The Shiller series is an optional cross-check, supplied as a
file.

### 10. Output and refusals

`--format json|csv|markdown|table`, an output schema under `schemas/`, and
`--as-of` on every command. Every report carries the theoretical label and
says plainly that:

- the budget is pre-tax and in real terms;
- RMDs, contribution limits and penalties are outside it (#33);
- the paper's probabilities are degrees of belief, not frequencies;
- it is not advice.

Nothing `spend` reports is a GIPS figure, and nothing is linked to the track
record.

`spend` refuses, with a stable code, when:

- `d` is missing;
- a holding in the sleeve or ladder is unclassified;
- a price is stale beyond tolerance;
- `t` is after `T`;
- an input file's hash is not the one the plan names;
- a schedule's basis is nominal where real is needed.

## Phases

| Milestone | Scope here | Depends on |
|---|---|---|
| LP-1 (#124, built in 0.36.0) | `spend budget`: the plan file, `f_t`, the ladder as a stated schedule, the sleeve from the `.port`'s classes, `po`'s target `.bmk` recorded by hash; goldens on `PMT` and the paper's Table D1 (7.46% at 30 years for 100% stock at 6.9%) | this ADR; after #22 |
| LP-2 (#125) | The ladder outside the allocation policy, never traded by `po` | LP-1 |
| LP-4 (#126) | The floor, from beans#56's schedule and fit's ladder file | LP-1; beans#56; fit LP-6 (fit#12) for the ladder file |
| LP-7 (#127) | Inflation-indexed bonds in the book, under their own ADR | fafnir LP-5 (fafnir#505); fit LP-6 (fit#12) |
| LP-8 (#128) | The confidence check, and `d` from `duk forecast cma`; horizons from a mortality table | LP-1; forecasts VM-A11 |

## As built at LP-1 (0.36.0, #124)

`spend budget --plan FILE` over `--port`, in `src/portable_spend/`, with the
arithmetic in `services/decumulation.py` and the plan read by
`services/spending_plan.py`. Output schema `spend-budget-1.0`. The ADR left
five points open, and LP-1 settled them as follows.

- **The sleeve is the `.port`'s classes, not a `.bmk`.** The plan names the
  sleeve's and the ladder's classes (ADR 0048), and the sleeve is what the
  book holds of them at the end of `--as-of`, valued as `pt mark` values it.
  A `.bmk` holds weights, not dollars, so it cannot give a withdrawal. `po`'s
  target `.bmk` is optional in the plan (`sleeve.target`). It is recorded by
  its SHA-256, and refused with `PT-E-SPEND-INPUT-CHANGED` when the plan
  names another hash.
- **Every class held must be placed.** A holding with no class, or a class
  the plan names for neither part, is refused with `PT-E-SPEND-UNASSIGNED`,
  and that includes `cash`. Nothing held is left out to make the sum work.
- **Amounts are stated in the dollars of one date.** That date is
  `plan.dollars_of`, and it covers the reserve and the ladder's cash flows. A
  date in another month needs `--price-level`, the price level on `--as-of`
  over that on `dollars_of`, and the plan is refused without one
  (`PT-E-SPEND-PRICE-LEVEL`). Within one month the level is exactly 1, since
  CPI is monthly. Real amounts are never added to today's dollars
  unconverted. LP-5 makes CPI-U NSA readable through `duk`, and LP-7 reads
  the ladder from holdings.
- **`d`'s conversions are exact or stated.**
  - A nominal rate is deflated as `1 + r = (1 + n) / (1 + i)`.
  - An arithmetic rate is compounded to the median of a lognormal return,
    `1 + g = (1 + a) / sqrt(1 + (sigma / (1 + a))^2)`.
  - Each step is printed. The plan must say which basis and form it uses,
    and neither is assumed.
- **The plan year runs anniversary to anniversary** from `plan.start`. A 29
  February start falls on 28 February in other years. A date before the
  start, or after year T, is refused (`PT-E-SPEND-OUTSIDE-PLAN`).

Two more codes cover the rest: `PT-E-SPEND-PLAN`, for a plan file `spend`
cannot honour (an unknown key, a missing year, a zero weight, a reserve that
leaves nothing to spend), and `PT-E-SPEND-UNPRICED`. A list missing a year is
refused, never read as zero. The note on probabilities in §10 arrives with
LP-8, the first milestone that reports one.

## Test obligations

- `f_t` equals `PMT(d, n, 1, 0, 1)` for constant weights, and `f_T = 1`.
- Table D1's withdrawal rates for 100% stock at 6.9%: 7.46% (30 years), 13.26%
  (10 years), 22.75% (5 years).
- A sleeve valued at an as-of date gives the same budget, byte for byte, when
  rebuilt (invariant 6).
- Each refusal in §10 has a test.
- From LP-8, the paper's Appendix E, worked through §9's arithmetic on the
  paper's stated W_C, and the four TIPS-yield cases.
- From LP-7, Treasury's index ratios for every issue held, and portable's cash
  flows against fit's.

## Consequences

- A new CLI and a new service, at no cost to the existing ones until LP-2 lets
  the allocation policy exclude a ladder.
- The plan is reproducible only with its input files. Their hashes make a
  change visible, but `spend` cannot rebuild a missing file.
- LP-7 is the largest and riskiest piece. Until it lands, the ladder exists
  only as a stated schedule.
- The confidence check rests on less than 30 years of history, and says so.

## Alternatives considered

- **A `po` command.** Rejected: `po` optimizes weights in floating point. ARVA
  is an exact budget and a distribution of income, and sharing a CLI would
  blur both.
- **Read beans and fit through providers, as fafnir is read through `duk`.**
  Rejected by the owner: `duk` is fafnir's access point by design, and beans
  and fit are local clients that a workflow chains.
- **The paper's 1871 history as the confidence check's source.** Rejected by
  the owner in favour of fafnir's CMAs and the sleeve's own history. The paper's
  series covers only US stocks and 10-year Treasuries, which a sleeve `po`
  chooses may not resemble.
- **TIPS mathematics in fit alone.** Rejected: a TIPS held in a `.port` must be
  valued and taxed by portable's engines, in `Decimal`.
