# Usage

## Commands

```bash
freehand login            # save an API key from the router; it is asked for, never an argument
freehand status           # which credentials are there
cd your/project
freehand -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
freehand -p "..." --json  # headless with one JSON event per line on stdout
freehand -c -p "and now the tests"   # headless: the next message of the last session here (--resume ID for another)
git diff | freehand -p -  # headless: the task is read from standard input
freehand check            # a tiny live agent run that confirms the key works end to end
freehand -p "fix the test" --api-base https://gateway.example/v1 --api-key-env GW_KEY --model <id>
freehand models           # the models you can use (--sync to refresh the catalog)
freehand skills           # the skills a session here is told about
freehand mcp              # MCP servers: list, add (--persistent for long-lived stdio), remove (see below)
freehand sessions         # list (--all), `sessions export <id>` (Markdown, --html for a page), `sessions rm <id>`
freehand stats            # token use over the last 7 days in Freehand sessions
freehand doctor           # offline environment and security self-check (no API calls)
freehand gc               # reclaim disk space under ~/.freehand (--days 30, --dry-run)
freehand update           # upgrade with whichever tool installed Freehand
```

freedr dispatches freed workers.

Freehand signs in to no account: it uses an API key, `NURI_API_KEY` in the environment, or the one saved with
`freehand login`. With nothing to sign in with, a run says what is missing and exits with status 2; nothing is
sent. A key typed at `freehand login` is read unseen and kept in `~/.freehand/auth.json` only. There is no

interactive interface: `freehand` without a task says so and exits with status 2.

## Endpoints

One protocol is built in: OpenAI-compatible Chat Completions (`openai-chat`). By default it talks to the router at
`https://auto.paymentrequired.com/v1` and picks the model itself (`"model": "auto"`).

`--api-base <url>` points a run at any compatible service, and `--api-key-env <VAR>` names the variable its key is
read from (`freehand login --key-env <VAR>` saves one). `--model` and `--effort` choose the model and the reasoning
effort of a run. For a service you use often, `gateway` in `~/.freehand/config.json` keeps the endpoint and key
variable, so a run needs no flags. Every setting is in [config.md](config.md).

## In a session (headless output)

A run prints its activity to stderr as it goes: a spinner while the model thinks, each command the model runs as one
line with how it ended, a line whenever the model edits its own context, the reply as it is written and a last status
line. The model's final reply goes to stdout when the run ended well. See [Headless runs](#headless-runs).

## What the model is given

The first message of a session carries the environment (cwd, OS, shell, date, git root), your own
`~/.freehand/AGENTS.md` if you keep one, every `AGENTS.md` from the repository root down to the current directory
(`CLAUDE.md` where a directory has no `AGENTS.md`), and one line per skill. The system prompt is
[`src/freehand/prompt.md`](../src/freehand/prompt.md): seven lines.

## Skills

