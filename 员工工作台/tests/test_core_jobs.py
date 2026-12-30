"""In-process core workflow regression. No live data, model profile, CLI, bridge or network."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_capture
import core_jobs
import core_service
import core_sysread as sr
import jobs
import model_router
import team


PROJECT = "P-" + "a" * 32
ALT = "P-" + "b" * 32
ENTRY = "K-" + "c" * 32
PRIVATE = "FROZEN_LOCAL_ONLY_"
REDACTED = "核心任务未完成，请核对执行器及当前授权。"
TIMEOUT = "任务达到执行时限，已停止本次调用。"
XHIGH_TIMEOUT = (
    "单步深度推理（xhigh）达到执行时限，已停止本次调用。"
    "高密度全芯片任务建议将推理强度调为 high 或按模块拆分后点「带入下一轮」。"
)
ROLES = {
    "technical": ["research", "tech_challenge", "knowledge"],
    "design": ["feasibility", "design", "layout", "tech_challenge", "knowledge"],
    "distill": ["knowledge"],
}


def spec(flow="design", *, roles=None, project=PROJECT, guarded=True):
    steps = []
    for idx, worker in enumerate(roles or ROLES[flow]):
        context = PRIVATE + worker + "\n  保留空格  "
        steps.append(
            dict(
                worker=worker,
                phase={"knowledge": "summary", "tech_challenge": "check"}.get(worker, "work"),
                goal="步骤目标 " + str(idx + 1),
                context=context,
                digest=jobs.digest(context),
                refs=[dict(id=ENTRY, rev=3)],
            )
        )
    out = dict(
        requestId=str(uuid4()),
        projectId=project,
        project="同名项目",
        runId="R-" + uuid4().hex,
        task="合成工作目标",
        accept="列出核验条件",
        flow=flow,
        steps=steps,
        goalRev=4,
        previewDigest="b" * 64,
    )
    if guarded:
        out["guardHash"] = "a" * 64
    return out


def response(text):
    return dict(
        text=text if type(text) is str else json.dumps(text, ensure_ascii=False),
        engine="synthetic",
        proof="offline",
    )


def final(decision=False):
    return dict(
        deliverable="依据、适用条件、反例、取舍与复验触发",
        needs_decision=decision,
        decision="选择版本策略" if decision else "",
        next_step="核对触发项",
    )


class CoreQueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="core-jobs-")
        self.path = Path(tmp.name)
        self.addCleanup(tmp.cleanup)
        for target, replacement in [
            ("run", self.forbidden),
            ("available", self.forbidden),
            (
                "model_status",
                lambda enabled, warning="": dict(enabled=enabled, warning=warning, model="synthetic"),
            ),
        ]:
            ctx = patch.object(jobs.runner, target, replacement)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.calls = []
        self.guards = []
        self.callbacks = []
        self.fix = []
        self.decision = False
        self.work_outputs = {}
        self.hold = set()
        self.release = threading.Event()
        self.d = self.open()
        self.addCleanup(self.cleanup)

    def forbidden(self, *args, **kwargs):
        raise AssertionError("external operation forbidden")

    def open(self, *, guard=True):
        desk = jobs.Desk(
            self.path,
            execute=self.fake,
            enabled=True,
            limit=3,
            core_guard=self.guard if guard else None,
        )
        desk.core_delivery = self.callbacks.append
        return desk

    def cleanup(self):
        self.release.set()
        self.d.close()
        self.until(lambda: not self.d.active)

    def until(self, condition):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            if condition():
                return
            time.sleep(0.004)
        self.fail("合成调度未按时结束")

    def drain(self):
        def done():
            self.d.tick()
            with self.d.lock:
                return not self.d.active and not self.d._pending and self.d.select() is None

        self.until(done)

    def guard(self, meta):
        self.guards.append(deepcopy(meta))
        self.assertNotIn(PRIVATE, json.dumps(meta, ensure_ascii=False))
        # A separate connection can reserve a write at both checkpoints.
        with closing(self.d.connect()) as c:
            c.execute("BEGIN IMMEDIATE")
            c.rollback()
        meta["coreRefs"].clear()
        return ""

    def fake(self, prompt, step, stop, schema):
        rules, raw = prompt.split("工作包 JSON\n", 1)
        data = json.loads(raw)
        self.calls.append((data["id"], rules, data))
        step(PRIVATE + "untrusted live message")
        if data["id"] in self.hold:
            if not self.release.wait(5):
                raise RuntimeError("synthetic test hold")
        if data.get("最新要求") == "旧版独立追问":
            return response("旧问答不得复用")
        if data["phase"] == "check":
            self.assertEqual(schema, team.CHECK)
            fixes = self.fix.pop(0) if self.fix else []
            return response(
                dict(
                    report="独立意见",
                    fixes=[k if isinstance(k, dict) else dict(task=k, reason="修正 " + k) for k in fixes],
                )
            )
        if data["phase"] == "work":
            self.assertIsNone(schema)
            if data["id"] in self.work_outputs:
                return response(self.work_outputs[data["id"]])
            return response("新版交付 " + data["id"] if data.get("最新要求") else "交付 " + data["id"])
        self.assertEqual(schema, team.FINAL)
        return response(final(self.decision))

    def act(self, key, action, **extra):
        return self.d.action(
            dict(
                action=action,
                id=key,
                rev=self.d.rows[key]["rev"],
                requestId=str(uuid4()),
                **extra,
            )
        )

    def test_stages_parallelism_private_inputs_and_exact_versions(self):
        request = spec()
        self.hold = {"W-002", "W-003"}
        keys = self.d.submit_core(request)
        self.assertEqual(keys, ["W-001", "W-002", "W-003", "W-004", "W-005"])
        request["steps"][1]["refs"].clear()
        self.until(lambda: (self.d.tick(), self.hold <= {x[0] for x in self.calls})[1])
        self.assertEqual({k for k in self.d.active}, self.hold)
        self.assertEqual(self.d.rows[keys[3]]["state"], "waiting")
        self.assertNotIn(PRIVATE, self.d.feed()[1].decode())
        self.assertNotIn(PRIVATE, json.dumps(self.d.view()))
        self.assertNotIn(PRIVATE, json.dumps(self.d.core_runs(PROJECT)))
        self.release.set()
        self.drain()
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(len(self.guards), 10)
        self.assertEqual(self.callbacks, [keys[-1]])
        self.assertEqual(self.d.core_runs(ALT), [])
        rows = self.d.core_runs(PROJECT)
        self.assertEqual([r["coreStep"] for r in rows], list(range(1, 6)))
        self.assertEqual([r["worker"] for r in rows], ROLES["design"])
        for r in rows:
            self.assertEqual(r["coreGuard"], "a" * 64)
            self.assertEqual(r["coreGoalRev"], 4)
            self.assertEqual(r["corePreview"], "b" * 64)
            self.assertEqual(r["resultVersion"], 1)
            self.assertEqual(r["coreRefs"], [dict(id=ENTRY, rev=3)])
            self.assertNotIn("history", r)
            self.assertNotIn("goal", r)
            self.assertNotIn("coreContext", self.d.detail(r["id"]))
            self.assertEqual(self.d.detail(r["id"])["coreAcceptance"], request["accept"])
        rows[0]["coreRefs"].clear()
        self.assertEqual(len(self.d.core_runs(PROJECT)[0]["coreRefs"]), 1)
        expected = [[], keys[:1], keys[:1], keys[:3], keys[:4]]
        for key, rule, data in self.calls:
            i = keys.index(key)
            self.assertEqual(data["指定参考"], request["steps"][i]["context"])
            self.assertEqual(set(data["输入工作成果"]), set(expected[i]))
            self.assertEqual(data["输入版本"], dict.fromkeys(expected[i], 1))
            self.assertEqual(data["相关历史"], [])
            self.assertEqual(json.dumps(data).count(PRIVATE), 1)
            self.assertEqual(jobs.current(self.d.rows[key])["source_versions"], data["输入版本"])
            if i == 4:
                for word in ["依据", "适用条件", "反例", "取舍", "复验触发"]:
                    self.assertIn(word, rule)
        self.assertEqual(jobs.current(self.d.rows[keys[-1]])["structured"], final())
        with self.assertRaises(ValueError):
            self.act(keys[0], "approve")

    def test_research_feedback_rebuilds_all_dependent_designs_then_rechecks(self):
        self.fix = [["W-001", "W-002"], []]
        keys = self.d.submit_core(spec())
        self.drain()
        self.assertEqual(len(self.calls), 9)
        self.assertEqual([jobs.current(self.d.rows[k])["version"] for k in keys], [2, 2, 2, 2, 1])
        self.assertEqual(self.d.rows[keys[-2]]["cycles"], 1)
        self.assertEqual(self.d.rows[keys[-1]]["state"], "done")
        for key in keys[1:3]:
            second = [row for k, _, row in self.calls if k == key][-1]
            self.assertEqual(second["输入版本"], {keys[0]: 2})
            self.assertNotIn("原交付", second)
            self.assertIn("新版交付", second["输入工作成果"][keys[0]])
        self.assertEqual(self.d.rows[keys[-1]]["reviewedVersions"], dict.fromkeys(keys[:-1], 2))
        self.assertEqual(self.callbacks, [keys[-1]])

    def test_three_findings_for_two_tasks_trigger_one_correction_each_then_recheck(self):
        first, second, gate, summary = self.d.submit_core(
            spec(roles=["feasibility", "design", "tech_challenge", "knowledge"])
        )
        self.fix = [[
            dict(task=second, reason="补充单位"),
            dict(task=first, reason="修订输入条件"),
            dict(task=second, reason="核对极限值"),
        ]]
        self.drain()
        for key, expected in ((first, "修订输入条件"), (second, "补充单位\n核对极限值")):
            row = self.d.rows[key]
            feedback = [e for e in row["history"] if e["kind"] == "feedback"]
            self.assertEqual([(e["from_id"], e["text"]) for e in feedback], [(gate, expected)])
            calls = [data for task, _, data in self.calls if task == key]
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1]["最新要求"], expected)
        self.assertEqual(self.d.rows[gate]["cycles"], 1)
        self.assertEqual(self.d.rows[gate]["reviewedVersions"], {first: 2, second: 2})
        self.assertEqual(self.d.rows[gate]["pendingFixes"], {})
        self.assertEqual(self.d.rows[summary]["state"], "done")
        self.assertEqual(self.callbacks, [summary])

    def test_long_structured_delivery_survives_queue_commit(self):
        delivery = dict(final(), deliverable="核" * 28000)
        with patch.object(self.d, "execute", return_value=response(dict(action="deliver", **delivery))):
            (key,) = self.d.submit_core(spec("distill"))
            self.drain()
        self.assertEqual(self.d.rows[key]["state"], "done")
        self.assertEqual(jobs.current(self.d.rows[key])["structured"], delivery)
        self.assertEqual(self.callbacks, [key])

    def failed_step(self, error, effort="high"):
        request = spec("distill")
        request["steps"][0]["resolvedModel"] = dict(model_router.DEFAULT, effort=effort)
        with patch.object(self.d, "execute", side_effect=error) as execute:
            (key,) = self.d.submit_core(request)
            self.drain()
            execute.assert_called_once()
        row = self.d.detail(key)
        self.assertEqual(row["state"], "failed")
        self.assertNotIn(PRIVATE, json.dumps(row))
        self.assertEqual(row["history"][-1]["kind"], "error")
        return row["history"][-1]["text"]

    def test_core_diagnostics_are_exact_and_use_frozen_effort(self):
        self.assertEqual(self.failed_step(RuntimeError(TIMEOUT), "xhigh"), XHIGH_TIMEOUT)
        self.assertEqual(self.failed_step(RuntimeError(TIMEOUT)), TIMEOUT)
        for error in (
            RuntimeError("Codex 登录已失效。请在本机核对登录状态。"),
            RuntimeError("模型额度或调用频率受限，请稍后再试。"),
            RuntimeError("请核对 Gemini 授权。"),
            RuntimeError("Gemini 调用频率或额度受限。"),
            ValueError("模型步骤格式或授权范围无效。"),
        ):
            with self.subTest(error=error):
                self.assertEqual(self.failed_step(error, "xhigh"), str(error))
        for error in (
            RuntimeError(PRIVATE), ValueError(TIMEOUT + PRIVATE), OSError(PRIVATE),
            OSError(TIMEOUT), model_router.VaultUnavailable(TIMEOUT),
        ):
            with self.subTest(error=error):
                self.assertEqual(self.failed_step(error, "xhigh"), REDACTED)

    def test_core_protection_checks_original_and_expanded_diagnostics_and_fails_closed(self):
        self.d.core_router = Mock()
        self.d.core_router.protect.side_effect = [None, ValueError(PRIVATE)]
        self.assertEqual(self.failed_step(RuntimeError(TIMEOUT), "xhigh"), REDACTED)
        self.d.core_router.protect.assert_called_with(TIMEOUT)

        self.d.core_protect = Mock(side_effect=[None, None, OSError(PRIVATE)])
        self.assertEqual(self.failed_step(RuntimeError(TIMEOUT), "xhigh"), REDACTED)
        self.d.core_protect.assert_called_with(XHIGH_TIMEOUT)
        self.assertEqual(self.d.core_router.protect.call_count, 2)

    def test_guard_revocation_before_first_call_or_after_model_rolls_nothing_forward(
        self,
    ):
        for when in (1, 2):
            calls_before = len(self.calls)
            checks = []

            def guard(card, checks=checks, when=when):
                checks.append(1)
                return PRIVATE if len(checks) == when else ""

            self.d.core_guard = guard
            keys = self.d.submit_core(spec("technical"))
            self.drain()
            self.assertEqual(len(self.calls) - calls_before, when - 1)
            self.assertEqual(
                [self.d.rows[k]["state"] for k in keys],
                ["failed", "blocked", "blocked"],
            )
            self.assertTrue(all(self.d.rows[k]["staleSource"] for k in keys))
            self.assertIsNone(jobs.current(self.d.rows[keys[0]]))
            self.assertNotIn(PRIVATE, json.dumps(self.d.detail(keys[0])))
            with self.assertRaises(ValueError):
                self.act(keys[0], "retry")
        self.assertEqual(self.callbacks, [])

    def test_distill_decision_is_explicit_and_followups_stay_in_the_same_input_cycle(self):
        self.decision = True
        (key,) = self.d.submit_core(spec("distill"))
        self.drain()
        self.assertEqual(self.d.rows[key]["phase"], "manual")
        self.assertEqual(self.d.rows[key]["state"], "review")
        self.assertEqual(self.callbacks, [])
        self.assertTrue(jobs.current(self.d.rows[key])["structured"]["needs_decision"])
        self.act(key, "ask", note="旧版独立追问")
        self.drain()
        self.assertEqual(jobs.current(self.d.rows[key])["version"], 1)
        self.act(key, "return", note="只补本轮证据")
        self.drain()
        self.assertEqual(
            self.calls[-1][2]["相关历史"],
            [
                {"类型": "question", "内容": "旧版独立追问"},
                {"类型": "answer", "内容": "旧问答不得复用"},
            ],
        )
        self.assertEqual(self.calls[-1][2]["最新要求"], "只补本轮证据")
        self.assertEqual(jobs.current(self.d.rows[key])["version"], 2)
        self.act(key, "approve", note="只接受本轮知识稿")
        self.assertEqual(self.d.rows[key]["state"], "approved")
        self.assertEqual(self.callbacks, [])

    def retry_followup(self, decision=False):
        self.decision = decision
        (key,) = self.d.submit_core(spec("distill"))
        self.drain()
        card = self.d.rows[key]
        result = deepcopy(jobs.current(card))
        self.act(key, "ask", note="补查工况")
        search = response(dict(action="search_knowledge", queries=["工况"]))
        with (
            patch.object(self.d, "core_search", return_value=({"cards": [], "notices": []}, [])),
            patch.object(self.d, "execute", side_effect=[search, TimeoutError()]),
        ):
            self.drain()
        self.assertEqual((card["state"], card["mode"]), ("failed", "ask"))
        self.assertEqual(card["agentSeal"], core_jobs.checkpoint(card))
        self.act(key, "retry")
        return key, result

    def test_invalidated_followup_discards_checkpoint_without_invalidating_delivery(self):
        for state in ("done", "review"):
            with self.subTest(state=state):
                key, result = self.retry_followup(decision=state == "review")
                with patch.object(self.d, "core_guard", return_value="暂时未能核实依据"):
                    self.drain()
                card = self.d.rows[key]
                self.assertEqual((card["state"], card["mode"]), (state, "normal"))
                self.assertFalse(card.get("staleSource"))
                self.assertFalse({"agentState", "agentSeal", "pendingChoice"} & card.keys())
                self.assertEqual(jobs.current(card), result)
                self.assertTrue(jobs.accepted(card))
                self.act(key, "approve")
                self.assertEqual(card["state"], "approved")

    def delivered_run(self, decision=False):
        service = core_service.CoreService(self.d)
        self.addCleanup(service.close)
        name = "待复核交付" if decision else "已完成交付"
        pid = service.operate(dict(action="project", requestId=uuid4().hex, name=name, goal="核对工况"))["id"]
        ref = service.operate(dict(action="capture", requestId=uuid4().hex, projectId=pid, state="active",
                                   title="依据", body="室温空载"))
        selected = dict(projectId=pid, flow="technical", task="核对工作范围", include=[ref["id"]], budget=2800)
        with patch.object(jobs.runner, "model_label", return_value="synthetic"):
            run = service.dispatch(dict(action="dispatch", spec=selected, digest=service.preview(selected)["digest"],
                                        requestId=uuid4().hex, confirmed=True))
        replies = [response("合成结果"), response(dict(report="合成复核", fixes=[])), response(final(decision))]
        with patch.object(self.d, "execute", side_effect=replies):
            self.drain()
        self.assertEqual([self.d.rows[k]["state"] for k in run["ids"]],
                         ["done", "done", "review" if decision else "done"])
        return service, pid, ref, run

    def test_added_mandatory_card_allows_followup_and_approval_of_delivered_run(self):
        for state, extra in (("done", dict(kind="rule")), ("review", dict(pinned=True))):
            with self.subTest(state=state):
                service, pid, _, run = self.delivered_run(decision=state == "review")
                key = run["ids"][-1]
                card = self.d.rows[key]
                original = deepcopy(jobs.current(card))
                service.operate(dict(action="capture", requestId=uuid4().hex, projectId=pid,
                                     state="active", title="新约束", body="补充高温条件", **extra))
                self.assertNotEqual(card["coreGuard"], core_service.mandatory(service.view(pid)))
                self.act(key, "ask", note="旧版独立追问")
                self.assertFalse(service.detail(pid, run["id"])["stale"])
                self.drain()
                self.assertEqual((card["state"], card["history"][-1]["kind"]), (state, "answer"))
                self.assertEqual(jobs.current(card), original)
                self.act(key, "approve")
                self.assertEqual(card["state"], "approved")
                self.assertFalse(any(self.d.rows[k].get("staleSource") for k in run["ids"]))
                self.assertFalse(service.detail(pid, run["id"])["stale"])
                self.assertFalse(any(c["stale"] for c in service.view(pid)["cards"]))

    def test_added_mandatory_card_still_blocks_rework(self):
        service, pid, _, run = self.delivered_run()
        service.operate(dict(action="capture", requestId=uuid4().hex, projectId=pid, kind="rule",
                             state="active", title="新约束", body="补充高温条件"))
        key = run["ids"][-1]
        self.act(key, "return", note="修订工作范围")
        # A pending rewrite of the summary must not retroactively block its delivered input.
        upstream = run["ids"][0]
        self.assertFalse(service.guard(core_jobs.metadata(self.d.rows[upstream])))
        self.act(upstream, "ask", note="补充上游条件")
        self.assertFalse(service.guard(core_jobs.metadata(self.d.rows[upstream])))
        self.act(upstream, "stop")
        with patch.object(self.d, "execute") as model:
            self.drain()
            model.assert_not_called()
        self.assertEqual(self.d.rows[key]["state"], "failed")
        self.assertTrue(self.d.rows[key]["staleSource"])

    def test_changed_ref_aborts_only_the_question_and_staleness_comes_from_live_refs(self):
        service, pid, ref, run = self.delivered_run()
        key, *others = run["ids"]
        before = {k: deepcopy(self.d.rows[k]) for k in others}
        self.act(key, "ask", note="补充条件")
        service.operate(dict(action="revise", requestId=uuid4().hex, projectId=pid, id=ref["id"],
                             rev=ref["rev"], body="室温满载", reason="负载调整"))
        with patch.object(self.d, "execute") as model:
            self.drain()
            model.assert_not_called()
        self.assertEqual({k: self.d.rows[k] for k in others}, before)
        self.assertEqual((self.d.rows[key]["state"], self.d.rows[key]["mode"]), ("done", "normal"))
        self.assertFalse(self.d.rows[key].get("staleSource"))
        detail = service.detail(pid, run["id"])
        self.assertTrue(detail["stale"])
        self.assertIn(ref["code"], str(detail["reasons"]))
        drafts = [c for c in service.view(pid)["cards"] if c["origin"] == "worker"]
        self.assertEqual([c["stale"] for c in drafts], [True])

    def test_followup_metadata_includes_stopped_questions_for_both_delivery_states(self):
        for resume in ("done", "review"):
            for state in ("queued", "running", "failed", "stopped"):
                with self.subTest(resume=resume, state=state):
                    row = dict(mode="ask", resume_state=resume, state=state)
                    self.assertTrue(core_jobs.metadata(row)["followup"])
                    self.assertFalse(core_jobs.followup(dict(row, mode="return")))
                    self.assertFalse(core_jobs.followup(dict(row, resume_state="waiting")))
                    self.assertFalse(core_jobs.followup(dict(row, state="done")))

    def test_stopped_followup_retry_preserves_collection_eligibility_after_restart(self):
        for state in ("done", "review"):
            with self.subTest(state=state):
                key, result = self.retry_followup(decision=state == "review")
                self.act(key, "stop")
                self.d.close()
                self.d = self.open()
                card = self.d.rows[key]
                self.assertEqual((card["state"], card["mode"]), (state, "normal"))
                self.assertFalse({"agentState", "agentSeal", "pendingChoice"} & card.keys())
                self.assertEqual(jobs.current(card), result)
                detail = self.d.detail(key)
                self.assertEqual([e["kind"] for e in detail["history"][-2:]], ["question_retry", "stop"])
                self.assertEqual([e["kind"] for e in card["history"][-2:]], ["retry", "stop"])
                if state == "done":
                    self.assertEqual(core_capture._selected(detail, 1), (1, result["text"]))
                else:
                    with self.assertRaisesRegex(ValueError, "只可摘取"):
                        core_capture._selected(detail, 1)

    def test_followup_cap_and_prior_answers_isolated_across_research_rebuild(self):
        keys = self.d.submit_core(spec())
        self.drain()
        key = keys[1]
        for i in range(4):
            self.act(key, "ask", note=f"同一版本问题{i}")
            self.drain()
        data = self.calls[-1][2]
        self.assertEqual(len(data["相关历史"]), 5)
        self.assertEqual(data["相关历史"][-2], {"类型": "question", "内容": "同一版本问题2"})
        self.assertNotIn("同一版本问题3", str(data["相关历史"]))
        self.assertEqual(data["最新要求"], "同一版本问题3")
        self.act(key, "return", note="同一依据修订")
        self.drain()
        self.act(key, "ask", note="沿用上次意见")
        self.drain()
        self.assertEqual(
            self.calls[-1][2]["相关历史"][-1], {"类型": "feedback", "内容": "同一依据修订"}
        )
        self.act(keys[0], "return", note="研究依据修订")
        self.drain()
        self.act(key, "ask", note="仅按新依据答复")
        self.drain()
        data = self.calls[-1][2]
        self.assertEqual(data["输入版本"], {keys[0]: 2})
        self.assertEqual(data["相关历史"], [])
        self.assertNotIn("同一版本问题", str(data))
        self.assertNotIn("同一依据修订", str(data))

    def test_core_followups_bound_text_and_ignore_canceled_or_noncontiguous_events(self):
        versions = {"W-001": 2}
        events = [
            dict(kind="result", source_versions=versions, text="远期"),
            dict(kind="feedback", text="旧意见"),
            dict(kind="assign", source_versions={"W-001": 3}),
            dict(kind="result", source_versions=versions, text="本版"),
            dict(kind="question", text="未完成"),
            dict(kind="stop", discard_question=True),
            dict(kind="question", text="问"),
            dict(kind="answer", text="答" * 4500, proof=PRIVATE),
            dict(kind="feedback", text="退回"),
            dict(kind="assign", source_versions=versions),
        ]
        fields = {"输入版本": versions}
        team._core_followup(dict(mode="return", history=events), fields)
        self.assertEqual(fields["原交付"], "本版")
        self.assertEqual(
            fields["相关历史"],
            [{"类型": "question", "内容": "问"}, {"类型": "answer", "内容": "答" * 1200}],
        )
        with self.assertRaises(ValueError):
            team._core_followup(dict(mode="return", history=events), {"输入版本": {"W-001": 1}})

    def test_one_automatic_pass_then_human_choice_and_old_consent_invalidated(self):
        self.fix = [["W-001"], ["W-001"], []]
        key, gate, summary = self.d.submit_core(spec("technical"))
        self.drain()
        self.assertEqual(len(self.calls), 4)
        self.assertTrue(self.d.rows[gate]["summaryPaused"])
        self.assertIsNone(jobs.current(self.d.rows[summary]))
        self.d.close()
        self.d = self.open()
        self.drain()
        self.assertEqual(len(self.calls), 4)
        with self.assertRaises(ValueError):
            self.act(gate, "continueSummary", confirmed=False)
        self.act(gate, "continueSummary", confirmed=True)
        self.drain()
        self.assertEqual(len(self.calls), 5)
        self.assertTrue(self.d.rows[summary]["open_findings"])
        self.assertEqual(self.d.rows[summary]["state"], "review")
        self.assertTrue(jobs.current(self.d.rows[summary])["structured"]["needs_decision"])
        self.assertEqual(self.callbacks, [])
        for k, op in [(gate, "continueSummary"), (summary, "approve")]:
            with self.assertRaises(ValueError):
                self.act(k, op, confirmed=True)
        self.act(key, "return", note="负责人要求补充证据")
        self.assertNotIn("summaryAuthorization", self.d.rows[gate])
        self.drain()
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(self.d.rows[gate]["cycles"], 1)
        self.assertEqual(self.d.rows[summary]["state"], "done")
        self.assertEqual(jobs.current(self.d.rows[summary])["version"], 2)
        self.assertEqual(self.callbacks, [summary])

    def test_optional_target_preserves_legacy_seals_and_is_frozen_across_the_run(self):
        old = dict(id="W-001", coreFlow="technical", coreRun="R-" + "7" * 32, coreRefs=[])
        # Digest captured before deliveryTarget was introduced.
        legacy = "1d0db20e2885e29ff9bf7535b237f8cd23285888bda5d666e7ecd4b245c8ada7"
        for row in (old, dict(old, coreTarget=None), dict(old, coreTarget="")):
            self.assertEqual(core_jobs.seal(row), legacy)
            self.assertNotIn("coreTarget", core_jobs.metadata(row))
        for flow, target in (("distill", "architecture"), ("distill", "analysis"),
                             ("design", ""), ("technical", None), ("design", "other")):
            with self.subTest(flow=flow, target=target), self.assertRaisesRegex(ValueError, "产出归宿设置无效"):
                self.d.submit_core(dict(spec(flow), deliveryTarget=target))
        request = dict(spec("technical"), deliveryTarget="architecture")
        keys = self.d.submit_core(request)
        self.assertTrue(all(m["coreTarget"] == "architecture" for m in self.d.core_runs(PROJECT)))
        with self.assertRaisesRegex(ValueError, "核心请求已使用"):
            self.d.submit_core(dict(request, deliveryTarget="cards"))
        group = [deepcopy(self.d.rows[k]) for k in keys]
        self.assertTrue(core_jobs.bound(group[0], group, team.ROLES))
        group[1]["coreTarget"] = "cards"
        self.assertNotEqual(group[1]["coreSeal"], core_jobs.seal(group[1]))
        group[1]["coreSeal"] = core_jobs.seal(group[1])
        self.assertFalse(core_jobs.bound(group[0], group, team.ROLES))
        for card in group:
            card["coreTarget"] = ""
            card["coreSeal"] = core_jobs.seal(card)
        self.assertTrue(core_jobs.bound(group[0], group, team.ROLES))

    def test_analysis_graph_runs_two_to_five_steps_and_checks_every_work_version(self):
        for count in range(2, 6):
            with self.subTest(count=count):
                flow = "technical" if count == 2 else "design"
                roles = ["research", *["design", "layout", "architect"][:count - 2], "tech_challenge"]
                ids = self.d.submit_core(dict(spec(flow, roles=roles), deliveryTarget="analysis"))
                group = [self.d.rows[k] for k in ids]
                self.assertEqual([t["phase"] for t in group], ["work"] * (count - 1) + ["check"])
                self.assertEqual([t["deps"] for t in group], [[], *([ids[:1]] * (count - 2)), ids[:-1]])
                self.assertTrue(all(core_jobs.bound(t, group, team.ROLES) for t in group))
                self.drain()
                self.assertTrue(all(t["state"] == "done" and t["attempts"] == 1 for t in group))
                self.assertEqual(group[-1]["reviewedVersions"], dict.fromkeys(ids[:-1], 1))
                self.assertEqual(self.callbacks, [])

        # Re-sealing a wrong edge cannot make a serial design graph valid.
        changed = deepcopy(group)
        changed[-2]["deps"] = ids[:-2]
        changed[-2]["coreSeal"] = core_jobs.seal(changed[-2])
        self.assertFalse(core_jobs.bound(changed[-1], changed, team.ROLES))
        for flow, roles in (
            ("technical", ROLES["technical"]),
            ("technical", ["research", "knowledge"]),
            ("design", ["research", "tech_challenge"]),
            ("design", ["research", "layout", "layout", "tech_challenge"]),
            ("design", ["research", "design", "layout", "architect", "rd_budget", "tech_challenge"]),
        ):
            with self.subTest(flow=flow, roles=roles), self.assertRaises(ValueError):
                self.d.submit_core(dict(spec(flow, roles=roles), deliveryTarget="analysis"))

    def test_analysis_reworks_once_then_keeps_risks_in_final_check_without_summary(self):
        roles = ["feasibility", "design", "tech_challenge"]
        research, design, gate = self.d.submit_core(dict(spec(roles=roles), deliveryTarget="analysis"))
        self.fix = [[research], [design]]
        self.drain()
        check = self.d.rows[gate]
        self.assertEqual([key for key, _, _ in self.calls], [research, design, gate] * 2)
        self.assertEqual(check["cycles"], 1)
        self.assertEqual(check["reviewedVersions"], {research: 2, design: 2})
        self.assertEqual(check["state"], "review")
        self.assertTrue(check["open_findings"])
        self.assertEqual(check["pendingFixes"], {design: "修正 " + design})
        self.assertFalse(check["summaryPaused"])
        self.assertNotIn("summaryAuthorization", check)
        self.assertEqual(check["history"][-1]["kind"], "feedback")
        self.assertIn("专项分析已收尾", check["history"][-1]["text"])
        self.assertEqual(self.callbacks, [])
        with self.assertRaises(ValueError):
            self.act(gate, "continueSummary", confirmed=True)
        for key, rules, _ in self.calls:
            for text in ("通常不超过1100字", "1000 字内", "不超过600字", "aw-cards", "aw-topology"):
                self.assertNotIn(text, rules)
            if key == gate:
                self.assertIn("独立论证与专项分析结论", rules)
                self.assertIn("800～2400", rules)
            else:
                self.assertIn("1500～5000", rules)
        self.act(gate, "ask", note="旧版独立追问")
        self.drain()
        self.assertNotIn("独立论证与专项分析结论", self.calls[-1][1])
        self.assertEqual(check["state"], "review")
        self.assertEqual(jobs.current(check)["version"], 2)

    def test_architecture_auto_summarizes_open_findings_and_notifies_with_actual_decision(self):
        work, gate, summary = self.d.submit_core(dict(spec("technical"), deliveryTarget="architecture"))
        self.fix = [[work], [work]]
        self.drain()
        check, result = self.d.rows[gate], self.d.rows[summary]
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(check["cycles"], 1)
        self.assertFalse(check["summaryPaused"])
        self.assertEqual(check["state"], "done")
        self.assertEqual(check["summaryAuthorization"], 2)
        self.assertIn("自动继续汇总", check["history"][-1]["text"])
        self.assertEqual(result["state"], "review")
        self.assertTrue(result["open_findings"])
        self.assertEqual(result["pendingFixes"], {work: "修正 " + work})
        self.assertEqual(jobs.current(result)["structured"], final(False))
        self.assertEqual(self.callbacks, [summary])
        with self.assertRaisesRegex(ValueError, "未决意见"):
            self.act(summary, "approve")
        for key, rules, _ in self.calls:
            for text in ("1500字以内", "通常不超过1100字", "前置正文合计限", "1000 字内"):
                self.assertNotIn(text, rules)
            if key == work:
                self.assertIn("2000～6000", rules)
            elif key == gate:
                self.assertIn("数学矛盾", rules)
                self.assertIn("fixes = []", rules)
            else:
                self.assertIn("4000～18000", rules)
                self.assertIn("GFM", rules)
                self.assertEqual(rules.count("```aw-topology"), 1)
                self.assertTrue(all(f"## {n}. " in rules for n in range(1, 7)))
        self.decision = True
        self.act(summary, "return", note="补充备选项及取舍")
        self.drain()
        self.assertEqual(jobs.current(self.d.rows[summary])["structured"], final(True))
        self.assertEqual(self.callbacks, [summary, summary])

    def test_cards_pause_on_defects_and_only_request_card_fence_in_final_delivery(self):
        work, gate, summary = self.d.submit_core(dict(spec("technical"), deliveryTarget="cards"))
        self.fix = [[work], [work]]
        self.drain()
        self.assertTrue(self.d.rows[gate]["summaryPaused"])
        self.assertEqual(self.d.rows[gate]["state"], "review")
        self.assertIsNone(jobs.current(self.d.rows[summary]))
        self.assertTrue(all("aw-cards" not in rules for _, rules, _ in self.calls))
        self.act(gate, "continueSummary", confirmed=True)
        self.drain()
        self.assertEqual(self.calls[-1][1].count("```aw-cards"), 1)
        self.assertEqual(self.callbacks, [])
        (manual,) = self.d.submit_core(dict(spec("distill"), deliveryTarget="cards"))
        self.drain()
        self.assertEqual(self.calls[-1][1].count("```aw-cards"), 1)
        self.assertEqual(self.callbacks, [manual])
        self.act(manual, "ask", note="旧版独立追问")
        self.drain()
        self.assertNotIn("aw-cards", self.calls[-1][1])

    def test_submit_core_preserves_long_context_and_rejects_over_budget(self):
        for size in (24000, 32000, 32001):
            with self.subTest(size=size):
                request = spec("distill")
                context = "测" * size
                request["steps"][0].update(context=context, digest=jobs.digest(context))
                if size > 32000:
                    with self.assertRaisesRegex(ValueError, "超出上限"):
                        self.d.submit_core(request)
                    continue
                (key,) = self.d.submit_core(request)
                self.drain()
                self.assertEqual(self.d.rows[key]["state"], "done")
                self.assertEqual(self.calls[-1][2]["指定参考"], context)

    def test_large_inputs_are_never_truncated_and_can_be_repaired(self):
        # Split the aggregate across four real work outputs, each within MAX_DELIVERY.
        request = spec(roles=["research", "architect", "design", "layout", "tech_challenge", "knowledge"])
        *works, gate, summary = self.d.submit_core(dict(request, deliveryTarget="architecture"))
        payload = "X" * (core_jobs.UPSTREAM_LIMIT + 1)
        self.work_outputs = {key: payload[i::len(works)] for i, key in enumerate(works)}
        self.drain()
        self.assertEqual(len(self.calls), len(works))
        self.assertEqual("".join(jobs.body(self.d.rows[k]) for k in works), payload)
        self.assertEqual(self.d.rows[gate]["state"], "failed")
        self.assertIn(str(core_jobs.UPSTREAM_LIMIT), self.d.rows[gate]["history"][-1]["text"])
        self.assertEqual(self.d.rows[summary]["state"], "blocked")
        # Leave exactly enough room for the independent review in the final summary.
        self.work_outputs[works[-1]] = self.work_outputs[works[-1]][:-(1 + len("独立意见"))]
        self.act(works[-1], "return", note="保留关键证据并压缩")
        self.drain()
        self.assertEqual(self.d.rows[summary]["state"], "done")
        self.assertEqual(self.d.rows[gate]["reviewedVersions"], {**dict.fromkeys(works, 1), works[-1]: 2})
        inputs = self.calls[-1][2]["输入工作成果"]
        self.assertEqual(sum(map(len, inputs.values())), core_jobs.UPSTREAM_LIMIT)
        self.assertEqual({k: inputs[k] for k in works}, self.work_outputs)

    def test_idempotency_on_parallel_calls_restart_and_rollback(self):
        request = spec("technical")
        original = deepcopy(request)
        with patch.object(self.d, "_save", side_effect=sqlite3.OperationalError("temporary lock")):
            with self.assertRaises(sqlite3.OperationalError):
                self.d.submit_core(request)
        self.assertFalse(self.d.rows)
        self.assertFalse(self.d._core_groups)
        barrier = threading.Barrier(12, timeout=5)

        def submit(_):
            barrier.wait()
            return self.d.submit_core(request)

        with ThreadPoolExecutor(12) as pool:
            results = list(pool.map(submit, range(12)))
        self.assertTrue(all(ids == results[0] for ids in results))
        self.assertEqual(len(self.d.rows), 3)
        self.assertEqual(request, original)
        self.drain()
        self.assertEqual(len(self.calls), 3)
        self.d.close()
        self.d = self.open()
        self.assertEqual(self.d.submit_core(request), results[0])
        self.drain()
        self.assertEqual(len(self.calls), 3)
        with self.assertRaises(ValueError):
            self.d.submit_core(dict(request, task="修改旧请求"))
        with self.assertRaises(ValueError):
            self.d.submit_core(dict(request, requestId=uuid4().hex))
        with closing(self.d.connect()) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM requests").fetchone()[0], 1)

    def test_forged_inputs_wrong_scope_and_untrusted_actions_are_rejected(self):
        for change in (
            {"goalRev": True},
            {"task": "a" * 4001},
            {"accept": "a" * 1501},
            {"runId": "wrong"},
            {"projectId": ALT.lower()},
            {"guardHash": "wrong"},
            {"previewDigest": ""},
            {"flow": "arbitrary"},
            {"requestId": "not-a-uuid"},
        ):
            with self.assertRaises(ValueError):
                self.d.submit_core(dict(spec(), **change))
        for change in (
            {"worker": "lead"},
            {"worker": "tech_challenge"},
            {"phase": "check"},
            {"refs": [dict(id=ENTRY, rev=True)]},
            {"refs": [dict(id=ENTRY, rev=2)]},
            {"refs": [dict(id=ENTRY, rev=3, projectId=ALT)]},
            {"digest": "a" * 64},
            {"goal": "a" * 4001},
        ):
            item = spec()
            item["steps"][0].update(change)
            with self.assertRaises(ValueError):
                self.d.submit_core(item)
        for roles in (
            ["design", "tech_challenge", "knowledge"],
            ["research", "design", "design", "tech_challenge", "knowledge"],
            ["research", "runtime", "tech_challenge", "knowledge"],
        ):
            with self.assertRaises(ValueError):
                self.d.submit_core(spec(roles=roles))
        self.assertFalse(self.d.rows)
        normal = dict(action="create", workers=["layout"], project="同名项目", goal="其他入口")
        for marker in (
            "coreRun",
            "coreProject",
            "coreContext",
            "guardHash",
            "runId",
            "refs",
            "steps",
        ):
            with self.assertRaises(ValueError):
                self.d.action(dict(normal, **{marker: "fake"}))
        (key,) = self.d.submit_core(spec("distill"))
        self.drain()
        for op in ("create", "delegate"):
            with self.assertRaises(ValueError):
                self.d.action(dict(normal, source=key, action=op))
        different = self.d.submit_core(spec("technical", project=ALT))
        self.drain()
        self.assertEqual([r["id"] for r in self.d.core_runs(PROJECT)], [key])
        self.assertEqual([r["id"] for r in self.d.core_runs(ALT)], different)

    def test_frozen_text_changed_or_guard_crashed_fails_closed(self):
        for case in ("digest", "worker", "guard", "project"):
            request = spec("distill")
            (key,) = self.d.submit_core(request)
            card = self.d.rows[key]
            if case == "digest":
                card["coreContext"] += "changed"
            elif case == "worker":
                card["worker"] = "design"
            elif case == "project":
                card["coreProject"] = ALT
            else:

                def broken(_):
                    raise RuntimeError(PRIVATE)

                self.d.core_guard = broken
            self.drain()
            self.assertEqual(card["state"], "failed")
            self.assertTrue(card["staleSource"])
            self.assertNotIn(PRIVATE, json.dumps(self.d.detail(key)))
        self.assertEqual(self.calls, [])

    def test_old_persisted_jobs_cannot_search_but_can_deliver_with_legacy_schemas(self):
        ids = self.d.submit_core(spec("technical"))
        self.assertTrue(all(self.d.rows[key]["coreExcluded"] == [] for key in ids))
        self.assertIsNot(self.d.rows[ids[0]]["coreExcluded"], self.d.rows[ids[1]]["coreExcluded"])
        self.d.close()
        # V1.0 omitted these fields. Its seal remains valid for delivery from frozen inputs.
        with closing(self.d.connect()) as db, db:
            db.execute("UPDATE jobs SET body=json_remove(body,'$.coreExcluded','$.resolvedModel')")
        self.d = self.open()
        key = ids[0]
        self.act(key, "retry")
        attempt = response(dict(action="search_knowledge", queries=["excluded"]))
        with (
            patch.object(self.d, "execute", return_value=attempt) as model,
            patch.object(self.d, "core_search") as search,
        ):
            self.drain()
            search.assert_not_called()
            prompt, _, _, schema = model.call_args.args
            self.assertNotIn("search_knowledge", prompt)
            self.assertIsNone(schema)
        self.assertEqual(self.d.rows[key]["state"], "failed")
        self.act(key, "retry")
        self.drain()
        self.assertEqual([self.d.rows[k]["state"] for k in ids], ["done"] * 3)
        self.assertTrue(all("coreExcluded" not in self.d.rows[k] for k in ids))
        self.assertTrue(all("search_knowledge" not in x[2]["本轮步骤"]["allowed"] for x in self.calls))

    def test_recovered_attempt_cannot_run_without_knowledge_guard(self):
        request = spec("distill", guarded=False)
        (key,) = self.d.submit_core(request)
        self.d.close()
        self.d = self.open(guard=False)
        self.drain()
        self.assertEqual(self.d.rows[key]["state"], "stopped")
        self.assertEqual(self.d.submit_core(request), [key])
        self.assertEqual(self.calls, [])
        self.act(key, "retry")
        self.drain()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.d.rows[key]["state"], "failed")
        self.assertTrue(self.d.rows[key]["staleSource"])

    def stage(self):
        (key,) = self.d.submit_core(spec("distill"))
        card = self.d.rows[key]
        token = "a" * 24
        self.d.change(lambda: self.d._start(card, token))
        self.d._stage(token, key, dict(response=response(final())))
        return key

    def test_pending_commit_recovered_only_with_matching_guard_without_resending(self):
        key = self.stage()
        self.d.close()
        self.d = self.open(guard=False)
        self.d.core_guard = self.guard
        self.drain()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.d.rows[key]["state"], "done")
        self.assertEqual(self.callbacks, [key])
        self.assertEqual(self.guards[-1]["coreRun"], self.d.rows[key]["coreRun"])
        self.d.close()
        self.d = self.open()
        self.drain()
        self.assertEqual(self.callbacks, [key])

    def test_pending_commit_rejected_on_changed_source(self):
        key = self.stage()
        self.d.close()
        self.d = self.open(guard=False)
        self.d.core_guard = lambda _: "changed"
        self.drain()
        self.assertFalse(self.calls)
        self.assertIsNone(jobs.current(self.d.rows[key]))
        self.assertEqual(self.d.rows[key]["state"], "failed")
        self.assertEqual(self.callbacks, [])

    def test_return_during_parallel_work_discards_completed_old_inflight_answers(self):
        self.hold = {"W-002", "W-003"}
        keys = self.d.submit_core(spec())
        self.until(lambda: (self.d.tick(), self.hold <= {x[0] for x in self.calls})[1])
        self.act(keys[0], "return", note="研究依据需要修正")
        self.assertTrue(all(self.d.rows[key]["state"] == "waiting" for key in keys[1:]))
        self.release.set()
        self.drain()
        for key in keys[1:3]:
            self.assertEqual(
                sum(1 for entry in self.d.rows[key]["history"] if entry["kind"] == "result"),
                1,
            )
            self.assertEqual(jobs.current(self.d.rows[key])["source_versions"], {keys[0]: 2})
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(self.callbacks, [keys[-1]])

    def test_invalidated_during_durable_staging_never_reaches_capture(self):
        stale = []
        original = self.d._stage

        def stage(*args):
            original(*args)
            stale.append(True)

        self.d.core_guard = lambda _: "资料版本改变" if stale else ""
        with patch.object(self.d, "_stage", side_effect=stage):
            (key,) = self.d.submit_core(spec("distill"))
            self.drain()
        self.assertEqual(self.d.rows[key]["state"], "failed")
        self.assertIsNone(jobs.current(self.d.rows[key]))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.callbacks, [])
        self.assertFalse(list(self.d.pending_dir.iterdir()))

    def test_newer_goal_before_decision_prevents_acceptance(self):
        self.decision = True
        (key,) = self.d.submit_core(spec("distill"))
        self.drain()
        self.d.core_guard = lambda _: "目标已有新版"
        with self.assertRaisesRegex(ValueError, "依据"):
            self.act(key, "approve")
        self.assertTrue(self.d.rows[key]["staleSource"])
        self.assertFalse(any(e["kind"] == "approve" for e in self.d.rows[key]["history"]))
        self.assertEqual(self.callbacks, [])

    def test_collection_callback_sees_commit_and_failure_does_not_resend(self):
        observed = []

        def collect(tid):
            with closing(self.d.connect()) as db:
                row = json.loads(db.execute("SELECT body FROM jobs WHERE id=?", (tid,)).fetchone()[0])
            observed.append((tid, row["state"], jobs.current(row)["version"]))
            raise RuntimeError(PRIVATE)

        self.d.core_delivery = collect
        request = spec("technical")
        with self.assertLogs("staff", level="WARNING") as logs:
            ids = self.d.submit_core(request)
            self.drain()
        self.assertNotIn(PRIVATE, str(logs.output))
        self.assertEqual(observed, [(ids[-1], "done", 1)])
        self.assertEqual(self.d.submit_core(request), ids)
        self.drain()
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(self.d._pending)
        self.assertEqual(self.d.rows[ids[-1]]["state"], "done")


class BatchReceipts(unittest.TestCase):
    def setUp(self):
        repo_dir = Path(__file__).resolve().parents[2]
        safe_dir = None if any(p.lower() in sr._BLOCKED for p in repo_dir.parts) else repo_dir
        tmp = tempfile.TemporaryDirectory(prefix="batch-read-", dir=safe_dir)
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name).resolve()
        self.root = folder / "design"
        self.path = self.root / "models" / "typical.lib"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes("第一行\r\n第二行\r\n第三行\r\n".encode("gb18030"))
        (self.root / "logic.v").write_bytes(b"wire enable;\n")
        env = patch.dict(os.environ, LOCALAPPDATA=str(folder / "local"), APPDATA=str(folder / "app"))
        env.start()
        self.addCleanup(env.stop)
        self.grants = sr.authorize([str(self.root), str(self.path.parent)])

    def test_interleaved_ranges_share_one_read_per_unchanged_file_with_independent_receipts(self):
        files = [
            dict(root="R1", path="models/typical.lib", start_line=3, end_line=3),
            dict(root="R1", path="logic.v"),
            dict(root="R2", path="typical.lib", start_line=99),
            dict(root="R2", path="typical.lib", start_line=1, end_line=1),
            dict(root="R1", path=r"models\typical.lib", start_line=2),
        ]
        with (
            patch.object(sr, "_file", wraps=sr._file) as read,
            patch.object(sr, "sha256", wraps=sr.sha256) as hasher,
            patch.object(sr, "_lines", wraps=sr._lines) as decoded,
        ):
            result = sr.read_system_files(self.grants, "read", files=files)
        self.assertEqual((read.call_count, hasher.call_count, decoded.call_count), (2, 2, 2))
        receipts = sr.audit_records(result["audit"])
        self.assertEqual(
            [(r["root"], r["startLine"], r["endLine"], r["status"]) for r in receipts],
            [("R1", 3, 3, "ok"), ("R1", 1, 1, "ok"), ("R2", 0, 0, "denied"),
             ("R2", 1, 1, "ok"), ("R1", 2, 3, "ok")],
        )
        digest = sr.sha256(self.path.read_bytes()).hexdigest()[:12]
        self.assertEqual([receipts[n]["sha256"] for n in (0, 3, 4)], [digest] * 3)
        text = result["text"]
        self.assertLess(text.index("第三行"), text.index("wire enable"))
        self.assertLess(text.index("wire enable"), text.index("第一行"))
        self.assertTrue(text.endswith("第二行\n第三行\n"))
        limited = sr.read_system_files(self.grants, "read", files=files, used=sr.MAX_TOTAL - len(text) + 2)
        self.assertTrue(limited["limited"])
        self.assertEqual(limited["text"], text[:-2])
        self.assertEqual(limited["audit"][-1]["status"], "partial")

    def test_replaced_file_is_screened_again_between_segments(self):
        segment = sr._segment

        def replace_after_first(*args):
            result = segment(*args)
            replacement = self.path.with_name("replacement.lib")
            replacement.write_bytes(b"header\napi_key=never-send\n")
            replacement.replace(self.path)
            return result

        files = [dict(path="models/typical.lib", start_line=i, end_line=i) for i in (1, 2)]
        with patch.object(sr, "_segment", side_effect=replace_after_first):
            result = sr.read_system_files(self.grants, "read", root="R1", files=files)
        self.assertEqual([r["status"] for r in result["audit"]], ["ok", "denied"])
        self.assertIn("第一行", result["text"])
        self.assertNotIn("第二行", result["text"])
        self.assertNotIn("never-send", result["text"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
