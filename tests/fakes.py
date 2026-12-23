"""Test helpers: a scripted Responses API and a session directory laid out the way container mode uses it."""
from __future__ import annotations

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


def stream_events(resp):
    """The event sequence a streamed Responses call produces for *resp*. The final response.completed carries usage
    but an empty output list, so the client has to assemble the output from response.output_item.done."""
    yield {"type": "response.created", "response": {"id": resp["id"], "status": "in_progress", "output": []}}
    for i, item in enumerate(resp["output"]):
        yield {"type": "response.output_item.added", "output_index": i, "item": {**item, "status": "in_progress"}}
        if item.get("type") == "message":
            for part in item.get("content", []):
                yield {"type": "response.output_text.delta", "output_index": i, "delta": part.get("text", "")}
        yield {"type": "response.output_item.done", "output_index": i, "item": item}
    yield {"type": "response.completed", "response": {**resp, "output": []}}


def send_sse(handler, events, content_type="text/event-stream"):
    handler.send_response(200)
    if content_type:                      # the ChatGPT sign-in route sends no Content-Type at all
        handler.send_header("Content-Type", content_type)
    handler.end_headers()
    for ev in events:
        handler.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
    handler.wfile.flush()


class FakeResponses:
    """Scripted Responses API: each entry is a list of output items (or a callable returning one) for one request.
    Streams server-sent events when the request asks for it, otherwise returns one JSON response."""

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
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                srv.requests.append(body)
                srv.paths.append(self.path)
                srv.headers.append(dict(self.headers))
                k = len(srv.requests) - 1
                if k >= len(srv.script):
                    output = [say("script exhausted")]
                else:
                    output = srv.script[k](body) if callable(srv.script[k]) else srv.script[k]
                output = [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}] + list(output)
                resp = {"id": f"resp{k}", "status": "completed", "model": "fake", "output": output,
                        "usage": {"input_tokens": 1000 + k, "input_tokens_details": {"cached_tokens": 900},
                                  "output_tokens": 50, "output_tokens_details": {"reasoning_tokens": 20}}}
                if body.get("stream"):
                    send_sse(self, stream_events(resp))
                else:
                    send_json(self, 200, resp)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                         daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def call(name, k, **args):
    return {"type": "function_call", "id": f"fc_{name}_{k}", "call_id": f"call_{name}_{k}", "name": name,
            "arguments": json.dumps(args)}


def say(text):
    return {"type": "message", "id": "msg1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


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


def expected_prompt(h: Path, image_part: str = "an input_image part") -> str:
    return PROMPT.read_text().replace("{transcript_path}", str(h / "transcript.json")).replace("{image_part}", image_part)


def transcript(h: Path):
    return json.loads((h / "transcript.json").read_text())["items"]


def meta(h: Path):
    return json.loads((h / ".state" / "meta.json").read_text())


def developer_texts(items):
    return [c.get("text", "") for i in items if i.get("role") == "developer" for c in i["content"]]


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
