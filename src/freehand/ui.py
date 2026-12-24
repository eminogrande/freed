"""What a headless run (`freehand -p`) prints: the progress of the turn on stderr, and the final answer on stdout.

The display is an observer on the runtime: it never changes what the model sees. What happened prints as items:
your messages (`› …`), the model's replies (`● …`, rendered Markdown), each tool call as `● Bash(…)` with its
output under `⎿`, and the model's context edits. A line with a spinner says what is being waited for.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import rich._wrap
from rich import box
from rich._loop import loop_first
from rich.cells import get_character_cell_size
from rich.console import COLOR_SYSTEMS, Console
from rich.markdown import (
    CodeBlock,
    Heading,
    HorizontalRule,
    ListItem,
    Markdown,
    TableElement,
)
from rich.segment import Segment
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from freehand import __version__, connections, hooks, session, usercommands
from freehand.runtime import auth, osutil, providers
from freehand.runtime.agent import Agent

EFFORTS = ("low", "medium", "high", "xhigh", "max")      # offered for a model whose levels are not known
# the thread: a turn hangs off one vertical line; each step is a branch, the turn's receipt closes it
DOT, PIPE, BRANCH = "●", " │", " ├─ "
ELBOW = INDENT = " │    "                              # tool output and diffs, under the thread
FRAMES = "◜◠◝◞◡◟"                                     # a pen going round, for something being waited for
IRREGULAR = {
    "being": "was", "beginning": "began", "breaking": "broke", "bringing": "brought", "building": "built",
    "buying": "bought", "catching": "caught", "choosing": "chose", "coming": "came", "cutting": "cut",
    "dealing": "dealt", "digging": "dug", "doing": "did", "drawing": "drew", "feeling": "felt", "finding": "found",
    "getting": "got", "giving": "gave", "going": "went", "having": "had", "hitting": "hit", "holding": "held",
    "keeping": "kept", "knowing": "knew", "laying": "laid", "leading": "led", "leaving": "left", "letting": "let",
    "losing": "lost", "making": "made", "meaning": "meant", "meeting": "met", "paying": "paid", "putting": "put",
    "reading": "read", "running": "ran", "saying": "said", "seeing": "saw", "seeking": "sought", "selling": "sold",
    "sending": "sent", "setting": "set", "shooting": "shot", "showing": "showed", "sitting": "sat",
    "speaking": "spoke", "spending": "spent", "splitting": "split", "standing": "stood", "sticking": "stuck",
    "taking": "took", "teaching": "taught", "telling": "told", "thinking": "thought", "understanding": "understood",
    "winning": "won", "writing": "wrote",
}
NOT_VERBS = {"anything", "billing", "ceiling", "evening", "everything", "morning", "nothing", "pricing", "something",
             "spring", "string", "thing", "things"}


def compaction_note(data: dict[str, Any]) -> str:
    if data.get("error"):
        return "Context compaction skipped: " + str(data["error"])
    head = "Context nearly full, compacted as a fallback" if data.get("fallback") else "Context compacted"
    return (f"{head}: {int(data.get('tokens_before') or 0):,} → "
            f"~{int(data.get('estimated_tokens_after') or 0):,} tokens; original transcript archived")


def past_tense(title: str) -> str:
    """"Clarifying the task" -> "Clarified the task": a reasoning step's title once the step is over. Only a leading
    -ing word changes (and one joined to it by "and" or "or"); anything else is left as it is."""
    words = title.split(" ")

    def past(word: str) -> str | None:
        low = word.lower()
        if not low.endswith("ing") or len(low) < 5 or not low.isalpha() or low in NOT_VERBS:
            return None
        for prefix in ("", "re", "un", "over", "out", "mis", "under"):
            if low.startswith(prefix) and low[len(prefix):] in IRREGULAR:
                done = prefix + IRREGULAR[low[len(prefix):]]
                break
        else:
            stem = low[:-3]
            done = (stem[:-1] + "ied" if stem.endswith("y") and stem[-2:-1] not in "aeiou" else
                    stem + "d" if stem.endswith("e") else stem + "ed")
        return done.capitalize() if word[0].isupper() else done

    first = past(words[0]) if words else None
    if first is None:
        return title
    words[0] = first
    for i in range(1, len(words) - 1):
        if words[i] in ("and", "or") and (joined := past(words[i + 1])):
            words[i + 1] = joined
    return " ".join(words)


def kfmt(n: float) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}K" if n >= 1e3 else f"{int(n)}"


def edit_note(data: dict[str, Any]) -> str:
    """What a context edit did, in tokens: "48.2K → ≈9.6K tokens (-80%)"; in items when no request has reported
    usage yet."""
    t0, t1 = int(data.get("tokens_before") or 0), data.get("tokens_after_est")
    if t0 and t1 is not None:
        note = f"{kfmt(t0)} → ≈{kfmt(t1)} tokens ({100 * (t1 - t0) / t0:+.0f}%)"
    else:
        note = f"{data['before']} → {data['after']} items"
    images = int(data.get("images_after") or 0) - int(data.get("images_before") or 0)
    if images:
        note += f" · {images:+d} image{'s' if abs(images) != 1 else ''}"
    return note


def viewed_note(viewed: list[dict[str, Any]]) -> str:
    """The images a model put into its context to view them: "2 images · 1400×954, 1400×954"."""
    sizes = [f"{v['w']}×{v['h']}" if v.get("w") else f"{v.get('kb', 0)} KB" for v in viewed]
    shown = ", ".join(sizes[:3]) + (f", +{len(sizes) - 3}" if len(sizes) > 3 else "")
    return f"{len(viewed)} image{'s' if len(viewed) != 1 else ''} · {shown}"


def cost_text(agent: Agent, long: bool = True) -> str:
    m = agent.meta
    if not m.get("cost_known", True) or not m["input_tokens"]:
        return ""
    return f"${m['cost_usd']:.2f}"


def status_text(agent: Agent) -> str:
    m, cfg = agent.meta, agent.cfg
    cached = f" ({100 * m['cached_tokens'] / m['input_tokens']:.0f}% cached)" if m["input_tokens"] else ""
    cost = f" · {cost_text(agent)}" if cost_text(agent) else ""
    window = cfg.get("context_window")
    used = (f"{kfmt(m['last_context_tokens'])}/{kfmt(window)} ({100 * m['last_context_tokens'] / window:.0f}%)"
            if window else kfmt(m["last_context_tokens"]))
    return (f"{cfg['model']} · {cfg.get('reasoning_effort')} · context {used} · "
            f"session in {kfmt(m['input_tokens'])}{cached} out {kfmt(m['output_tokens'])}{cost}")


def context_share(agent: Agent) -> float | None:
    """The share of the context window the last request used, or None before the first one."""
    window, used = agent.cfg.get("context_window"), agent.meta.get("last_context_tokens") or 0
    return min(1.0, used / window) if window and used else None


def key_text(env: str) -> str:
    """The key a session signs with, named as /status lists the credentials: "NAME saved" or "NAME in the
    environment" ("" for none)."""
    return f"{env} in the environment" if env and os.environ.get(env) else f"{env} saved" if \
        env and providers.api_key(env) else ""


