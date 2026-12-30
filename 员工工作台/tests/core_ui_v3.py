"""V3 Chrome acceptance. Run with py -B -X utf8 tests/core_ui_v3.py [--seed-only]."""

import argparse
import base64
from contextlib import ExitStack, contextmanager
import hashlib
from http.client import HTTPConnection
import io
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
from urllib.parse import urlencode
from uuid import uuid4
import zipfile
import zlib

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
# Also support running the two test files from C:\temp with PYTHONPATH set to 员工工作台.
STAFF = next(p for p in (HERE.parent, *map(Path, sys.path)) if (p / "tests/core_fixture.py").is_file()).resolve()
sys.path[:0] = [str(STAFF / "tests"), str(STAFF)]
from core_fixture import check, synthetic_roles

RESERVED = (8743, 18743, 18745)
DELIVERY = "整理镜像支路合成图纸"
QUESTION = "选择启动边界工况"
PARALLEL = "并行检查镜像支路与版图"
TEAM = "合成团队 · 职责交接"


class API:
    """A separate desktop login for setup and readback. Never pass its credentials to Chrome."""

    def __init__(self, srv):
        self.srv = srv
        self.headers = {"Sec-Fetch-Site": "same-origin", "Origin": srv.origin, "Content-Type": "application/json"}
        health, _ = self.request("/health")
        check(health["coreOnly"] and health["release"] == "1.3-core", "未进入隔离核心工作台")
        self.request("/api/core", expected=401)
        user, h = self.request("/api/session", dict(ticket=srv.access.issue()))
        self.headers.update({"Cookie": h["Set-Cookie"].split(";")[0], "X-AW-Session": user["proof"]})
        state, h = self.request("/api/core")
        check(not state["projects"] and not state["hasTrial"], "应从空库启动")
        self.headers["X-AW-Token"] = h["X-AW-Token"]

    def request(self, path, data=None, expected=200):
        conn = HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        try:
            body = None if data is None else json.dumps(data, ensure_ascii=False).encode("utf8")
            conn.request("GET" if body is None else "POST", path, body, self.headers)
            reply = conn.getresponse()
            result = json.load(reply)
            verb = data["action"] if data and "action" in data else path.split("?")[0]
            check(reply.status == expected, f"{verb} HTTP {reply.status} {result.get('error', '')}")
            return result, reply.headers
        finally:
            conn.close()

    def post(self, action, **values):
        return self.request("/api/core", dict(action=action, requestId=uuid4().hex, **values))[0]

    def get(self, project="", read="state", **values):
        return self.request("/api/core?" + urlencode(dict(read=read, project=project, **values)))[0]

    def entry(self):
        return dict(origin=self.srv.origin, ticket=self.srv.access.issue())


