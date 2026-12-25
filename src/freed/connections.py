"""Named, human-managed model connections. Flat settings remain the active connection for CLI compatibility."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
from typing import Any
import uuid
import urllib.error
from urllib.parse import urlsplit

from freed import session
from freed.runtime import auth, providers


class ConnectionsError(ValueError):
    def __init__(self, message: str, status: int = 400, *, code: str = "connections") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def require(condition: Any, message: str, status: int = 400) -> None:
    if not condition:
        raise ConnectionsError(message, status)


def endpoint(value: Any) -> str:
    require(isinstance(value, str), "An endpoint must be a URL.")
    try:
        parsed = urlsplit(value)
        require(parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username
                and not parsed.password and not parsed.query and not parsed.fragment,
                "Use an http(s) endpoint without credentials, query parameters or fragments.")
        require(parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost", "::1"),
                "Remote endpoints must use HTTPS. HTTP is allowed only on loopback.")
    except ValueError:
        raise ConnectionsError("Invalid endpoint URL.") from None
    return value.rstrip("/")


ADVANCED = {"provider", "model", "api_base", "api_key_env", "auth", "reasoning_effort", "gateway",
            "request_extra", "bash_timeout_s", "retry_budget_s", "shell_environment_policy", "request_max_retries",
            "stream_max_retries", "unbounded_connection_retries", "stream_idle_timeout_ms", "compaction",
            "context_window", "max_output_tokens", "image_max_bytes", "model_options", "service_tier"}
IMAGE_MAX_BYTES = (1024, 4_000_000)


def validate_advanced(values: dict) -> None:
    for key, value in values.items():
        if value is None:
            continue
        if key == "compaction":
            from freed.runtime.compaction import validate
            validate(value)
        elif key == "api_base":
            endpoint(value)
        elif key == "gateway":
            require(isinstance(value, dict)
                    and set(value) <= {"api_base", "api_key_env", "accounts"},
                    "Gateway uses api_base, api_key_env and accounts.")
            endpoint(value.get("api_base"))
            accounts = value.get("accounts", {})
            require(isinstance(accounts, dict) and len(accounts) <= 100
                    and all(isinstance(k, str) and isinstance(v, str) for k, v in accounts.items()),
                    "Gateway accounts must map model prefixes to account names.")
            key_env = value.get("api_key_env", "NURI_API_KEY")
            require(isinstance(key_env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env),
                    "Choose the environment variable containing the gateway key.")
        elif key == "provider":
            require(value in providers.PROVIDERS, "Unknown provider.")
        elif key == "auth":
            require(value in ("auto", "api_key", "none"), "Unknown authentication method.")
        elif key == "api_key_env":
            require(isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value),
                    "Choose the environment variable containing the API key.")
        elif key == "service_tier":
            require(isinstance(value, str) and 0 < len(value) <= 100 and not any(c.isspace() for c in value),
                    "Service tier must be a nonempty name, or null to leave it unspecified.")
        elif key in ("context_window", "max_output_tokens"):
            require(type(value) is int and 1 <= value <= 100_000_000, f"Invalid {key} token limit.")
        elif key == "image_max_bytes":
            require(type(value) is int and IMAGE_MAX_BYTES[0] <= value <= IMAGE_MAX_BYTES[1],
                    "Invalid image byte limit.")
        elif key == "model_options":
            require(isinstance(value, dict) and len(value) <= 200, "Model options must be an object of model IDs.")
            allowed = {"context_window", "max_output_tokens", "image_max_bytes", "reasoning_effort",
                       "request_extra", "service_tier"}
            for model, options in value.items():
                require(isinstance(model, str) and 0 < len(model) <= 1000 and isinstance(options, dict)
                        and set(options) <= allowed, "Invalid model options.")
                validate_advanced(options)
        elif key in ("request_extra", "shell_environment_policy"):
            require(isinstance(value, dict), f"{key} must be a JSON object.")
        elif key in ("bash_timeout_s", "retry_budget_s"):
            require(type(value) in (int, float) and 1 <= value <= 86400, f"{key} must be 1–86400 seconds.")
        elif key in ("request_max_retries", "stream_max_retries"):
            require(type(value) is int and 0 <= value <= 100, f"{key} must be 0–100 retries.")
        elif key == "stream_idle_timeout_ms":
            require(type(value) is int and 1 <= value <= 86400000, f"{key} must be 1–86400000 milliseconds.")
        elif key == "unbounded_connection_retries":
            require(type(value) is bool, f"{key} must be true or false.")
        else:
            require(isinstance(value, str) and len(value) <= 1000, f"Invalid {key}.")


def config_of(settings: dict) -> dict:
    return {k: deepcopy(settings[k]) for k in session.CONNECTION_SETTINGS if k in settings}


def label(config: dict) -> str:
    if config.get("gateway"):
        return "Gateway"
    name, base, env = identity(config)[:3]
    found = session.service_of(name, base)
    if found and env == identity(session.SERVICES[found])[2]:
        return session.SERVICES[found]["label"]
    return "Current connection"


def identity(config: dict) -> tuple:
    name = config.get("provider") or providers.CHAT
    prov = providers.get(name)
    base = str(config.get("api_base") or prov.api_base).rstrip("/")
    mode = config.get("auth") or "auto"
    if mode == "auto":
        mode = "api_key"
    return (name, base, providers.key_env(config, prov) or "", mode,
            config.get("gateway"))


def materialize(settings: dict) -> dict:
    """Migration happens only on an explicit write; merely opening Settings changes no files."""
    data = deepcopy(settings)
    profiles = data.setdefault("connections", {})
    require(isinstance(profiles, dict) and len(profiles) <= 100, "Invalid connection profiles.")
    require(all(isinstance(cid, str) and isinstance(p, dict) and isinstance(p.get("name"), str)
                and isinstance(p.get("config"), dict) for cid, p in profiles.items()),
            "Each saved connection needs an ID, a name and a configuration object.")
    cid = data.get("active_connection")
    if not cid or cid not in profiles:
        require(len(profiles) < 100, "Choose an active connection in config.json before adding another.")
        cid = "current" if "current" not in profiles else uuid.uuid4().hex[:12]
        profiles[cid] = {"name": label(config_of(data)), "config": config_of(data)}
        data["active_connection"] = cid
    session.sync_connection(data)
    return data


def activate(data: dict, cid: str) -> None:
    require(cid in data["connections"], "Connection not found.", 404)
    # Only the outgoing active connection's profile is brought in step with the flat settings; the incoming one
    # already was (materialize), and copying the flat settings over it would drop a model mutate just wrote.
    if cid != data.get("active_connection"):
        session.sync_connection(data)
    for key in session.CONNECTION_SETTINGS:
        data.pop(key, None)
    data.update(deepcopy(data["connections"][cid]["config"]))
    data.setdefault("provider", providers.CHAT)
    data["active_connection"] = cid


def switch_provider(settings: dict, name: str, extra: dict) -> tuple[dict, list[str]]:
    data = materialize(settings)
    config = {"provider": name, **{k: v for k, v in extra.items() if v is not None}}
    changed = identity(config) != identity(config_of(data))
    dropped = [k for k in session.PROVIDER_SETTINGS if k in data and k not in extra] if changed else []
    found = next((cid for cid, p in data["connections"].items()
                  if identity(p["config"]) == identity(config)), None)
    if found:
        activate(data, found)
    else:
        cid = uuid.uuid4().hex[:12]
        data["connections"][cid] = {"name": label(config), "config": config}
        activate(data, cid)
    return data, dropped


def credential(config: dict) -> dict:
    prov = providers.get(config.get("provider") or providers.CHAT)
    mode = config.get("auth") or "auto"
    env = (config.get("gateway") or {}).get("api_key_env") or providers.key_env(config, prov) or ""
    source = ""
    if mode == "none":
        source = "none"
    else:
        if os.environ.get(env):
            source = "environment"
        elif auth.Store().api_keys().get(env):
            source = "saved"
    return {"source": source, "variable": env, "ready": bool(source),
            "saved": bool(auth.Store().api_keys().get(env))}


def service_preset(name: str, spec: dict) -> dict:
    return {"id": name, "name": spec["label"],
            "config": {"provider": providers.CHAT, "auth": "api_key", **session.service_settings(name)}}


def overview() -> dict:
    data = materialize(session.read_settings())
    presets = [service_preset(name, spec) for name, spec in session.SERVICES.items()]
    items = [{"id": cid, "name": p["name"], "config": p["config"], "credential": credential(p["config"]),
              "default_model": session.DEFAULT_MODELS.get(p["config"].get("provider") or providers.CHAT),
              "models": p.get("models") if isinstance(p.get("models"), list) else None}
             for cid, p in data["connections"].items()]
    return {"active": data["active_connection"], "items": items, "presets": presets}


def validate(config: Any) -> dict:
    require(isinstance(config, dict) and set(config) <= set(session.CONNECTION_SETTINGS),
            "Unknown connection setting.")
    require(len(json.dumps(config)) <= 100_000, "Connection is too large.")
    validate_advanced(config)
    config = {k: deepcopy(v) for k, v in config.items() if v is not None}
    config.setdefault("provider", providers.CHAT)
    if config.get("api_base"):
        require("{" not in str(config["api_base"]), "Fill in the region, resource or project in the service's address.")
        config["api_base"] = endpoint(config["api_base"])
    return config


def clean_models(models: Any) -> list[str]:
    """The model list a connection saves: nonempty IDs without control characters, de-duplicated in order,
    within the same bounds as the rest of a connection. The error names the limit and the offending count."""
    require(isinstance(models, list), "models is a list of model IDs.")
    clean = []
    seen: set[str] = set()
    for name in models:
        require(isinstance(name, str), "models is a list of model IDs.")
        name = name.strip()
        if not name:
            continue
        require(len(name) <= 1000, f"Each model ID is 1-1000 characters (got {len(name)}).")
        require(not any(ord(c) < 32 or ord(c) == 127 for c in name),
                "Each model ID must be a single line without control characters.")
        if name not in seen:
            seen.add(name)
            clean.append(name)
    require(len(clean) <= 1000, f"models is a list of up to 1000 model IDs (got {len(clean)}).")
    require(len(json.dumps(clean)) <= 100_000,
            f"models is a list whose JSON is up to 100000 characters (got {len(json.dumps(clean))}).")
    return clean


def saved_models(cfg: dict) -> list[str] | None:
    """The model list saved for the connection a config names, when the profile still describes the same
    service: an old session whose profile's endpoint was edited keeps discovering, as does a config without
    a connection or with a gateway that changed."""
    profiles = session.load_settings().get("connections")
    profile = profiles.get(cfg.get("connection_id")) if isinstance(profiles, dict) else None
    models = profile.get("models") if isinstance(profile, dict) else None
    if not isinstance(models, list) or not models or not all(isinstance(m, str) and m for m in models):
        return None
    config = profile.get("config") if isinstance(profile, dict) else None
    if not isinstance(config, dict):
        return None
    if cfg.get("gateway") != config.get("gateway"):
        return None
    if not cfg.get("gateway") and identity(cfg) != identity(config):
        return None
    return list(models)


def mutate(request: dict) -> dict:
    operation = request.get("operation", "save")
    require(operation in ("save", "activate", "delete", "models"), "Unknown connection operation.")
    for flag in ("default", "remove_key", "confirm"):
        require(flag not in request or type(request[flag]) is bool, f"{flag} must be true or false.")
    cid = request.get("id")
    require(cid is None or isinstance(cid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", cid),
            "Invalid connection ID.")
    config = validate(request.get("config")) if operation == "save" else None
    if operation == "save":
        name = request.get("name")
        require(isinstance(name, str) and 0 < len(name.strip()) <= 80, "Name the connection (1–80 characters).")
        key = request.get("key")
        require(key is None or isinstance(key, str) and 0 < len(key.strip()) <= 20000, "Invalid API key.")
        require(not (key and request.get("remove_key")), "Choose either replacing or removing the key.")
    models = clean_models(request.get("models")) if operation == "models" else None
    if operation == "models":
        require(cid is not None, "Choose a connection.")
    check_required = False
    with session._settings_lock():
        data = materialize(session.read_settings())
        profiles = data["connections"]
        if cid:
            require(cid in profiles, "Connection not found.", 404)
        if operation == "save":
            if cid == data["active_connection"] or request.get("default") is True:
                require(config.get("model") or session.DEFAULT_MODELS.get(config["provider"]),
                        "Choose a default model before using this connection for new conversations.")
            require(cid or len(profiles) < 100, "At most 100 connections may be saved.")
            cid = cid or uuid.uuid4().hex[:12]
            # Avoid sharing the router key with custom endpoints.
            if not config.get("api_key_env") and not config.get("gateway") and cid != "current":
                config["api_key_env"] = f"FREED_CONNECTION_{cid.upper()}_API_KEY"
            previous = profiles.get(cid)
            check_required = (previous is None or identity(previous["config"]) != identity(config)
                              or bool(key) or request.get("remove_key", False))
            if key or request.get("remove_key"):
                env = (config.get("gateway") or {}).get("api_key_env")
                env = env or providers.key_env(config, providers.get(config["provider"]))
                # never under the provider's own name for another address: that would replace the provider's key
                require(env, "Name the environment variable that holds the key for this address.")
                auth.Store().set_api_key(env, key.strip() if key else None)
            if cid == data["active_connection"]:
                for setting in session.CONNECTION_SETTINGS:
                    data.pop(setting, None)
                data.update(deepcopy(config))
            profile = {"name": name.strip(), "config": config}
            # a rename or model save keeps a saved list; any other hand-edited value is dropped here
            if previous and isinstance(previous.get("models"), list) and previous["models"]:
                profile["models"] = list(previous["models"])
            profiles[cid] = profile
            if request.get("default") is True:
                activate(data, cid)
        elif operation == "activate":
            require(cid is not None, "Choose a connection.")
            config = profiles[cid]["config"]
            if request.get("model") is not None:
                # A pick from the grouped picker for a connection without a default model: only the model is
                # set on the stored profile, never a config snapshot from the client (edits made elsewhere survive).
                require(isinstance(request["model"], str) and 0 < len(request["model"].strip()) <= 200,
                        "Choose a model (1–200 characters).")
                config = deepcopy(config)
                config["model"] = request["model"].strip()
                profiles[cid]["config"] = config
            require(config.get("model") or session.DEFAULT_MODELS.get(config.get("provider") or providers.CHAT),
                    "Choose a default model before using this connection for new conversations.")
            activate(data, cid)
        elif operation == "models":
            # Saving none removes the key: with a list and without one are the only two states.
            if models:
                profiles[cid]["models"] = models
            else:
                profiles[cid].pop("models", None)
        else:
            require(cid is not None and cid != data["active_connection"],
                    "Choose another default connection before deleting this one.", 409)
            require(request.get("confirm") is True, "Confirm connection removal.")
            del profiles[cid]
        # Removing a connection never removes a shared key or changes existing sessions.
        try:
            session.write_settings(data)
        except OSError:
            require(False, "Could not save the connection. A submitted credential change may already be saved; "
                    "check disk permissions and try again.", 500)
    return {"id": cid, "ok": True, "check_required": check_required}


def picker_config(cid: str | None, cwd: Path) -> dict:
    """The config a new session would get were *cid* active: the models route answers what a saved connection's
    picker shows without activating it. The active connection's gateway and overrides must not leak into it."""
    data = materialize(session.read_settings())
    require(isinstance(cid, str) and cid in data["connections"], "Connection not found.", 404)
    config = data["connections"][cid]["config"]
    cfg = session.new_config(cwd, interactive=True, overrides={"provider": config.get("provider")
                                                              or providers.CHAT})
    # Do not let the active connection's gateway or model overrides leak into the selected connection.
    for key in (*session.CONNECTION_SETTINGS, "accounts", "model_defaults", "connection_id"):
        cfg.pop(key, None)
    prov = providers.get(config.get("provider") or providers.CHAT)
    cfg.update(provider=prov.name, api_base=prov.api_base, api_key_env=None, auth="auto", gateway=None)
    cfg.update(config)
    cfg["api_key_env"] = providers.key_env(cfg, prov)       # the provider's own key only at the provider's own address
    # A profile without an explicit model runs the provider's default (new_config sets it); current answers it.
    cfg.setdefault("model", session.DEFAULT_MODELS.get(prov.name))
    gw = config.get("gateway")
    if gw:
        cfg.update(session.gateway_route(str(config.get("model") or session.DEFAULT_MODEL), gw))
    cfg["connection_id"] = cid
    return cfg


