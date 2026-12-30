"""Offline scheduler checks. Uses isolated SQLite files and a fake executor only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jobs


def packet(revision, domain="1" * 32):
    """Synthesize an offline department package with a valid binding."""
    body = dict(
        schema="aw.department.task.v1",
        id=1,
        domain=domain,
        dept="版图",
        worker="layout",
        workerName="临时工位",
        role="测试",
        brief="临时",
        title="隔离检查",
        goal="目标 " + str(revision),
        accept="只验数据",
        boundary="仅限临时库",
        version=f"R{revision}",
        stamp="fixture",
        rev=revision,
        workerRev=1,
        topic=None,
        round=None,
        sourceSeq=None,
    )
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    body["sha"] = hashlib.sha256(raw).hexdigest()
    return dict(action="import", packet=body, confirmed=True, project="隔离")


class Reliability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="staff-isolated-")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.started = threading.Event()
        self.unblock = threading.Event()
        self.unblock.set()
        self.calls = []
        self.stops = []
        self.desks = []
        self.addCleanup(self.clean)
        self.desk = self.open_desk()
        self.request = dict(
            action="create",
            project="隔离",
            workers=["layout"],
            title="事务回归",
            goal="核对输入",
            requestId="a" * 32,
        )

    def open_desk(self):
        desk = jobs.Desk(self.path, execute=self.fake, enabled=True)
        self.desks.append(desk)
        return desk

    def clean(self):
        self.unblock.set()
        for desk in self.desks:
            desk.close()
        self.until(lambda: all(not d.active for d in self.desks))

    def fake(self, prompt, on_event, stop, schema):
        info = json.loads(prompt.split("工作包 JSON\n", 1)[1])
        self.calls.append(info["id"])
        self.stops.append(stop)
        self.started.set()
        if not self.unblock.wait(timeout=5):
            raise TimeoutError("fixture")
        # Intentionally returns success even when stopped. Late results must be discarded.
        output = dict(deliverable="测试文件", needs_decision=False, decision="", next_step="已完成")
        return dict(text=json.dumps(output), proof="synthetic", engine="offline fixture")

    def until(self, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.005)
        self.fail("isolated worker did not settle")

    def act(self, key, op, rev=None):
        version = self.desk.detail(key)["rev"] if rev is None else rev
        return self.desk.action(dict(action=op, rev=version, id=key, note="人工核对"))

    def execute_one(self):
        self.desk.tick()
        self.until(lambda: not self.desk.active)

    def test_24_submissions_and_retry_after_restart(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(self.desk.action, [self.request] * 24))
        self.assertEqual(len({i[0] for i in ids}), 1)
        self.assertEqual((len(self.desk.rows), self.desk.version), (1, 1))
        self.desk.close()
        self.desk = self.open_desk()
        self.assertEqual(self.desk.action(self.request), ids[0])
        with self.assertRaises(ValueError):
            self.desk.action(dict(self.request, goal="改过的目标"))
        self.execute_one()
        self.assertEqual(self.desk.detail(ids[0][0])["state"], "stopped")
        self.assertFalse(self.calls)

    def test_uncommitted_stop_cannot_cancel_and_late_success_cannot_overwrite(self):
        self.unblock.clear()
        k = self.desk.action(self.request)[0]
        self.desk.tick()
        self.assertTrue(self.started.wait(2))
        before = self.desk.detail(k)
        with closing(sqlite3.connect(self.desk.db)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.act(k, "stop")
            self.assertEqual(self.desk.detail(k), before)
            self.assertFalse(self.stops[0].is_set())
            lock.rollback()
        self.act(k, "stop", before["rev"])
        self.assertTrue(self.stops[0].is_set())
        self.unblock.set()
        self.until(lambda: not self.desk.active)
        self.assertEqual(self.desk.detail(k)["state"], "stopped")
        self.assertIsNone(jobs.current(self.desk.detail(k)))
        self.assertEqual(self.calls, [k])

    def test_outbox_restart_twice_no_duplicate_generation(self):
        self.unblock.clear()
        k = self.desk.action(self.request)[0]
        self.desk.tick()
        self.assertTrue(self.started.wait(2))
        with closing(sqlite3.connect(self.desk.db)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            self.unblock.set()
            self.until(lambda: not self.desk.active)
            self.assertIn(k, self.desk._pending)
            self.assertEqual(len(list(self.desk.pending_dir.glob("*.json"))), 1)
            self.assertEqual(self.desk.detail(k)["state"], "running")
            lock.rollback()
        for _ in range(2):
            self.desk.close()
            self.desk = self.open_desk()
            self.execute_one()
            task = self.desk.detail(k)
            self.assertEqual(task["state"], "done")
            self.assertEqual(jobs.current(task)["version"], 1)
            self.assertEqual(self.calls, [k])
            self.assertEqual(list(self.desk.pending_dir.glob("*.json")), [])

    def test_approval_and_return_require_distinct_versions(self):
        k = self.desk.action(self.request)[0]
        self.execute_one()
        rev = self.desk.detail(k)["rev"]
        gate = threading.Barrier(2)

        def try_review(op):
            gate.wait(timeout=3)
            try:
                self.act(k, op, rev)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(try_review, ("approve", "return")))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertEqual(self.desk.detail(k)["rev"], rev + 1)
        self.assertIn(self.desk.detail(k)["state"], ("approved", "queued"))
        self.assertEqual(self.calls, [k])

    def test_import_supersedes_complete_work_and_preserves_read_only_history(self):
        a = self.desk.action(packet(1))[0]
        self.execute_one()
        old = jobs.current(self.desk.detail(a))
        b = self.desk.action(packet(2))[0]
        self.execute_one()
        self.desk.close()
        self.desk = self.open_desk()
        old_card = self.desk.detail(a)
        self.assertEqual(old_card["supersededBy"], b)
        self.assertEqual(jobs.current(old_card), old)
        self.assertFalse(jobs.accepted(old_card))
        summary = json.loads(self.desk.feed("")[1])
        self.assertEqual(next(x for x in summary["tasks"] if x["id"] == a)["supersededBy"], b)
        for cmd in ("approve", "ask", "return", "retry"):
            with self.assertRaises(ValueError, msg=cmd):
                self.act(a, cmd)
        with self.assertRaises(ValueError):
            self.desk.result_packet(a, old_card["rev"])
        with self.assertRaises(ValueError):
            self.desk.action(dict(self.request, source=a, sourceRev=old_card["rev"]))
        for old_revision in (1, 2):
            with self.assertRaises(ValueError):
                self.desk.action(packet(old_revision))
        self.assertEqual(self.desk.result_packet(b, self.desk.detail(b)["rev"])["rev"], 2)
        self.assertEqual(self.desk.detail(a), old_card)
        self.assertEqual(self.calls, [a, b])

    def test_stopped_superseded_job_cannot_requeue(self):
        a = self.desk.action(packet(1))[0]
        self.act(a, "stop")
        b = self.desk.action(packet(2))[0]
        self.assertEqual(self.desk.detail(a)["supersededBy"], b)
        with self.assertRaises(ValueError):
            self.act(a, "retry")
        self.execute_one()
        self.execute_one()
        self.assertEqual(self.calls, [b])

    def test_supersession_is_atomic_and_separate_by_domain(self):
        a = self.desk.action(packet(1))[0]
        with self.assertRaises(ValueError):
            self.desk.action(packet(2))
        self.execute_one()
        before = self.desk.detail(a)
        with closing(sqlite3.connect(self.desk.db)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.desk.action(packet(2))
            lock.rollback()
        self.assertEqual(self.desk.detail(a), before)
        self.assertEqual(len(self.desk.rows), 1)
        other = self.desk.action(packet(2, domain="2" * 32))[0]
        self.assertNotIn("supersededBy", self.desk.detail(a))
        self.execute_one()
        b = self.desk.action(packet(2))[0]
        self.assertEqual(self.desk.detail(a)["supersededBy"], b)
        self.assertNotIn("supersededBy", self.desk.detail(other))
        self.execute_one()
        self.assertEqual(self.calls, [a, other, b])

    def ready_for_question(self, decision=True):
        def first(*args):
            out = self.fake(*args)
            message = json.loads(out["text"])
            message.update(needs_decision=decision, decision="选择接口版本" if decision else "")
            out["text"] = json.dumps(message)
            return out

        self.desk.execute = first
        k = self.desk.action(self.request)[0]
        self.execute_one()
        self.desk.execute = self.fake
        job = self.desk.detail(k)
        self.assertEqual(job["state"], "review" if decision else "done")
        self.started.clear()
        return k, job

    def confirm_preserved(self, k, original, kind):
        job = self.desk.detail(k)
        self.assertEqual(job["state"], original["state"])
        self.assertEqual(job["mode"], "normal")
        self.assertEqual(jobs.current(job), jobs.current(original))
        self.assertEqual(job["history"][-1]["kind"], kind)
        self.assertTrue(job["history"][-1]["text"].startswith("追问未完成，保留原版。"))
        self.assertEqual(sum(e["kind"] == "result" for e in job["history"]), 1)
        with self.assertRaises(ValueError):
            self.act(k, "retry")
        # A dialog opened before the interruption may not approve a newer revision.
        with self.assertRaises(ValueError):
            self.act(k, "approve", original["rev"])

    def test_failed_question_keeps_review_and_accepts_only_explicit_new_question(self):
        k, original = self.ready_for_question()

        def unavailable(*_args):
            raise RuntimeError("临时故障")

        self.desk.execute = unavailable
        self.act(k, "ask")
        self.execute_one()
        self.confirm_preserved(k, original, "error")
        self.assertIn("临时故障", self.desk.detail(k)["history"][-1]["text"])

        def answer(prompt, *_args):
            self.assertIn("第二个问题", prompt)
            return dict(text="第二个问题的补充说明", engine="offline fixture", proof="synthetic")

        self.desk.execute = answer
        self.desk.action(dict(action="ask", id=k, rev=self.desk.detail(k)["rev"], note="第二个问题"))
        self.execute_one()
        after = self.desk.detail(k)
        self.assertEqual(after["history"][-1]["kind"], "answer")
        self.assertEqual(after["state"], "review")
        self.assertEqual(jobs.current(after), jobs.current(original))
        self.act(k, "approve")
        self.assertEqual(self.desk.detail(k)["state"], "approved")

    def test_cancel_question_while_running_preserves_decision_and_drops_late_reply(self):
        k, original = self.ready_for_question()
        self.unblock.clear()
        self.act(k, "ask")
        self.desk.tick()
        self.assertTrue(self.started.wait(timeout=2))
        self.act(k, "stop")
        self.assertTrue(self.stops[-1].is_set())
        self.unblock.set()
        self.until(lambda: not self.desk.active)
        self.confirm_preserved(k, original, "stop")
        self.act(k, "approve")
        self.assertEqual(self.desk.detail(k)["state"], "approved")

    def test_cancel_queued_question_keeps_routine_delivery_without_new_charge(self):
        k, original = self.ready_for_question(False)
        self.act(k, "ask")
        self.act(k, "stop")
        self.execute_one()
        self.confirm_preserved(k, original, "stop")
        self.assertEqual(self.calls, [k])

    def test_restart_with_queued_question_keeps_human_decision(self):
        k, original = self.ready_for_question()
        self.act(k, "ask")
        self.desk.close()
        self.desk = self.open_desk()
        self.execute_one()
        self.confirm_preserved(k, original, "error")
        self.assertEqual(self.calls, [k])
        self.act(k, "approve")
        self.assertEqual(self.desk.detail(k)["state"], "approved")

    def test_restart_with_running_question_retains_old_result(self):
        k, original = self.ready_for_question(False)
        self.act(k, "ask")
        # Persist just the assignment event to imitate a crash before any reply.
        self.desk.change(lambda: self.desk._start(self.desk.rows[k], "1" * 24))
        self.desk.close()
        self.desk = self.open_desk()
        self.execute_one()
        self.confirm_preserved(k, original, "error")
        self.assertEqual(self.calls, [k])

    def test_failed_return_still_requires_retry_not_inherited_approval(self):
        k, original = self.ready_for_question()

        def unavailable(*_args):
            raise RuntimeError("临时故障")

        self.desk.execute = unavailable
        self.act(k, "return")
        self.execute_one()
        task = self.desk.detail(k)
        self.assertEqual(task["state"], "failed")
        self.assertEqual(jobs.current(task), jobs.current(original))
        with self.assertRaises(ValueError):
            self.act(k, "approve")

    def test_second_review_with_findings_forces_human_decision(self):
        def orchestrated(prompt, *_args):
            job = json.loads(prompt.split("工作包 JSON\n", 1)[1])
            phase = job["phase"]
            self.calls.append(phase)
            if phase == "plan":
                response = dict(
                    rationale="清单",
                    jobs=[
                        dict(worker="layout", title="版图", goal="核对", accept="查依据"),
                        dict(worker="design", title="电路", goal="计算", accept="查方法"),
                    ],
                )
            elif phase == "work":
                response = "本岗位提交"
            elif phase == "check":
                first = min(job["输入工作成果"])
                response = dict(report="仍需复验", fixes=[dict(task=first, reason="保留风险")])
            else:
                response = dict(deliverable="汇总", needs_decision=False, decision="", next_step="未决")
            text = response if isinstance(response, str) else json.dumps(response)
            return dict(text=text, engine="offline fixture", proof="synthetic")

        self.desk.execute = orchestrated
        self.desk.action(dict(action="delegate", goal="复核", scope=["layout", "design"]))
        for _ in range(10):
            self.execute_one()
            if not self.desk.select():
                break
        self.assertEqual(self.calls.count("check"), 2)
        self.assertEqual(self.calls.count("work"), 3)
        self.assertEqual(self.calls.count("summary"), 0)
        members = {j["phase"]: j for j in self.desk.view()["tasks"]}
        self.assertTrue(members["check"]["open_findings"])
        self.assertEqual(members["check"]["cycles"], 1)
        check = members["check"]
        self.assertTrue(check["summaryPaused"])
        self.assertEqual(check["state"], "review")
        self.assertEqual(members["summary"]["state"], "waiting")
        self.assertEqual(members["summary"]["attempts"], 0)
        with self.assertRaises(ValueError):
            self.act(check["id"], "approve")
        with self.assertRaises(ValueError):
            self.act(check["id"], "continueSummary")
        self.desk.close()
        self.desk = self.open_desk()
        self.desk.execute = orchestrated
        self.execute_one()
        self.assertEqual(self.calls.count("summary"), 0)
        command = dict(action="continueSummary", id=check["id"], rev=check["rev"],
                       confirmed=True, requestId="3"*32)
        released = self.desk.action(command)
        self.assertEqual(self.desk.action(command), released)
        self.execute_one()
        self.assertEqual(self.calls.count("summary"), 1)
        final = self.desk.detail(members["summary"]["id"])
        self.assertEqual(final["state"], "review")
        self.assertTrue(final["open_findings"])
        self.assertIn("保留风险", jobs.current(final)["text"])
        self.assertIn("不能作为工程签核", jobs.current(final)["text"])
        self.assertFalse(any(e["kind"] == "approve" for e in final["history"]))
        self.desk.close()
        self.desk = self.open_desk()
        self.execute_one()
        self.assertEqual(self.desk.detail(final["id"])["state"], "review")
        self.assertEqual(len(self.calls), 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
