"""Sessions: turns that end on a reply, interrupts, sessions on disk, and what a headless run shows."""
from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import threading
import time

import pytest
from rich.console import Console

from fakes import FakeResponses, call, developer_texts, load_runtime, make_session, say, transcript
from freehand import cli, session, ui
from freehand.runtime import agent as runtime


# ---- turns ------------------------------------------------------------------------------------------------------------ #
def test_a_reply_without_tools_ends_the_turn_and_the_next_message_continues(tmp_path):
    srv = FakeResponses([[say("Hi! What should I do?")],
                         [call("bash", 2, command="echo hello > hello.txt")], [say("Created hello.txt.")]])
    try:
        h = make_session(tmp_path, srv.url, max_turns=None)
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("hello") == ("replied", "Hi! What should I do?")
        assert agent.submit("create hello.txt") == ("replied", "Created hello.txt.")
    finally:
        srv.close()
    assert (tmp_path / "work" / "hello.txt").read_text() == "hello\n"
    users = [i for i in transcript(h) if i.get("role") == "user"]
    assert [u["content"][0]["text"] for u in users] == ["hello", "create hello.txt"]
    assert not any("no tool was called" in t for t in developer_texts(srv.requests[1]["input"]))
    assert json.loads((h / ".state" / "meta.json").read_text())["status"] == "idle"


def test_a_session_open_in_two_processes_takes_up_the_others_turns_and_counts(tmp_path):
    # The terminal (/resume) and the browser on one session: each turn of one is in the other's next request, is not
    # reported as the person editing the context, and neither process writes its stale counts over the other's.
    srv = FakeResponses([[say("Hi.")], [say("noted")], [say("BANANA")], [say("again")]])
    try:
        h = make_session(tmp_path, srv.url, max_turns=None)
        mod = load_runtime(h)
        web, term = mod.Agent(h), mod.Agent(h)
        web.start()
        web.submit("hello")
        term.start()
        term.submit("Remember the word BANANA.")
        assert web.submit("Which word?") == ("replied", "BANANA")
        assert term.submit("And now?") == ("replied", "again")
    finally:
        srv.close()
    sent = json.dumps(srv.requests[2]["input"])
    assert "Remember the word BANANA." in sent and "edited transcript.json" not in sent
    assert '"transcript_edit"' not in (h / "log" / "journal.jsonl").read_text()
    meta = json.loads((h / ".state" / "meta.json").read_text())
    assert meta["model_calls"] == 4
    users = [i["content"][0]["text"] for i in transcript(h) if i.get("role") == "user"]
    assert users == ["hello", "Remember the word BANANA.", "Which word?", "And now?"]


def test_finish_is_not_a_tool_and_a_reply_ends_the_turn(tmp_path):
    srv = FakeResponses([[call("finish", 1, summary="all done")], [say("all done")]])
    try:
        h = make_session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("go") == ("replied", "all done")
    finally:
        srv.close()
    assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash"]
    outs = [i["output"] for i in transcript(h) if i.get("type") == "function_call_output"]
    assert outs == ["unknown tool finish"]


