# ADR 0053 — After-tax performance: the pre-liquidation return the USIPC standards require, and mark-to-liquidation beside it

- **Status:** Phase 1 implemented (2026-12-01), released in 0.8.0: the pre-liquidation return, `pert after-tax`, schema 16 and the summary's after-tax rows. Phase 3, the after-tax three-year σ, implemented the same day, released in 0.10.0 (see Phase 3, as decided and built). Phase 2, mark-to-liquidation, implemented 2026-12-07, released in 0.19.0 (see Phase 2, as built), closing issue 10. Accepted by the owner on 2026-11-30: all eight open questions as recommended. See Owner's answers, and As built
- **Date:** 2026-11-30
- **Milestone:** v0.2, issue 10 (P2); roadmap item 12
- **Governs:** the USIPC After-Tax Performance Standards (revised effective 1 January 2011), not GIPS; `PORT-GIPS-H08` (supplemental information); `docs/gips-standard.md` §7.1; `CLAUDE.md` invariants 1, 6, 9 and 10, and its traps on wash sales, return of capital and tax advice
- **Depends on:** [ADR 0011](0011-tax-estimation-boundary.md) (what the tax engine computes, estimates and refuses), [ADR 0037](0037-wash-sales.md) (wash sales), [ADR 0039](0039-return-of-capital-reduces-basis-in-replay.md) (return of capital), [ADR 0040](0040-time-weighted-return.md) (daily sub-periods and Modified Dietz), [ADR 0045](0045-multi-period-returns.md) (`pert periods`), [ADR 0052](0052-one-page-summary.md) (the summary's supplemental section)
- **Supersedes:** issue 10's "post-liquidation" return and its acceptance criterion "post-liquidation ≤ pre-liquidation whenever there are unrealized gains" (§3)

## Context

### The standard, read from its text

After-tax performance is outside GIPS: it was removed at the 2010 edition and
handed to the US country sponsor (`docs/gips-standard.md` §7.1). The
governing text is the **USIPC After-Tax Performance Standards**, read for
this ADR from CFA Institute's copy on 2026-11-30
([gipsstandards.org](https://www.gipsstandards.org/wp-content/uploads/2024/10/usipc-after-tax-performance-standards.pdf)).
The provisions that decide a number:

| Provision | It says |
|---|---|
| A.1.a | Firms **must** use a realized-basis **"pre-liquidation"** method: the after-tax Modified Dietz, the after-tax linked IRR, or the after-tax daily valuation method. Each subtracts **realized taxes** from the period's gain, for example `(End − Start − Realized Taxes) / Start`. |
| A.1.b | The tax liability or benefit **must be recognized in the same period as the taxable event**. Daily valuation may account for it on the day of the event, or at month end. |
| A.1.c | Taxes on **interest must be recognized on an accrual basis**. |
| B.1.e | Taxes on **dividends should be** recognized on an accrual basis. |
| A.1.d | Taxes count **whether paid from the portfolio or from outside it**. |
| A.1.e | Use **consistently** either "anticipated tax rates" or the maximum federal (or federal, state and local) rates. |
| A.1.f | Use the **tax rates in effect for the period**. |
| A.1.h | **"Each portfolio … must be given full credit for net realized losses,"** assumed to be offset by gains later or elsewhere. |
| A.3.c, A.3.d, A.3.e | Disclose the lot-relief convention, the calculation method (with the sentence "The after-tax returns shown are subject to the limitations of the specific calculation methodology applied."), and the rates used. |
| A.4.c.b | After-tax returns must be identified as gross-of-fees or net-of-fees. |
| A.4.e | Report the **unrealized capital gains as a percentage of assets** at each annual period end. |
| A.4.f | Report the **dollar-weighted tax rate on ordinary income** (interest and dividends), to one decimal place. |
| A.4.h | The three-year annualized σ, from monthly returns, of the after-tax returns and the benchmark. |
| B.3.a | A method other than pre-liquidation may be shown **only in addition**, with its assumptions disclosed. |
| B.3.b | Where realized losses exceed realized gains, the **percentage benefit of tax-loss harvesting** is recommended. |

The guidance (Appendix A, C.i) also settles issue 10's "post-liquidation"
return. The **mark-to-liquidation** method values the portfolio at both ends
net of the tax due if everything were sold then. The mutual-fund
"post-liquidation" return is its special case for a portfolio started with
cash, and it "**cannot be linked for multiple periods** because doing so
would create duplicate taxation of the same events," and "**cannot sensibly be
applied** … when the portfolio is created with securities rather than cash."
The owner's portfolio was created with securities: its positions entered by
in-kind transfer with their own basis (ADR 0015, ADR 0017).

### What `portable` already has

- **Realized gains**, wash-sale adjusted across every account (ADR 0037),
  each with its holding period at disposition, so the short- or long-term
  rate is known.
- **Each account's effective-dated rate schedule**: short- and long-term
  federal, state, the net investment income tax, and a qualified-dividend
  rate. A missing schedule is `PT-E-TAX-NO-RATE-SCHEDULE`, never zero
  (ADR 0011).
- **A tax estimate on gains** in `services/tax.py`. It credits a loss as a
  negative tax at the account's rate, which is A.1.h's full credit. It
  combines rates as federal + state + NIIT, a plain sum. It does not tax
  income.
- **Income in the ledger by type**: interest, coupons, dividends with
  `is_qualified`, and short- and long-term fund gain distributions. Return
  of capital reduces basis and is not income (ADR 0039).
- **Accrued interest and ex-date dividends inside each valuation snapshot**,
  so the before-tax return already recognizes income on an accrual basis
  (ADR 0040, ADR 0041).
- **Daily sub-periods, and Modified Dietz across gaps**: both are methods
  A.1.a names.
- **Account types**: taxable, tax-deferred and tax-exempt.

### The traps

Each of these gives a plausible, wrong after-tax return.

- **A loss credited at zero, or carried forward.** A.1.h requires full
  credit when realized. Netting losses against a year's gains instead, or
  applying the $3,000 limit, follows the tax return, not the standard, and
  understates the return in a year of harvested losses.
- **Income untaxed.** Taxing only realized gains overstates the after-tax
  return by the full tax on interest and dividends, every year.
- **Tax recognized when it is paid.** Tax paid in April for last year's
  gains, taken in April, moves it across a period boundary (A.1.b).
- **A rate that is not the one in force.** A rate change applied backwards
  restates last year (A.1.f).
- **Every coupon taxed by the state.** Treasury interest is exempt from state
  income tax, and municipal interest from federal. A schedule's state rate
  applied to a Treasury coupon is a wrong number, and nothing in the rate
  schedule says which income is exempt.
- **A dividend of unknown character taxed as qualified.** It understates the
  tax. Taxed as ordinary, it overstates it. Either way it is a guess.
- **Post-liquidation linked across periods.** Each period's liquidation tax
  is charged again in the next, so the linked return double-counts it.
- **A sheltered account taxed.** An IRA's sale owes nothing now. Taxing it
  pre-liquidation is wrong. Ignoring the tax on withdrawal is a choice, and
  must be stated.

## Decision

### 1. The pre-liquidation return

**`pert after-tax`**, at the portfolio or one account, over the same periods
as `pert periods` (ADR 0045): to-date, trailing, since inception, and every
fiscal year. Each sub-period of the walk gains a realized-tax term:

- **Daily sub-periods:** `(End − Start − Flows − Realized Taxes) / Start`,
  A.1.a's daily valuation method.
- **Modified Dietz sub-periods,** across unpriced days:
  `(End − Start − Σ Flows − Realized Taxes) / (Start + Σ wᵢ Fᵢ)`, A.1.a's.

They are linked as the before-tax sub-periods are. Linking is valid because
a pre-liquidation tax is charged once, in the period of its event (the
guidance, Appendix A, C.i).

**Taxes are a deduction from the return, not a cash flow.** They are not in
the ledger, and A.1.d counts them however they are paid. The before-tax
return is unchanged.

### 2. What is taxed, at what rate, and when

Every tax is **recognized on the day of its taxable event** (A.1.b), in the
sub-period that contains it.

| Event | Taxable on | Rate (from the schedule in force that day, A.1.f) |
|---|---|---|
| Realized gain or loss | the trade date | short- or long-term federal by holding period, + state + NIIT, as `services/tax.py` estimates it. A loss is a negative tax, credited in full (A.1.h). Wash sales as ADR 0037 decides. |
| Fund capital-gain distribution | the ex-date | short- or long-term, by its type |
| Qualified dividend | the ex-date (B.1.e) | the qualified-dividend rate, else long-term, + state + NIIT |
| Non-qualified dividend | the ex-date | short-term federal (the ordinary rate) + state + NIIT |
| Interest and coupons | as accrued (A.1.c): each day's change in accrued interest, plus interest received that day, less accrued interest bought that day | ordinary + state + NIIT, subject to §4 |
| Return of capital | never | none: it reduces basis (ADR 0039) |

**One rate combination**, the plain sum `pt tax` uses, so that a gain's
after-tax figure and its `pt tax` estimate agree. The USIPC guidance's
"anticipated tax rate" allows for state tax being deductible against
federal (`federal + state × (1 − federal)`). That is question 2.

**The schedules are the "anticipated tax rates"** of A.1.e: the owner sets
them, for the owner's own circumstances, and they are used consistently.
Disclosed as such (A.3.e).

### 3. Mark-to-liquidation, in addition

**Not post-liquidation.** Issue 10 asked for a post-liquidation return. The
standard's own guidance says it cannot be linked across periods and
overstates the tax for a portfolio begun with securities, which this one
was. **Mark-to-liquidation** answers the same question, "what if I sold
everything?", without either defect, and the standard permits it in addition
(B.3.a).

- **Liquidation value:** market value, less the tax that would be due on
  every open lot's unrealized gain if sold that day, at the rate its holding
  period would then have. A lot with an unrealized loss reduces that tax, in
  full (A.1.h). A sheltered account's liquidation value is its market value.
- **The return:** A.1.a's formulas, with liquidation values in place of
  market values. Inflows and outflows count at their liquidation value: cash
  at face, and securities transferred in net of their embedded tax.
- **Monthly, by Modified Dietz between month ends.** Liquidation value needs
  every lot's basis on the day, which is the state as of a past date
  (ADR 0021). A month end is enough for a figure shown in addition, and the
  output says so.

Issue 10's acceptance criterion, "post-liquidation ≤ pre-liquidation
whenever there are unrealized gains", is withdrawn: it is false for
mark-to-liquidation. The guidance's own example shows 30.7% against 28.2%:
the liquidation value's smaller denominator outweighs the larger embedded
tax. The test is an identity instead (Test obligations).

### 4. What must be declared, or refuses

- **No rate schedule in force on a taxable event's day:**
  `PT-E-TAX-NO-RATE-SCHEDULE`, as `pt tax` refuses (ADR 0011).
- **A dividend whose `is_qualified` is unknown:** refused, naming it, until
  it is declared. It is never assumed either way. Since
  [ADR 0055](0055-dividend-character.md), it may be declared per
  instrument, from a date, where the ledger row says nothing.
- **Interest exempt from state or federal tax:** see question 4. Until it is
  declared, the after-tax return of a portfolio holding a Treasury or a
  municipal bond is refused, naming the instrument. Taxing its coupons at the
  full rate would be a silently wrong number.

### 5. Sheltered accounts

**A tax-deferred or tax-exempt account owes no tax inside it**, pre-liquidation
or mark-to-liquidation. Its after-tax return is its before-tax return. At
portfolio level its value is in the total and its gains untaxed. Tax on a
withdrawal from an IRA is outside the period's return and is not modelled.
The output says both, on every report where a sheltered account takes part.

### 6. The basis

**Net-of-fees** (A.4.c.b): the after-tax return is what the owner keeps.
Investment management fees are treated as **not deductible**, and the output
says so. Whether they are deductible is a question of current tax law for an
individual, which `portable` does not decide.

### 7. Beside the returns

As of each fiscal year end:
- **unrealized capital gains as a percentage of the portfolio's value**
  (A.4.e), from the open lots;
- **the dollar-weighted tax rate on ordinary income** (A.4.f), from the taxes
  §2 computes on interest and non-qualified dividends;
- **the percentage benefit of tax-loss harvesting**, in a year whose realized
  losses exceed its realized gains (B.3.b), with the guidance's formula: the
  tax value of the net losses over the average of beginning and ending value.

### 8. Output

- **`pert after-tax`**, with a new output schema `after-tax-1.0`: the
  periods, each with the pre-liquidation return (cumulative, and annualized
  over more than a year) and the mark-to-liquidation return, the realized
  taxes by kind, and §7's figures.
- **Every return is supplemental** (`PORT-GIPS-H08`): `is_supplemental`
  true, and SUPPLEMENTAL on its face. Method `twr`, and a new basis label,
  `after_tax_pre_liquidation` or `after_tax_mark_to_liquidation`, so neither
  can be read as a GIPS basis.
- **`pert summary`'s supplemental section** gains the pre-liquidation
  return since inception and over the latest fiscal year (ADR 0052, answer 4).
- **Every after-tax report states:**
  - the USIPC method sentence (A.3.d);
  - the rates and that they are the owner's own (A.3.e);
  - the lot-relief convention (A.3.c);
  - that it is not tax advice and not a substitute for the broker's 1099-B;
  - what wash-sale detection does not cover, the list every tax report
    carries;
  - §5 and §6.

### 9. Not now

- **After-tax benchmark returns** (B.1.b, B.4.b, recommendations): an index
  has no investor's taxes, and the guidance's shadow portfolios are their own
  project. The after-tax return is shown without a benchmark beside it, and
  says so.
- **The after-tax three-year σ** (A.4.h): `pert risk` over the after-tax
  monthly series, through the same function (ADR 0051), when the series
  exists. It is a requirement of the standard, so it is planned, in a later
  phase.
- **Bond premium amortization and discount accretion** (B.1.c, B.3.c): not
  in the ledger. Disclosed as not modelled.
- **Foreign tax credits** on foreign dividends: not modelled, and disclosed.

## Test obligations

- **The guidance's own example as a unit test:** pre-liquidation 28.2% and
  mark-to-liquidation 30.7% from Appendix A, C.i, Example 1. The arithmetic
  is in the test name.
- `test_after_tax_returns_are_supplemental`, and
  `test_after_tax_output_states_wash_sale_limitation` (issue 10).
- **A loss credited in full** in its period, with no carryforward (A.1.h).
- **Each taxable event on its day:** a gain, an ex-date dividend, accrued
  interest across a month end (A.1.b, A.1.c).
- **A rate change** taxes events on either side at their own rate (A.1.f).
- **A sheltered account** pays nothing, and the note says so.
- **The refusals:** no schedule, an undeclared dividend, undeclared exempt
  interest.
- **Mark-to-liquidation's identity:** the period's mark-to-liquidation gain
  is the pre-liquidation gain less the change in embedded tax, for a period
  with no flows.
- **The realized taxes on gains agree with `pt tax`'s estimates** over the
  same dispositions.

## Open questions for the owner

1. **Mark-to-liquidation in place of post-liquidation** (recommended), for
   the reasons in §3. Or post-liquidation as issue 10 asked, shown per
   period and never linked.
2. **Combining rates:** the plain sum `pt tax` uses (recommended), so the two
   agree. Or the USIPC guidance's `federal + state × (1 − federal)`, which
   assumes state tax is deductible against federal; for many taxpayers that
   deduction is now capped. The choice moves every after-tax return.
3. **Income taxed on the day it is recognized** (recommended, A.1.b, A.1.c,
   B.1.e). Or at month end, which A.1.b also permits.
4. **Exempt interest:** a declared tax character on each interest-bearing
   instrument, federal-exempt and state-exempt, with a refusal until it is
   declared (recommended). That is a schema change. Or refuse any portfolio
   holding a bond, which would refuse the sample and, likely, the real
   portfolio.
5. **Undeclared dividend character refuses** (recommended). Or is taxed as
   ordinary, the higher rate, and marked: conservative but a guess.
6. **Sheltered accounts untaxed, and the withdrawal tax out of scope**
   (recommended). Or an after-tax return over taxable accounts only.
7. **Net-of-fees, fees not deductible** (recommended).
8. **Phasing:**
   - **Phase 1:** pre-liquidation, §2's taxes, the refusals, §7, and the
     summary.
   - **Phase 2:** mark-to-liquidation.
   - **Phase 3:** the after-tax three-year σ.

   Recommended: three phases, checking in before any schema change (question
   4).

## Owner's answers (2026-11-30)

All eight as recommended:

1. **Mark-to-liquidation**, in addition, in place of post-liquidation.
2. **The plain sum of rates**, federal + state + NIIT, as `pt tax` uses.
3. **Income taxed on the day it is recognized**: the ex-date for dividends,
   as accrued for interest.
4. **A declared tax character on each interest-bearing instrument**, with a
   refusal until it is declared. A schema change, checked in before it is
   made.
5. **An undeclared dividend character refuses.**
6. **Sheltered accounts untaxed**, the withdrawal tax out of scope.
7. **Net-of-fees, fees not deductible.**
8. **Three phases**: pre-liquidation, then mark-to-liquidation, then the
   after-tax three-year σ.

## As built: phase 1 (2026-12-01)

Where the code settles what the text above left open:

- **Where it lives.** `services/after_tax.py`, not `services/tax.py`. A
  realized gain's tax *is* `TaxEngine`'s `estimated_tax` for that
  disposition, read, never recomputed, so the after-tax return and `pt tax`
  cannot disagree. The tests reconcile them year by year on the sample.
  Income is taxed in the new module, through one `_rate` that combines rates
  as `pt tax` does.
- **The formula's two parts.** A sub-period's Modified Dietz gain and
  capital are kept beside its return (`SubPeriod.measures`), so the
  after-tax sub-period return is `(gain - taxes) x days / capital` over
  exactly the before-tax return's denominator, then linked. USIPC Example 1
  (36.0% before tax, 28.2% after) is a unit test.
- **Bond interest, taxed as it accrues** (§2, answer 3), is computed day by
  day. It is the change in accrued interest on the face held, from the
  lots, plus any coupon received and any accrued interest exchanged in a
  trade that day, unrounded. A snapshot records accrued interest per
  account, not per instrument, so it cannot be read from there. A bond
  whose first coupon period is odd has no accrual function, so its days are
  refused, not guessed.
- **Schema 16, `instrument_tax_character`** (answer 4): `federal_exempt`
  and `state_exempt` as shares from 0 to 1, a required source, and
  effective-dated rows that are never edited. A mistake is replaced on its
  own date with `--corrects` and kept. The rate on income is then
  `(1 - federal exempt) x (federal + NIIT) + (1 - state exempt) x state`:
  income exempt from federal tax is exempt from the NIIT too. The CLI is
  `pt instrument tax-character set/show`. Its option is `--reference`, not
  `--source`, because `pt` already takes `--source` globally. **A fund's
  declaration is optional**: without one its dividends are taxed in full,
  and the note says so. Its capital-gain distributions are taxable whatever
  it declares. Only a bond's interest refuses undeclared.
- **A refusal is local.** A missing rate schedule, a dividend of unknown
  character or undeclared interest refuses only the periods containing that
  day. Each such row keeps its place with the refusal. The other rows are
  shown.
- **Years.** Each measured fiscal year carries §7's figures:
  - Unrealized gains are taken over every taxable account at the year's
    end, from `holdings_on`, over the period's ending value. A sheltered
    account's gains are never taxed, so they are not counted.
  - The ordinary-income rate is null in a year with no ordinary income, not
    0%.
  - The harvesting benefit is null unless losses exceeded gains.
- **One return per row** (ADR 0052's rule): annualized only over *more*
  than a year. `longer_than_a_year` moved to `domain/periods.py` so both
  commands use one test.
- **`after-tax-1.0` holds the pre-liquidation return only.** Phase 2 adds
  mark-to-liquidation beside it as an additive schema: `after-tax-1.2`, as
  it turned out, phase 3 having taken 1.1.
- **The summary** (§8) takes its after-tax rows from the same walk as its
  returns (`after_tax_table(..., periods=...)`) and publishes them under a
  new key, `data.after_tax`, beside `data.after_tax_refusal`, as
  `summary-1.1`. `data.supplemental` is unchanged, so a 1.0 reader still
  reads the page. Each entry is `pert after-tax`'s own row with `shown`,
  the one return the page prints.
- **`pt income dividend` has no default character** (0.8.1). It recorded a
  dividend as qualified unless `--non-qualified` was given, so a dividend
  entered by hand was never "undeclared", and §4's refusal could not fire
  for one. A non-qualified dividend entered without the flag would have been
  taxed at the long-term rate unseen. Now `--qualified` or `--non-qualified`
  is required, for a reinvested dividend too, and a dividend without one is
  refused with exit 2. An importer still records an unknown character as
  unknown, and the after-tax return refuses it there.

## Phase 3, as decided and built (2026-12-01)

USIPC A.4.h requires, as of each annual period end, "the three-year
annualized ex-post standard deviation (using monthly returns) of both the
after-tax composite and the benchmark". The owner accepted three
recommendations on 2026-12-01:

1. **The benchmark is the before-tax total-return index**, said so in
   the output: §9 computes no after-tax benchmark.
   - Over months set beside Cash (0%), its deviation reads 0.00% with the
     Cash disclosure, as `pert risk` shows it.
   - It is not refused, as ADR 0054's relative figures are: the deviation
     of a known 0% series is true, and tracking error against 0% was
     misleading.
2. **The before-tax deviation is shown beside it**, net of fees, over the
   same months. The standard does not ask for it. It shows how much taxes
   change the volatility.
3. **Net-of-fees only**, the after-tax return's own basis (§6). No
   `--basis`, and the note says why `pert risk`'s gross-of-fees default
   does not apply.

As built:

- **The months are `pert risk`'s.** `after_tax_table` builds a
  `risk_report` at net of fees. For each fiscal year it takes that report's
  row and that row's 36 counted months.
  - Each month's after-tax return is `after_tax` over the month's own
    window, from the same tax events as the table's rows.
  - The deviation goes through `annualized_deviation`, the function
    `pert risk` uses (`PORT-GIPS-F03`'s rule, applied by analogy).
- **The before-tax and benchmark figures are that row's**, so they equal
  `pert risk --basis net_of_fees` exactly, and a test holds them to it.
- **A month whose after-tax return is refused ends the run.** Before tax
  still stands.
  - The refusal is `PT-E-RISK-TOO-FEW-MONTHS`, with the month and its
    reason.
  - `context.cause` carries the original code, for example
    `PT-E-AFTER-TAX-INTEREST-UNDECLARED`.
  - `months` counts the run that did have an after-tax return.
- **Where `pert risk` has no three-year figure**, every deviation carries
  its refusal and the count of months that did count.
- **The benchmark disclosures** of the risk report travel with the table
  (`benchmark_disclosures`), so the Cash (0%) months are explained beside
  the 0.00% they produce.
- **`after-tax-1.1`**: each year's `deviation` object, a top-level
  `deviation` stating the method, and `benchmark_disclosures`. Nothing in
  1.0 changed. The summary's after-tax rows are unchanged, so it stays at
  `summary-1.2`.
- **The test** recomputes 2025's figure without the report's walk. For each
  month it takes `time_weighted_return`, deducts that month's taxes with
  `after_tax`, and then takes `statistics.stdev`.

## Phase 2, as built (2026-12-07)

Mark-to-liquidation (§3), shown beside every pre-liquidation return.

- **The embedded tax is the sale path's** (`services/liquidation.py`). On a
  date, every open lot in a taxable account is sold, all of it, through
  `LotEngine.select` under the account's default relief method,
  `LotEngine.realize` (or `realize_cover` for a short lot, always
  short-term, ADR 0038), and `TaxEngine.estimate` at the rate in force that
  day. Nothing is stored. The price is refused missing or stale as a
  snapshot would refuse it. A test holds the embedded gain to `pt holdings`'
  unrealized gains and the embedded tax to `pt lot candidates` at every
  year end of the sample.
- **No wash sale is applied to the hypothetical sale.** Nothing is bought
  after it, and a loss is credited in full (A.1.h). The output says so.
- **One replay over every month end** (`over_dates`, ADR 0021), not one
  per date. It adds about a tenth of a second on the sample.
- **A month is composed exactly from the walk's sub-periods**
  (`month_parts`). The gains add. The capital moves each sub-period's
  day-weighted flows, and the fees the basis undoes, by the days between
  the month's start and the sub-period's. No flow is re-dated, and a unit
  test holds it to `dietz_parts` over the whole month. A run of unpriced
  days across a month end carries that month on to the next month end it
  reaches: a liquidation value is taken only on a valued day.
- **The formula** (`liquidate`) is `(gain - realized - (ET_end - ET_start))
  x D / (capital - D x ET_start)`, A.1.a's with liquidation values in place
  of market values and cash flows at face. Example 1 (30.7%) is a unit test.
  So is the identity, on every month of the sample without flows.
- **Monthly, so it differs from the daily pre-liquidation return by method
  as well as by tax.** Over a scope with no taxable account it is the
  net-of-fees return by monthly Modified Dietz, not the daily figure. The
  note says so.
- **Refused, not guessed**, with `PT-E-AFTER-TAX-NOT-LIQUIDATED` where no
  other code fits:
  - a month in which securities moved in kind into or out of a taxable
    account. §3 counts such a flow "net of its embedded tax". That needs
    the transferred lots' basis valued on the transfer day. It is not
    built, so the month is refused rather than counted at face. The sample
    has none.
  - an instrument with no market price (its zero is a convention, ADR
    0028, not a sale price);
  - a lot with no basis (ADR 0017 §2b);
  - a return estimated over unpriced days (ADR 0044);
  - a missing or stale price, or no rate schedule, under those codes.
  A pre-liquidation refusal refuses mark-to-liquidation too, with the
  same error.
- **`after-tax-1.2`**, not 1.1 as §8 and phase 1 said: phase 3 took 1.1.
  Each row gains `mark_to_liquidation` (cumulative and annualized, basis
  `after_tax_mark_to_liquidation`, supplemental) or
  `mark_to_liquidation_refusal`, never both and never neither. A
  top-level `mark_to_liquidation` states the method. `pert summary` keeps
  `after-tax-1.0` rows and does not compute it.

## Consequences

- **A new command and schema**, `pert after-tax` and `after-tax-1.0`: a
  minor release.
- **Possibly schema 16** (question 4).
- **`services/tax.py` gains income**, at the same rates and combination as
  gains, and the rate lookup is shared.
- **Issue 10** is rewritten to match: mark-to-liquidation in place of
  post-liquidation, and its acceptance criterion replaced.
- **`docs/tax-methodology.md`** gains a section on after-tax returns, and
  **`docs/gips-standard.md` §7.1** cites the provisions read here.

## Alternatives considered

- **Post-liquidation, as issue 10 asked.** The standard's guidance gives two
  defects, and the second applies directly to a portfolio begun by in-kind
  transfer.
- **Losses netted within the tax year, with the $3,000 limit and
  carryforward.** That is the tax return, not the return the standard
  defines, and A.1.h forbids it.
- **Taxes as cash flows out of the portfolio.** They are not in the ledger.
  Inventing them would change the before-tax return too, and A.1.d counts
  them wherever they are paid.
- **The maximum federal rates** (A.1.e's alternative). They suit a composite
  of many clients; for one owner with their own schedules, the anticipated
  rates are the truer figure.
