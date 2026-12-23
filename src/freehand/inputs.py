"""`!command`: the person's own shell command, run in their shell environment."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from freehand.runtime import osutil
from freehand.runtime.agent import truncate_middle


def run_shell(command: str, cwd: Path, max_chars: int = 40000,
              started: Any = None, output: list[bytes] | None = None) -> tuple[int, str]:
    """Run the person's own `!command` in their shell environment. Returns (exit code, output, middle-truncated).
    *started* is given the process, so that it can be stopped (the page's Esc); it runs in a group of its own, so
    stopping it stops what it started too. *output* gets the output as it comes, for the screen to show it live."""
    bash = osutil.find_bash() or "bash"
    env = dict(os.environ)
    proc = osutil.popen(osutil.bash_argv(bash, command), cwd=cwd, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
    if started:
        started(proc)
    chunks = output if output is not None else []
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                break
            chunks.append(chunk)
        proc.wait()
    except BaseException:                         # Ctrl-C in the terminal: the command goes with it
        stop_shell(proc)
        raise
    return proc.returncode, truncate_middle(b"".join(chunks).decode("utf-8", "replace"), max_chars, None)


def stop_shell(proc: Any) -> None:
    import signal
    proc.stopped_by_person = True                 # a stopped command's exit code says nothing: see stopped()
    osutil.kill_tree(proc, signal.SIGTERM)
    try:
        proc.wait(2)
    except (OSError, subprocess.TimeoutExpired):
        osutil.kill_tree(proc)
    proc.wait()


def stopped(proc: Any) -> bool:
    """Whether the person's command ended because it was stopped: a signal, or stop_shell()."""
    return proc.returncode is not None and (proc.returncode < 0 or getattr(proc, "stopped_by_person", False))