def synthetic(prompt, progress, stop, schema):
    if isinstance(schema, dict) and "priorityLocs" in schema.get("properties", {}):
        ctx = json.loads(prompt.split("\n", 1)[1])
        return dict(
            text=json.dumps(dict(priorityLocs=ctx.get("locs", [])[:2]), ensure_ascii=False),
            engine="synthetic-conservator",
            proof="synthetic",
        )
    if "规划输入 JSON\n" in prompt:
        ctx = json.loads(prompt.split("规划输入 JSON\n", 1)[1])
        if "模板兜底" in ctx.get("tweak", ""):
            raise RuntimeError("offline-template")
        result = dict(
            flow="design", researcher="feasibility", workers=["design", "layout"],
            task="【问题与核心意图】\n" + ctx["idea"] + ("\n【修补要求】\n" + ctx["tweak"] if ctx.get("tweak") else ""),
            accept="1. 核对独立后仿过冲峰值 ≤ 50 V；\n2. 核对 -40~125°C 相位裕度 ≥ 55°。",
            tags=["后仿", "过冲", "微调"], includeCodes=[c["code"] for c in ctx["cards"][:2]],
            rationale="已结合项目目标与本机后仿微调沙盒编排电路与版图双岗。",
        )
        return dict(text=json.dumps(result, ensure_ascii=False), engine="synthetic-planner", proof="synthetic")
    packet = json.loads(prompt.split("工作包 JSON\n", 1)[1])
    task, phase = packet["原始委派"], packet["phase"]
    progress("合成执行器核对图纸")
    if phase == "check":
        result = dict(action="deliver", report="仅核对本轮合成输入。", fixes=[])
    elif phase == "summary":
        result = dict(action="deliver", deliverable="同一负载下核对合成波形峰值。反例为空载启动。",
                      needs_decision=False, decision="", next_step="核对采样窗口。")
    elif task == QUESTION or (task == PARALLEL and packet["输入版本"]):
        if task == PARALLEL and packet["title"].endswith("版图"):
            # Keep the real scheduler in 'running' until Desk.close() signals this worker.
            stop.wait(180)
            return dict(text="结束隔离版图检查。", engine="offline", proof="synthetic")
        result = dict(action="ask_engineer", question=f"{packet['title']}优先检查哪组工况？",
                      why="不同负载的启动峰值不同。", multi_select=False,
                      options=[dict(id="A", label="空载", tradeoff="覆盖轻载过冲"),
                               dict(id="B", label="额定负载", tradeoff="覆盖负载恢复")])
    else:
        result = dict(action="deliver", deliverable="对比 MMN1 宽度和 VOUT 峰值，仅用合成数据。")
    return dict(text=json.dumps(result, ensure_ascii=False), engine="offline", proof="synthetic")


def wait_for(read, ready, label):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        value = read()
        if ready(value):
            return value
        time.sleep(0.04)
    raise AssertionError("等待超时 · " + label)


@contextmanager
def desktops():
    if os.name != "nt":
        raise RuntimeError("双桌面测试需要 Windows、DPAPI 和 Chrome。")
    # tempfile's normal Windows default lives under the real LOCALAPPDATA.
    base = Path(os.environ.get("SystemDrive", "C:") + "/temp")
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(
            prefix="aw-ui-v3-", dir=base if base.is_dir() else Path.home()))).resolve()
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(home), APPDATA=str(home),
                                      CODEX_HOME=str(home / "unused"), TEMP=str(home), TMP=str(home), TMPDIR=str(home)))
        stack.enter_context(patch.object(tempfile, "tempdir", str(home)))
        for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "AW_CODEX_MODEL", "AW_CODEX_TIER"):
            os.environ.pop(key, None)
        exists = Path.exists
        with patch.object(Path, "exists", lambda p: "中心设计" not in p.parts and exists(p)):
            import team
        roles = synthetic_roles()
        stack.enter_context(patch.object(team, "WORKERS", roles))
        stack.enter_context(patch.object(team, "ROLES", {w["id"]: w for w in roles}))
        import core_review
        import jobs
        import runner
        import server

        for module in (team, core_review, jobs, runner, server):
            check(Path(module.__file__).resolve().parent == STAFF, "加载了包外模块 " + module.__name__)
        forbidden = []

        def refuse(*args, **kwargs):
            forbidden.append(True)
            raise AssertionError("禁止真实模型、EDA、正式端口和非回环调用")

        def guarded(method):
            def local(sock, address):
                if address[0] != "127.0.0.1" or address[1] in RESERVED:
                    refuse()
                return method(sock, address)
            return local

        for method in ("bind", "connect", "connect_ex"):
            stack.enter_context(patch.object(socket.socket, method, guarded(getattr(socket.socket, method))))
        for module, key in ((runner, "run"), (runner, "available"), (core_review, "trial")):
            stack.enter_context(patch.object(module, key, refuse))
        stack.enter_context(patch.object(core_review, "has_trial", return_value=False))
        stack.enter_context(patch.object(runner, "model_label", return_value="合成执行器"))

        def stop(srv, desk, http, dispatcher):
            srv.shutdown()
            desk.close()
            http.join(5)
            dispatcher.join(5)
            wait_for(lambda: len(desk.active), lambda n: not n, "合成岗位退出")
            check(not http.is_alive() and not dispatcher.is_alive(), "临时线程未退出")

        clients = []
        for name in ("host", "member"):
            local = home / name
            with patch.dict(os.environ, LOCALAPPDATA=str(local), APPDATA=str(local / "roaming")):
                srv = stack.enter_context(server.Local(0, core_only=True, allow_loopback=True, book_factory=refuse))
                check(srv.server_address[0] == "127.0.0.1" and srv.server_port not in RESERVED, "临时端口无效")
                desk = srv.desk = jobs.Desk(local / "queue", execute=synthetic, enabled=True, limit=4)
                check(srv.core().store.root.resolve().is_relative_to(local), "数据库路径越界")
                srv.core().recover()
                dispatcher = threading.Thread(target=desk.serve, daemon=True)
                http = threading.Thread(target=srv.serve_forever, args=(0.03,), daemon=True)
                dispatcher.start()
                http.start()
                stack.callback(stop, srv, desk, http, dispatcher)
                clients.append(API(srv))
        check(clients[0].srv.origin != clients[1].srv.origin, "两个工作台须独立")
        yield clients
        check(not forbidden, "隔离保护拦截了意外调用")


