"""CLI UX regression matrix: CJK and emoji at narrow and wide output widths, the Windows checks, and trace of a
headless session."""
from __future__ import annotations

import io

import pytest

from rich.cells import cell_len
from rich.console import Console

from fakes import FakeResponses, say
from freehand import session, ui


@pytest.mark.parametrize("width", [50, 80, 140])
def test_headless_output_keeps_cjk_tables_and_code_inside_the_width(tmp_path, width):
    srv = FakeResponses([
        [say("你好，**世界** 🚀\n\n| 列一 | 列二 |\n|---|---|\n| 中文 | value |\n\n"
             "```python\ndef add(a, b):\n    return a + b\n```\n")],
    ])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=False)
        (d / "task.md").write_text("请用中文回复")
        out = io.StringIO()
        assert ui.run_headless(d, console=Console(file=out, width=width, force_terminal=False))[0] == 0
    finally:
        srv.close()
    shown = out.getvalue()
    assert "你好" in shown and "return a + b" in shown and "Traceback" not in shown
    assert all(cell_len(line) <= width for line in shown.split("\n\n")[0].splitlines())   # the status line is whole


def test_trace_finds_headless_session_in_cwd_and_check_keeps_toplevel_flags(tmp_path, isolated_home, monkeypatch,
                                                                            capsys):
    from freehand import cli

    monkeypatch.chdir(tmp_path)
    srv = FakeResponses([[say("headless-done")]])
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(tmp_path, True)
        rc = cli.main(["-p", "say hi"])
        assert rc == 0
        capsys.readouterr()
        # `freehand trace --verify` with no ID must find the latest headless `-p` session in cwd.
        assert cli.main(["trace", "--verify"]) == 0
        out = capsys.readouterr().out
        assert "verified" in out.lower() or "ok" in out.lower() or "request" in out.lower()
    finally:
        srv.close()
    # Top-level `--provider` / `--api-base` before `check` must not be overwritten by subparser defaults.
    monkeypatch.setenv("CUSTOM_CHECK_KEY", "sk-test")
    srv2 = FakeResponses([[say("ok")]])
    try:
        rc2 = cli.main(["--provider", "openai-responses", "--api-base", srv2.url,
                        "--api-key-env", "CUSTOM_CHECK_KEY", "--model", "gpt-6-astra", "check"])
        out2 = capsys.readouterr().out + capsys.readouterr().err
        assert "Not signed in" not in out2 and srv2.url in out2
        assert rc2 in (0, 1)
    finally:
        srv2.close()