A skill is a directory with a `SKILL.md` that opens with its name and description (the
[Agent Skills](https://agentskills.io) format):

```markdown
---
name: release
description: Cut a release: bump the version, tag, build, publish.
---
1. ...
```

Freehand looks in `~/.freehand/skills/`, and in a folder you trust also in `.agents/skills/` and
`.freehand/skills/` of the repository and of the current directory. The model is told each skill's name,
description and path, and reads the file itself when a task matches; nothing of a skill is in the context until
then. `freehand skills` lists what a session is told about. Without skills the first message is what
it was. `/NAME` (a skill's name) asks the model to use that skill.

### Your own commands

A Markdown file in `~/.freehand/commands/` (and, in a folder you trust, in `.freehand/commands/` of the repository)
is a command named after it, in a headless task: `/fix-issue 42` sends the text of `fix-issue.md`,
with `42` put in at `$ARGUMENTS` (or after the text). A `description:` between `---` lines at the top describes it.
It sends a message as you would type it.

## MCP servers

Freehand gives the model one tool, bash, and MCP does not change that: a server is reached with a command.

```bash
freehand mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/notes   # a server started as a process
freehand mcp add docs --url https://example.com/mcp --header 'Authorization=Bearer ${DOCS_TOKEN}'   # one over HTTP
freehand mcp                      # list them; `freehand mcp remove NAME` removes one
freehand mcp tools files          # a server's tools, one line each
freehand mcp tools files read_file   # one tool with its description and input schema
freehand mcp call files read_file '{"path": "todo.md"}'
```

Servers are kept under `mcp_servers` in `~/.freehand/config.json`. `${NAME}` in `--env` and `--header` values is
read from the environment at each call, so a token does not have to be in the file.

A session whose first message is sent while servers are set up is told their names and the `tools` and `call`
commands, nothing more. The model lists a server's tools when it wants them, so no tool description is in the
context before that, and a session without servers starts as it always did.

A server is started (or connected to) for each call, with your permissions, like any other command. Tools are all
this client asks a server for; a server's own requests (sampling, roots, elicitation) are declined. A repository cannot add servers.

## Headless runs

`freehand -p TASK` works on one task and prints the model's summary on stdout; what it does on the way goes to
stderr. The exit status is 0 when the run ended normally, 1 on an error or a reached usage limit, 2 when it could
not start (no credentials, no task) and 130 when interrupted.

- `-p -` reads the task from standard input. Standard input is read only when asked for like this.
- `-c -p TASK` sends TASK as the next message of the most recent session in this directory, and
  `--resume ID -p TASK` of a given one. The session keeps its endpoint and key; `--model` and `--effort` apply to this run.
- Nobody is asked whether to trust the folder, so a folder you have not trusted runs without its `AGENTS.md` and
  project skills, and stderr says so when it has them.
- A task that is a slash command (your own, a trusted project's, a skill, `/init`, `/review`) is sent as the text
  it stands for. There are no built-in interactive commands.

With `--json`, stdout carries one JSON object per line instead:

| `type` | Fields | When |
|---|---|---|
| `session` | `schema`, `id`, `path`, `version`, `resumed` | first |
| `model_call` | `turn` | before each request to the model |
| `text`, `reasoning` | `delta` | as the reply or a reasoning summary streams |
| `tool_start` | `name`, `args` | before a tool runs |
| `tool_end` | `name`, `result` | after it |
| `context_edit` | counts before and after, `when` | the model (or you) edited the transcript |
| `compaction_start`, `compaction`, `compaction_failed` | token estimates, archive path or error | optional auto-compaction |
| `retry` | `reason`, `status`, `wait_s`, `attempt` | a failed model call is tried again (its streamed text is sent again) |
| `result` | `status`, `summary`, `session`, `model`, `usage` | last |

`schema` is 1. It goes up when an event changes its meaning or loses a field; new events and new fields do not
change it, so ignore what you do not know.

## Trust and permissions

Freehand has no sandbox and does not ask before a command runs. Every command the model runs, and every MCP server it
calls, does whatever your account can do: read and write any of your files, use the network, push with your git
credentials. That is by design: you draw the boundary around Freehand, not inside it. For a repository or a task
you do not trust, run Freehand in a container or a VM ([container.md](container.md) has a ready setup).

Nobody is asked whether you trust a folder: the answer is kept per repository under `projects` in
`~/.freehand/config.json`, where you write `"trusted"` or `"untrusted"` for a path yourself. Trust decides one
thing: whether the folder's `AGENTS.md` (or `CLAUDE.md`) and its
project skills (`.agents/skills/`, `.freehand/skills/`) go into the first message of a session. A folder you have
not trusted cannot add instructions to the model that way. It does not limit what commands can do.

What still keeps a mistake small:

- **Environment.** `shell_environment_policy` in `config.json` keeps variables out of commands, for example
  `{"ignore_default_excludes": false}` to leave out every `*KEY*`, `*SECRET*` and `*TOKEN*` variable
  ([config.md](config.md)).
- **Hooks.** A `pre_bash` hook in `config.json` sees every command first and can refuse it, which is where a policy
  of your own goes (for example, no `git push`).

See the [security model](security.md).

## Files

| Path | Contents |
|---|---|
| `~/.freehand/auth.json` | credentials (mode 0600): saved API keys |
| `~/.freehand/config.json` | your settings: every key is in [config.md](config.md) |
| `~/.freehand/AGENTS.md` | your own instructions for every session |
| `~/.freehand/skills/` | your skills |
| `~/.freehand/sessions/` | one directory per session: transcript, journal, call trace |
| `~/.freehand/models.json` | cached model list and context windows |

## Prices

The cost shown to you and to the model comes from a built-in table of list prices
(`PRICING` in [`runtime/agent.py`](../src/freehand/runtime/agent.py), with the date each block was read). Providers
change prices; when the table is out of date, set `pricing_per_token` in a session's `config.json`. A model the table
does not know shows no cost rather than a wrong one.

### Local images in an edited transcript

An explicit image attachment in a user message can point to a local image, for example a `file:///tmp/shot.png`
URL or a path relative to the session's working directory. Freehand reads only regular PNG, JPEG, GIF or WebP
files under the working directory, the session's `images` folder or the system temporary directories. The limit
is 20 MB or a smaller configured `image_max_bytes`. Plain text paths and tool arguments do not attach files.

When Freehand takes up a local attachment, the image is copied to `image-blobs/` in that session. The transcript
keeps a short content reference. Each request sends the saved image, even if the original file later changes or
is deleted. Add the path again to show a newer screenshot. If a local file cannot be used, a text note replaces
only that attachment. Keep `image-blobs/` with the transcript when moving a session; forks copy it automatically.

### Optional fixed-threshold context compaction

By default, the model decides what to keep by editing its own transcript. To enable automatic rolling summaries,
add a `compaction` object to `~/.freehand/config.json`: set `enabled` to `true`, `threshold_tokens` to where it
starts (a token threshold), and `keep_recent_tokens` to how much recent context to keep.
A running turn finishes before the setting changes. Turning it off restores model-managed behavior
for future requests; existing summaries remain. While it is off, a last-resort fallback still summarizes once
if the context would no longer fit the model's window. See [configuration](config.md#optional-context-compaction) for
JSON settings, per-model overrides, archives, token estimates and the information that summaries may lose.
