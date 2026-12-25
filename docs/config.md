# Configuration

Freed keeps everything under `~/.freed/` (or `$FREED_HOME`).

| Path | Contents |
|---|---|
| `config.json` | your settings: the defaults of new sessions |
| `auth.json` | credentials (mode 0600): API keys saved with `freed login` |
| `AGENTS.md` | your own instructions, given to the model at the start of every session |
| `skills/` | your skills (see [Skills](usage.md#skills)) |
| `sessions/` | one directory per session |
| `models.json` | cached model list and context windows |

## `config.json`

One JSON object. Every key is optional. `session_titles` and `projects` are written by Freed; the trust
answers in `projects` are yours to write by hand.

A file that is not valid JSON stops Freed at startup with the line and column of the mistake. It is never
replaced by defaults and never written over.

### Model and provider

| Key | Values | Default | Meaning |
|---|---|---|---|
| `provider` | `openai-chat` | `openai-chat` | the API of new sessions (Chat Completions) |
| `model` | a model name | `auto` | the model of new sessions; `--model` overrides it |
| `reasoning_effort` | `low`, `medium`, `high`, `xhigh`, `max` | `high` | the effort of new sessions; `--effort` overrides it |
| `api_base` | a URL | `https://auto.paymentrequired.com/v1` | final API URL (no redirects); OpenAI-compatible URLs include `/v1` |
| `api_key_env` | a variable name | `NURI_API_KEY` at the default address | which key signs requests (see below) |
| `auth` | `auto`, `api_key`, `none` | `auto` | `auto` uses the key variable; `none` sends no key |
| `request_extra` | an object | none | extra fields for every request |
| `bash_timeout_s` | seconds | `120` | how long a command runs when the model does not say |
| `instruction_fallbacks` | list of file names | `["CLAUDE.md"]` | in a trusted folder, a directory with no `AGENTS.md` reads the first of these that exists instead; never both. `[]` turns it off |
| `request_max_retries` | 0–100 | `4` | retries for HTTP 5xx and failed request connections |
| `stream_max_retries` | 0–100 | `5` | retries for interrupted responses, per transport |
| `unbounded_connection_retries` | boolean | `true` | keep waiting for a lost remote network until stopped |
| `stream_idle_timeout_ms` | milliseconds | `300000` | timeout waiting for response data; a connection that sends only keep-alives gets four times as long |
| `retry_budget_s` | seconds or `null` | `null` | optional cap on accumulated retry waits, excluding request time |
| `gateway` | an object | none | route requests through one service: `{"api_base": "...", "api_key_env": "NAME"}`; an optional `"accounts"` object pins account names by model prefix |
| `mcp_servers` | `{"<name>": {...}}` | none | MCP servers, written by `freed mcp add`: see [MCP servers](usage.md#mcp-servers) |
| `tools` | list of tool names | `["bash", "mcp:*"]` | which tools the model is offered: `bash`, `mcp:*`, `mcp:<server>`, `mcp:<server>/<tool>` (see [Tools and the soul file](usage.md#tools-and-the-soul-file)) |

`model`, `api_base`, `api_key_env`, `auth` and `request_extra` belong to the provider in the same file.
A `gateway` object takes precedence over `api_base` and routes every request through Chat Completions at its
address, signing with the key named by its `api_key_env`.

`freed models --sync` refreshes local context windows, output limits and pricing from `model_catalog_url`
into `models.json`. A bundled models.dev snapshot ships with the package as an offline fallback; builds and
normal use do not download it. Catalog values are suggestions, not a guarantee of your endpoint's allowance.

### Retries and recovery

Requests use exponential backoff starting at 200 ms with ±10% jitter. Server `Retry-After` seconds or HTTP dates
are respected without shortening a long delay. After HTTP retries, only server advice permits another batch of
5xx requests. Typed rate limits and interrupted streams use the stream retry count; quota, authentication and
invalid-request errors stop.

When a remote connection cannot be established, the default is to keep the turn alive: after request retries,
wait 5, 10, 20, 40, then 60 seconds between new batches. Stop interrupts the wait immediately. Set
`unbounded_connection_retries` to `false` for bounded unattended runs. A refused local endpoint stops after
three attempts so the missing server can be fixed. A configured `retry_budget_s` remains an additional cap on
waits; it is not a wall-clock deadline. Existing sessions keep their saved configuration.

Failed streamed blocks are removed together before a new attempt; completed tool results stay. Final errors keep
the provider's details. Retrying resends the last user message after rewinding only the conversation; files stay.

### Reasoning effort

Freed sends the selected `reasoning_effort` unchanged. It does not upgrade or downgrade levels to fit a model.
An unsupported level can return a provider error; choose a supported level explicitly. For Chat Completions,
`request_extra` remains an explicit wire override.

### Progress updates

Headless runs leave progress updates off unless their config sets `"progress_updates": true`. When on, the model
gives one short sentence before the first tool call, then meaningful updates at findings, changes of direction or
blockers, without narrating internal deliberation. The extra instructions, messages and reminders use a few more
tokens. Write it in `~/.freed/config.json` for new sessions, or in a session's `config.json` before resuming it.

The bash tool's schema always has a required `description` string, whether or not progress updates are on: a
brief, user-facing title in the person's language. The description never participates in command execution.

When disabled, neither the extra prompt nor new reminders are added; earlier conversation history is left intact.

### Optional context compaction

Context remains model-managed by default: Freed does not summarize or remove history on a schedule. The one
exception is a last-resort fallback, described below, for a context that would no longer fit the model's window.
To opt into rolling automatic summaries, add this object to `~/.freed/config.json` for new sessions:

```json
{
  "compaction": {
    "enabled": true,
    "threshold_tokens": 100000,
    "reserve_tokens": 16384,
    "keep_recent_tokens": 20000
  }
}
```

| Key inside `compaction` | Default | Meaning |
|---|---|---|
| `enabled` | `false` | opt into automatic summaries; `false` preserves model-managed context |
| `threshold_tokens` | `null` | fixed absolute token threshold; `null` uses the model window minus reserve |
| `reserve_tokens` | `16384` | headroom below the model's context window, not the summary's output length |
| `keep_recent_tokens` | `20000` | recent tokens retained, rounded to safe message boundaries |
| `model_overrides` | `{}` | token-budget overrides keyed by exact `provider/model` |

When a context window is known, the effective threshold is the smaller of `threshold_tokens` and
`context_window - reserve_tokens`. Without a known window, set an explicit threshold. The check runs before
ordinary model requests; it triggers when context **exceeds** the threshold, not at a fixed percentage. The last
successful request's token usage plus estimates for subsequent messages is preferred; otherwise Freed falls
back to approximate character-based counting. This is not a precise tokenizer or a hard upper bound, especially
for images and non-English text. Use enough headroom for your workload.

The current model generates a structured summary of older messages, updating any previous summary. Recent
messages keep their native API format and tool calls stay with their results. The summarizer has no tools.
It does not use a provider's native compact endpoint or automatically select a different model.

**Fallback.** While `enabled` is `false`, Freed still summarizes the same way as a last resort, but only when
the context exceeds the model's window less `reserve_tokens` (`threshold_tokens` is ignored; without a known window,
only an overflow error triggers it), or when the service reports an overflow. A turn that reaches that point would
otherwise end as *context full*; a model that keeps its own context short never reaches it. Small models with short
windows are the case it is for.

Summaries are **lossy** and incur additional model usage, included in normal totals and marked as `compaction`
in the model-call journal. Thinking blocks are excluded from summary input; each older tool result is limited
to its first 2,000 characters. File paths and operations are retained through the summary, not inferred from
arbitrary shell commands. Unsuccessful, refused, incomplete, non-shrinking or cancelled summaries do not replace
the original context. With compaction enabled, a context-overflow error can trigger one compaction and retry;
a sole oversized message or history with no safe removable prefix can still overflow. If the service rejects the
compacted history as invalid, Freed restores the pre-compaction conversation and stops the turn rather than
paying to summarize it again.

Before replacement, the entire original transcript is archived under
`<session>/log/outputs/compaction-*.json`. The model's active `transcript.json` becomes a summary user message
followed by the recent native messages, and the model can still edit it. Setting `enabled` back to `false` stops
future automatic summaries; it does not undo past ones.

For different models, for example:

```json
{
  "compaction": {
    "enabled": true,
    "threshold_tokens": 100000,
    "model_overrides": {
      "openai-chat/gpt-6-astra": {
        "threshold_tokens": 150000,
        "keep_recent_tokens": 30000
      }
    }
  }
}
```

Edit the defaults file for new sessions, or an existing session's `config.json` while it is idle; the next turn
reloads it. No main prompt, tool description, or status-line format is changed by this setting.

### Credentials

A key is looked up by the name in `api_key_env`: first in the environment, then among the keys saved with
`freed login` or `freed login --key-env NAME`. A saved key sits in `auth.json`, which only your account
can read; a key in the environment is passed on to every command the model runs (unless
`shell_environment_policy` leaves it out). `freed status` shows which credentials are there without showing them.

The default key variable (`NURI_API_KEY`) is sent only to the default address. With an `api_base` of your own
(a gateway, a proxy, a local server) no key is sent unless `api_key_env` names one, so a key is never handed to
a service it was not issued for.

### Commands, trust and hooks

Freed has no sandbox: commands run with your account's permissions. See the
[security model](security.md).

| Key | Values | Default | Meaning |
|---|---|---|---|
| `shell_environment_policy` | object | inherit all | subprocess env policy: `inherit` (`all`/`core`/`none`), `ignore_default_excludes` (`false` scrubs `*KEY*`/`*SECRET*`/`*TOKEN*`), `exclude`, `include_only`, `set` |
| `hooks` | `{"<event>": [...]}` | none | user-only lifecycle hooks (`on_session_start`, `pre_bash`, `post_bash`, `post_turn`); non-zero `pre_bash` blocks the command |
| `model_catalog_url` | URL or `null` | `https://models.dev/api.json` | catalog used by `freed models --sync` for context windows and pricing; `null` disables sync |
| `projects` | `{"<path>": "trusted" \| "untrusted"}` | none | which folders are trusted: whether their `AGENTS.md` and project skills are loaded |

Freed waits for a hook's own command; processes the hook starts in the background keep running after it exits.
Redirect such a process's output (`cmd > /dev/null 2>&1 &`, or to a log file): otherwise what it prints is kept in a
hidden temporary file until it exits.

See [Trust and permissions](usage.md#trust-and-permissions).

### Session titles

| Key | Values | Default | Meaning |
|---|---|---|---|
| `session_titles` | `auto`, `off` | `auto` | `auto` names a session after its first exchange, with one small call to its model (low effort, not counted in its cost); `off` keeps the first line of your first message. A name you give is never replaced |

## A session's own `config.json`

Each session directory has a `config.json` with the settings it runs with, copied from the above when it is
created. Its keys, with one line each, are under `_doc` in `DEFAULT_CONFIG`
([`runtime/agent.py`](../src/freed/runtime/agent.py)): among them `max_turns`, `max_cost_usd`,
`pricing_per_token`, `context_window`, `tool_output_max_chars` and `writable_roots`. Edit it between runs to change
one session only.

`max_turns` limits agent loop iterations per run or user message, not across the whole session. Headless sessions
(default `1000`) get a fresh budget on each resume. Session turn
numbers and usage totals remain cumulative. `max_cost_usd` still limits the total cost of the session.

## Environment variables

| Variable | Meaning |
|---|---|
| `FREED_HOME` | where all of the above lives, instead of `~/.freed` |
| `NURI_API_KEY` | the default API key; any other name can be set with `api_key_env` |
| `FREED_INSTALL_SPEC` | for `install.sh`: what to install instead of the GitHub source, such as a local checkout |

An entry of `mcp_servers` is `{"command": "...", "args": [...], "env": {...}}` for a server started as a process,
or `{"url": "...", "headers": {...}}` for one over HTTP. `${NAME}` in `env` and `headers` values is read from the
environment at each call.

## There is no project configuration

A repository cannot change Freed's settings: a file in it could point requests (and your key) at another
server, add a hook, or add an MCP server. What a repository can give the model is instructions
(`AGENTS.md`) and skills, and only in a folder you trust.
