# CI: fast feedback, complete checks

The normal entry point is [CI](../.github/workflows/ci.yml). It runs for every PR and every push to `main`.
The release workflows reuse it **on the release commit**, not on an unrelated green revision of `main`.

```text
change scope ──┐
quick checks ──┴─► core + runtime/install ──► CI result
```

## What runs

| Check | Coverage |
| --- | --- |
| Quick checks | Python/workflow syntax, CI contracts, documentation assets, wheel and sdist builds; runs once |
| Core | All tests: Linux/macOS × Python 3.10/3.14, 3 shards each |
| Runtime / install | Python 3.9 imports, Linux CLI install |
| CI result | Always runs; verifies that every applicable job succeeded and writes a readable summary |

CI does not retry failed tests automatically and does not turn errors into warnings. JUnit results and the 20 slowest
test phases are recorded; a test stalled for two minutes dumps thread stacks. Artifact names include the platform and
shard so that results cannot overwrite one another.

A small allowlist of root documentation and files under `docs/` takes the quick path. A source change mixed with
docs, an unknown file type, a missing diff base, or any release caller takes the full path. Renaming a source file
into documentation is still a source change. We do **not** skip the workflow with `paths-ignore`: every PR gets a
final check, including docs-only PRs.

Superseded PR runs and ordinary `main` runs are cancelled. Release callers have separate concurrency groups and are
not cancelled by ordinary CI runs.

## Required-check migration

Configure branch protection/rulesets to require **`CI result`**, rather than individual matrix job names. Do this
when adopting the workflow: the former `test (...)` and `ui` job names no longer exist, and platform jobs are
intentionally skipped for documentation-only PRs. Workflow files cannot change the repository's ruleset for you.

The result gate only accepts skipped platform jobs after a successful documentation-only classification. A failure,
cancellation, missing scope output or missing job result cannot pass the gate. Releases never use the docs exception.

## Reproduce locally

```sh
uv sync --locked --extra dev
uv run pyflakes src tests .github/scripts
uv run pytest -q --durations=20
uv run pytest -q --shard=2/3 --durations=20
uv run pytest -q tests/test_ci.py tests/test_release_workflows.py
```

Sharding hashes the full pytest node ID with SHA-256, not Python's randomized `hash()`. Collection tests verify that
shards cover every test exactly once without overlap. Run the same shard number/count to reproduce a CI failure; no
parallel-test plugin is needed.

## Reading a red check

Start with the **CI result** job summary, then open the failed job's test output and artifacts. Do not infer the cause
from a red badge alone:

- A test assertion needs investigation; a passing rerun is evidence of instability, not proof of a fix.
- A green shared CI followed by a red publishing job is a **release** failure. PyPI `invalid-publisher` requires the
  maintainer to configure the matching trusted publisher/environment in PyPI. It is not fixed by rerunning the test
  suite.

Compare actual job and queue timings after rollout before promising a wall-clock target. The workflow reduces
repeated work and splits the tests; runner availability and the slowest shard still determine elapsed time.
