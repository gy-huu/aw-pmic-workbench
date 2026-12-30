"""One real Codex invocation per worker turn. No stored sessions, tools or project cwd."""

import json
import os
from pathlib import Path
import queue
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import tomllib
from typing import NamedTuple


MODEL = "gpt-6.3-astra"
FAST_INGEST_MODELS = ("gpt-6-luna", "gpt-5.6-luna", "gpt-6.2-sol")
_ORIGINAL_MODEL = MODEL
_ORIGINAL_LABEL = "GPT-6.3 Astra"
_DEFAULT_TIMEOUT = 420
TIMEOUT = _DEFAULT_TIMEOUT
EFFORT_TIMEOUTS = {"low": _DEFAULT_TIMEOUT, "medium": _DEFAULT_TIMEOUT, "high": 660, "xhigh": 1200}
_CONFIG_LIMIT = 16 * 1024
_CODEX_CONFIG_LIMIT = 256 * 1024
_MODELS_CACHE_LIMIT = 4 * 1024 * 1024
_INGEST_MODEL_LOCK = threading.Lock()
_INGEST_MODEL_CACHE = None
_EXE_LOCK = threading.Lock()
_EXE_CACHE = None
_PROFILE_LOCK = threading.Lock()
_CREATE_SUSPENDED = 0


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _CREATE_SUSPENDED = 0x00000004
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD
    )
    _kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _resume_process = ctypes.WinDLL("ntdll").NtResumeProcess
    _resume_process.argtypes = (wintypes.HANDLE,)
    _resume_process.restype = wintypes.LONG

    class _WindowsJob:
        """Own the CLI and all descendants, including inherited pipe handles."""

        def __init__(self, proc):
            self.handle = _kernel.CreateJobObjectW(None, None)
            if not self.handle:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                limits = _ExtendedLimits()
                limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if not _kernel.SetInformationJobObject(
                    self.handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    ctypes.byref(limits), ctypes.sizeof(limits),
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
                process = int(proc._handle)
                if not _kernel.AssignProcessToJobObject(self.handle, process):
                    raise ctypes.WinError(ctypes.get_last_error())
                # Popen closes the initial thread handle. Resume through its process
                # handle only after assignment so no early descendants can escape.
                if _resume_process(process) < 0:
                    raise OSError("Unable to resume Codex")
            except BaseException:
                self.close()
                raise

        def close(self):
            if self.handle:
                try:
                    _kernel.TerminateJobObject(self.handle, 1)
                finally:
                    _kernel.CloseHandle(self.handle)
                    self.handle = None


class ModelProfile(NamedTuple):
    """Resolved once per service process. None means an explicit CLI default."""

    model: str | None
    tier: str | None
    error: str = ""

    @property
    def label(self):
        if self.error:
            return "模型配置无效"
        model = self.model or "CLI 默认模型"
        if model == _ORIGINAL_MODEL:
            model = _ORIGINAL_LABEL
        tier = {"fast": "Fast", "priority": "Priority"}.get(self.tier, "CLI 默认档位")
        return f"{model} · {tier}"

    @property
    def engine(self):
        # Preserve the pre-0.9 receipt for the original model and tier.
        if self.model == _ORIGINAL_MODEL and self.tier == "fast":
            return "Codex · " + _ORIGINAL_LABEL
        return "Codex · " + self.label

    def arguments(self, effort="medium"):
        if self.error:
            raise RuntimeError(self.error)
        if effort not in ("low", "medium", "high", "xhigh") or self.tier not in (None, "fast", "priority", "default"):
            raise RuntimeError("Codex 强度或服务档位无效。")
        args = []
        if self.model not in (None, "default"):
            args.extend(["-m", self.model])
        args.extend(["-c", f'model_reasoning_effort="{effort}"'])
        if self.tier in ("fast", "priority"):
            args.extend(["-c", 'service_tier="priority"'])
        return args


_PROFILE: ModelProfile | None = None


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def _is_disallowed_reparse(path, info):
    """Only IO_REPARSE_TAG_CLOUD through CLOUD_F may mark ordinary local files."""
    if (path.is_symlink() or stat.S_ISLNK(info.st_mode)
            or (hasattr(path, "is_junction") and path.is_junction())):
        return True
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return (getattr(info, "st_reparse_tag", 0) & 0xFFFF0FFF) != 0x9000001A
    return False


def _read_model_config(local):
    if local is None:
        return {}
    base = Path(local)
    if not base.is_absolute() or str(base).startswith(("\\\\", "//")):
        raise ValueError("local directory required")
    path = base / "AW-Workers" / "config.json"
    try:
        info = _plain_path(path, file=True)
    except FileNotFoundError:
        return {}
    if info is None or info.st_size > _CONFIG_LIMIT:
        raise ValueError("invalid configuration file")
    with path.open("rb") as stream:
        raw = stream.read(_CONFIG_LIMIT + 1)
    if len(raw) > _CONFIG_LIMIT:
        raise ValueError("oversized configuration")
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
    if not isinstance(data, dict) or data.keys() - {"model", "tier", "service_tier"}:
        raise ValueError("unexpected configuration fields")
    if "service_tier" in data:
        if "tier" in data:
            raise ValueError("ambiguous tier")
        data["tier"] = data.pop("service_tier")
    return data


def load_model_profile(environ):
    """Resolve the two allowed fields. Never expose input strings in diagnostics."""
    try:
        fields = _read_model_config(environ.get("LOCALAPPDATA"))
    except (OSError, ValueError, RecursionError):
        return ModelProfile(
            None, None, "模型配置无效，请检查本机 AW-Workers/config.json 的字段、格式和读取权限。"
        )
    model = environ.get("AW_CODEX_MODEL", fields.get("model", MODEL))
    tier = environ.get("AW_CODEX_TIER", fields.get("tier", "fast"))
    if (
        not isinstance(model, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", model)
        or re.match(r"(?:sk[-_]|gh[pousr]_|github_pat_|bearer[-_.]|AIza)", model, re.I)
    ):
        field = "AW_CODEX_MODEL" if "AW_CODEX_MODEL" in environ else "config.json 的 model"
        return ModelProfile(None, None, f"模型配置无效，请检查 {field}，只填写模型标识或 default。")
    if tier not in ("fast", "priority", "default"):
        field = "AW_CODEX_TIER" if "AW_CODEX_TIER" in environ else "config.json 的 tier 或 service_tier"
        return ModelProfile(None, None, f"模型配置无效，请检查 {field}，只支持 priority、fast 或 default。")
    return ModelProfile(None if model == "default" else model, None if tier == "default" else tier)


def model_profile():
    """Pin the same local choices for the UI, queued turns and their receipts."""
    global _PROFILE
    if _PROFILE is None:
        with _PROFILE_LOCK:
            if _PROFILE is None:
                _PROFILE = load_model_profile(os.environ)
    return _PROFILE


def model_label():
    return model_profile().label


def model_status(enabled, warning=""):
    """Shared, non-throwing projection for the full and incremental state APIs."""
    profile = model_profile()
    if profile.error:
        warning = (profile.error + "修正后重启工作台，已有记录仍可查阅。 " + (warning or "")).strip()
    return dict(model=profile.label, enabled=bool(enabled and not profile.error), warning=warning)


def _package_names():
    """WindowsApps may permit opening a known package but deny listing its parent."""
    try:
        import winreg

        key = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as packages:
            for i in range(winreg.QueryInfoKey(packages)[0]):
                name = winreg.EnumKey(packages, i)
                if re.fullmatch(r"OpenAI\.Codex_[a-zA-Z0-9._-]+", name):
                    yield name
    except (ImportError, OSError):
        return


def _plain_path(path, *, file=False):
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")) or ".." in path.parts:
        return None
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        expected = stat.S_ISREG if file and item == path else stat.S_ISDIR
        if not expected(info.st_mode) or _is_disallowed_reparse(item, info):
            return None
    if path.resolve(strict=True) == path:
        return info


def _codex_path(env, name):
    env = os.environ if env is None else env
    if env.get("CODEX_HOME"):
        return Path(env["CODEX_HOME"]) / name
    home = env.get("USERPROFILE") or env.get("HOME")
    return Path(home) / ".codex" / name if home else None


def _select_ingest_model(data):
    models = data.get("models", data) if isinstance(data, dict) else data
    if not isinstance(models, list):
        return None
    available = set()
    for model in models:
        if not isinstance(model, dict):
            continue
        slug = model.get("slug") or model.get("id")
        if slug not in FAST_INGEST_MODELS:
            continue
        if "supported_reasoning_levels" in model:
            levels = model["supported_reasoning_levels"]
            if not isinstance(levels, list) or not levels:
                continue
            efforts = [level.get("effort") if isinstance(level, dict) else level for level in levels]
            if "low" not in efforts:
                continue
        available.add(slug)
    return next((slug for slug in FAST_INGEST_MODELS if slug in available), None)


def fast_ingest_model(env=None) -> str | None:
    """Discover an optional fast model from the local CLI cache without starting Codex."""
    global _INGEST_MODEL_CACHE
    try:
        cache_path = _codex_path(env, "models_cache.json")
        if not cache_path:
            return None
        with _INGEST_MODEL_LOCK:
            info = _plain_path(cache_path, file=True)
            if not info or not 0 < info.st_size <= _MODELS_CACHE_LIMIT:
                return None
            stamp = (cache_path, info.st_mtime_ns, info.st_size, info.st_ino)
            if _INGEST_MODEL_CACHE is None or _INGEST_MODEL_CACHE[0] != stamp:
                with cache_path.open("rb") as stream:
                    raw = stream.read(info.st_size + 1)
                if len(raw) != info.st_size:
                    return None
                try:
                    data = json.loads(raw.decode("utf-8-sig"))
                except ValueError:
                    # A readable but malformed snapshot stays unusable until its stamp changes.
                    _INGEST_MODEL_CACHE = (stamp, None)
                else:
                    _INGEST_MODEL_CACHE = (stamp, _select_ingest_model(data))
            return _INGEST_MODEL_CACHE[1]
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def _http_only_transport_args(env=None):
    """Honor an explicit WebSocket opt-out without forwarding user config to Codex."""
    config_path = _codex_path(env, "config.toml")
    if not config_path:
        return []

    try:
        info = _plain_path(config_path, file=True)
        if not info or not 0 < info.st_size <= _CODEX_CONFIG_LIMIT:
            return []
        with config_path.open("rb") as stream:
            raw = stream.read(_CODEX_CONFIG_LIMIT + 1)
        if len(raw) != info.st_size:
            return []
        cfg = tomllib.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError, RuntimeError):
        return []

    provider_key = cfg.get("model_provider")
    providers = cfg.get("model_providers")
    if not isinstance(provider_key, str) or not provider_key or not isinstance(providers, dict):
        return []
    provider = providers.get(provider_key)
    if (
        not isinstance(provider, dict)
        or provider.get("supports_websockets") is not False
        or provider.get("wire_api", "responses") != "responses"
        or provider.get("base_url")
        or provider.get("env_key") not in (None, "OPENAI_API_KEY")
        or provider.get("http_headers")
        or provider.get("env_http_headers")
    ):
        return []
    return [
        "-c", 'model_provider="openai_http"',
        "-c", 'model_providers.openai_http.name="OpenAI HTTP only"',
        "-c", 'model_providers.openai_http.wire_api="responses"',
        "-c", 'model_providers.openai_http.supports_websockets=false',
        "-c", 'model_providers.openai_http.requires_openai_auth=true',
    ]


def _windows_exe(environ):
    candidates = []
    for root, relative, pattern, tail in (
        ("LOCALAPPDATA", "OpenAI/Codex/bin", "*", "codex.exe"),
        ("ProgramFiles", "WindowsApps", "OpenAI.Codex_*", "app/resources/codex.exe"),
    ):
        if not environ.get(root):
            continue
        base = Path(environ[root]) / relative
        folders = set()
        try:
            if not _plain_path(base):
                continue
            folders.update(base.glob(pattern))
        except PermissionError:
            # WindowsApps can deny access to the directory itself. Registered
            # executables below must still pass the full path and file checks.
            pass
        except (OSError, RuntimeError):
            continue
        if root == "ProgramFiles":
            folders.update(base / name for name in _package_names())
        for folder in folders:
            path = folder / tail
            try:
                info = _plain_path(path, file=True)
                if info and os.access(path, os.X_OK):
                    candidates.append((info.st_mtime_ns, str(path)))
            except (OSError, RuntimeError):
                continue
    return max(candidates, default=(0, None))[1]


def _resolve_exe():
    if os.name != "nt":
        return shutil.which("codex")
    folders = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = entry.strip().strip("\"'").strip()
        if re.match(r"^[A-Za-z]:[\\/]", folder) and ".." not in Path(folder).parts:
            folders.append(folder)
    if folders:
        try:
            found = shutil.which("codex.exe", path=os.pathsep.join(folders))
            if found:
                # Windows which() can prepend cwd or append a PATHEXT suffix.
                path = Path(found)
                if (path in (Path(folder) / "codex.exe" for folder in folders)
                        and _plain_path(path, file=True) and os.access(found, os.X_OK)):
                    return found
        except (OSError, RuntimeError, ValueError):
            pass
    return _windows_exe(os.environ)


def _exe():
    """Cache successful lookups only. Recheck Windows path safety on every use."""
    global _EXE_CACHE
    with _EXE_LOCK:
        env = tuple(os.environ.get(k) for k in ("CODEX_CLI", "PATH", "PATHEXT", "LOCALAPPDATA", "ProgramFiles"))
        key = (os.name, env, shutil.which, _windows_exe)
        now = time.monotonic()
        if _EXE_CACHE is not None:
            previous, stamp, path = _EXE_CACHE
            if key == previous and 0 <= now - stamp < 15:
                try:
                    valid = _plain_path(Path(path), file=True) if os.name == "nt" else os.path.isfile(path)
                    if valid and os.access(path, os.X_OK):
                        return path
                except (OSError, RuntimeError, ValueError):
                    pass
        path = _resolve_exe()
        _EXE_CACHE = (key, now, path) if path and Path(path).is_absolute() else None
        return path


def available():
    """Check local configuration and CLI presence only, without launching it."""
    return not model_profile().error and bool(_exe())


def timeout_for_effort(effort: str | None) -> int | float:
    if TIMEOUT != _DEFAULT_TIMEOUT:
        return TIMEOUT
    return EFFORT_TIMEOUTS.get(effort, TIMEOUT)


_CODEX_ERRORS = (
    (
        ("401", "unauthorized", "login required", "not logged in", "authentication"),
        "Codex 登录已失效。请在本机核对登录状态。",
    ),
    (("429", "rate limit", "usage limit", "quota"), "模型额度或调用频率受限，请稍后再试。"),
    (("context_length", "context window", "context limit"), "输入超出模型窗口，请拆分任务。"),
    (("schema", "response_format"), "模型未接受输出格式，请检查任务模板。"),
    (
        ("not supported", "unsupported", "model_not_found", "service_tier", "service tier"),
        "模型或选项不可用，请核对所选模型、服务档位、Codex 版本和授权。",
    ),
    (
        ("timeout", "timed out", "error sending request", "network error", "disconnected"),
        "模型连接中断或超时，请确认网络后再试。",
    ),
)
_CODEX_FAILURE = "Codex 没有正常完成，请检查本机登录、模型授权和网络。"
_STOPPED = "任务已停止。"
TIMEOUT_ERROR = "任务达到执行时限，已停止本次调用。"
_EMPTY_PROMPT = "任务内容为空。"
_INVALID_SCHEMA = "输出格式需要 JSON Schema 对象。"
_CLI_MISSING = "本机找不到 Codex CLI。"
_CLI_DENIED = "无法启动 Codex CLI，请核对本机执行权限。"
_IO_FAILURE = "任务输入输出未完整传输，未计入交付。"
_OVERSIZE_RESULT = "结果大于 512 KiB，已停止导入。请按独立产物拆分任务。"
_EMPTY_RESULT = "Codex 返回空内容，未计入交付。"
_INVALID_JSON = "模型交付内容不是有效 JSON。"
_EXECUTION_FAILURE = "Codex 执行环境或输入格式异常，请检查本机 CLI 和输出模板。"

# Only fixed diagnostics may cross the queue boundary, never CLI output.
SAFE_ERRORS = frozenset({
    *(msg for _, msg in _CODEX_ERRORS), _CODEX_FAILURE, _STOPPED, TIMEOUT_ERROR,
    _EMPTY_PROMPT, _INVALID_SCHEMA, _CLI_MISSING, _CLI_DENIED, _IO_FAILURE,
    _OVERSIZE_RESULT, _EMPTY_RESULT, _INVALID_JSON, _EXECUTION_FAILURE,
})


def _safe_error(raw):
    s = str(raw).lower()
    for terms, msg in _CODEX_ERRORS:
        if any(t in s for t in terms):
            return msg
    return _CODEX_FAILURE


def _check_active(stop, deadline):
    if stop.is_set():
        raise RuntimeError(_STOPPED)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError(TIMEOUT_ERROR)
    return remaining


def _close_pipe(stream, io_failed):
    try:
        stream.close()
    except (OSError, ValueError):
        io_failed.set()


def _read(stream, events, io_failed):
    # Only parse lifecycle events. Never expose raw CLI logs or intermediate reasoning.
    try:
        for raw in iter(lambda: stream.readline(262145), b""):
            if len(raw) > 262144:
                while raw and not raw.endswith(b"\n"):
                    raw = stream.readline(262145)
                continue
            try:
                event = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                continue
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                continue
            if event["type"] in {
                "thread.started",
                "turn.started",
                "error",
                "turn.completed",
                "turn.failed",
            }:
                if events.qsize() > 110 and event["type"] not in ("turn.completed", "turn.failed"):
                    continue
                events.put(event)
    except (OSError, ValueError):
        io_failed.set()
    finally:
        _close_pipe(stream, io_failed)
        events.put(None)


def _write(stream, data, stop, deadline, io_failed):
    try:
        # The task may have been cancelled between thread.start() and this turn.
        if not stop.is_set() and time.monotonic() < deadline:
            if stream.write(data) != len(data):
                io_failed.set()
    except (OSError, ValueError):
        io_failed.set()
    finally:
        _close_pipe(stream, io_failed)


def _reap(proc, reader, writer, io_failed):
    # Terminate the owned child first. Closing a buffered pipe in the caller
    # while its I/O thread is blocked can otherwise deadlock cancellation.
    try:
        if proc.poll() is None:
            proc.kill()
    finally:
        try:
            proc.wait(timeout=5)
        finally:
            until = time.monotonic() + 2
            for thread, stream in ((reader, proc.stdout), (writer, proc.stdin)):
                if thread is None or thread.ident is None:
                    _close_pipe(stream, io_failed)
                else:
                    thread.join(timeout=max(0, until - time.monotonic()))
                    if thread.is_alive():
                        io_failed.set()


def run(prompt, on_event, stop, schema=None, *, profile=None, effort="medium", timeout: float | None = None):
    """Return text, engine and a redacted receipt only after a completed real turn."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise RuntimeError(_EMPTY_PROMPT)
    if schema is not None and not isinstance(schema, dict):
        raise RuntimeError(_INVALID_SCHEMA)
    if stop.is_set():
        raise RuntimeError(_STOPPED)
    profile = profile or model_profile()
    model_args = profile.arguments(effort)
    exe = _exe()
    if not exe:
        raise RuntimeError(_CLI_MISSING)
    start = time.monotonic()
    deadline = start + (timeout if timeout is not None and timeout > 0 else timeout_for_effort(effort))
    try:
        data = prompt.encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="worker-turn-", ignore_cleanup_errors=True) as folder:
            output = Path(folder) / "result.txt"
            cmd = [
                exe,
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--disable",
                "apps",
                "--disable",
                "plugins",
                "--disable",
                "shell_tool",
                "--disable",
                "memories",
                "--disable",
                "multi_agent",
                "--disable",
                "unified_exec",
                # 0.167 can advertise cached web search and the local image
                # viewer even when no --search flag or shell tool is present.
                "-c",
                'web_search="disabled"',
                "--disable",
                "view_image",
                "--disable",
                "image_generation",
                "--disable",
                "goals",
                "--disable",
                "multi_agent_v2",
                "--disable",
                "sleep_tool",
                *model_args,
                *_http_only_transport_args(),
                "--json",
                "--color",
                "never",
                "--output-last-message",
                str(output),
            ]
            if schema is not None:
                spec = Path(folder) / "format.json"
                spec.write_text(
                    json.dumps(schema, ensure_ascii=False, allow_nan=False), encoding="utf-8"
                )
                cmd.extend(["--output-schema", str(spec)])
            cmd.append("-")
            events = queue.SimpleQueue()
            error = ""
            tid = ""
            usage = {}
            completed = False
            failed = False
            io_failed = threading.Event()
            reader = writer = None
            job = None
            _check_active(stop, deadline)
            on_event("正在启动独立 Codex 任务")
            _check_active(stop, deadline)
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=folder,
                    env={k: v for k, v in os.environ.items() if k.upper() not in ("GEMINI_API_KEY", "GOOGLE_API_KEY")},
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | _CREATE_SUSPENDED,
                )
            except FileNotFoundError:
                raise RuntimeError(_CLI_MISSING) from None
            except PermissionError:
                raise RuntimeError(_CLI_DENIED) from None
            try:
                _check_active(stop, deadline)
                if _CREATE_SUSPENDED:
                    job = _WindowsJob(proc)
                reader = threading.Thread(
                    target=_read, args=(proc.stdout, events, io_failed), daemon=True
                )
                writer = threading.Thread(
                    target=_write, args=(proc.stdin, data, stop, deadline, io_failed), daemon=True
                )
                reader.start()
                _check_active(stop, deadline)
                writer.start()
                eof = False
                while not eof or proc.poll() is None:
                    remaining = _check_active(stop, deadline)
                    if job is not None and proc.poll() is not None:
                        # An orphan may still hold stdout open. Reap it now so
                        # the reader can drain the CLI's final events and see EOF.
                        job.close()
                    try:
                        ev = events.get(timeout=min(0.15, remaining))
                    except queue.Empty:
                        continue
                    _check_active(stop, deadline)
                    if ev is None:
                        eof = True
                        continue
                    kind = ev["type"]
                    if kind == "thread.started":
                        name = str(ev.get("thread_id", ""))
                        if re.fullmatch("[a-fA-F0-9-]{12,64}", name):
                            tid = name[-12:]
                        on_event("独立会话已建立")
                    elif kind == "turn.started":
                        on_event("已提交，等待模型响应")
                    elif kind == "error":
                        error = _safe_error(ev.get("message"))
                        retry = re.search(r"Reconnecting\.*\s+(\d{1,3}/\d{1,3})", str(ev.get("message")))
                        if retry:
                            on_event("网络重连 " + retry.group(1) + "，等待 Codex 回应")
                    elif kind == "turn.failed":
                        failed = True
                        error = _safe_error(ev.get("error"))
                    elif kind == "turn.completed":
                        completed = True
                        usage = ev.get("usage") or {}
                        on_event("模型已返回，核验交付内容")
            finally:
                try:
                    if job is not None:
                        job.close()
                finally:
                    _reap(proc, reader, writer, io_failed)
            _check_active(stop, deadline)
            if failed or proc.returncode or not completed or not output.is_file():
                raise RuntimeError(error or _safe_error(""))
            if io_failed.is_set():
                raise RuntimeError(_IO_FAILURE)
            if output.stat().st_size > 512 * 1024:
                raise RuntimeError(_OVERSIZE_RESULT)
            text = output.read_text(encoding="utf-8-sig").strip()
            _check_active(stop, deadline)
            if not text:
                raise RuntimeError(_EMPTY_RESULT)
            if schema is not None:
                try:
                    json.loads(text)
                except ValueError:
                    raise RuntimeError(_INVALID_JSON) from None
            receipt = ["会话尾号 " + tid] if tid else []
            metrics = {}
            if isinstance(usage, dict) and all(
                type(usage.get(k)) is int and 0 <= usage[k] < 2**53 for k in ("input_tokens", "output_tokens")
            ):
                receipt.append(f"输入 {usage['input_tokens']} / 输出 {usage['output_tokens']} tokens")
                metrics.update(input=usage["input_tokens"], output=usage["output_tokens"])
                if type(usage.get("reasoning_output_tokens")) is int and 0 <= usage["reasoning_output_tokens"] < 2**53:
                    metrics["thought"] = usage["reasoning_output_tokens"]
            metrics["elapsedMs"] = round((time.monotonic() - start) * 1000)
            receipt.append(f"耗时 {metrics['elapsedMs'] / 1000:.1f} 秒")
            result = dict(text=text, engine=profile.engine, proof=" · ".join(receipt), usage=metrics)
        # Cancellation during temp-directory cleanup also invalidates this turn.
        _check_active(stop, deadline)
        return result
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError):
        _check_active(stop, deadline)
        raise RuntimeError(_EXECUTION_FAILURE) from None
