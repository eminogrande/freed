"""Every model picker shares safe errors and short, offline discovery requests."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from freehand import cli, connections, session
from freehand.runtime import auth
from repl_driver import Driver, wait_until
PRIVATE = "fixture-private-response"


@pytest.fixture
def model_service():
    release = threading.Event()
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            self.server.arrived.append(time.monotonic())
            if self.server.silent:
                release.wait(15)
                return
            data = json.dumps({"type": "error", "error": {
                "type": "authentication_error", "message": PRIVATE}}).encode()
            self.send_response(self.server.status, PRIVATE)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.status = 401
    server.silent = False
    server.arrived = []
    server.base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert all(path.startswith("/v1/models") for path in paths), paths


def configure(service, provider="anthropic"):
    base = service.base if provider == "anthropic" else service.base + "/v1"
    return connections.mutate({"name": "Discovery fixture", "default": True, "key": "fixture-only",
                               "config": {"provider": provider, "api_base": base, "auth": "api_key",
                                          "model": "fixture-model"}})["id"]


def command():
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    return subprocess.run([sys.executable, "-m", "freehand", "models"],
                          capture_output=True, text=True, env=env, timeout=12)


@pytest.mark.parametrize("provider", ["anthropic", "openai-chat"])
@pytest.mark.parametrize("status,code,detail", [(401, "unauthorized", "401"),
                                              (404, "unsupported", "manually"),
                                              (405, "unsupported", "manually")])
def test_api_and_cli_use_settings_safe_errors(model_service, provider, status, code, detail):
    model_service.status = status
    configure(model_service, provider)
    before = session.settings_path().read_bytes()
    result = command()
    assert result.returncode == 1 and not result.stdout
    assert detail in result.stderr and PRIVATE not in result.stderr
    assert session.settings_path().read_bytes() == before


@pytest.mark.parametrize("error", [LookupError(PRIVATE), KeyError(PRIVATE), RuntimeError(PRIVATE),
                                  TimeoutError(PRIVATE), auth.AuthError(PRIVATE)])
def test_untrusted_exception_text_never_reaches_the_command_line(monkeypatch, capsys, error):
    connections.mutate({"name": "Fixture", "default": True, "config": {"provider": "anthropic", "auth": "api_key"}})

    def fail(*args):
        raise error

    monkeypatch.setattr(auth, "list_models", fail)
    assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 1
    assert PRIVATE not in capsys.readouterr().err


def test_missing_anthropic_key_keeps_freehands_own_guidance(monkeypatch, capsys):
    variable = "FREEHAND_FIXTURE_MISSING_MODEL_KEY"
    monkeypatch.delenv(variable, raising=False)
    connections.mutate({"name": "Fixture", "default": True, "config": {
        "provider": "anthropic", "auth": "api_key"}})
    assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 1
    assert "freehand login anthropic" in capsys.readouterr().err
    connections.mutate({"name": "Custom", "default": True, "config": {
        "provider": "anthropic", "auth": "api_key", "api_key_env": variable,
        "api_base": "https://anthropic.example/v1"}})
    assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 1
    assert variable in capsys.readouterr().err


def test_terminal_picker_uses_safe_error(model_service):
    configure(model_service)
    driver = Driver(session.create(Path.cwd(), interactive=True), Path.cwd())
    try:
        driver.send("/model\r")
        wait_until(lambda: "Authentication failed (HTTP 401)" in driver.out,
                   timeout=15, what="safe model discovery error")
        driver.wait_idle()
        assert PRIVATE not in driver.out
    finally:
        driver.quit()


def test_the_models_command_bounds_its_model_requests(monkeypatch, capsys):
    session.write_settings({"provider": "openai-responses", "auth": "api_key"})
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only")
    calls = []

    def record(name, original, result):
        def wrapped(*args, **kwargs):
            bound = inspect.signature(original).bind(*args, **kwargs)
            bound.apply_defaults()
            calls.append((name, bound.arguments["timeout"]))
            return result
        return wrapped

    monkeypatch.setattr(auth, "list_models", record("list", auth.list_models, []))
    monkeypatch.setattr(session, "refresh_models", record("metadata", session.refresh_models, []))
    assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 0
    assert calls == [("list", 5)]
    assert not capsys.readouterr().err


@pytest.mark.parametrize("provider", ["anthropic", "openai-chat"])
def test_cli_times_out_without_retrying_a_silent_service(model_service, provider):
    configure(model_service, provider)
    model_service.silent = True
    result = command()
    # Counted from the request's arrival: starting Python and importing an SDK takes seconds on a busy machine.
    waited = time.monotonic() - model_service.arrived[0]
    assert len(model_service.arrived) == 1 and 4 <= waited < 10, (model_service.arrived, waited)
    assert result.returncode == 1 and not result.stdout
    assert result.stderr.strip() == "Connection check timed out. Try again later."
