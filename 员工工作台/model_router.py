"""Core-local routing, user-bound Gemini credentials and stateless native model turns."""

from concurrent.futures import Future, wait
from functools import wraps
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.request

import desk_access
import runner

GEMINI_URL = "https://generativelanguage.googleapis.com/v1/interactions"
PRESETS = {
    "codex": (runner.MODEL, "gpt-6.2-sol", "gpt-6-luna", "default"),
    "gemini": ("gemini-4-neon", "gemini-4-carbon", "gemini-helium", "gemini-3.5-flash-lite"),
}
EFFORTS = ("low", "medium", "high", "xhigh")
FIELDS = {"provider", "model", "effort", "tier"}
LEVELS = ("centers", "departments", "workers")
DEFAULT = dict(provider="codex", model=runner.MODEL, effort="medium", tier="priority")
ROUTES = "model_routing.json"
VAULT = "gemini_key.dpapi"
LIMITS = {ROUTES: 128 * 1024, VAULT: 4096, "collab_keys.dpapi": 256 * 1024}
_BAD_CONFIG = "模型路由无效，请核对岗位、通道、模型标识、推理强度和服务档位。"
_BAD_KEY = "请核对 Gemini 密钥或本机 Windows 用户加密存储。"
_STORAGE = "模型配置文件不安全或无法读写，请核对本机核心数据目录。"
_KEY_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
_PROTECTED_KEY_ENV = (*_KEY_ENV, "OPENAI_API_KEY")
_GEMINI_HTTP_ERRORS = {
    401: "请核对 Gemini 密钥。",
    403: "请核对 Gemini 授权。",
    429: "Gemini 调用频率或额度受限。",
}
_GEMINI_REJECTED = "Gemini 未接受请求，请核对模型和输出格式。"
_GEMINI_FAILURE = "Gemini 连接中断或交付格式异常，请核对网络与模型设置。"
SAFE_ERRORS = frozenset({*_GEMINI_HTTP_ERRORS.values(), _GEMINI_REJECTED, _GEMINI_FAILURE})


class VaultUnavailable(ValueError):
    """A stored credential cannot be checked against outbound material."""


def _need(ok, message=_BAD_CONFIG):
    if not ok:
        raise ValueError(message)


