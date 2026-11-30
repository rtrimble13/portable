# ADR 0052 — A one-page summary: returns beside the benchmark, risk, allocation, and the notes each figure already carries

- **Status:** Implemented (2026-11-30), released in 0.7.0. Accepted by the owner the same day: all seven open questions as recommended. See Owner's answers, and As built
- **Date:** 2026-11-30
- **Milestone:** v0.2, issue 11 (P1); roadmap item 11
- **Governs:** `PORT-GIPS-H01` (every annual period), `H02` (partial first and last periods), `H03` (assets beside returns), `H04` (method, basis and period on every figure), `H05` (the level-5 share, even at zero), `H06` (a break is never linked), `H08` (supplemental information kept apart), `G02` (a benchmark or a reason), `C01` (MWR only beside TWR), §9.3 (the disclaimer); `CLAUDE.md` invariants 6, 8 and 10
- **Supersedes:** issue 11's "disclosure block is generated" section and its "blocked on a doc gap" note (§6 below)
- **Depends on:** [ADR 0045](0045-multi-period-returns.md) (`pert periods`), [ADR 0046](0046-money-weighted-return.md) (`pert mwr`), [ADR 0048](0048-policy-allocation-and-drift.md) (allocation and drift), [ADR 0050](0050-benchmark-construction.md) (the benchmark and active return), [ADR 0051](0051-risk-figures.md) (`pert risk`)
- **Relates:** issue 64 (narrowing `docs/gips-standard.md` to what a single-reader tool needs), issue 10 (after-tax returns, which will join the supplemental section)

## Context

### What is missing

Every figure the summary needs now exists, each from its own command:

| Figure | Command | Its default basis |
|---|---|---|
| Returns over every period, the benchmark's and the active return | `pert periods` | net-of-fees |
| The three-year standard deviation, Sharpe and drawdown | `pert risk` | gross-of-fees |
| The money-weighted return, beside the time-weighted | `pert mwr` | net-of-fees |
| Allocation against the policy | `pt allocation drift` | market value |

Read together, they answer "how did I do, against what, at what risk, and am
I where I meant to be?" Read apart, they take four commands, four sets of
notes, and the reader's care to line their dates up.

### What issue 11 asked for, and what has changed since

Issue 11 was written before the project review of 2026-11-12. It asks for
two things the roadmap no longer does:
- **A `DisclosureEngine`** that builds the seventeen `PORT-GIPS-I*`
  disclosures as an ordered block with stable IDs, modelled on a GIPS Asset
  Owner Report.
- **The sample report layouts** in the printed appendices of the GIPS
  documents, read before the summary is designed (`docs/gips-standard.md`
  §11.2, gap G2). Automated conversion of the PDFs stops before reaching them.

The review cut composites, report disclosures and anything written for a
reader other than the owner (issues 33, 34 and 37), and the roadmap now says:
"The owner is the only reader, so there is no generated disclosure block."
Issue 64 proposes narrowing the standard document likewise.

### The traps

- **Two bases on one page, unlabelled.** Returns lead net-of-fees; risk
  figures are gross-of-fees by default (`PORT-GIPS-F04`). A page that shows
  both without saying which is which invites reading a σ against the wrong
  return.
- **Different dates, silently.** `pert periods` runs to `--as-of`; `pert
  risk` runs to the last month end on or before it; drift needs a snapshot on
  its day. A page whose sections end on different days must say so.
- **A section missing without a word.** A refused section that drops off the
  page reads as "nothing to report". `PORT-GIPS-G02` and `CLAUDE.md`'s
  explicit-null rule say the same thing: every absence has its reason.
- **MWR alone, or MWR as the headline.** It is permitted only beside the
  time-weighted return (`PORT-GIPS-C01`).
- **A note restated, drifting.** A note typed for the summary, rather than
  carried from the figure it explains, will one day disagree with it.

## Decision

### 1. One command, built from the services

**`pert summary`**, portfolio level only, for one `--as-of`. It calls the
services the four commands call: `services.periods`, `services.risk`,
`services.money_weighted` and `services.allocation`. No CLI imports
another, so allocation comes from its service in `portable_core`, not from
`pt`. Nothing is computed that a command does not already compute, so every
figure on the page equals the one its own command gives.

`--account` is refused. The summary is the total fund's: a portfolio is
what GIPS calls a total fund (`CLAUDE.md`, the glossary). An account has no
benchmark (ADR 0050, phase 3) and no allocation policy (ADR 0048).

### 2. The sections, in order

