"""OpenAI-compatible Chat Completions with editable messages and normalized token usage."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterator

try:                                   # imported as freehand.runtime.providers
    from . import auth as _auth, imagefiles, osutil as _osutil
except ImportError:                    # run as a script (container mode)
    import auth as _auth  # noqa: E402
    import imagefiles  # noqa: E402
    import osutil as _osutil  # noqa: E402

CHAT = "openai-chat"


class StreamFailure(Exception):
    """The stream reported a failure (`response.failed` or an `error` event) after the HTTP 200."""

    def __init__(self, code: str | None, body: str, retry_after: float | None = None):
        super().__init__(f"{code or 'error'}: {body[:2000]}")
        self.code = code
        self.body = body
        self.retry_after = retry_after
        if retry_after is None:
            try:
                data = json.loads(body)
                error = data.get("error") or data
                self.retry_after = _retry_after({"Retry-After": float(error["retry_after_ms"]) / 1000})
            except (ValueError, TypeError, KeyError, AttributeError):
                pass


class StreamInterrupted(Exception):
    """The stream ended before its final event; the request did not succeed."""


class StreamStalled(TimeoutError):
    """The connection stayed alive on keep-alives, but no part of the reply came within the idle limit."""


def iter_sse(lines: Any) -> Iterator[tuple[str | None, str]]:
    """(event, data) pairs from a server-sent-events byte stream."""
    event: str | None = None
    data: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


def check_json_reply(data: Any, complete: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """A non-streamed reply that came with HTTP 200. Some services (gateways, compatible APIs) report failures in a
    200 body, or a connection cut short leaves a body that parses but is not a finished response: an "error" body is
    a StreamFailure, anything *complete* does not accept a StreamInterrupted, so the call is retried rather than a
    partial reply kept in the transcript."""
    if not isinstance(data, dict):
        raise StreamInterrupted(f"the API returned {type(data).__name__} instead of a response object")
    if data.get("error"):
        err = data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])}
        raise StreamFailure(err.get("code") or err.get("type"), json.dumps({"error": err}))
    if not complete(data):
        raise StreamInterrupted("the API returned an unfinished response: " + json.dumps(data)[:500])
    return data


_REDIRECT_ERROR = "The API returned a redirect. Configure the final API address instead."


class HTTPStatusError(Exception):
    """An API answered with an error status. call_model turns it into a ModelError and decides on retries."""

    def __init__(self, status: int, body: str, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status}")
        self.status, self.body, self.retry_after = status, body, retry_after


def _retry_after(headers: Any) -> float | None:
    raw = headers.get("Retry-After") if headers else None
    if raw is None and headers:
        raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        try:
            seconds = parsedate_to_datetime(str(raw)).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


def response_timeout(agent: Any) -> float:
    value = agent.cfg.get("stream_idle_timeout_ms")
    return max(0.001, float(300000 if value is None else value) / 1000)


# A model can be quiet for minutes while the service shows it is alive: Claude thinking with the thinking text omitted
# sends nothing but pings until the block is signed, and a long tool argument is held back until it is whole. So a
# connection with keep-alives gets several times the silent one's limit, enough for any reply, but not forever.
KEEPALIVE_GRACE = 4


def stall_timeout(agent: Any) -> float:
    """Seconds a stream may carry keep-alives without any part of the reply."""
    return response_timeout(agent) * KEEPALIVE_GRACE


image_mime = imagefiles.image_mime


def _text(parts: Any) -> str:
    if isinstance(parts, str):
        return parts
    return "".join(p.get("text", "") for p in parts or [] if isinstance(p, dict) and p.get("type") in ("text", "output_text"))


IMAGE_REMOVED = "[harness] an attached image was removed because the API rejected it as invalid image data]"


def _abort_socket(sock: Any) -> None:
    """Wake a thread blocked in connect/handshake/recv without waiting for a socket timeout."""
    _osutil.abort_socket(sock)


class _SocketTracker:
    """Tracks live sockets of one in-flight call so cancel() cuts it even before response headers arrive."""

    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self._lock = threading.Lock()
        self._socks: list[Any] = []
        self._aborted = False

    def track(self, sock: Any) -> Any:
        if sock is None:
            return sock
        with self._lock:
            if self._aborted or (hasattr(self.agent, "_cancel") and self.agent._cancel.is_set()):
                _abort_socket(sock)
                raise OSError("cancelled")
            self._socks.append(sock)
        return sock

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            live = list(self._socks)
        for sock in live:
            _abort_socket(sock)

    def __enter__(self) -> _SocketTracker:
        setter = getattr(self.agent, "_set_abort", None)
        if setter is not None:
            setter(self.abort)
        return self

    def __exit__(self, *_: Any) -> None:
        setter = getattr(self.agent, "_set_abort", None)
        if setter is not None:
            setter(None)


_KEEPALIVE_DATA = re.compile(rb'data:\s*\{\s*"type"\s*:\s*"(?:ping|keepalive)"')


class _StallWatch:
    """The idle limit of a stream, counted in reply data rather than in bytes.

    The socket timeout is reset by anything that arrives, and a service (or a proxy in front of it) that has stopped
    producing a reply can go on sending keep-alives for hours: SSE comments, ping events, WebSocket pings. The call
    then neither fails nor is retried, and the session waits until the person stops it. data() is called for what
    belongs to the reply; once none has come for *limit* seconds (stall_timeout) the call's sockets are cut, and
    what the blocked read then reports becomes the timeout a silent connection would have raised."""

    def __init__(self, tracker: _SocketTracker, limit: float) -> None:
        self._tracker, self._limit = tracker, limit
        self._seen = time.monotonic()
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.fired = False

    def data(self) -> None:
        self._seen = time.monotonic()

    def lines(self, lines: Any) -> Iterator[bytes]:
        """The lines of an SSE body, counting as data the `data:` lines of everything but a ping or keepalive event."""
        for raw in lines:
            if raw.startswith(b"data:") and not _KEEPALIVE_DATA.match(raw):
                self.data()
            yield raw
        self.ended()

    def ended(self) -> None:
        """The stream ended without an error: a socket cut here can read as a clean end of the body."""
        if self.fired:
            raise self.error()

    def error(self) -> StreamStalled:
        return StreamStalled(f"only keep-alives and no reply data for {self._limit:g} s")

    def _run(self) -> None:
        while True:
            left = self._seen + self._limit - time.monotonic()
            if left > 0:
                if self._done.wait(left):
                    return
                continue
            with self._lock:                     # not after the call is over: its sockets are no longer ours to cut
                if self._done.is_set():
                    return
                self.fired = True
            self._tracker.abort()
            return

    def start(self) -> _StallWatch:
        self.data()
        threading.Thread(target=self._run, name="stream-stall-watch", daemon=True).start()
        return self

    def stop(self) -> None:
        with self._lock:
            self._done.set()

    def __enter__(self) -> _StallWatch:
        return self.start()

    def __exit__(self, _kind: Any, exc: Any, _tb: Any) -> None:
        self.stop()
        # A failure the service reported is kept; anything else after the cut is the cut itself.
        if self.fired and isinstance(exc, Exception) and not isinstance(exc, (StreamFailure, HTTPStatusError)):
            raise self.error() from None


def _abortable_opener(tracker: _SocketTracker) -> urllib.request.OpenerDirector:
    return _auth.api_opener(track=tracker.track, check_cancel=getattr(tracker.agent, "_check_cancel", None))


def _post(agent: Any, url: str, headers: dict[str, str], body: dict[str, Any], read_stream: Any) -> dict[str, Any]:
    """POST a JSON body; read a stream when one was asked for, else JSON."""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers=headers)
    if not req.has_header("User-agent"):
        req.add_header("User-Agent", agent.user_agent)
    try:
        with _SocketTracker(agent) as tracker:
            with _abortable_opener(tracker).open(req, timeout=response_timeout(agent)) as resp:
                agent._response_started = True
                agent._resp = resp
                try:
                    ctype = resp.headers.get("Content-Type") or ""
                    if "event-stream" in ctype or (body.get("stream") and "json" not in ctype):
                        try:
                            with _StallWatch(tracker, stall_timeout(agent)) as watch:
                                return read_stream(watch.lines(resp))
                        except StreamFailure as exc:
                            if exc.retry_after is None:
                                exc.retry_after = _retry_after(resp.headers)
                            raise
                    return json.loads(resp.read().decode("utf-8"))
                finally:
                    agent._resp = None
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            exc.close()
            raise HTTPStatusError(exc.code, _REDIRECT_ERROR) from None
        raise HTTPStatusError(exc.code, exc.read().decode("utf-8", "replace"), _retry_after(exc.headers)) from None


# ----------------------------------------------------------------------------------------------------------------- #
_INTERLEAVED_HOSTS = ("deepseek.com", "moonshot.ai", "moonshot.cn", "kimi.ai", "kimi.com", "bigmodel.cn", "z.ai",
                      "minimax.io", "minimax.cn", "minimaxi.com", "aliyuncs.com", "qwencloud.com")
_INTERLEAVED_RE = re.compile(
    r"^(?:deepseek-(?:reasoner|r\d|v3\.2|v[4-9]|flash)|kimi-k[2-9]|glm-(?:4\.[5-9]|[5-9])|"
    r"minimax-m[2-9]|qwen[3-9]|qwq)", re.I)
_MISTRAL_MODELS = ("mistral", "codestral", "devstral", "ministral", "pixtral")


def _chat_target(api_base: Any, model: Any) -> tuple[str, str, str]:
    host = (urllib.parse.urlparse(str(api_base or "")).hostname or "").lower()
    raw = str(model or "").lower()
    slug = raw.rsplit("/", 1)[-1].split("@", 1)[0]
    return host, raw, slug


def _chat_sends_reasoning(setting: Any, host: str, slug: str, items: list[dict[str, Any]]) -> tuple[bool, bool]:
    """(send_reasoning, fill_empty_on_tool_calls). DeepSeek, Moonshot/Kimi, Z.ai/GLM, MiniMax and Qwen expect earlier
    `reasoning_content` back during tool-call turns (DeepSeek and Kimi reject a missing field with HTTP 400); OpenRouter
    verifies `reasoning_details`. Generic compatible servers often reject unknown fields on assistant messages."""
    interleaved = (any(host.endswith(h) for h in _INTERLEAVED_HOSTS)
                   or bool(_INTERLEAVED_RE.match(slug))
                   or any(isinstance(i, dict) and i.get("reasoning_details") for i in items))
    fill_empty = (any(host.endswith(h) for h in ("deepseek.com", "moonshot.ai", "moonshot.cn", "kimi.ai", "kimi.com",
                                                 "bigmodel.cn", "z.ai"))
                  or bool(re.match(r"^(?:deepseek-(?:reasoner|r\d|v[4-9])|kimi-k[2-9]|glm-)", slug)))
    if setting in (True, "on", "true", "always"):
        return True, fill_empty
    if setting in (False, "off", "false", "never"):
        return False, False
    return interleaved or "openrouter.ai" in host, fill_empty


def _chat_effort(effort: Any, host: str, slug: str) -> dict[str, Any]:
    """Use the provider's field names without changing effort levels. `request_extra` overrides these fields."""
    if not effort:
        return {}
    eff = str(effort)
    off = eff in ("none", "off")
    if "openrouter.ai" in host:
        return {"reasoning": {"effort": "none" if off else eff}}
    if host.endswith(".mistral.ai") and slug.startswith("deepseek-v4"):
        # Hosted DeepSeek takes Mistral's effort field, not the native DeepSeek thinking toggle.
        return {"reasoning_effort": "none" if off else eff}
    if host.endswith("deepseek.com") or slug.startswith(("deepseek-reasoner", "deepseek-v3.2", "deepseek-v4")):
        if off:
            return {"thinking": {"type": "disabled"}}
        out: dict[str, Any] = {"thinking": {"type": "enabled"}}
        if slug.startswith(("deepseek-v4", "deepseek-flash")):
            out["reasoning_effort"] = eff
        return out
    if host.endswith(("moonshot.ai", "moonshot.cn", "kimi.ai", "kimi.com")) or slug.startswith(("kimi-k2", "kimi-k3")):
        if slug.startswith("kimi-k3"):
            return {} if off else {"reasoning_effort": eff}
        if slug.startswith("kimi-k2.7"):
            return {"thinking": {"type": "enabled"}}
        if slug.startswith(("kimi-k2.5", "kimi-k2.6")):
            return {"thinking": {"type": "disabled" if off else "enabled"}}
        return {}
    if host.endswith(("bigmodel.cn", "z.ai")) or slug.startswith(("glm-4.5", "glm-4.6", "glm-4.7", "glm-5")):
        if re.match(r"glm-(?:5\.[3-9]|[6-9])", slug):     # GLM-5.3 and later always think; disabled -> error
            return {"thinking": {"type": "enabled"}} if off else {"thinking": {"type": "enabled"},
                                                                  "reasoning_effort": eff}
        if slug.startswith("glm-5.2") and not off:
            return {"thinking": {"type": "enabled"}, "reasoning_effort": eff}
        return {"thinking": {"type": "disabled" if off else "enabled"}}
    if slug == "minimax-m4" and host in ("api.minimax.io", "api.minimax.cn", "api.minimaxi.com"):
        # M4 always reasons adaptively; off/none are not valid effort values.
        return {"reasoning_effort": eff} if eff in ("low", "medium", "high", "xhigh", "max") else {}
    if host.endswith(("minimax.io", "minimax.cn", "minimaxi.com")) or slug.startswith(("minimax-m2", "minimax-m3")):
        if slug.startswith("minimax-m3.1"):                # always thinks, low to max; disabled/none -> 400
            return {} if off else {"reasoning_effort": eff}
        if slug.startswith("minimax-m3"):
            return {"thinking": {"type": "disabled" if off else "adaptive"}}
        return {}                                              # MiniMax-M2.x always thinks
    if host.endswith(("aliyuncs.com", "qwencloud.com")):
        if off:
            return {"enable_thinking": False}
        qwen_out: dict[str, Any] = {"enable_thinking": True}
        if slug.startswith(("qwen3.8", "qwen4")):
            qwen_out["reasoning_effort"] = eff
        return qwen_out
    if host.endswith("mistral.ai") or slug.startswith(("mistral-large-4", "mistral-medium-26", "mistral-medium-3")):
        if slug.startswith("mistral-large-4"):
            return {} if off else {"reasoning_effort": eff}
        if slug.startswith(("mistral-medium-26", "mistral-medium-3")):
            return {"reasoning_effort": "none" if off else eff}
        return {}
    if host.endswith("groq.com") and slug.startswith(("gpt-oss", "qwen3")):
        if off:
            return {"reasoning_effort": "none"} if slug.startswith("qwen3") else {}
        return {"reasoning_effort": eff}
    if ("generativelanguage.googleapis.com" in host or slug.startswith(("gemini-2.5", "gemini-3", "gemini-4",
                                                                         "o1", "o3", "o4", "gpt-5", "gpt-6",
                                                                         "grok-3-mini", "grok-4", "qwen3", "qwen4"))):
        if off and "generativelanguage.googleapis.com" in host:
            return {}
        return {"reasoning_effort": eff}
    return {}


