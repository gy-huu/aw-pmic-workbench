"""One entry for an existing local workbench or the explicitly selected team tool."""

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

HERE = Path(__file__).resolve().parent
OFFICE = HERE / "员工工作台"
TEAM = HERE / "部门协作"
HEALTH_TIMEOUT = 1.0
HEALTH_LIMIT = 32 * 1024
CORE_ENTRIES = (
    "server.py", "desk_access.py", "jobs.py", "runner.py", "model_router.py",
    "team.py", "snapshots.py", "packets.py", "knowledge.py", "calc_verify.py",
    "core_store.py", "core_context.py", "core_capture.py", "core_intake.py", "core_export.py",
    "core_service.py", "core_jobs.py", "core_agent.py", "core_skills.py", "core_sysread.py", "design_gate.py",
    "core_review.py", "core_retention.py", "core_wave.py", "core_delta.py", "core_basis.py",
    "core_peer.py", "core_collab.py", "core_demand.py",
    "core.html", "core.css", "core.js", "core_collab.js", "access.js", "entry.html",
    "teamdesk.css", "design_view.js", "design_view.css", "core_review.js", "core_review.css",
    "core_knowledge.js", "core_knowledge.css",
)


# Also used by the independent server.py entry point. Keep both probes aligned.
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


def _matches_edition(mode, health):
    if health.get("service") != "staff-desk-v1":
        return False
    if mode in ("desk", "open"):
        return (health.get("coreOnly") is False and health.get("release") == "0.9"
                and health.get("edition") is None)
    release = "1.0-pmic" if mode == "pmic" else "1.3-core"
    return (health.get("core") == "aw.core.v1" and health.get("coreOnly") is True
            and health.get("release") == release and health.get("edition") == mode)


def _matches_directory(health):
    # Older workbenches did not advertise their installation directory.
    reported = health.get("appHash", "")
    if reported == "":
        return True
    root = os.path.normcase(os.path.abspath(str(HERE)))
    expected = hashlib.sha256(root.encode("utf-8")).hexdigest()[:16]
    return isinstance(reported, str) and reported.lower() == expected


def _desktop_url(url, health):
    sys.path.insert(0, str(OFFICE))
    try:
        import desk_access
        return desk_access.desktop_url(url.rstrip("/"), health)
    finally:
        sys.path.pop(0)


def _edition_marker(path, expected):
    return path.is_file() and not path.is_symlink() and path.read_bytes() == expected