1. **Returns** (`PORT-GIPS-H01`–`H04`), net-of-fees by default, with
   `--basis` to choose another:
   - the to-date and trailing periods, then every fiscal year since
     inception, as `pert periods` gives them;
   - **one return per row**: the annualized rate for a period of a year or
     more, the cumulative return under a year (`PORT-GIPS-B07`). Each cell
     says which, as every return does;
   - beside it the benchmark's return and the active return, each over the
     same period and the same way, and the row's ending value and accounts
     holding value (`PORT-GIPS-H03`).

   Partial years are labelled (`PORT-GIPS-H02`), and a break in the track
   record is a row of its own, never linked across (`PORT-GIPS-H06`).
2. **Risk** (`PORT-GIPS-F01`–`F05`), gross-of-fees by default, as
   `pert risk` gives it: the rows at each fiscal year end and the latest
   month end, with σ, Sharpe and drawdown beside the benchmark's. The
   section heading names its basis and its last month end.
3. **Allocation** (ADR 0048): each class's target, band and actual weight
   on `--as-of`, with those outside their band marked.
4. **Valuation** (`PORT-GIPS-H05`): the share of value at level 5, valued
   on unobservable inputs or at zero for want of a market price (ADR 0028),
   as of the most recent fiscal year end and as of `--as-of`. **Shown even
   at 0%**: "0%" is information, and a missing row is not.
5. **In addition: the money-weighted return** (`PORT-GIPS-C01`): since
   inception, at the returns section's basis, beside the time-weighted
   return over the same days. Never the headline, and never shown without
   its time-weighted return. It is not supplemental information under
   `PORT-GIPS-H08`: it is a return GIPS recognises, permitted in addition.
6. **Supplemental information** (`PORT-GIPS-H08`), a section of its own,
   headed as such: the net-of-all-costs return since inception and over the
   latest fiscal year. After-tax returns (issue 10) will join it.

### 3. A section that cannot be computed

**It stays on the page, with its reason.** The page is still printed: a
refused section does not refuse the summary, as a refused row does not
refuse `pert periods` (ADR 0045 §3). The summary is refused only when the
returns section is, since nothing else on the page means anything without it.
For example:
- no allocation policy: the allocation section says so
  (`PT-E-ALLOCATION-NO-POLICY`) and names `pt allocation policy set`;
- no risk-free rate: the Sharpe cells are null, as in `pert risk`;
- no snapshot on `--as-of`: the allocation and the current level-5 share
  say so.

### 4. One date, and every section's own

Every section ends on `--as-of`, except risk, which ends on the last month
end on or before it (ADR 0051 §2). The page's title gives `--as-of`. Each
section heading gives its own end date where it differs, so no reader has to
infer it.

### 5. The notes

**Carried, not typed.** Each service already returns the notes its figures
need: the benchmark's description, changes and withholding (`G02`, `G04`,
`G05`); the missing-σ disclosure (`F02`); the risk-free rate named (`F05`);
the basis (`F04`); partial periods and breaks (`H02`, `H06`); estimates
(ADR 0044); level-5 holdings (ADR 0028). The summary gathers them in section
order, removes exact duplicates, and prints them once under the page. The
§9.3 disclaimer closes the page once.

**No `DisclosureEngine`, and no catalogue of `PORT-GIPS-I*` IDs.** The owner
is the only reader. A note generated by the code that computed the figure
cannot drift from it, which was issue 11's reason for a generated block; the
notes are that already.

### 6. Issue 11's doc gap does not block this

The appendices' sample layouts would show how a GIPS report sets out its
columns and notes. They are a model for a report written for prospective
clients, which this is not. The summary follows `pert periods` and `pert
risk`, whose layouts the owner has accepted. If the owner reads the
appendices and wants a change, it is a change to the formatter, not to any
figure.

### 7. Output

- **`table` and `markdown`**: one page of titled tables, in the order of
  §2, then the notes and the disclaimer. Markdown is the printable form.
- **`json`**: `summary-1.0`. Each section is the object its own command's
  schema already defines (`periods-2.0`'s rows, `risk-1.0`'s rows,
  `allocation-drift-1.0`'s classes, `mwr-1.0`'s returns), or null beside its
  refusal. A consumer that reads one command's output reads the summary's
  section the same way.
- **`csv`** is refused with a usage error: several tables are not one CSV.
  Each section's command gives its own.

The formatters gain **sections**: a `CommandResult` may carry several titled
tables, rendered in order. It is a rule in `formatters/`, once, not a page
built by hand in the command (`CLAUDE.md`, "Where things go").

## Test obligations

- Every figure on the page equals its own command's, run separately on the
  sample, at the same date and basis: the returns rows, the risk rows, the
  MWR, the drift. That is what makes the summary a view and not a second
  computation.
- `test_port_gips_h05_level5_share_rendered_even_at_zero`.
- `test_port_gips_h08_supplemental_section_is_apart_and_labelled`.
- MWR appears only beside its TWR (`PORT-GIPS-C01`).
- A refused section keeps its place with its reason; a refused returns
  section refuses the page.