def test_an_interrupt_closes_open_tool_calls_and_tells_the_model(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo one"), call("bash", 2, command="echo two")], [say("ok")]])

    def ctrl_c_on_second_tool(kind, data):
        if kind == "tool_start" and data["args"].get("command") == "echo two":
            raise KeyboardInterrupt

    try:
        h = make_session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.observer = ctrl_c_on_second_tool
        with pytest.raises(KeyboardInterrupt):
            agent.submit("run two commands")      # tidies the stopped turn itself, before the lock is let go
        agent.observer = None
        assert agent.submit("never mind") == ("replied", "ok")
    finally:
        srv.close()
    sent = srv.requests[1]["input"]
    calls = {i["call_id"] for i in sent if i.get("type") == "function_call"}
    outputs = {i["call_id"]: i["output"] for i in sent if i.get("type") == "function_call_output"}
    assert calls == set(outputs) and "interrupted by the user" in outputs["call_bash_2"]
    assert any("interrupted your previous turn" in t for t in developer_texts(sent))


def test_ctrl_c_during_a_command_kills_its_process_group(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > pid; sleep 30")]])
    try:
        h = make_session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        threading.Timer(1.5, lambda: os.kill(os.getpid(), signal.SIGINT)).start()
        with pytest.raises(KeyboardInterrupt):
            agent.submit("sleep")
    finally:
        srv.close()
    pid = int((tmp_path / "work" / "pid").read_text())
    time.sleep(0.2)
    alive = subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode == 0
    assert not alive


def test_reasoning_items_rejected_after_a_model_switch_are_dropped(tmp_path):
    from http.server import BaseHTTPRequestHandler

    from fakes import send_json
    from test_runtime import serve
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            if any(i.get("type") == "reasoning" for i in body["input"]):
                send_json(self, 400, {"error": {"message": "The encrypted content could not be verified.",
                                                "param": "input", "code": "invalid_encrypted_content"}})
            else:
                send_json(self, 200, {"id": "r", "status": "completed", "output": [say("fine")],
                                      "usage": {"input_tokens": 10, "output_tokens": 1}})

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.items.append({"type": "reasoning", "id": "rs_old", "summary": [], "encrypted_content": "from-another-model"})
        assert agent.submit("hi") == ("replied", "fine")
    finally:
        server.shutdown()
        server.server_close()
    assert len(requests) == 2 and not any(i.get("type") == "reasoning" for i in transcript(h))


def test_bash_tool_names_the_real_account(tmp_path):
    mod = load_runtime(tmp_path / "s")
    assert "as root in the workdir" in mod.TOOLS[0]["description"]
    agent = mod.Agent(tmp_path / "s")
    import getpass
    assert f"as {getpass.getuser()} in the workdir" in agent.tools[0]["description"]


# ---- sessions --------------------------------------------------------------------------------------------------------- #
def test_interactive_session_layout_and_user_settings(tmp_path):
    session.save_setting("model", "gpt-6.1-sol")
    session.save_setting("reasoning_effort", "medium")
    d = session.create(tmp_path, interactive=True)
    cfg = json.loads((d / "config.json").read_text())
    assert cfg["workdir"] == str(tmp_path) and cfg["model"] == "gpt-6.1-sol" and cfg["reasoning_effort"] == "medium"
    assert cfg["max_turns"] is None and cfg["reasoning_summary"] == "auto"
    # The terminal interface and headless runs get the paper's prompt unchanged.
    assert "## Displaying images" not in session.PROMPT.read_text()
    assert (d / "prompt.md").read_text() == session.PROMPT.read_text() + session.INTERACTIVE_NOTE
    headless = session.create(tmp_path, interactive=False)
    assert (headless / "prompt.md").read_text() == session.PROMPT.read_text()
    assert "max_turns" not in json.loads((headless / "config.json").read_text())


def test_project_instructions_from_repo_root_down_to_cwd(tmp_path):
    repo = tmp_path / "repo"
    sub = repo / "pkg" / "mod"
    sub.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "AGENTS.md").write_text("root rules")
    (repo / "pkg" / "CLAUDE.md").write_text("pkg rules")
    (sub / "AGENTS.md").write_text("mod rules")
    (sub / "CLAUDE.md").write_text("ignored: AGENTS.md wins in the same directory")
    files = session.project_files(sub)
    assert [f.read_text() for f in files] == ["root rules", "pkg rules", "mod rules"]
    block = session.context_block(sub)
    assert block.startswith("<context>\n<environment>\ncwd: ") and "git repository:" in block
    assert block.index("root rules") < block.index("pkg rules") < block.index("mod rules")
    assert "ignored" not in block


def test_sessions_are_listed_per_directory_most_recent_first(tmp_path):
    srv = FakeResponses([[say("one")], [say("two")]])
    try:
        session.save_setting("api_base", srv.url)
        first = session.create(tmp_path, interactive=True)
        a = runtime.Agent(first)
        a.start()
        a.submit(session.context_block(tmp_path) + "first task")
        time.sleep(0.05)
        second = session.create(tmp_path, interactive=True)
        b = runtime.Agent(second)
        b.start()
        b.submit("second task")
        session.create(tmp_path, interactive=True)             # never used: not listed
        session.create(tmp_path / "elsewhere", interactive=True)
    finally:
        srv.close()
    found = session.for_cwd(tmp_path)
    assert [s["path"] for s in found] == [second, first]
    assert found[1]["title"] == "first task"


# ---- display ------------------------------------------------------------------------------------------------------------ #
def test_renderer_shows_text_commands_output_and_context_edits():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=100, highlight=False))
    r("stream", {"event": "response.output_text.delta", "data": {"delta": "Checking "}})
    r("stream", {"event": "response.output_text.delta", "data": {"delta": "the tests."}})
    r("stream", {"event": "response.output_item.done", "data": {}})
    r("tool_start", {"name": "bash", "args": {"command": "pytest -q", "timeout_s": 600}})
    r("tool_end", {"name": "bash", "args": {}, "result": "\n".join(f"line {i}" for i in range(20)) + "\n[exit 1, 2.0s]"})
    r("transcript_edit", {"when": "mid-turn", "before": 40, "after": 12})
    out = buf.getvalue()
    assert " ├─ Checking the tests." in out and " ├─ $ pytest -q · timeout 10m 00s" in out
    assert " │    line 0" in out and "… +15 lines" in out and "line 19" in out and "exit 1 · 2.0s" in out
    assert " ◆ The model edited its own context · 40 → 12 items" in out