def _model(name, provider=None):
    _need(type(name) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", name))
    _need(not re.match(r"(?i)(?:AIza|sk[-_]|gh[pousr]_|github_pat_|bearer[-_.]|xox[baprs]-)", name))
    _need(
        not re.match(r"(?i)gemini-(?:1\.5|2\.0|2\.5)(?:-|$)", name),
        "该 Gemini 模型代际已停用，请选择新模型。",
    )
    if provider == "gemini":
        _need(re.fullmatch(r"(?:gemini|gemma)-[A-Za-z0-9][A-Za-z0-9._-]*", name))


def _fields(raw):
    if raw == "inherit":
        return {}
    _need(type(raw) is dict and raw.keys() <= FIELDS)
    values = {k: v for k, v in raw.items() if v != "inherit"}
    _need(all(type(v) is str for v in values.values()))
    _need(values.get("provider", "codex") in PRESETS)
    _need(values.get("effort", "medium") in EFFORTS)
    if values.get("tier") == "fast":
        values["tier"] = "priority"
    _need(values.get("tier", "default") in ("priority", "default"))
    if "model" in values:
        _model(values["model"], values.get("provider"))
    return values


def _override(base, values):
    if "provider" in values and values["provider"] != base["provider"]:
        base = dict(base, model=PRESETS[values["provider"]][0])
    return {**base, **values}


def _effective(profile):
    _model(profile["model"], profile["provider"])
    if profile["provider"] == "gemini":
        profile = dict(profile, tier="default")
        if profile["model"] in PRESETS["gemini"][2:] and profile["effort"] == "xhigh":
            profile["effort"] = "high"
    return profile


def validate_profile(profile):
    _need(type(profile) is dict and set(profile) == FIELDS)
    _need(_fields(profile) == profile and _effective(profile) == profile)
    return profile


def resolve(routing, role):
    """Apply overrides before clamping so a worker can move back to an xhigh model."""
    profile = routing["global"].copy()
    for level, key in zip(LEVELS, ("center", "department", "id"), strict=True):
        name = role.get(key, "")
        if level == "centers" and name == "AI 中心":
            name = "AI中心"
        profile = _override(profile, routing[level].get(name, {}))
    return _effective(profile)


def normalize(data, roster):
    _need(type(data) is dict and "global" in data and data.keys() <= {"global", *LEVELS})
    _need(type(data["global"]) is dict)
    result = {"global": _override(DEFAULT, _fields(data["global"])), **{k: {} for k in LEVELS}}
    _effective(result["global"])
    departments = {w["department"] for w in roster.values()}
    centers = {w["center"] for w in roster.values()} | {
        "技术中心",
        "研发中心",
        "知识中心",
        "产品中心",
        "管理中心",
        "验证中心",
        "AI中心",
    }
    for level in LEVELS:
        items = data.get(level, {})
        _need(type(items) is dict)
        for name, fields in items.items():
            _need(type(name) is str)
            target = level
            if level == "centers":
                name = "AI中心" if name == "AI 中心" else name
                if name in departments and name not in centers:
                    target = "departments"
            _need(name in {"workers": roster, "departments": departments, "centers": centers}[target])
            _need(name not in result[target])
            values = _fields(fields)
            if values:
                result[target][name] = values
    for role in roster.values():
        resolve(result, role)
    return result


def label(profile):
    provider = "Codex" if profile["provider"] == "codex" else "Gemini"
    name = "CLI 默认模型" if profile["model"] == "default" else profile["model"]
    tier = " · " + profile["tier"] if profile["provider"] == "codex" else ""
    return f"{provider} · {name} · {profile['effort']}{tier}"


def _key(value):
    _need(type(value) is str and re.fullmatch(r"[A-Za-z0-9._-]{8,512}", value), _BAD_KEY)
    return value


def _check_path(path, create=False, *, check_size=True):
    for folder in reversed(path.parents):
        try:
            info = folder.lstat()
        except FileNotFoundError:
            if not create:
                return None
            folder.mkdir(mode=0o700, exist_ok=True)
            info = folder.lstat()
        _need(stat.S_ISDIR(info.st_mode) and not runner._is_disallowed_reparse(folder, info), _STORAGE)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if create:
            _need(path.parent.resolve(strict=True) == path.parent, _STORAGE)
        return None
    _need(
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and (not check_size or info.st_size <= LIMITS[path.name])
        and not runner._is_disallowed_reparse(path, info)
        and path.resolve(strict=True) == path,
        _STORAGE,
    )
    return info


def _storage_io(method):
    """Serialize atomic replacement with readers and retry brief Windows sharing conflicts."""

    @wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            for delay in (0.01, 0.025, None):
                try:
                    return method(self, *args, **kwargs)
                except PermissionError:
                    if delay is None:
                        break
                    time.sleep(delay)
                except OSError:
                    break
            raise ValueError(_STORAGE) from None

    return run


class Router:
    """No credential is part of the settings, queue, prompt, receipt or public state."""

    def __init__(self, root, roster):
        self.root = Path(root).absolute()
        _need(not str(self.root).startswith(("\\\\", "//")) and ".." not in self.root.parts, _STORAGE)
        self.roster = roster
        self.vault_file = self.root / VAULT
        self._lock = threading.RLock()
        self._vault_cache = None

    @_storage_io
    def _read(self, name):
        path = self.root / name
        info = _check_path(path)
        if info is None:
            return None
        with path.open("rb") as stream:
            _need(os.path.samestat(info, os.fstat(stream.fileno())), _STORAGE)
            data = stream.read(LIMITS[name] + 1)
        _need(len(data) <= LIMITS[name], _STORAGE)
        return data

    @_storage_io
    def _write(self, name, data):
        path = self.root / name
        if name == VAULT:
            self._vault_cache = None
        # Recovery never reads the damaged vault. Still check its type, links
        # and ancestors before removal and again just before replacement.
        check_size = name != VAULT and not (name == "collab_keys.dpapi" and data is None)
        _check_path(path, create=data is not None, check_size=check_size)
        if data is None:
            path.unlink(missing_ok=True)
            return
        _need(0 < len(data) <= LIMITS[name], _STORAGE)
        tmp = tempfile.NamedTemporaryFile(dir=self.root, prefix=".routing-", delete=False)
        try:
            with tmp:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
            _check_path(path, check_size=check_size)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    @_storage_io
    def _vault_key(self):
        info = _check_path(self.vault_file)
        if info is None:
            self._vault_cache = None
            return None
        # Include file identity so an external atomic swap preserving timestamps
        # cannot inherit a different vault's cached credential.
        stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
        if self._vault_cache is None or self._vault_cache[0] != stamp:
            self._vault_cache = None
            data = self._read(VAULT)
            _need(data, _BAD_KEY)
            try:
                key = _key(desk_access._user_data(data, decrypt=True).decode("ascii"))
            except (ValueError, OSError, AttributeError):
                raise ValueError(_BAD_KEY) from None
            self._vault_cache = (stamp, key)
        return self._vault_cache[1]

    def _credential(self):
        if key := self._vault_key():
            return "vault", key
        for env in _KEY_ENV:
            if value := os.environ.get(env):
                return "env", _key(value)
        return "none", ""

    def status(self):
        with self._lock:
            try:
                source, credential = self._credential()
                present = source == "vault"
            except ValueError:
                source, credential = "none", ""
                try:
                    present = self.vault_file.is_file()
                except OSError:
                    present = True
            return dict(configured=bool(credential), source=source, vaultPresent=present)

    def _check_keys(self, value, *, allow_unreadable=False):
        known = [os.environ.get(k, "") for k in _PROTECTED_KEY_ENV]
        try:
            if key := self._vault_key():
                known.append(key)
        except ValueError:
            # Only local diagnostic views can opt in. Always check known
            # environment credentials, even when the vault cannot be opened.
            if not allow_unreadable:
                raise VaultUnavailable(_BAD_KEY) from None
        known = [k.encode("utf-8") for k in known if len(k) >= 8]
        if not known:
            return False
        if not isinstance(value, (bytes, str)):
            value = json.dumps(value, ensure_ascii=False)
        if isinstance(value, str):
            value = value.encode("utf-8", "surrogatepass")
        return any(k in value for k in known)

    def contains_key(self, value):
        """Only release a response if every configured credential was checked."""
        try:
            return self._check_keys(value)
        except VaultUnavailable:
            return True

    def protect(self, value, *, allow_unreadable=False):
        _need(not self._check_keys(value, allow_unreadable=allow_unreadable),
              "内容包含本机模型密钥，请移除凭据后重试。")

    def clear_key(self, provider):
        _need(provider == "gemini", _BAD_KEY)
        with self._lock:
            self._write(VAULT, None)
            return self.status()

    def save_key(self, command):
        fields = set(command) - {"action", "provider"}
        if fields == {"clear"} and command["clear"] is True:
            return self.clear_key(command.get("provider"))
        _need(command.get("provider") == "gemini" and fields == {"apiKey"}, _BAD_KEY)
        value = _key(command["apiKey"])
        try:
            encrypted = desk_access._user_data(value.encode("ascii"), decrypt=False)
        except (OSError, ValueError, AttributeError):
            raise ValueError(_BAD_KEY) from None
        with self._lock:
            self._write(VAULT, encrypted)
            return self.status()

    def routing(self):
        data = self._read(ROUTES)
        if data is None:
            # Standalone Core must not read another workbench's user directory.
            raw = {
                "global": dict(
                    DEFAULT,
                    model=os.getenv("AW_CODEX_MODEL", runner.MODEL),
                    tier=os.getenv("AW_CODEX_TIER", "priority"),
                )
            }
        else:
            try:
                raw = json.loads(data.decode("utf-8-sig"), object_pairs_hook=runner._unique_fields)
            except (ValueError, RecursionError):
                raise ValueError(_BAD_CONFIG) from None
        routing = normalize(raw, self.roster)
        self.protect(routing)
        return routing

    def save(self, data):
        routing = normalize(data, self.roster)
        self.protect(routing)
        raw = json.dumps(routing, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        self._write(ROUTES, raw)
        return routing

    def _routing_status(self):
        try:
            return self.routing(), ""
        except ValueError as exc:
            return normalize({"global": DEFAULT}, self.roster), str(exc)

    def public_config(self):
        """The same routing table a settings window sees, even when repairing a bad file."""
        return self._routing_status()[0]

    def snapshot(self, *, synthetic=False):
        routing, error = self._routing_status()
        return dict(
            routing=routing, gemini=self.status(), codex=synthetic or bool(runner._exe()), error=error
        )

    def run(self, profile, prompt, on_event, stop, schema=None, *, timeout=None):
        validate_profile(profile)
        self.protect(prompt)
        options = {} if timeout is None else {"timeout": timeout}
        if profile["provider"] == "gemini":
            _, key = self._credential()
            return run_gemini(profile, key, prompt, on_event, stop, schema, **options)
        local = runner.ModelProfile(profile["model"], profile["tier"])
        reply = runner.run(prompt, on_event, stop, schema, profile=local, effort=profile["effort"], **options)
        return dict(reply, engine=label(profile))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # Never forward x-goog-api-key, even on a 307/308.
        return None


class _GeminiHandler(_NoRedirect, urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Keep the socket after urllib hands it off to a buffered HTTPResponse."""

    def __init__(self, stop, deadline):
        super().__init__()
        self.stop = stop
        self.deadline = deadline
        self.sock = None

    def do_open(self, http_class, req, **kwargs):
        handler = self

        class Connection(http_class):
            def connect(self):
                runner._check_active(handler.stop, handler.deadline)
                http.client.HTTPConnection.connect(self)
                handler.sock = self.sock
                runner._check_active(handler.stop, handler.deadline)
                if isinstance(self, http.client.HTTPSConnection):
                    # Publish the TLS socket before a potentially blocking handshake.
                    self.sock = self._context.wrap_socket(
                        self.sock,
                        server_hostname=self._tunnel_host or self.host,
                        do_handshake_on_connect=False,
                    )
                    handler.sock = self.sock
                    runner._check_active(handler.stop, handler.deadline)
                    self.sock.do_handshake()
                    runner._check_active(handler.stop, handler.deadline)

            def _tunnel(self):
                handler.sock = self.sock
                runner._check_active(handler.stop, handler.deadline)
                return super()._tunnel()

        return super().do_open(Connection, req, **kwargs)

    def interrupt(self):
        sock = self.sock
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
            # makefile() defers close while a buffered read is pending. On
            # Winsock shutdown alone may leave that read asleep in select().
            if os.name == "nt" and (fd := sock.detach()) != -1:
                socket.close(fd)
        except OSError:
            pass


def _gemini_request(request, stop, deadline):
    handler = _GeminiHandler(stop, deadline)
    result = Future()

    def transfer():
        try:
            # Keep the default system/environment proxy discovery. A request
            # cannot follow redirects with the credential or the work packet.
            opener = urllib.request.build_opener(handler)
            content = bytearray()
            limit = 2 * 1024 * 1024
            with opener.open(request, timeout=runner._check_active(stop, deadline)) as reply:
                while True:
                    runner._check_active(stop, deadline)
                    chunk = reply.read(min(64 * 1024, limit + 1 - len(content)))
                    runner._check_active(stop, deadline)
                    if not chunk:
                        break
                    content.extend(chunk)
                    _need(len(content) <= limit)
            result.set_result(content)
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    exc.close()
                except OSError:
                    pass
            result.set_exception(exc)

    # A DNS lookup has no socket to close. Keep it off the worker slot too.
    threading.Thread(target=transfer, name="gemini-http", daemon=True).start()
    try:
        while not result.done():
            wait([result], timeout=min(0.02, runner._check_active(stop, deadline)))
        runner._check_active(stop, deadline)
        return result.result()
    finally:
        if not result.done():
            handler.interrupt()


def _gemini_text(data):
    def text(parts):
        if isinstance(parts, str):
            return parts.strip()
        if isinstance(parts, dict):
            parts = [parts]
        if not isinstance(parts, list):
            return ""
        return "".join(
            p["text"] for p in parts
            if isinstance(p, dict) and p.get("type", "text") == "text" and isinstance(p.get("text"), str)
        ).strip()

    if not isinstance(data, dict):
        return ""
    for steps in (data.get("steps"), data.get("outputs")):
        if isinstance(steps, list):
            for step in reversed(steps):
                if isinstance(step, dict) and step.get("type") == "model_output":
                    if body := text(step.get("content", step.get("text"))):
                        return body
                    break  # Never fall back to an earlier step's provisional answer.
    return text(data.get("outputs"))


def run_gemini(profile, api_key, prompt, on_event, stop, schema=None, *, timeout=None):
    start = time.monotonic()
    key = _key(api_key)
    validate_profile(profile)
    deadline = start + (
        timeout if timeout is not None and timeout > 0 else runner.timeout_for_effort(profile.get("effort"))
    )
    _need(profile["provider"] == "gemini" and isinstance(prompt, str) and prompt.strip())
    body = dict(
        model=profile["model"],
        input=prompt,
        store=False,
        generation_config=dict(thinking_level=profile["effort"]),
    )
    if schema is not None:
        body["response_format"] = dict(type="text", mime_type="application/json", schema=schema)
    runner._check_active(stop, deadline)
    on_event("正在提交独立 Gemini 任务")
    try:
        raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        _need(key.encode("ascii") not in raw, _BAD_KEY)
        request = urllib.request.Request(
            GEMINI_URL, data=raw, method="POST", headers={"Content-Type": "application/json"}
        )
        request.add_unredirected_header("x-goog-api-key", key)
        content = _gemini_request(request, stop, deadline)
        data = json.loads(content)
        _need(not data.get("error") and data.get("status", "completed") == "completed")
        text = _gemini_text(data)
        _need(text and len(text.encode("utf-8")) <= 512 * 1024 and key not in text)
        if schema is not None:
            parsed = json.loads(text)
            _need(key not in json.dumps(parsed, ensure_ascii=False))
        usage = data.get("usage") or {}
        counts = []
        metrics = {}
        for field, title in (("input", "输入"), ("output", "输出"), ("thought", "思考")):
            n = usage.get(f"total_{field}_tokens")
            if type(n) is int and 0 <= n < 2**53:
                counts.append(f"{title} {n}")
                metrics[field] = n
    except urllib.error.HTTPError as error:
        runner._check_active(stop, deadline)
        message = _GEMINI_HTTP_ERRORS.get(error.code, _GEMINI_REJECTED)
        raise RuntimeError(message) from None
    except Exception:
        # Transport, TLS, JSON and HTTP details are never copied into exception messages.
        runner._check_active(stop, deadline)
        raise RuntimeError(_GEMINI_FAILURE) from None
    runner._check_active(stop, deadline)
    on_event("Gemini 已返回，核验交付内容")
    tokens = " / ".join(counts) + " tokens" if counts else "未返回用量"
    metrics["elapsedMs"] = round((time.monotonic() - start) * 1000)
    return dict(
        text=text,
        engine=label(profile),
        usage=metrics,
        proof=f"{tokens} · 耗时 {metrics['elapsedMs'] / 1000:.1f} 秒",
    )
