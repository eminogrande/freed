"""API key storage and HTTP transport for the router."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    from . import osutil as _osutil
    from .tcp import connect_tcp
except ImportError:  # standalone runtime
    import osutil as _osutil  # type: ignore[no-redef]  # noqa: E402
    from tcp import connect_tcp

try:
    from .. import __version__ as _version
except (ImportError, ValueError):  # copied into a container, where the package around it is absent
    _version = ""
# Some gateways refuse urllib's own "Python-urllib/3.x" (Cloudflare answers 403, error 1010).
USER_AGENT = f"freehand/{_version}" if _version else "freehand"


class AuthError(Exception):
    """A sign-in or refresh problem; temporary unless it is a NeedLogin."""


class NeedLogin(AuthError):
    """No usable credentials: the user has to run `freehand login`."""


_PRIVATE_HOMES: set[str] = set()


def home() -> Path:
    """$FREEHAND_HOME (default ~/.freehand).

    The directory (0700) protects files written with the default umask. Tighten a home created or
    left wider by an older version the first time this process uses it."""
    path = Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))
    key = str(path)
    if key not in _PRIVATE_HOMES:
        _PRIVATE_HOMES.add(key)
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            if hasattr(os, "getuid") and path.stat().st_mode & 0o077 and path.stat().st_uid == os.getuid():
                path.chmod(0o700)
    return path


def error_code(body: str) -> str | None:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    err = data.get("error")
    if isinstance(err, dict):
        return err.get("code") or err.get("type")
    return err if isinstance(err, str) else data.get("code")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def api_opener(*, track: Callable[[Any], Any] | None = None,
               check_cancel: Callable[[], None] | None = None) -> urllib.request.OpenerDirector:
    """Only the configured endpoint may receive an API request, including its headers and body."""
    def create(*args: Any, **kwargs: Any) -> Any:
        sock = connect_tcp(*args, **kwargs, check_cancel=check_cancel)
        return track(sock) if track else sock

    class _HTTPConn(http.client.HTTPConnection):
        def connect(self) -> None:
            self._create_connection = create
            super().connect()

    class _HTTPSConn(http.client.HTTPSConnection):
        def connect(self) -> None:
            self._create_connection = create
            super().connect()
            if track:
                track(self.sock)

    class _HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(_HTTPConn, req)

    class _HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            # Only the context: Python 3.12 dropped HTTPSHandler._check_hostname and HTTPSConnection's
            # check_hostname argument (the context carries it), and passing either fails every HTTPS call there.
            return self.do_open(_HTTPSConn, req, context=self._context)

    return urllib.request.build_opener(_NoRedirect, _HTTPHandler(), _HTTPSHandler())


def get_json(url: str, token: str | None = None, timeout: float = 60) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with api_opener().open(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        return json.loads(resp.read())


# ----------------------------------------------------------------------------------------------------------------- #
class Store:
    """Store named keys privately, preserving unrelated fields in existing files."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else home()
        self.path = self.root / "auth.json"

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(_osutil.read_text(self.path))
        except FileNotFoundError:
            data = {}
        return data

    def _write_private(self, path: Path, text: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _osutil.replace(tmp, path)
        os.chmod(path, 0o600)

    def save(self, data: dict[str, Any]) -> None:
        self._write_private(self.path, json.dumps(data, indent=1) + "\n")

    def api_keys(self) -> dict[str, str]:
        try:
            keys = self.load().get("api_keys")
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in keys.items() if isinstance(v, str) and v} if isinstance(keys, dict) else {}

    def set_api_key(self, name: str, value: str | None) -> bool:
        """Save a key under *name*, or remove it with None. Returns whether anything changed."""
        with self._locked():
            data = self.load()
            keys = data.get("api_keys") if isinstance(data.get("api_keys"), dict) else {}
            if value is None and name not in keys:
                return False
            if value is None:
                keys.pop(name)
            else:
                keys[name] = value
            data["api_keys"] = keys
            self.save(data)
            return True

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize key updates across processes."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.root / "auth.lock", "a") as f:
            _osutil.lock(f)
            try:
                yield
            finally:
                _osutil.unlock(f)


def list_models(token: str | None, api_base: str, timeout: float = 5) -> list[dict[str, Any]]:
    data = get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
    return [{"slug": m["id"], "name": m["id"]} for m in data.get("data") or [] if m.get("id")]
