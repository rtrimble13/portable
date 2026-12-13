# Contributing to `portable`

`portable` computes numbers its owner files real taxes from and defends real
investment decisions with. That governs everything below.

**A silently wrong number is the worst possible failure mode in this repo** —
worse than a crash, worse than a missing feature. When in doubt, refuse and
explain.

Read [`CLAUDE.md`](CLAUDE.md) first. It is the standing working agreement: the
invariants, the placement rules, and the domain traps. This document is the
mechanics.

---

## Before you start

- **Check [`docs/adr/`](docs/adr/).** Decisions have reasons and the reasons are
  written down. If you disagree, write the next ADR — do not silently revert.
- **Check [`docs/gips-standard.md`](docs/gips-standard.md)** before touching
  valuation, cash flows, returns, risk measures, or benchmarks. It is
  provision-traceable and each requirement carries its own acceptance test. If
  you believe a requirement there is wrong, the argument has to be made against
  the cited provision, not around it.
- **Check in at phase boundaries** on multi-step work, especially before a
  schema change.

---

## Setup

```bash
scripts/bootstrap.sh
source .venv/bin/activate
pre-commit install
```

---

## The invariants are not style preferences

Breaking one is a bug even if every test passes. The full list is in
`CLAUDE.md`; these are the ones contributors trip over.

1. **No binary floating point in any money, quantity, price, or rate path.**
   `Decimal` in Python, canonical decimal `TEXT` in SQLite. There is a lint rule.
   **Do not silence it** — inside a money-critical package the suppression marker
   is itself an error.
2. **The transaction ledger is append-only.** Triggers reject `UPDATE` and
   `DELETE`. Corrections are a reversing entry plus a new entry.
3. **All non-ledger state is derived and rebuildable.** If you add derived state,
   you add it to the replay path **and** to
   `tests/property/test_replay_reproduces_state.py` **in the same commit**.
4. **Cash is conserved**, and `sum(lot.remaining_quantity) == leg.quantity`. Both
   are property-tested. If your change makes one fail, your change is wrong.
5. **Determinism.** Same inputs, identical bytes out. No wall-clock, no locale,
   no unordered iteration in output.
6. **Never claim GIPS compliance, in any form.** Not in code, not in docs, not in
   a commit message, not in a report footer. There is a lint rule; it may not be
   silenced. The one approved disclaimer is `docs/gips-standard.md` §9.3.

---

## Where code goes

| Kind | Location |
|---|---|
| Business logic | `services/` — never in a CLI module, never in a repository |
| SQL against the `.port` file | `persistence/` and `schema/` — nowhere else |
| Reading fafnir | `providers/fafnir.py`, through `duk` only — no SQL, no driver (ADR 0032) |
| Typed domain objects | `domain/` — no I/O, no SQL, no business rules |
| Anything fafnir-shaped | `providers/fafnir.py` — nowhere else |
| Output formatting rules | `formatters/`, once, not inline at call sites |

**If two CLIs would need the same logic, it belongs in `portable_core`.** No CLI
imports another CLI, ever. `tests/unit/test_layering.py` enforces all of this.

---

## Tests

**Tests land with the code they test, not after.**

```bash
make test-fast    # unit only -- what pre-commit runs
make test         # unit + property + integration + golden
make check        # everything CI runs
```

- **Unit** — every service, every relief method, every corporate action, every
  day-count convention. Boundary cases on holding period (exactly one year, one
  year plus a day, leap years) are load-bearing. Do not "simplify" them.
- **Property (hypothesis)** — the invariants above, over generated transaction
  sequences.
- **GIPS acceptance** — the tests named in `docs/gips-standard.md` are part of
  the suite. When you implement a requirement, **link the test name into that
  requirement's `Test` line**, so the document doubles as a coverage map.
