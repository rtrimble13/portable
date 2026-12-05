"""`docs/schema.md` is what the generator writes, whatever the locale.

Under a locale whose encoding is not UTF-8, Python encodes a redirected stdout
in that encoding, so ``docgen > docs/schema.md`` raised ``UnicodeEncodeError``
at the first ``—`` and left the reference truncated.
``PYTHONIOENCODING=latin-1`` gives a run that stdout.

Each run compares the generator's bytes with the committed file, so these
tests also hold the reference to the DDL comments: a comment edited without
``make docs`` fails here. The generator's output must have no CR.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from portable_core.lint._common import repo_root

pytestmark = pytest.mark.integration

ROOT = repo_root()
COMMITTED = ROOT / "docs" / "schema.md"
REMEDY = "Run `make docs` and commit docs/schema.md."

#: A stdout under a Latin-1 locale.
LATIN1 = {"PYTHONIOENCODING": "latin-1"}


def _python(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    """Run a fresh interpreter, as `make docs` does, and keep stdout as bytes."""
    return subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        capture_output=True,
        env={**os.environ, **env},
        check=False,
    )


def _docgen(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    completed = _python("-m", "portable_core.schema.docgen", *args, env=env)
    assert completed.returncode == 0, completed.stderr.decode("utf-8", errors="replace")
    return completed


def _expected() -> bytes:
    return COMMITTED.read_bytes()


def _explain(actual: bytes, expected: bytes) -> str:
    """Say whether *actual* is in the wrong encoding or the reference is stale."""
    if b"\r" in actual:
        return "the generator wrote CR line endings"
    try:
        text = actual.decode("utf-8")
    except UnicodeDecodeError as exc:
        return f"the generator's output is not UTF-8: {exc}"
    got, want = text.splitlines(), expected.decode("utf-8").splitlines()
    for number, (a, b) in enumerate(zip(got, want, strict=False), start=1):
        if a != b:
            return f"docs/schema.md is stale at line {number}: {b!r} != {a!r}. {REMEDY}"
    return f"docs/schema.md is stale: {len(want)} lines, generated {len(got)}. {REMEDY}"


def test_the_harness_reproduces_a_latin1_redirect() -> None:
    """Otherwise the tests below would pass whatever the generator did."""
    completed = _python("-c", "import sys; print(sys.stdout.encoding)", env=LATIN1)
    assert completed.stdout.strip() == b"iso8859-1"


def test_reference_written_to_stdout_is_utf8_whatever_the_locale() -> None:
    """``docgen > docs/schema.md`` gives the committed bytes under Latin-1."""
    actual = _docgen(env=LATIN1).stdout
    expected = _expected()
    assert actual == expected, _explain(actual, expected)


def test_reference_written_with_out_is_utf8_with_lf_whatever_the_locale(
    tmp_path: Path,
) -> None:
    """`make docs` writes the committed bytes, and nothing to stdout."""
    out = tmp_path / "schema.md"
    completed = _docgen("--out", str(out), env=LATIN1)
    assert completed.stdout == b""
    actual = out.read_bytes()
    expected = _expected()
    assert actual == expected, _explain(actual, expected)


def test_the_bmk_reference_is_what_the_generator_writes(tmp_path: Path) -> None:
    """ADR 0050: the .bmk schema is documented from its DDL, as the .port's is."""
    out = tmp_path / "bmk-schema.md"
    _docgen("--bmk", "--out", str(out), env=LATIN1)
    committed = (ROOT / "docs" / "bmk-schema.md").read_bytes()
    assert out.read_bytes() == committed, "Run `make docs` and commit docs/bmk-schema.md."