def drawing(width, x, wave):
    lines = [[[24, 30], [44, 30]], [[44, 18], [44, 42]], [[48, 18], [48, 42]],
             [[58, 48], [58, 40], [48, 40]], [[58, 12], [58, 20], [48, 20]]]
    transistor = dict(
        id="MMN1", name="MMN1", master="NMOS", bbox=[24, 12, 58, 48], params=dict(w=width, l="0.5u"),
        pins=[dict(name="G", net="VREF", x=24, y=30), dict(name="D", net="VOUT", x=58, y=48),
              dict(name="S", net="VSS", x=58, y=12)],
        shapes=[dict(id=f"s{i}", type="line", layer="symbol", points=p) for i, p in enumerate(lines)],
    )
    rect = dict(id="M1_OUT", layer="M1", purpose="drawing", net="VOUT", type="rect", bbox=[x, 2, x + 3, 5])
    return dict(schema="aw.design.geometry.v1", unit="µm", wave=wave,
                schematic=dict(bbox=[0, 0, 100, 60], unit="图面单位", instances=[transistor]),
                layout=dict(bbox=[0, 0, 12, 8], shapes=[rect]))


def milestones(api, pid, source):
    base = ""
    for major, width, x, peak in ((1, "4u", 1, 1.46), (2, "6u", 5, 1.26)):
        csv = f"time [us],VOUT [V]\n0,0\n0.5,0.72\n1,{peak}\n2,1.21\n4,1.20\n"
        wave = api.post("wave", projectId=pid, text=csv)["wave"]
        proposal = dict(subject="镜像支路", title=f"镜像支路 V{major}", summary=f"合成启动对照，宽度 {width}。",
                        baseHash=base, geometry=drawing(width, x, wave), sourceJob=source["id"],
                        sourceRev=source["resultVersion"], sourceHash=source["resultHash"])
        item = api.post("stage", projectId=pid, proposal=proposal)
        if major == 1:
            api.post("decide", projectId=pid, id=item["id"], rev=item["rev"], sha=item["sha"],
                     confirmed=True, ackUnknown=True, decision="approve", note="仅接收合成图纸供界面比对。")
            base = item["sha"]
            v1 = api.get(pid, "review", id=item["id"])
            check(v1["state"] == "approved" and v1["major"] == 1 and v1["sourceCurrent"], "V1 留版失败")
    v2 = api.get(pid, "review", id=item["id"])
    listing = api.get(pid, "reviews")["items"]
    check(len(listing) == 2 and all(m["sourceJob"] == source["id"] for m in listing), "图纸未关联来源岗位")
    diff = v2["comparison"]
    check(v2["state"] == "proposed" and v2["major"] == 2 and v2["sourceCurrent"]
          and v2["baseHash"] == diff["baseSha"] == base and diff["baseId"] == v1["id"], "V2 未锁定 V1")
    rows = {r["name"]: (r["before"], r["after"]) for r in diff["rows"]}
    check(rows["MMN1 · W"] == ("4u", "6u") and rows["VOUT · 最大值"] == ("1.46", "1.26")
          and rows["M1_OUT · 边界 bbox"] == ("[1,2,4,5]", "[5,2,8,5]"), "缺少三种变化")
    print("PASS 同一对象 V1 已接收、V2 候选，MMN1 W 4→6 µm，版图矩形平移，VOUT 峰值 1.46→1.26 V。", flush=True)
    return v2


