"""Real V1.3 takeover and co-design on two disposable Windows workbenches."""

from base64 import b64encode
from contextlib import ExitStack
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import socket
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
RESERVED = (18743, 18745, 8743)
EVENTS = [
    ("李工", "seats.changed"),
    ("李工", "seats.changed"),
    ("钱工", "takeover.requested"),
    ("李工", "card.published"),
    ("李工", "material.published"),
    ("李工", "takeover.decided"),
    ("李工", "material.published"),
    ("李工", "demand.opened"),
    ("钱工", "demand.changed"),
    ("钱工", "material.published"),
    ("钱工", "demand.changed"),
    ("李工", "demand.changed"),
]


def audit_zip(path, project, rule):
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        files = {name: archive.read(name) for name in archive.namelist()}
        assert len(files) == len(archive.namelist())
        manifest = files.pop("SHA256SUMS.txt").decode().splitlines()
        assert {"index.json", "knowledge.json", "从这里继续.md", "版本与复验.md"} <= files.keys()
        assert sorted(manifest) == sorted(sha256(data).hexdigest() + "  " + name for name, data in files.items())
        assert json.loads(files["index.json"])["project"]["id"] == project
        history = json.loads(files["knowledge.json"])["history"]
        card = history[rule["id"]][-1]
        assert card["code"] == "K001" and card["body"] == rule["body"] and card["state"] == "active"
        data = b"\n".join(files.values()) + "\n".join(manifest).encode()
        assert b":\\" not in data and b":/" not in data
        return data


def audit_ledgers(service, room):
    with service.store._open() as db, service.reviews.gate._open() as gate:
        for ledger in (db, gate):
            assert ledger.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("SELECT 1 FROM collab_outbox").fetchone()
        log = list(db.execute("SELECT seq,CAST(body AS BLOB) FROM collab_events ORDER BY seq"))
        db_bytes = db.serialize() + gate.serialize()
    assert [seq for seq, _ in log] == list(range(1, len(EVENTS) + 1))
    bodies = [raw for _, raw in log]
    events = [json.loads(raw) for raw in bodies]
    actors = {m["memberId"]: m["name"] for m in room["members"]}
    assert [(actors[e["memberId"]], e["kind"]) for e in events] == EVENTS
    return bodies, events, db_bytes


def audit_materials(service, pid, name, room, events):
    from core_demand import PIN

    host = name == "circuit"
    (demand,) = room["demands"]
    assert (demand["state"], demand["fromDomain"], demand["toDomain"]) == ("verified", "circuit", "layout")
    assert [c["op"] for c in demand["comments"]] == ["accept", "deliver", "verify"]
    assert demand["targetMaterial"] is None
    (opened,) = [e["payload"] for e in events if e["kind"] == "demand.opened"]
    updates = [e["payload"] for e in events if e["kind"] == "demand.changed"]
    assert opened["id"] == demand["id"] and all(u["id"] == demand["id"] for u in updates)
    assert [u["op"] for u in updates] == ["accept", "deliver", "verify"]
    assert opened["sourceMaterial"] == demand["sourceMaterial"]
    assert updates[1]["resolvedMaterial"] == demand["resolvedMaterial"]
    sketch = service.collab.demand_sketch(pid, demand["id"])
    assert sketch["id"].startswith("S-") and sketch["domain"] == "layout" and sketch["state"] == "sketch"
    assert demand["proposalSketch"]["hasGeometry"] and "geometry" not in demand["proposalSketch"]
    assert sketch["geometry"] == opened["proposalSketch"]["geometry"]
    listing = service.reviews.listing(pid)
    assert listing["scratch"]["orphanCount"] == listing["scratch"]["unverifiedCount"] == 0
    assert listing["scratch"]["sealed"] == (3 if host else 0)
    if host:
        (sandbox,) = listing["sandboxes"]
        assert sandbox["id"] == sketch["id"] and not sandbox["shared"] and not sandbox["isCurrent"]
        assert opened["proposalSketch"] == service.reviews.gate.sketch_envelope(pid, sketch["id"])
    else:
        assert not listing["sandboxes"]
    assert len(listing["items"]) == 3
    drawings = {r["title"]: service.reviews.detail(pid, r["id"]) for r in listing["items"]}
    v1, v2, layout = (drawings[k] for k in ("电路 V1", "电路 V2", "版图 V1"))
    assert not v1["isCurrent"] and v2["isCurrent"] and layout["isCurrent"]
    assert v2["baseHash"] == v2["comparison"]["baseSha"] == v1["sha"]
    assert any(row["name"] == "MMN1 · W" for row in v2["comparison"]["rows"])
    for item, field in ((v2, "sourceMaterial"), (layout, "resolvedMaterial")):
        assert demand[field] == {k: item[k] for k in PIN}
    assert layout["changes"] == sketch["changes"] and layout["verification"] == "passed"
    assert layout["geometry"]["layout"] != sketch["geometry"]["layout"]
    assert "wave" not in layout["geometry"]  # Adoption must not silently promote sketch attachments.

    published = [e for e in events if e["kind"] == "material.published"]
    expected = [(v1, "circuit", 1), (v2, "circuit", 2), (layout, "layout", 1)]
    for event, (item, domain, major) in zip(published, expected, strict=True):
        assert item["shared"] and item["state"] == "approved"
        assert (item["domain"], item["major"]) == (domain, major)
        assert item["origin"] == ("local" if domain == name else "peer")
        assert event["memberId"] == item["ownerId"] == room["occupied"][domain]["memberId"]
        for field in ("id", "rev", "sha", "geometryHash", "geometry"):
            assert event["payload"][field] == item[field]


