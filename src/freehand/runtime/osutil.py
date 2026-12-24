"""How Freehand runs commands on POSIX: which bash runs them, how a command is stopped together with everything it
started, advisory file locks, and reading and replacing files another process may have open.

Standard library only, Python 3.9 (see agent.py). Every function here does what the code it replaced did on POSIX.
"""
from __future__ import annotations

import fcntl
import os
import shlex
import shutil
import signal
import socket
import subprocess
from pathlib import Path
from typing import Any


# ---- bash ---------------------------------------------------------------------------------------------------------- #
def find_bash() -> str | None:
    """The shell commands run in, or None when there is none."""
    return shutil.which("bash") or shutil.which("sh")


def bash_argv(shell: str, command: str, login: bool = True) -> list[str]:
    """The arguments that make *shell* run *command*: `bash -lc command`."""
    return [shell, "-lc" if login else "-c", command]


# ---- a command and everything it starts ---------------------------------------------------------------------------- #
def popen(argv: Any, **kwargs: Any) -> "subprocess.Popen[Any]":
    """subprocess.Popen for a command that kill_tree() must be able to end together with what it started: the command
    leads a new session, so its process group can be signalled."""
    kwargs.setdefault("start_new_session", True)
    return subprocess.Popen(argv, **kwargs)


def wait(proc: Any, timeout: float | None = None) -> int:
    """proc.wait(timeout)."""
    return proc.wait(timeout=timeout)


def kill_tree(proc: Any, sig: int | None = None) -> None:
    """End the command started with popen() and what it started. `sig` is the signal (SIGKILL when None). Nothing is
    raised when the command is already gone."""
    try:
        os.killpg(proc.pid, signal.SIGKILL if sig is None else sig)
    except (ProcessLookupError, PermissionError):
        pass


# ---- advisory locks ------------------------------------------------------------------------------------------------ #
def lock(f: Any, exclusive: bool = True, blocking: bool = True) -> None:
    """Lock an open file (a file object or a descriptor) as flock does: for the whole file, between processes and
    between separately opened handles, released by unlock() or when the file is closed. Raises BlockingIOError when
    `blocking` is false and someone else holds it."""
    fd = f if isinstance(f, int) else f.fileno()
    fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB))


def unlock(f: Any) -> None:
    fd = f if isinstance(f, int) else f.fileno()
    fcntl.flock(fd, fcntl.LOCK_UN)


def session_lock_path(session_dir: Path) -> Path:
    """The lock file of a session, inside the session where it has always been."""
    return session_dir / ".state" / "session.lock"


# ---- files --------------------------------------------------------------------------------------------------------- #
def is_link(path: Path) -> bool:
    return path.is_symlink()


def replace(src: Any, dst: Any) -> None:
    """os.replace."""
    os.replace(src, dst)


def read_bytes(path: Any) -> bytes:
    return Path(path).read_bytes()


def read_text(path: Any) -> str:
    return Path(path).read_text(encoding="utf-8")


def split_command(raw: str) -> list[str]:
    """A command line a person wrote ($EDITOR, an MCP server) as arguments."""
    return shlex.split(raw)


def popen_detached(argv: Any, **kwargs: Any) -> "subprocess.Popen[Any]":
    """Start a process that outlives this one and its terminal (the background server, an MCP daemon): a session of
    its own, so that closing the terminal or Ctrl-C there does not reach it."""
    kwargs.setdefault("start_new_session", True)
    return subprocess.Popen(argv, **kwargs)


def abort_socket(sock: Any) -> None:
    """Wake a thread that waits on sock in connect, a handshake or a read, without waiting for its timeout."""
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        try:
            sock.close()
        except OSError:
            pass
