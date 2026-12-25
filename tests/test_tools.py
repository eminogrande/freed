"""The model's tools: bash when the tools list names it, and the tools of the MCP servers it names."""
from __future__ import annotations

import io
import json
import sys

from rich.console import Console

from fakes import FakeRouter, call, say, tool_names, tool_outputs
from freed import session, ui
from freed.runtime import auth

SERVER = r'''
import json, sys


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": params["protocolVersion"],
              "capabilities": {"tools": {}}, "serverInfo": {"name": "calc", "version": "1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "add", "description": "Add two numbers.",
             "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                             "required": ["a", "b"]}}]}})
    elif method == "tools/call":
        args = params.get("arguments") or {}
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [
            {"type": "text", "text": str(args.get("a", 0) + args.get("b", 0))}]}})
'''


def server(tmp_path):
    script = tmp_path / "calc_mcp.py"
    script.write_text(SERVER)
    session.save_setting("mcp_servers", {"calc": {"command": sys.executable, "args": [str(script)]}})


def run(tmp_path, server_script, reply, task="add 2 and 3"):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    session.set_trust(work, True)
    d = session.create(work, interactive=False)
    (d / "task.md").write_text(session.context_block(work) + task + "\n", encoding="utf-8")
    return d, ui.run_headless(d, console=Console(file=io.StringIO()))


def test_the_model_calls_an_mcp_tool_like_any_other_tool(tmp_path):
    server(tmp_path)
    srv = FakeRouter([[call("mcp__calc__add", 1, a=2, b=3)], [say("5")]])
    try:
        session.save_setting("api_base", srv.url)
        d, (rc, summary) = run(tmp_path, server, None)
    finally:
        srv.close()
    assert (rc, summary) == (0, "5")
    assert tool_names(srv.requests[0]) == ["bash", "mcp__calc__add"]
    tool = srv.requests[0]["tools"][1]["function"]
    assert tool["description"] == "Add two numbers." and tool["parameters"]["required"] == ["a", "b"]
    assert tool_outputs(srv.requests[1]["messages"])[0] == "5"


def test_a_soul_naming_no_bash_never_offers_the_model_bash(tmp_path):
    server(tmp_path)
    role = auth.home() / "soul.md"
    role.parent.mkdir(parents=True, exist_ok=True)
    role.write_text("---\ntools: mcp:calc\n---\nYou are the chief. You never code.\n", encoding="utf-8")
    srv = FakeRouter([[call("bash", 1, command="echo coded")], [say("No.")]])
    try:
        session.save_setting("api_base", srv.url)
        d, (rc, summary) = run(tmp_path, server, None)
    finally:
        srv.close()
    assert tool_names(srv.requests[0]) == ["mcp__calc__add"]
    assert "You are the chief. You never code." in srv.requests[0]["messages"][0]["content"]
    assert tool_outputs(srv.requests[1]["messages"])[0] == "unknown tool bash"
    assert json.loads((d / "config.json").read_text())["tools"] == ["mcp:calc"]


def test_a_soul_can_limit_the_skills_the_session_is_told_about(tmp_path):
    for name, text in (("memory", "Keep notes."), ("wallet", "Pay per call.")):
        d = auth.home() / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {text}\n---\n", encoding="utf-8")
    (auth.home() / "soul.md").write_text("---\ntools: bash\nskills: memory\n---\nYou are the chief.\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    block = session.context_block(work)
    assert "- memory: Keep notes." in block and "wallet" not in block


def test_a_tools_list_of_bash_alone_leaves_the_mcp_tools_out(tmp_path):
    server(tmp_path)
    srv = FakeRouter([[say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("tools", ["bash"])
        run(tmp_path, server, None)
    finally:
        srv.close()
    assert tool_names(srv.requests[0]) == ["bash"]
