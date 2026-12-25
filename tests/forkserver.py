"""Run `python -m <cli>` for the tests without starting Python each time.

The integration tests run the real CLIs in processes of their own, because
argument parsing, exit codes and the bytes written only exist at that
boundary (``tests/integration/conftest.py``). Most of what such a process
costs is not the command: it is starting Python and importing the CLI, about
0.3 s for `pt` and 0.9 s for `po`, paid on each of some 2,600 calls.

A *fork server* pays it once per test process. It is a plain Python process,
started with the environment a CLI subprocess gets, that imports every CLI
and builds its command tree, then waits. For each call it forks: the child
takes the call's working directory, environment, argv and output files, runs
the CLI's ``__main__`` as ``python -m`` would (:func:`runpy.run_module`), and
exits with its code. The parent waits for it and reports the code.

So each call still runs in a process of its own, starting from the same
state -- the imported modules, nothing any earlier call did -- and is seen
from outside as a subprocess is: an exit code and the bytes on stdout and
stderr, decoded as ``subprocess.run(..., encoding="utf-8")`` decodes them.

Two things are fixed at the server's start rather than per call, and a call
that would change them runs as a real subprocess instead:

* what Python reads from the environment when it starts (``PYTHON*``, the
  locale's ``LANG`` and ``LC_*``) and what the numerical libraries read when
  imported (``OMP_*``, ``OPENBLAS_*``, ``MKL_*``) -- see :data:`AT_START`;
* the hash seed: every child of one server shares it, where separate
  processes would each draw one. Output must not depend on it at all
  (``CLAUDE.md`` invariant 6), so this hides nothing that was reliably
  caught before.

``PORTABLE_TEST_FORK=0`` turns the server off, and every call is a real
subprocess. Under coverage, ``patch = ["fork", "_exit"]`` (pyproject.toml)
measures each child, and the server's own data, the imports, is saved when
it exits at the end of the session.
"""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

#: Environment variables read when Python starts or a library is imported.
#: A call setting one differently from the server is run as a subprocess.
AT_START: tuple[str, ...] = ("PYTHON", "LANG", "LC_", "OMP_", "OPENBLAS_", "MKL_")

#: The modules a call may run.
CLIS: tuple[str, ...] = (
    "portable_pt",
    "portable_pert",
    "portable_po",
    "portable_bmk",
    "portable_risky",
    "portable_spend",
    "portable_core.cli.portable_cmd",
)

#: Imported, and their command trees built, before the first fork. A CLI that
#: is a single module, such as `portable`, is not: ``python -m`` runs that
#: module itself as ``__main__``, and one imported already would be a second
#: copy, which runpy warns of on stderr.
PRELOAD: tuple[str, ...] = tuple(f"{name}.argv" for name in CLIS if "." not in name)

_SERVER_SOURCE = r"""
import importlib, io, json, os, runpy, sys, traceback

control = int(sys.argv[1])
for name in PRELOAD:
    importlib.import_module(name).command()

requests = io.TextIOWrapper(io.FileIO(0, "r", closefd=False), encoding="utf-8")
for line in requests:
    request = json.loads(line)
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        code = 70
        try:
            os.close(control)
            null = os.open(os.devnull, os.O_RDONLY)
            os.dup2(null, 0)
            os.close(null)
            for fd, path in ((1, request["out"]), (2, request["err"])):
                opened = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.dup2(opened, fd)
                os.close(opened)
            sys.stdin = io.TextIOWrapper(io.FileIO(0, "r", closefd=False))
            os.chdir(request["cwd"])
            os.environ.clear()
            os.environ.update(request["env"])
            sys.argv = ["-m", *request["args"]]
            code = 0
            try:
                runpy.run_module(request["module"], run_name="__main__", alter_sys=True)
            except SystemExit as stopped:
                if stopped.code is None:
                    code = 0
                elif isinstance(stopped.code, int):
                    code = stopped.code
                else:
                    print(stopped.code, file=sys.stderr)
                    code = 1
            except BaseException:
                traceback.print_exc()
                code = 1
            import logging
            logging.shutdown()
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code & 0xFF)
    _, status = os.waitpid(pid, 0)
    os.write(control, f"{os.waitstatus_to_exitcode(status)}\n".encode())
"""


class ForkServer:
    """One server process, started on first use, for the life of a test process."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = dict(env)
        read, write = os.pipe()
        source = f"PRELOAD = {PRELOAD!r}\n{_SERVER_SOURCE}"
        self._process = subprocess.Popen(
            [sys.executable, "-c", source, str(write)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            env=self._env,
            pass_fds=(write,),
            cwd=tempfile.gettempdir(),
        )
        os.close(write)
        self._control = os.fdopen(read, "r", encoding="ascii")
        self._outputs = Path(tempfile.mkdtemp(prefix="forkserver-"))

    def serves(self, env: Mapping[str, str]) -> bool:
        """Whether a call with *env* would start as the server did."""
        names = set(env) | set(self._env)
        return all(
            env.get(name) == self._env.get(name) for name in names if name.startswith(AT_START)
        )

    def run(
        self, module: str, args: Sequence[str], *, env: Mapping[str, str], cwd: Path
    ) -> subprocess.CompletedProcess[str]:
        """``subprocess.run([python, "-m", module, *args], capture_output=True,
        encoding="utf-8", env=env, cwd=cwd)``, from the server."""
        out, err = self._outputs / "stdout", self._outputs / "stderr"
        request = {
            "module": module,
            "args": list(args),
            "env": dict(env),
            "cwd": str(cwd),
            "out": str(out),
            "err": str(err),
        }
        assert self._process.stdin is not None
        self._process.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
        self._process.stdin.flush()
        answer = self._control.readline()
        if not answer:
            raise RuntimeError(f"the fork server stopped (exit {self._process.poll()})")
        return subprocess.CompletedProcess(
            [sys.executable, "-m", module, *args],
            int(answer),
            _decoded(out.read_bytes()),
            _decoded(err.read_bytes()),
        )

    def close(self) -> None:
        """Let the server leave its loop and exit, so coverage saves its data."""
        if self._process.stdin is not None:
            self._process.stdin.close()
        self._process.wait(timeout=60)
        self._control.close()
        for leftover in self._outputs.iterdir():
            leftover.unlink()
        self._outputs.rmdir()


def _decoded(data: bytes) -> str:
    """As ``subprocess.run(..., encoding="utf-8")`` decodes: strict, newlines translated."""
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


_SERVER: ForkServer | None = None


def run_cli(
    module: str, args: Sequence[str], *, env: Mapping[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    """Run ``python -m module *args`` as the integration tests always have.

    From the fork server when it can start the call as a fresh interpreter
    would, and as a real subprocess otherwise, or when ``PORTABLE_TEST_FORK``
    is ``0``.
    """
    global _SERVER
    if os.environ.get("PORTABLE_TEST_FORK", "1") != "0" and module in CLIS:
        if _SERVER is None:
            _SERVER = ForkServer(_server_env(env))
            atexit.register(_SERVER.close)
        if _SERVER.serves(env):
            return _SERVER.run(module, args, env=env, cwd=cwd)
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        capture_output=True,
        encoding="utf-8",
        check=False,
        cwd=cwd,
        env=dict(env),
    )


def _server_env(env: Mapping[str, str]) -> dict[str, str]:
    """The first call's environment, less what each call sets for itself."""
    server = dict(env)
    for per_call in ("HOME", "PORTABLE_PORT", "PORTABLE_BMK"):
        server.pop(per_call, None)
    return server
