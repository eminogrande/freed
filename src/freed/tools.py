"""The model's tools: bash, and the tools of the MCP servers the session's `tools` list names."""
from __future__ import annotations

import re
from typing import Any

from freed import mcp, session
from freed.runtime.agent import truncate_middle

SAFE = re.compile(r"[^A-Za-z0-9_-]")


def model_name(server: str, tool: str) -> str:
    """The name the model sees for an MCP tool: a function name the APIs accept, 64 characters at most."""
    return SAFE.sub("_", f"mcp__{server}__{tool}")[:64]


def selectors(agent: Any) -> list[str]:
    """The tools list of the session: `bash`, `mcp:*`, `mcp:<server>` or `mcp:<server>/<tool>`."""
    value = agent.cfg.get("tools")
    return [str(v) for v in value] if isinstance(value, list) else []


def _named(picked: list[str], server: str, tool: str) -> bool:
    if "mcp:*" in picked or f"mcp:{server}" in picked:
        return True
    return f"mcp:{server}/{tool}" in picked


def _parameters(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        params = dict(raw)
        params.setdefault("type", "object")
        params.setdefault("properties", {})
        return params
    return {"type": "object", "properties": {}}


def _specs(agent: Any, picked: list[str]) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str]]]:
    """List the tools of every MCP server the list names. A server that fails costs its tools, not the session."""
    specs: list[dict[str, Any]] = []
    routes: dict[str, tuple[str, str]] = {}
    servers = mcp.servers(session.load_settings())
    for server, spec in servers.items():
        try:
            with mcp.open_client(server, spec) as client:
                tools = client.tools()
        except Exception as exc:  # noqa: BLE001  -- an unavailable server must not stop the run
            if any(_named(picked, server, "*") or p == f"mcp:{server}" for p in picked):
                agent.notes.append(f"[harness] MCP server {server} could not list its tools ({exc}); "
                                   "its tools are not available.")
            continue
        for tool in tools:
            name = str(tool.get("name") or "")
            if not name or not _named(picked, server, name):
                continue
            shown = model_name(server, name)
            if shown in routes:                # two servers whose names differ only past the 64-character limit
                continue
            routes[shown] = (server, name)
            specs.append({"type": "function", "name": shown,
                          "description": str(tool.get("description") or name)[:1024],
                          "parameters": _parameters(tool.get("inputSchema"))})
    return specs, routes


def configure(agent: Any) -> None:
    """Apply a session's tools list to an agent: bash when named, and the MCP tools the servers offer."""
    picked = selectors(agent)
    agent.bash_enabled = "bash" in picked
    specs, routes = _specs(agent, [p for p in picked if p.startswith("mcp:")])
    agent.mcp_tools = specs

    def call(name: str, args: dict[str, Any], k: int) -> str:
        server, tool = routes[name]
        spec = mcp.servers(session.load_settings()).get(server)
        if spec is None:
            return f"{name}: the MCP server {server} is no longer configured"
        with mcp.open_client(server, spec) as client:
            result = client.call(tool, args if isinstance(args, dict) else {})
        text = ("error: " if result.get("isError") else "") + mcp.result_text(result, save_dir=agent.out_dir)
        full = agent.out_path(k)
        full.write_text(text, encoding="utf-8")
        return truncate_middle(text, int(agent.cfg.get("tool_output_max_chars") or 40000), str(full))

    agent.mcp_call = call
