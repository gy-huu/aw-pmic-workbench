"""Two disposable desktops in one Python process. A real Chrome context for each engineer."""

from contextlib import ExitStack
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
STAFF = (
    (Path(sys.argv[1]).resolve() / "员工工作台")
    if __name__ == "__main__" and len(sys.argv) > 1
    else HERE.parent
)
sys.path.insert(0, str(STAFF))


def audit(service, root, name):
    project = service.view()["project"]["id"]
    room = service.state(project)["collab"]
    assert len(room["members"]) == 2 and len(room["demands"]) == 1 and not room["blocked"]
    demand = room["demands"][0]
    assert demand["state"] == "verified" and demand["targetMaterial"]["major"] == 1
    assert demand["resolvedMaterial"]["major"] == 2
    assert any(a.get("objectId") == "MMN1" and a.get("parameter") == "w" for a in demand["anchors"])
    assert any(a.get("signal") == "VOUT" and a.get("extreme") == "max" for a in demand["anchors"])
    assert any(a.get("mode") == "layout" and "x2" in a for a in demand["anchors"])
    assert not service.desk.rows, "转入研发不得擅自派工"
    listing = service.reviews.listing(project)
    assert len(listing["items"]) == 2 and listing["sandboxes"] == []
    report = service.reviews.detail(project, demand["resolvedMaterial"]["id"])
    assert report["origin"] == ("local" if name == "circuit" else "peer")
    assert report["comparison"]["baseSha"] == demand["targetMaterial"]["sha"]
    assert any(row["name"] == "MMN1 · W" for row in report["comparison"]["rows"])
    with ZipFile(root / (name + ".zip")) as archive:
        assert archive.testzip() is None
        data = b"\n".join(archive.read(k) for k in archive.namelist())
        assert b"K001" in data and "VREF 接口规范".encode() in data
        for row in archive.read("SHA256SUMS.txt").decode().splitlines():
            digest, filename = row.split("  ", 1)
            assert sha256(archive.read(filename)).hexdigest() == digest
    with service.store._open() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("SELECT 1 FROM collab_outbox").fetchone()
        log = [row[0] for row in db.execute("SELECT body FROM collab_events ORDER BY seq")]
    visible = data + json.dumps(service.state(project), ensure_ascii=False).encode() + "\n".join(log).encode()
    vault = (service.store.root / "collab_keys.dpapi").read_bytes()
    for key in service.collab.keys._keys().values():
        assert all(part not in visible and part not in vault for part in (key, key.hex().encode()))
    for forbidden in ("AW12@", "peerSecret", "collab_keys.dpapi", str(root), root.name):
        assert forbidden.encode() not in visible
    assert b":\\\\" not in data and b":/" not in data
    return log


def run():
    node = shutil.which("node")
    # Desktop installations can bundle Node outside PATH, alongside Playwright.
    bundled = Path.home() / "AppData/Local/OpenAI/Codex/runtimes/cua_node"
    available = [p for p in bundled.glob("*/bin/node.exe") if (p.parent / "node_modules/playwright").is_dir()]
    if not node and available:
        node = str(max(available, key=lambda p: p.stat().st_mtime))
    if not node:
        raise RuntimeError("需要 Node、Playwright 和 Chrome。")
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-v12-e2e-"))).resolve()
        home = root / "disposable"
        home.mkdir()
        stack.enter_context(
            patch.dict(
                os.environ,
                LOCALAPPDATA=str(home),
                APPDATA=str(home),
                CODEX_HOME=str(home / "unused"),
                TMP=str(home),
                TEMP=str(home),
            )
        )
        for item in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AW_CODEX_MODEL", "AW_CODEX_TIER"):
            os.environ.pop(item, None)
        import server
        import jobs
        import runner
        import core_review
        import core_collab

        for module in (server, jobs, runner, core_review, core_collab):
            assert Path(module.__file__).resolve().parent == STAFF
        external = []

        def refuse(*args, **kwargs):
            external.append(True)
            raise AssertionError("不允许外部执行、EDA 或真实模型调用。")

        for module, key in ((runner, "available"), (runner, "run"), (core_review, "trial")):
            stack.enter_context(patch.object(module, key, refuse))
        stack.enter_context(patch.object(core_review, "has_trial", return_value=False))
        services, desktops = {}, {}
        for name in ("circuit", "layout"):
            local = root / name / "LocalAppData"
            with patch.dict(os.environ, LOCALAPPDATA=str(local), APPDATA=str(local / "roaming")):
                desk = jobs.Desk(local / "queue", execute=refuse, enabled=True)
                stack.callback(desk.close)
                srv = stack.enter_context(
                    server.Local(0, core_only=True, allow_loopback=True, book_factory=refuse)
                )
                srv.desk = desk
                assert srv.server_address[0] == "127.0.0.1" and srv.server_port not in (18743, 18745, 8743)
                services[name] = srv.core()
                assert srv.core().store.root.is_relative_to(local)
                thread = threading.Thread(target=srv.serve_forever, args=(0.03,), daemon=True)
                thread.start()
                stack.callback(thread.join, 5)
                stack.callback(srv.shutdown)
                http = HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
                try:
                    http.request("GET", "/health")
                    health = json.load(http.getresponse())
                    assert (
                        health["release"] == "1.3-core"
                        and health["coreOnly"]
                        and health["access"] == "owner-v1"
                    )
                    http.request("GET", "/api/core")
                    assert http.getresponse().status == 401
                finally:
                    http.close()
                desktops[name] = dict(origin=srv.origin, ticket=srv.access.issue())
        assert desktops["circuit"]["origin"] != desktops["layout"]["origin"]
        modules = [
            Path(node).parent / "node_modules",
            Path(node).parents[1] / "node_modules",
            *(p.parent / "node_modules" for p in available),
        ]
        paths = [str(p) for p in modules if (p / "playwright").is_dir()]
        if os.getenv("NODE_PATH"):
            paths.append(os.environ["NODE_PATH"])
        env = dict(os.environ, NODE_PATH=os.pathsep.join(paths))
        result = subprocess.run(
            [node, str(HERE / "core_v12_collab.cjs")],
            input=json.dumps(dict(desktops, out=str(root))).encode(),
            env=env,
            timeout=115,
            cwd=HERE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert result.returncode == 0 and not external, "双浏览器协同流程未完成。"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with services["layout"].store._open() as db:
                if not db.execute("SELECT 1 FROM collab_outbox").fetchone():
                    break
            time.sleep(0.02)
        a, b = (audit(services[name], root, name) for name in services)
        assert a == b and len(a) == 9
        print("PASS 双库 9 项有序事件逐字一致，回验已闭环，双方 ZIP 摘要、DPAPI 和路径隔离检查通过。")


if __name__ == "__main__":
    run()
