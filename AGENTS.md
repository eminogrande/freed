# Rules for coding agents in this repository

Freed itself loads this file into the first message of a session started here. Other agents that read `AGENTS.md`
do the same.

## Commands

```bash
uv sync --extra dev                                # set up
uv run pyflakes src tests .github/scripts          # lint; must print nothing
uv run pytest -q tests/test_runtime.py -k <name>   # targeted test (fast: run this while iterating)
# Broad local check (3 parallel shards, ~1.5-2 min); avoid single-threaded `pytest -q`:
uv run --no-sync python .github/scripts/ci.py parallel --shards 3 -- uv run --no-sync pytest -q
```

While iterating locally, run `pyflakes` and only the directly affected test file(s); leave the full cross-OS suite
to GitHub CI rather than running single-threaded `uv run pytest -q` after every edit.

When changing `src/freed/runtime/`, verify stdlib-only Python 3.9 imports:

```bash
uv run --no-project --python 3.9 python -I -c \
  "import sys; sys.path.insert(0, 'src/freed/runtime'); import agent, providers, auth, shellenv, calltrace"
```

## Layout

- `src/freed/runtime/`: the agent loop and providers. Standard library only, and it must import on Python 3.9,
  because it is copied into benchmark containers. Do not add a dependency or 3.10+ syntax here
  (`from __future__ import annotations` is what makes the type hints work).
- `src/freed/`: the command line and what a headless run prints (rich), Python 3.10+. There is no interactive
  interface: `freed` without a task says so and exits.
- `src/freed/mcp.py`: the MCP client behind `freed mcp`; `src/freed/tools.py` turns the servers it reaches into
  the model's tools, as the session's `tools` list names them.
- `src/freed/prompt.md`: the system prompt.
- `tests/`: offline tests. `fakes.py` and `fake_providers.py` script the model APIs; `repl_driver.py` holds
  `wait_until`.

## Rules

- Upstream is `microsoft/FreeHand`. Take its changes only by cherry-pick (`git cherry-pick <sha>`), one commit at a
  time: never merge `upstream/main` and never rebase onto it. We cut files and features on purpose; a merge would
  bring them back. When a cherry-pick conflicts on a file we deleted, keep the deletion (`git rm <file>`).
- What the model sees (`prompt.md`, the tool descriptions in `tool_specs`, the status line, harness notes, the
  first message's context block in `session.context_block`) is not changed as part of another task. Ask first.
- Do not add a feature that decides something for the model: no plan mode, todo tool, sub-agent tool, automatic
  compaction or approval prompt.
- A change in behaviour comes with a test. Never call a real model API from a test.
- The version lives in two places that must match: `__version__` in `src/freed/__init__.py` and `VERSION` in
  `src/freed/runtime/agent.py`.
- Do not edit `CHANGELOG.md` in ordinary pull requests; maintainers update it at release time to avoid merge conflicts.
- Lines are at most 120 characters. Comments say why, not what.
- Never write credentials, tokens or the contents of `~/.freed/auth.json` to a log, transcript or test fixture.
- Do not commit temporary debugging or reproduction artifacts (such as local `reproductions/` scripts or screenshots).
- After implementing a feature and verifying that its tests pass, commit your changes for that feature.
- Commit only your own changes; leave unrelated or pre-existing changes untouched unless explicitly asked to
  include them.
- Do not push or tag unless asked.