def seed(api):
    pid = api.post("project", name="合成镜像支路", goal="控制启动过冲并核对工艺边界。")["id"]

    def capture(kind, title, state="active", refs=()):
        receipt = api.post("capture", projectId=pid, kind=kind, title=title, body=title + "。仅限合成样本。",
                           state=state, refs=list(refs), source="合成数据", scope="界面验收")
        return dict(id=receipt["id"], rev=receipt["rev"])

    lesson = capture("lesson", "空载启动有过冲")
    unused = capture("lesson", "探针偏置校准")
    rule = capture("rule", "统一启动采样窗口")
    target = capture("target", "启动峰值低于 1.30 V", refs=[lesson, rule])
    # A stale active rule would block dispatch. A draft rule still has real revision pins.
    stale = capture("rule", "探针偏置规范", "draft", [unused])
    api.post("revise", projectId=pid, **unused, body="探针校准条件改版。", reason="补充校准条件")
    retired = capture("evidence", "过往校准记录")
    api.post("retire", projectId=pid, **retired, reason="已撤回")
    note = capture("note", "下次补一组轻载样本", "draft")

    def dispatch(task, flow, **options):
        spec = dict(projectId=pid, task=task, flow=flow, budget=8000, include=[target["id"]],
                    exclude=[unused["id"]], **options)
        preview = api.post("preview", spec=spec)
        check(not preview["blockers"], str(preview["blockers"]))
        return api.post("dispatch", spec=spec, digest=preview["digest"], confirmed=True)["id"]

    delivered = dispatch(DELIVERY, "design", workers=["design", "layout"])
    run = wait_for(lambda: api.get(pid, "run", id=delivered), lambda r: r["state"] == "done", "来源轮交付")
    source = run["steps"][-1]
    check(all(c in source["coreRefs"] for c in (target, lesson, rule)), "图纸岗位缺少冻结依据链")
    v2 = milestones(api, pid, source)
    basis = "|".join(str(v2[k]) for k in ("id", "rev", "sha", "state"))
    question = dispatch(QUESTION, "technical", researcher="feasibility", basis=basis)
    parallel = dispatch(PARALLEL, "design", workers=["architect", "design", "layout"], basis=basis)

    def ready(state):
        steps = [s for r in state["runs"] for s in r["steps"]]
        return sum(s["state"] == "asking" for s in steps) == 3 and any(s["state"] == "running" for s in steps)

    state = wait_for(lambda: api.get(pid), ready, "三道待拍板选择题和并行执行")
    active = [r for r in state["runs"] if r["id"] in (question, parallel)]
    check(len(active) == 2 and all(r["state"] == "asking" and not r["stale"] for r in active), "活动轮异常")
    steps = next(r["steps"] for r in active if r["id"] == parallel)
    check([s["state"] for s in steps] == ["done", "asking", "asking", "running", "waiting", "waiting"]
          and all(s["coreBasis"] == basis for s in steps), "并行岗位或候选引用不符")
    cards = state["cards"]
    by_id = {c["id"]: c for c in cards}
    check(len(cards) == 9 and by_id[retired["id"]]["state"] == "retired"
          and by_id[note["id"]]["kind"] == "note", "知识卡数量、撤回或随手记异常")
    target_card, stale_card = by_id[target["id"]], by_id[stale["id"]]
    check(target_card["kind"] == "target" and lesson in target_card["refs"] and rule in target_card["refs"],
          "指标与经验、规范的引用不符")
    check(stale_card["kind"] == "rule" and stale_card["stale"] and stale_card["refs"] == [unused]
          and by_id[unused["id"]]["rev"] == 2, "上游经验改版未触发规则失效")
    drafts = [c for c in cards if c["origin"] == "worker" and c["state"] == "draft"]
    check(len(drafts) == 2 and any(c["sourceJob"] == source["id"] for c in drafts)
          and any(c.get("reviewId") == v2["comparison"]["baseId"] for c in drafts), "工作或审阅待核稿缺失")
    # State normally projects job|... source keys as sourceJob.
    extracted = {c["sourceJob"] for c in cards if c.get("sourceJob")}
    extracted.update(c["sourceKey"].split("|")[1] for c in cards if c.get("sourceKey", "").startswith("job|"))
    counts = dict(
        active=sum(c["state"] == "active" and not c["stale"] for c in cards),
        potential=sum(not r["stale"] and r["state"] not in ("failed", "stopped")
                      and not any(s["id"] in extracted for s in r["steps"]) for r in state["runs"]),
        draft=sum(c["state"] == "draft" and not c["stale"] for c in cards),
        stale=sum(c["state"] != "retired" and c["stale"] for c in cards),
    )
    check(counts == dict(active=4, potential=2, draft=3, stale=1), f"漏斗样本不符 {counts}")
    print("PASS 真实 HTTP 回读 9 张卡，漏斗 4 / 2 / 3 / 1，两轮活动，三岗待拍板、一岗执行中。", flush=True)
    return dict(pid=pid, runs=active, counts=counts, target=target["id"], lesson=lesson["id"], rule=rule["id"],
                stale=stale_card["title"], unused=unused["id"], drafts=[c["id"] for c in drafts],
                review=v2["id"], rows=v2["comparison"]["rows"], team=TEAM)


