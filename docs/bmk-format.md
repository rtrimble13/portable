# The `.bmk` index file, and `bmk`

A `.bmk` file is one index: a benchmark, a blend, or a synthetic index for
factor work. `bmk` defines it, reads its market data, and builds its levels.
The design and its reasons are [ADR 0050](adr/0050-benchmark-construction.md);
the tables are [bmk-schema.md](bmk-schema.md), generated from the DDL.

An index is **theoretical**. It is a benchmark or a factor, never performance
anyone earned, and it is never linked onto a portfolio's own returns
(`PORT-GIPS-J04`).

## What the file holds

| Group | Tables | Rule |
|---|---|---|
| **Your definition** | `methodology`, `reconstitution` and `reconstitution_member`, `security_event`, `distribution_schedule` | Dated and never edited. A row entered wrongly is replaced on its own date with `--corrects`, and kept (ADR 0025). |
| **Market data** | `security`, `security_symbol_history`, `trading_day`, `close`, `split`, `dividend`, `market_cap` | Each row records its source. A refresh adds rows. Changing one already stored is refused unless restated with a reason, which `input_restatement` logs. |
| **Built** | `build`, `level`, `holding`, `rebalance_weight`, `reinvestment` | Replaced by every `bmk build`, and reproduced exactly by a rebuild. `bmk validate` checks that. |

A file is self-contained: it rebuilds with no network, and two builds of the
same file write the same bytes.

## How an index is computed

**It holds units, not weights.** At a rebalance or reconstitution close, the
method's target weights become units: `units = weight × level ÷ close`.
Between them, the units hold and the weights drift with prices.

| Weighting | Target at each rebalance |
|---|---|
| `custom` | the weights the membership declares, summing to exactly 1 |
| `equal` | 1/N of the members |
| `cap` | each member's market cap × free float, over the total |
| `price` | one unit of each member, and a divisor |

**Rebalancing rules:** `daily`; `monthly`, `quarterly`, `semiannual` or
`annual`, at the close of the period's last session; `drift_band`, at a close
where a weight stands further from its target than the band (custom or equal
only); or `never`. A price-weighted index is `never`: only a reconstitution
changes it.

**Each day, in order:**
1. **At the open**, a split multiplies a holding's units by its ratio. Under
   `price` it changes the divisor instead. Neither level moves. A spinoff's
   shares are added.
2. **At the close**, `price level = Σ(units × close) ÷ divisor`.
3. **A dividend going ex** that day adds `Σ(units × dividend) ÷ divisor`
   index points, and the total-return level chains on the price level:
   `tr_t = tr_{t-1} × (price_t + points_t) ÷ price_{t-1}`. That is the dividend
   reinvested across the whole index at its ex-date close. Every one is a
   `reinvestment` row.
4. **After the close**, three things happen, in order:
   - a declared delisting or merger is settled at what it paid, and the
     proceeds are reinvested across the index;
   - a reconstitution or methodology change takes effect;
   - the units reset to the targets if either of those happened, or the
     rule falls due.

The **price-only level** is kept for factor work, and as the base of the
chain. It is never a benchmark (`PORT-GIPS-G01`).

## What stops a build

Nothing is carried forward, assumed or skipped (`CLAUDE.md` invariant 9). Each
of these names the security and the day:

| Code | Why |
|---|---|
| `PT-E-INDEX-CLOSE-MISSING` | A member has no close on a session it is held. |
| `PT-E-INDEX-EVENT-UNDECLARED` | A member has no close after a date, and nothing says what it became. Declare it with `bmk event add`. |
| `PT-E-INDEX-NO-SCHEDULE` | A security held has no declared distribution schedule. |
| `PT-E-INDEX-DIVIDEND-GAP` | A security has a longer gap between dividends than its schedule allows, or a declared non-payer paid. |
| `PT-E-INDEX-CAP-MISSING` | A cap-weighted member has no market cap on a rebalance date. |
| `PT-E-INDEX-ONE-ISSUER` | Two securities of one issuer are in one membership. |
| `PT-E-INDEX-DEFINITION` | The definition cannot be built, for example custom weights a departure leaves short of 1. |

**The schedule is the total return's safeguard.** A missing dividend
understates a total return silently, so each security declares how it pays:
`none`, `monthly`, `quarterly`, `semiannual`, `annual`, or `irregular` with
the longest gap allowed. The periodic schedules allow gaps of 45, 120, 210 and
400 days. `bmk schedule propose` reads each security's dividend history and
proposes one. `bmk schedule accept` declares the proposals, marked as
proposed and accepted.

## Where the market data comes from

**From fafnir**, through `duk` alone (ADR 0032), by fafnir's security id,
never by a ticker:
- unadjusted closes, `duk ph sid:N --close --exact`;
- splits and cash dividends, `duk ca sid:N --exact`, read from a year
  before the base date so the first schedule can be checked;
