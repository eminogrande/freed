"""The OpenAI-compatible Chat Completions provider, against scripted fake services."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from fake_providers import FakeChat
from fakes import load_runtime, make_session, meta, transcript
from freehand import session
from freehand.runtime import providers


def chat_session(tmp_path, url, **cfg):
    cfg = {"model": "some/model", "pricing_per_token": None, **cfg}
    return make_session(tmp_path, url + "/v1", provider="openai-chat", **cfg)


def test_overloaded_and_rate_limited_calls_are_retried(tmp_path):
    srv = FakeChat([("error", 529, {"error": {"message": "Overloaded"}}),
                    ("error", 429, {"error": {"type": "rate_limit_error", "message": "slow down"}}),
                    {"content": "ok"}])
    try:
        h = chat_session(tmp_path, srv.url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3 and meta(h)["throttle_waits"] == 2
    assert meta(h)["finish_summary"] == "ok"


def test_chat_repairs_tool_calls_without_a_result():
    c = providers.Chat()
    msgs = [{"role": "assistant", "content": None, "tool_calls": [{"id": "a"}, {"id": "b"}]},
            {"role": "tool", "tool_call_id": "a", "content": "ok"}, {"role": "user", "content": "next"}]
    assert c.pair_calls(msgs, "none") == 1 and msgs[1] == {"role": "tool", "tool_call_id": "b", "content": "none"}
    assert c.open_calls(msgs) == []


def test_only_the_chat_provider_remains():
    assert list(providers.PROVIDERS) == ["openai-chat"]
    assert providers.get(None).name == "openai-chat"
    for gone in ("anthropic", "openai-responses", "copilot"):   # named by settings an older version saved
        assert providers.get(gone).name == "openai-chat"


def test_chat_loop_streams_tool_calls_and_keeps_reasoning_out_of_requests(tmp_path):
    srv = FakeChat([{"reasoning": "let me look", "content": "Checking.", "tool_calls": [("bash", {"command": "echo hi"})]},
                    {"content": "said hi"}])
    try:
        h = chat_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.paths[0] == "/v1/chat/completions"
    first = srv.requests[0]
    assert first["messages"][0]["role"] == "system" and first["stream_options"] == {"include_usage": True}
    assert first["tools"][0] == {"type": "function", "function": {"name": "bash", "description": first["tools"][0]["function"]["description"],
                                                                  "parameters": first["tools"][0]["function"]["parameters"]}}
    second = srv.requests[1]["messages"]
    assistant = second[2]
    assert assistant["role"] == "assistant" and assistant["content"] == "Checking." and "reasoning_content" not in assistant
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"command": "echo hi"}
    assert second[3]["role"] == "tool" and second[3]["tool_call_id"] == assistant["tool_calls"][0]["id"] and "hi" in second[3]["content"]
    stored = [i for i in transcript(h) if i.get("role") == "assistant"][0]
    assert stored["reasoning_content"] == "let me look"           # kept in the transcript, not sent back by default
    m = meta(h)
    assert m["status"] == "done" and m["cached_tokens"] == 1600 and m["reasoning_tokens"] == 10


def test_chat_service_that_ignores_stream_still_works(tmp_path):
    srv = FakeChat([("json", {"content": "json ok"})])
    try:
        h = chat_session(tmp_path, srv.url, request_extra={"reasoning": {"effort": "low"}})
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "json ok" and srv.requests[0]["reasoning"] == {"effort": "low"}


def test_chat_transcript_helpers():
    p = providers.Chat()
    assert p.user([{"type": "input_text", "text": "hi"}]) == {"role": "user", "content": "hi"}
    img = p.user([{"type": "input_text", "text": "see"}, {"type": "input_image", "image_url": "data:image/png;base64,QQ=="}])
    assert img["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}}
    items = [{"role": "assistant", "content": None, "reasoning_content": "r",
              "tool_calls": [{"id": "a", "function": {}}, {"id": "b", "function": {}}]}, p.tool_result("a", "ok"), img]
    assert p.open_calls(items) == ["b"] and p.strip_images(items) == 1 and p.strip_reasoning(items) == 1


# ---- sessions -------------------------------------------------------------------------------------------------- #
def test_new_sessions_default_to_the_router(tmp_path):
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == "openai-chat" and cfg["model"] == "auto"
    assert cfg["api_base"] == "https://auto.paymentrequired.com/v1" and cfg["auth"] == "api_key"
    assert providers.key_env(cfg, providers.get(cfg["provider"])) == "NURI_API_KEY"
    session.save_setting("reasoning_effort", "medium")
    assert json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())["reasoning_effort"] == "medium"


def test_deepseek_interleaved_thinking_sends_reasoning_content_and_fills_missing_field(tmp_path):
    """DeepSeek thinking mode requires `reasoning_content` on assistant messages with tool_calls."""
    def second_turn(body):
        assert body.get("thinking") == {"type": "enabled"}
        assistants = [m for m in body["messages"] if m["role"] == "assistant"]
        if any("reasoning_content" not in m or m["content"] is None for m in assistants):
            return ("error", 400, {"error": {"message": "Missing `reasoning_content` field in assistant message"}})
        assert assistants[0]["reasoning_content"] == "step 1"
        return {"tool_calls": [("bash", {"command": "echo two"})]}   # no reasoning emitted on this hop

    def third_turn(body):
        assistants = [m for m in body["messages"] if m["role"] == "assistant"]
        if any("reasoning_content" not in m for m in assistants):
            return ("error", 400, {"error": {"message": "Missing `reasoning_content` field in assistant message"}})
        assert assistants[1]["reasoning_content"] == "" and assistants[1]["content"] == ""
        return {"content": "all done"}

    srv = FakeChat([{"reasoning": "step 1", "tool_calls": [("bash", {"command": "echo one"})]},
                    second_turn, third_turn])
    try:
        h = chat_session(tmp_path, srv.url, model="deepseek-reasoner", reasoning_effort="high")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "all done"


def test_gemini_thought_signature_on_tool_calls_is_preserved_across_turns(tmp_path):
    """Gemini 2.5/3 thinking models attach `extra_content.google.thought_signature` to tool_calls and reject the next
    request with HTTP 400 if it is stripped."""
    sig = {"extra_content": {"google": {"thought_signature": "gem-sig-123"}}}

    def verify_signature(body):
        assert body.get("reasoning_effort") == "high"
        tc = next(m["tool_calls"][0] for m in body["messages"] if m["role"] == "assistant")
        if tc.get("extra_content") != sig["extra_content"]:
            return ("error", 400, {"error": {"message": "Function call is missing a thought_signature"}})
        return {"content": "gemini ok"}

    srv = FakeChat([{"tool_calls": [("bash", {"command": "echo gem"}, sig)]}, verify_signature])
    try:
        h = chat_session(tmp_path, srv.url, model="gemini-2.5-pro", reasoning_effort="high")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "gemini ok"


def test_openrouter_reasoning_details_and_mistral_quirks_and_stream_options_fallback(tmp_path):
    details = [{"type": "reasoning.encrypted", "data": "enc-xyz", "index": 0}]

    def first_rejects_stream_options(body):
        if "stream_options" in body:
            return ("error", 400, {"error": {"message": "Unknown parameter: stream_options"}})
        return {"reasoning_details": details, "tool_calls": [("bash", {"command": "echo ok"})]}

    def second_checks_mistral_and_details(body):
        assert "stream_options" not in body
        msgs = body["messages"]
        assistant = next(m for m in msgs if m["role"] == "assistant" and m.get("tool_calls"))
        tid = assistant["tool_calls"][0]["id"]
        assert len(tid) == 9 and tid.isalnum()                        # Mistral requires 9-char alphanumeric IDs
        assert assistant.get("reasoning_details") == details          # OpenRouter encrypted reasoning preserved
        tool_idx = next(i for i, m in enumerate(msgs) if m["role"] == "tool")
        assert msgs[tool_idx]["tool_call_id"] == tid
        assert msgs[tool_idx + 1]["role"] == "assistant"              # Mistral forbids user directly after tool
        return {"content": "mistral ok"}

    srv = FakeChat([first_rejects_stream_options, first_rejects_stream_options, second_checks_mistral_and_details],
                   usage={"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.00125})
    try:
        h = chat_session(tmp_path, srv.url, model="mistralai/devstral-2512")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    m = meta(h)
    assert m["finish_summary"] == "mistral ok" and len(srv.requests) == 3
    assert m["cost_known"] is True and m["cost_usd"] == 0.0025


def test_vendor_request_fields_and_thinking_switches():
    p = providers.Chat()

    class Stub:
        prompt = "sys"
        tools = []
        items = [{"role": "user", "content": "hi"},
                 {"role": "assistant", "content": "", "tool_calls": [
                     {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": "c1", "content": "ok"}]

        def __init__(self, api_base, model, effort="medium"):
            self.cfg = {"api_base": api_base, "model": model, "reasoning_effort": effort, "send_reasoning": "auto"}

    ds = p.body(Stub("https://api.deepseek.com/v1", "deepseek-v4-pro", "medium"))
    assert ds["thinking"] == {"type": "enabled"} and ds["reasoning_effort"] == "medium"
    assert ds["messages"][2]["reasoning_content"] == ""

    k3 = p.body(Stub("https://api.moonshot.cn/v1", "kimi-k3.1-pro", "max"))
    assert k3["reasoning_effort"] == "max" and "thinking" not in k3 and k3["messages"][2]["reasoning_content"] == ""
    k27 = p.body(Stub("https://api.moonshot.ai/v1", "kimi-k2.7-code", "none"))
    assert k27["thinking"] == {"type": "enabled"}
    k26 = p.body(Stub("https://api.moonshot.ai/v1", "kimi-k2.6", "none"))
    assert k26["thinking"] == {"type": "disabled"}

    mm3 = p.body(Stub("https://api.minimax.cn/v1", "MiniMax-M3", "high"))
    assert mm3["thinking"] == {"type": "adaptive"}
    mm3_off = p.body(Stub("https://api.minimax.io/v1", "MiniMax-M3", "none"))
    assert mm3_off["thinking"] == {"type": "disabled"}
    mm31 = p.body(Stub("https://api.minimax.io/v1", "MiniMax-M3.1-Flash", "none"))
    assert "thinking" not in mm31 and "reasoning_effort" not in mm31

    qw = p.body(Stub("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-max", "high"))
    assert qw["enable_thinking"] is True and qw["reasoning_effort"] == "high"
    qw_off = p.body(Stub("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen3.8-max", "none"))
    assert qw_off["enable_thinking"] is False and "reasoning_effort" not in qw_off

    glm53 = p.body(Stub("https://open.bigmodel.cn/api/paas/v4", "glm-5.3", "low"))
    assert glm53["thinking"] == {"type": "enabled"} and glm53["reasoning_effort"] == "low"
    glm5 = p.body(Stub("https://api.z.ai/api/paas/v4", "glm-5", "none"))
    assert glm5["thinking"] == {"type": "disabled"}

    gem4 = p.body(Stub("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-neon", "xhigh"))
    assert gem4["reasoning_effort"] == "xhigh"
    gem4c = p.body(Stub("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-carbon", "xhigh"))
    assert gem4c["reasoning_effort"] == "xhigh"
    mis4 = p.body(Stub("https://api.mistral.ai/v1", "mistral-large-4", "medium"))
    assert mis4["reasoning_effort"] == "medium"
    groq_oss = p.body(Stub("https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "low"))
    assert groq_oss["reasoning_effort"] == "low"


def test_glm_5_2_and_later_receive_the_reasoning_effort():
    # Z.ai documents reasoning_effort from GLM-5.2; GLM-5.3 and later always think, GLM-5.2 can still turn it off.
    def body(model, effort, host="https://api.z.ai/api/paas/v4"):
        return providers.Chat().body(_glm_stub(host, model, effort))

    for model in ("glm-5.4", "glm-5.3-flash", "glm-5.3", "glm-6"):
        on = body(model, "high", "https://open.bigmodel.cn/api/paas/v4")
        assert on["thinking"] == {"type": "enabled"} and on["reasoning_effort"] == "high"
        off = body(model, "none")
        assert off["thinking"] == {"type": "enabled"} and "reasoning_effort" not in off
    glm52 = body("glm-5.2", "max")
    assert glm52["thinking"] == {"type": "enabled"} and glm52["reasoning_effort"] == "max"
    glm52_off = body("glm-5.2", "none")
    assert glm52_off["thinking"] == {"type": "disabled"} and "reasoning_effort" not in glm52_off
    for model in ("glm-5.1", "glm-5", "glm-4.7"):
        older = body(model, "high")
        assert older["thinking"] == {"type": "enabled"} and "reasoning_effort" not in older


def _glm_stub(api_base, model, effort):
    class Stub:
        cfg = {"api_base": api_base, "model": model, "reasoning_effort": effort, "send_reasoning": "auto"}
        prompt = "sys"
        tools: list = []
        items = [{"role": "user", "content": "hi"}]
    return Stub()


def test_the_gateway_setting_sends_every_model_through_chat_completions(tmp_path):
    session.save_setting("gateway", {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GW_KEY"})
    session.save_setting("model", "gw-gpt-6-astra")
    gpt = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert (gpt["provider"], gpt["api_base"], gpt["api_key_env"], gpt["auth"]) == (
        "openai-chat", "http://127.0.0.1:4000/v1", "GW_KEY", "api_key")
    session.save_setting("gateway", {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GW_KEY",
                                     "accounts": {"gw-": "team-a"}})
    pinned = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert pinned["model"] == "gw-gpt-6-astra" and pinned["accounts"] == {"gw-": "team-a"}


def test_cancel_cuts_urllib_during_ttft_before_headers_arrive(tmp_path, monkeypatch):
    """Clicking Stop while a model is still thinking (before HTTP response headers arrive) must abort at once."""
    import http.server
    import threading
    import time

    arrived = threading.Event()
    release = threading.Event()

    class SlowHeaderHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            arrived.set()
            release.wait(30)
            try:
                self.send_response(200)
                self.end_headers()
            except OSError:
                pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHeaderHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("NURI_API_KEY", "test-key")

    try:
        # urllib (_post / Chat Completions) blocked before response headers arrive
        chat_dir = tmp_path / "chat"
        chat_dir.mkdir()
        h_chat = chat_session(chat_dir, f"http://127.0.0.1:{port}/v1", model="gpt-5.4")
        mod = load_runtime(h_chat)
        ag_chat = mod.Agent(h_chat)
        ag_chat.start()

        def cancel_when_arrived(agent):
            assert arrived.wait(5), "request never reached server"
            agent.cancel()

        t = threading.Thread(target=cancel_when_arrived, args=(ag_chat,), daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(mod.Cancelled):
            ag_chat.submit("think for a long time")
        assert time.monotonic() - t0 < 2.0
        t.join(2)
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()


def test_cancel_cuts_a_request_whose_answer_never_comes(tmp_path, monkeypatch):
    """Cancel while the service has taken the request and answers nothing must raise Cancelled at once."""
    import socket as _socket
    import threading
    import time

    arrived = threading.Event()
    release = threading.Event()
    listener = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(2)
    port = listener.getsockname()[1]

    def accept_and_stall():
        try:
            conn, _ = listener.accept()
            conn.recv(4096)
            arrived.set()
            release.wait(30)
            conn.close()
        except OSError:
            pass

    threading.Thread(target=accept_and_stall, daemon=True).start()
    monkeypatch.setenv("NURI_API_KEY", "test-key")
    try:
        d = tmp_path / "ws"
        d.mkdir()
        (d / "config.json").write_text(json.dumps({
            "model": "gpt-6-astra", "provider": "openai-chat", "api_base": f"http://127.0.0.1:{port}/v1",
            "auth": "api_key", "workdir": str(tmp_path),
        }))
        (d / "prompt.md").write_text("You are a test agent.\n")
        mod = load_runtime(d)
        ag = mod.Agent(d)
        ag.start()

        def cancel_soon():
            assert arrived.wait(5), "the request never reached the service"
            ag.cancel()

        t = threading.Thread(target=cancel_soon, daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(mod.Cancelled):
            ag.submit("hello")
        assert time.monotonic() - t0 < 2.0
        t.join(2)
    finally:
        release.set()
        listener.close()


def test_a_tool_result_written_as_content_parts_goes_out_as_a_string():
    # A model may keep a tool result as content parts; a gateway that wants a string refuses it with HTTP 422.
    chat = providers.Chat()
    parts = [{"type": "input_text", "text": "README.md"}, {"type": "output_text", "text": " done"}]
    items = [
        {"role": "user", "content": [{"type": "input_text", "text": "list files"}]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": parts},
        {"role": "user", "content": [{"type": "input_text", "text": "thanks"}]},
    ]
    agent = SimpleNamespace(cfg={"api_base": "https://gateway.example/v1", "model": "m", "send_reasoning": "auto"},
                            prompt="sys", items=items, tools=[])
    sent = [m for m in chat.body(agent)["messages"] if m["role"] == "tool"]
    assert sent == [{"role": "tool", "tool_call_id": "call_1", "content": "README.md done"}]
    assert items[2]["content"] == parts                      # the transcript is not rewritten


def test_a_tool_result_that_is_already_a_string_goes_out_unchanged():
    chat = providers.Chat()
    items = [{"role": "tool", "tool_call_id": "call_1", "content": "README.md"}]
    agent = SimpleNamespace(cfg={"api_base": "https://gateway.example/v1", "model": "m", "send_reasoning": "auto"},
                            prompt="sys", items=items, tools=[])
    assert [m for m in chat.body(agent)["messages"] if m["role"] == "tool"] == items