def service_text(cfg: dict[str, Any], kind: str = "") -> str:
    """The service a session's requests go to, in a few words for the sidebar: whose plan or key is being used.
    *kind* is the credential its last call was signed with, when it has made one."""
    provider = str(cfg.get("provider") or "openai-responses")
    base = str(cfg.get("api_base") or "").rstrip("/")
    try:
        own = str(getattr(providers.get(provider), "api_base", "") or "").rstrip("/")
    except Exception:  # noqa: BLE001  a provider this version does not know
        own = ""
    if base and own and base != own:
        # a server of the person's own is one service whichever API it is spoken to in: a gateway that serves GPT
        # and Claude is not three
        return urlparse_host(base)
    if provider == "anthropic":
        return "Anthropic API"
    if provider == "openai-chat":
        for spec in session.SERVICES.values():
            if spec["provider"] == provider and str(spec.get("api_base") or "").rstrip("/") == base:
                return f"{spec['label']} API"
        return urlparse_host(base) if base else "No service set"
    return "OpenAI API"


NAME_A_KEY = "--api-key-env names one"     # ends what plan_text says of another address that is sent no key


def plan_text(agent: Agent) -> str:
    """How this session signs its requests: which credential, and the service when it is not the provider's own
    (a gateway). Its words match /status's list of credentials, so the two never seem to disagree."""
    provider = str(agent.cfg.get("provider") or "openai-responses")
    env = str(agent.cfg.get("api_key_env") or "")
    base = str(agent.cfg.get("api_base") or "").rstrip("/")
    own = str(getattr(providers.get(provider), "api_base", "") or "").rstrip("/")
    via = f" via {urlparse_host(base)}" if base and own and base != own else ""
    # The provider's own key is not sent to another address, so "set OPENAI_API_KEY" would not help there.
    unnamed = f"no API key{via}: {NAME_A_KEY}" if via and not env else ""
    if provider == "anthropic":
        key = key_text(env)
        return (f"Anthropic API{via} · {key}" if key else f"Anthropic API · {unnamed}" if unnamed
                else "Anthropic API · no key: freehand login anthropic")
    if provider == "openai-chat":
        return f"{agent.cfg.get('api_base') or 'set api_base'} · {key_text(env) or 'no API key'}"
    kind = agent.meta.get("auth") or ""
    if key_text(env):
        return f"Using {key_text(env)}{via}"
    if kind == "api_key":
        return f"Using an API key{via}"
    return unnamed[0].upper() + unnamed[1:] if unnamed else "Not signed in: /login, or set OPENAI_API_KEY"


def user_item_text(item: Any) -> str:
    """The text of a message the person sent (any provider's format); "" for other items."""
    if not isinstance(item, dict) or item.get("role") != "user":
        return ""
    content = item.get("content")
    if isinstance(content, str):
        return content
    return " ".join(str(b.get("text", "")) for b in content or [] if isinstance(b, dict))


# ---- Markdown in the terminal ------------------------------------------------------------------------------------- #
# rich wraps at spaces, so a run of Chinese or Japanese text, which has none, is one "word": a sentence that does
# not fit the rest of a line moves to the next one whole and leaves the line half empty. Here every CJK character is
# a word of its own, with closing punctuation kept on its character and opening punctuation on the next one, so a
# line never starts with "，" or ends with "（".
_CJK = "\u2e80-\u2fff\u3040-\u30ff\u3100-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
_OPEN = "（「『【《〈〔［｛“‘"
_CLOSE = "，。、；：！？）」』】》〉〕］｝”’…—·％"
_WORD = re.compile(f"\\s*(?:[{_OPEN}]*[{_CJK}][{_CLOSE}]*|[{_OPEN}{_CLOSE}]+"
                   f"|[^\\s{_CJK}{_OPEN}{_CLOSE}]+[{_CLOSE}]*)\\s*")


