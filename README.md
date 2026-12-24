<p align="center">
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10+-D43DD0?style=for-the-badge&logo=python&logoColor=white&labelColor=0B0B0C"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-3A78FF?style=for-the-badge&labelColor=0B0B0C"></a>
</p>

# Freehand

An agent harness that leaves the decisions to the model.

<p align="center">
  <img src="docs/assets/readme-header-benchmarks.png" alt="Freehand versus first-party harnesses, OpenCode, Pi and DeepSeek Harness, averaged over five benchmarks with GPT-6-astra and Claude Opus 5.5: best mean score (63.2%), lowest mean cost per task ($3.41) and fastest mean normalized time per task (31.7 minutes).">
</p>

> Alpha. Freehand has no sandbox: the model's commands run with your permissions and nothing asks first.
> Use a container or VM for code you do not trust ([docs/container.md](docs/container.md)).

## Install

On macOS or Linux:

```bash
curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh
```

Or install from PyPI (Python 3.10+):

```bash
pip install freehand-ai
# or: uv tool install freehand-ai
```

## Login

```bash
freehand login openai     # save an API key (also: freehand login anthropic)
```

A key typed at `freehand login` is read unseen and kept in `~/.freehand/auth.json` only.

## Headless run

```bash
cd your/project
freehand -p "fix the failing test"   # activity on stderr, the final summary on stdout
```

`freehand -p "..." --json` prints one JSON event per line on stdout.
Every command and setting is in [docs/usage.md](docs/usage.md) and [docs/config.md](docs/config.md).

## Update

```bash
freehand update           # upgrade with whichever tool installed Freehand
```

## The idea

Freehand gives a frontier model a runtime description of about 200 words, one `bash` tool, and control over its own
context. It follows one rule: give the model a shell, its own memory, and a meter, and let it decide everything else.
The paper is on [arXiv](https://arxiv.org/abs/2612.02442).

Read [docs/security.md](docs/security.md) for the security model, [CONTRIBUTING.md](CONTRIBUTING.md) to contribute,
and [LICENSE](LICENSE) for the MIT license.
