"""End-to-end scheduler turns with only synthetic text and temporary project databases."""

from contextlib import closing
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_agent as agent
import core_export
import core_jobs
import core_service
import core_sysread
import jobs
import model_router
import runner
import team


QUESTION = dict(
    action="ask_engineer",
    question="应按哪组工况核验？",
    why="边界不同会改变余量。",
    options=[
        dict(id="A", label="低温", tradeoff="覆盖启动，耗时较长"),
        dict(id="B", label="高温", tradeoff="覆盖泄漏，需补低温"),
    ],
    multi_select=False,
)
SEARCH = dict(action="search_knowledge", queries=["rareTerm42"])
READ = dict(
    action="read_system_files", op="read", files=[dict(root="R1", path="top.scs", start_line=2, end_line=2)]
)
LONG_READ = dict(
    action="read_system_files",
    op="read",
    files=[dict(root="R1", path="large.net", start_line=1, end_line=0)],
)
FINAL = dict(
    deliverable="合成知识成果，适用条件为本轮样本，反例是空载。",
    needs_decision=False,
    decision="",
    next_step="核对适用范围。",
)


def pin(card):
    return dict(id=card["id"], rev=card["rev"])


def complete(**fields):
    defaults = {"array": [], "string": "", "boolean": False}
    data = {k: defaults[v["type"]] for k, v in agent.schema(["deliver"])["properties"].items()}
    return {**data, **fields}