def models(request: dict, cwd: Path) -> dict:
    from freed import ui
    cfg = picker_config(request.get("id"), cwd)
    try:
        names = ui.list_models(cfg)
        cache = session.models_cache().get("models") or {}
        return {"models": names, "current": cfg.get("model"),
                "metadata": {name: session.model_metadata(name, cache=cache) for name in names}}
    except Exception as exc:
        code, message = discovery_error(exc)
        raise ConnectionsError(message, 502, code="discovery_" + code) from None


class DiscoveryGuidance(LookupError):
    """Freed's own model-discovery advice, rather than an untrusted service error."""


def discovery_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, DiscoveryGuidance):
        return "credentials", str(exc)
    # Only known categories and numeric status codes leave the server: third-party text can contain credentials.
    status = exc.code if isinstance(exc, urllib.error.HTTPError) else getattr(exc, "status_code", None)
    if type(status) is int:
        if status == 401:
            return "unauthorized", "Authentication failed (HTTP 401). Check the API key or sign in again."
        if status == 403:
            return "forbidden", "Access denied (HTTP 403). Check this credential's permissions."
        if status in (404, 405):
            return "unsupported", (f"Model list endpoint not found or unsupported (HTTP {status}). "
                                   "Check the address; a model ID can still be entered manually.")
        if status in (408, 504):
            return "timeout", "Connection check timed out. Try again later."
        return "http", f"The service could not list models (HTTP {status}). Try again later."
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, TimeoutError) or type(reason).__name__ == "APITimeoutError":
        return "timeout", "Connection check timed out. Try again later."
    if isinstance(exc, (auth.NeedLogin, LookupError)):
        return "credentials", "Credentials are unavailable. Check the key variable or sign in again."
    if isinstance(exc, auth.AuthError):
        return "signin", "Could not refresh the sign-in. Check the network or sign in again."
    if isinstance(exc, (urllib.error.URLError, ConnectionError, OSError)) or type(exc).__name__ == "APIConnectionError":
        return "network", "Could not reach the service. Check the address, network and TLS certificates."
    return "unknown", ("Could not load models. This service may not support model discovery; "
                       "a model ID can still be entered manually.")
