# Freehand

A headless agent harness: one model, one shell, editable context and a cost meter.

> **No sandbox:** the model runs commands with your permissions and nothing asks first.
> Use a container or VM for code you do not trust; see [the security model](docs/security.md).

## Install

```bash
uv tool install git+https://github.com/eminogrande/freed
```

For a local checkout:

```bash
uv tool install --force /path/to/freed
```

## Router key

```bash
freehand login
```

The key is read unseen and saved in `~/.freehand/auth.json` with owner-only permissions.

## Run a task

```bash
cd your/project
freehand -p "fix the failing test"
freehand -p "fix the failing test" --json  # one JSON event per line
freehand -c -p "now run the tests"         # continue the last session here
```

Freehand's activity goes to stderr and the final answer to stdout. Read one task from stdin with
`git diff | freehand -p -`; see [usage](docs/usage.md) for every command and
[configuration](docs/config.md) for settings.

## Update

```bash
freehand update
```

The source lives at [eminogrande/freed](https://github.com/eminogrande/freed).
