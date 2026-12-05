# ADR 0060 — `portopt` arrives pinned by commit, is built only when asked for, and is checked by references it does not share

- **Status:** Superseded before acceptance by [ADR 0061](0061-po-from-first-principles.md) (2026-12-05): the owner asked for `po` to be reconsidered from first principles, and `portopt` is not integrated. Kept for its reading of `portopt`. Drafted 2026-12-02 with six open questions, never answered
- **Date:** 2026-12-02
- **Milestone:** v0.3, issues #13 (P0) and #65 (P2)
- **Amends, if accepted:** [ADR 0008](0008-cpp-integration-and-fallback.md) (the reference-implementation rule, question 2); `CLAUDE.md` "C++"; ADR 0005 (a rounding boundary for optimizer weights, question 5)
- **Depends on:** [ADR 0059](0059-linux-only.md) (Linux only)
- **Relates:** #12 (the `po` epic), #14–#18 (what is built on this), #36 (rebalancing)

## Context

### What `portopt` is, as read on 2026-12-02

[`rtrimble13/po`](https://github.com/rtrimble13/po), commit `c7d687b`, MIT:

- **A C++17 library**, built with CMake. Its dependencies are fetched at
  configure time with `FetchContent`: Eigen 3.4.0, nlohmann/json 3.11.3,
  toml++ 3.4.0, spdlog 1.14.1 and CLI11 2.4.2, plus pybind11 2.12.0 for the
  bindings and Catch2 3.6.0 for its tests.
- **Methods:** mean-variance, Black-Litterman, minimum CVaR, HRP, risk parity
  and more.
- **Constraints:** box, budget, group, turnover, tracking error, beta and
  factor-neutral.
- **Risk:** a factor risk model.
- **Diagnostics on every result:** convergence, the primal and KKT residuals,
  the iteration count, and an FNV-1a hash of its inputs and parameters.
- **Its own Python bindings**, `_portopt`, inside a pure-Python package
  `portopt`.
  - That package is packaged by setuptools around a `.so` that CMake has
    already built, so `pip install` cannot build it from source.
  - It imports **numpy**.
- **No tags.** The only way to pin a version is a commit.
- **Its version is inconsistent:** the library and the bindings report
  `1.0.0`, while `python/pyproject.toml` says `1.1.0`.
- **No `-march=native`, no fast-math, no threading.** Its one random
  generator (resampled MVO) is seeded by a parameter.
- **A `timeout_ms` option** stops the solver after that many milliseconds.

It built here on Linux with only the bindings enabled. Configuring and
fetching took 35 s, compiling took 53 s with 3 warnings, and
`import portopt` then worked with numpy installed.

### What `portable` has

- `cpp/` builds `portable_native`, a probe that reports the compiler and a
  checksum. Nothing calls it.
- `pyproject.toml` builds it by default (`PORTABLE_BUILD_NATIVE = "ON"`), so
  every install needs CMake and a compiler for a module nothing uses (#65).
- **ADR 0008 and `CLAUDE.md`:** "Every C++ path keeps a pure-Python reference
  implementation and a differential test comparing them. No exceptions." And:
  "No native-only functionality, ever."
- **The no-float rule** forbids a float anywhere in `domain/`, `services/`,
  `persistence/`, `schema/`, `formatters/` and `providers/`. In those
  packages not even a marker can allow one.
- **`po`** is a stub that says so (invariant 10).

### The traps

- **#13 says to wrap `portopt`, not reimplement it.** ADR 0008's rule, read
  literally, requires a pure-Python reference for every C++ path. For an
  optimizer library that would mean reimplementing it. The two cannot both
  hold, so one has to give, in writing.
- **A timeout makes the answer depend on the clock.** A solve stopped at 500 ms
  on a loaded machine returns a different, unconverged answer. That breaks
  invariant 6, and it is a plausible wrong allocation, not an error.
- **A self-reported version that is wrong** cannot identify what solved a
  problem.
- **Weights are floats.** Invariant 1 covers money, quantities, prices and
  rates. A weight is dimensionless, but it becomes a share count. The
  conversion is where a float would leak into a money path.

## Decision

### 1. How `portopt` arrives (question 1)

**By `FetchContent`, pinned to a full commit SHA**, from `cpp/CMakeLists.txt`,
when `PORTABLE_BUILD_PO` is on.
- Only `portopt_lib` and `_portopt` are built. `po`'s CLI, tests and examples
  stay off.
- The `.so` and `po`'s `python/portopt/` package are installed into
  `portable`'s wheel as `portopt`.
- The SHA lives in one place, the CMake file. A change to it is a change to
  what ships, with a release.

Pinning by commit and not by tag means a moved tag cannot change what
builds. Using `FetchContent` and not a submodule means no clone step and
nothing in the tree. The SHA is reviewable in the diff that changes it.

### 2. How it is checked (question 2)

ADR 0008's rule is about `portable` moving its **own** Python to C++ for
speed. Under that rule the Python is normative, and a differential test
proves the C++ matches it. `portopt` is different: an **external engine**
with no Python original, adopted for what it does. For it, the rule becomes:

- **Independent references on the problems that have them.** Pure Python,
  `Decimal`, no numpy, in `tests/`:
  - the unconstrained minimum-variance portfolio, `w = Σ⁻¹1 / 1'Σ⁻¹1`;
  - the tangency portfolio;
  - the mean-variance optimum with only the budget constraint.

  Each is solved by hand-written linear algebra on small problems, and
  `portopt`'s answer must match within a stated tolerance.
- **Every solve checked, not only in tests.** An unconverged result is
  refused (invariant 9), as is one whose KKT residual exceeds a stated
  bound. So is one that breaks a constraint it was given: a weight outside
  its box, or a budget that does not sum to one.
- **Pinned solves**: a few problems with their weights recorded, run against
  every new SHA, so a `po` change that moves an answer shows in the diff.

"No native-only functionality" is relaxed for this engine only, by name. The
`po` CLI is native-only by nature: without `portopt` it refuses, and says how
to build it.

### 3. What the default install builds (question 3, #65)

- **`pip install .` builds no C++.** `PORTABLE_BUILD_NATIVE` and
  `PORTABLE_BUILD_PO` both default to off, so an install needs no compiler
  and no network. That is #65's acceptance: `pip install .` succeeds on a
  machine without a compiler.
- **`make install`, the owner's path, turns on `PORTABLE_BUILD_PO`.** The
  probe stays off.
- **CI:**
  - the `cpp` job builds both and runs the Catch2 suite;
  - a `po` job builds `portopt` and runs the reference and pinned-solve tests;
  - every other job builds neither.
- **`pt info` reports whether `portopt` is available**, with the commit it
  was built from, as it reports the native probe today.

### 4. numpy (question 4)

`portopt` imports numpy. So numpy becomes **an optional dependency, the
`portable[po]` extra**, which `make install` installs. Only the boundary
module (§5) imports numpy or `portopt`, and a layering test holds every
other module to that.

### 5. The float boundary (question 5)

- **One package, `portable_core/optimizer/`, is the only place a float
  meets the optimizer.** It is outside the money-critical list.
  - Every `float(...)` there carries a `no-float: allow` marker with its
    reason, as the rule requires.
  - The inputs are statistics, not money: expected returns and covariances.
  - Each is converted from `Decimal` through its string, so the conversion
    is exact to double precision and stated.
- **Weights come back as `Decimal`, quantized to 1e-10**, a new rounding
  boundary added to ADR 0005's list.
  - A weight is never used as a float after that.
  - Share counts, trade amounts and taxes are computed in `services/` from
    the `Decimal` weight, as everything else is.
- **The adapter records what produced the result:**
  - the `portopt` commit;
  - its input and parameter hashes;
  - the method, constraints, seed and diagnostics.

  An optimization is not interpretable without them (#14, #17).

### 6. Determinism (question 6)

- **`timeout_ms` is never set.** A solve that does not converge is refused,
  not stopped early. Cancellation is not exposed.
- **The seed for resampled MVO is a stated parameter** with a fixed default,
  recorded on the result.
- **The commit SHA identifies the build**, not `portopt`'s self-reported
  version. Its inconsistent version (1.0.0 against 1.1.0) is reported
  upstream, in `rtrimble13/po`.

## Test obligations

- `pip install .` in a CI job whose image has no C++ compiler, and the
  suite's non-`po` tests pass there.
- `make install` builds `portopt`, and `import portopt` reports the pinned
  commit.
- `test_min_variance_matches_the_closed_form`, the tangency portfolio and
  the budget-only mean-variance case, each against the pure-Python
  references, within a stated tolerance.
- `test_an_unconverged_solve_is_refused`, and a solve with a KKT residual
  over the bound is refused.
- `test_only_the_optimizer_boundary_imports_numpy_or_portopt`.
- `test_weights_cross_back_as_decimal_quantized`.
- `test_no_solve_sets_a_timeout`.
- The pinned solves, as golden files.
- `po` without `portopt` exits with a refusal that names how to build it.

## Open questions for the owner

1. **Vendoring:** `FetchContent` pinned to a commit (recommended), a git
   submodule, or a separate install of `po` that `portable` detects at run
   time. A separate install moves keeping the versions in step onto you.
   *Recommended: FetchContent at a commit.*
2. **ADR 0008's rule for an external engine:** closed-form references, a
   check on every solve, and pinned solves (§2). The alternative is a
   pure-Python reimplementation of whatever `portable` calls, which #13
   rules out. *Recommended: §2, and `CLAUDE.md`'s "No exceptions" amended to
   name this one.*
3. **What builds by default:** nothing for `pip install .`, `portopt` for
   `make install` (§3). *Recommended: as stated.* Also: keep the
   `portable_native` probe at all? It has no caller, and ADR 0008's contract
   stands without it. *Recommended: keep it until a profile justifies a real
   hot path (#32). It is what proves the toolchain.*
4. **numpy as the `portable[po]` extra**, imported only by the boundary.
   *Recommended: yes.*
5. **The rounding boundary for weights: 1e-10.** A weight that fine is below
   one share of any position worth less than $10 billion, and far finer
   than the optimizer's own tolerance. *Recommended: 1e-10.*
6. **Fixing `portopt`'s version upstream** (1.0.0 against 1.1.0) and adding
   tags there. This session cannot push to `rtrimble13/po`.
   *Recommended: open an issue there. Until it is fixed, `portable`
   identifies `portopt` by commit only.*

## Consequences

- `cpp/` gains a second, optional component. The wheel carries `portopt`
  when it is built.
- ADR 0008 and `CLAUDE.md` change for this engine, by name. The rule for
  `portable`'s own C++ stands unchanged.
- A minor release: the default install changes, and `po` stops being a stub
  once #14 gives it a command.
- #13 and #65 close together. #14–#18 build on `portable_core/optimizer/`.

## Alternatives considered

- **Reimplement the optimizer in Python.** #13 rules it out, and it would be
  a second optimizer to verify rather than a reference for one.
- **Call `po`'s CLI as a subprocess**, as `duk` is called. It avoids a build,
  but it serialises every problem to JSON or TOML. It also leaves the version
  to whatever `po` is on the PATH, and the pinned commit and hashes are lost.
  The CLI exists for people, and the bindings for programs.
- **Keep building the extension by default** (#65's status quo). Every
  install would then pay for a C++ toolchain and two minutes of compiling to
  get a module most commands never import.
