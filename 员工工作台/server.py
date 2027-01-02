"""Loopback-only interactive team. Running this never installs background jobs."""

import sys, os, threading, webbrowser, secrets, json, time, argparse
import base64
import hashlib
import http.client
import urllib.error
import urllib.request
from contextlib import contextmanager, nullcontext
from html.parser import HTMLParser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, quote
import sqlite3
import logging
import socket
import uuid
import core_jobs
import jobs
import desk_access
import runner

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "AW-Workers"
PORT = 18743
CORE_PORT = 18745
PMIC_PORT = 18746
HEALTH_TIMEOUT = 1.0
HEALTH_LIMIT = 32 * 1024
CORE_MANUAL = ("docs/核心工作台.md", "text/plain")
PMIC_MANUALS = (
    ("工程师使用指南.html", "text/html"),
    ("docs/工程师使用指南.html", "text/html"),
    ("docs/PMIC工程师使用指南.md", "text/plain"),
    CORE_MANUAL,
)


def _edition_marker(path, expected):
    return path.is_file() and not path.is_symlink() and path.read_bytes() == expected


CORE_ONLY = _edition_marker(ROOT.parent / "CORE_ONLY", b"aw.core.v1")
PMIC_ONLY = _edition_marker(ROOT.parent / "PMIC_ONLY", b"aw.pmic.v1")
PMIC_BRANDING = (
    ("AW · 研发核心工作台 V1.3", "AW · PMIC辅助工作台 V1.0 正式版"),
    ("AW 研发核心工作台 V1.3", "AW PMIC辅助工作台 V1.0 正式版"),
    ("AW 研发工作台", "AW PMIC辅助工作台"),
    ("CORE / 1.3", "PMIC / 1.0 正式版"),
    ('<body class="aw-core">', '<body class="aw-core" data-edition="pmic">'),
    ("首次访问、服务重启或登录过期后，研发专用版请双击“打开核心工作台.cmd”。完整协同版可从“AW-Desk.exe”进入。",
     "首次访问、服务重启或登录过期后，请双击桌面「PMIC辅助工作台」图标或从右下角系统托盘打开工作台。"),
)
EDA_TOOL_ASSETS = {
    "/eda-tools/template_geometry.json": (
        "EDA导出工具/模板/原理图与版图标准模板.geometry.json", "application/json", "template_geometry.json"
    ),
    "/eda-tools/template_waveform.csv": (
        "EDA导出工具/模板/仿真波形标准模板.csv", "text/csv", "template_waveform.csv"
    ),
    "/eda-tools/virtuoso_export.il": ("EDA导出工具/virtuoso_export.il", "text/plain", "virtuoso_export.il"),
    "/eda-tools/virtuoso_to_aw.py": ("EDA导出工具/virtuoso_to_aw.py", "text/plain", "virtuoso_to_aw.py"),
    "/eda-tools/spectre_to_aw_csv.py": ("EDA导出工具/spectre_to_aw_csv.py", "text/plain", "spectre_to_aw_csv.py"),
}
CORE_ASSETS = {
    "/core": ("core.html", "text/html"),
    "/core.css": ("core.css", "text/css"),
    "/core.js": ("core.js", "application/javascript"),
    "/core_collab.js": ("core_collab.js", "application/javascript"),
    "/core_knowledge.js": ("core_knowledge.js", "application/javascript"),
    "/core_knowledge.css": ("core_knowledge.css", "text/css"),
    "/core_review.js": ("core_review.js", "application/javascript"),
    "/core_review.css": ("core_review.css","text/css"),
    "/design_view.js": ("design_view.js","application/javascript"),
    "/design_view.css": ("design_view.css","text/css"),
}
ASSETS = {
    **CORE_ASSETS,
    "/entry": ("entry.html", "text/html"),
    "/receive": ("index.html","text/html"),
    "/local_bridge.js": ("local_bridge.js", "application/javascript"),
    "/long_report.js": ("long_report.js", "application/javascript"),
    "/access.js": ("access.js", "application/javascript"),
    "/calc.js": ("calc.js", "application/javascript"),
    "/calc.css": ("calc.css", "text/css"),
    "/engineering": ("engineering.html", "text/html"),
    "/engineering.js": ("engineering.js", "application/javascript"),
    "/engineering.css": ("engineering.css", "text/css"),
    "/packets.js": ("packets.js", "application/javascript"),
    "/packets.css": ("packets.css", "text/css"),
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/office.js": ("office.js", "application/javascript"),
    "/centers.js": ("centers.js", "application/javascript"),
    "/centers.css": ("centers.css", "text/css"),
    "/ui.js": ("ui.js", "application/javascript"),
    "/ui.css": ("ui.css", "text/css"),
    "/manual": ("使用手册.md", "text/plain"),
    "/teamdesk": ("teamdesk.html", "text/html"),
    "/teamdesk.css": ("teamdesk.css", "text/css"),
}


class _AttachmentSlots(threading.BoundedSemaphore):
    @property
    def busy(self):
        # Inspect the count under the semaphore's own condition without
        # temporarily taking a parser or export slot away from a real request.
        with self._cond:
            return self._value < self._initial_value


ATTACH = _AttachmentSlots(2)
_LOCAL_SERVICE = threading.Lock()
_ENGINEERING_ACTIONS = ("probe", "inventory", "rc")


def _read_regular_package_file(path, limit=4 * 1024 * 1024):
    """Read a fixed package path only. Treat unsafe or changing assets as missing."""
    try:
        info = runner._plain_path(path, file=True)
        if info is None or info.st_nlink != 1 or info.st_size > limit:
            return None
        with path.open("rb") as source:
            opened = os.fstat(source.fileno())
            if not os.path.samestat(info, opened) or opened.st_nlink != 1:
                return None
            data = source.read(info.st_size + 1)
        return data if len(data) == info.st_size else None
    except (OSError, RuntimeError):
        return None