class Steps(unittest.TestCase):
    def test_schema_is_strict_and_converges(self):
        def check(spec):
            self.assertNotIn("oneOf", spec)
            self.assertNotIn("anyOf", spec)
            if spec["type"] == "object":
                self.assertIs(spec["additionalProperties"], False)
                self.assertEqual(set(spec["required"]), set(spec["properties"]))
                for child in spec["properties"].values():
                    check(child)
            if spec["type"] == "array":
                check(spec["items"])

        state = agent.initial()
        allowed = agent.actions(state, "normal", ["R1"])
        self.assertEqual(set(allowed), {"search_knowledge", "ask_engineer", "read_system_files", "deliver"})
        check(agent.schema(allowed))
        self.assertNotIn("read_system_files", agent.actions(state, "return", []))
        self.assertNotIn("ask_engineer", agent.actions(state, "ask", []))
        self.assertNotIn("ask_engineer", agent.actions(dict(state, asks=2), "return", ["R1"]))
        self.assertEqual(agent.actions(dict(state, tools=4), "normal", ["R1"]), ["deliver", "ask_engineer"])
        self.assertEqual(agent.actions(dict(state, steps=5), "normal", ["R1"]), ["deliver"])
        with self.assertRaises(ValueError):
            agent.actions(dict(state, steps=6), "normal", ["R1"])

    def test_validation_is_branch_specific_no_model_supplied_audit_or_tool_access(self):
        task = dict(phase="work", mode="normal")
        spec = agent.schema(agent.actions(agent.initial(), "normal", []))
        for data in (
            QUESTION,
            dict(QUESTION, why=""),
            dict(QUESTION, options=QUESTION["options"][:1]),
            dict(QUESTION, question="a" * 501),
            dict(QUESTION, why="b" * 801),
            dict(QUESTION, options=QUESTION["options"] * 2),
            dict(QUESTION, multi_select=1),
            dict(QUESTION, options=[dict(o, tradeoff="") for o in QUESTION["options"]]),
            dict(SEARCH, card_codes=["invalid"]),
            dict(SEARCH, queries=["a"] * 4),
            dict(SEARCH, queries=[]),
            dict(SEARCH, files=[{}]),
            dict(SEARCH, sysReadAudit=[]),
            dict(SEARCH, card_codes=["K001"] * 5),
            dict(action="read_system_files", op="list"),
            dict(action="deliver", deliverable=""),
            dict(action="execute_shell"),
        ):
            with self.subTest(keys=list(data)), self.assertRaises(ValueError):
                wire = data if data is QUESTION else complete(**data)
                agent.parse(json.dumps(wire), task, spec)
        for phase, delivery in (("summary", FINAL), ("check", dict(report="核验", fixes=[]))):
            result = agent.parse(
                json.dumps(complete(action="deliver", **delivery)), dict(task, phase=phase), spec
            )
            self.assertEqual(json.loads(result["text"]), delivery)
        self.assertEqual(agent.parse("传统正文", task, spec, synthetic=True)["text"], "传统正文")
        with self.assertRaises(ValueError):
            agent.parse("传统正文", task, spec)

    def test_safe_diagnostics_match_fixed_step_and_delivery_errors(self):
        task = dict(phase="work", mode="normal")
        spec = agent.schema(["deliver"])
        messages = set()
        for method, args in (
            (agent.parse, ("原始模型输出", task, spec)),
            (agent.parse, ("{}", task, spec)),
            (team.nonempty, ("",)),
            (team.core_result, ("{}",)),
            (team.core_result, (json.dumps(dict(FINAL, decision=None)),)),
        ):
            with self.assertRaises(ValueError) as caught:
                method(*args)
            messages.add(str(caught.exception))
        self.assertIsInstance(agent.SAFE_ERRORS, frozenset)
        self.assertEqual(agent.SAFE_ERRORS, messages)

    def test_delivery_limits_apply_to_work_and_structured_results(self):
        spec = agent.schema(["deliver"])
        work = dict(phase="work", mode="normal", coreRun=True)
        summary = dict(work, phase="summary")
        for size in (28000, 32000):
            with self.subTest(size=size):
                body = "文" * size
                raw = json.dumps(complete(action="deliver", deliverable=body))
                parsed = agent.parse(raw, work, spec)
                self.assertEqual(team.interpret(work, parsed["text"], {}), (body, None))
                final = dict(FINAL, deliverable=body, needs_decision=True, decision=body)
                raw = json.dumps(complete(action="deliver", **final))
                parsed = agent.parse(raw, summary, spec)
                self.assertEqual(team.core_result(parsed["text"]), final)
        oversized = "文" * 32001
        with self.assertRaises(ValueError):
            agent.parse(json.dumps(complete(action="deliver", deliverable=oversized)), work, spec)
        with self.assertRaisesRegex(ValueError, "交付字段为空或过长"):
            team.interpret(work, oversized, {})
        with self.assertRaisesRegex(ValueError, "知识交付决策字段无效"):
            team.core_result(json.dumps(dict(FINAL, decision=oversized)))

    def test_review_merges_distinct_reasons_in_order_and_preserves_file_limit(self):
        task = dict(phase="check", worker="tech_challenge", mode="normal")
        prior = {"W-002": "甲", "W-003": "乙"}
        spec = agent.schema(["deliver", "read_system_files"])
        fixes = [
            dict(task="W-002", reason="核对单位"),
            dict(task="W-003", reason="补充反例"),
            dict(task="W-002", reason="核对工况"),
        ]
        for entries in (fixes, fixes * 8):
            raw = json.dumps(complete(action="deliver", report="复核", fixes=entries))
            parsed = agent.parse(raw, task, spec)
            report, merged = team.interpret(task, parsed["text"], prior)
            self.assertEqual(merged, {"W-002": "核对单位\n核对工况", "W-003": "补充反例"})
            self.assertEqual(report, "复核\n\nW-002 · 核对单位\n核对工况\nW-003 · 补充反例")
        with self.assertRaises(ValueError):
            raw = json.dumps(complete(action="deliver", report="复核", fixes=fixes * 8 + fixes[:1]))
            agent.parse(raw, task, spec)
        with self.assertRaises(ValueError):
            files = READ["files"] * (core_sysread.MAX_FILES + 1)
            agent.parse(json.dumps(complete(**dict(READ, files=files))), task, spec)

    def test_review_validates_every_entry_and_caps_each_combined_reason(self):
        task = dict(phase="check", mode="normal")
        prior = {"W-002": "甲", "W-003": "乙"}
        first = dict(task="W-002", reason="甲" * 4000)
        second = dict(task="W-003", reason="乙" * 5000)
        fixes = [first, second, dict(first, reason="丙" * 6000)]
        _, merged = team.interpret(task, json.dumps(dict(report="复核", fixes=fixes)), prior)
        self.assertEqual(len(merged["W-002"]), 5000)
        self.assertTrue(merged["W-002"].startswith(first["reason"] + "\n丙"))
        self.assertTrue(merged["W-002"].endswith("…（其余同卡复核细节见独立复核报告）"))
        self.assertEqual(merged["W-003"], second["reason"])
        for entries, message in (
            ({}, "返工清单长度错误"),
            ([first] * 25, "返工清单长度错误"),
            ([first, None], "返工项格式错误"),
            ([{}], "复核项不属于本轮"),
            ([dict(first, task=[])], "复核项不属于本轮"),
            ([dict(first, task="W-099")], "复核项不属于本轮"),
            ([dict(task="W-002")], "交付字段为空或过长"),
            (fixes + [dict(first, reason="丙" * 6001)], "交付字段为空或过长"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                team.interpret(task, json.dumps(dict(report="复核", fixes=entries)), prior)

    def test_review_prompt_includes_one_fix_per_task_rule(self):
        rule = "同一 task 的多项关键错误须合并为同一条 reason，每个 task 编号至多出现一次。"
        task = dict(
            id="W-004", worker="tech_challenge", phase="check", title="独立复核",
            mission="核对", goal="核对", accept="完成", history=[dict(kind="feedback", text="重审")],
        )
        for mode in ("normal", "return"):
            task["mode"] = mode
            prompt, _ = team.assignment(task, {}, "")
            self.assertIn(rule, prompt)
            self.assertEqual(agent.prepare(prompt, task)[0].count(rule), 1)
        self.assertIn(rule, agent.prepare("工作包 JSON\n{}", task)[0])

    def test_review_list_limit_scales_for_larger_legacy_teams(self):
        task = dict(phase="check", mode="normal")
        prior = {f"W-{i:03d}": "初稿" for i in range(5)}
        fixes = [dict(task=key, reason="缺口") for key in prior] * 6
        _, merged = team.interpret(task, json.dumps(dict(report="复核", fixes=fixes)), prior)
        self.assertEqual(merged, dict.fromkeys(prior, "缺口"))
        with self.assertRaisesRegex(ValueError, "返工清单长度错误"):
            team.interpret(task, json.dumps(dict(report="复核", fixes=fixes + fixes[:1])), prior)

    def test_wrong_project_or_stale_or_draft_never_discloses_contents(self):
        base = dict(
            id="K-1",
            code="K001",
            projectId="P",
            state="active",
            stale=False,
            kind="evidence",
            rev=3,
            source="evidence",
            scope="window",
            reason="revision",
            title="sample",
            tags=[],
        )
        cards = [
            dict(base, body="正文"),
            dict(base, id="K-2", code="K002", body="private draft", state="draft", origin="worker"),
            dict(base, id="K-3", code="K003", body="private stale", stale=True),
            dict(base, id="K-4", code="K004", body="private other", projectId="Q"),
            dict(base, id="K-5", code="K005", body="private retired", state="retired"),
        ]
        result, refs = agent.search_knowledge(
            dict(project=dict(id="P"), cards=cards), ["sample"], ["K001", "K002", "K003", "K004"], set()
        )
        self.assertEqual(refs, [pin(base)])
        self.assertNotIn("private", str(result))
        self.assertTrue(result["notices"])
        self.assertEqual(
            (result["cards"][0]["reason"], result["cards"][0]["scope"]), ("revision", "window")
        )


class AgentFlow(unittest.TestCase):
    def setUp(self):
        repo_dir = Path(__file__).resolve().parents[2]
        safe_dir = None if any(p.lower() in core_sysread._BLOCKED for p in repo_dir.parts) else repo_dir
        tmp = tempfile.TemporaryDirectory(prefix="agent-v11-", dir=safe_dir)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project_files = self.root / "materials"
        self.project_files.mkdir()
        (self.project_files / "top.scs").write_bytes(b"PREAMBLE\nRTEST vout vss 5k\nend\n")
        environment = patch.dict(os.environ, LOCALAPPDATA=str(self.root / "app"))
        environment.start()
        self.addCleanup(environment.stop)
        self.script, self.prompts = [], []
        self.checks = []
        self.started, self.release = threading.Event(), threading.Event()
        self.start()
        self.addCleanup(self.close)
        self.pid = self.service.operate(
            dict(action="project", name="暂停试验", goal="检查器件偏置", requestId=uuid4().hex)
        )["id"]
        self.card = self.change(
            "capture",
            body="rareTerm42 · frozen-body",
            state="active",
            source="取样记录",
            scope="试验窗口",
            reason="版本一",
        )
        self.change("capture", body="rareTerm42 · draft-only")
        self.other = self.service.operate(
            dict(action="project", name="另一个项目", goal="不可见", requestId=uuid4().hex)
        )["id"]
        self.service.operate(
            dict(
                action="capture",
                projectId=self.other,
                requestId=uuid4().hex,
                body="rareTerm42 · other-only",
                state="active",
            )
        )

    def start(self, native=False):
        self.desk = jobs.Desk(
            self.root / "team", enabled=True, limit=1, execute=jobs.default_engine if native else self.fake
        )
        self.service = core_service.CoreService(self.desk)
        self.service.recover()

    def close(self):
        self.release.set()
        self.desk.close()
        self.wait()

    def restart(self, native=False):
        self.assertFalse(self.desk.active)
        self.desk.close()
        self.start(native)

    def change(self, action, **fields):
        return self.service.operate(
            dict(projectId=self.pid, action=action, requestId=uuid4().hex, **fields)
        )

    def fake(self, prompt, on_event, stop, schema):
        data = json.loads(prompt.split("工作包 JSON\n", 1)[1])
        self.prompts.append((data, schema))
        on_event("合成执行")
        if data["phase"] == "work" and self.script:
            result = self.script.pop(0)
            if isinstance(result, Exception):
                raise result
            if result == "hold":
                self.started.set()
                self.release.wait(5)
                result = "完成"
        elif data["phase"] == "work":
            result = dict(action="deliver", deliverable="核对了适用工况")
        elif data["phase"] == "check":
            result = dict(
                action="deliver", report="独立复核完成", fixes=self.checks.pop(0) if self.checks else []
            )
        else:
            result = dict(action="deliver", **FINAL)
        return dict(
            text=result if isinstance(result, str) else json.dumps(result, ensure_ascii=False),
            engine="isolated",
            proof="输入 3 / 输出 5 tokens · 耗时 0.1 秒",
        )

    def dispatch(self, **extras):
        spec = dict(projectId=self.pid, task="核对电路方案", flow="technical", **extras)
        pack = self.service.preview(spec)
        self.assertFalse(pack["blockers"], pack["blockers"])
        return self.service.operate(
            dict(action="dispatch", spec=spec, digest=pack["digest"], requestId=uuid4().hex, confirmed=True)
        )

    def wait(self):
        until = time.monotonic() + 8
        while time.monotonic() < until:
            with self.desk.lock:
                if not self.desk.active:
                    return
            time.sleep(0.005)
        self.fail("worker failed to yield")

    def drain(self):
        for _ in range(40):
            self.desk.tick()
            self.wait()
            if not self.desk.select() and not self.desk._pending:
                return
        self.fail("unbounded scheduling")

    def answer(self, key, **extra):
        return dict(
            dict(
                action="answerChoice",
                projectId=self.pid,
                id=key,
                rev=self.desk.rows[key]["rev"],
                selectedOptionIds=["A"],
                customText="按冷启动复查",
                requestId=uuid4().hex,
            ),
            **extra,
        )

    def test_return_and_followup_have_fresh_budgets_preserve_audit_and_seal(self):
        (self.project_files / "large.net").write_bytes(b"FIRST-ONLY\n" + b"WIRE\n" * 5400)
        self.script = [LONG_READ] * 3
        run = self.dispatch(systemRoots=[str(self.project_files)])
        key = run["ids"][0]
        self.drain()
        row = self.desk.rows[key]
        self.assertEqual((row["state"], row["attempts"], row["sysReadChars"]), ("done", 1, 64_000))
        self.assertNotIn("read_system_files", self.prompts[3][0]["本轮步骤"]["allowed"])
        self.assertNotIn("agentState", row)
        self.assertEqual(len(row["sysReadAudit"]), 3)
        for attempt, op in ((2, "return"), (3, "ask")):
            before = deepcopy(row["sysReadAudit"])
            pos = len(self.prompts)
            self.script = [READ]
            self.change("work", id=key, op=op, note="复核启动工况", rev=row["rev"], confirmed=True)
            self.drain()
            first, resumed = (self.prompts[pos + i][0] for i in (0, 1))
            self.assertIn("read_system_files", first["本轮步骤"]["allowed"])
            self.assertEqual(first["只读授权"]["remaining"], core_sysread.MAX_TOTAL)
            self.assertEqual(first["本轮步骤"]["history"], [])
            self.assertNotIn("FIRST-ONLY", str(first))
            self.assertIn("RTEST vout", str(resumed))
            self.assertEqual((row["state"], row["attempts"]), ("done", attempt))
            self.assertEqual(row["sysReadChars"], core_sysread.MAX_TOTAL - resumed["只读授权"]["remaining"])
            self.assertEqual(row["sysReadAudit"][:-1], before)
            self.assertEqual(row["sysReadAudit"][-1]["path"], "top.scs")
            self.assertEqual(row["agentSteps"][-1]["attempt"], attempt)
            self.assertEqual(row["coreSeal"], core_jobs.seal(row))
            self.assertTrue(core_jobs.bound(row, self.desk.members(row), self.service.router.roster))

    def test_file_scan_uses_live_worker_stop_and_deadline_and_discards_cancelled_turn(self):
        self.script = [READ]
        key = self.dispatch(systemRoots=[str(self.project_files)])["ids"][0]
        read = core_sysread.read_system_files

        def delayed(*args, **kwargs):
            self.started.set()
            self.release.wait(5)
            return read(*args, **kwargs)

        start = time.monotonic()
        with patch.object(core_sysread, "read_system_files", side_effect=delayed) as scan:
            try:
                self.desk.tick()
                self.assertTrue(self.started.wait(5))
                kwargs = scan.call_args.kwargs
                self.assertIs(kwargs["stop"], self.desk.active[key][0])
                self.assertGreaterEqual(kwargs["deadline"], start + agent.SCAN_TIMEOUT)
                self.assertLessEqual(kwargs["deadline"], time.monotonic() + agent.SCAN_TIMEOUT)
                self.change("work", id=key, op="stop", confirmed=True, rev=self.desk.rows[key]["rev"])
                self.assertTrue(kwargs["stop"].is_set())
            finally:
                self.release.set()
                self.wait()
        row = self.desk.rows[key]
        self.assertEqual(row["state"], "stopped")
        self.assertFalse(row.get("sysReadAudit") or row.get("agentState"))
        self.assertNotIn(key, self.desk._pending)

    def test_expired_scan_does_not_create_a_denied_tool_checkpoint(self):
        task = dict(mode="normal", systemRoots=core_sysread.authorize([str(self.project_files)]))
        receipt = dict(engine="isolated", proof="fixture")
        with self.assertRaisesRegex(RuntimeError, "时限"):
            agent.advance(task, READ, receipt, deadline=time.monotonic() - 1)
        self.assertNotIn("agentState", task)

    def test_review_correction_opens_new_read_budget(self):
        (self.project_files / "large.net").write_bytes(b"wire vdd\n" * 3100)
        self.script = [LONG_READ] * 3 + ["首稿", READ, "修订交付"]
        self.checks = [[dict(task="W-001", reason="核对偏置")]]
        key = self.dispatch(systemRoots=[str(self.project_files)])["ids"][0]
        self.drain()
        row = self.desk.rows[key]
        self.assertEqual((row["state"], row["attempts"]), ("done", 2))
        turns = [p for p, _ in self.prompts if p["id"] == key]
        self.assertNotIn("只读授权", turns[3])
        self.assertEqual(turns[4]["只读授权"]["remaining"], 64_000)
        self.assertIn("RTEST vout", str(turns[5]))
        self.assertEqual([r["path"] for r in row["sysReadAudit"]], ["large.net"] * 3 + ["top.scs"])
        self.assertEqual(row["coreSeal"], core_jobs.seal(row))
        self.assertEqual(jobs.current(row)["version"], 2)

    def test_new_budget_never_legitimizes_tampered_receipts(self):
        self.script = [READ]
        key = self.dispatch(systemRoots=[str(self.project_files)])["ids"][0]
        self.drain()
        row = self.desk.rows[key]
        calls = len(self.prompts)
        row["sysReadAudit"][0]["bytes"] += 1
        self.change("work", id=key, op="return", rev=row["rev"], confirmed=True, note="核查证据")
        self.drain()
        self.assertEqual(len(self.prompts), calls)
        self.assertEqual(row["state"], "failed")
        self.assertTrue(row["staleSource"])

    def test_retry_after_answer_preserves_exact_checkpoint_and_usage_across_restart(self):
        self.script = [SEARCH, READ, QUESTION, RuntimeError("429 transient"), "恢复交付"]
        key = self.dispatch(systemRoots=[str(self.project_files)])["ids"][0]
        self.drain()
        self.service.operate(self.answer(key))
        before = deepcopy(self.desk.rows[key])
        self.drain()
        failed = self.desk.rows[key]
        self.assertEqual(failed["state"], "failed")
        self.assertNotIn("pendingChoice", failed)
        self.assertNotIn("429 transient", str(failed))
        for field in (
            "agentState",
            "agentSeal",
            "coreInputs",
            "sysReadChars",
            "sysReadAudit",
            "agentSteps",
        ):
            self.assertEqual(failed[field], before[field])
        self.assertEqual(failed["agentSeal"], core_jobs.checkpoint(failed))
        self.restart()
        self.assertEqual(len(self.prompts), 4)
        row = self.desk.rows[key]
        self.change("work", id=key, op="retry", rev=row["rev"], confirmed=True)
        self.drain()
        work = [p for p, _ in self.prompts if p["id"] == key]
        self.assertEqual([p["本轮步骤"]["step"] for p in work], [1, 2, 3, 4, 4])
        self.assertEqual(work[-2], work[-1])
        for value in ("按冷启动复查", "frozen-body", "RTEST vout"):
            self.assertIn(value, str(work[-1]))
        self.assertEqual((row["state"], row["attempts"]), ("done", 1))
        self.assertEqual(row["proof"].count("tokens"), 4)
        self.assertEqual(row["sysReadAudit"], before["sysReadAudit"])
        self.assertEqual(row["sysReadChars"], before["sysReadChars"])
        for kind in ("choice_question", "choice_answer", "retry", "result"):
            self.assertEqual(sum(e["kind"] == kind for e in row["history"]), 1)
        self.assertFalse({"pendingChoice", "agentState", "agentSeal"} & row.keys())

    def test_followup_retry_preserves_original_question_when_tools_already_ran(self):
        key = self.dispatch(systemRoots=[str(self.project_files)])["ids"][0]
        self.drain()
        row = self.desk.rows[key]
        self.script = [READ, TimeoutError(), "补充完成"]
        self.change("work", id=key, op="ask", note="再查偏置", rev=row["rev"], confirmed=True)
        self.drain()
        self.assertEqual((row["state"], row["mode"]), ("failed", "ask"))
        self.change("work", id=key, op="retry", rev=row["rev"], confirmed=True)
        self.drain()
        self.assertEqual(row["history"][-1]["kind"], "answer")
        self.assertEqual(row["history"][-1]["text"], "补充完成")
        self.assertEqual(self.prompts[-1][0]["最新要求"], "再查偏置")
        self.assertEqual(self.prompts[-1][0], self.prompts[-2][0])
        self.assertEqual(len(row["sysReadAudit"]), 1)

    def test_retry_rechecks_dynamic_refs_and_invalidation_discards_checkpoint(self):
        self.script = [SEARCH, QUESTION, TimeoutError()]
        key = self.dispatch()["ids"][0]
        self.drain()
        self.service.operate(self.answer(key))
        self.drain()
        row = self.desk.rows[key]
        self.assertIn("agentState", row)
        self.change("retire", **pin(self.card), reason="原始测量不可用")
        self.change("work", id=key, op="retry", rev=row["rev"], confirmed=True)
        self.drain()
        self.assertTrue(row["staleSource"])
        self.assertFalse({"pendingChoice", "agentState", "agentSeal"} & row.keys())
        self.assertEqual(len(self.prompts), 3)

    def test_persist_release_restart_select_resume_and_dynamic_export(self):
        self.script = [
            SEARCH,
            dict(
                action="read_system_files",
                op="read",
                files=[dict(root="R1", path="top.scs", start_line=2, end_line=2)],
            ),
            QUESTION,
        ]
        run = self.dispatch(systemRoots=[str(self.project_files)])
        key = run["ids"][0]
        self.drain()
        t = self.desk.rows[key]
        self.assertEqual(t["state"], "asking")
        self.assertNotIn(pin(self.card), t["coreRefs"])
        self.assertEqual(t["coreDynamicRefs"], [pin(self.card)])
        self.assertFalse(self.desk.active or self.desk._pending)
        self.assertEqual(t["agentState"]["steps"], 3)
        self.assertEqual(t["agentState"]["tools"], 2)
        self.assertNotIn("agentState", self.desk.detail(key))
        self.assertNotIn("RTEST", str(self.service.state(self.pid)))
        self.assertNotIn("draft-only", str(self.prompts))
        self.assertNotIn("other-only", str(self.prompts))
        self.assertNotIn("PREAMBLE", str(self.prompts))
        self.assertNotIn(str(self.project_files), str(self.prompts))
        with closing(sqlite3.connect(self.desk.db)) as db:
            stored = json.loads(db.execute("SELECT body FROM jobs WHERE id=?", (key,)).fetchone()[0])
        self.assertEqual(stored["pendingChoice"], t["pendingChoice"])
        self.assertEqual(stored["agentState"], t["agentState"])
        self.restart()
        self.drain()
        self.assertEqual(len(self.prompts), 3)
        self.assertEqual(self.service.state(self.pid)["runs"][0]["state"], "asking")
        command = self.answer(key)
        for kwargs in (
            dict(projectId=self.other),
            dict(rev=1),
            dict(selectedOptionIds=["A", "B"]),
            dict(selectedOptionIds=["C"]),
            dict(selectedOptionIds=[]),
            dict(customText="x" * 2001),
        ):
            with self.assertRaises(ValueError):
                self.service.operate(dict(command, **kwargs))
        self.assertFalse(self.service.operate(command)["replayed"])
        self.assertTrue(self.service.operate(command)["replayed"])
        with self.assertRaises(ValueError):
            self.service.operate(dict(command, selectedOptionIds=["B"]))
        self.assertEqual(self.desk.rows[key]["state"], "queued")
        self.restart()
        self.drain()
        data = self.service.detail(self.pid, run["id"])
        self.assertEqual(data["done"], 3)
        self.assertFalse(data["stale"])
        self.assertEqual(data["steps"][0]["attempts"], 1)
        self.assertEqual(len(self.prompts), 6)
        resumed = str(self.prompts[3][0])
        for word in ("RTEST vout vss", "按冷启动复查", "frozen-body", "版本一", "取样记录", "试验窗口"):
            self.assertIn(word, resumed)
        completed = self.desk.rows[key]
        self.assertEqual(completed["proof"].count("tokens"), 4)
        self.assertFalse("pendingChoice" in completed or "agentState" in completed)
        self.assertEqual(sum(e["kind"] == "choice_answer" for e in completed["history"]), 1)
        self.assertEqual(data["steps"][0]["sysReadAudit"][0]["path"], "top.scs")
        page = self.service.reviews.export(self.pid, run["ids"][-1])[0]
        self.assertIn(b"top.scs", page)
        self.assertNotIn(b"RTEST", page)
        self.assertNotIn(str(self.project_files).encode(), page)
        draft = next(c for c in self.service.view(self.pid)["cards"] if c["origin"] == "worker")
        self.assertIn(pin(self.card), draft["refs"])
        self.change("revise", **pin(self.card), body="new revision", reason="条件修订")
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        self.assertTrue(self.service.history(self.pid, draft["id"])["history"][-1]["stale"])
        self.assertTrue(self.service.history(self.pid, self.card["id"])["affected"][0]["direct"])
        version = self.service.view(self.pid)["version"]
        archive = self.service.export(self.pid, version)[0]
        with ZipFile(BytesIO(archive)) as z:
            index = json.loads(z.read("index.json"))
            self.assertTrue(index["runs"][0]["stale"])
            step = index["runs"][0]["steps"][0]
            self.assertEqual(step["coreDynamicRefs"], [pin(self.card)])
            self.assertIn("K001", str(step["reviewRefs"]))
            self.assertEqual(step["sysReadAudit"], t["sysReadAudit"])
            self.assertNotIn(b"RTEST", b"".join(z.read(n) for n in z.namelist()))
        view, history = self.service.store.export_snapshot(self.pid, version)
        corrupt = self.service._runs(view)
        corrupt[0]["steps"][0]["coreDynamicRefs"][0]["rev"] = 99
        with self.assertRaises(ValueError):
            core_export.build_export(view, corrupt, history)
        completed["sysReadAudit"][0]["bytes"] += 1
        with self.assertRaises(ValueError):
            self.service.detail(self.pid, run["id"])
        with self.assertRaises(ValueError):
            self.service.export(self.pid, version)
        with self.assertRaises(ValueError):
            self.service.reviews.export(self.pid, run["ids"][-1])

    def test_goal_or_discovered_reference_changes_block_resume(self):
        self.script = [dict(action="search_knowledge", card_codes=["K001"]), QUESTION]
        run = self.dispatch()
        self.drain()
        key = run["ids"][0]
        command = self.answer(key)
        self.change("retire", **pin(self.card), reason="边界失效")
        self.restart()
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        with self.assertRaises(ValueError):
            self.service.operate(command)
        self.drain()
        self.assertEqual(self.desk.rows[key]["state"], "failed")
        self.assertNotIn("pendingChoice", self.desk.rows[key])
        self.assertEqual(len(self.prompts), 2)
        self.script = [QUESTION]
        key = self.dispatch()["ids"][0]
        self.drain()
        self.change("goal", rev=1, goal="新的目标", reason="边界修订")
        with self.assertRaises(ValueError):
            self.service.operate(self.answer(key))
        self.assertTrue(self.desk.rows[key]["staleSource"])

    def test_one_slot_can_serve_another_run_and_failed_choice_commit_rolls_back(self):
        self.script = [QUESTION]
        first = self.dispatch()["ids"][0]
        self.drain()
        second = self.dispatch(accept="其他工作独立排队")
        self.drain()
        self.assertEqual(self.desk.rows[second["ids"][-1]]["state"], "done")
        command = self.answer(first)
        prior = deepcopy(self.desk.rows[first])
        with (
            patch.object(self.desk, "_save", side_effect=sqlite3.OperationalError("fixture")),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.service.operate(command)
        self.assertEqual(self.desk.rows[first], prior)
        self.assertFalse(self.service.operate(command)["replayed"])
        self.drain()
        self.assertEqual(self.desk.rows[first]["state"], "done")

    def test_limit_last_step_delivery_only_and_stop_does_not_occupy_capacity(self):
        self.script = [SEARCH] * 4 + [QUESTION, SEARCH]
        key = self.dispatch()["ids"][0]
        self.drain()
        self.assertEqual(self.prompts[4][1]["properties"]["action"]["enum"], ["deliver", "ask_engineer"])
        self.service.operate(self.answer(key))
        self.drain()
        self.assertEqual(self.prompts[5][1]["properties"]["action"]["enum"], ["deliver"])
        self.assertEqual(self.desk.rows[key]["state"], "failed")
        self.assertEqual(len(self.prompts), 6)
        self.script = [QUESTION]
        key = self.dispatch()["ids"][0]
        self.drain()
        self.change("work", id=key, op="stop", confirmed=True, rev=self.desk.rows[key]["rev"])
        self.assertEqual(self.desk.rows[key]["state"], "stopped")
        self.assertFalse({"pendingChoice", "agentState", "agentSeal"} & self.desk.rows[key].keys())

    def test_multiselect_two_pauses_and_sixth_step_delivers(self):
        self.script = [dict(QUESTION, multi_select=True), QUESTION, SEARCH, SEARCH, SEARCH]
        key = self.dispatch()["ids"][0]
        self.drain()
        with self.assertRaises(ValueError):
            self.service.operate(self.answer(key, selectedOptionIds=["A", "A"]))
        self.service.operate(self.answer(key, selectedOptionIds=["A", "B"]))
        self.drain()
        self.service.operate(self.answer(key))
        self.drain()
        self.assertEqual(self.desk.rows[key]["state"], "done")
        self.assertNotIn("ask_engineer", self.prompts[2][1]["properties"]["action"]["enum"])
        self.assertEqual(self.prompts[5][1]["properties"]["action"]["enum"], ["deliver"])
        self.assertEqual(len(self.desk.rows[key]["agentSteps"]), 6)
        self.assertEqual(self.desk.rows[key]["coreDynamicRefs"], [pin(self.card)])

    def test_recalled_input_invalidates_in_flight_downstream_before_capture(self):
        self.script = [SEARCH]
        run = self.dispatch()
        for _ in range(2):
            self.desk.tick()
            self.wait()
        self.assertEqual(self.desk.rows[run["ids"][0]]["state"], "done")
        self.change("retire", **pin(self.card), reason="数据无效")
        self.drain()
        self.assertEqual(len(self.prompts), 2)
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        self.assertFalse(any(c["origin"] == "worker" for c in self.service.view(self.pid)["cards"]))

    def test_manual_exclusion_and_unauthorized_file_action(self):
        self.script = [SEARCH, dict(action="read_system_files", op="list")]
        key = self.dispatch(exclude=[self.card["id"]])["ids"][0]
        self.drain()
        row = self.desk.rows[key]
        self.assertEqual(row["state"], "failed")
        self.assertEqual(row["history"][-1]["text"], "模型步骤格式或授权范围无效。")
        self.assertFalse(row.get("coreDynamicRefs"))
        self.assertNotIn("frozen-body", str(self.prompts))
        self.assertNotIn("read_system_files", self.prompts[0][1]["properties"]["action"]["enum"])
        self.assertFalse(row.get("sysReadAudit"))

    def test_capability_and_checkpoint_tampering_do_not_resume(self):
        self.script = [QUESTION]
        key = self.dispatch()["ids"][0]
        self.drain()
        self.desk.rows[key]["agentState"]["turns"].append(dict(action="deliver"))
        with self.assertRaises(ValueError):
            self.service.operate(self.answer(key))
        self.assertEqual(self.desk.rows[key]["state"], "failed")
        self.assertFalse(self.desk.active)

    def test_actual_frozen_provider_path_for_work_check_summary_and_followup(self):
        self.restart(native=True)
        calls = []

        def codex(prompt, event, stop, schema, *, profile, effort):
            data = json.loads(prompt.split("工作包 JSON\n", 1)[1])
            calls.append((profile, effort, deepcopy(schema)))
            if "最新要求" in data:
                response = complete(action="deliver", deliverable="补充回答")
            elif data["phase"] == "work":
                response = complete(action="deliver", deliverable="研究结论")
            elif data["phase"] == "check":
                response = complete(action="deliver", report="已核对", fixes=[])
            else:
                response = complete(action="deliver", **FINAL)
            return dict(engine="native fixture", text=json.dumps(response), proof="输入 18 / 输出 7 tokens")

        with (
            patch.object(runner, "_exe", return_value="fixture"),
            patch.object(runner, "run", side_effect=codex),
        ):
            self.service.operate(
                dict(
                    action="saveModelRouting",
                    routing={
                        "global": model_router.DEFAULT,
                        "workers": {"research": dict(model="frozen", effort="xhigh", tier="default")},
                    },
                )
            )
            run = self.dispatch()
            self.service.operate(dict(action="saveModelRouting", routing={"global": dict(model="changed")}))
            self.drain()
            first = self.desk.rows[run["ids"][0]]
            self.assertEqual(first["state"], "done")
            self.assertIn("frozen · xhigh", first["engine"])
            self.assertIn("18", first["proof"])
            self.assertEqual([p.model for p, _, _ in calls], ["frozen", runner.MODEL, runner.MODEL])
            self.change("work", id=first["id"], op="ask", note="再核一次", confirmed=True, rev=first["rev"])
            self.drain()
            self.assertNotIn("ask_engineer", calls[-1][2]["properties"]["action"]["enum"])
            self.assertEqual(first["history"][-1]["kind"], "answer")
            self.assertEqual(first["history"][-1]["text"], "补充回答")


if __name__ == "__main__":
    unittest.main()
