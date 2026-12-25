# Freed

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
freed login
```

The key is read unseen and saved in `~/.freed/auth.json` with owner-only permissions.

## Run a task

```bash
cd your/project
freed -p "fix the failing test"
freed -p "fix the failing test" --json  # one JSON event per line
freed -c -p "now run the tests"         # continue the last session here
```

Freed's activity goes to stderr and the final answer to stdout. Read one task from stdin with
`git diff | freed -p -`; see [usage](docs/usage.md) for every command and
[configuration](docs/config.md) for settings.

## Update

```bash
freed update
```

The source lives at [eminogrande/freed](https://github.com/eminogrande/freed).