def seed_team(host, member):
    """Pre-merge API exercise only. In the normal run Chrome performs all of these actions."""
    pid = host.post("project", name=TEAM, goal="核对团队退出时的职责归还。")["id"]
    host.post("collabHost", projectId=pid, ip="127.0.0.1", port=0, name="李工", domains=["circuit", "architecture"])
    code = host.post("collabInvite", projectId=pid)["code"]
    vacant = member.post("collabInspect", code=code)["domains"]
    check(set(vacant) == {"layout", "verification"}, "主机未预留指定域")
    peer = member.post("collabJoin", projectId="", code=code, name="钱工", domains=vacant)["projectId"]
    wait_for(lambda: member.get(peer)["collab"], lambda r: r["online"] and not r["catchingUp"], "加入团队")
    room = host.get(pid)["collab"]
    check({m["name"]: set(m["domains"]) for m in room["members"]} ==
          {"李工": {"circuit", "architecture"}, "钱工": set(vacant)}, "成员职责不符")
    member.post("collabLeave", projectId=peer)


def audit_team(host, member):
    def project(api):
        return next(p["id"] for p in api.get()["projects"] if p["name"] == TEAM)

    pid, peer = project(host), project(member)
    check(pid != peer, "两个工作台不能共用项目库")
    room = wait_for(lambda: host.get(pid)["collab"], lambda r: len(r["members"]) == 1, "主机接回职责")
    owner, = room["members"]
    check(room["isHost"] and owner["name"] == "李工" and set(owner["domains"]) == set(room["domains"]),
          "退出后未由主机接回全部职责域")
    history = [event for event in room["history"] if event["name"] == "钱工"]
    check([(e["kind"], e["to"]) for e in history] == [("left", "李工"), ("joined", "")]
          and all(e["at"] and set(e["domains"]) == {"layout", "verification"} for e in history),
          "加入或退出记录不完整")
    released = wait_for(lambda: member.get(peer)["collab"],
                        lambda r: r["paused"] and all(m["memberId"] != r["memberId"] for m in r["members"]),
                        "成员端职责释放")
    check("仅供查阅" in released["issue"], "退出者只读状态缺失")
    print("PASS 团队双库回读，成员加入和退出均有记录，版图与验证职责均归还主机，退出端保留只读副本。")


