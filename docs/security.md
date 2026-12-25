# Security model

Freehand is a local tool that acts with your permissions. It has no sandbox and no approval prompt: you draw the
boundary around Freehand, and inside it every decision is the model's.

- **Commands run as you.** Every command the model runs can read and write any file your account can, use the
  network, and use your credentials (SSH keys, git, cloud CLIs). Nothing asks first. A `pre_bash` hook in `~/.freehand/config.json` sees each command first and can
  refuse it.
- **For code you do not trust, use a container or a VM.** [container.md](container.md) has a Dockerfile
  and the commands to run Freehand in it on your project, with a key, without the rest of your home directory.
- **Repository content is untrusted input.** Trust is written by you per folder under `projects` in `config.json`; nothing asks. `AGENTS.md` (or `CLAUDE.md`) and project skills are loaded into the first message of a session **only** in a
  folder you have trusted. The model still reads whatever files and command output it asks for, and a hostile file
  or web page can try to steer it (prompt injection); without a sandbox, a steered model can do anything a command
  can.
- **Opening a folder runs nothing from it.** Freehand reads a folder (git's file list for context) without running hooks, content filters, signature checks or other commands a repository's own
  `.git/config` names. Freehand's own helper processes start from its installation and do not import code from the
  folder they run in.
- **Cleanup stays inside its folders.** `freehand gc` and deleting a session never follow a symbolic link out of
  Freehand's home or the working folder.
- **Your environment is passed on.** Commands inherit your environment variables, API keys among them, unless
  `shell_environment_policy` in `config.json` leaves them out (`{"ignore_default_excludes": false}` drops every
  `*KEY*`, `*SECRET*` and `*TOKEN*` variable).
- **Local files.** Freehand uses mode `0700` for `~/.freehand` and `0600` for `auth.json`
  (sign-in data and saved API keys). If you set `FREEHAND_HOME`, choose a private folder, not a shared location.
  Commands run as you and can read these files.
  Sessions in `~/.freehand/sessions/` are plain text and contain everything the model saw, including any secret a
  command printed.
- **MCP servers are yours.** They come from your own `config.json`, never automatically from a repository.
  A call runs with your permissions like any other command; tool results can contain secrets and become part of
  history.
- **No telemetry.** Freehand sends no analytics or usage reports. Beyond the model service you configure and the MCP
  servers you add, the only external request is:
  - `freehand models --sync`, when you run it, reads `model_catalog_url` (default `https://models.dev/api.json`; set it
    to `null` in `config.json` to disable).
- **Safety refusals stop the turn.** When a provider's safety classifier stops a response, nothing from that response
  is kept or run, and the request is not retried on another model.

To report a vulnerability, see [SECURITY.md](../SECURITY.md).