def _words(text: str):
    position = 0
    match = _WORD.match(text, position)
    while match is not None and match.end() > position:
        yield match.start(), match.end(), match.group(0)
        position = match.end()
        match = _WORD.match(text, position)


rich._wrap.words = _words

# headings bold (the first level also italic and underlined) without their #s; code blocks unindented and unboxed;
# "-" and "1." for list items; tables in full boxes; a rule is "---"
class _Heading(Heading):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        self.text.justify = "left"
        yield self.text


class _CodeBlock(CodeBlock):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        code = str(self.text).rstrip()
        if self.lexer_name in ("", "text", "default", "plaintext"):
            yield Text(code, style="markdown.code")
            return
        yield Syntax(code, self.lexer_name, theme=self.theme, word_wrap=True, background_color="default")


class _ListItem(ListItem):
    def render_bullet(self, console: Console, options: Any) -> Any:
        lines = console.render_lines(self.elements, options.update(width=options.max_width - 2), style=self.style)
        for first, line in loop_first(lines):
            yield Segment("- " if first else "  ", console.get_style("markdown.item.bullet", default="none"))
            yield from line
            yield Segment("\n")

    def render_number(self, console: Console, options: Any, number: int, last_number: int) -> Any:
        width = len(str(last_number)) + 2
        lines = console.render_lines(self.elements, options.update(width=options.max_width - width), style=self.style)
        for first, line in loop_first(lines):
            yield Segment(f"{number}.".ljust(width) if first else " " * width,
                          console.get_style("markdown.item.number", default="none"))
            yield from line
            yield Segment("\n")


class _Table(TableElement):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        table = Table(box=box.SQUARE, show_lines=True, style="markdown.table.border")
        if self.header is not None and self.header.row is not None:
            for column in self.header.row.cells:
                heading = column.content.copy()
                heading.justify = "center"
                table.add_column(heading)
        if self.body is not None:
            for row in self.body.rows:
                table.add_row(*[cell.content for cell in row.cells])
        yield table


class _Rule(HorizontalRule):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        yield Text("---", style="markdown.hr")


class Md(Markdown):
    elements = {**Markdown.elements, "heading_open": _Heading, "fence": _CodeBlock, "code_block": _CodeBlock,
                "list_item_open": _ListItem, "table_open": _Table, "hr": _Rule}

    def __init__(self, text: str, code_theme: Any = "ansi_dark") -> None:
        # show links as text and address: terminal hyperlinks (OSC 8) came out of the full screen as "8;id=…;https://…"
        super().__init__(clean(text), code_theme=code_theme, hyperlinks=False)


class Deferred:
    """A renderable built when it is drawn, at the width it is drawn at: what is fitted to the width is fitted anew."""

    def __init__(self, build: Any) -> None:
        self.build = build

    def __rich_console__(self, console: Console, options: Any) -> Any:
        yield self.build()


ESCAPES = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]"
                     r"|[\x00-\x08\x0b-\x1f\x7f]")


def clean(text: Any) -> str:
    """Text from the model or a command with terminal control sequences removed: written raw, they act on the
    terminal (clear the screen, move the cursor, set the clipboard) instead of being read. Newlines and tabs stay."""
    return ESCAPES.sub("", str(text))


def bash_parts(result: str) -> tuple[str, bool, str]:
    """A bash result as (output, succeeded, status such as "2.0s" or "exit 1 · 2.0s")."""
    body, _, tail = result.rpartition("\n")
    if not tail.startswith("["):
        body, tail = result, ""
    ok = tail.startswith("[exit 0")
    parts = tail.strip("[]").split(", ") if tail else ["not run"]
    return body, ok, " · ".join(parts[1:] if ok else parts)


def gutter(console: Console, mark: Text, body: Any, rest: Text | None = None) -> Text:
    """*body* rendered beside *mark* (before its first line) and *rest* (before the others; blank by default),
    without padding: no trailing spaces, and no blank lines above or below (rich puts them around lists and tables)."""
    rest = rest if rest is not None else Text(" " * mark.cell_len)
    rows = []
    for line in console.render_lines(body, console.options.update(width=max(console.width - mark.cell_len, 10)), pad=False):
        segs = [seg for seg in line if not seg.control]
        while segs and not segs[-1].text.rstrip() and not _shaded(segs[-1]):
            segs.pop()
        if segs and not _shaded(segs[-1]):
            segs[-1] = Segment(segs[-1].text.rstrip(), segs[-1].style)
        rows.append(segs)
    while rows and not rows[0]:
        rows.pop(0)
    while rows and not rows[-1]:
        rows.pop()
    out = Text()
    for i, segs in enumerate(rows):
        if i:
            out.append("\n")
        out.append_text(mark if i == 0 else rest)
        for seg in segs:
            out.append(seg.text, seg.style)
    return out


def _shaded(seg: Segment) -> bool:
    bg = seg.style.bgcolor if seg.style else None
    return bg is not None and not bg.is_default


def fit(text: str, width: int) -> str:
    """Cut *text* to *width* terminal cells, ending with … when cut."""
    if sum(get_character_cell_size(ch) for ch in text) <= width:
        return text
    out, used = "", 0
    for ch in text:
        w = get_character_cell_size(ch)
        if used + w > width - 1:
            break
        out, used = out + ch, used + w
    return out + "…"


def duration(seconds: float) -> str:
    s = int(seconds)
    return f"{s}s" if s < 60 else f"{s // 60}m {s % 60:02d}s" if s < 3600 else f"{s // 3600}h {s % 3600 // 60:02d}m"