def spec_fixtures():
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        '</Relationships>'
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>LDO交付规格书</w:t></w:r></w:p>'
        '<w:tbl>'
        '<w:tr><w:tc><w:p><w:r><w:t>指标名称</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>目标值</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>测试条件</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>静态电流</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>&lt;= 12 uA</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>-40~125°C, VIN=5V</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>输出电压精度</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>±1.0 %</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t></w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>输出电压精度</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>±2.5 %</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t></w:t></w:r></w:p></w:tc></w:tr>'
        '</w:tbl>'
        '<w:p><w:r><w:t>交付需求：提交原理图网表、版图GDS与全温后仿签核报告。</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>不可越过边界：必须通过 DRC 与 LVS 零违例检查。</w:t></w:r></w:p>'
        '</w:body></w:document>'
    )
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", doc_xml)

    stream = zlib.compress(
        b"BT /F1 12 Tf 40 740 Td (PSRR >= 65 dB @ 100kHz, VIN=5V, -40..125C) Tj "
        b"0 -20 Td (Load transient <= TBD mV) Tj "
        b"0 -20 Td (Deliverables: PEX report and corner simulation summary) Tj ET"
    )
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
        + stream + b"\nendstream\nendobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objs:
        offsets.append(len(pdf))
        pdf.extend(obj)
    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return dict(
        docxBase64=base64.b64encode(docx_buf.getvalue()).decode("ascii"),
        pdfBase64=base64.b64encode(bytes(pdf)).decode("ascii"),
    )


def audit_archive(member):
    listing = member.get(read="archives")
    archives = listing["archives"]
    check(len(archives) == 1, f"应存在 1 份已结项知识存档，实际 {len(archives)}")
    meta = archives[0]
    check(meta["projectName"] == "LDO交付规格书" and meta["diskVerified"] is True, "存档项目名或磁盘校验状态不符")
    check(all(p["name"] != "LDO交付规格书" for p in member.get()["projects"]), "结项项目未从活跃列表移除")
    folder = member.srv.core().store.root / "knowledge_archive" / meta["folderName"]
    check(folder.is_dir(), "本机专门知识存档目录未落盘")
    sums_path = folder / "SHA256SUMS.txt"
    check(sums_path.is_file(), "缺少 SHA256SUMS.txt")
    sums = {}
    for line in sums_path.read_text("utf8").splitlines():
        digest, name = line.split("  ", 1)
        target = folder / name
        check(target.is_file(), "缺少存档文件 " + name)
        check(hashlib.sha256(target.read_bytes()).hexdigest() == digest, "存档文件哈希不匹配 " + name)
        sums[name] = digest
    check("README_知识存档总览.md" in sums and "archive_manifest.json" in sums and len(sums) == 8,
          f"存档目录文件清单不完整: {sorted(sums)}")
    solo = next(p["id"] for p in member.get()["projects"] if p["name"] == "版图本机工作区")
    solo_cards = member.get(solo)["cards"]
    check(any(c["library"] == "personal" and c["code"].startswith("M") for c in solo_cards), "本人知识未完整保留")
    check(any(c["library"] == "project" and c["state"] == "draft" and "知识存档 LDO交付规格书" in c.get("excerpt", "") + c.get("source", "")
              for c in solo_cards), "从知识存档引入新项目的卡片未保持待核草稿及存档溯源")
    print("PASS 本机专门知识存档落盘 8 份离线文件 + SHA256SUMS 全量校验通过，活跃项目已删而本人知识与待核复用卡完好。", flush=True)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-only", action="store_true", help="仅核对 HTTP 造数和团队交接，不启动 Chrome")
    args = parser.parse_args()
    with desktops() as (host, member):
        sample = dict(seed(host), **spec_fixtures())
        check(not member.get()["projects"], "第二台工作台不应包含主机项目")
        if args.seed_only:
            seed_team(host, member)
        else:
            node = shutil.which("node")
            check(node, "请把 Node 加入 PATH，并设置 Playwright 的 NODE_PATH")
            result = subprocess.run(
                [node, str(HERE / "core_ui_v3.cjs")], cwd=HERE, timeout=175,
                input=json.dumps(dict(host=host.entry(), member=member.entry(), sample=sample)).encode(),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode:
                raise SystemExit(result.returncode)
            audit_archive(member)
        audit_team(host, member)
    print("PASS 双工作台、临时库和合成线程已清理，未调用外部服务。")


if __name__ == "__main__":
    run()