- The notes: each appears once, and every note a section's command prints is
  on the page.
- A golden file of the sample's page in `table` and `markdown`, and the
  JSON against `summary-1.0`.
- `--account` and `--format csv` are refused, each with its reason.

## Open questions for the owner

1. **One return per row** (recommended): annualized from a year, cumulative
   under it, each labelled. Or both columns, as `pert periods` shows, which
   is wider than a page.
2. **The bases**: returns net-of-fees and risk gross-of-fees, each section's
   own default (recommended), each named in its heading. Or one `--basis`
   for the whole page.
3. **Where the MWR sits**: its own "in addition" section (recommended), or
   inside the supplemental section. GIPS treats it as a permitted return, not
   supplemental information, so putting it there would understate it.
4. **What the supplemental section holds now**: the net-of-all-costs return
   since inception and over the latest fiscal year (recommended), or nothing
   until after-tax returns exist (issue 10), with the section still headed and
   saying so.
5. **Portfolio only** (recommended), refusing `--account`.
6. **Issue 11's appendices**: not blocking (recommended). If you want the
   layout modelled on them, they need reading by hand, and the formatter
   changes after.
7. **Issue 11 itself**: rewritten to match this ADR when it is accepted, so
   the issue no longer asks for the `DisclosureEngine` (recommended).

## Owner's answers (2026-11-30)

All seven as recommended:

1. **One return per row**: annualized from a year, cumulative under it, each
   labelled.
2. **Each section's own default basis**, named in its heading: returns
   net-of-fees, risk gross-of-fees.
3. **The MWR in its own "in addition" section**, not the supplemental one.
4. **The supplemental section holds the net-of-all-costs return** since
   inception and over the latest fiscal year.
5. **Portfolio only**, refusing `--account`.
6. **Issue 11's appendices do not block the summary.**
7. **Issue 11 is rewritten** to match this ADR.

## As built (2026-11-30)

Where the code settles what the text above left open:

1. **A year's row shows a year's return.** Over exactly one year the
   annualized rate is the cumulative return (ADR 0045 §5), so such a row,
   every complete fiscal year among them, is labelled cumulative. Only a
   period longer than a year is labelled annualized. Same number, honest
   label.
2. **Each section is laid out by its own command.** `pert periods`,
   `pert risk` and `pert mwr` render their own tables and notes, and the
   summary reuses them: the returns table is `pert periods`' with one
   return per row picked from it. A row on the page is the row its command
   prints, with the same labels, marks and notes.
3. **Each note is printed once**, under the first section that carries it.
   The benchmark's description, for one, is under the returns and not
   repeated under risk.
4. **The allocation section** is built from `services.allocation` here,
   since `pert` may not import `pt`, and its classes are written in
   `allocation-drift-1.0`'s row shape. A test holds them to
   `pt allocation drift`'s.
5. **The level-5 share** is read from the return of the latest measured
   fiscal year and the since-inception return, each at its last day. A share
   of a zero value is null with its reason, never 0%.
6. **The money-weighted return** runs over the since-inception TWR's days,
   the current track record's, so a break never refuses it.
7. **`--risk-basis`** chooses the risk section's basis, gross-of-fees by
   default. `--basis` chooses the returns' and the MWR's, and does not take
   net-of-all-costs, which is the supplemental section's.
8. **The formatters gain sections and page notes** (`CommandResult.sections`,
   `CommandResult.notes`), rendered in order in `table` and `markdown`. A
   result with sections is refused in `csv`.

## Consequences

- **A new command**, `pert summary`, and a new output schema, `summary-1.0`:
  a minor release.
- **No schema change** to the `.port` file.
- **The formatters gain sections**, which any later report can use.
- **`CLAUDE.md`'s table** says `pert` gives a one-page summary.
- **Issue 11** is rewritten to match, its `DisclosureEngine` section
  withdrawn.
- **`docs/gips-standard.md` §11.2 gap G2** is recorded as not blocking the
  summary, and left open for the owner to close if they choose.

## Alternatives considered

- **A `DisclosureEngine` with the seventeen `PORT-GIPS-I*` IDs** (issue 11).
  Rejected: the roadmap removed the generated disclosure block, the owner is
  the only reader, and the notes each service returns are already generated
  from the state that produced the figure.
- **A script that runs the four commands and joins their JSON.** Rejected:
  it would be a second place the page's dates and bases are lined up, outside
  the code the tests hold, and it could not refuse a section without
  refusing the page.
- **PDF output.** Not now: markdown prints, and a PDF renderer is a
  dependency for a format nobody has asked for.