def _mistral_id(raw: Any, mapping: dict[str, str]) -> str:
    s = str(raw or "")
    if s in mapping:
        return mapping[s]
    clean = "".join(ch for ch in s if ch.isalnum())
    digest = hashlib.sha256(s.encode("utf-8")).hexdigest()
    cand = (clean[:9] if len(clean) >= 9 else (clean + digest)[:9]) or "call00001"
    used = set(mapping.values())
    while cand in used:
        cand = hashlib.sha256((cand + "x").encode("utf-8")).hexdigest()[:9]
    mapping[s] = cand
    return cand


def _merge_stream_list(acc: list[dict[str, Any]], incoming: Any) -> None:
    """Accumulate streamed indexed dicts (such as OpenRouter `reasoning_details`)."""
    if not isinstance(incoming, list):
        return
    for item in incoming:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if isinstance(idx, int) and 0 <= idx < len(acc) and acc[idx].get("type") == item.get("type"):
            cur = acc[idx]
            for k, v in item.items():
                if k in ("text", "summary", "data", "signature") and isinstance(v, str):
                    cur[k] = str(cur.get(k) or "") + v
                elif v is not None:
                    cur[k] = v
        else:
            acc.append(dict(item))


def _chat_mark_anthropic_cache(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """OpenRouter forwards Anthropic `cache_control` breakpoints on `anthropic/*` models."""
    out = [dict(m) for m in messages]
    targets = [0] + ([len(out) - 1] if len(out) > 1 else [])
    for idx in targets:
        c = out[idx].get("content")
        if isinstance(c, str) and c:
            out[idx] = {**out[idx], "content": [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]}
        elif isinstance(c, list) and c and isinstance(c[-1], dict) and "cache_control" not in c[-1]:
            blocks = list(c)
            blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
            out[idx] = {**out[idx], "content": blocks}
    return out


def deployment(model: Any, accounts: Any) -> str:
    """The name a request carries for *model*. *accounts* (config "accounts") maps a gateway prefix to one account
    behind it; LiteLLM names that deployment <prefix without its dash>/<model>@<account>:
    {"gw-": "team-a"} sends gw-gpt-6-astra as gw/gpt-6-astra@team-a. Everything else (display, price,
    context window) keeps the configured name; a model under no listed prefix goes as it is."""
    name = str(model or "")
    for prefix, account in (accounts or {}).items() if isinstance(accounts, dict) else ():
        if prefix and account and name.startswith(prefix) and len(name) > len(prefix):
            return f"{prefix.rstrip('-')}/{name[len(prefix):]}@{account}"
    return name


def _plain(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(str(p.get("text") or "") for p in content or []
                   if isinstance(p, dict) and p.get("type") in ("text", "input_text", "output_text"))


class Chat:
    """OpenAI-compatible Chat Completions (OpenRouter, Gemini, DeepSeek, Kimi, Qwen, vLLM, Ollama, ...). The transcript
    is the `messages` list without the system message, which comes from prompt.md."""

    name = CHAT
    api_base = "https://auto.paymentrequired.com/v1"
    api_key_env = "NURI_API_KEY"
    image_part = "an image_url part"

    @staticmethod
    def valid_image_source(source: Any) -> bool:
        """Check the source schema, not the payload: existing API-native images must keep their bytes and URLs."""
        if not isinstance(source, dict):
            return False
        if source.get("type") == "url":
            return isinstance(source.get("url"), str) and bool(source["url"])
        return (source.get("type") == "base64"
                and source.get("media_type") in ("image/png", "image/jpeg", "image/gif", "image/webp")
                and isinstance(source.get("data"), str) and bool(source["data"]))

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        if all(p.get("type") == "input_text" for p in parts):
            return {"role": "user", "content": "".join(p.get("text", "") for p in parts)}
        content = []
        for p in parts:
            if p.get("type") == "input_image":
                content.append({"type": "image_url", "image_url": {"url": p.get("image_url")}})
            else:
                content.append({"type": "text", "text": p.get("text", "")})
        return {"role": "user", "content": content}

    def note(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def add_note(self, agent: Any, text: str) -> None:
        agent.items.append(self.note(text))

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": call_id, "content": output}

    def pair_calls(self, items: list[dict[str, Any]], text: str) -> int:
        """Missing tool messages go right after their assistant message, which must be followed by tool messages."""
        missing = set(self.open_calls(items))
        added = 0
        i = 0
        while i < len(items):
            ids = [c.get("id") for c in items[i].get("tool_calls") or []] if items[i].get("role") == "assistant" else []
            new = [{"role": "tool", "tool_call_id": c, "content": text} for c in ids if c in missing]
            items[i + 1:i + 1] = new
            added += len(new)
            i += 1 + len(new)
        return added

    def digest(self, resp: dict[str, Any], keep_reasoning: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        msg = dict(resp.get("output") or {"role": "assistant", "content": ""})
        if not keep_reasoning:
            for k in ("reasoning_content", "reasoning", "reasoning_details"):
                msg.pop(k, None)
        calls = [{"call_id": c.get("id"), "name": (c.get("function") or {}).get("name"),
                  "arguments": (c.get("function") or {}).get("arguments") or "{}"} for c in msg.get("tool_calls") or []]
        return [msg], calls, _text(msg.get("content"))

    def open_calls(self, items: list[dict[str, Any]]) -> list[str]:
        answered = {i.get("tool_call_id") for i in items if i.get("role") == "tool"}
        return [c.get("id") for i in items if i.get("role") == "assistant" for c in i.get("tool_calls") or []
                if c.get("id") not in answered]

    def strip_images(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            if isinstance(it.get("content"), list):
                new = []
                for part in it["content"]:
                    if isinstance(part, dict) and part.get("type") in ("image_url", "input_image", "image"):
                        removed += 1
                        new.append({"type": "text", "text": IMAGE_REMOVED})
                    else:
                        new.append(part)
                it["content"] = new
        return removed

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        removed = 0
        for it in items:
            for key in ("reasoning_content", "reasoning", "reasoning_details"):
                if key in it:
                    del it[key]
                    removed += 1
        return removed

    def tools(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["parameters"]}} for t in specs]

    @staticmethod
    def normalize_parts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Repair known content-part wrappers on send; the editable transcript keeps the original attachments
        and block names."""
        def part(block: Any) -> Any:
            if not isinstance(block, dict):
                return block
            kind = block.get("type")
            cache = {"cache_control": block["cache_control"]} if "cache_control" in block else {}
            if kind in ("input_text", "output_text") and isinstance(block.get("text"), str):
                return {"type": "text", "text": block["text"], **cache}
            if kind not in ("image_url", "input_image", "image"):
                return block
            raw = block.get("image_url")
            if (kind == "image_url" and isinstance(raw, dict)
                    and isinstance(raw.get("url"), str) and raw["url"]):
                return block
            detail = block.get("detail")
            if kind == "image":
                source = block.get("source")
                raw = None
                if Chat.valid_image_source(source):
                    raw = (source["url"] if source["type"] == "url" else
                           f"data:{source['media_type']};base64,{source['data']}")
            # Models sometimes paste an entire image block into its own image_url field.
            while isinstance(raw, dict):
                detail = raw.get("detail", detail)
                if isinstance(raw.get("url"), str) and raw["url"]:
                    raw = raw["url"]
                    break
                raw = raw.get("image_url")
            if isinstance(raw, str) and raw:
                url = {"url": raw}
                if detail in ("auto", "low", "high"):
                    url["detail"] = detail
                return {"type": "image_url", "image_url": url, **cache}
            return {"type": "text", "text": "[harness] image not sent: missing or invalid image URL or source.",
                    **cache}

        return [{**m, "content": [part(b) for b in m["content"]]} if isinstance(m.get("content"), list) else m
                for m in items]

    def body(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        host, raw, slug = _chat_target(cfg.get("api_base"), cfg.get("model"))
        send_reasoning, fill_empty = _chat_sends_reasoning(cfg.get("send_reasoning", "auto"), host, slug, agent.items)
        mistral = host.endswith("mistral.ai") or slug.startswith(_MISTRAL_MODELS)
        id_map: dict[str, str] = {}
        messages: list[dict[str, Any]] = [{"role": "system", "content": agent.prompt}]
        for it in self.normalize_parts(imagefiles.outgoing(agent, self.name)):
            role = it.get("role")
            if role == "assistant":
                m = dict(it) if send_reasoning else {
                    k: v for k, v in it.items() if k not in ("reasoning_content", "reasoning", "reasoning_details")}
                has_reasoning = bool(m.get("reasoning_content") or m.get("reasoning") or m.get("reasoning_details"))
                if not m.get("content") and not m.get("tool_calls") and not (send_reasoning and has_reasoning):
                    continue                # nothing to send (a cut-off reply); most APIs reject it
                if m.get("content") is None:
                    m["content"] = ""       # several OpenAI-compatible gateways reject null assistant content
                if send_reasoning and fill_empty and m.get("tool_calls") and "reasoning_content" not in m:
                    m["reasoning_content"] = str(m.get("reasoning") or "")
                if mistral and m.get("tool_calls"):
                    m["tool_calls"] = [{**tc, "id": _mistral_id(tc.get("id"), id_map)} for tc in m["tool_calls"]]
                messages.append(m)
            elif role == "tool" and mistral:
                messages.append({**it, "tool_call_id": _mistral_id(it.get("tool_call_id"), id_map)})
            else:
                if mistral and role == "user" and messages and messages[-1].get("role") == "tool":
                    messages.append({"role": "assistant", "content": "Done."})
                # A tool result the model wrote as content parts is refused by a gateway that wants a
                # string there; the transcript keeps what the model wrote.
                messages.append({**it, "content": _plain(it.get("content"))} if role == "tool" else it)
        if "openrouter.ai" in host and ("anthropic/" in raw or slug.startswith("claude-")):
            messages = _chat_mark_anthropic_cache(messages)
        stream = bool(cfg.get("stream", True))
        body: dict[str, Any] = {"model": deployment(cfg["model"], cfg.get("accounts")), "messages": messages,
                                "tools": self.tools(agent.tools), "stream": stream}
        if stream and not getattr(agent, "_no_stream_options", False):
            body["stream_options"] = {"include_usage": True}
        if cfg.get("max_output_tokens"):
            key = "max_completion_tokens" if slug.startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")) else "max_tokens"
            body[key] = int(cfg["max_output_tokens"])
        body.update(_chat_effort(cfg.get("reasoning_effort"), host, slug))
        body.update(cfg.get("request_extra") or {})            # explicit user fields always win
        return body

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        if not agent.cfg.get("api_base"):
            raise HTTPStatusError(400, json.dumps({"error": {"message": "openai-chat needs api_base, e.g. "
                                                             "https://auto.paymentrequired.com/v1"}}))
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if "openrouter.ai" in (urllib.parse.urlparse(str(agent.cfg["api_base"])).hostname or "").lower():
            headers["x-session-id"] = str(uuid.UUID(agent.meta["session_id"]))
        url = str(agent.cfg["api_base"]).rstrip("/") + "/chat/completions"
        body = self.body(agent)
        agent.sending(body, "messages")
        try:
            out = _post(agent, url, headers, body, lambda resp: self.read_stream(resp, agent))
        except HTTPStatusError as exc:
            if exc.status == 400 and "stream_options" in exc.body and body.get("stream_options"):
                agent._no_stream_options = True
                body = self.body(agent)
                agent.sending(body, "messages")
                out = _post(agent, url, headers, body, lambda resp: self.read_stream(resp, agent))
            else:
                raise
        if isinstance(out, dict) and "output" in out and "usage" in out:   # assembled by read_stream
            return out
        # A service that ignored "stream" answers with one JSON response, which must be a finished one.
        return self.from_json(check_json_reply(out, lambda d: bool(d.get("choices")) and isinstance(
            (d["choices"][0] or {}).get("message"), dict) and (d["choices"][0] or {}).get("finish_reason") is not None))

    def from_json(self, data: dict[str, Any]) -> dict[str, Any]:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        out: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            out["tool_calls"] = msg["tool_calls"]
        if msg.get("reasoning_content") or msg.get("reasoning"):
            out["reasoning_content"] = msg.get("reasoning_content") or msg.get("reasoning")
        if msg.get("reasoning_details"):
            out["reasoning_details"] = msg["reasoning_details"]
        return {"output": out, "usage": self.usage(data.get("usage") or {}), "model": data.get("model"),
                "status": "incomplete" if choice.get("finish_reason") == "length" else "completed",
                "refusal": {"type": "refusal"} if msg.get("refusal") or choice.get("finish_reason") == "content_filter"
                else None,
                "incomplete_details": {"reason": "length"} if choice.get("finish_reason") == "length" else None}

    @staticmethod
    def usage(u: dict[str, Any]) -> dict[str, Any]:
        details = u.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or u.get("prompt_cache_hit_tokens") or 0)
        written = int(details.get("cache_write_tokens") or 0)
        out: dict[str, Any] = {
            "input_tokens": int(u.get("prompt_tokens") or 0),
            "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
            "output_tokens": int(u.get("completion_tokens") or 0),
            "output_tokens_details": {"reasoning_tokens": int(
                (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)},
        }
        cost = u.get("cost_usd", u.get("cost"))
        if type(cost) in (int, float):
            out["cost_usd"] = float(cost)
        return out

    def read_stream(self, lines: Any, agent: Any) -> dict[str, Any]:
        content, reasoning, model, finish = "", "", None, None
        reasoning_details: list[dict[str, Any]] = []
        calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        done = False
        started_reasoning = False
        refused = False
        for _event, data in iter_sse(lines):
            if data.strip() == "[DONE]":
                done = True
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if chunk.get("error"):
                err = chunk["error"] if isinstance(chunk["error"], dict) else {"message": str(chunk["error"])}
                raise StreamFailure(err.get("code") or err.get("type"), json.dumps({"error": err}))
            model = chunk.get("model") or model
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                refused = refused or bool(delta.get("refusal"))
                if delta.get("reasoning_details"):
                    _merge_stream_list(reasoning_details, delta["reasoning_details"])
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    piece = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(piece, str):
                        if not started_reasoning:
                            started_reasoning = True
                            agent._on_stream("response.reasoning_summary_part.added", {})
                        reasoning += piece
                        agent._on_stream("response.reasoning_summary_text.delta", {"delta": piece})
                if delta.get("content"):
                    content += delta["content"]
                    agent._on_stream("response.output_text.delta", {"delta": delta["content"]})
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(int(tc.get("index", len(calls))),
                                            {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                    slot["id"] = tc.get("id") or slot["id"]
                    fn = tc.get("function") or {}
                    slot["function"]["name"] += fn.get("name") or ""
                    slot["function"]["arguments"] += fn.get("arguments") or ""
                    # Keep vendor tool-call fields (e.g. Gemini 2.5/3 `extra_content.google.thought_signature`).
                    for k, v in tc.items():
                        if k not in ("index", "id", "type", "function") and v is not None:
                            if isinstance(v, dict) and isinstance(slot.get(k), dict):
                                slot[k] = {**slot[k], **v}
                            else:
                                slot[k] = v
                finish = choice.get("finish_reason") or finish
        if not done and finish is None:
            raise StreamInterrupted("the stream ended before its final chunk")
        if started_reasoning:
            agent._on_stream("response.reasoning_summary_part.done", {})
        agent._on_stream("response.output_item.done", {})
        agent._on_stream("response.completed", {})
        msg: dict[str, Any] = {"role": "assistant", "content": content or ("" if calls else None)}
        if calls:
            msg["tool_calls"] = [calls[i] for i in sorted(calls)]
            for n, c in enumerate(msg["tool_calls"]):
                c["id"] = c["id"] or f"call_{n}"
        if reasoning:
            msg["reasoning_content"] = reasoning
        if reasoning_details:
            msg["reasoning_details"] = reasoning_details
        return {"output": msg, "usage": self.usage(usage), "model": model,
                "status": "incomplete" if finish == "length" else "completed",
                "refusal": {"type": "refusal"} if refused or finish == "content_filter" else None,
                "incomplete_details": {"reason": "length"} if finish == "length" else None}


PROVIDERS = {CHAT: Chat}


def get(name: str | None) -> Any:
    """The provider called *name*. Settings saved by an older version may name one this version no longer has:
    the router is the one that remains, so that is what they are read as. What a person types is checked against
    PROVIDERS before it is saved."""
    return PROVIDERS[name if name in PROVIDERS else CHAT]()


def key_env(cfg: dict[str, Any], provider: Any) -> str | None:
    """Only the router receives its default key. Other addresses must name a key explicitly."""
    named = cfg.get("api_key_env")
    if named:
        return str(named)
    own = str(provider.api_base or "").rstrip("/")
    return provider.api_key_env if own and str(cfg.get("api_base") or own).rstrip("/") == own else None


def api_key(env_name: str | None) -> str | None:
    """The key named *env_name*: from the environment, else the one saved under that name with `freehand login
    <provider>` (auth.json)."""
    if not env_name:
        return None
    value = os.environ.get(env_name)
    if not value:
        try:
            value = _auth.Store().api_keys().get(env_name)
        except Exception:  # noqa: BLE001  (a task container without a home directory has no saved keys)
            return None
    return value.strip() if value else None


def request_key(env_name: str | None) -> str | None:
    """Validate only the selected key, not unrelated settings checked while choosing a sign-in."""
    key = api_key(env_name)
    # HTTP header errors can include the entire value. Reject it before handing it to the transport.
    if key is not None and (not key or not key.isascii() or not key.isprintable()):
        raise _auth.NeedLogin(f"Invalid API key for {env_name}; check the value for unexpected characters.")
    return key

