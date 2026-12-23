"""Human-side lifecycle hooks, configured only in ~/.freehand/config.json (never from a repository).

Hooks let the person wire notifications, audit logs or policy checks without changing the model's tools or prompt:

    {"hooks": {
        "pre_bash":  [{"command": "~/.freehand/hooks/check.sh", "timeout_s": 10}],
        "post_bash": ["~/.freehand/hooks/log.sh"],
        "post_turn": ["~/.freehand/hooks/notify.sh"]
    }}

Each hook receives a JSON event object on stdin. A non-zero exit from `pre_bash` blocks the command and returns its
stderr (or stdout) to the model as the refusal reason; other hooks are observational and never fail a turn.
Freehand waits for the hook command itself; processes it starts in the background keep running after it exits.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from freehand import session

EVENTS = ("on_session_start", "pre_bash", "post_bash", "post_turn")
DEFAULT_TIMEOUT_S = 15.0
MAX_TIMEOUT_S = 120.0


def _clamp_timeout(raw: Any, default: float = DEFAULT_TIMEOUT_S, *, minimum: float = 1.0) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(value, MAX_TIMEOUT_S))


def configured(event: str) -> list[dict[str, Any]]:
    """Hook specs for *event* from user config.json: [{"command": str, "timeout_s": float}, ...]."""
    raw = session.load_settings().get("hooks")
    if not isinstance(raw, dict):
        return []
    entries = raw.get(event)
    if isinstance(entries, (str, dict)):
        entries = [entries]
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for item in entries:
        if isinstance(item, str) and item.strip():
            out.append({"command": item.strip(), "timeout_s": DEFAULT_TIMEOUT_S})
        elif isinstance(item, dict) and isinstance(item.get("command"), str) and item["command"].strip():
            t = _clamp_timeout(item.get("timeout_s", DEFAULT_TIMEOUT_S), DEFAULT_TIMEOUT_S)
            out.append({"command": item["command"].strip(), "timeout_s": t})
    return out


def _read_stream(stream: Any, *, strip: bool = True) -> str:
    """Read up to 64 KiB from a temporary file stream."""
    try:
        stream.seek(0)
        text = stream.read(64 * 1024).decode("utf-8", "replace")
        return text.strip() if strip else text
    except OSError:
        return ""


def _hook_reason(stderr: Any, stdout: Any) -> str:
    """The refusal reason from a non-zero hook: stderr if it has anything, else stdout (at most 64 KiB each)."""
    for stream in (stderr, stdout):
        text = _read_stream(stream, strip=True)
        if text:
            return text[:1000]
    return ""


def _run_shell_json(command: str, payload: dict[str, Any], timeout_s: float,
                    cwd: Path | None = None) -> tuple[int, str, str]:
    """Run *command* with *payload* JSON on stdin via temporary files so background children never stall EOF."""
    body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    # Files, not pipes: run() waits for EOF on captured pipes, which a background process the hook started
    # keeps open long after the hook itself exited, so the hook would be waited on until its timeout.
    with tempfile.TemporaryFile() as stdin, \
            tempfile.TemporaryFile() as stdout, \
            tempfile.TemporaryFile() as stderr:
        stdin.write(body)
        stdin.seek(0)
        done = subprocess.run(
            command, shell=True, stdin=stdin, stdout=stdout, stderr=stderr,
            timeout=timeout_s, cwd=str(cwd) if cwd and cwd.is_dir() else None,
        )
        return done.returncode, _read_stream(stdout, strip=False), _read_stream(stderr, strip=True)


def run_event(event: str, payload: dict[str, Any], cwd: Path | None = None, *, blocking: bool = False) -> str | None:
    """Run all configured hooks for *event*. When *blocking* is True, the first non-zero exit returns its reason."""
    specs = configured(event)
    if not specs:
        return None
    full_payload = {"event": event, **payload}
    for spec in specs:
        try:
            returncode, out, err = _run_shell_json(spec["command"], full_payload, spec["timeout_s"], cwd=cwd)
            reason = (err or out.strip())[:1000] if blocking and returncode != 0 else ""
        except subprocess.TimeoutExpired:
            if blocking:
                return f"hook timed out after {spec['timeout_s']:g}s"
            continue
        except OSError as exc:
            if blocking:
                return f"hook could not run ({exc})"
            continue
        if blocking and returncode != 0:
            return reason or f"hook exited with status {returncode}"
    return None


def attach(agent: Any, session_dir: Path, cwd: Path) -> None:
    """Wire user hooks onto *agent* without making runtime/ depend on hooks.py."""
    sid = session_dir.name

    def pre_bash(command: str) -> str | None:
        return run_event("pre_bash", {"session": sid, "cwd": str(cwd), "command": command}, cwd=cwd, blocking=True)

    def post_bash(command: str, exit_code: int, duration_s: float) -> None:
        run_event("post_bash", {"session": sid, "cwd": str(cwd), "command": command, "exit_code": exit_code,
                                "duration_s": round(duration_s, 3)}, cwd=cwd, blocking=False)

    agent.pre_bash_hook = pre_bash
    agent.post_bash_hook = post_bash
    run_event("on_session_start", {"session": sid, "cwd": str(cwd)}, cwd=cwd, blocking=False)
