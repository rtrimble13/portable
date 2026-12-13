"""The fork server runs a CLI as a fresh `python -m` would: same exit code, same bytes.

`tests/forkserver.py` carries almost every CLI call the integration tests make.
If a call through it ever differed from a real subprocess, every test built
on it would be checking the wrong thing, so these hold the two to each other
on the shapes that matter: help (which names the program), a usage error, a
refusal on stderr, a JSON envelope, and each CLI's own entry point.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from portable_core.lint._common import repo_root
from tests import forkserver

ROOT = repo_root()
SAMPLE = ROOT / "examples" / "sample.port"

CALLS: list[tuple[str, list[str]]] = [
    ("portable_pt", ["--help"]),
    ("portable_pt", ["--format", "json", "no-such-command"]),
    ("portable_pt", ["--format", "json", "--port", "missing.port", "info"]),
    ("portable_pt", ["--format", "json", "--port", "s.port", "info"]),
    (
        "portable_pt",
        ["--format", "table", "--port", "s.port", "holdings", "--as-of", "2025-12-31"],
    ),
    ("portable_pert", ["--format", "json", "--port", "s.port", "--as-of", "2025-12-31", "twr"]),
    ("portable_pert", ["twr", "--help"]),
    ("portable_po", ["--help"]),
    ("portable_bmk", ["--help"]),
    ("portable_core.cli.portable_cmd", ["--format", "json", "config", "show"]),
]


def _stamps_removed(text: str) -> str:
    return re.sub(r'"generated_at": "[^"]*"', "", text)


@pytest.mark.parametrize(("module", "args"), CALLS, ids=lambda c: str(c))
def test_a_forked_call_is_what_a_subprocess_gives(
    module: str, args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copyfile(SAMPLE, tmp_path / "s.port")
    env = dict(os.environ) | {
        "PYTHONPATH": str(ROOT / "src"),
        "NO_COLOR": "1",
        "HOME": str(tmp_path),
    }
    env.pop("PORTABLE_PORT", None)

    forked = forkserver.run_cli(module, args, env=env, cwd=tmp_path)
    monkeypatch.setenv("PORTABLE_TEST_FORK", "0")
    real = forkserver.run_cli(module, args, env=env, cwd=tmp_path)

    assert forked.returncode == real.returncode
    assert _stamps_removed(forked.stdout) == _stamps_removed(real.stdout)
    assert forked.stderr == real.stderr


def test_a_call_that_changes_how_python_starts_is_a_real_subprocess(tmp_path: Path) -> None:
    """``PYTHONIOENCODING`` is read when Python starts: a fork would inherit the server's."""
    env = dict(os.environ) | {"PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "latin-1"}
    forkserver.run_cli("portable_pt", ["--help"], env=env, cwd=tmp_path)
    server = forkserver._SERVER
    assert server is None or not server.serves(env)