- the calendar, `duk tc`;
- market caps for a cap-weighted methodology, on the dates it rebalances,
  `duk mc sid:N... --exact`.

fafnir derives each cap on read: the raw close × the shares outstanding of
the latest balance sheet known that day × SF1's share factor. It is point in
time, so a historical build does not look ahead. Each cap is stored with the
filing behind it.

There is no cap for a fund, an ETF, a secondary share class, or a security
Sharadar does not feed. A file can supply one, marked as such. There is no
float in SF1: declare a free float per member with `SYMBOL/0.8` and
`--free-float-source`.

**From files**, through `--source file`:

| Setting | File |
|---|---|
| `price_file` | `symbol,date,price`: unadjusted closes |
| `action_file` | `symbol,action_type,ex_date,...`: `split` with `split_numerator` and `split_denominator`, `cash_dividend` with `cash_amount` |
| `calendar_file` | `exchange,date`: every session, and nothing else |
| `cap_file` | `symbol,date,market_cap`, optionally `close_raw`, `shares_outstanding`, `share_factor`, `fiscal_date`, `known_from`, `source` |

Each setting is a key in `~/.portablerc` or a `PORTABLE_*` variable.

A file may list a spinoff or a merger. A refresh does not read those, and
says so: declare them with `bmk event add`.

## A worked example

```bash
bmk init us4.bmk --name "Four US stocks, cap-weighted, quarterly" \
    --description "Large caps for the equity sleeve" --base-date 2024-01-02
export PORTABLE_BMK=us4.bmk PORTABLE_SOURCE=fafnir
bmk --as-of 2024-01-02 security add AAPL
bmk --as-of 2024-01-02 security add MSFT
bmk --as-of 2024-01-02 security add XOM
bmk --as-of 2024-01-02 security add JPM
bmk methodology set --weighting cap --rebalance quarterly --effective-from 2024-01-02
bmk reconstitute AAPL MSFT XOM JPM --effective-date 2024-01-02
bmk refresh --through 2025-06-30
bmk schedule propose
bmk schedule accept
bmk build
bmk levels --from 2025-06-02
bmk --as-of 2025-06-30 holdings
bmk validate
```

A custom blend states its weights: `bmk reconstitute VTI=0.6 BND=0.4 ...`.
A later membership is a full list, dated: `bmk reconstitute ... --effective-date 2025-04-01`.
The same list can be typed in a file instead, `bmk reconstitute --from
weights.csv`: a header naming `symbol` and, as needed, `weight` and
`free_float`, then one row per member, every member. It writes what the
command line writes. The file is an input to `bmk`; `po` reads the `.bmk`.

**A custom index is how `po` reads a model** (ADR 0061 §2): its declared
weights on a date are a book, with no build. The monthly returns `po`
estimates from are computed from the file's stored closes, splits and
dividends, the way the total-return level is (a split at the open of its
ex-date, a spinoff's shares at their close, a dividend reinvested at its
ex-date close). They reach back only as far as the base date: a five-year
window needs a base date five years back, and a shorter history is reported
on every estimate rather than dropped.

`examples/sample.bmk` is a generated example: five fictional stocks,
cap-weighted and rebalanced quarterly through 2025, with a split, quarterly
dividends, a free float and a reconstitution. It is `examples/sample.port`'s
benchmark from 2025-01-03. `make fixtures` rebuilds it, and
`tests/integration/test_sample_index.py` checks a level by hand.
`examples/sample_model.bmk` holds the same stocks over the same inputs as a
custom-weighted model portfolio, its weights declared on 2025-01-02 and
2025-07-01: the `.bmk` book `po` is tested on.

## Rehearsed on fafnir (2026-11-27)

`bmk` was run against the live warehouse through `duk` 3.2.0, and each result
was checked against references computed from `duk` directly, outside
`portable`. No price is recorded here, only how far apart the two came out.
`scripts/rehearse_index.py --work DIR` repeats every check where `duk`
reaches the warehouse, and exits 1 if one fails.

| Check | Index | Reference | Agreement |
|---|---|---|---|
| Cap weights at a quarterly rebalance | AAPL, MSFT, XOM, JPM, cap-weighted, quarterly, 2024-01-02 to 2025-06-30 | each `duk mc` cap over their sum | identical, every digit |
| Price return over a quarter with no rebalance | the same | the units held × `duk ph --exact` closes | identical, every digit |
| Total return over 18 months, six dividends each | AAPL alone; XOM alone | the `duk ph` closes and `duk ca` dividends, compounded by hand | within 1e-32 |
| The same, against fafnir's adjusted series | AAPL alone; XOM alone | `duk ph --adj` | −1.3 and +0.9 bp |
| A cap-weighted index holding an ETF, or a secondary share class | AAPL with SPY; AAPL with GOOG | none: `duk mc` has no cap | refused, `PT-E-INDEX-CAP-MISSING`, naming it |
| A T-bill fund's total return, 17 monthly distributions (2026-11-30, ADR 0051) | BIL alone | the `duk ph` closes and `duk ca` distributions, compounded by hand | within 1e-32 |

