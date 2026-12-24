"""The only place where the tests start another program.

A test can start only the programs of this list, by their full path and without a shell. They get
none of the variables of the caller, which can have credentials or the address of an SSH agent.
Nothing here stops a program that connects to another computer.
"""

from __future__ import annotations

import atexit
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

PIPE = subprocess.PIPE
PACKAGE = Path(__file__).resolve().parents[1]
OPENSSL = ("/opt/homebrew/bin/openssl", "/usr/local/bin/openssl", "/usr/bin/openssl")
PROGRAMS = {
    "lobster": Path(os.environ.get("LOBSTER_BIN", "LOBSTER_BIN-is-not-set")).resolve(),
    "openssl": next((Path(path) for path in OPENSSL if Path(path).exists()), Path(OPENSSL[-1])),
    "python": Path(sys.executable),
}
# It is empty, and goes away at the end of the tests.
_HOME = tempfile.TemporaryDirectory(prefix="lobster-sdk-home-")
atexit.register(_HOME.cleanup)
_started: list[subprocess.Popen[str]] = []


@atexit.register
def _stop_all() -> None:
    """After Ctrl+C, the end of a test does not stop its programs. The folders go away after it."""
    for process in _started:
        if process.poll() is None:
            process.kill()
            process.wait()


def _interrupt(*_: object) -> None:
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, _interrupt)


def start(
    name: str, *arguments: object, variables: dict[str, str] | None = None, **options: Any
) -> subprocess.Popen[str]:
    """Starts a program of the list. ``variables`` are all that it gets, with an empty home."""
    if not PROGRAMS[name].is_file():
        raise FileNotFoundError(f"no program {name}: LOBSTER_BIN must name the server")
    process = subprocess.Popen(
        [str(PROGRAMS[name]), *map(str, arguments)],
        env={"HOME": _HOME.name, "LC_ALL": "C", **(variables or {})},
        text=True,
        **options,
    )
    _started.append(process)
    return process


def run(name: str, *arguments: object, text: str = "", limit: float = 60, **options: Any) -> str:
    """Waits for the program, and returns what it wrote. An error of the program is an error.

    After ``limit`` seconds, it stops the program and all that the program started.
    """
    pipe = subprocess.PIPE
    options |= {"stdin": pipe, "stdout": pipe, "stderr": pipe, "start_new_session": True}
    with start(name, *arguments, **options) as process:
        try:
            output, errors = process.communicate(text, timeout=limit)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            raise
    if process.returncode:
        raise RuntimeError(f"{name} {arguments[:1]} ended with {process.returncode}: {errors}")
    return output.strip()