def main():
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    parser = argparse.ArgumentParser()
    pmic_path = HERE / "PMIC_ONLY"
    core_path = HERE / "CORE_ONLY"
    pmic_marker = _edition_marker(pmic_path, b"aw.pmic.v1")
    core_marker = _edition_marker(core_path, b"aw.core.v1")
    parser.add_argument(
        "mode", nargs="?",
        default="pmic" if pmic_marker else ("core" if core_marker else "desk"),
        choices=("desk", "open", "product", "team", "team-guide", "diagnose", "core", "pmic"),
    )
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--print-entry", action="store_true", help="仅输出已运行工作台的一次性登录地址")
    parser.add_argument("--diagnose", action="store_true", help="只检查核心入口文件，不连接服务或模型")
    opt = parser.parse_args()
    if (((pmic_path.exists() or pmic_path.is_symlink()) and not pmic_marker)
            or ((core_path.exists() or core_path.is_symlink()) and not core_marker)
            or (pmic_marker and core_marker)):
        if not opt.print_entry:
            print("发行包版本标识无效，请修复安装。", file=sys.stderr)
        return 1 if opt.print_entry else 2
    if opt.print_entry and (opt.diagnose or opt.mode not in ("desk", "open", "core", "pmic")):
        return 1
    if pmic_marker and opt.mode != "pmic":
        if opt.print_entry:
            return 1
        print("PMIC版仅支持 pmic，请双击桌面「PMIC辅助工作台」图标或从右下角系统托盘打开工作台。")
        return 2
    if core_marker and opt.mode != "core":
        if opt.print_entry:
            return 1
        print("精简版仅支持 core，请使用打开核心工作台.cmd。")
        return 2
    if opt.mode in ("core", "pmic") or opt.diagnose:
        pmic = opt.mode == "pmic" or pmic_marker
        missing = [name for name in CORE_ENTRIES if not (OFFICE / name).is_file()]
        if missing:
            if opt.print_entry:
                return 1
            print("AW PMIC" if pmic else "AW Core", "missing entry files", ", ".join(missing))
            return 2
        if opt.diagnose:
            print("Python", sys.version.split()[0], "AW PMIC ready · V1.0" if pmic else "AW Core ready · V1.3")
            return 0
    opts = [] if opt.no_browser else ["--open"]
    if opt.mode == "team-guide":
        guide = TEAM / "试用指南.html"
        if not guide.is_file():
            print("请核对发行包内的 部门协作/试用指南.html")
            return 1
        print(guide)
        if opts:
            webbrowser.open(guide.as_uri())
        return 0
    if opt.mode == "diagnose":
        cmd = [str(HERE / "联调/环境自检.py")]
        location = HERE
    elif opt.mode in ("desk", "open", "core", "pmic"):
        if opt.mode == "pmic":
            url, edition = "http://127.0.0.1:18746/", ["--pmic"]
        elif opt.mode == "core":
            url, edition = "http://127.0.0.1:18745/", ["--core"]
        else:
            url, edition = "http://127.0.0.1:18743/", []
        try:
            health = _health(url)
            if health.get("service") == "staff-desk-v1" and not _matches_directory(health):
                if not opt.print_entry:
                    print(f"另一目录的工作台已占用 {url} 的端口。请先退出该副本，再启动当前版本。")
                return 1
            current = health.get("build") == "2.1" and health.get("access") == "owner-v1"
            if opt.print_entry:
                if not current or not _matches_edition(opt.mode, health):
                    return 1
                entry = _desktop_url(url, health)
                print(entry, flush=True)
                return 0
            if opt.mode == "pmic" and health and not _matches_edition(opt.mode, health):
                print("PMIC 端口已有其他版本或进程，未停止现有工作。请核对版本后再启动。")
                return 1
            if health.get("service") == "staff-desk-v1":
                # Only legacy desk servers without edition metadata can omit this check.
                if (opt.mode in ("core", "desk", "open")
                        and (opt.mode == "core" or current or "coreOnly" in health or "edition" in health)
                        and not _matches_edition(opt.mode, health)):
                    label = "核心" if opt.mode == "core" else "员工台"
                    print(f"{label}端口已有其他版本或进程，未停止现有工作。请核对版本后再启动。")
                    return 1
                print(url)
                if not current:
                    print(
                        "检测到旧版进程。请先处理或保存正在执行的任务，空闲后用原页面停止服务并重新启动。"
                    )
                    if opts:
                        webbrowser.open(url)
                    return 0
                if opts:
                    try:
                        webbrowser.open(_desktop_url(url, health))
                    except (OSError, ValueError, ImportError):
                        print("请从当前 Windows 账号启动工作台，确认服务和程序来自同一版本。")
                        return 1
                return 0
        except (OSError, ValueError, AttributeError, ImportError):
            if opt.print_entry:
                return 1
        if opt.mode=="open":
            print("当前没有可连接的员工工作台，请先启动服务。")
            return 1
        location = OFFICE
        cmd = ["server.py", *edition, *opts]
    else:
        location = TEAM
        if opt.mode == "product":
            os.environ["AW_PRODUCT_DEMO"] = "1"
            cmd = ["app.py", "demo", *opts]
        else:
            # No automatic provisioning, invitations, or network configuration.
            cmd = ["app.py", "serve", *opts]
    options = {}
    if os.name == "nt" and sys.executable.lower().endswith("pythonw.exe"):
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.run([sys.executable, "-B", "-X", "utf8", *cmd], cwd=location, **options).returncode
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