- **Integration** — end-to-end through the real CLI against a real `.port` file,
  asserting on parsed JSON. A fixture that builds a portfolio through the CLI
  builds it **once**, as a template, and each test gets a copy: write its calls
  as `_build_<name>(run_pt, portfolio)`, then wrap it in a module-scoped
  `build_template` fixture and a per-test `stack_template` one, as the files in
  `tests/integration/` do (`copy_template` for a fixture that makes its own
  file). Rebuilding per test was most of the suite's runtime.
  `tests/integration/conftest.py` refuses a template that a copy would not
  reproduce, and `tests/integration/test_templates.py` holds a copy to an
  in-place build.
- **Golden files** — so formatting regressions show up in a diff.

**The coverage number includes the CLIs.** `tests/integration` runs every CLI
in a process of its own, so that argument parsing and exit codes are covered
too. Each call is forked from a server that has already started Python and
imported the CLIs (`tests/forkserver.py`), which saves most of a call's cost;
a call that sets what Python reads at start-up (`PYTHON*`, the locale) runs as
a real subprocess, and `PORTABLE_TEST_FORK=0` makes every call one.
`tests/integration/test_forkserver.py` holds the two to the same exit codes
and bytes. `coverage` measures those processes because `[tool.coverage.run]`
sets `patch = ["subprocess", "fork", "_exit"]`: the coverage package's own
`.pth` file, installed with it into the dev venv, starts measurement in each
child and the data is combined with the workers'. Nothing of it is in the
wheel. Do not convert the integration tests to in-process calls to raise the
number.

**Before declaring any task done:** `make check` is green, and any new invariant
has a test that fails without your change.

---

## Schema changes

1. A **new numbered file** in `src/portable_core/schema/` — never an edit to an
   applied one.
2. Idempotent, and tested in both directions where reversible.
3. Bump `schema_version`; add a `CHANGELOG.md` entry.
4. `make docs` to regenerate `docs/schema.md` from the DDL comments.
   `tests/integration/test_schema_reference.py` fails until you do.
5. Money, quantity, price, and rate columns are `TEXT` with a `-- decimal`
   comment.

---

## No C++

`portable` is pure Python ([ADR 0061](docs/adr/0061-po-from-first-principles.md)).
`po`'s solvers are compiled libraries called through CVXPY, and floating point
is confined to `portable_core/optimize/`. A native need, if a profile ever shows
one, starts with a new ADR.

---

## Versioning and releasing

**Every version that reaches main is a release**
([ADR 0049](docs/adr/0049-every-version-on-main-is-a-release.md), the model
rtrimble13/fafnir, dorq and alpha-tango use). A pull request that changes what
ships raises the version, with the change. What ships is `src/`, `schemas/`,
`pyproject.toml` and `scripts/xlsx_to_csv.py`.

```bash
make version                  # the version here, on main, and the last release
make bump BUMP=minor          # or patch, major, X.Y.Z: from the version on main
```

`make bump` sets `__version__` in `src/portable_core/__init__.py`, the one place
it is written. It also turns `CHANGELOG.md`'s `[Unreleased]` into the release's
dated section. Commit both. CI's `version` job holds the pull request to the
rules:
- a change that ships raises the version;
- a migration, or a new major output schema, is a minor release at least;
- a raised version has a non-empty `CHANGELOG.md` section.

Merging publishes the release: `.github/workflows/release.yml` checks the merge
commit says the number, then creates the tag `vX.Y.Z` and the GitHub release.
[docs/releasing.md](docs/releasing.md) says how to choose the number, and what
to run after a pull.

## Commits and pull requests

- **[Conventional Commits](https://www.conventionalcommits.org/)**, small and
  reviewable, and **the message explains *why*** — the diff already shows what.
- **When a document becomes wrong, fix it in the same commit** that made it
  wrong. A stale `CLAUDE.md` is worse than none, and the same rule binds
  `docs/gips-standard.md`.
- **`make check` green** before you open the PR. It includes the version gate,
  so a pull request that changes what ships needs its `make bump` first.

---

## Push back

If the design is wrong, say so and make the case. In a domain this fiddly,
agreeable compliance is not the helpful behaviour.
