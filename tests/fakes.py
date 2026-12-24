"""Test helpers: a scripted OpenAI-compatible chat service standing in for the router, and a session directory laid
out the way container mode uses it."""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# shutdown() waits for this poll; idle fake servers must not add half a second to each test.
SERVER_POLL_INTERVAL = 0.02

PKG = Path(__file__).resolve().parents[1] / "src" / "freehand"
RUNTIME = PKG / "runtime"
PROMPT = PKG / "prompt.md"
TEST_PRICING = {"input": 1e-5, "cached_input": 1e-6, "output": 5e-5}
# Tiny valid images in every format the transcript accepts, independent of the terminal image decoder.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEElEQVR42mP8z4AATAxEcQAz0QEH0oWRNwAAAABJRU5ErkJggg==")
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0"
    "Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjL/wAARCAAEAAQDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAb/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFQEBAQAAAAAA"
    "AAAAAAAAAAAABgf/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCLAGVxf//Z")
GIF = base64.b64decode(
    "R0lGODdhBAAEAIEAAP8AAAAAAAAAAAAAACwAAAAABAAEAAAICQABCBxIsCCAgAA7")
WEBP = base64.b64decode(
    "UklGRjwAAABXRUJQVlA4IDAAAADQAQCdASoEAAQAAUAmJaACdLoB+AADsAD+8ut//NgVzXPv9//S4P0uD9Lg/9KQAAA=")


def stand_in_editor(tmp_path: Path, body: str = "") -> str:
    """A $VISUAL that runs *body* (Python; `path` is the file it was given) where a person's editor would open: a
    script for the test's own Python."""
    script = tmp_path / f"editor-{len(list(tmp_path.glob('editor-*.py')))}.py"
    script.write_text("import sys\npath = sys.argv[-1]\n" + body + "\n", encoding="utf-8")
    return f'"{sys.executable}" "{script}"'



def load_runtime(session: Path):
    os.environ["FREEHAND_SESSION"] = str(session)
    spec = importlib.util.spec_from_file_location("freehand_runtime_under_test", RUNTIME / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["freehand_runtime_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def send_json(handler, status, payload, headers=None):
    data = json.dumps(payload).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    for k, v in (headers or {}).items():
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(data)


def send_chunks(handler, chunks, content_type="text/event-stream"):
    """Write chat chunks as server-sent events. A str among *chunks* (such as "[DONE]") is sent as it is."""
    handler.send_response(200)
    if content_type:                      # a service may send no Content-Type header at all
        handler.send_header("Content-Type", content_type)
    handler.end_headers()
    for chunk in chunks:
        data = chunk if isinstance(chunk, str) else json.dumps(chunk)
        handler.wfile.write(f"data: {data}\n\n".encode())
    handler.wfile.flush()


def usage_chunk(k: int) -> dict:
    """The usage of the k-th reply: 1000 + k prompt tokens (900 of them cached), 50 completion tokens."""
    return {"model": "fake", "choices": [], "usage": {
        "prompt_tokens": 1000 + k, "prompt_tokens_details": {"cached_tokens": 900},
        "completion_tokens": 50, "completion_tokens_details": {"reasoning_tokens": 20}}}


def chat_chunks(reply: list[dict]) -> list[dict]:
    """The chunks a chat service streams for *reply* (assistant messages from say() and call()); the usage chunk and
    "[DONE]" follow them (see FakeRouter)."""
    chunks, n = [], 0
    for item in reply:
        content = item.get("content")
        delta = {}
        if content:
            delta["content"] = content if isinstance(content, str) else "".join(p.get("text", "") for p in content)
        if item.get("reasoning_content"):
            delta["reasoning_content"] = item["reasoning_content"]
        if delta:
            chunks.append({"model": "fake", "choices": [{"index": 0, "delta": {"role": "assistant", **delta}}]})
        for tc in item.get("tool_calls") or []:
            arguments = tc["function"]["arguments"]
            cut = len(arguments) // 2
            chunks.append({"model": "fake", "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": n, "id": tc["id"], "type": "function", **{
                    k: v for k, v in tc.items() if k not in ("id", "type", "function", "index")},
                "function": {"name": tc["function"]["name"], "arguments": arguments[:cut]}}]}}]})
            chunks.append({"model": "fake", "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": n, "function": {"arguments": arguments[cut:]}}]}}]})
            n += 1
    chunks.append({"model": "fake", "choices": [{"index": 0, "delta": {},
                                                 "finish_reason": "tool_calls" if n else "stop"}]})
    return chunks


