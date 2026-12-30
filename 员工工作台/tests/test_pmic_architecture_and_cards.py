"""PMIC delivery, boundary selection and archival with isolated SQLite and a synthetic model."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_agent
import core_collab
import core_context
import core_service
import core_store
import jobs
import server


def fence(kind, data):
    return "```aw-" + kind + "\n" + json.dumps(data, ensure_ascii=False) + "\n```"


GOAL = "同步降压，VIN 2.4~5.5V，VOUT 1.2V，IOUT 3A，FSW 4MHz。"
TEXT = "轻载下进入跳脉冲可能加剧输出纹波，应在模式切换前后扫描电流并检查峰峰值。"
DOC = "# 系统方案\n\n## 功率通路\n\n" + TEXT
TOPOLOGY = dict(
    title="功率与控制",
    application=dict(vin="2.4~5.5V"),
    pins=[dict(name="VIN", side="left", kind="power", desc="电源")],
    blocks=[dict(id="ctrl", group="control", name="控制器", summary="发出脉冲", signals=["PWM"]),
            dict(id="pwr", group="power", name="功率级", summary="开关驱动", signals=["SW"])],
    flows=[{"from": "ctrl", "to": "pwr", "label": "PWM", "kind": "control"}],
)
CARDS = [
    dict(kind="target", title="轻载纹波", body=TEXT, tags=["规格基线", "轻载"], scope="轻载"),
    dict(kind="question", title="关断时序", body="检查欠压关断时序并验证禁止脉冲，避免栅极出现毛刺。",
         tags=["文档导入", "时序"], scope="欠压"),
]


def graph(title, blocks, flows, **fields):
    def block(key, name, group, summary="", signals=()):
        return dict(id=key, name=name, group=group, summary=summary, signals=list(signals))

    return dict(title=title, blocks=[block(*b) for b in blocks],
                flows=[{"from": a, "to": b, "label": label, "kind": kind} for a, b, label, kind in flows],
                **fields)


# Sanitized TPS62088 snapshots, shared with the browser regression tests.
V1_FALLBACK = graph(
    "TPS62088 3A 高频同步降压转换器研发 参考拓扑（待核）",
    application=dict(
        cout="待核",
        feedback="FB",
        fsw="待核",
        inductor="待核",
        vin="2.4～5.5 V",
        vout="0.6～4.0 V / 0～3 A",
    ),
    pins=[
        dict(name="VIN", side="left", kind="power", desc="输入电源"),
        dict(name="EN", side="left", kind="control", desc="使能"),
        dict(name="SW", side="right", kind="sw", desc="开关节点"),
        dict(name="FB", side="right", kind="sense", desc="输出反馈"),
        dict(name="PG", side="right", kind="status", desc="电源状态"),
        dict(name="GND", side="bottom", kind="ground", desc="地"),
    ],
    blocks=[
        ("pwr", "M06驱动与功率级（3/3）", "power", "U13 F16驱动互锁及死区，U14 F17高侧开关，U15 F18低侧同步整流", []),
        ("ref", "M01偏置与基准（2/2）", "analog", "U01 F01内部偏置供电，U02 F02精密基准", []),
        ("prot", "M08保护执行与仲裁（5/4）", "protect", "U19 F22高限动作，U20 F23事件计数、F24打嗝重试，U21 F25负限动作，U22 F26仲裁恢复",
         []),
        ("fb", "M03反馈采样（2/2）", "analog", "U06 F07可调采样，U07 F08固定采样与配置", []),
        ("seq", "七、状态机与关键时序", "control", "职责与接口待核", []),
        ("ctrl", "M04控制核心（3/3）", "control", "U08 F09误差与迟滞判决，U09 F10电流纹波处理，U10 F11自适应导通时间", []),
        ("m6", "M02启停管理（4/3）", "control", "U03 F03 EN识别，U04 F04启动延时与软启动、F05预偏置启动，U05 F06有源放电", []),
        ("m7", "M05模式管理（4/2）", "control", "U11 F12自动切换、F13强制PWM、F14低压差退出省电，U12 F15百分百占空比", []),
        ("m8", "M07电流检测（3/3）", "analog", "U16 F19开关电流感知，U17 F20高侧限流判决，U18 F21负向限流判决", []),
        ("m9", "M09电源及温度监测（2/2）", "control", "U23 F27欠压锁定恢复，U24 F28过温关断恢复", []),
        ("m10", "M10 PG指示（3/3）", "control", "U25 F29下窗口，U26 F30上窗口，U27 F31开漏控制", []),
        ("m11", "24", "control", "F08、F12、F14", []),
        ("m12", "26", "control", "F07、F13、F21、F25", []),
        ("m13", "27", "control", "24项共用加7项差异", []),
        ("m14", "六、内部接口定义与保护修订", "protect", "职责与接口待核", []),
        ("m15", "M08→M06保护命令验收表", "protect", "职责与接口待核", []),
        ("m16", "启动与模式检查", "control", "职责与接口待核", []),
        ("m17", "指标与保护", "protect", "职责与接口待核", []),
    ],
    flows=[
        ("ref", "fb", "VREF", "analog"),
        ("fb", "ctrl", "误差信号", "sense"),
        ("ctrl", "pwr", "驱动", "control"),
        ("pwr", "fb", "输出采样", "sense"),
        ("pwr", "prot", "工况监测", "sense"),
        ("prot", "seq", "故障", "protect"),
        ("seq", "ctrl", "使能", "control"),
    ],
)
V1_NOISE = ["七、状态机与关键时序", "六、内部接口定义与保护修订", "24", "26", "27",
            "M08→M06保护命令验收表", "启动与模式检查", "指标与保护"]
V1_ONCHIP = [b for b in V1_FALLBACK["blocks"] if b["name"] not in V1_NOISE]

TPS62088 = graph(
    "TPS62088 同步降压系统架构与典型应用拓扑",
    application=dict(
        cout="22 µF，有效 11～26.4 µF",
        feedback="固定版 FB 直连输出，可调版分压采样与 CFF",
        fsw="典型 4 MHz",
        inductor="候选 0.33 / 0.47 / 0.24 µH",
        vin="2.4～5.5 V",
        vout="0.6～4.0 V，0～3 A",
    ),
    pins=[
        dict(name="VIN", side="left", kind="power", desc="输入电源 2.4～5.5 V"),
        dict(name="EN", side="left", kind="control", desc="高电平使能"),
        dict(name="SW", side="right", kind="sw", desc="开关节点"),
        dict(name="FB", side="right", kind="sense", desc="输出反馈采样"),
        dict(name="PG", side="top", kind="status", desc="开漏窗口状态输出"),
        dict(name="GND", side="bottom", kind="ground", desc="功率及信号参考地"),
    ],
    blocks=[
        ("input", "输入电源与 CIN", "power", "建立输入供电和低阻抗去耦回路，CIN 容值待核", ["VIN", "GND"]),
        ("startup", "使能与软启动", "control", "管理 EN、运行请求和软启动过程，典型 tSS 为 1.25 ms",
         ["EN", "VIN", "RUN_REQ", "SS"]),
        ("feedback", "外部反馈与前馈网络", "analog", "从 COUT 端采样，按版本配置直连、分压及 CFF", ["VOUT", "FB", "GND"]),
        ("reference", "基准及反馈调理", "analog", "形成调节参考和等效反馈，标称等效反馈为 600 mV", ["FB", "VFB_EQ", "VREF"]),
        ("ctrl", "DCS-Control 调节核心", "control", "根据反馈、启动控制及运行许可调节输出能量",
         ["VFB_EQ", "VREF", "SS", "RUN_OK", "MOD"]),
        ("mode", "PWM/PFM 与占空比管理", "control", "管理开关模式及 100% 占空比工作，具体版本和转换门限待核",
         ["MOD", "SW_REQ", "RUN_OK"]),
        ("driver", "高低侧驱动", "control", "执行开关请求、互锁及保护禁止动作，死区参数待核",
         ["SW_REQ", "RUN_OK", "OCP_INHIBIT", "DRV_H", "DRV_L"]),
        ("pwr", "同步 MOSFET 功率级", "power", "执行同步降压和正常续流，高低侧导通电阻各典型 26 mΩ",
         ["VIN", "GND", "DRV_H", "DRV_L", "SW", "I_HS"]),
        ("inductor", "外部电感 L", "power", "储能及限制电流变化率，按有效值和饱和电流选型", ["SW", "IL", "VOUT"]),
        ("output", "输出电容与输出节点", "power", "滤波并提供瞬态电荷，COUT 两端为输出测量参考面", ["VOUT", "IL", "GND"]),
        ("load", "系统负载与状态接收", "power", "接收输出供电及 PG 状态，负载包络和接收电气条件待核", ["VOUT", "IOUT", "PG", "GND"]),
        ("ocp", "高侧电流检测与限流", "protect", "达到 ILIM 后关闭高侧并保持低侧关闭，体二极管续流",
         ["I_HS", "ILIM", "OCP_INHIBIT", "LIMIT_EVENT"]),
        ("hiccup", "打嗝恢复管理", "protect", "32 次限流触发后停振，典型 128 µs 后重启",
         ["LIMIT_EVENT", "HICCUP_STOP", "RESTART_REQ"]),
        ("uvlo", "欠压锁定", "protect", "监测 VIN 下降门限及上升迟滞，冷启动裕量待核", ["VIN", "UVLO"]),
        ("otp", "过温保护", "protect", "监测结温，典型 150 °C 关断，下降迟滞典型 20 °C", ["TJ", "OTP"]),
        ("arbiter", "保护与运行协调", "protect", "协调使能、欠压、过温和打嗝恢复，联合仲裁次序待核",
         ["RUN_REQ", "UVLO", "OTP", "HICCUP_STOP", "RESTART_REQ", "RUN_OK"]),
        ("pg", "PG 窗口监测及开漏输出", "analog", "按等效反馈窗口输出状态，独立 OVP 动作依据待核", ["VFB_EQ", "PG"]),
        ("pullup", "PG 外部上拉", "analog", "上拉电压最高 5.5 V，电阻及接收端兼容性待核", ["VPU", "RPU", "PG"]),
    ],
    flows=[
        ("input", "pwr", "VIN 输入供能", "power"),
        ("input", "startup", "VIN 供电条件", "power"),
        ("input", "uvlo", "VIN 检测", "sense"),
        ("startup", "arbiter", "RUN_REQ 运行请求", "control"),
        ("startup", "ctrl", "SS 启动控制", "control"),
        ("arbiter", "ctrl", "RUN_OK 运行许可", "protect"),
        ("arbiter", "mode", "RUN_OK 模式许可", "protect"),
        ("arbiter", "driver", "开关许可及停振约束", "protect"),
        ("ctrl", "mode", "MOD 调制控制量", "control"),
        ("mode", "driver", "SW_REQ 开关请求", "control"),
        ("driver", "pwr", "DRV_H／DRV_L 高低侧驱动", "control"),
        ("pwr", "inductor", "SW 开关能量", "power"),
        ("inductor", "output", "IL 电感电流", "power"),
        ("output", "load", "VOUT 输出供电", "power"),
        ("output", "feedback", "COUT 端电压采样", "sense"),
        ("feedback", "reference", "FB 固定直连或可调分压", "analog"),
        ("reference", "ctrl", "VFB_EQ／VREF 反馈与参考", "analog"),
        ("reference", "pg", "等效反馈窗口检测", "sense"),
        ("pullup", "pg", "RPU 开漏上拉", "analog"),
        ("pg", "load", "PG 状态及接收确认", "control"),
        ("pwr", "ocp", "高侧电流检测", "sense"),
        ("ocp", "driver", "限流时双管关闭", "protect"),
        ("ocp", "hiccup", "LIMIT_EVENT 限流事件", "protect"),
        ("hiccup", "arbiter", "停振及重启请求", "protect"),
        ("uvlo", "arbiter", "UVLO 欠压约束", "protect"),
        ("pwr", "otp", "TJ 结温监测", "sense"),
        ("otp", "arbiter", "OTP 过温约束", "protect"),
    ],
)


class Topology(unittest.TestCase):
    def test_tps62088_preserves_all_internal_signals_and_removes_only_peripherals(self):
        raw = TPS62088
        clean = core_service.parse_or_synthesize_topology(fence("topology", raw))
        offchip = {"input", "feedback", "inductor", "output", "load", "pullup"}
        self.assertEqual(len(raw["blocks"]), 18)
        self.assertEqual(len(raw["flows"]), 27)
        self.assertEqual(len(clean["blocks"]), 12)
        self.assertEqual(clean["blocks"], [b for b in raw["blocks"] if b["id"] not in offchip])
        self.assertEqual(len(clean["flows"]), 17)
        self.assertEqual(clean["flows"], [f for f in raw["flows"] if not {f["from"], f["to"]} & offchip])
        self.assertEqual(clean["pins"], raw["pins"])
        self.assertEqual(clean["application"], raw["application"])
        self.assertEqual(core_service._clean_onchip_topology(deepcopy(clean)), clean)

    def test_legacy_fallback_bridges_noise_and_connects_every_module(self):
        clean = core_service.parse_or_synthesize_topology(DOC, fallback=V1_FALLBACK)
        self.assertEqual(len(V1_FALLBACK["blocks"]), 18)
        self.assertEqual(clean["blocks"], V1_ONCHIP)
        self.assertEqual(sorted(b["name"][:3] for b in clean["blocks"]), [f"M{i:02}" for i in range(1, 11)])
        endpoints = [(f["from"], f["to"]) for f in clean["flows"]]
        self.assertEqual(endpoints.count(("prot", "ctrl")), 1)
        self.assertEqual({k for edge in endpoints for k in edge}, {b["id"] for b in V1_ONCHIP})
        self.assertTrue({("m6", "ctrl"), ("m7", "ctrl"), ("pwr", "m8"),
                         ("m9", "prot"), ("fb", "m10")} <= set(endpoints))
        self.assertFalse(any(a == b for a, b in endpoints))
        self.assertEqual(core_service._clean_onchip_topology(deepcopy(clean)), clean)

    def test_remove_noise_without_inventing_a_bypass_for_external_passives(self):
        external = ("外部电感 L", "片外输入", "输出电容", "系统负载", "外部分压", "PG 外部上拉")
        noise = ("24", "26/27", "第六章保护", "模块职责矩阵", "M08→M06命令表")
        for name in external + noise:
            with self.subTest(name=name):
                blocked = graph("测试", [("src", "控制器", "control"), ("x", name, "analog"),
                                         ("dst", "功率级", "power")],
                                [("src", "x", "A", "control"), ("x", "dst", "B", "control")])
                edges = core_service._clean_onchip_topology(blocked)["flows"]
                expected = [] if name in external else [("src", "dst")]
                self.assertEqual([(f["from"], f["to"]) for f in edges], expected)
                link = {"from": "src", "to": "dst", "label": "C", "kind": "power"}
                direct = dict(blocked, flows=blocked["flows"] + [link])
                self.assertEqual(core_service._clean_onchip_topology(direct)["flows"], [link])

    def test_secondary_peripheral_markers_need_the_matching_id_or_context(self):
        raw = graph("测试", [("input", "VIN", "power"), ("ext_l", "L1", "power"),
                           ("cout", "输出节点", "power"), ("rload", "负载", "power"),
                           ("feedback", "前馈网络", "analog"), ("pg_pullup", "上拉电阻", "analog")], [])
        raw["blocks"][0]["summary"] = "输入电源去耦回路"
        raw["blocks"] += TOPOLOGY["blocks"]
        raw["flows"] = TOPOLOGY["flows"]
        clean = core_service._clean_onchip_topology(raw)
        self.assertEqual(clean["blocks"], TOPOLOGY["blocks"])
        self.assertEqual(clean["flows"], TOPOLOGY["flows"])

    def test_ambiguous_ids_and_insufficient_evidence_are_left_alone(self):
        onchip = graph("测试", [("input", "输入电源 UVLO 保护", "protect"),
                               ("load", "轻载检测与负载检测", "analog"), ("feedback", "反馈补偿", "analog"),
                               ("output", "开漏输出级", "power")],
                       [("input", "load", "EN", "control"), ("load", "feedback", "FB", "sense"),
                        ("feedback", "output", "DRV", "control")])
        ambiguous = graph("测试", [("pwr", "功率级", "power"), ("cin", "CIN", "power"),
                                  ("noise", "24", "control")], [("cin", "pwr", "VIN", "power")])
        for raw in (TOPOLOGY, onchip, ambiguous):
            self.assertEqual(core_service._clean_onchip_topology(deepcopy(raw)), raw)

    def test_markdown_ignores_counts_chapters_and_checklists(self):
        headings = "".join(f"## {name}\n" for name in V1_NOISE)
        table = ("| 共用功能数 | 模块数 |\n| --- | --- |\n| 总数 | 合计 |\n\n"
                 "| 功能模块 | 职责 | 信号 |\n| --- | --- | --- |\n")
        names = [b["name"] for b in V1_ONCHIP]
        rows = "".join(f"| {name} | 职责 | FB |\n" for name in V1_NOISE + names)
        markdown = headings + table + rows
        self.assertEqual([name for name, *_ in core_service._markdown_modules(markdown)], names)
        fresh = core_service.parse_or_synthesize_topology(markdown)
        ids = {b["id"] for b in fresh["blocks"]}
        self.assertEqual(ids, {f[k] for f in fresh["flows"] for k in ("from", "to")})

    def test_extract_clamp_normalize_and_drop_invalid_edges(self):
        payload = dict(TOPOLOGY, title="测试\x01" + "字" * 500, private="ignored",
                       pins=[dict(name="VIN", kind="bad", side=[], desc="输入\u202e电源")],
                       blocks=[dict(TOPOLOGY["blocks"][0], group="bad", signals=["FB", {}, "FB"]),
                               TOPOLOGY["blocks"][1], None],
                       flows=[dict(TOPOLOGY["flows"][0], kind="bad"), {"from": "ctrl", "to": "missing"}])
        topology = core_service.parse_or_synthesize_topology(fence("topology", payload))
        self.assertFalse(core_store._BAD.search(str(topology["title"])))
        self.assertLessEqual(len(topology["title"]), 120)
        self.assertNotIn("private", topology)
        pin, = topology["pins"]
        self.assertEqual(pin["desc"], "输入电源")
        self.assertIn(pin["side"], ("left", "right", "top", "bottom"))
        self.assertIn(pin["kind"], ("control", "power", "sw", "sense", "status", "ground"))
        self.assertEqual(topology["blocks"][0]["signals"], ["FB"])
        self.assertIn(topology["blocks"][0]["group"], ("power", "control", "analog", "protect"))
        link, = topology["flows"]
        self.assertEqual(link["to"], "pwr")
        self.assertIn(link["kind"], ("control", "power", "analog", "sense", "protect"))

    def test_matrix_binds_power_role_before_heading_and_placeholders_preserve_specs(self):
        markdown = ("## 功率预算\n\n| 模块 | 职责 | 信号 |\n| --- | --- | --- |\n"
                    "| 功率级 | 开关驱动 | VIN, SW |\n")
        for unknown in ("待核", "未知", "TBD", "tbd"):
            with self.subTest(unknown=unknown):
                raw = dict(application=dict(vin=unknown, vout=unknown, fsw="5MHz"))
                graph = core_service.parse_or_synthesize_topology(markdown + fence("topology", raw), GOAL)
                app = graph["application"]
                self.assertEqual((app["vin"], app["vout"], app["fsw"]), ("2.4~5.5V", "1.2V / 3A", "5MHz"))
                power = next(b for b in graph["blocks"] if b["id"] == "pwr")
                self.assertEqual((power["name"], power["summary"], power["signals"]),
                                 ("功率级", "开关驱动", ["VIN", "SW"]))

    def test_deterministic_fallback_derives_headings_table_and_units(self):
        markdown = ("## 软启动模块\n\n| 模块 | 职责 | 信号 |\n| --- | --- | --- |\n"
                    "| 电流保护 | 峰值检测 | ILIM, FAULT |\n\nL=0.47µH，COUT=22µF。\n")
        for invalid in ("", "```aw-topology\n[{oops]\n```", fence("topology", [1, 2])):
            with self.subTest(invalid=invalid):
                t = core_service.parse_or_synthesize_topology(markdown + invalid, GOAL, "样片")
                self.assertEqual(t, core_service.parse_or_synthesize_topology(markdown, GOAL, "样片"))
                self.assertIn("样片", t["title"])
                self.assertTrue({"软启动模块", "电流保护"} <= {x["name"] for x in t["blocks"]})
                self.assertEqual(t["application"]["fsw"], "4MHz")
                self.assertEqual(t["application"]["vin"], "2.4~5.5V")
                self.assertEqual(t["application"]["cout"], "22µF")
                self.assertGreaterEqual(len(t["pins"]), 5)
                ids = {x["id"] for x in t["blocks"]}
                self.assertGreaterEqual(len(t["flows"]), 4)
                self.assertTrue(all({f["from"], f["to"]} <= ids for f in t["flows"]))


class TwoTier(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.delivery = DOC + "\n\n" + fence("topology", TOPOLOGY)
        self.check_report = "完成独立复核。"
        self.fix_id = self.decision = ""
        self.calls = []
        self.start()
        self.addCleanup(self.close)
        self.pid = self.project("隔离项目")

    def start(self):
        self.desk = jobs.Desk(self.root / "desk", execute=self.fake, enabled=True, limit=2)
        self.service = core_service.CoreService(self.desk, self.root / "core", pmic_only=True)
        self.store = self.service.store

    def close(self):
        self.service.close()
        self.desk.close()

    def fake(self, prompt, event, stop, schema):
        instructions, packet = prompt.split("工作包 JSON\n")
        data = json.loads(packet)
        self.calls.append((data["phase"], instructions))
        if data["phase"] == "work":
            value = "核对功率级电流裕量。" + TEXT
        elif data["phase"] == "check":
            fixes = [dict(task=self.fix_id, reason="峰值电流超过边界")] if self.fix_id else []
            value = json.dumps(dict(report=self.check_report, fixes=fixes))
        else:
            value = json.dumps(dict(deliverable=self.delivery, needs_decision=bool(self.decision),
                                    decision=self.decision, next_step="核对依据。"))
        return dict(text=value, proof="isolated", engine="synthetic")

    def project(self, name):
        return self.service.operate(dict(action="project", name=name, goal=GOAL, requestId=uuid4().hex))["id"]

    def change(self, action, **kw):
        return self.service.operate(dict(dict(action=action, projectId=self.pid, requestId=uuid4().hex), **kw))

    def dispatch(self, target, **kwargs):
        spec = dict(dict(projectId=self.pid, task="核对控制环路", flow="technical"), **kwargs)
        if target:
            spec["deliveryTarget"] = target
        preview = self.service.preview(spec)
        self.assertFalse(preview["blockers"])
        self.assertEqual(preview["deliveryTarget"], target)
        return self.service.dispatch(dict(action="dispatch", spec=spec, confirmed=True,
                                          digest=preview["digest"], requestId=uuid4().hex))

    def drain(self):
        for _ in range(24):
            self.desk.tick()
            deadline = time.monotonic() + 6
            while self.desk.active:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.003)
            if not self.desk._pending and not self.desk.select():
                return
        self.fail("isolated queue did not settle")

    def state(self):
        return self.service.state(self.pid)

    def doc(self):
        return self.service.get_architecture(self.pid)["architecture"]

    def save(self, **kw):
        return self.change("saveArchitecture", **dict(dict(title="系统方案", markdown=DOC), **kw))

    def test_pmic_drawing_decisions_stay_on_drawing_through_recovery_and_closure(self):
        for decision in ("approve", "return"):
            item = self.change("stage", proposal=dict(subject=decision, title="偏置", summary="低温启动"))
            answer = self.change("decide", id=item["id"], rev=item["rev"], sha=item["sha"],
                                 decision=decision, confirmed=True, ackUnknown=True, note="核对启动裕量")
            self.assertNotIn("noteWarning", answer)
        self.assertFalse(self.state()["cards"])
        self.close()
        self.start()
        with patch.object(self.service, "record_decision", wraps=self.service.record_decision) as record:
            self.service.recover()
            records = self.service.reviews.gate.view(self.pid)
            self.assertCountEqual([r["feedback"][-1]["decision"] for r in records], ["approve", "return"])
            preview = self.change("previewProjectArchive")
            self.assertEqual(preview["drawingCount"], 2)
            self.assertFalse(preview["cards"] or self.state()["cards"])
            archive = self.change("archiveAndDeleteProject", confirmName="隔离项目",
                                  previewDigest=preview["previewDigest"])
            self.assertEqual(self.service.get_archive(archive["archiveId"])["cards"], [])
            record.assert_not_called()

    def test_core_13_still_collects_drawing_decisions_and_recovers_once(self):
        self.service.pmic_only = False
        first = self.change("stage", proposal=dict(subject="基准", title="电流", summary="支路"))
        self.change("decide", id=first["id"], rev=first["rev"], sha=first["sha"],
                    decision="approve", confirmed=True, ackUnknown=True, note="保留本版")
        self.assertEqual([c["kind"] for c in self.state()["cards"]], ["decision"])
        other = self.change("stage", proposal=dict(subject="偏置", title="偏置", summary="高温"))
        self.service.reviews.gate.decide(self.pid, other["id"], other["rev"], other["sha"],
                                         "return", "核对电流", uuid4().hex)
        self.service.recover()
        self.service.recover()
        cards = self.service.view(self.pid)["cards"]
        self.assertCountEqual([c["body"] for c in cards], ["保留本版", "核对电流"])
        self.assertTrue(all(c["kind"] == "decision" and c["state"] == "draft" for c in cards))

    def test_pmic_context_tiers_and_personal_rule_budget(self):
        def capture(kind, body, **fields):
            return self.change("capture", kind=kind, title=body[:10], body=body, state="active", **fields)["id"]

        spec = capture("rule", "晶圆尺寸范围", tags=["规格基线"])
        target = capture("target", "最大结温")
        question = capture("question", "封装待选")
        imported = capture("note", "丝印字符", tags=["文档导入"], pinned=True)
        pinned = capture("lesson", "避开盲孔", pinned=True)
        general = capture("rule", "匹配策略")
        personal = capture("rule", "ZETA " + "甲" * 2400, library="personal", pinned=True)
        view = self.service.view(self.pid)
        args = dict(task="OPAMP", role="custom", auto=False, budget=1400)
        legacy = core_context.build_context(view, **args)
        self.assertTrue(legacy["blockers"])
        self.assertTrue(all("sourceTier" not in c for c in legacy["omitted"]))
        result = core_context.build_context(view, pmic_only=True, **args)
        self.assertFalse(result["blockers"])
        self.assertCountEqual([c["id"] for c in result["selected"]], [spec, imported, pinned])
        self.assertCountEqual([c["id"] for c in result["omitted"]], [target, question, general, personal])
        for card in result["selected"] + result["omitted"]:
            expected = ("spec_boundary", "规格硬边界")
            if card["id"] in (general, pinned):
                expected = ("project_experience", "项目模块经验")
            if card["id"] == personal:
                expected = ("personal_knowledge", "本人跨项目知识")
            self.assertEqual((card["sourceTier"], card["sourceLabel"]), expected)

        # Older local snapshots may only identify personal knowledge by its M code.
        local = next(c for c in view["cards"] if c["id"] == personal)
        self.assertTrue(local["code"].startswith("M"))
        args.update(pmic_only=True, budget=6000)
        manual = core_context.build_context(view, include=[personal, general], **args)
        self.assertEqual([c["why"] for c in manual["selected"] if c["id"] in (personal, general)],
                         ["手动指定", "手动指定"])
        for legacy in (False, True):
            if legacy:
                local.pop("library")
            with self.subTest(legacy=legacy):
                query = dict(args, task="ZETA", auto=True)
                ranked = core_context.build_context(view, **query)
                self.assertNotIn(personal, [c["id"] for c in ranked["selected"]])
                self.assertNotIn(local["body"], ranked["text"])
                requested = core_context.build_context(view, include=[personal], **query)
                selected = next(c for c in requested["selected"] if c["id"] == personal)
                self.assertEqual((selected["why"], selected["sourceTier"]), ("手动指定", "personal_knowledge"))
                self.assertIn(local["body"], requested["text"])
        next(c for c in view["cards"] if c["id"] == spec)["stale"] = True
        stale = core_context.build_context(view, **args)
        self.assertIn("已过期", str(stale["warnings"]))
        self.assertNotIn(spec, [c["id"] for c in stale["selected"]])

    def test_pmic_preview_and_dispatch_guard_ignore_unselected_personal_and_module_rules(self):
        cfg = dict(projectId=self.pid, flow="technical", task="核对控制环路", deliveryTarget="analysis")
        run = self.dispatch("analysis")
        guard = self.desk.rows[run["ids"][0]]["coreGuard"]
        basis = self.change("capture", state="active", library="personal", body="橄榄石")
        self.change("capture", state="active", kind="rule", library="personal", pinned=True, body="石英",
                    refs=[dict(id=basis["id"], rev=1)])
        self.change("revise", id=basis["id"], rev=1, body="碳酸钙", reason="更正")
        self.change("capture", state="active", kind="rule", body="硅酸盐")
        preview = self.service.preview(cfg)
        self.assertFalse(preview["blockers"])
        self.assertEqual(preview["guardHash"], guard)
        self.assertTrue(all("sourceLabel" in c for step in preview["steps"] for c in step["omitted"]))
        self.assertFalse(self.state()["runs"][0]["stale"])
        self.drain()
        self.assertEqual(self.state()["runs"][0]["state"], "done")
        self.change("capture", state="active", kind="rule", tags=["文档导入"], body="硬边界")
        self.assertNotEqual(self.service.preview(cfg)["guardHash"], guard)

    def test_legacy_sqlite_reads_clean_only_requested_topology_without_rewriting_versions(self):
        # Bypass current parse/save normalization to reproduce previously sealed SQLite records.
        for raw in (V1_FALLBACK, TPS62088):
            markdown = DOC if raw is V1_FALLBACK else DOC + "\n\n" + fence("topology", raw)
            self.store.save_architecture(self.pid, raw["title"], markdown, raw, request_id=uuid4().hex)
        with closing(sqlite3.connect(self.store.db)) as db:
            sql = "SELECT * FROM project_architectures WHERE project_id=? ORDER BY rev"
            before = db.execute(sql, (self.pid,)).fetchall()
            versions = [dict(v, staleRefCount=0) for v in self.store.list_architectures(self.pid)]
            self.assertEqual([v["blockCount"] for v in versions], [18, 18])
            latest, previous = self.state()["architectures"]
            self.assertEqual((latest["blockCount"], previous["blockCount"]), (12, 18))
            self.assertEqual(previous, versions[1])
            with patch.object(self.service, "pmic_only", False):
                self.assertEqual(self.state()["architectures"], versions)
            for rev, expected in ((1, V1_FALLBACK), (2, TPS62088), (None, TPS62088)):
                with self.subTest(rev=rev):
                    response = self.service.get_architecture(self.pid, rev)
                    clean = response["architecture"]["topology"]
                    self.assertEqual(response["versions"], versions)
                    self.assertEqual(clean, core_service._clean_onchip_topology(expected))
                    self.assertEqual(len(clean["blocks"]), 10 if rev == 1 else 12)
                    stored = self.store.get_architecture(self.pid, rev)["architecture"]
                    self.assertEqual(stored["topology"], expected)
                    self.assertEqual(response["architecture"]["markdown"], stored["markdown"])
            self.assertEqual(db.execute(sql, (self.pid,)).fetchall(), before)
            self.assertFalse(self.calls)

    def test_cockpit_projects_only_latest_onchip_blocks_flows_and_four_risks(self):
        self.save(markdown=self.delivery)
        raw = graph("应用电路", [("cin", "CIN", "power"), ("L1", "L1", "power"), ("cout", "COUT", "power")],
                    [("cin", "pwr", "VIN", "power"), ("pwr", "L1", "SW", "power"),
                     ("L1", "cout", "VOUT", "power"), ("ctrl", "pwr", "驱动" * 43, "control")])
        signals = [f"PWM{i}" for i in range(10)]
        raw["blocks"].extend([dict(TOPOLOGY["blocks"][0], summary="调节" * 90, signals=signals, extra="私有注释"),
                              TOPOLOGY["blocks"][1]])
        risks = ["待复查" * 80, "复核死区", "验证启动", "扫描负载", "仅见详情"]
        self.store.save_architecture(self.pid, "功率级", DOC, raw, open_risks=risks, request_id=uuid4().hex)
        versions = self.store.list_architectures(self.pid)
        self.assertEqual([v["blockCount"] for v in versions], [5, 2])
        self.assertFalse(any(set(v) & {"blocks", "flows", "topology", "openRisks", "_latest_topology",
                                        "_latest_risks"} for v in versions))
        expanded = self.store.list_architectures(self.pid, include_latest=True)
        self.assertEqual(expanded[1:], versions[1:])
        self.assertEqual(expanded[0], dict(versions[0], _latest_topology=raw, _latest_risks=risks))
        blocks = [dict(TOPOLOGY["blocks"][0], summary="调节" * 80, signals=signals[:8]), TOPOLOGY["blocks"][1]]
        latest, previous = self.state()["architectures"]
        self.assertEqual(latest, dict(versions[0], staleRefCount=0, blocks=blocks, blockCount=len(blocks),
                                      flows=[dict(TOPOLOGY["flows"][0], label="驱动" * 40)],
                                      openRisks=[r[:220] for r in risks[:4]]))
        self.assertEqual(previous, dict(versions[1], staleRefCount=0))
        self.assertEqual(self.store.get_architecture(self.pid)["architecture"]["topology"], raw)

    def test_cockpit_tolerates_missing_and_malformed_legacy_graph_lists(self):
        for raw in ({}, {"blocks": 1, "flows": 2}, {"blocks": [None, {}], "flows": [{"to": []}]}):
            with self.subTest(raw=raw):
                self.store.save_architecture(self.pid, "旧版", DOC, raw, request_id=uuid4().hex)
                latest = self.state()["architectures"][0]
                self.assertEqual((latest["blocks"], latest["flows"], latest["openRisks"]), ([], [], []))

    def test_version_history_is_immutable_and_does_not_invalidate_exports(self):
        before = self.state()
        self.assertIsNone(self.doc())
        key = uuid4().hex
        old = self.save(markdown=self.delivery, reason="初版", requestId=key,
                        topology=dict(TOPOLOGY, title="应忽略"))
        self.assertEqual(old["rev"], 1)
        self.assertEqual(old["architecture"]["cleanMarkdown"], DOC)
        self.assertEqual(old["architecture"]["topology"]["title"], TOPOLOGY["title"])
        self.assertTrue(self.save(markdown=self.delivery, reason="初版", requestId=key,
                                  topology=dict(TOPOLOGY, title="应忽略"))["replayed"])
        with self.assertRaises(core_store.Conflict):
            self.save(title="内容有变化", requestId=key)
        new = self.save(markdown=DOC + "\n```aw-topology\nbad\n```", topology=dict(TOPOLOGY, title="显式拓扑"))
        self.assertEqual(new["architecture"]["topology"]["title"], "显式拓扑")
        self.assertEqual(new["architecture"]["status"], "manual")
        first = self.service.get_architecture(self.pid, "1")
        self.assertEqual(first["architecture"], dict(old["architecture"], goalOutdated=False,
                                                     currentGoalRev=1, updatedSpecs=[]))
        self.assertEqual(first["currentRev"], 2)
        self.assertEqual([v["rev"] for v in first["versions"]], [2, 1])
        self.assertEqual(first["versions"][0]["blockCount"], 2)
        self.assertNotIn("markdown", first["versions"][0])
        after = self.service.state(self.pid, before["cursor"])
        self.assertEqual(after["architectures"], [
            dict(first["versions"][0], blocks=TOPOLOGY["blocks"], flows=TOPOLOGY["flows"], openRisks=[]),
            first["versions"][1],
        ])
        self.assertEqual([a["staleRefCount"] for a in after["architectures"]], [0, 0])
        self.assertIsNone(self.service.state(self.pid, after["cursor"]))
        self.assertEqual(after["version"], before["version"])
        self.assertFalse(after["cards"])
        blob, _ = self.service.export(self.pid, before["version"])
        with ZipFile(BytesIO(blob)) as bundle:
            index = json.loads(bundle.read("index.json"))
            self.assertEqual((index["version"], index["architectureCount"]), (before["version"], 2))
            self.assertEqual(index["architectureRev"], 2)
            self.assertEqual(index["architectures"], self.store.list_architectures(self.pid))
            self.assertEqual(json.loads(bundle.read("architectures.json")),
                             [new["architecture"], old["architecture"]])
            markdown = bundle.read("00_项目架构与典型应用拓扑.md").decode()
            self.assertIn("显式拓扑", markdown)
            self.assertIn("初版", markdown)
            self.assertIn(TEXT, markdown)
            checksums = bundle.read("SHA256SUMS.txt").decode()
            for name in ("architectures.json", "00_项目架构与典型应用拓扑.md"):
                self.assertIn(f"{hashlib.sha256(bundle.read(name)).hexdigest()}  {name}\n", checksums)
        for bad in (0, -1, "x", True, "9999"):
            with self.assertRaises(ValueError):
                self.service.get_architecture(self.pid, bad)
        with closing(sqlite3.connect(self.store.db)) as db:
            for sql in ("UPDATE project_architectures SET title='new'", "DELETE FROM project_architectures"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)

    def test_regular_export_rechecks_architecture_ledger_after_compression(self):
        version = self.state()["version"]
        original = core_service.core_export.build_export

        def changed(*args):
            bundle = original(*args)
            self.save()
            return bundle

        with patch.object(core_service.core_export, "build_export", side_effect=changed):
            with self.assertRaises(core_store.Conflict):
                self.service.export(self.pid, version)
        self.assertEqual(self.state()["version"], version)

    def test_same_revision_content_change_stales_both_work_and_architecture(self):
        source = self.change("capture", body="VIN 5V", state="active")
        self.dispatch("architecture", include=[source["id"]])
        self.drain()
        view = self.service.view(self.pid)
        self.assertFalse(self.service._runs(view)[0]["stale"])
        self.assertFalse(self.doc()["updatedSpecs"])
        # Simulate a host's winning revision without rewriting the sealed local history.
        view["cards"][0]["body"] = "VIN 4V"
        self.assertTrue(self.service._runs(view)[0]["stale"])
        with patch.object(self.service, "view", return_value=view):
            update, = self.doc()["updatedSpecs"]
        self.assertEqual((update["id"], update["pinnedRev"], update["currentRev"]), (source["id"], 1, 1))
        self.assertTrue(update["stale"])

    def test_publish_after_same_revision_replacement_keeps_frozen_content_on_manual_edit(self):
        source = self.change("capture", kind="target", title="输入电压", body="VIN 5V", state="active")
        pin = dict(id=source["id"], rev=1)
        self.desk.core_delivery = None
        run = self.dispatch("architecture", include=[pin["id"]])
        self.drain()
        original = core_store.card_digest(self.service.view(self.pid)["cards"][0])
        # Simulate a host replacing the provisional peer row before the first publication.
        with self.store._open(write=True) as db:
            db.execute("DROP TRIGGER card_revisions_UPDATE")
            db.execute("UPDATE card_revisions SET details=json_set(details,'$.body','VIN 4V') "
                       "WHERE project_id=? AND id=? AND rev=1", (self.pid, pin["id"]))
            core_store._protect(db, "card_revisions", ("UPDATE",))
        published = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual((published["status"], published["refs"]), ("needs_verify", [pin]))
        edited = self.save(baseRev=1)["architecture"]
        self.assertEqual(edited["refs"], [pin])
        for version in self.store.list_architectures(self.pid, include_refs=True):
            self.assertEqual(version["refs"], [dict(pin, digest=original)])
            data = self.service.get_architecture(self.pid, version["rev"])
            update, = data["architecture"]["updatedSpecs"]
            self.assertEqual((update["pinnedRev"], update["currentRev"], update["stale"]), (1, 1, True))
            self.assertEqual([v["staleRefCount"] for v in data["versions"]], [1, 1])

    def test_sensitive_architecture_does_not_poison_future_archives(self):
        for fields in (dict(markdown="原始位置 /home/engineer/net.scs"), dict(reason="资料在 %TEMP%")):
            with self.assertRaises(ValueError):
                self.save(**fields)
        self.assertIsNone(self.doc())
        self.assertEqual(self.save()["rev"], 1)

    def test_legacy_database_read_only_then_concurrent_source_replay(self):
        other = self.project("第二项目")
        with closing(sqlite3.connect(self.store.db)) as db:
            db.execute("DROP TABLE project_architectures")
        self.assertEqual(self.state()["architectures"], [])
        self.assertIsNone(self.doc())
        with closing(sqlite3.connect(self.store.db)) as db:
            self.assertFalse(core_store._architectures_exist(db))

        def save(pid):
            return self.store.save_architecture(pid, "原理", DOC, TOPOLOGY, source_key="same-source",
                                                request_id=uuid4().hex)
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(save, [self.pid] * 4))
        self.assertEqual(sum(x["replayed"] for x in receipts), 3)
        self.assertFalse(save(other)["replayed"])
        self.assertEqual(len(self.store.list_architectures(self.pid)), 1)

    def test_manual_edit_of_large_rescued_architecture_preserves_original_risks(self):
        original = DOC + ("\n" + TEXT) * 3000
        self.assertGreater(len(original), 96000)
        self.store.save_architecture(self.pid, "多岗汇总", original, TOPOLOGY, status="needs_verify",
                                     open_risks=["待核实各岗结论"], request_id=uuid4().hex)
        edited = original + "\n补充复核意见。"
        saved = self.save(baseRev=1, markdown=edited)["architecture"]
        self.assertEqual((saved["rev"], saved["markdown"], saved["openRisks"]), (2, edited, ["待核实各岗结论"]))
        self.assertEqual(self.service.get_architecture(self.pid, 1)["architecture"]["markdown"], original)

    def test_manual_request_replay_keeps_original_goal_and_topology(self):
        request = uuid4().hex
        first = self.save(requestId=request)
        self.change("goal", rev=1, goal="不同项目目标，VIN 8V，VOUT 4V。")
        retry = self.save(requestId=request)
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["architecture"], first["architecture"])
        self.assertEqual(self.save()["architecture"]["topology"]["application"]["vin"], "8V")

    def test_manual_base_revision_inherits_goal_risks_and_specs_and_binds_replay(self):
        spec = self.change("capture", kind="target", body="VIN 5V", state="active")
        self.decision = "请选择负载范围。"
        self.dispatch("architecture", include=[spec["id"]])
        self.drain()
        self.change("goal", rev=1, goal="升压，VIN 8V，VOUT 12V。")
        self.change("revise", id=spec["id"], rev=1, body="VIN 8V", reason="核对输入")
        clean = self.save()["architecture"]
        self.assertEqual((clean["goalRev"], clean["refs"], clean["openRisks"]), (2, [], []))
        request = uuid4().hex
        edited = self.save(baseRev=1, requestId=request)["architecture"]
        self.assertEqual((edited["status"], edited["goalRev"], edited["rev"]), ("manual", 1, 3))
        self.assertEqual(edited["refs"], [dict(id=spec["id"], rev=1)])
        self.assertEqual(edited["openRisks"], [self.decision])
        self.assertEqual(edited["topology"]["application"]["vin"], "2.4~5.5V")
        self.assertEqual(self.state()["architectures"][0]["staleRefCount"], 2)
        self.assertEqual(self.save(baseRev=1, requestId=request)["architecture"], edited)
        for base in (2, None):
            with self.subTest(base=base), self.assertRaises(core_store.Conflict):
                self.save(baseRev=base, requestId=request)
        for base in (True, "1", 0, -1, 1.0, 99):
            with self.subTest(base=base), self.assertRaises(ValueError):
                self.save(baseRev=base)
        self.assertEqual(len(self.store.list_architectures(self.pid)), 3)

    def test_live_architecture_pins_report_changes_without_rewriting_history(self):
        source = self.change("capture", kind="target", title="电压", body="VIN 5V", state="active")
        pin = dict(id=source["id"], rev=1)
        child = self.change("capture", kind="note", body="依赖电压", refs=[pin], state="active")
        retired = self.change("capture", kind="note", body="旧目标", state="active")
        self.dispatch("architecture", include=[child["id"], retired["id"]])
        self.drain()
        saved = self.store.get_architecture(self.pid)["architecture"]
        self.assertEqual(len(saved["refs"]), 3)
        before = self.state()
        self.assertFalse(self.doc()["updatedSpecs"])
        self.change("revise", **pin, body="VIN 4V", reason="规格变更")
        self.change("retire", id=retired["id"], rev=1, reason="已撤回")
        self.change("goal", rev=1, goal="核实输入电压范围")
        self.save()
        data = self.service.get_architecture(self.pid, 1)
        arch = data["architecture"]
        self.assertTrue(arch["goalOutdated"])
        self.assertEqual((arch["goalRev"], arch["currentGoalRev"]), (1, 2))
        self.assertEqual(arch["markdown"], self.delivery)
        changes = {r["id"]: r for r in arch["updatedSpecs"]}
        self.assertEqual(changes[source["id"]], dict(id=source["id"], code=source["code"], title="电压",
                                                    pinnedRev=1, currentRev=2, state="active", stale=False))
        self.assertTrue(changes[child["id"]]["stale"])
        self.assertEqual(changes[child["id"]]["currentRev"], 1)
        self.assertEqual(changes[retired["id"]]["state"], "retired")
        versions = self.service.state(self.pid, before["cursor"])["architectures"]
        self.assertEqual([v["staleRefCount"] for v in versions], [0, 4])
        self.assertTrue(all("refs" not in v and "markdown" not in v for v in versions))
        self.assertEqual(self.store.get_architecture(self.pid, 1)["architecture"], saved)

    def test_missing_architecture_reference_is_advisory(self):
        missing = "K-" + uuid4().hex
        self.store.save_architecture(self.pid, "历史资料", DOC, TOPOLOGY,
                                     refs=[dict(id=missing, rev=3)], request_id=uuid4().hex)
        row, = self.doc()["updatedSpecs"]
        self.assertEqual((row["id"], row["pinnedRev"], row["currentRev"], row["state"], row["stale"]),
                         (missing, 3, 0, "missing", True))
        self.assertEqual(self.state()["architectures"][0]["staleRefCount"], 1)

    def test_archive_seals_all_revisions_and_recovers_from_verified_manifest(self):
        first = self.save(markdown=self.delivery, reason="初步方案")["architecture"]
        self.change("goal", rev=1, goal="重新验证轻载工况")
        spec = self.change("capture", body="允许跳脉冲", kind="target", state="active")
        self.decision = "请确认频率"
        self.delivery = DOC + "\n\n## 第二版功耗预算"
        self.dispatch("architecture", include=[spec["id"]])
        self.drain()
        latest = self.store.get_architecture(self.pid)["architecture"]
        self.assertEqual((latest["rev"], latest["goalRev"], latest["status"]), (2, 2, "needs_decision"))
        preview = self.change("previewProjectArchive")
        self.assertEqual([r["rev"] for r in preview["architectures"]], [2, 1])
        self.assertIn("含项目架构 2 版（当前 V2，随原理拓扑一并永久封存）。", preview["summaryDraft"])
        self.assertNotIn("随项目删除", preview["summaryDraft"])
        receipt = self.change("archiveAndDeleteProject", confirmName="隔离项目",
                              previewDigest=preview["previewDigest"], summary=preview["summaryDraft"])
        key = receipt["archiveId"]
        self.close()
        self.start()
        self.service.recover()
        self.assertFalse(self.store.has_project(self.pid))
        archive = self.service.get_archive(key)
        self.assertTrue(archive["diskVerified"])
        self.assertEqual(archive["architectures"], [latest, first])
        self.assertEqual(archive["latestArchitecture"], latest)
        self.assertEqual((archive["stats"]["architectureCount"], archive["stats"]["architectureRev"]), (2, 2))
        name = "00_项目架构与典型应用拓扑.md"
        content, _ = self.service.export_archive(key)
        with ZipFile(BytesIO(content)) as bundle:
            self.assertIn(name, bundle.read("README_知识存档总览.md").decode())
            text = bundle.read(name).decode()
            for part in ("第二版功耗预算", "初步方案", TOPOLOGY["title"], self.decision):
                self.assertIn(part, text)
            self.assertIn(hashlib.sha256(bundle.read(name)).hexdigest() + "  " + name,
                          bundle.read("SHA256SUMS.txt").decode())
            manifest = json.loads(bundle.read("archive_manifest.json"))
            self.assertEqual(manifest["architectures"], [latest, first])
        with closing(sqlite3.connect(self.store.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM archived_architectures").fetchone(), (2,))
            for sql in ("UPDATE archived_architectures SET title='new'", "DELETE FROM archived_architectures"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
            db.execute("DROP TABLE archived_architectures")
            db.commit()
        self.assertEqual(self.service.get_archive(key)["architectures"], [latest, first])
        path = self.store.root / "knowledge_archive" / receipt["folderName"] / "archive_manifest.json"
        path.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.service.get_archive(key)

    def test_no_architecture_matches_legacy_archive_bytes_and_verifies_without_new_table(self):
        # The checksum list covers the exact eight payloads, in order, on 5725f2e.
        stats = dict(cardCount=0, verifiedCount=0, runCount=0, drawingCount=0,
                     categoryCounts=dict.fromkeys(dict(core_store.ARCHIVE_CATEGORIES), 0))
        sample = dict(projectName="旧项目", projectId="P-" + "1"*32, archivedAt="2026-12-01", goalRev=1,
                      goal="目标", summary="", verifyNotes=[], cards=[], stats=stats)
        files = core_store._archive_files(sample)
        self.assertEqual(files, core_store._archive_files(dict(sample, architectures=[])))
        self.assertEqual(hashlib.sha256(files["SHA256SUMS.txt"]).hexdigest(),
                         "410e956293fd8b9fd6740cb44d1e01241a2b4ba9cadc719e52497aac5b724fa6")
        receipt = self.change("archiveAndDeleteProject", confirmName="隔离项目")
        with closing(sqlite3.connect(self.store.db)) as db:
            db.execute("DROP TABLE archived_architectures")
        archive = self.service.get_archive(receipt["archiveId"])
        self.assertTrue(archive["diskVerified"])
        self.assertEqual(archive["architectures"], [])
        self.assertIsNone(archive["latestArchitecture"])
        self.assertNotIn("architectureCount", archive["stats"])
        with ZipFile(BytesIO(self.service.export_archive(receipt["archiveId"])[0])) as bundle:
            self.assertEqual(bundle.namelist(), list(files))
            self.assertNotIn("architectures", json.loads(bundle.read("archive_manifest.json")))

    def test_archive_preview_cannot_silently_discard_new_revision_and_restores_triggers(self):
        second = self.project("保留项目")
        self.save(projectId=second)
        previous = self.change("previewProjectArchive")
        self.save()
        with self.assertRaises(core_store.Conflict):
            self.change("archiveAndDeleteProject", confirmName="隔离项目", previewDigest=previous["previewDigest"])
        preview = self.change("previewProjectArchive")
        self.change("archiveAndDeleteProject", confirmName="隔离项目", previewDigest=preview["previewDigest"])
        with closing(sqlite3.connect(self.store.db)) as db:
            self.assertEqual(db.execute("SELECT project_id FROM project_architectures").fetchall(), [(second,)])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM project_architectures")

    def test_archive_preview_expires_on_revised_analysis_without_new_runs_or_cards(self):
        run = self.dispatch("analysis")
        self.drain()
        before = self.change("previewProjectArchive")
        self.assertEqual(before["runCount"], 1)
        self.assertNotIn(run["id"], str(before))
        step = self.desk.rows[run["ids"][0]]
        self.change("work", id=step["id"], rev=step["rev"], op="return", confirmed=True, note="重新核对")
        self.drain()
        self.assertEqual(jobs.current(step)["version"], 2)
        after = self.change("previewProjectArchive")
        self.assertFalse(after["blockers"] or after["cards"] or after["architectures"])
        self.assertEqual(after["runCount"], before["runCount"])
        self.assertNotEqual(before["previewDigest"], after["previewDigest"])
        with self.assertRaisesRegex(core_store.Conflict, "结项预览"):
            self.change("archiveAndDeleteProject", confirmName="隔离项目", previewDigest=before["previewDigest"])
        self.assertEqual(jobs.current(self.desk.rows[step["id"]])["version"], 2)

    def test_get_and_post_http_dispatch_without_network(self):
        http = SimpleNamespace(server=SimpleNamespace(core=lambda: self.service),
                               path=f"/api/core?read=architecture&project={self.pid}&rev=1",
                               reply=lambda status, body, **kw: (status, body))
        body = dict(action="saveArchitecture", projectId=self.pid, title="系统", markdown=DOC, requestId=uuid4().hex)
        status, answer = server.Http.core_api(http, body)
        self.assertEqual(status, 200)
        status, read = server.Http.core_api(http)
        self.assertEqual((status, read["ok"]), (200, True))
        self.assertEqual(read["architecture"], dict(answer["architecture"], goalOutdated=False,
                                                    currentGoalRev=1, updatedSpecs=[]))
        http.path += "&rev=2"
        self.assertEqual(server.Http.core_api(http)[0], 400)

    def test_input_boundaries_and_project_isolation(self):
        self.save(markdown="甲" * 512000, title="甲" * 160, reason="修" * 1000)
        for fields in (dict(markdown="甲" * 512001), dict(markdown=""), dict(title="甲" * 161),
                       dict(reason="修" * 1001), dict(status="verified"), dict(topology=[])):
            with self.assertRaises(ValueError):
                self.save(**fields)
        other = self.project("其他")
        self.assertIsNone(self.service.get_architecture(other)["architecture"])
        with patch.object(self.service.collab, "is_removed_member", return_value=True):
            with self.assertRaises(core_store.Conflict):
                self.save()
            with self.assertRaises(core_store.Conflict):
                self.change("distillArchitectureCards", text=TEXT)

    def test_plans_route_on_worker_or_keywords_without_changing_schema(self):
        with patch.object(self.service, "_advisory_profile", return_value=None):
            for idea, target in (("提出顶层框图", "architecture"), ("预研输出纹波", "cards"),
                                 ("整理系统架构意见", "cards")):
                self.assertEqual(self.service._plan_task(dict(idea=idea, projectId=self.pid))["plan"]["deliveryTarget"],
                                 target)
            self.service.pmic_only = False
            self.assertNotIn("deliveryTarget", self.change_no_request_plan("顶层框图"))
        self.service.pmic_only = True
        proposal = dict(task="接口", flow="design", workers=["architect"], researcher="research",
                        accept="", tags=[], includeCodes=[], rationale="")
        self.assertEqual(set(core_service.PLAN_SCHEMA["required"]), set(proposal))
        with patch.object(self.service, "_advisory_json", return_value=(proposal, "synthetic")):
            self.assertEqual(self.change_no_request_plan("设计")["deliveryTarget"], "architecture")

    def test_planner_needs_explicit_personal_opt_in_and_preserves_delivery_target(self):
        personal = self.change("capture", state="active", library="personal", body="仅本人查看的分析方法")
        proposal = dict(task="检查晶体管", flow="technical", workers=[], researcher="research",
                        accept="", tags=[], includeCodes=[], rationale="")
        fields = dict(action="planTask", projectId=self.pid, idea=f"核对晶体管 {personal['code']} 的工作点")
        with patch.object(self.service, "_advisory_profile", return_value=True), \
             patch.object(self.service, "_advisory_json", return_value=(proposal, "synthetic")) as model:
            self.service.operate(fields)
            self.assertNotIn("仅本人查看的分析方法", model.call_args.args[1])
            self.service.operate(dict(fields, include=[personal["id"]]))
            self.assertIn("仅本人查看的分析方法", model.call_args.args[1])
        with patch.object(self.service, "_advisory_profile", return_value=None):
            for target in ("cards", "architecture", "analysis"):
                plan = self.service.operate(dict(fields, current=dict(deliveryTarget=target)))["plan"]
                self.assertEqual(plan["deliveryTarget"], target)
            for intent in ("专项分析", "仅核算", "不自动建卡", "不建卡"):
                self.assertEqual(self.change_no_request_plan(intent + "输出电流")["deliveryTarget"], "analysis")

    def change_no_request_plan(self, idea):
        return self.service.operate(dict(action="planTask", projectId=self.pid, idea=idea))["plan"]

    def test_preview_caps_only_implicit_knowledge_effort(self):
        routing = self.service.router.public_config()
        routing["global"]["effort"] = "xhigh"
        self.service.router.save(routing)
        spec = dict(projectId=self.pid, task="纹波分析", flow="technical")
        for target, effort in (("cards", "high"), ("architecture", "xhigh")):
            steps = self.service.preview(dict(spec, deliveryTarget=target))["steps"]
            self.assertEqual(steps[-1]["resolvedModel"]["effort"], effort)
            self.assertEqual(steps[0]["resolvedModel"]["effort"], "xhigh")
        routing["workers"]["knowledge"] = dict(effort="xhigh")
        self.service.router.save(routing)
        self.assertEqual(self.service.preview(dict(spec, deliveryTarget="cards"))["steps"][-1]["resolvedModel"]
                         ["effort"], "xhigh")
        for target in ("", [], None, "unknown", "architecture", "analysis"):
            with self.assertRaisesRegex(ValueError, "产出归宿"):
                self.service.preview(dict(spec, flow="distill", deliveryTarget=target))

    def test_cockpit_distills_submodule_milestone_and_next_bullet_from_review(self):
        mission = "依据项目架构 V2，开展「2. 典型应用原理图与核心模块拓扑说明」子模块设计。\n职责与信号边界：检查驱动。"
        self.check_report = (fence("topology", TOPOLOGY) + "\n~~~json\n隐藏内容\n~~~\n"
                             "## 独立复核\n交付摘要：\n|---|:---:|\n- **限流响应**取决于 `PWM` 关断延迟。\n"
                             "## 建议下一步\n1. **复核** `SW` 尖峰。\n2. 扫描高温。")
        self.dispatch("analysis", task=mission)
        self.drain()
        run, = self.state()["runs"]
        self.assertEqual(run["milestoneTitle"], "典型应用原理图与核心模块拓扑说明 · 子模块设计")
        self.assertTrue(run["conclusionBrief"].startswith("限流响应取决于 PWM 关断延迟。"), run["conclusionBrief"])
        self.assertNotRegex(run["conclusionBrief"], r"aw-topology|隐藏内容|交付摘要|[#*`|]")
        self.assertEqual(run["nextStep"], "复核 SW 尖峰。")
        self.assertEqual(run["producedCardCount"], 0)
        with patch.object(self.service, "pmic_only", False):
            legacy, = self.state()["runs"]
            fields = {"milestoneTitle", "conclusionBrief", "nextStep", "producedCardCount"}
            self.assertEqual(legacy, {k: v for k, v in run.items() if k not in fields})

    def test_cockpit_distills_templates_and_limits_long_snippets(self):
        self.check_report = "电感电流" * 50 + "\n后续验证建议：\n- " + "复核时序" * 40
        job = self.dispatch("analysis")
        self.drain()
        first = self.desk.rows[job["ids"][0]]
        for task, expected in (
                ("开展「第十二部分 反馈采样」子模块设计", "反馈采样 · 子模块设计"),
                ("开展「1.2.3、驱动」子模块设计", "驱动 · 子模块设计"),
                ("局部刷新项目架构 V12，保留已核准的设计", "项目架构 V12 · 局部刷新"),
                ("根据图纸「栅极驱动」的批注修订项目架构", "按图纸「栅极驱动」修订项目架构"),
                ("根据材料 软启动 V7 的结果继续优化", "软启动 V7 · 持续优化"),
                ("【问题与核心意图】\n  验证   环路裕量\n【关联项目目标】\n检查频率", "验证 环路裕量"),
                ("【设计任务 · 待核对】\n样片.pdf · SHA-256 0123456789ab\n分析纹波。检查启动。", "分析纹波"),
                ("一、任务意图与范围\n核对输出纹波\n材料摘要\n原文摘录", "核对输出纹波")):
            with self.subTest(task=task), patch.dict(first, mission=task):
                self.assertEqual(self.state()["runs"][0]["milestoneTitle"], expected)
        with patch.dict(first, mission="验证温度变化对启动时间的影响" * 10):
            run, = self.state()["runs"]
            for field, cap in (("milestoneTitle", 56), ("conclusionBrief", 140), ("nextStep", 120)):
                self.assertTrue(0 < len(run[field]) <= cap, run[field])

    def test_cockpit_prefers_prose_and_ignores_suggestions_in_fences(self):
        table = "| 项 | 结果 |\n|:---|---:|\n| VOUT | **1.2 V** |\n"
        self.check_report = (table + "一、核心结论\n- 典型值为 1.2 V。全温待验证。仅供参考。\n"
                             "~~~text\n建议下一步\n- 忽略此建议\n~~~\n## 三、下一步建议\n1、核对偏差。再测负载。")
        job = self.dispatch("analysis")
        self.drain()
        run, = self.state()["runs"]
        self.assertEqual(run["conclusionBrief"], "典型值为 1.2 V。 全温待验证。")
        self.assertEqual(run["nextStep"], "核对偏差。")
        result = core_service.current_result(self.desk.rows[job["ids"][-1]])
        with patch.dict(result, text=table):
            run, = self.state()["runs"]
            self.assertEqual((run["conclusionBrief"], run["nextStep"]), ("VOUT · 1.2 V", ""))

    def test_cockpit_counts_current_project_cards_across_steps_and_prefers_structured_next_step(self):
        self.delivery = "## 交付\n轻载可能出现纹波。\n建议下一步\n- 文本建议。\n" + fence("cards", CARDS)
        job = self.dispatch("cards")
        self.drain()
        before = self.state()
        run, = before["runs"]
        self.assertTrue(run["conclusionBrief"].startswith("轻载可能出现纹波。"))
        self.assertEqual((run["nextStep"], run["producedCardCount"]), ("核对依据。", 2))
        # A historic receipt can refer to an earlier step in the same run.
        first = job["ids"][0]
        result = core_service.current_result(self.desk.rows[first])
        self.store.candidate(dict(projectId=self.pid, body=TEXT, requestId=uuid4().hex,
                                  sourceKey=f"job|{first}|1|{core_service.digest(result['text'])}|c0"))
        self.change("capture", body="与本轮无关的草稿", state="draft")
        more = self.service.state(self.pid, before["cursor"])
        self.assertEqual(more["runs"][0]["producedCardCount"], 3)
        self.change("retire", id=before["cards"][0]["id"], rev=1, reason="不再采用")
        after = self.service.state(self.pid, more["cursor"])
        self.assertEqual(after["runs"][0]["producedCardCount"], 2)
        # A pre-projected view has sourceJob instead of a private sourceKey.
        view = self.service.view(self.pid)
        for card in view["cards"]:
            if card.get("sourceKey", "").startswith("job|"):
                card["sourceJob"] = card.pop("sourceKey").split("|")[1]
            else:
                card.update(library="personal", sourceJob=first)
        self.assertEqual(self.service._runs(view)[0]["producedCardCount"], 2)

    def test_cockpit_suppresses_private_snippets_and_still_works_with_an_unreadable_vault(self):
        job = self.dispatch("analysis")
        self.drain()
        first, last = (self.desk.rows[key] for key in job["ids"])
        result = core_service.current_result(last)
        path = "/home/engineer/private/net.scs"
        pairing = "AW12@192.0.2.1:1000/R-" + "a" * 32 + "/" + "b" * 32
        model_key = "synthetic-opaque__value"
        collab_key = bytes(range(32))
        # Recreate older sealed material and task history without passing through today's write guards.
        raw = deepcopy(TOPOLOGY)
        raw["blocks"][0].update(summary=path, signals=["PWM", model_key])
        raw["flows"][0]["label"] = pairing
        self.store.save_architecture(self.pid, "历史架构", DOC, raw, request_id=uuid4().hex,
                                     open_risks=[path, model_key, pairing, "验证轻载", "第五条"])
        with patch.object(self.service.router, "_vault_key", side_effect=ValueError("bad vault")), \
                patch.object(self.service.collab.keys, "_keys", return_value={"example": collab_key}), \
                patch.dict("os.environ", GEMINI_API_KEY=model_key):
            state = self.state()
            self.assertTrue(state["runs"][0]["conclusionBrief"].startswith("完成独立复核。"))
            latest, = state["architectures"]
            self.assertEqual(latest["openRisks"], ["验证轻载"])
            self.assertNotRegex(str(latest), r"AW12@|/home/|synthetic-opaque")
            for secret in (path, pairing, model_key, collab_key.hex(), f"参见`{path}`", f"参见**{path}**"):
                with self.subTest(secret=secret), patch.dict(first, mission="核对 " + secret), \
                        patch.dict(result, text="结果 " + secret + "\n建议下一步\n- " + secret):
                    run, = self.state()["runs"]
                    self.assertEqual(run["milestoneTitle"], "专项分析与核算")
                    self.assertEqual((run["conclusionBrief"], run["nextStep"]), ("", ""))
            with patch.dict(last, structured={"nextStep": "复核波形。"}):
                self.assertEqual(self.state()["runs"][0]["nextStep"], "复核波形。")
            with patch.dict(result, structured={"next_step": model_key}):
                self.assertEqual(self.state()["runs"][0]["nextStep"], "")

    def test_analysis_technical_and_design_finish_without_automatic_delivery(self):
        for count in range(2, 6):
            with self.subTest(count=count):
                options = dict(flow="technical" if count == 2 else "design",
                               workers=["architect", "design", "layout"][:count - 2])
                pack = self.service.preview(dict(projectId=self.pid, task="核对控制环路",
                                                 deliveryTarget="analysis", **options))
                self.assertEqual((pack["count"], pack["maximum"]), (count, count * 2))
                self.assertEqual(pack["maxCalls"], count * 2 * core_agent.MAX_AGENT_STEPS)
                self.assertEqual([s["worker"] for s in pack["steps"]],
                                 ["research", *options["workers"], "tech_challenge"])
                self.assertEqual([s["phase"] for s in pack["steps"]], ["work"] * (count - 1) + ["check"])
                run = self.dispatch("analysis", **options)
                self.drain()
                self.assertTrue(all(self.desk.rows[key]["state"] == "done" for key in run["ids"]))
                self.service.on_delivery(run["ids"][-1])
        self.close()
        self.start()
        self.service.recover()
        state = self.state()
        self.assertEqual([r["deliveryTarget"] for r in state["runs"]], ["analysis"] * 4)
        self.assertFalse(state["cards"] or state["architectures"] or state["failures"])
        doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual((doc["jobId"], doc["jobVersion"]), (run["ids"][-1], 1))
        self.assertEqual(doc["markdown"].count(TEXT), 4)
        self.assertIn("完成独立复核。", doc["markdown"])
        self.assertNotIn("知识岗", doc["markdown"])
        self.assertFalse(self.state()["cards"])

    def test_analysis_last_review_keeps_risks_for_explicit_publication(self):
        pack = self.service.preview(dict(projectId=self.pid, task="核对控制环路", flow="technical",
                                         deliveryTarget="analysis"))
        run = self.dispatch("analysis")
        self.fix_id = run["ids"][0]
        self.drain()
        self.assertEqual([phase for phase, _ in self.calls], ["work", "check", "work", "check"])
        self.assertEqual(len(self.calls), pack["maximum"])
        state = self.state()
        self.assertFalse(state["cards"] or state["architectures"] or state["runs"][0]["summaryPaused"])
        self.assertEqual(state["runs"][0]["state"], "review")
        doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual((doc["status"], doc["jobVersion"]), ("needs_verify", 2))
        for item in (TEXT, "完成独立复核。", "峰值电流超过边界"):
            self.assertIn(item, doc["markdown"])
        self.assertIn("峰值电流超过边界", str(doc["openRisks"]))
        self.assertTrue(self.change("publishRunArchitecture", runId=run["id"])["replayed"])
        self.assertEqual(len(self.state()["architectures"]), 1)
        self.assertFalse(self.state()["cards"])

    def test_architecture_auto_delivery_never_creates_card_and_publish_replays(self):
        pin = self.change("capture", body=TEXT, title="条件", state="active")
        run = self.dispatch("architecture", include=[pin["id"]])
        self.drain()
        arch = self.doc()
        self.assertEqual((arch["runId"], arch["jobId"], arch["jobVersion"]), (run["id"], run["ids"][-1], 1))
        self.assertEqual(arch["refs"], [dict(id=pin["id"], rev=1)])
        self.assertEqual((arch["markdown"], arch["status"], arch["openRisks"]), (self.delivery, "verified", []))
        answer = self.change("publishRunArchitecture", runId=run["id"])
        self.assertTrue(answer["replayed"])
        with self.assertRaisesRegex(ValueError, "架构"):
            self.change("collect", job=run["ids"][-1], version=1, confirmed=True)
        self.assertEqual(len(self.state()["cards"]), 1)
        self.assertEqual(len(self.state()["architectures"]), 1)
        self.assertEqual(self.state()["runs"][0]["deliveryTarget"], "architecture")
        with self.assertRaises(ValueError):
            self.change("publishRunArchitecture", runId=run["id"], projectId=self.project("另一个"))

    def test_publication_receipt_precedes_queued_followup_and_still_checks_access(self):
        run = self.dispatch("architecture")
        self.drain()
        args = dict(runId=run["id"], requestId=uuid4().hex)
        original = self.change("publishRunArchitecture", **args)
        final = self.desk.rows[run["ids"][-1]]
        self.change("work", id=final["id"], rev=final["rev"], op="ask", confirmed=True, note="追问工作条件")
        self.assertEqual((final["state"], final["mode"]), ("queued", "ask"))
        self.assertEqual(self.change("publishRunArchitecture", **args), original)
        with self.assertRaisesRegex(ValueError, "修订"):
            self.change("publishRunArchitecture", runId=run["id"])
        with patch.object(self.service.collab, "is_removed_member", return_value=True):
            with self.assertRaises(core_store.Conflict):
                self.change("publishRunArchitecture", **args)
        other = self.dispatch("analysis")
        with self.assertRaisesRegex(core_store.Conflict, "请求编号"):
            self.change("publishRunArchitecture", runId=other["id"], requestId=args["requestId"])
        self.assertEqual(len(self.state()["architectures"]), 1)

    def test_cockpit_counts_zero_modules_when_all_blocks_are_external(self):
        raw = graph("外接网络", [("L1", "L1", "power"), ("cout", "COUT", "power")],
                    [("L1", "cout", "VOUT", "power")])
        self.store.save_architecture(self.pid, "应用电路", DOC, raw, request_id=uuid4().hex)
        latest, = self.state()["architectures"]
        self.assertEqual((latest["blocks"], latest["flows"], latest["blockCount"]), ([], [], 0))
        self.assertEqual(self.store.list_architectures(self.pid)[0]["blockCount"], 2)

    def test_publish_preserves_v1_when_goal_change_interrupts_rework(self):
        self.desk.core_delivery = None
        summary = self.dispatch("architecture")
        upstream = self.dispatch("architecture", task="核对输入电压")
        analysis = self.dispatch("analysis", task="核对输出电压")
        self.drain()
        for run, step in ((summary, -1), (upstream, 0), (analysis, -1)):
            task = self.desk.rows[run["ids"][step]]
            self.change("work", id=task["id"], rev=task["rev"], op="return", confirmed=True, note="重新核对电压")
        self.change("goal", rev=1, goal="升压，VIN 8V，VOUT 12V。")
        self.drain()
        for run, state in ((summary, "failed"), (upstream, "blocked"), (analysis, "failed")):
            with self.subTest(run=run["id"]):
                final = self.desk.rows[run["ids"][-1]]
                self.assertEqual(final["state"], state)
                self.assertTrue(final.get("staleSource"))
                doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
                self.assertEqual((doc["jobId"], doc["jobVersion"], doc["goalRev"], doc["status"]),
                                 (final["id"], 1, 1, "needs_verify"))
                self.assertIn(self.check_report if run is analysis else self.delivery, doc["markdown"])
                self.assertIn("本轮修订途中因依据更新而中止，仅收录中止前最近一版已完成交付，请按最新依据复查。",
                              doc["openRisks"])

    def test_interrupted_rework_rescue_preserves_prior_auto_publication_and_receipt(self):
        run = self.dispatch("architecture")
        self.drain()
        args = dict(runId=run["id"], requestId=uuid4().hex)
        original = self.change("publishRunArchitecture", **args)
        self.assertEqual(original["architecture"]["status"], "verified")
        final = self.desk.rows[run["ids"][-1]]
        self.change("work", id=final["id"], rev=final["rev"], op="return", confirmed=True, note="核对输入范围")
        self.change("goal", rev=1, goal="升压，VIN 8V，VOUT 12V。")
        self.drain()
        rescued = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual((rescued["rev"], rescued["jobVersion"], rescued["status"]), (2, 1, "needs_verify"))
        self.assertIn("本轮修订途中因依据更新而中止，仅收录中止前最近一版已完成交付，请按最新依据复查。",
                      rescued["openRisks"])
        self.assertTrue(self.change("publishRunArchitecture", runId=run["id"])["replayed"])
        self.assertEqual(self.change("publishRunArchitecture", **args), original)
        self.assertEqual([a["status"] for a in self.store.list_architectures(self.pid)], ["needs_verify", "verified"])

    def test_publish_rejects_unfinished_revisions_and_failures_without_stale_source(self):
        self.desk.core_delivery = None
        run = self.dispatch("architecture")
        self.drain()
        final = self.desk.rows[run["ids"][-1]]
        upstream = self.desk.rows[run["ids"][0]]
        for state in ("queued", "running", "asking", "waiting", "failed", "blocked", "stopped"):
            stale = upstream["id"] if state in ("queued", "running", "asking", "waiting") else ""
            with self.subTest(state=state), patch.dict(final, state=state), patch.dict(upstream, staleSource=stale):
                with self.assertRaisesRegex(ValueError, "本轮成果正在修订，请等待本次交付。"):
                    self.change("publishRunArchitecture", runId=run["id"])
        self.assertIsNone(self.doc())
        with patch.dict(final, state="stopped"), patch.dict(upstream, staleSource=upstream["id"]):
            doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
            self.assertEqual((doc["status"], doc["jobVersion"], doc["markdown"]), ("needs_verify", 1, self.delivery))

    def test_rescue_after_followup_invalidated_uses_original_goal_even_for_pending_decision(self):
        self.desk.core_delivery = None
        self.delivery = DOC  # No embedded topology: the goal supplies the voltage bounds.
        done = self.dispatch("architecture")
        self.drain()
        self.decision = "请选择工作模式。"
        review = self.dispatch("architecture")
        self.drain()
        for run in (done, review):
            final = self.desk.rows[run["ids"][-1]]
            self.change("work", id=final["id"], rev=final["rev"], op="ask", confirmed=True, note="追问电压")
        self.change("goal", rev=1, goal="升压，VIN 8V，VOUT 12V。")
        self.drain()
        for run, expected, status in ((done, "done", "needs_verify"), (review, "review", "needs_decision")):
            with self.subTest(expected=expected):
                final = self.desk.rows[run["ids"][-1]]
                self.assertEqual((final["state"], final["mode"]), (expected, "normal"))
                self.assertFalse(any(self.desk.rows[k].get("staleSource") for k in run["ids"]))
                details = self.service.detail(self.pid, run["id"])
                self.assertTrue(details["stale"])
                self.assertEqual(details["reasons"], ["项目目标已修订"])
                rescued = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
                self.assertEqual((rescued["status"], rescued["goalRev"], rescued["markdown"]), (status, 1, DOC))
                app = rescued["topology"]["application"]
                self.assertEqual((app["vin"], app["vout"]), ("2.4~5.5V", "1.2V / 3A"))

    def test_missing_goal_history_never_substitutes_current_voltages(self):
        run = self.dispatch("analysis")
        self.drain()
        self.change("goal", rev=1, goal="升压，VIN 8V，VOUT 12V。")
        view = self.store.view(self.pid)
        view["projectHistory"] = [g for g in view["projectHistory"] if g["rev"] == 2]
        with patch.object(self.store, "view", return_value=view):
            doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual(doc["goalRev"], 1)
        self.assertEqual(doc["topology"]["application"]["vin"], "待核")
        self.assertEqual(doc["topology"]["application"]["vout"], "待核")

    def test_manual_distillation_without_independent_check_never_verifies(self):
        note = self.change("capture", body=TEXT, state="draft")
        for decision, status in (("", "needs_verify"), ("请决定目标。", "needs_decision")):
            with self.subTest(status=status):
                self.decision = decision
                run = self.dispatch("cards", flow="distill", notes=[note["id"]])
                self.drain()
                self.assertEqual([self.desk.rows[k]["phase"] for k in run["ids"]], ["manual"])
                doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
                self.assertEqual(doc["status"], status)
                self.assertIn("本稿由单岗整理，尚未经过独立复核。", doc["openRisks"])

    def test_publish_stale_runs_preserves_goal_and_spec_revisions_through_export(self):
        spec = self.change("capture", kind="target", title="输入电压", body="VIN 5V", state="active")
        pin = dict(id=spec["id"], rev=1)
        self.desk.core_delivery = None  # Leave both completed results available for explicit publication.
        review = self.dispatch("architecture", include=[spec["id"]])
        self.fix_id = review["ids"][0]
        self.drain()
        summary = self.desk.rows[review["ids"][-1]]
        self.assertEqual((summary["phase"], summary["state"]), ("summary", "review"))
        self.assertTrue(summary["open_findings"])

        self.fix_id = ""
        completed = self.dispatch("architecture", include=[spec["id"]])
        self.drain()
        self.assertEqual(self.desk.rows[completed["ids"][-1]]["state"], "done")
        self.desk.rows[completed["ids"][0]]["staleSource"] = summary["id"]
        self.change("goal", rev=1, goal="核实新版输入电压范围")
        self.change("revise", **pin, body="VIN 4V", reason="规格变更")
        self.assertTrue(all(r["stale"] for r in self.state()["runs"]))
        self.assertIsNone(self.doc())

        for run in (review, completed):
            with self.subTest(run=run["id"]):
                doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
                self.assertEqual((doc["status"], doc["goalRev"], doc["refs"]), ("needs_verify", 1, [pin]))
                reasons = "项目目标已修订"
                if run is completed:
                    reasons += "；本轮已停止沿用旧依据"
                else:
                    self.assertIn("峰值电流超过边界", str(doc["openRisks"][1:]))
                self.assertEqual(doc["openRisks"][0],
                                 f"本架构稿基于目标 R1 生成，当前依据已更新（{reasons}），请核对并按需局部刷新。")
                data = self.service.get_architecture(self.pid)
                arch = data["architecture"]
                self.assertTrue(arch["goalOutdated"])
                self.assertEqual((arch["goalRev"], arch["currentGoalRev"]), (1, 2))
                update, = arch["updatedSpecs"]
                self.assertEqual((update["id"], update["pinnedRev"], update["currentRev"]), (spec["id"], 1, 2))
                self.assertEqual(data["versions"][0]["staleRefCount"], 2)
                self.assertTrue(self.change("publishRunArchitecture", runId=run["id"])["replayed"])
                view = self.service.view(self.pid)
                blob, _ = self.service.export(self.pid, view["version"])
                with ZipFile(BytesIO(blob)) as bundle:
                    self.assertEqual(json.loads(bundle.read("architectures.json"))[0], doc)

    def test_publish_stale_source_alone_downgrades_verified_but_superseded_still_blocks(self):
        self.desk.core_delivery = None
        run = self.dispatch("architecture")
        self.drain()
        member = self.desk.rows[run["ids"][0]]
        member["staleSource"] = "W-999"
        with patch.dict(member, supersededBy="W-1000"):
            with self.assertRaises(core_store.Conflict):
                self.change("publishRunArchitecture", runId=run["id"])
        self.assertIsNone(self.doc())
        doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual(doc["status"], "needs_verify")
        self.assertEqual(doc["openRisks"], [
            "本架构稿基于目标 R1 生成，当前依据已更新（本轮已停止沿用旧依据），请核对并按需局部刷新。"
        ])

    def test_publish_retired_spec_keeps_original_pin_and_pending_decision(self):
        spec = self.change("capture", kind="target", body="VIN 5V", state="active")
        self.decision = "请选择工作模式。"
        self.desk.core_delivery = None
        run = self.dispatch("architecture", include=[spec["id"]])
        self.drain()
        self.change("retire", id=spec["id"], rev=1, reason="已撤回")
        doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual(doc["status"], "needs_decision")
        self.assertEqual(doc["refs"], [dict(id=spec["id"], rev=1)])
        self.assertIn(spec["code"] + " 的依据已失效或换版", doc["openRisks"][0])
        self.assertIn(self.decision, doc["openRisks"][1:])
        update, = self.doc()["updatedSpecs"]
        self.assertEqual((update["id"], update["state"]), (spec["id"], "retired"))
        self.service.export(self.pid, self.service.view(self.pid)["version"])

    def test_changed_drawing_basis_allows_draft_architecture_but_blocks_collection(self):
        proposal = dict(subject="VREF", title="候选方案", summary="复核偏置")
        item = self.change("stage", proposal=proposal)
        basis = f"{item['id']}|{item['rev']}|{item['sha']}|{item['state']}"
        self.desk.core_delivery = None
        run = self.dispatch("", basis=basis)
        self.drain()
        self.change("stage", proposal=dict(proposal, id=item["id"], rev=item["rev"], summary="新版偏置"))
        with self.assertRaisesRegex(core_store.Conflict, "依据已变化"):
            self.change("collect", job=run["ids"][-1], version=1, confirmed=True)
        doc = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual(doc["status"], "needs_verify")
        self.assertIn(core_service.core_basis.NOTICE, doc["openRisks"][0])

    def test_unresolved_review_auto_continues_and_recovers_after_restart(self):
        run = self.dispatch("architecture")
        self.fix_id = run["ids"][0]
        self.desk.core_delivery = None  # Simulate a crash after worker commit but before delivery.
        self.drain()
        self.assertEqual([p for p, _ in self.calls].count("check"), 2)
        self.assertEqual(self.calls[-1][0], "summary")
        self.assertFalse(self.state()["runs"][0]["summaryPaused"])
        self.assertIsNone(self.doc())
        self.close()
        self.start()
        self.service.recover()
        self.service.recover()
        arch = self.doc()
        self.assertEqual(arch["status"], "needs_verify")
        self.assertIn("峰值电流超过边界", str(arch["openRisks"]))
        self.assertEqual(len(self.state()["architectures"]), 1)
        self.assertFalse(self.state()["cards"])

    def test_decision_is_recorded_in_architecture_but_holds_cards(self):
        self.decision = "请选择固定频率或跳脉冲。"
        self.dispatch("architecture")
        self.drain()
        self.assertEqual(self.doc()["status"], "needs_decision")
        self.assertIn(self.decision, self.doc()["openRisks"])
        self.delivery = fence("cards", CARDS)
        run = self.dispatch("cards")
        self.drain()
        self.assertFalse(self.state()["cards"])
        task = self.desk.rows[run["ids"][-1]]
        self.change("work", op="approve", id=task["id"], rev=task["rev"], confirmed=True)
        self.assertFalse(self.state()["cards"])
        self.assertIn("决定", self.state()["failures"][task["id"]])

    def test_non_architecture_pause_interim_publish_then_final(self):
        run = self.dispatch("")
        self.fix_id = run["ids"][0]
        self.drain()
        paused, = self.state()["runs"]
        self.assertTrue(paused["summaryPaused"])
        self.assertTrue(paused["conclusionBrief"].startswith("完成独立复核。"))
        self.assertEqual(paused["pausedCheckId"], run["ids"][-2])
        self.assertEqual(paused["pausedCheckRev"], self.desk.rows[paused["pausedCheckId"]]["rev"])
        request = uuid4().hex
        draft = self.change("publishRunArchitecture", runId=run["id"], requestId=request)["architecture"]
        self.assertEqual(draft["status"], "needs_verify")
        self.assertIn("峰值电流超过边界", draft["markdown"])
        self.assertIn("完成独立复核。", draft["markdown"])
        self.assertIn(TEXT, draft["markdown"])
        self.assertTrue(self.change("publishRunArchitecture", runId=run["id"])["replayed"])
        self.assertTrue(self.state()["runs"][0]["summaryPaused"])
        self.assertFalse(self.state()["cards"])
        self.change("work", op="continueSummary", id=paused["pausedCheckId"], rev=paused["pausedCheckRev"],
                    confirmed=True)
        self.drain()
        self.assertEqual(self.change("publishRunArchitecture", runId=run["id"], requestId=request)["architecture"],
                         draft)
        final = self.change("publishRunArchitecture", runId=run["id"])["architecture"]
        self.assertEqual((final["rev"], final["jobVersion"]), (2, 1))
        self.assertIn("峰值电流超过边界", str(final["openRisks"]))

    def test_atomic_cards_strip_markers_keep_provenance_and_export_links(self):
        self.delivery = "两条经验\n" + fence("cards", CARDS)
        run = self.dispatch("cards")
        self.drain()
        self.service.on_delivery(run["ids"][-1])
        self.service.recover()
        self.assertEqual(self.change("collect", job=run["ids"][-1], version=1, confirmed=True)["count"], 2)
        data = self.service.view(self.pid)
        self.assertIsNone(self.doc())
        self.assertEqual({c["kind"] for c in data["cards"]}, {"rule", "note"})
        self.assertEqual(len(data["cards"]), 2)
        for c in data["cards"]:
            self.assertEqual((c["state"], c["origin"], c["stale"]), ("draft", "worker", False))
            self.assertFalse(set(c["tags"]) & core_service._BASELINE_MARKERS)
            self.assertRegex(c["sourceKey"], rf"^job\|{run['ids'][-1]}\|1\|[0-9a-f]{{64}}\|c[01]$")
        blob, _ = self.service.export(self.pid, data["version"])
        with ZipFile(BytesIO(blob)) as archive:
            self.assertEqual(json.loads(archive.read("index.json"))["runs"][0]["deliveryTarget"], "cards")
            self.assertNotIn("architectures.json", archive.namelist())
            history = json.loads(archive.read("knowledge.json"))["history"]
            for series in history.values():
                self.assertEqual(series[-1]["sourceLink"]["stepId"], run["ids"][-1])
                self.assertNotIn("sourceKey", series[-1])

    def test_batch_drafts_keep_worker_origin_from_batch_or_card(self):
        self.change("batchCaptureDrafts", origin="worker", cards=[dict(body="批量", origin="human")])
        self.change("batchCaptureDrafts", cards=[dict(body="单卡", origin="worker"), dict(body="手填")])
        cards = self.service.view(self.pid)["cards"]
        self.assertEqual({c["body"]: c["origin"] for c in cards},
                         {"批量": "worker", "单卡": "worker", "手填": "human"})
        self.assertTrue(all(c["state"] == "draft" and not c["refs"] for c in cards))
        for fields in (dict(origin="other", cards=[dict(body=TEXT)]), dict(cards=[dict(origin="other", body=TEXT)])):
            with self.assertRaises(ValueError):
                self.change("batchCaptureDrafts", **fields)

    def test_closure_recovers_uncaptured_architecture_and_cards_before_deletion(self):
        self.desk.core_delivery = None
        self.dispatch("architecture")
        self.drain()
        self.delivery = fence("cards", CARDS)
        self.dispatch("cards")
        self.drain()
        self.assertIsNone(self.doc())
        self.assertFalse(self.store.view(self.pid)["cards"])
        preview = self.change("previewProjectArchive")
        self.assertEqual((len(preview["architectures"]), len(preview["cards"])), (1, 2))
        receipt = self.change("archiveAndDeleteProject", confirmName="隔离项目", previewDigest=preview["previewDigest"])
        archived = self.service.get_archive(receipt["archiveId"])
        self.assertEqual((len(archived["architectures"]), len(archived["cards"])), (1, 2))

    def test_direct_closure_recovers_only_requested_project(self):
        self.desk.core_delivery = None
        self.dispatch("architecture")
        other = self.project("保留项目")
        self.dispatch("architecture", projectId=other)
        self.drain()
        receipt = self.change("archiveAndDeleteProject", confirmName="隔离项目")
        self.assertEqual(self.service.get_archive(receipt["archiveId"])["latestArchitecture"]["markdown"],
                         self.delivery)
        self.assertFalse(self.store.list_architectures(other))

    def _asking_task(self):
        question = dict(action="ask_engineer", question="工况选择？", why="验证范围不同",
                        options=[dict(id="A", label="冷态", tradeoff="冷启动"),
                                 dict(id="B", label="热态", tradeoff="热重启")], multi_select=False)
        reply = dict(text=json.dumps(question), engine="synthetic", proof="isolated")
        with patch.object(self.desk, "execute", return_value=reply):
            run = self.dispatch("analysis")
            self.drain()
        task = self.desk.rows[run["ids"][0]]
        self.assertEqual(task["state"], "asking")
        return task

    def test_exited_copy_can_stop_pending_question_but_cannot_resume(self):
        task = self._asking_task()
        with patch.object(self.service.collab, "is_removed_member", return_value=True):
            self.change("work", id=task["id"], rev=task["rev"], op="stop", confirmed=True)
            self.assertEqual(task["state"], "stopped")
            with self.assertRaises(core_store.Conflict):
                self.change("work", id=task["id"], rev=task["rev"], op="retry", confirmed=True)
            self.assertFalse(self.change("previewProjectArchive")["blockers"])

    def test_seat_release_stops_pending_question_and_allows_local_closure(self):
        task = self._asking_task()
        collab = self.service.collab
        member, host = ("M-" + uuid4().hex for _ in range(2))
        roster = {host: core_collab._member(host, "主机", ["layout"], self.pid, host=True),
                  member: core_collab._member(member, "本机", ["circuit"], self.pid)}
        # Build a local replica without a listener, client, or replication thread.
        with self.store._open(write=True) as db:
            core_collab._schema(db)
            core_collab._insert_room(db, self.pid, "R-" + uuid4().hex, member, host, "", 0, roster)
            runtime = core_collab._Runtime(core_collab._room(db, self.pid))
        with self.desk.lock:
            collab.rooms[self.pid] = runtime
            collab._released(runtime)
        self.assertTrue(collab.is_removed_member(self.pid))
        self.assertEqual(task["state"], "stopped")
        self.assertNotIn("pendingChoice", task)
        self.assertFalse(self.desk.active_project_jobs(self.pid))
        self.assertFalse(self.change("previewProjectArchive")["blockers"])

    def test_recover_missing_card_after_partial_callback(self):
        self.delivery = fence("cards", CARDS)
        run = self.dispatch("cards")
        candidate = self.store.candidate

        def interrupted(payload):
            if payload["sourceKey"].endswith("c1"):
                raise OSError("interrupted")
            return candidate(payload)

        with patch.object(self.store, "candidate", side_effect=interrupted):
            self.drain()
        self.assertEqual(len(self.state()["cards"]), 1)
        self.assertIn(run["ids"][-1], self.state()["failures"])
        self.service.recover()
        self.assertEqual(len(self.state()["cards"]), 2)
        self.assertFalse(self.state()["failures"])

    def test_manual_cards_fallback_avoids_raw_json_and_single_project_tables(self):
        note = self.change("capture", body=TEXT, state="draft")
        self.delivery = ("## 模式切换\n" + TEXT + "\n| TPS54321 | 5V |\n```aw-cards\n[bad]\n```")
        self.dispatch("cards", flow="distill", notes=[note["id"]])
        self.drain()
        card, = [c for c in self.service.view(self.pid)["cards"] if c["origin"] == "worker"]
        self.assertEqual(card["body"], TEXT)
        self.assertIn("aw-cards", self.calls[-1][1])

    def test_fast_ai_selection_with_unchanged_receipt_and_no_raw_project_input(self):
        self.save()
        request = uuid4().hex
        with patch.object(self.service, "_advisory_json", return_value=({"cards": CARDS}, "测试模型")) as call:
            args = dict(text=TEXT, sourceLabel="原理说明", rev=1, requestId=request)
            answer = self.change("distillArchitectureCards", **args)
            self.assertEqual(answer, self.change("distillArchitectureCards", **args))
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.kwargs["timeout"], 38)
            self.assertNotIn(GOAL, call.call_args.args[1])
            self.assertIn(TEXT, call.call_args.args[1])
            self.assertEqual((answer["count"], answer["engine"], answer["source"]), (2, "测试模型", "ai"))
            self.assertEqual({c["kind"] for c in answer["cards"]}, {"rule", "note"})
            with self.assertRaises(core_store.Conflict):
                self.change("distillArchitectureCards", **dict(args, text=TEXT + "新内容"))
        for card in self.service.view(self.pid)["cards"]:
            self.assertEqual((card["state"], card["origin"], card["stale"]), ("draft", "worker", False))
            self.assertIn("项目架构 R1", card["source"])
            self.assertFalse(set(card["tags"]) & core_service._BASELINE_MARKERS)

    def test_concurrent_distillations_share_one_model_call_and_each_replays(self):
        started, joined, release = threading.Event(), threading.Event(), threading.Event()
        check_receipt = self.store.distillation_receipt
        ids = [uuid4().hex, uuid4().hex]
        reads = []

        def lookup(request, fingerprint, **kwargs):
            prior = check_receipt(request, fingerprint, **kwargs)
            reads.append(request)
            if len(reads) == 3:
                joined.set()
            return prior

        def advise(*args, **kwargs):
            started.set()
            if not release.wait(6):
                raise TimeoutError
            return {"cards": CARDS}, "测试模型"

        def distill(request):
            return self.change("distillArchitectureCards", text=TEXT, requestId=request)

        with patch.object(self.service, "_advisory_json", side_effect=advise) as model, \
                patch.object(self.store, "distillation_receipt", side_effect=lookup), \
                ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(distill, ids[0])
            try:
                self.assertTrue(started.wait(4))
                others = [pool.submit(distill, request) for request in ids]
                self.assertTrue(joined.wait(4))
            finally:
                release.set()
            answer = first.result(timeout=5)
            self.assertEqual(answer["source"], "ai")
            for future in others:
                self.assertEqual(future.result(timeout=5), answer)
            for request in ids:
                self.assertEqual(distill(request), answer)
            model.assert_called_once()
        self.assertEqual(len(self.state()["cards"]), len(CARDS))
        self.assertFalse(self.service._inflight_distill)

    def test_offline_selection_and_model_failure_fallback(self):
        with patch.object(self.service, "_advisory_json", side_effect=TimeoutError("private")):
            reply = self.change("distillArchitectureCards", text="TPS54321 " + TEXT + "\n\n" + TEXT)
        self.assertEqual(reply["source"], "template")
        self.assertTrue(1 <= reply["count"] <= 6)
        self.assertNotIn("private", str(reply))
        self.assertNotIn("TPS54321", str(self.state()["cards"]))
        for fields in (dict(text="短" * 19), dict(text="甲" * 16001), dict(text=TEXT, sourceLabel="乙" * 161),
                       dict(text=TEXT, jobId="W-999"), dict(text=TEXT, rev=4), dict(text=TEXT + "/home/user/file.txt")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.change("distillArchitectureCards", **fields)

    def test_key_guards_before_ai_and_access_rechecked_after_ai(self):
        with patch.object(self.service, "_advisory_json") as model:
            with patch.object(self.service.collab, "contains_key", return_value=True):
                with self.assertRaises(ValueError):
                    self.change("distillArchitectureCards", text=TEXT)
            with patch.object(self.service.router, "protect", side_effect=ValueError("blocked")):
                with self.assertRaises(ValueError):
                    self.change("distillArchitectureCards", text=TEXT)
            model.assert_not_called()
        with patch.object(self.service, "_advisory_json", return_value=({"cards": CARDS}, "测试模型")), \
                patch.object(self.service.collab, "is_removed_member", side_effect=[False, True]):
            with self.assertRaises(core_store.Conflict):
                self.change("distillArchitectureCards", text=TEXT)
        self.assertFalse(self.state()["cards"])

    def test_distill_skips_unsafe_reply_and_limits_selection_to_six(self):
        unsafe = dict(CARDS[0], body="password=synthetic-private")
        with patch.object(self.service, "_advisory_json", return_value=({"cards": [unsafe]}, "测试模型")):
            result = self.change("distillArchitectureCards", text="\n\n".join(f"{i} {TEXT}" for i in range(9)))
        self.assertEqual((result["source"], result["count"]), ("template", 6))
        self.assertNotIn("synthetic-private", str(self.state()["cards"]))

    def test_table_only_selection_proposes_a_method_not_part_specific_ratings(self):
        table = "型号 | 输出电压 | 电流\n--- | --- | ---\nTPS54321 | 3.3V | 3A"
        with patch.object(self.service, "_advisory_profile", return_value=None):
            result = self.change("distillArchitectureCards", text=table)
        self.assertEqual((result["count"], result["source"]), (1, "template"))
        card, = self.service.view(self.pid)["cards"]
        self.assertEqual(card["kind"], "note")
        self.assertIn("复核方法", card["title"])
        self.assertNotIn("3.3V", str(card))
        self.assertNotIn("TPS54321", str(card))

    def test_failed_distillation_batch_rolls_back_all_drafts(self):
        real_change = self.store.change

        def interrupted(item, **kwargs):
            if item.get("title") == CARDS[1]["title"]:
                raise ValueError("fixture fault")
            return real_change(item, **kwargs)

        key = uuid4().hex
        with patch.object(self.service, "_advisory_json", return_value=({"cards": CARDS}, "测试模型")):
            with patch.object(self.store, "change", side_effect=interrupted), self.assertRaises(ValueError):
                self.change("distillArchitectureCards", text=TEXT, requestId=key)
            self.assertFalse(self.state()["cards"])
            self.assertEqual(self.change("distillArchitectureCards", text=TEXT, requestId=key)["count"], 2)


if __name__ == "__main__":
    unittest.main()
