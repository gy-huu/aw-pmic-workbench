"""Offline regressions for source revisions and questions invalidated by group rework.

Run with python -B -m unittest discover -s tests -p test_cross_revision.py -v.
Only synthetic Desk instances and a synchronous, event-gated callable are used.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jobs


PROJECT = "合成版本回归"
QUESTION = "仅针对旧汇总的追问_Q_BEFORE_REWORK"
LATE = "不应落库的迟到答复_LATE"
EDIT = "替换先前输入_EDIT_2"


def imported(revision):
    payload = dict(
        schema="aw.department.task.v1", domain="a" * 32, id=17, rev=revision,
        dept="版图", worker="layout", workerName="合成岗位", role="测试", workerRev=1,
        title="合成输入", goal=f"导入修订 {revision}", brief="回归用",
        accept="核对版本", boundary="仅限临时库", version=f"R{revision}",
        stamp="fixture", topic=None, round=None, sourceSeq=None,
    )
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload["sha"] = hashlib.sha256(raw.encode()).hexdigest()
    return dict(action="import", project=PROJECT, confirmed=True, packet=payload)


class CrossRevision(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cross-revision-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sent = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.pause = None
        self.fail_goal = None
        self.stop = None
        self.desks = []
        self.addCleanup(self.finish)
        self.open_desk()

    def open_desk(self):
        self.d = jobs.Desk(self.root, execute=self.stub, enabled=True)
        self.desks.append(self.d)

    def finish(self):
        self.release.set()
        for desk in self.desks:
            desk.close()
        self.until(lambda: all(not d.active for d in self.desks))

    def until(self, predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.004)
        self.fail("synthetic scheduler did not settle")

    def drain(self):
        def idle():
            self.d.tick()
            with self.d.lock:
                return not self.d.active and not self.d._pending and self.d.select() is None
        self.until(idle)

    def stub(self, prompt, _step, stop, _schema):
        packet = json.loads(prompt.split("工作包 JSON\n", 1)[1])
        self.sent.append(packet)
        phase = packet["phase"]
        latest = packet.get("最新要求", "")
        if self.pause and self.pause in (latest, packet["goal"]):
            self.stop = stop
            self.entered.set()
            if not self.release.wait(timeout=10):
                raise RuntimeError("fixture gate timeout")
        if self.fail_goal and self.fail_goal in (latest, packet["goal"]):
            raise RuntimeError("synthetic failure")
        if latest == QUESTION:
            # Deliberately ignore stop and send success after cancellation.
            result = LATE
        elif phase == "plan":
            result = dict(rationale="独立核对", jobs=[
                dict(worker=w, title=w, goal=w, accept="合成验收") for w in ("design", "layout")
            ])
        elif phase == "work":
            result = "changed-work" if latest == EDIT else "first-work"
        elif phase == "check":
            result = dict(report="合成复核", fixes=[])
        else:
            changed = latest == EDIT or "changed-work" in packet["输入工作成果"].values()
            review = phase == "summary" or packet["goal"] == "待决来源"
            result = dict(deliverable="fresh-v2" if changed else "original-v1",
                          needs_decision=review, decision="待决定" if review else "",
                          next_step="核对条件")
        return dict(text=result if isinstance(result, str) else json.dumps(result),
                    engine="synthetic", proof="offline")

    def action(self, key, op, note="合成意见"):
        return self.d.action(dict(id=key, action=op, rev=self.d.detail(key)["rev"], note=note))

    def link(self, source, goal="接续任务", worker="design"):
        return self.d.action(dict(action="create", route="cross-center", project=PROJECT,
                                  workers=[worker], source=source, goal=goal,
                                  sourceRev=self.d.detail(source)["rev"]))[0]

    def original(self, goal="待决来源"):
        key = self.d.action(dict(action="create", project=PROJECT, workers=["research"], goal=goal))[0]
        self.drain()
        self.assertEqual(self.d.detail(key)["state"], "review" if goal == "待决来源" else "done")
        return key

    def linked(self):
        root = self.original()
        child = self.link(root)
        self.drain()
        self.assertEqual(self.d.detail(child)["state"], "done")
        self.assertEqual(self.d.detail(child)["source_version"], 1)
        self.assertIn("original-v1", self.sent[-1]["指定参考"])
        return root, child

    def assert_historical(self, key, source):
        t = self.d.detail(key)
        self.assertEqual(t.get("staleSource"), source, "旧引用未指回原来源")
        self.assertFalse(jobs.accepted(t), "历史卡仍被视为有效交付")
        items = json.loads(self.d.feed("")[1])["tasks"]
        self.assertEqual(next(x for x in items if x["id"] == key).get("staleSource"), source)

    def test_review_then_approval_and_question_do_not_replace_content(self):
        root, child = self.linked()
        original = jobs.current(self.d.detail(root))
        self.action(root, "ask", QUESTION)
        self.drain()
        self.assertEqual(self.d.detail(root)["state"], "review")
        self.assertEqual(jobs.current(self.d.detail(root)), original)
        self.assertEqual(self.d.detail(root)["history"][-1]["kind"], "answer")
        self.action(root, "approve")
        self.assertEqual(self.d.detail(root)["state"], "approved")
        self.assertFalse(self.d.detail(child).get("staleSource"))
        self.action(child, "approve")
        self.assertEqual(self.d.detail(child)["state"], "approved")

    def test_rework_delta_history_restart_and_new_reference(self):
        root, child = self.linked()
        v1 = jobs.current(self.d.detail(child))
        cursor = self.d.feed("")[0]
        self.action(root, "return", EDIT)
        self.drain()
        self.assertEqual(jobs.current(self.d.detail(root))["version"], 2)
        delta = json.loads(self.d.feed(cursor)[1])
        self.assertFalse(delta["full"])
        changed = {x["id"]: x for x in delta["tasks"]}
        self.assertEqual(changed.get(child, {}).get("staleSource"), root, "增量未通知旧接续卡")
        self.assert_historical(child, root)
        self.d.close()
        self.open_desk()
        self.assert_historical(child, root)
        old = self.d.detail(child)
        self.assertEqual(jobs.current(old), v1)
        self.assertEqual(old["source_version"], 1)
        fresh = self.link(root, "引用新修订")
        self.drain()
        self.assertEqual(self.d.detail(fresh)["source_version"], 2)
        self.assertNotIn("original-v1", self.sent[-1]["指定参考"])
        self.assertIn("fresh-v2", self.sent[-1]["指定参考"])
        self.assertFalse(self.d.detail(fresh).get("staleSource"))

    def test_reworked_source_blocks_mutations_and_both_reference_routes(self):
        root, child = self.linked()
        self.action(root, "return", EDIT)
        self.drain()
        # Use the latest row revision: an optimistic revision check alone must not make this pass.
        for op in ("ask", "return", "approve", "create", "delegate"):
            with self.subTest(operation=op):
                before = self.d.detail(child)
                version = self.d.version
                with self.assertRaises(ValueError):
                    if op == "create":
                        self.link(child, "不应派发", "research")
                    elif op == "delegate":
                        self.d.action(dict(action="delegate", project=PROJECT, goal="禁止引用",
                                           source=child, sourceRev=before["rev"]))
                    else:
                        self.action(child, op)
                self.assertEqual(self.d.detail(child), before)
                self.assertEqual(self.d.version, version)

    def test_new_department_packet_retires_old_references_not_new_ones(self):
        root = self.d.action(imported(1))[0]
        self.drain()
        self.action(root, "approve")
        child = self.link(root, worker="research")
        self.drain()
        old_result = jobs.current(self.d.detail(child))
        replacement = self.d.action(imported(2))[0]
        self.drain()
        self.assertEqual(self.d.detail(root)["supersededBy"], replacement)
        self.assertEqual(jobs.current(self.d.detail(child)), old_result)
        self.assert_historical(child, root)
        with self.assertRaises(ValueError):
            self.action(child, "approve")
        fresh = self.link(replacement, worker="research")
        self.drain()
        self.assertFalse(self.d.detail(fresh).get("staleSource"))
        self.assertEqual(self.d.detail(fresh)["state"], "done")

    def test_queued_copy_is_not_dispatched_during_rework(self):
        root = self.original()
        child = self.link(root)
        self.assertEqual(self.d.detail(child)["state"], "queued")
        self.action(root, "return", EDIT)
        self.drain()
        self.assertNotIn(child, [x["id"] for x in self.sent], "旧引用仍被调度")
        self.assert_historical(child, root)

    def test_stale_failed_and_stopped_copies_cannot_retry(self):
        root = self.original()
        self.fail_goal = "模拟执行失败"
        failed = self.link(root, self.fail_goal)
        self.drain()
        self.assertEqual(self.d.detail(failed)["state"], "failed")
        stopped = self.link(root, "模拟排队取消")
        self.action(stopped, "stop")
        self.assertEqual(self.d.detail(stopped)["state"], "stopped")
        self.action(root, "return", EDIT)
        self.drain()
        for key in (failed, stopped):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.action(key, "retry")
                self.assert_historical(key, root)

    def test_late_running_copy_cannot_become_current(self):
        root = self.original()
        self.pause = "来源正在变更"
        child = self.link(root, self.pause)
        self.d.tick()
        self.assertTrue(self.entered.wait(4))
        self.action(root, "return", EDIT)
        self.release.set()
        self.drain()
        self.assert_historical(child, root)
        self.assertFalse(jobs.accepted(self.d.detail(child)))

    def test_transitive_reference_points_at_original_source(self):
        root, child = self.linked()
        leaf = self.link(child, worker="test")
        self.drain()
        self.assertEqual(self.d.detail(leaf)["state"], "done")
        self.action(root, "return", EDIT)
        self.drain()
        self.assert_historical(leaf, root)
        self.assert_historical(child, root)

    def test_delegate_and_all_its_generated_cards_become_historical(self):
        root = self.original()
        group = self.d.action(dict(
            action="delegate", project=PROJECT, source=root, sourceRev=self.d.detail(root)["rev"],
            goal="合成多岗接续", scope=["design", "layout"]
        ))[0]
        self.drain()
        branch = [t for t in self.d.view()["tasks"] if t["group"] == group]
        self.assertEqual(sorted(t["phase"] for t in branch), ["check", "plan", "summary", "work", "work"])
        self.action(root, "return", EDIT)
        self.drain()
        for before in branch:
            with self.subTest(phase=before["phase"], key=before["id"]):
                self.assert_historical(before["id"], root)
                self.assertEqual(jobs.current(self.d.detail(before["id"])), jobs.current(before))

    def test_same_text_does_not_retire_an_unrelated_branch(self):
        root, retired = self.linked()
        other = self.original()
        self.assertNotEqual(root, other)
        kept = self.link(other, "同文独立分支")
        self.drain()
        self.assertEqual(jobs.body(self.d.detail(root)), jobs.body(self.d.detail(other)))
        original = self.d.detail(kept)
        self.action(root, "return", EDIT)
        self.drain()
        self.assert_historical(retired, root)
        self.assertEqual(self.d.detail(kept), original)
        self.assertTrue(jobs.accepted(self.d.detail(kept)))

    def group(self):
        parent = self.d.action(dict(action="delegate", project=PROJECT,
                                    goal="合成协作", scope=["design", "layout"]))[0]
        self.drain()
        group = [t for t in self.d.view()["tasks"] if t["group"] == parent]
        work = next(t["id"] for t in group if t["phase"] == "work" and t["worker"] == "design")
        summary = next(t["id"] for t in group if t["phase"] == "summary")
        self.assertEqual(self.d.detail(summary)["state"], "review")
        self.assertEqual(jobs.current(self.d.detail(summary))["version"], 1)
        return work, summary

    def test_failed_question_keeps_old_version_and_link(self):
        root, child = self.linked()
        original = jobs.current(self.d.detail(root))
        self.fail_goal = QUESTION
        self.action(root, "ask", QUESTION)
        self.drain()
        task = self.d.detail(root)
        self.assertEqual(task["state"], "review")
        self.assertEqual(jobs.current(task), original)
        self.assertEqual(task["history"][-1]["kind"], "error")
        self.assertIn("synthetic failure", task["history"][-1]["text"])
        self.assertFalse(self.d.detail(child).get("staleSource"))
        self.assertTrue(jobs.accepted(self.d.detail(child)))

    def group_rework(self, running):
        work, summary = self.group()
        self.pause = QUESTION
        self.action(summary, "ask", QUESTION)
        if running:
            self.d.tick()
            self.assertTrue(self.entered.wait(4))
        self.assertEqual(self.d.detail(summary)["state"], "running" if running else "queued")
        self.action(work, "return", EDIT)
        if running:
            self.assertTrue(self.stop.is_set(), "运行中旧追问未收到取消信号")
        self.release.set()
        self.drain()
        job = self.d.detail(summary)
        history = job["history"]
        versions = [x for x in history if x["kind"] == "result"]
        self.assertEqual([x["version"] for x in versions], [1, 2])
        self.assertIn("fresh-v2", versions[-1]["text"])
        self.assertFalse(any(x["kind"] == "answer" for x in history), "迟到答复被接收")
        self.assertNotIn(LATE, str(history))
        prompts = [p for p in self.sent if p["id"] == summary]
        self.assertEqual(len(prompts), 3 if running else 2, "旧排队追问不应调用替身")
        self.assertEqual(prompts[-1]["输入工作成果"][work], "changed-work")
        if running:
            self.assertEqual(prompts[1]["最新要求"], QUESTION)
        with self.subTest(check="new_prompt"):
            self.assertNotIn(QUESTION, json.dumps(prompts[-1], ensure_ascii=False),
                             "已作废追问仍进入 V2 实际工作包")
            self.assertNotIn(LATE, str(prompts[-1]))
        with self.subTest(check="old_trace"):
            questions = [e for e in history if e["kind"] == "question" and e["text"] == QUESTION]
            self.assertEqual([q["version"] for q in questions], [1])
            a, b = history.index(questions[0]), history.index(versions[-1])
            stops = [e for e in history[a+1:b] if e["kind"] == "stop"]
            self.assertEqual([e["version"] for e in stops], [1], "旧追问缺少 V1 stop 记录")
            self.assertTrue(any(e["kind"] == "feedback" and e.get("from_id") == work for e in history))
        self.d.close()
        self.open_desk()
        self.assertEqual(self.d.detail(summary)["history"], history)
        # Removing an invalidated V1 question must not also swallow a valid V2 question.
        fresh = "仅针对当前汇总的追问_Q_AFTER_REWORK"
        self.action(summary, "ask", fresh)
        self.drain()
        current = self.d.detail(summary)
        self.assertEqual(self.sent[-1]["最新要求"], fresh)
        self.assertIn("fresh-v2", self.sent[-1]["原交付"])
        self.assertNotIn(QUESTION, str(self.sent[-1]))
        self.assertEqual(current["history"][-1]["kind"], "answer")
        self.assertEqual(current["history"][-1]["version"], 2)
        self.assertEqual(jobs.current(current), versions[-1])

    def rework_after_interruption(self, interrupted):
        # The question has already left ask mode BEFORE the upstream return.
        # A stop/error must remain readable even when it no longer belongs in the prompt.
        work, summary = self.group()
        before = jobs.current(self.d.detail(summary))
        self.action(summary, "ask", QUESTION)
        if interrupted == "stop":
            self.action(summary, "stop")
        else:
            self.fail_goal = QUESTION
            self.drain()
        old = self.d.detail(summary)
        self.assertEqual(old["history"][-1]["kind"], interrupted)
        self.assertEqual(old["state"], "review")
        self.assertEqual(jobs.current(old), before)
        self.action(work, "return", EDIT)
        self.drain()
        new = self.d.detail(summary)
        self.assertEqual(jobs.current(new)["version"], 2)
        past = [(e["kind"], e["version"]) for e in new["history"]
                if e["kind"] in ("question", interrupted)]
        self.assertIn(("question", 1), past)
        self.assertIn((interrupted, 1), past)
        packet = [p for p in self.sent if p["id"] == summary][-1]
        self.assertEqual(packet["输入工作成果"][work], "changed-work")
        leaked = [field for field, value in packet.items() if QUESTION in str(value)]
        self.assertEqual(leaked, [], f"V1 追问已{interrupted}，仍进入 V2 工作包字段 {leaked}")

    def test_stopped_question_not_replayed_on_later_rework(self):
        self.rework_after_interruption("stop")

    def test_failed_question_not_replayed_on_later_rework(self):
        self.rework_after_interruption("error")

    def test_queued_question_is_voided_on_group_rework(self):
        self.group_rework(False)

    def test_running_question_and_late_answer_are_voided_on_group_rework(self):
        self.group_rework(True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