def reply_chunks(reply: list[dict], k: int = 0) -> list:
    """What a chat service streams for one scripted *reply*: its chunks, the usage chunk, then "[DONE]"."""
    return [*chat_chunks(reply), usage_chunk(k), "[DONE]"]


def completion(reply: list[dict], k: int) -> dict:
    """The same *reply* as one JSON completion, for a request that did not ask for a stream."""
    message: dict = {"role": "assistant", "content": ""}
    for item in reply:
        content = item.get("content")
        if content:
            message["content"] += content if isinstance(content, str) else "".join(p.get("text", "") for p in content)
        if item.get("reasoning_content"):
            message["reasoning_content"] = item["reasoning_content"]
        message.setdefault("tool_calls", []).extend(item.get("tool_calls") or [])
    return {"id": f"chatcmpl-{k}", "model": "fake", "usage": usage_chunk(k)["usage"], "choices": [
        {"index": 0, "message": message, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}]}


class FakeRouter:
    """Scripted OpenAI-compatible chat service standing in for the router: each entry is a list of assistant messages
    (or a callable returning one) that one reply is assembled from. Streams chunks when the request asks for it,
    otherwise returns one JSON completion. `requests` holds each request body as it was sent."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[dict] = []
        self.paths: list[str] = []
        self.headers: list[dict] = []
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                srv.requests.append(body)
                srv.paths.append(self.path)
                srv.headers.append(dict(self.headers))
                k = len(srv.requests) - 1
                entry = srv.script[k] if k < len(srv.script) else [say("script exhausted")]
                reply = entry(body) if callable(entry) else entry
                if body.get("stream"):
                    send_chunks(self, reply_chunks(reply, k))
                else:
                    send_json(self, 200, completion(reply, k))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                         daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def call(name, k, **args):
    """A reply's tool call. In a transcript it is the assistant message the reply becomes."""
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"call_{name}_{k}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def say(text):
    """A reply's text. In a transcript it is the assistant message the reply becomes."""
    return {"role": "assistant", "content": text}


def make_session(tmp_path: Path, url: str, **config) -> Path:
    """A session dir as container mode lays it out: src/ (the runtime), prompt.md, task.md, config.json."""
    h = tmp_path / "session"
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    shutil.copytree(RUNTIME, h / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(PROMPT, h / "prompt.md")
    (h / "task.md").write_text("Create hello.txt containing hello.\n")
    cfg = {"api_base": url, "model": "fake", "workdir": str(work), "bash_timeout_s": 20,
           "api_key_env": None, "pricing_per_token": TEST_PRICING}
    cfg.update(config)
    (h / "config.json").write_text(json.dumps(cfg))
    return h


def run_runner(h: Path, timeout=120) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(h / "src" / "run.sh")], env={**os.environ, "FREEHAND_SESSION": str(h)},
                          capture_output=True, text=True, timeout=timeout)


def expected_prompt(h: Path, image_part: str = "an image_url part") -> str:
    return PROMPT.read_text().replace("{transcript_path}", str(h / "transcript.json")).replace("{image_part}", image_part)


def tool_outputs(items: list[dict]) -> list[str]:
    """The text of every tool result among transcript items or a request's messages, in order."""
    return [i["content"] for i in items if i.get("role") == "tool"]


def tool_names(body: dict) -> list[str]:
    """The names of the tools a request body offers."""
    return [t["function"]["name"] for t in body["tools"]]


def transcript(h: Path):
    return json.loads((h / "transcript.json").read_text())["items"]


def meta(h: Path):
    return json.loads((h / ".state" / "meta.json").read_text())


def harness_notes(items: list[dict]) -> list[str]:
    """The harness notes among transcript items or a request's messages, in order: user messages whose text starts
    with "[harness]"."""
    return [i["content"] for i in items
            if i.get("role") == "user" and str(i.get("content")).startswith("[harness]")]


class FakeModelList:
    """A service's GET /v1/models: an OpenAI-style list ("models") with one entry that carries no window."""

    def __init__(self, models=None):
        self.models = models or [{"slug": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "visibility": "list"}]
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    send_json(self, 200, {"models": srv.models})
                else:
                    send_json(self, 404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                         daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def user_texts(items: list[dict]) -> list[str]:
    """What the person (and the harness's context block) sent: the text of the user messages that are not harness
    notes, in order."""
    return [i["content"] for i in items if i.get("role") == "user" and not str(i.get("content")).startswith("[harness]")]