def audit(service, root, name, private):
    from core_peer import Keyring

    host = name == "circuit"
    view = service.view()
    pid = view["project"]["id"]
    state = service.state(pid)
    room = state["collab"]
    assert room["isHost"] == host and room["online"] and room["lastSeq"] == len(EVENTS)
    assert not any(room[k] for k in ("blocked", "pending", "catchingUp", "conflicts", "issue"))
    assert room["ip"] == "127.0.0.1" and room["port"] not in RESERVED
    assert len(room["members"]) == 2 and not service.desk.rows and not state["runs"]
    assert {m["name"]: m["domains"] for m in room["members"]} == {
        "李工": ["circuit", "architecture", "verification"], "钱工": ["layout"]
    }
    (transfer,) = room["takeovers"]
    assert (transfer["state"], transfer["domain"], transfer["ownerName"], transfer["fromName"]) == (
        "approved", "layout", "李工", "钱工"
    )
    assert (transfer["bundledCards"], transfer["bundledMaterials"]) == (1, 1)
    assert transfer["fromMemberId"] == room["occupied"]["layout"]["memberId"]
    (rule,) = [c for c in view["cards"] if c.get("shared")]
    assert (rule["code"], rule["kind"], rule["state"], rule["stale"]) == ("K001", "rule", "active", False)
    assert bool(rule.get("peerReadOnly")) == (not host)
    bodies, events, db_bytes = audit_ledgers(service, room)
    assert all(e["payload"]["id"] == transfer["id"] for e in events if e["kind"].startswith("takeover."))
    (card,) = [e["payload"] for e in events if e["kind"] == "card.published"]
    assert card["id"] == rule["id"] and card["body"] == rule["body"]
    audit_materials(service, pid, name, room, events)

    archive = audit_zip(root / (name + ".zip"), pid, rule)
    log = b"\n".join(bodies)
    visible = archive + json.dumps(state, ensure_ascii=False).encode() + log
    # Card numbers are local. 钱工's own approval receipt can legitimately be numbered K002.
    for field in ("id", "title", "body"):
        marker = private[field].encode()
        assert marker not in log
        if not host:
            assert marker not in visible + db_bytes, "李工的私人草稿出现在对端"
    for forbidden in ("AW12@", "peerSecret", "collab_keys.dpapi", str(root), root.name):
        assert forbidden.encode() not in visible

    # Reopen the DPAPI file through a fresh keyring, independently of the in-memory cache.
    vault = (service.store.root / "collab_keys.dpapi").read_bytes()
    recovered = Keyring(service.router)._keys()
    assert vault and len(recovered) == 1 and recovered == service.collab.keys._keys()
    (secret,) = recovered.values()
    for encoded in (secret, secret.hex().encode(), b64encode(secret)):
        assert encoded not in visible + db_bytes + vault, "发现明文协同密钥"
    return bodies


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
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-v13-e2e-"))).resolve()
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

        def loopback_only(method):
            def checked(sock, address):
                if address[0] != "127.0.0.1" or address[1] in RESERVED:
                    refuse()
                return method(sock, address)

            return checked

        for method in ("bind", "connect", "connect_ex"):
            stack.enter_context(patch.object(socket.socket, method, loopback_only(getattr(socket.socket, method))))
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
                assert srv.server_address[0] == "127.0.0.1" and srv.server_port not in RESERVED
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
            [node, str(HERE / "core_v13_takeover.cjs")],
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
        circuit, layout = services.values()
        assert circuit.view()["project"]["id"] != layout.view()["project"]["id"]
        (private,) = [c for c in circuit.view()["cards"] if c["code"] == "K002"]
        assert private["state"] == "draft" and private["kind"] == "note" and not private.get("shared")
        a, b = (audit(service, root, name, private) for name, service in services.items())
        assert a == b, "双端有序协同事件原文不一致"
        assert circuit.collab.keys._keys() == layout.collab.keys._keys()
        print(f"PASS 双库 {len(a)} 项有序事件逐字一致，双端交接包 SHA-256、DPAPI、SQLite 完整性与草稿隔离。")


if __name__ == "__main__":
    run()