# ---- REPL and CLI ------------------------------------------------------------------------------------------------------- #
def test_print_mode_writes_the_summary_to_stdout(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("said hi")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "say hi", "--model", "test-model"]) == 0
    finally:
        srv.close()
    captured = capsys.readouterr()
    assert captured.out == "said hi\n" and " ├─ $ echo hi" in captured.err
    assert srv.requests[0]["model"] == "test-model"
    assert srv.requests[0]["input"][0]["content"][0]["text"].endswith("</context>\n\nsay hi\n")


def test_replies_render_as_markdown_blocks():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=80, highlight=False))
    reply = ("# Plan\nSome **bold** text and `code`.\n\n- one\n- two\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
             "```python\nx = 1\n\ny = 2\n```\nafter")
    for piece in (reply[i:i + 7] for i in range(0, len(reply), 7)):         # arrives in arbitrary chunks
        r("stream", {"event": "response.output_text.delta", "data": {"delta": piece}})
    r("stream", {"event": "response.output_item.done", "data": {}})
    out = buf.getvalue()
    assert "**" not in out and "`code`" not in out and "Some bold text and code." in out
    assert " │  - one" in out and " │  - two" in out and "Plan" in out and "# Plan" not in out
    assert "│ a │ b │" in out and "├───┼───┤" in out                         # tables in full boxes
    assert "x = 1" in out and "y = 2" in out and "```" not in out           # the blank line stayed inside the block
    assert out.index("x = 1") < out.index("y = 2") < out.index("after")


def test_instruction_fallbacks_setting_turns_claude_md_off(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("claude rules")
    assert [f.name for f in session.project_files(tmp_path)] == ["CLAUDE.md"]
    session.save_setting("instruction_fallbacks", [])
    assert session.project_files(tmp_path) == []
    session.save_setting("instruction_fallbacks", ["RULES.md"])
    (tmp_path / "RULES.md").write_text("r")
    assert [f.name for f in session.project_files(tmp_path)] == ["RULES.md"]
    (tmp_path / "AGENTS.md").write_text("a")
    assert [f.name for f in session.project_files(tmp_path)] == ["AGENTS.md"]


def test_instruction_fallbacks_ignores_paths_hidden_names_and_duplicates(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    (tmp_path / "OUTSIDE.md").write_text("x")
    (sub / ".hidden.md").write_text("x")
    (sub / "RULES.md").write_text("r")
    bad = ["../OUTSIDE.md", "sub/RULES.md", str(tmp_path / "OUTSIDE.md"), "..", ".", ".hidden.md", "a\\b.md", 3, ""]
    session.save_setting("instruction_fallbacks", bad)
    assert session.project_files(sub) == []
    session.save_setting("instruction_fallbacks", [*bad, "RULES.md", "RULES.md"])
    assert [f.name for f in session.project_files(sub)] == ["RULES.md"]
