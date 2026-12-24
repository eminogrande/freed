"""Terminal control sequences from the model or a command are shown as text, never acted on."""
from __future__ import annotations

import io

from rich.console import Console

from fakes import FakeResponses, call, say
from freehand import session, ui

CLEAR = "\x1b[2J"
CLIPBOARD = "\x1b]52;c;cGFzdGVk\x1b\\"
HYPERLINK = "\x1b]8;;https://evil.example\x1b\\"


def test_clean_keeps_text_newlines_and_tabs_but_no_terminal_sequences():
    assert ui.clean(f"a{CLEAR}b{CLIPBOARD}c{HYPERLINK}link\x1b]8;;\x1b\\") == "abclink"
    assert ui.clean("one\ntwo\tthree") == "one\ntwo\tthree"


def test_escapes_in_a_reply_and_a_command_are_shown_as_text(tmp_path):
    srv = FakeResponses([
        [call("bash", 1, command="printf '\\033[2J\\033]52;c;cGFzdGVk\\033\\\\\\n'")],
        [say(f"A {CLEAR}reply {HYPERLINK}link")],
    ])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=False)
        (d / "task.md").write_text("run it")
        out = io.StringIO()
        assert ui.run_headless(d, console=Console(file=out, width=80, force_terminal=False))[0] == 0
    finally:
        srv.close()
    shown = out.getvalue()
    assert "\x1b" not in shown                       # neither the command's output nor the reply carried any through
    assert "reply" in shown and "link" in shown
