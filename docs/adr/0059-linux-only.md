# ADR 0059 — `portable` runs on Linux only

- **Status:** Accepted (owner, 2026-12-02)
- **Date:** 2026-12-02
- **Supersedes:** [ADR 0042](0042-ci-runs-linux-only.md), which made CI Linux-only "for now" while the owner still ran `make check` on Windows
- **Amends:** [ADR 0008](0008-cpp-integration-and-fallback.md): its Windows CI matrix and the MSVC `/Zc:__cplusplus` requirement no longer apply
- **Governs:** `CLAUDE.md` "Running things", the bootstrap scripts, the `Makefile`, `cpp/`, `.github/workflows/ci.yml`

## Context

Until now the owner worked on Windows, and CI ran Linux only (ADR 0042). So
`CLAUDE.md` asked every change to avoid POSIX-only assumptions, and the owner's
`make check` was the only Windows run. That support has a cost in every
session:
- a PowerShell bootstrap that must stay in step with the bash one;
- a Windows branch in the `Makefile`;
- MSVC flags in CMake;
- a CI-workflow test that guards against PowerShell's exit codes;
- a `.cmd` shim and `USERPROFILE` entries in the test harness;
- a rule every change has to be checked against.

The owner has said the project only needs to run on Linux.

## Decision

**`portable` runs on Linux.** Nothing is written, tested or documented for
Windows or macOS. What existed only for Windows is removed:

- `scripts/bootstrap.ps1`, and every instruction that pointed to it.
- The `Makefile`'s `Windows_NT` branch.
- The MSVC blocks in `cpp/portable_native/CMakeLists.txt`, the MSVC branch of
  the probe, and the test that required them.
- `tests/unit/test_ci_workflow.py`. It held a Windows CI step to one command,
  because PowerShell reports only the last command's exit code. There is no
  Windows step to hold.
- In the test harness: the Windows `.cmd` shim, `USERPROFILE` and the
  `SYSTEMROOT` note. On Linux, `HOME` is what `Path.home()` reads.
- `.ps1` from the GIPS-language lint's file list.
- The Windows paragraphs in the README, `CONTRIBUTING.md`, the walkthrough,
  `docs/releasing.md` and `docs/output-formats.md`.
- `CLAUDE.md`'s paragraph on the owner's Windows machine, and its
  bootstrap note.

**What stays, because Linux needs it too:**

- **UTF-8 output whatever the locale** (`cli/streams.py`). Invariant 6 forbids
  locale dependence. A Linux shell under `LANG=en_US.ISO-8859-1`, or a C locale
  without Python's UTF-8 coercion, gives the same failure Windows' cp1252 did:
  an em dash or `→` that cannot be encoded. The tests that held it to a cp1252
  stdout now hold it to a Latin-1 one, an encoding a Linux locale can have.
- **`docgen` and `duk` output decoded as UTF-8**, for the same reason.
- **A missing home directory means no user config, not a crash.** A container
  or a service account can have no home.
- **Long `duk th` runs read in batches.** Linux's limit on a command line is
  far higher than Windows', but it is finite. The batch size stays, and its
  comment is rewritten.
- **Closing a connection before raising** keeps no handle open, and that is
  hygiene on any platform.
- **LF line endings**, enforced by the pre-commit hook and written explicitly
  by the generators, so the committed bytes are the bytes a build gives.
- **CSV's CRLF row terminator.** That is RFC 4180, not a platform default.

## Consequences

- The one-command-per-step rule for CI is gone with its test. A future
  Windows runner would need it back, and that would take a new ADR.
- A change no longer has to be checked for POSIX-only assumptions. Paths,
  shell invocations and line endings may assume Linux.
- No reported number changes. This is a tooling and documentation release,
  a patch.

## Alternatives considered

- **Keep the Windows code as dormant support.** It is code that nothing runs
  and nothing tests, and it rots silently: the definition of code that
  pretends to work (invariant 10's spirit).
- **Remove the UTF-8 stream handling as Windows-only.** It is not. It is the
  locale independence that invariant 6 requires, and a Latin-1 locale breaks
  without it.