# ----------------------------------------------------------------------------------------------------------------- #

class Spinner:
    """The activity line for a headless run on a terminal (stderr): a frame going round and what is waited for."""

    def __init__(self, stream: Any, draw: bool = True, paint: Any = None) -> None:
        self.stream = stream
        # (frame, words) as the text to write, colours included; without one, the terminal's own magenta and faint
        self.paint = paint or (lambda frame, words: f"\033[35m{frame}\033[0m \033[2m{words}\033[0m")
        self.enabled = draw and bool(getattr(stream, "isatty", lambda: False)())
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self.label: str | None = None
        self.t0 = 0.0

    def start(self, label: str) -> None:
        self.stop()
        self.label, self.t0 = label, time.time()
        if not self.enabled:
            return
        stop, t0 = threading.Event(), self.t0

        def spin() -> None:
            i = 0
            while not stop.wait(0.12):
                self.stream.write("\r" + self.paint(FRAMES[i % len(FRAMES)],
                                                    f"{label}… {duration(time.time() - t0)}") + "\033[K")
                self.stream.flush()
                i += 1
        self._stop, self._thread = stop, threading.Thread(target=spin, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.label = None
        if self._thread and self._stop:
            self._stop.set()
            self._thread.join()
            self._thread = self._stop = None
            self.stream.write("\r\033[K")
            self.stream.flush()


# the one palette of the display: violet for what a person acts on, pink for the shell, green red and amber for
# ok, error and warning; the rest is grey
THEME = Theme({
    "accent": "#A48BFF", "dim": "#9C9CA1", "rule": "#55555C", "ok": "#5CC98B", "err": "#FF6B6B", "warn": "#F2B84B",
    "shell": "#FF4D8D", "accent.bold": "bold #A48BFF", "band": "on #26262B", "title": "bold", "code": "#8FB6FF",
    "markdown.code": "#8FB6FF", "markdown.code_block": "none", "markdown.h1": "bold italic underline",
    "markdown.h2": "bold", "markdown.h3": "bold", "markdown.h4": "bold", "markdown.h5": "bold", "markdown.h6": "bold",
    "markdown.link": "underline #A48BFF", "markdown.link_url": "#9C9CA1", "markdown.block_quote": "italic #9C9CA1",
    "markdown.item.bullet": "none", "markdown.item.number": "none", "markdown.hr": "#55555C",
    "markdown.table.border": "#55555C", "markdown.table.header": "bold",
})


class Renderer:
    """Shows what the agent does in a headless run: each tool call's header when it starts and its outcome and
    output when it ends, the model's reply as Markdown, and a spinner line while something is waited for."""

    THINKING = ("titles", "full", "off")
    TITLE = re.compile(r"^\s*\*\*(.+?)\*\*\s*", re.S)

    def __init__(self, console: Console, thinking: str = "titles", draw_spinner: bool = True, *,
                 workdir: Path | None = None) -> None:
        self.c = console
        self.workdir = Path(workdir) if workdir else Path.cwd()
        self.c.push_theme(THEME)
        self.syntax = "ansi_dark"            # code blocks in the terminal's own 16 colours
        self.spinner = Spinner(console.file, draw=draw_spinner, paint=self.paint_spinner)
        self.open: str | None = None        # "text" or "reasoning" while streamed lines are in progress
        self.partial = ""                    # the streamed line not yet complete
        self.md: list[str] = []              # reply lines waiting for the end of their Markdown block
        self.fence = False                   # inside a ``` code block
        self.in_reply = False                # the current reply already has its bullet
        self.thinking = thinking if thinking in self.THINKING else "titles"
        self.summary = ""                    # the reasoning summary part being streamed
        self.summary_shown = 0               # where the paragraph after its title starts
        self.printed = False                 # anything on screen yet (items are separated by a line)
        self.in_turn = False                 # inside a turn: items hang off the thread, gaps are " │"
        self.last_kind: str | None = None
        self.title: str | None = None        # the reasoning step under way, shown in a line once it ends
        self.server = "the server"           # who is waited for, by its host name

    def paint_spinner(self, frame: str, words: str) -> str:
        """The headless activity line in the palette's colours, as far as this terminal can show them."""
        system = COLOR_SYSTEMS.get(self.c.color_system or "")
        return (self.c.get_style("accent").render(frame, color_system=system) + " "
                + self.c.get_style("dim").render(words, color_system=system))

    # ---- layout helpers ----------------------------------------------------------------------------------------- #
    def gap(self, kind: str) -> None:
        if kind != "reply":
            self.in_reply = False
        if self.printed:
            self.c.print(Text(PIPE, style="rule") if self.in_turn else "")
        self.printed, self.last_kind = True, kind

    def lead(self) -> Text:
        """What a line under the thread starts with: the thread while a turn is open, the same room without one."""
        return Text(PIPE + "  ", style="rule") if self.in_turn else Text("  ")

    def threaded(self, text: Text, lead: Text | None = None) -> Deferred:
        """*text* under the thread, wrapped to the width with the thread running down beside every line of it."""
        lead = lead or self.lead()
        return Deferred(lambda: gutter(self.c, lead, text, lead.copy()))

    def fit(self, text: str, margin: int = 7) -> str:
        return fit(text, max(self.c.width - margin, 20))

    def elbow(self, lines: list[str], style_: str = "dim", indent: str = INDENT) -> Text:
        t = Text()
        for i, line in enumerate(lines):
            t.append("\n" if i else "")
            t.append(indent, style="rule")
            t.append(self.fit(clean(line), len(INDENT) + 1), style=style_)
        return t

    # ---- streamed text ------------------------------------------------------------------------------------------ #
    def close_line(self) -> None:
        self.spinner.stop()
        if self.open:
            if self.partial:
                self.emit(self.partial, self.open)
            self.partial, self.open = "", None
        self.flush_md()

    def flush_md(self) -> None:
        if not self.md:
            return
        text, self.md, self.fence = "\n".join(self.md), [], False
        self.reply(text)

    def reply(self, text: str, mark_style: str = "") -> None:
        rest = Text(PIPE + "  ", style="rule")
        if self.in_reply:
            self.c.print(Text(PIPE, style="rule"))
            mark = rest
        else:
            self.gap("reply")
            self.in_reply = True
            mark = Text(BRANCH, style="rule")
            if mark_style:
                mark.append("✓ ", style=mark_style)
        self.c.print(Deferred(lambda: gutter(self.c, mark, Md(text, self.syntax), rest)), no_wrap=True, crop=False)
        self.last_kind = "reply"

    def write(self, text: str, kind: str) -> None:
        """Streamed text is shown a line at a time, as each line completes."""
        if self.open != kind:
            self.close_line()
            self.open = kind
        if kind == "text":
            self.spinner.label = self.spinner.label or "writing"
        if not self.spinner.enabled:
            self.spinner.label = self.spinner.label or ("writing" if kind == "text" else "thinking")
        else:
            self.spinner.stop()
        self.partial += text
        while "\n" in self.partial:
            line, self.partial = self.partial.split("\n", 1)
            self.emit(line, kind)

    def emit(self, line: str, kind: str) -> None:
        """Reply text is rendered as Markdown a block at a time: at a blank line, or when a code fence closes."""
        if kind == "reasoning":
            self.flush_md()
            if line.strip():
                self.c.print(self.threaded(Text(clean(line), style="dim italic"), Text(PIPE + " ", style="rule")))
            return
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            self.md.append(line)
            self.fence = not self.fence
            if not self.fence:
                self.flush_md()
        elif self.fence:
            self.md.append(line)
        elif not stripped:
            self.flush_md()
        else:
            self.md.append(line)

    def retry(self, data: dict[str, Any]) -> None:
        """A model call is tried again. What the failed attempt had already streamed stays on the screen (the
        retry streams the whole reply again); a line says why."""
        self.spinner.stop()
        streamed = self.partial or self.md or self.open
        self.partial, self.open, self.md, self.fence = "", None, [], False
        self.summary, self.summary_shown, self.title = "", 0, None
        reason = str(data.get("reason") or "")
        status = (f"HTTP {data['status']}" if data.get("status") else "connection cut" if "cut" in reason
                  else "connection refused" if "refused" in reason
                  else "no answer" if "answer" in reason or "reach" in reason else reason or "failed")
        detail = str(data.get("detail") or "")
        if "refused" in reason and not data.get("status"):
            detail = f"is the server running at {self.server}?"
        retrying = f"{status}: {detail}" if detail else status
        attempt, maximum = data.get("attempt", 1), data.get("max_retries")
        if data.get("waiting_for_network"):
            retrying = "Waiting for network · " + retrying
        said = f": {data['detail']}" if data.get("detail") else ""
        count = f"retry {attempt}/{maximum}" if maximum is not None else f"attempt {attempt + 1}"
        self.notice(f"⚠ {data.get('reason')}{said}; retrying in {data.get('wait_s', 0):.1f}s ({count})", "warn")
        if streamed:                               # printed where it cannot be taken back
            self.notice("The reply was cut off; it starts again below.", "dim")
        self.spinner.start("thinking")

    def __call__(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "model_call":
            self.settle()
            self.in_reply = False
            self.spinner.start("thinking")
        elif kind == "retry":
            self.retry(data)
        elif kind == "stream":
            event, d = data["event"], data["data"]
            if event == "response.output_text.delta":
                self.settle()
                self.write(d.get("delta", ""), "text")
            elif event == "response.reasoning_summary_part.added":
                self.settle()
            elif event == "response.reasoning_summary_text.delta":
                self.summary += d.get("delta", "")
                self.find_title(final=False)
            elif event == "response.reasoning_summary_part.done":
                self.find_title(final=True)
            elif event in ("response.output_item.done", "response.completed"):
                self.settle()
                if self.open:
                    self.close_line()
                    if event != "response.completed":
                        self.spinner.start("thinking")
        elif kind == "tool_start":
            self.settle()
            self.tool_start(data["name"], data["args"])
        elif kind == "tool_end":
            self.tool_end(data["name"], data["args"], str(data["result"]))
        elif kind == "compaction_start":
            self.spinner.start("compacting context")
        elif kind in ("compaction", "compaction_failed"):
            self.notice(compaction_note(data), "warn" if data.get("error") else "dim")
            self.spinner.start("thinking")
        elif kind == "transcript_edit":
            self.images_viewed(data) if data.get("viewed") else self.context_edit(data)
        elif kind == "delivered":
            self.user(str(data.get("text", "")))

    def find_title(self, final: bool) -> None:
        """Reasoning summaries arrive as "**Title**" followed by a paragraph. While the step is under way its title
        is kept; a summary without a bold title gets its first line once complete."""
        if self.title is not None:
            return
        match = self.TITLE.match(self.summary)
        if match:
            self.title, self.summary_shown = match.group(1).strip(), match.end()
        elif final and self.summary.strip():
            first = self.summary.strip().splitlines()[0]
            self.title, self.summary_shown = first[:100], self.summary.index(first) + len(first)

    def settle(self, finished: bool = True) -> None:
        """A reasoning step has ended: titles mode leaves one line in the past tense ("◇ Clarified …"), full mode
        adds the paragraph, off shows nothing. A step cut short keeps its -ing title. The full text stays in the
        transcript either way."""
        self.find_title(final=True)
        title, body = self.title, self.summary[self.summary_shown:].strip()
        self.title, self.summary, self.summary_shown = None, "", 0
        if title is None or self.thinking == "off":
            return
        self.close_line()
        self.gap("reasoning")
        self.c.print(Text(" ◇ " + clean(past_tense(title) if finished else title)))
        if self.thinking == "full":
            for line in body.splitlines():
                if line.strip():                          # under its title, which starts a cell left of a reply
                    self.c.print(self.threaded(Text(clean(line), style="dim italic"), Text(PIPE + " ", style="rule")))
        self.spinner.start("thinking")

    # ---- people ------------------------------------------------------------------------------------------------- #
    def user(self, text: str, attachments: list[str] | None = None) -> None:
        self.close_line()
        self.gap("user")
        lines = text.splitlines() or [""]
        if len(lines) > 12:            # the end stays in sight: a question asked after a long paste is there
            lines = lines[:6] + [f"… {len(lines) - 9} more lines"] + lines[-3:]
        body = Text("\n".join(clean(line) for line in lines), style="bold")
        for label in attachments or []:
            body.append("\n⎿  " + label, style="dim")
        # a shaded band across the full width sets what you sent apart from the thread
        def band_() -> Text:
            band = Text(style="band")
            for i, line in enumerate(gutter(self.c, Text(" › ", style="accent.bold"), body).split("\n")):
                line.pad_right(max(self.c.width - line.cell_len, 0))
                band.append_text(Text("\n") + line if i else line)
            return band
        self.c.print(Deferred(band_), no_wrap=True, crop=True)
        self.in_turn = True

    def notice(self, text: str, style_: str = "dim") -> None:
        self.close_line()
        self.gap("notice")
        self.c.print(self.threaded(Text(clean(text), style=style_)))

    # ---- tools -------------------------------------------------------------------------------------------------- #
    def header_parts(self, name: str, args: dict[str, Any], room: int) -> list[tuple[str, str]]:
        """A tool call as (style, text) pieces that fit in *room* cells: $ and the command (its first line, cut
        where the room ends), or the tool's name and arguments."""
        if name == "bash":
            lines = clean(args.get("command", "")).strip().splitlines() or [""]
            notes = []
            if len(lines) > 1:
                notes.append(("dim", f" +{len(lines) - 1} line{'s' * (len(lines) > 2)}"))
            try:
                if args.get("timeout_s"):
                    notes.append(("dim", f" · timeout {duration(float(args['timeout_s']))}"))
            except (TypeError, ValueError):
                pass
            room -= 2 + sum(len(text) for _, text in notes)
            return [("shell", "$ "), ("", fit(lines[0], max(room, 12))), *notes]
        shown = fit(clean(json.dumps(args, ensure_ascii=False)), max(room - len(str(name)) - 2, 12))
        return [("bold", str(name)), ("", f"({shown})")]

    def header(self, name: str, args: dict[str, Any], meta: Text | None = None,
               parts: list[tuple[str, str]] | None = None, lead: str = BRANCH) -> Text:
        """A branch of the thread: the tool call, and on its right what came of it. On a very wide terminal the
        right edge is taken as column 110, so the outcome stays within sight of the call."""
        edge = min(self.c.width, 110) - 1
        t = Text()
        t.append(lead, style="rule")
        room = edge - len(lead) - (meta.cell_len + 2 if meta else 0)
        for st, piece in parts or self.header_parts(name, args, room):
            t.append(piece, style=st or None)
        if meta:
            t.append(" " * max(2, edge - t.cell_len - meta.cell_len))
            t.append_text(meta)
        return t

    def tool_start(self, name: str, args: dict[str, Any]) -> None:
        self.close_line()
        self.gap("tool")
        self.c.print(Deferred(lambda: self.header(name, args)))
        if name == "bash":
            self.spinner.start("running")

    def tool_end(self, name: str, args: dict[str, Any], result: str) -> None:
        self.spinner.stop()
        if name == "bash":
            body, ok, status = bash_parts(result)
            head = Deferred(lambda: self.header(name, args, Text(status, style="dim" if ok else "err")))
            self.c.print(head)
            self.output_lines(body, "" if ok else status)
        else:
            self.result(name, args, False, result.splitlines()[:3])

    def result(self, name: str, args: dict[str, Any], ok: bool, lines: list[str]) -> None:
        self.c.print(Deferred(lambda: self.header(name, args, None if ok else Text("failed", style="err"))))
        self.c.print(Deferred(lambda: self.elbow(lines, "dim" if ok else "err")))

    def output_lines(self, body: str, status: str = "", indent: str = INDENT, keep: int = 6) -> None:
        lines = body.rstrip("\n").splitlines()
        if len(lines) > keep:
            head, tail = keep // 2, keep - keep // 2 - 1
            lines = lines[:head] + [f"… +{len(lines) - head - tail} lines"] + lines[-tail:]

        def build() -> Text:
            out = self.elbow(lines or ["(no output)"], "dim", indent)
            if status:
                out.append("\n")
                out.append(indent, style="rule")
                out.append(clean(status), style="err")
            return out
        self.c.print(Deferred(build))

    def context_edit(self, data: dict[str, Any]) -> None:
        """The line the context-edit stage ends on, printed the same way (meter.Slam.line)."""
        self.close_line()
        self.gap("edit")
        t = Text(" ◆ ")
        t.append("You edited the context" if data.get("when") == "between turns" else "The model edited its own context",
                 style="bold")
        t.append(" · ", style="dim")
        t.append(edit_note(data))
        self.c.print(t)

    def images_viewed(self, data: dict[str, Any]) -> None:
        """A transcript edit that only put images in, the way the prompt tells the model to view one: a branch of the
        thread like a tool call, not the context-edit stage."""
        self.close_line()
        self.gap("tool")
        t0, t1 = int(data.get("tokens_before") or 0), data.get("tokens_after_est")
        meta = Text(f"≈{'+' if t1 >= t0 else '-'}{kfmt(abs(t1 - t0))} tokens", style="dim") if t0 and t1 is not None else None
        self.c.print(self.header("view_image", {}, meta, parts=[("accent", "◉ "), ("", "Viewed " + viewed_note(data["viewed"]))]))


# ----------------------------------------------------------------------------------------------------------------- #

def said_item(provider: str, text: str) -> dict[str, Any] | None:
    """What the model had written of a reply when it was stopped, as an item of its transcript in *provider*'s
    format (None for one this does not know): the model reads on from there, as the person saw it."""
    if provider == providers.RESPONSES:
        return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
    if provider == providers.CHAT:
        return {"role": "assistant", "content": text}
    if provider == providers.ANTHROPIC:
        return {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return None


def urlparse_host(api_base: Any) -> str:
    from urllib.parse import urlparse
    return urlparse(str(api_base or "")).netloc or "the server"


# A gateway's model list takes seconds to fetch, and a picker that waits for it feels broken: what was fetched is
# kept for the process (per service, not per key value) and shown at once, and fetched again behind it when old.
MODELS_FRESH_S = 600
WARM = True                                          # off in tests: a fetch nobody asked for would reach fake servers
_models_seen: dict[tuple[str, ...], tuple[float, list[str]]] = {}
_models_warming: set[tuple[str, ...]] = set()
_models_lock = threading.Lock()


def models_key(cfg: dict[str, Any]) -> tuple[str, ...]:
    gw = cfg.get("gateway")
    if gw:
        return ("gateway", str(gw.get("api_base") or ""), str(gw.get("api_key_env") or ""),
                json.dumps(gw, sort_keys=True))
    return (str(cfg.get("provider") or "openai-responses"), str(cfg.get("api_base") or ""),
            str(cfg.get("api_key_env") or ""), str(cfg.get("auth") or "auto"))


def models_scope(cfg: dict[str, Any]) -> str:
    """An opaque picker identity: connection edits invalidate lists without exposing connection details."""
    identity = (cfg.get("connection_id") or "current", models_key(cfg))
    return hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()


def list_models(cfg: dict[str, Any]) -> list[str]:
    """The models a session with this config can switch to, fetched now (and kept for models_now). Raises
    LookupError (with what to do) without a key."""
    got = _fetch_models(cfg)
    with _models_lock:
        _models_seen[models_key(cfg)] = (time.time(), list(got))
    return got


def effort_label(effort: Any, offered: list[str]) -> str:
    """How a level is called: "none" is thinking off, and a model that only turns thinking on or off has on/off."""
    if effort == "none":
        return "off"
    return "on" if offered == ["none", "high"] and effort == "high" else str(effort)


def efforts_text(offered: list[str]) -> str:
    names = [effort_label(e, offered) for e in offered]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def models_reply(cfg: dict[str, Any]) -> dict[str, Any]:
    """A model list for the browser (the connection's saved list when it has one), with the reasoning efforts each
    listed model takes at this service."""
    models = offered_models(cfg)
    return {"models": models, "current": cfg.get("model"), "models_scope": models_scope(cfg),
            "efforts": {name: session.model_efforts(cfg, name) for name in models if isinstance(name, str)}}


def models_now(cfg: dict[str, Any]) -> list[str]:
    """The list at once when it was fetched before (fetched again in the background when old), else fetched now."""
    hit = _models_seen.get(models_key(cfg))
    if hit is None:
        return list_models(cfg)
    warm_models(cfg)
    return list(hit[1])


def offered_models(cfg: dict[str, Any]) -> list[str]:
    """The models a picker offers: the connection's saved list when it has one, else discovery now."""
    saved = connections.saved_models(cfg)
    return list(saved) if saved is not None else models_now(cfg)


def warm_models(cfg: dict[str, Any]) -> None:
    """Fetch the list in the background unless it is fresh or on its way, so a picker opens without waiting."""
    key = models_key(cfg)
    with _models_lock:
        hit = _models_seen.get(key)
        if not WARM or key in _models_warming or (hit and time.time() - hit[0] < MODELS_FRESH_S):
            return
        _models_warming.add(key)

    def fetch() -> None:
        try:
            list_models(cfg)
        except Exception:  # noqa: BLE001  (no key, no network: the picker says so when it is opened)
            pass
        finally:
            with _models_lock:
                _models_warming.discard(key)
    threading.Thread(target=fetch, name="freehand-models", daemon=True).start()


def _fetch_models(cfg: dict[str, Any]) -> list[str]:
    provider = str(cfg.get("provider") or "openai-responses")
    gw = cfg.get("gateway")
    if gw:                                           # every model the gateway serves, whichever API it takes
        return [m["slug"] for m in auth.list_models(providers.request_key(str(gw.get("api_key_env") or "")),
                                                    str(gw["api_base"]))]
    if cfg.get("auth") == "google":                  # Vertex AI lists no models for its Chat or Claude routes
        raise connections.DiscoveryGuidance(auth.google_problem() or "Vertex AI does not list its models here; enter "
                                            "a model ID, like google/gemini-4-neon or claude-opus-5-5.")
    key = None if cfg.get("auth") == "none" else providers.request_key(str(cfg.get("api_key_env") or ""))
    if provider == "anthropic":
        if not key:
            raise connections.DiscoveryGuidance("No Anthropic API key: `freehand login anthropic` saves one "
                                                f"(or set ${cfg.get('api_key_env')}).")
        return [m["slug"] for m in session.refresh_models(key, cfg["api_base"], provider, timeout=5)]
    can_list = key or provider == "openai-chat" or cfg.get("auth") == "none"
    return [m["slug"] for m in auth.list_models(key, cfg["api_base"])] if can_list else []


class JsonEvents:
    """`freehand -p --json`: one JSON object per line on stdout for what the agent does."""

    STREAM = {"response.output_text.delta": "text", "response.reasoning_summary_text.delta": "reasoning"}

    def __init__(self, out: Any) -> None:
        self.out = out

    def emit(self, obj: dict[str, Any]) -> None:
        self.out.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.out.flush()

    def __call__(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "stream":
            name = self.STREAM.get(data["event"])
            if name:
                self.emit({"type": name, "delta": data["data"].get("delta", "")})
        elif kind == "model_call":
            self.emit({"type": "model_call", "turn": data.get("turn")})
        elif kind == "tool_start":
            self.emit({"type": "tool_start", "name": data["name"], "args": data["args"]})
        elif kind == "tool_end":
            self.emit({"type": "tool_end", "name": data["name"], "result": str(data["result"])})
        elif kind == "transcript_edit":
            self.emit({"type": "context_edit", **{k: v for k, v in data.items()}})
        elif kind in ("retry", "compaction_start", "compaction", "compaction_failed"):
            self.emit({"type": kind, **data})

    def close_line(self) -> None:
        pass

    def settle(self, finished: bool = True) -> None:
        pass


JSON_SCHEMA = 1          # of the events `-p --json` prints; raised when an event changes its meaning or loses a field


def run_headless(session_dir: Path, *, console: Console, json_out: Any = None, message: str | None = None,
                 overrides: dict[str, Any] | None = None) -> tuple[int, str]:
    """Run a session without the interface. A new one works on its task.md; with *message* an earlier one gets that
    as its next message (*overrides*: the model and effort for this run) and ends when the model replies."""
    agent = Agent(session_dir)
    agent.log_to_stderr = False
    # Agent.__init__ keeps DEFAULT_CONFIG["workdir"] ("/app") until start()/run() reads config.json.
    try:
        saved_cfg = json.loads(osutil.read_text((session_dir / "config.json")))
    except (OSError, ValueError):
        saved_cfg = {}
    workdir = Path((saved_cfg.get("workdir") if isinstance(saved_cfg, dict) else None) or Path.cwd())
    hooks.attach(agent, session_dir, workdir)
    renderer: Any = JsonEvents(json_out) if json_out is not None else Renderer(console, workdir=workdir)
    agent.observer = renderer
    if json_out is not None:
        renderer.emit({"type": "session", "schema": JSON_SCHEMA, "id": session_dir.name, "path": str(session_dir),
                       "version": __version__, "resumed": message is not None})
    tidied: list[bool] = []

    def stopped() -> None:
        # For a message, submit() runs this while it holds the session lock, so the save cannot land in a turn
        # another process started on this session after the lock was let go.
        tidied.append(True)
        renderer.settle(finished=False)
        renderer.close_line()
        agent.interrupted()
        agent.finish("interrupted", "interrupted by the user")

    try:
        if message is None:
            rc = agent.run()
            status, summary = str(agent.meta["status"]), agent.meta.get("finish_summary")
        else:
            agent.start()
            agent.cfg.update(overrides or {})
            problem = session.credentials_problem(agent.cfg)
            if problem:
                console.print(Text(problem))
                if json_out is not None:
                    renderer.emit({"type": "result", "status": "error", "summary": problem,
                                   "session": str(session_dir)})
                return 2, ""
            # a slash command that is a message (/init, /review, a skill, the person's or the project's) is sent as
            # the text it stands for
            trusted = agent.cfg.get("project_instructions", True) is not False
            message = usercommands.expand(workdir, message, project=trusted) or message
            # leaves the session idle, for the next message
            status, summary = agent.submit(message, on_cancel=stopped, interactive=False)
            rc = 1 if status == "error" else 0
    except KeyboardInterrupt:
        if not tidied:
            stopped()
        return 130, ""
    renderer.settle()
    renderer.close_line()
    meta = agent.meta
    if json_out is not None:
        renderer.emit({"type": "result", "status": status, "summary": summary,
                       "session": str(session_dir), "model": agent.cfg.get("model"),
                       "usage": {k: meta.get(k) for k in ("model_calls", "tool_calls", "input_tokens", "cached_tokens",
                                                          "cache_write_tokens", "output_tokens", "cost_usd")}})
        return rc, ""
    renderer.gap("done")
    # one line, which the terminal wraps if it must: rich broke it before "session", leaving a " ·" at the end
    console.print(Text(f"{status_text(agent)} · {status} · session {session_dir}", style="dim"), soft_wrap=True)
    return rc, str(summary or "")