**The adjusted series is a different convention, not a missing dividend.**
`duk ph --adj` compounds `close ÷ (previous close − dividend)` on an
ex-date. Recomputed that way from the same closes and dividends, it agrees
with `--adj` within what rounding `--adj` to the cent allows (−0.39 bp
against ±0.52 for AAPL, −0.89 against ±1.02 for XOM). `bmk` instead reinvests
at the ex-date close, `(close + dividend) ÷ previous close`, as the major index
providers do (ADR 0050, answer 4). The two conventions differ by about a basis
point a year at these yields. Comparing a `bmk` total return with an adjusted
price series means knowing which convention each uses.

## Output

`bmk levels` (`bmk-levels-1.0`) and `bmk holdings` (`bmk-holdings-1.0`) are
validated JSON. `levels` refuses unless the build is current: built from the
definition and inputs the file holds now, whose hash it carries.

## As a portfolio's benchmark

ADR 0050, phase 3. Two commands, and `pert` does the rest:

```bash
pt benchmark import us4.bmk --yes
pt benchmark assign "Four US stocks, cap-weighted, quarterly" \
    --effective-from 2025-01-02 --change-type prospective \
    --reason "The equity sleeve's index" --yes
pt benchmark show
pert periods
```

- **`pt benchmark import FILE.bmk`** copies the index's total-return levels
  into the `.port`, each sourced `bmk:<inputs hash>`, so the portfolio stays
  self-contained. It also copies the weights at each fiscal year end
  (`PORT-GIPS-G03`). The index must be built from its current inputs, and is
  only read. Run again after `bmk refresh` and `bmk build`, it adds the new
  days. A level it would change is refused with
  `PT-E-BENCHMARK-RESTATEMENT` unless `--restate REASON`, which logs each
  one.
- **`pt benchmark assign NAME`** makes it the portfolio's benchmark from a
  date, `prospective` or `retroactive`, with a reason. Before any
  assignment, the benchmark is `Cash (0%)` (ADR 0030). With `--corrects`
  it replaces the benchmark assigned from that same date, over every day
  that one covered: the change is retroactive, the replaced row is kept and
  no longer read, and the disclosure names it (ADR 0056).
- **`pert twr` and `pert periods`** set the benchmark's return over exactly
  each return's days beside it, and the active return at each basis:
  - each benchmark is measured over the days it was in effect, and the
    returns are linked;
  - a daily index is read at its last level on or before a day, inside its
    span. A period past its last level has no benchmark return, and says
    why;
  - an account's return has none: a benchmark is the portfolio's;
  - each change is disclosed for as long as `PORT-GIPS-G04` requires.

Long-short factor portfolios are built as two long-only legs (answer 7).

## As a portfolio's risk-free rate

ADR 0051. A Sharpe ratio is computed over a risk-free rate, and `bmk` builds
one as it builds a benchmark: a T-bill fund held alone, never rebalanced,
every monthly distribution reinvested. fafnir holds BIL from 2007 and SGOV
from 2020. A fund's return is net of its expenses, about 0.14% a year for
BIL, so the rate is understated by that much, and the report says so.

```bash
bmk init rf.bmk --name "US T-bills, 1-3 month (BIL), total return" \
    --description "SPDR Bloomberg 1-3 Month T-Bill ETF, every distribution reinvested" \
    --base-date 2020-12-31
export PORTABLE_BMK=rf.bmk PORTABLE_SOURCE=fafnir
bmk --as-of 2020-12-31 security add BIL
bmk methodology set --weighting custom --rebalance never --effective-from 2020-12-31
bmk reconstitute BIL=1 --effective-date 2020-12-31
bmk refresh --through 2025-12-31
bmk schedule propose
bmk schedule accept
bmk build
pt benchmark import rf.bmk --yes
pt risk-free assign "US T-bills, 1-3 month (BIL), total return" \
    --effective-from 2021-01-04 --reason "The cash alternative" --yes
pert risk
```

Assigning it as the risk-free rate does not make it the benchmark. With no
rate assigned, `pert risk` shows no Sharpe ratio, and says why.

`examples/sample_rf.bmk` is the sample's: a fictional T-bill fund on a
fictional weekday calendar, closing at 100.00 and paying a twelfth of a yearly
rate each month. `examples/sample.port` assigns it from inception.