class _GuideScripts(HTMLParser):
    """Hash only complete, attribute-free scripts, ignoring comments and other raw text."""

    def __init__(self):
        super().__init__()
        self.script = None
        self.hashes = {}

    def handle_starttag(self, tag, attrs):
        if tag == "script" and not attrs:
            self.script = []

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.script is not None:
            digest = hashlib.sha256("".join(self.script).encode("utf-8")).digest()
            self.hashes[base64.b64encode(digest).decode("ascii")] = None
            self.script = None


def _manual_script_hash(html):
    parser = _GuideScripts()
    try:
        # HTML normalizes CRLF and lone CR before CSP hashing.
        parser.feed(html.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n"))
        parser.close()
    except (UnicodeError, ValueError, AssertionError):
        return ""
    return "".join(f" 'sha256-{digest}'" for digest in parser.hashes)


class EngineeringConflict(ValueError):
    """Only controlled public messages are sent back to the browser."""


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _engineering_request(raw):
    data = json.loads(raw.decode("utf8"), object_pairs_hook=_unique_fields)
    if type(data) is not dict or set(data) != {"action", "requestId"}:
        raise ValueError
    action, rid = data["action"], data["requestId"]
    if action not in _ENGINEERING_ACTIONS or type(rid) is not str or len(rid) not in (32, 36):
        raise ValueError
    parsed = uuid.UUID(rid)
    if rid.lower() not in (str(parsed), parsed.hex):
        raise ValueError
    return action, rid


def handoff(desk, ident, rev):
    with desk.lock:
        t = desk.rows.get(ident)
        jobs.need(t and jobs.accepted(t) and str(t["rev"]) == rev, "工作版本有变化，请刷新后核对")
        jobs.need(not t.get("mathPending") and not t.get("open_findings") and not t.get("releasedWithRisks")
                  and not t.get("collaborationScope") and not t.get("collaborate"),
                  "未决稿或本部协作材料不可作为普通交接单。")
        result = jobs.current(t)
        jobs.need(result, "尚无可交接成果")
        agent = jobs.team.ROLES[t["worker"]]
        lines = [
            "# 部门交接 · " + t["title"],
            "",
            "**交付物待收件方独立核实。此文件不能代替签名、部门会审或执行授权。**",
            "",
            "项目　" + t["project"],
            "",
            "任务　" + ident + " / V" + str(result["version"]) + " · " + result["at"],
            "",
            "产出岗位　"
            + agent["center"]
            + " / "
            + agent["department"]
            + " / "
            + agent["name"]
            + " · "
            + agent["role"],
            "",
            "本版确认　" + ("本机操作者已确认材料" if t["state"] == "approved" else "未获具名人工签署"),
            "",
            "原文指纹　" + jobs.digest(result["text"]),
            "",
            "## 验收要求",
            "",
            t["accept"],
            "",
            "## 本版原文",
            "",
            result["text"],
            "",
            "## 接收部门核对",
            "",
            "请补齐来源版本、接收岗位、允许动作、接口差异、回验条件及截止时间。跨电路和版图的接口改动须双方在同一版本上核对。",
        ]
        return ("\n".join(lines) + "\n").encode("utf-8"), ident + "-v" + str(result["version"]) + ".md"


def parse_document(body):
    if not ATTACH.acquire(blocking=False):
        raise ValueError("已有两份材料正在解析，请稍后再试")
    try:
        name = body.get("name")
        if not isinstance(name, str) or name.lower().split(".")[-1] not in (
            "txt",
            "md",
            "csv",
            "json",
            "xlsx",
            "docx",
            "pdf",
        ):
            raise ValueError("请选择 UTF-8 文本、CSV、JSON、Excel、Word 或文本 PDF")
        location = str(ROOT.parent / "部门协作")
        if location not in sys.path:
            sys.path.append(location)
        import work, intake

        name, blob = work.attachment({"file": body})
        segments, warnings = intake.sections(name, blob, "")
        msg = "\n".join("[" + s["loc"] + "] " + " | ".join(s["cells"]) for s in segments)
        if not msg.strip():
            raise ValueError("未读出文字，请检查文件是否受保护、为扫描件或缺少 PDF 解析支持。")
        return dict(ok=True, text=name + "\n" + msg, warnings=list(warnings))
    except Exception as exc:
        raise ValueError(
            "无法解析，限 8 MiB，需完整可读取文件。"
            + (str(exc)[:150] if isinstance(exc, ValueError) else "")
        ) from None
    finally:
        ATTACH.release()


def _desk_busy(desk):
    with desk.lock:
        return bool(desk.active or desk._pending or
                    any(t["state"] in ("running", "queued") for t in desk.rows.values()))


def _reserve_export(server):
    # Admission and begin_shutdown's busy check must observe the same state.
    with getattr(server, "_gate", nullcontext()):
        return not getattr(server, "_closing", False) and server.exports.acquire(blocking=False)


def _app_hash():
    root = os.path.normcase(os.path.abspath(str(ROOT.parent)))
    return hashlib.sha256(root.encode("utf-8")).hexdigest()[:16]


class Local(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 40

    def __init__(self, port, *, book=None, book_factory=None, core_only=False, pmic_only: bool = False,
                 allow_loopback=False):
        self.pmic_only = bool(pmic_only or PMIC_ONLY)
        self.core_only = bool(core_only or CORE_ONLY or self.pmic_only)
        if allow_loopback and (port != 0 or not self.core_only):
            raise ValueError("回环协同仅限临时核心版测试实例。")
        self._isolated = allow_loopback is True
        self._core=None
        if book is not None and book_factory is not None:
            raise ValueError("请选择现有台账或工厂函数")
        self.lanes = threading.BoundedSemaphore(24)
        self.wait_lanes = threading.BoundedSemaphore(8)
        self.exports = _AttachmentSlots(1)
        self.started = time.monotonic()
        self._gate = threading.RLock()
        self._closing = False
        self._tray_stop = None
        self._advisory_busy = 0
        self._book = book
        self._book_factory = book_factory
        self._lease = None
        self._owned = not self._isolated and _LOCAL_SERVICE.acquire(blocking=False)
        if not self._owned and not self._isolated:
            raise OSError("本进程中已有工作台在运行")
        try:
            super().__init__(("127.0.0.1", port), Http)
            self.origin = "http://127.0.0.1:" + str(self.server_port)
            self.token = secrets.token_hex(28)
            self.access = desk_access.Access(self.origin)
            self.preview = desk_access.Preview(self.origin)
            self.peer_origin = "http://127.0.0.1:8743" if port == PORT and os.name=="nt" else None
        except BaseException:
            self._release()
            raise

    def reserve_root(self, root):
        """Own this directory before Desk opens SQLite or recovers interrupted work."""
        with self._gate:
            if self._closing:
                raise RuntimeError("服务正在关闭。")
            path = Path(root).resolve() / ".service.lock"
            if self._lease is not None:
                if Path(self._lease.name) != path:
                    raise RuntimeError("工作台实例不可切换用户数据目录。")
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            lease = path.open("a+b")
            try:
                if os.name == "nt":
                    import msvcrt
                    lease.seek(0)
                    msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                lease.close()
                raise RuntimeError("检测到另一工作台实例正在使用同一用户数据目录，请先退出已有实例。") from exc
            self._lease = lease

    @property
    def desk(self):
        return self._desk

    @desk.setter
    def desk(self, value):
        # Embedded callers may supply an already constructed Desk.
        if getattr(value, "root", None) is not None:
            self.reserve_root(value.root)
        self._desk = value

    def _release(self):
        try:
            if self._lease is not None:
                # Closing releases either OS lock. Never unlink a live lock inode.
                self._lease.close()
                self._lease = None
        finally:
            if self._owned:
                self._owned = False
                _LOCAL_SERVICE.release()

    @contextmanager
    def advisory(self):
        # Serialize admission with shutdown, never hold the gate during model
        # calls, document extraction or the response write.
        with self._gate:
            if self._closing:
                raise EngineeringConflict("服务正在关闭，请勿提交任务。")
            self._advisory_busy += 1
        try:
            yield
        finally:
            with self._gate:
                self._advisory_busy -= 1

    def work_busy(self, *, include_book=True):
        with self._gate:
            return (self._advisory_busy > 0 or ATTACH.busy or self.exports.busy
                    or _desk_busy(self.desk)
                    or (include_book and self._book is not None and self._book.is_busy())
                    or (self._core is not None and bool(getattr(self._core, "_closing_projects", ()))))

    def attach_tray(self, event_id):
        # One private, auto-reset event per owned child. Never expose a shutdown
        # operation on the unauthenticated health endpoint.
        import ctypes
        if os.name != "nt" or not self.pmic_only or uuid.UUID(event_id).hex != event_id:
            raise ValueError("无效的托盘实例标识。")
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenEventW.restype = ctypes.c_void_p
        handle = api.OpenEventW(0x00100000, False, "Local\\AW-PMIC-Workbench-Stop-" + event_id)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._tray_stop = api, ctypes.c_void_p(handle)

    def service_actions(self):
        # Called by serve_forever, including while idle. The tray's second
        # health check is advisory: only this process can close admission.
        if self._tray_stop is not None:
            api, event = self._tray_stop
            if api.WaitForSingleObject(event, 0) == 0:
                try:
                    self.begin_shutdown()
                except ValueError:
                    return
                threading.Thread(target=self.shutdown, daemon=False).start()

    def core(self, *, defer_archive_recovery=False):
        with self._gate:
            if self._closing:
                raise ValueError("正在关闭服务，请勿提交。")
            if self._core is None:
                from core_service import CoreService
                options = dict(allow_loopback=self._isolated, pmic_only=self.pmic_only)
                if defer_archive_recovery:
                    options["recover"] = False
                self._core = CoreService(self.desk, **options)
            self._core.pmic_only = bool(self.pmic_only)
            return self._core

    def _engineering(self, *, summary=False):
        # Called only under _gate. Import failures never reach the desktop dispatcher.
        if self._closing:
            raise EngineeringConflict("服务正在关闭，请勿提交任务。")
        if self._book is None:
            factory = self._book_factory
            if factory is None:
                import eda_bridge

                if summary and not eda_bridge.book_exists():
                    return None
                factory = eda_bridge.make_book
            self._book = factory()
            if self._book is None:
                raise RuntimeError("工程台账尚不可用")
        return self._book

    def engineering_snapshot(self, summary):
        with self._gate:
            book = self._engineering(summary=summary)
            if book is None:
                return dict(schema="aw.eda.snapshot.v1", connection="unknown", observedAt="", jobs=[])
            return book.summary() if summary else book.snapshot()

    def engineering_submit(self, action, rid):
        with self._gate:
            book = self._engineering()
            try:
                return book.submit(action, rid)
            except ValueError:
                raise EngineeringConflict(
                    "作业、请求号或可用操作已变化，请先刷新工程页核对记录，避免重复提交。"
                ) from None

    def _stop_book(self):
        if self._closing:
            return
        if self._book is not None:
            try:
                if self._book.is_busy():
                    raise EngineeringConflict("仍有执行中的工程作业，请等待结束后关闭。")
                if self._book.close() is False:
                    raise EngineeringConflict("工程台账未确认关闭，请核对后重试。")
            except EngineeringConflict:
                raise
            except Exception:
                raise EngineeringConflict("无法确认工程作业已停止，请先核对台账。") from None
        self._closing = True

    def begin_shutdown(self):
        # Submission and shutdown share the same gate. Never close a book when
        # the independent employee dispatcher still has pending work.
        with self._gate, self.desk.lock:
            if self._closing:
                raise EngineeringConflict("服务正在关闭。")
            # _stop_book checks EDA work under this same gate and reports a 409 conflict.
            jobs.need(
                not self.work_busy(include_book=False),
                "还有排队或执行中的工作，请先处理这些任务。",
            )
            self._stop_book()
            self.desk.shutdown = True
            if (wake := getattr(self.desk, "wake", None)) is not None:
                wake.set()
            if self._core is not None:
                # wait_for checks the room's tick. A bare notify would go back
                # to sleep. Leave potentially slow peer joins to server_close.
                try:
                    collab = self._core.collab
                    for project in collab.rooms:
                        collab._signal(project)
                except Exception:
                    # Shutdown has been accepted. close() will notify again.
                    logging.warning("协同等待未能提前唤醒，将随服务关闭。")

    def server_close(self):
        with self._gate:
            if self._tray_stop is not None:
                api, event = self._tray_stop
                api.CloseHandle(event)
                self._tray_stop = None
            try:
                try:
                    self._stop_book()
                finally:
                    if self._core is not None:
                        self._core.close()
            finally:
                try:
                    super().server_close()
                finally:
                    self._release()

    def close(self):
        self.server_close()

    def process_request(self, request, client_address):
        if not self.lanes.acquire(blocking=False):
            try:
                request.settimeout(0.05)
                request.sendall(
                    b"HTTP/1.0 503 Busy\r\nConnection: close\r\nRetry-After: 2\r\nContent-Length: 0\r\n\r\n"
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.lanes.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.lanes.release()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), (ConnectionError, socket.timeout)):
            logging.warning("HTTP 处理失败，类型 %s", type(sys.exception()).__name__)


def _vault_recovery_state(state):
    # Keep only the settings UI's public inputs. New state fields stay private by default.
    public = {key: state[key] for key in (
        "schema", "cursor", "providers", "modelRouting", "modelPresets", "roles", "archiveStats",
        "coreOnly", "model",
    )}
    return dict(
        public, projects=[], project=None, projectHistory=[], cards=[], runs=[], collab={"enabled": False},
        hasTrial=False, enabled=False, failures={},
        warning="本机 Gemini 密钥库无法读取，已暂停加载项目内容。请在右上角设置中清除或重新保存 Gemini 密钥后自动恢复。",
    )


def _settings_receipt(action, data, router):
    if type(data) is not dict or data.get("ok") is not True:
        return False
    if action == "collabClearCorruptKeys":
        return set(data) == {"ok", "cleared"} and type(data["cleared"]) is bool
    if action == "saveProviderKey" and set(data) == {"ok", "gemini"}:
        status = data["gemini"]
        return (type(status) is dict and set(status) == {"configured", "source"}
                and type(status["configured"]) is bool and status["source"] in ("none", "env", "vault"))
    if action in ("saveModelRouting", "setModelRouting") and set(data) == {"ok", "modelRouting"}:
        import model_router
        try:
            return data["modelRouting"] == model_router.normalize(data["modelRouting"], router.roster)
        except ValueError:
            return False
    return False


class Http(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(25)

    def reply(self, status, obj, typ="application/json", filename=None, token=False, cookie=None, *, core_action=None):
        raw = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        # Also protect already-stored legacy text and malformed request diagnostics.
        # CoreService.export and Desk.archive check the material before compression.
        route = urlsplit(self.path).path
        core = getattr(self.server, "_core", None)
        if (route.startswith("/api/") and route not in ("/api/session", "/api/lock")
                and typ != "application/zip" and status != 204):
            message = ""
            try:
                blocked = core is not None and core.router.contains_key(raw)
                if core is None and route != "/api/core":
                    # Read-only guard: never start Core or collaboration during a reply or shutdown.
                    desk = getattr(self.server, "desk", None)
                    if getattr(desk, "root", None) is not None:
                        try:
                            desk._protect_material(raw)
                        except ValueError:
                            blocked = True
                if route == "/api/core" and blocked and status == 200 and typ == "application/json":
                    # Only an authenticated state response carries the token on this endpoint.
                    # A match against any known key always fails closed, even during recovery.
                    if self.command == "GET" and token is True and not core.router._check_keys(raw, allow_unreadable=True):
                        raw = json.dumps(_vault_recovery_state(obj), ensure_ascii=False).encode()
                        blocked = core.router._check_keys(raw, allow_unreadable=True)
                    elif self.command == "POST" and _settings_receipt(core_action, obj, core.router):
                        blocked = core.router._check_keys(raw, allow_unreadable=True) or core.collab.contains_key(raw)
                # Only the invite reply intentionally contains pairing material.
                check_collab = core is not None and (
                    route != "/api/core" or self.command == "GET" or
                    (core_action != "collabInvite" and not _settings_receipt(core_action, obj, core.router))
                )
                if blocked or (check_collab and core.collab.contains_key(raw)):
                    status, message = 400, "资料包含本机凭据，请先核对并脱敏。"
            except Exception:
                # Never recurse through the failing credential checker with an error response.
                status, message = 503, "本机凭据暂时无法核验，请稍后重试。"
            if message:
                typ, filename, token, cookie = "application/json", None, False, None
                raw = json.dumps({"error": message}).encode()
        self.send_response(status)
        self.send_header("Content-Type", typ if typ == "application/zip" else typ + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if status == 429:
            self.send_header("Retry-After", "2")
        if cookie:
            self.send_header("Set-Cookie", cookie + "; HttpOnly; SameSite=Strict; Path=/api/")
        if token:
            self.send_header("X-AW-Token", self.server.token)
        if filename:
            if filename.isascii():
                self.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
            else:
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe=""))
        self.send_header("Referrer-Policy", "no-referrer")
        script_hash = ""
        if typ == "text/html" and self.server.core_only and urlsplit(self.path).path == "/manual":
            script_hash = _manual_script_hash(raw)
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'self'; script-src 'self'{script_hash}; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; "
            "base-uri 'none'; form-action 'self'",
        )
        try:
            self.end_headers()
            self.wfile.write(raw)
        except OSError:
            pass

    def trusted(self):
        return (
            self.headers.get_all("Host") == [self.server.origin.removeprefix("http://")]
            and self.headers.get_all("Sec-Fetch-Site", []) in ([], ["same-origin"], ["none"])
            and self.headers.get_all("Origin", []) in ([], [self.server.origin])
        )

    def engineering(self, post=False):
        query = urlsplit(self.path).query
        if query and (post or query not in ("summary=1", "trial=1")):
            return self.reply(400, {"error": "工程接口参数不符合约定。"})
        if post:
            try:
                lengths = self.headers.get_all("Content-Length", [])
                if (
                    len(lengths) != 1
                    or not lengths[0].isascii()
                    or not lengths[0].isdecimal()
                    or not 0 < int(lengths[0]) <= 4096
                    or "Transfer-Encoding" in self.headers
                    or "Content-Encoding" in self.headers
                    or len(self.headers.get_all("Content-Type", [])) != 1
                    or self.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
                length = int(lengths[0])
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError
                action, rid = _engineering_request(raw)
            except (TypeError, ValueError, RecursionError, OSError):
                return self.reply(400, {"error": "请核对操作和请求 UUID，仅接受 4 KiB 内的 JSON。"})
        try:
            if post:
                ident = self.server.engineering_submit(action, rid)
                return self.reply(200, dict(ok=True, id=ident))
            if query == "trial=1":
                import eda_bridge
                if not eda_bridge.has_trial():
                    return self.reply(404, {"error":"本机未归档 TEST 试验。"})
                return self.reply(200, eda_bridge.trial_snapshot())
            summary = query == "summary=1"
            data = self.server.engineering_snapshot(summary)
            if not summary:
                import eda_bridge
                data = dict(data,hasTrial=eda_bridge.has_trial())
            return self.reply(200, data, token=not summary)
        except EngineeringConflict as exc:
            return self.reply(409, {"error": str(exc)})
        except Exception:
            return self.reply(503, {"error": "工程模块暂不可用，请先核对工程记录。员工派工仍可使用。"})

    def core_api(self, body=None):
        import core_store
        import design_gate
        import core_review
        try:
            svc=self.server.core()
            if body is not None:
                return self.reply(200, svc.operate(body), core_action=body.get("action"))
            args=parse_qs(urlsplit(self.path).query,max_num_fields=6,keep_blank_values=True)
            if any(len(vals)!=1 for vals in args.values()):
                raise ValueError("重复参数。")
            q={k:v[0] for k,v in args.items()}
            pid=q.get("project","")
            key=q.get("id","")
            what=q.get("read") or "state"
            if what=="collabWait":
                if not self.server.wait_lanes.acquire(blocking=False):
                    return self.reply(429, {"error": "协同等待连接已满，请稍后重试。"})
                try:
                    return self.reply(200,svc.collab.wait(pid,q.get("tick","")))
                finally:
                    self.server.wait_lanes.release()
            if what=="demandSketch":
                if set(q)!={"read","project","id"}:
                    raise ValueError("请指定当前项目和协同需求单。")
                return self.reply(200,svc.collab.demand_sketch(pid,key))
            if what=="search":
                if set(q)!={"read","project","q"}:
                    raise ValueError("请指定当前知识项目和检索内容。")
                return self.reply(200,svc.search(pid,q["q"]))
            if what=="state":
                data=svc.state(pid,q.get("after",""))
                if data is None and svc.router.contains_key(b""):
                    # A matching polling cursor must still yield the settings and a usable token.
                    data=svc.state(pid)
                if data is None:return self.reply(204,b"",token=True)
                data.update(hasTrial=core_review.has_trial(),coreOnly=self.server.core_only)
                return self.reply(200,data,token=True)
            if what=="history":return self.reply(200,svc.history(pid,key))
            if what=="skill":
                if set(q)!={"read","id"}:
                    raise ValueError("请指定技能编号。")
                return self.reply(200,dict(ok=True,skill=svc.skills.get(key)))
            if what=="localSkills":
                if set(q)!={"read"}:
                    raise ValueError("本机技能仅从固定目录读取。")
                return self.reply(200,dict(ok=True,items=svc.skills.discover()))
            if what=="moduleArchitecture" and svc.pmic_only:
                if not pid or not q.get("module") or set(q)-{"read","project","module","rev"}:
                    raise ValueError("请指定项目、模块和可选的架构版本。")
                return self.reply(200,svc.get_module_architecture(pid,q["module"],q.get("rev","")))
            if what=="architecture":
                if not pid or set(q)-{"read","project","rev"}:
                    raise ValueError("请指定项目和可选的架构版本。")
                return self.reply(200,svc.get_architecture(pid,q.get("rev","")))
            if what=="archives":
                return self.reply(200,svc.list_archives(q.get("q",""),q.get("category",""),q.get("tier","")))
            if what=="archive":return self.reply(200,svc.get_archive(key))
            if what=="run":return self.reply(200,svc.detail(pid,key))
            if what=="previous":return self.reply(200,dict(jobs=svc.previous(pid)))
            if what=="reviews":
                return self.reply(200,svc.reviews.listing(pid))
            if what=="review":
                if key=="TEST" and pid:svc.reviews.project(pid)
                return self.reply(200,core_review.trial() if key=="TEST" else svc.reviews.detail(pid,key))
            if what in ("page","export","archiveExport"):
                if not _reserve_export(self.server):
                    return self.reply(429,{"error":"正在生成另一份材料，请稍后再试。"})
                try:
                    if what=="page":
                        if "sha" in q or "rev" in q:
                            raw,name=svc.reviews.export(pid,key,sha=q.get("sha",""),rev=q.get("rev",""))
                        else:
                            raw,name=svc.reviews.export(pid,key)
                        return self.reply(200,raw,"text/html",name)
                    if what=="archiveExport":
                        raw,name=svc.export_archive(key)
                    else:
                        raw,name=svc.export(pid,int(q["version"]))
                    return self.reply(200,raw,"application/zip",name)
                finally:
                    self.server.exports.release()
            raise ValueError("此读取操作不受支持。")
        except (core_store.StorageError, design_gate.StorageError, core_jobs.GuardUnavailable):
            return self.reply(503, {"error": "本地存储暂不可用，请稍后重试原请求。"})
        except (core_store.Conflict, design_gate.Conflict) as exc:
            return self.reply(409,{"error":str(exc)[:320]})
        except (ValueError,KeyError,TypeError,OverflowError,RecursionError) as exc:
            return self.reply(400,{"error":str(exc)[:320] if isinstance(exc,ValueError) else "请核对表单和所选版本。"})
        except Exception as exc:
            logging.warning("核心工作台操作中断 %s",type(exc).__name__)
            return self.reply(503,{"error":"本轮结果尚未核实，请刷新记录，不要重复派工。"})

    def do_GET(self):
        # The static receiving screen may open from the other loopback port.
        # No JSON or credential is exposed by this navigation.
        if (not self.server.core_only and self.path=="/receive" and self.server.peer_origin and
                self.headers.get_all("Host")==[self.server.origin.removeprefix("http://")] and
                self.headers.get_all("Sec-Fetch-Site")==["same-site"] and self.headers.get("Sec-Fetch-Mode")=="navigate"
                and self.headers.get("Sec-Fetch-Dest")=="document"):
            data = _read_regular_package_file(ROOT / "index.html")
            if data is None:
                return self.reply(404, {"error": "没有这个入口"})
            return self.reply(200, data, "text/html")
        if not self.trusted():
            return self.reply(403, {"error": "请从本机入口打开"})
        route = urlsplit(self.path).path
        if route.startswith("/api/") and not self.server.access.valid(self.headers):
            return self.reply(401, {"error":"请从桌面启动器进入本机工作台。"})
        if route == "/api/core":
            return self.core_api()
        if self.server.core_only:
            if route in ("/","/index.html"):route="/core"
            if route == "/manual":
                manuals = PMIC_MANUALS if self.server.pmic_only else (CORE_MANUAL,)
                for path, mime in manuals:
                    data = _read_regular_package_file(ROOT.parent / path)
                    if data is not None:
                        return self.reply(200, data, mime)
                return self.reply(404, {"error": "使用指南不可用。"})
            # Native download links carry no API proof. Only trusted static paths are served.
            if route in EDA_TOOL_ASSETS:
                path, mime, download = EDA_TOOL_ASSETS[route]
                data = _read_regular_package_file(ROOT.parent / path)
                if data is None:
                    return self.reply(404, {"error": "下载文件不可用。"})
                return self.reply(200, data, mime, download)
            if route not in CORE_ASSETS and route not in ("/health","/entry","/access.js","/teamdesk.css"):
                return self.reply(404,{"error":"精简版仅提供研发核心工作区。"})
        if route == "/api/engineering":
            return self.engineering()
        if route == "/api/preview":
            return self.reply(200, {"peer": self.server.peer_origin})
        if route == "/api/feed":
            try:
                after = parse_qs(urlsplit(self.path).query, max_num_fields=2).get("after", [""])[0]
            except ValueError:
                return self.reply(400, {"error": "快照参数无效"})
            _, payload = self.server.desk.feed(after)
            return self.reply(200 if payload else 204, payload, token=True)
        if route == "/api/task":
            try:
                query = parse_qs(urlsplit(self.path).query, max_num_fields=2)
                item = self.server.desk.detail(query["id"][0])
                if query.get("rev", [None])[0] not in (None, str(item["rev"])):
                    return self.reply(409, {"error": "工作版本已经变化，请刷新。"})
                return self.reply(200, item)
            except (ValueError, KeyError):
                return self.reply(404, {"error": "任务不存在"})
        if route == "/api/state":
            return self.reply(200, dict(self.server.desk.view(), token=self.server.token))
        if route == "/api/archive":
            if not secrets.compare_digest(
                self.headers.get("X-AW-Token", "").encode("utf-8"), self.server.token.encode()
            ) or self.headers.get("Origin", self.server.origin) != self.server.origin:
                return self.reply(403, {"error": "会话已变化，请刷新后重新确认归档。"})
            try:
                query = parse_qs(urlsplit(self.path).query, strict_parsing=True, max_num_fields=3)
                if set(query) != {"id", "rev", "group"}:
                    raise ValueError
                tid, rev, selected = query["id"][0], int(query["rev"][0]), query["group"][0]
            except (KeyError, ValueError):
                return self.reply(400, {"error": "请确认任务和组内全部版本。"})
            if not _reserve_export(self.server):
                return self.reply(429, {"error": "另一个归档还在生成，请稍后再试。"})
            try:
                raw, name = self.server.desk.archive(tid, rev, selected)
                return self.reply(200, raw, "application/zip", name)
            except ValueError as exc:
                return self.reply(409, {"error": str(exc)})
            except (KeyError, TypeError, OverflowError, OSError, RuntimeError):
                return self.reply(500, {"error": "无法生成本组归档，请检查任务记录。"})
            finally:
                self.server.exports.release()
        if route == "/api/result":
            try:
                q = parse_qs(urlsplit(self.path).query, max_num_fields=2)
                return self.reply(200, self.server.desk.result_packet(q["id"][0], int(q["rev"][0])))
            except (KeyError, ValueError):
                return self.reply(409, {"error": "需引用当前有效、已交付的部门任务版本。"})
        if route == "/api/handoff":
            try:
                q = parse_qs(urlsplit(self.path).query, max_num_fields=2)
                raw, name = handoff(self.server.desk, q["id"][0], q["rev"][0])
                return self.reply(200, raw, "text/markdown", name)
            except (KeyError, ValueError):
                return self.reply(409, {"error": "需用当前一版已交回的成果，请刷新后再试"})
        if route == "/health":
            if self.server.pmic_only:
                edition = dict(release="1.0-pmic", edition="pmic", productName="AW PMIC辅助工作台")
            elif self.server.core_only:
                edition = dict(release="1.3-core", edition="core")
            else:
                edition = dict(release="0.9")
            return self.reply(
                200,
                {
                    "service": "staff-desk-v1",
                    "build": "2.1",
                    "engineering": "v1",
                    "access": "owner-v1",
                    "generation": self.server.access.generation,
                    "busy": self.server.work_busy() if hasattr(self.server, "work_busy") else (ATTACH.busy or _desk_busy(self.server.desk)),
                    "appHash": _app_hash(),
                    **edition,
                    "core": "aw.core.v1",
                    "coreOnly":self.server.core_only,
                    "uptime_s": int(time.monotonic() - self.server.started),
                },
            )
        if route in ASSETS:
            filename, typ = ASSETS[route]
            data = _read_regular_package_file(ROOT / filename)
            if data is not None:
                if self.server.pmic_only and route in ("/core", "/entry"):
                    for old, new in PMIC_BRANDING:
                        data = data.replace(old.encode("utf-8"), new.encode("utf-8"))
                return self.reply(200, data, typ)
        self.reply(404, {"error": "没有这个入口"})

    def preview(self, data):
        srv=self.server
        peer=srv.peer_origin
        n=data.get("nonce")
        srv.preview.check(peer,n)
        actor=self.headers[desk_access.PROOF_HEADER]
        if set(data)=={"action","nonce","sealed"} and data["action"]=="receive":
            import packets
            p=srv.preview.unseal(peer,n,"task",data["sealed"])
            packets.verify(p)
            srv.preview.link(n,actor,p["sha"])
            return dict(packet=p)
        if set(data)=={"action","nonce","job","rev"} and data["action"]=="return":
            out=srv.desk.result_packet(data["job"],data["rev"])
            srv.preview.verify(n,actor,out["sha"])
            # The reply guard cannot inspect the plaintext once this packet is sealed.
            srv.desk._protect_material(out)
            return dict(sealed=srv.preview.seal(peer,n,"result",out))
        raise ValueError("请核对预览请求。")

    def claim_session(self):
        try:
            size=self.headers.get_all("Content-Length",[])
            if (len(size)!=1 or not size[0].isascii() or not size[0].isdigit() or not (0 < int(size[0]) < 4096)
                    or self.headers.get_content_type()!="application/json"
                    or "Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers):
                raise ValueError
            length = int(size[0])
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError
            data=json.loads(raw.decode("utf8"),object_pairs_hook=_unique_fields)
            if not isinstance(data,dict) or set(data)!={"ticket"}:
                raise ValueError
            session=self.server.access.redeem(data["ticket"])
        except (ValueError, TypeError, OSError, RecursionError):
            return self.reply(401, {"error":"登录凭据已失效，请重新从启动器进入。"})
        return self.reply(200, {"proof":session[desk_access.PROOF_HEADER]},cookie=session["Cookie"])

    def do_POST(self):
        if (not self.trusted() or self.headers.get_all("Origin") != [self.server.origin]
                or self.headers.get_all("Sec-Fetch-Site") != ["same-origin"]):
            return self.reply(403, {"error":"请从本机同一工作台提交。"})
        if self.path == "/api/session":
            return self.claim_session()
        if not self.server.access.valid(self.headers, revoke=self.path=="/api/lock"):
            return self.reply(401, {"error":"本机工作台尚未登录。"})
        if self.path=="/api/lock":
            return self.reply(200, {"ok":True}, cookie=self.server.access.cookie+"=; Max-Age=0")
        if (
            len(self.headers.get_all("X-AW-Token", [])) != 1
            or not secrets.compare_digest(
                self.headers.get("X-AW-Token", "").encode("utf-8"), self.server.token.encode()
            )
        ):
            return self.reply(403, {"error": "会话已变化，请刷新后再操作"})
        route = urlsplit(self.path).path
        if self.server.core_only and route not in ("/api/core","/api/action"):
            return self.reply(404,{"error":"不属于核心工作区。"})
        if route == "/api/engineering":
            return self.engineering(post=True)
        if route not in ("/api/core", "/api/action", "/api/parse", "/api/recompute", "/api/preview"):
            return self.reply(404, {"error": "未知请求"})
        try:
            sizes = self.headers.get_all("Content-Length", [])
            jobs.need(len(sizes)==1 and sizes[0].isascii() and sizes[0].isdigit() and
                      "Transfer-Encoding" not in self.headers and "Content-Encoding" not in self.headers,
                      "提交长度不符合约定")
            length = int(sizes[0])
            jobs.need(0 < length <= {"/api/core":12*1024*1024,"/api/parse":11500000, "/api/recompute":262144, "/api/preview":420000}.get(route,96000), "提交内容过大")
            jobs.need(self.headers.get_content_type() == "application/json", "只支持 JSON")
            data = self.rfile.read(length)
            jobs.need(len(data) == length, "请核对输入完整性")
            body = json.loads(data.decode("utf8"), object_pairs_hook=_unique_fields)
            jobs.need(type(body) == dict, "请求内容错误")
            if route == "/api/core":
                if body.get("action") != "collabWait":
                    with (self.server.advisory() if hasattr(self.server, "advisory") else nullcontext()):
                        return self.core_api(body)
                return self.core_api(body)
            if self.server.core_only and body.get("action")!="shutdown":
                return self.reply(403,{"error":"请从已预览的核心任务发起操作。"})
            if route == "/api/parse":
                with (self.server.advisory() if hasattr(self.server, "advisory") else nullcontext()):
                    return self.reply(200, parse_document(body))
            if route == "/api/preview":
                try:
                    return self.reply(200,self.preview(body))
                except (TypeError, ValueError, OSError, KeyError, RecursionError):
                    return self.reply(409,{"error":"预览已过期或任务版本不匹配。请从来源部门重新打开。"})
            if route == "/api/recompute":
                import calc_verify
                jobs.need(set(body)=={"rows"} and type(body["rows"]) is list and body["rows"],"请提供要复核的计算行。")
                return self.reply(200, {"rows":calc_verify.verify_rows(body["rows"])})
            if body.get("action") == "shutdown":
                self.server.begin_shutdown()
                try:
                    return self.reply(200, dict(ok=True, ids=[]))
                except OSError:
                    return  # A disconnected client cannot receive a second error reply.
                finally:
                    threading.Thread(target=self.server.shutdown, daemon=False).start()
            ids = self.server.desk.action(body)
            self.reply(200, dict(ok=True, ids=ids))
        except EngineeringConflict as exc:
            self.reply(409, {"error": str(exc)})
        except (sqlite3.Error, core_jobs.GuardUnavailable):
            self.reply(503, {"error": "任务库暂不可写。请核对磁盘和工作台状态，原请求可重试。"})
        except (TypeError, ValueError, KeyError, RecursionError) as exc:
            self.reply(
                400, {"error": str(exc)[:300] if type(exc) == ValueError else "数据无效，请检查后重试"}
            )
        except Exception:
            self.reply(500, {"error": "工作记录写入失败，请先核对工作台状态。"})


# Both entry points run independently. Keep this probe aligned with launch._health.
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _health(url):
    deadline = time.monotonic() + HEALTH_TIMEOUT
    health = {}

    def probe():
        nonlocal health
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            with opener.open(url + "health", timeout=remaining) as response:
                body = bytearray()
                is_http = isinstance(response, http.client.HTTPResponse)
                read = response.read1 if is_http else response.read
                while time.monotonic() < deadline:
                    chunk = read(HEALTH_LIMIT + 1 - len(body))
                    if not chunk:
                        break
                    if len(body) + len(chunk) > HEALTH_LIMIT:
                        return
                    body.extend(chunk)
                else:
                    return
                if is_http and response.length not in (None, 0):
                    return  # Premature EOF on a response with Content-Length.
            data = json.loads(body)
            if isinstance(data, dict):
                health = data
        except urllib.error.HTTPError as error:
            error.close()
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            pass

    # A socket timeout applies to each recv, even while parsing a trickle of headers.
    worker = threading.Thread(target=probe, daemon=True)
    worker.start()
    worker.join(max(0, deadline - time.monotonic()))
    return {} if worker.is_alive() or time.monotonic() >= deadline else health


def run():
    p = argparse.ArgumentParser()
    p.add_argument("--open", action="store_true")
    p.add_argument("--core", action="store_true")
    p.add_argument("--pmic", action="store_true")
    p.add_argument("--tray-stop", help=argparse.SUPPRESS)
    p.add_argument("--status", action="store_true")
    p.add_argument("--resume-report", default="", help="指定继续尚未发出第一次模型请求的最终汇总任务号")
    args = p.parse_args()
    for name, expected in (("PMIC_ONLY", b"aw.pmic.v1"), ("CORE_ONLY", b"aw.core.v1")):
        path = ROOT.parent / name
        if (path.exists() or path.is_symlink()) and not _edition_marker(path, expected):
            print("发行包版本标识无效，请修复安装。", file=sys.stderr)
            raise SystemExit(2)
    if (args.core and args.pmic) or (CORE_ONLY and (args.pmic or PMIC_ONLY)):
        p.error("启动版本与发行包标识冲突，请核对工作台版本。")
    pmic_only = bool(args.pmic or PMIC_ONLY)
    core_only = bool(args.core or CORE_ONLY or pmic_only)
    if pmic_only:
        port, home = PMIC_PORT, HOME.parent / "AW-PMIC-Workbench"
    elif core_only:
        port, home = CORE_PORT, HOME.parent / "AW-Design-Core"
    else:
        port, home = PORT, HOME

    def running():
        health = _health(f"http://127.0.0.1:{port}/")
        if health.get("service") != "staff-desk-v1":
            return None
        if core_only:
            expected = ("1.0-pmic", "pmic") if pmic_only else ("1.3-core", "core")
            if (health.get("core") != "aw.core.v1" or health.get("coreOnly") is not True
                    or (health.get("release"), health.get("edition")) != expected):
                return None
        elif health.get("coreOnly") or health.get("edition") is not None:
            return None
        app_hash = health.get("appHash", "")
        if app_hash != "" and (not isinstance(app_hash, str) or app_hash.lower() != _app_hash()):
            raise SystemExit(f"本机端口 {port} 已被另一目录的工作台占用，请先退出该副本。") from None
        return health

    if args.status:
        print("已启动" if running() else "未启动")
        return
    try:
        srv = Local(port, core_only=core_only, pmic_only=pmic_only)
    except OSError:
        health = running()
        if health:
            print("工作台已在本机运行")
            if args.open:
                webbrowser.open(desk_access.desktop_url(f"http://127.0.0.1:{port}",health))
            return
        raise SystemExit("本机端口已被占用，未启动新实例") from None
    with srv:
        if args.tray_stop:
            srv.attach_tray(args.tray_stop)
        # Core checks each resolved channel at preview, without consulting the
        # separate employee desk's configuration or requiring Codex for Gemini.
        srv.reserve_root(home)
        srv.desk = jobs.Desk(home, resume_report=args.resume_report, enabled=True if core_only else None)
        if core_only or srv.desk._core_groups or (home / "core" / "core.sqlite3").is_file():
            # Recover archives once, after removing closed projects and replaying local receipts.
            srv.core(defer_archive_recovery=True).recover()
        dispatcher = threading.Thread(target=srv.desk.serve, name="dispatcher", daemon=True)
        dispatcher.start()
        print(srv.origin, flush=True)
        if args.open:
            webbrowser.open(srv.origin+"/entry#"+srv.access.issue())
        try:
            while True:
                try:
                    srv.serve_forever()
                except KeyboardInterrupt:
                    try:
                        srv.begin_shutdown()
                    except ValueError as exc:
                        print(str(exc), flush=True)
                        continue
                break
        finally:
            srv.desk.close()
            dispatcher.join(2)
            for _ in range(80):
                if not srv.desk.active:
                    break
                time.sleep(0.15)


if __name__ == "__main__":
    run()
