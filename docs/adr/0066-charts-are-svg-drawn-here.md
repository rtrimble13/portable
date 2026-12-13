# ADR 0066 — Charts are SVG, written by `portable` itself from `pert`'s own figures, with nothing installed for them

- **Status:** Accepted (2026-12-13). The owner chose hand-written SVG over
  matplotlib and over leaving the drawing to the skill, after a prototype on
  the sample (see Owner's answers).
- **Date:** 2026-12-13
- **Milestone:** v0.2 (`pert`), requested for alpha-tango's
  `portfolio-analytics` skill, whose report embeds the charts
- **Governs:** `PORT-GIPS-B07` (nothing under a year annualized), `H02`
  (a partial period labelled), `H04` (method, basis and period on every
  return), `H06` (track records never linked), `G02` (the benchmark beside the
  return, or why not); `CLAUDE.md` invariants 1, 6, 8, 9 and 10
- **Depends on:** [ADR 0045](0045-multi-period-returns.md) (the periods and
  track records), [ADR 0048](0048-policy-allocation-and-drift.md) (drift),
  [ADR 0050](0050-benchmark-construction.md) (the benchmark beside each return,
  Cash (0%) where none is assigned), [ADR 0051](0051-risk-figures.md) (the
  calendar months and the drawdown)

## Context

`pert`'s reports are tables. The owner reads them to a CFA-charterholder
standard and wants professional charts beside them: the growth of the
portfolio against its benchmark, its drawdowns, the returns by period and by
year, the months, and the allocation against policy.

A chart is a figure presented to a reader. Everything that binds a table
binds it: a refused period cannot become a zero-height bar, a sub-year return
cannot be drawn on an annualized axis, and Cash (0%) cannot pass for a
market. A chart can also hide arithmetic. A growth line is linked returns,
and a drawdown line is a running peak. If a plotting script did that sum, it
would be a second implementation of `pert`'s figures, and nothing would check
it against the first.

Three ways were weighed. A throwaway prototype drew six charts of
`examples/sample.port` with the standard library alone.

| | Hand-written SVG | matplotlib | Data only; the skill draws |
|---|---|---|---|
| New dependencies | none | matplotlib, Pillow, fontTools, kiwisolver, contourpy: about 66 MB | none here |
| Import cost | nothing at `pert`'s start | 0.3 s warm, 1.5 s cold | none |
| Arithmetic | `Decimal`, in `formatters/` | floats: an exception to invariant 1 | wherever the skill puts it |
| Same inputs, same bytes | yes, so golden files test it | within one version and one FreeType only | the skill's affair |
| Output | SVG | PNG, PDF, SVG | anything |
| Layout | measured by hand | automatic | — |

## Decision

### 1. SVG, written by hand, from the standard library

- **Charts are SVG documents built as text** in
  `portable_core/formatters/charts/`. No plotting library is installed, and
  nothing is imported until `pert chart` runs.
- **Every coordinate is a `Decimal`**, written to one decimal place. So
  `formatters/` stays free of floats without an exception, and the same
  inputs give the same bytes.
- **Text is text**: labels are `<text>` elements, so a chart can be searched,
  copied and read by a screen reader. Each chart names itself in `<title>`
  and describes itself in `<desc>`, which also carries the §9.3 disclaimer
  verbatim, so a chart file separated from its report still carries it.
- **One light theme**, for print and for a report read on screen. The palette
  is a colour-blind-checked categorical pair: blue for the portfolio, orange
  for the benchmark. The diverging scale is blue for a gain and red for a
  loss, around a grey zero. Status red is kept for a class outside its band.
- **PNG and PDF are not made here.** SVG opens in a browser, VS Code and
  GitHub, and a browser prints it to PDF. A raster export, if one is ever
  needed, is an optional extra decided by its own ADR.

### 2. The figures are `pert`'s, and the drawing is only drawing

- **The formatter draws generic forms**: a line chart, a grouped bar chart, a
  heatmap and a bullet chart. They take values and labels and know nothing of
  returns. `formatters/` may not import `services/` (docs/architecture.md
  §1), and this keeps it so.
- **`services/charts.py` computes what no command reports yet**: the growth
  of 100 and the drawdown, both month by month. They are linked in
  `RETURN_CONTEXT` from the months `pert risk` measures, the same months its
  since-inception drawdown reads.
  - The deepest point drawn is `max_drawdown` of the same series, not a
    second search.
  - The growth line's last point is the since-inception return `pert periods`
    reports over the same days. A test holds the two equal.
- **Everything else is read whole from the service its own command calls**:
  - `period_table` for the trailing and the fiscal-year returns;
  - `risk_report`'s months for the monthly returns;
  - `allocation.drift` for the allocation.
- **`portable_pert/commands/chart.py` maps a report onto a chart**, as every
  command maps a report onto a table.

### 3. The six charts

| Chart | What it draws | Read from | Basis by default |
|---|---|---|---|
| `growth` | Growth of 100, the portfolio and the benchmark, at month ends | `services/charts.growth` | net of fees |
| `drawdown` | The fall from the running peak, at month ends, its deepest point marked | `services/charts.growth` | gross of fees (`F04`) |
| `trailing` | Month, quarter and year to date, 1, 3, 5 and 10 years and since inception, beside the benchmark | `period_table` | net of fees |
| `calendar` | Each fiscal year, beside the benchmark | `period_table` | net of fees |
| `monthly` | Every month by fiscal year, with each year's return | `risk_report` months, `period_table` | net of fees |
| `allocation` | Each class's weight against its target and band | `allocation.drift` | — |

- **`--basis` and `--risk-basis` choose the bases**, as `pert summary`'s do.
  The basis is in every chart's subtitle.
- **`--account` draws an account in absolute terms.** The benchmark is the
  portfolio's (ADR 0050), so an account's charts have no benchmark. The
  allocation policy is the portfolio's too, so `allocation` is not drawn for
  an account, and asking for it there is a usage error.

### 4. What a chart must say, as a table must

- **A refused period is drawn as a hatched slot marked "Refused"**, never as
  a zero, with `pert`'s reason in the notes under the chart.
- **A period over a year is drawn annualized and labelled so. A shorter one
  is cumulative and is never annualized** (`B07`): the value drawn is the
  service's annualized figure, which exists only for a year or more.
- **A partial period is marked ◦** and its dates given (`H02`).
- **Cash (0%) is marked †.** On the growth chart its stretch is a dotted grey
  line, not the benchmark's colour, and the notes say no benchmark was
  assigned.
- **Two track records are never linked** (`H06`). The growth and drawdown
  charts draw the current record, and say when an earlier one is left out.
- **A month with no return refuses the growth and drawdown charts**, as it
  refuses `pert risk`'s since-inception drawdown. A line across a missing
  month would be a guess. Nothing is estimated: `pert chart` takes no
  `--estimate`.
- **Every chart names its source command** in its notes, and its period, and
  shows its own figures to one decimal place, two under 1%. The tables, in
  full precision in `--format json`, remain the record.

### 5. `pert chart`

```
pert --port P --as-of D chart --out-dir DIR [--chart KIND ...]
     [--basis B] [--risk-basis B] [--account NAME]
```

- **Each chart is written to `DIR/KIND.svg`.** The folder is created if it is
  missing, and a file of that name is replaced.
- **Structured output goes to stdout, as everywhere** (invariant 8).
  - `--format json` is `chart-1.0`: for each chart its file, its SHA-256 and
    size, and either its plotted values in full precision or its refusal.
  - `table` lists the files.
  - The envelope carries the disclaimer.
- **Charts are refused one at a time.** A chart that cannot be drawn writes no
  file and is listed with its refusal. The command fails only when every
  chart asked for is refused, with the first refusal.

## Consequences

- **The tables stay the record.** A chart rounds for the eye; the figure in
  its table, or in `--format json`, is the one to quote.
- **Layout is measured by hand.** Text widths are estimated from character
  counts, and long notes are wrapped. A label longer than its space can crowd
  its neighbour. The golden files are where that shows, and are looked at
  when they change.
- **A chart's bytes are fixed by its inputs.** Golden files of the sample's
  six charts sit beside the summary's, regenerated with
  `PORTABLE_REGENERATE_GOLDEN=1` and reviewed as a diff.

## Not now

- **After-tax returns and the rolling three-year deviation as charts.**
  `pert after-tax` and `pert risk` can feed them; each waits until a report
  asks for it.
- **Estimated charts** (`--estimate`): each estimated point would need its
  own mark.
- **Interactive charts** (tooltips, zoom) and PNG or PDF export.

## Owner's answers (2026-12-13)

1. **The approach:** SVG written here from the standard library, not
   matplotlib, and not data left for the skill to draw.

## Test obligations

- **Unit tests**, `tests/unit/test_charts.py`:
  - the scales and ticks in `Decimal`;
  - escaping of every label;
  - a refused group drawn hatched and never as a bar;
  - the same chart rendered twice gives the same bytes;
  - no `float` is reached: `formatters/` passes the no-float rule
    unexempted.
- **Through the CLI on the sample**, `tests/integration/test_pert_chart_cli.py`:
  - the growth line ends at `pert periods`' since-inception return;
  - the deepest drawdown drawn is `max_drawdown` over the same months;
  - Cash (0%) is marked before 2025-01-03;
  - the 5- and 10-year slots are refused;
  - an account has no benchmark, and `allocation` is refused for one;
  - `--format json` validates against `chart-1.0`;
  - each of the six SVGs matches its golden file.
