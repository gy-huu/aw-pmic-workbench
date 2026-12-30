"""Offline opt-in engineering reports. Temporary ledger and synthetic model replies only."""

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import calc_verify
import jobs
import server

EXCERPT = "   合成摘录 PRIVATE_SOURCE_61AF\r\n保持换行与前后空格 \t\n"
SHA = hashlib.sha256(EXCERPT.encode("utf-8")).hexdigest()
FENCE = chr(96) * 3


def evidence(**changes):
    return dict(dict(text=EXCERPT, label="合成摘录", version="SYN-1", confirmed=True), **changes)


def row(label="输出", claimed="4", **changes):
    return dict(dict(label=label, expression="2+2", claimed=claimed, unit="V", tolerance="0"), **changes)


def table(*rows, delimiter=FENCE):
    return (
        "仅用于隔离检查\n" + delimiter + "aw-calc\n" + json.dumps(rows, ensure_ascii=False) + "\n" + delimiter
    )


def final(body):
    return dict(deliverable=body, needs_decision=False, decision="", next_step="保留核对记录")


def response(result):
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return dict(text=text, engine="synthetic", proof="local fixture")


def authorized_import():
    # The fixture is a self-contained department task. No data is read from team services.
    data = dict(
        schema="aw.department.task.v1",
        domain="7" * 32,
        id=1,
        rev=1,
        dept="电路",
        worker="design",
        workerRev=1,
        workerName="本部主岗",
        role="核对",
        brief="本部模拟",
        goal="仅检查交接",
        accept="核对回执",
        title="合成部门任务",
        boundary="只接收本次工作",
        version="",
        stamp="",
        topic=None,
        round=None,
        sourceSeq=None,
        collaborators=[dict(id="rd_interface", rev=1), dict(id="rd_budget", rev=1)],
    )
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return dict(
        action="import",
        packet=dict(data, sha=hashlib.sha256(raw).hexdigest()),
        confirmed=True,
        collaborate=True,
        scope=["design", "rd_interface", "rd_budget"],
    )


class EngineeringReport(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.path = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-engineering-report-")))
        self.no_model = stack.enter_context(
            patch.object(jobs.runner, "run", side_effect=AssertionError("offline"))
        )
        stack.enter_context(
            patch.object(
                jobs.runner,
                "model_status",
                lambda enabled, warning="": dict(enabled=enabled, model="offline", warning=warning),
            )
        )
        self.answers = []
        self.calls = []
        self.held = threading.Event()
        self.resume = threading.Event()
        self.pause = False
        self.malformed = False
        self.d = self.open()
        stack.callback(self.cleanup)

    def open(self):
        return jobs.Desk(self.path, execute=self.fake, enabled=True, limit=1)

    def cleanup(self):
        self.resume.set()
        self.d.close()
        self.wait()
        self.no_model.assert_not_called()

    def restart(self):
        self.assertFalse(self.d.active)
        self.d.close()
        self.d = self.open()

    def wait(self):
        until = time.monotonic() + 4
        while time.monotonic() < until:
            with self.d.lock:
                if not self.d.active:
                    return
            time.sleep(0.003)
        self.fail("synthetic execution did not finish")

    def drain(self):
        for _ in range(20):
            self.d.tick()
            self.wait()
            with self.d.lock:
                if not self.d.select() and not self.d._pending:
                    return
        self.fail("unexpected repetition")

    def fake(self, prompt, _step, _stop, schema):
        instructions, serialized = prompt.split("工作包 JSON\n", 1)
        data = json.loads(serialized)
        self.calls.append((data["phase"], data, instructions))
        if self.pause:
            self.held.set()
            if not self.resume.wait(4):
                raise TimeoutError("fixture gate")
        phase = data["phase"]
        if self.malformed:
            return response({"unexpected": True})
        if phase == "plan":
            seats = schema["properties"]["jobs"]["items"]["properties"]["worker"]["enum"]
            return response(
                dict(
                    rationale="本轮分工",
                    jobs=[dict(worker=k, title=k, goal="核对输入", accept="核对结果") for k in seats],
                )
            )
        if phase == "check":
            # Deliberately miss the discrepancy. The scheduler must add its own finding.
            return response(dict(report="本轮无遗漏", fixes=[]))
        if schema is None and phase == "manual":
            return response("追问说明，未修改交付")
        answer = self.answers.pop(0) if self.answers else "合成的定性结论"
        return response(answer if phase == "work" else final(answer))

    def start(self, group=False, **changes):
        action = (
            dict(action="delegate", scope=["design"]) if group else dict(action="create", workers=["design"])
        )
        return self.d.action(
            dict(
                dict(
                    action,
                    goal="本机合成核对",
                    project="隔离",
                    reportMode="engineering",
                    requestId=uuid4().hex,
                ),
                **changes,
            )
        )[0]

    def operate(self, key, op, **kwargs):
        return self.d.action(
            dict(dict(id=key, rev=self.d.detail(key)["rev"], action=op, requestId=uuid4().hex), **kwargs)
        )

    def revise(self, key, body):
        self.answers.append(body)
        self.operate(key, "return", note="请按原条件逐项更正，保留计算行和名称")
        self.drain()
        return self.d.detail(key)

    def phases(self, key):
        return {t["phase"]: self.d.detail(t["id"]) for t in self.d.members(self.d.rows[key])}

    def assert_blocked(self, t):
        before = self.d.version
        with self.assertRaises(ValueError):
            self.operate(t["id"], "approve")
        with self.assertRaises(ValueError):
            server.handoff(self.d, t["id"], str(t["rev"]))
        with self.assertRaises(ValueError):
            self.start(source=t["id"], sourceRev=t["rev"], goal="禁止引用未决版本")
        self.assertEqual(self.d.version, before)

    def assert_clear(self, t):
        self.assertFalse(t.get("mathPending"))
        self.assertEqual(t["state"], "done")
        self.operate(t["id"], "approve")
        approved = self.d.detail(t["id"])
        raw, _ = server.handoff(self.d, t["id"], str(approved["rev"]))
        self.assertIn(jobs.digest(jobs.body(approved)), raw.decode())
        self.assertNotIn("PRIVATE_SOURCE_61AF", raw.decode())

    def test_default_and_explicit_standard_only_evaluate_selected_reports(self):
        self.answers = [table(row(claimed="5"))] * 3
        template = dict(action="create", workers=["design"], goal="标准报告")
        for d in (template, dict(template, reportMode="standard")):
            key = self.d.action(d)[0]
            self.drain()
            self.assertNotIn("工程详表", self.calls[-1][2])
            self.assertNotIn("checks", jobs.current(self.d.detail(key)))
            self.assertFalse(self.d.detail(key).get("mathPending"))
        key = self.start()
        self.drain()
        card = self.d.detail(key)
        self.assertIn("工程详表", self.calls[-1][2])
        self.assertEqual(jobs.current(card)["checks"][0]["status"], "mismatch")
        self.assertTrue(card["mathPending"])
        self.assert_blocked(card)

    def test_reject_invalid_selection_and_unconfirmed_extra_evidence(self):
        bad = [
            dict(reportMode=True),
            dict(reportMode="automatic"),
            dict(reportMode="standard", evidence=evidence()),
        ]
        bad.extend(
            dict(evidence=v)
            for v in (
                "file",
                {},
                evidence(confirmed=False),
                evidence(confirmed=1),
                evidence(text=" \n"),
                evidence(text="X" * 12001),
                evidence(text="X\0"),
                evidence(version=""),
                evidence(label=""),
                evidence(path="not-allowed"),
            )
        )
        for values in bad:
            with self.assertRaises(ValueError):
                self.start(**values)
        self.assertFalse(self.d.rows)
        self.assertFalse(self.calls)

    def test_exact_frozen_excerpt_shared_in_group_not_in_summary_stream(self):
        raw = evidence()
        key = self.start(group=True, evidence=raw)
        raw["text"] = "后续编辑不能改变已派发内容"
        cursor, start = self.d.feed()
        self.drain()
        _, delta = self.d.feed(cursor)
        for stream in (start, delta, self.d.feed()[1]):
            self.assertNotIn(b"PRIVATE_SOURCE_61AF", stream)
            self.assertNotIn(b"frozenExcerpt", stream)
            self.assertNotIn(b'"checks"', stream)
        self.assertEqual([p for p, _, _ in self.calls], ["plan", "work", "check", "summary"])
        group = self.d.members(self.d.rows[key])
        self.assertEqual(sum("frozenExcerpt" in t for t in group), 1)
        self.assertEqual(self.d.rows[key]["frozenExcerpt"], EXCERPT)
        for phase, info, prompt in self.calls:
            card = self.d.detail(info["id"])
            self.assertEqual(card["reportMode"], "engineering")
            self.assertEqual(card["sourceDigest"], SHA)
            self.assertEqual(info["受控摘录指纹"], SHA)
            self.assertEqual((card["evidenceLabel"], card["evidenceVersion"]), ("合成摘录", "SYN-1"))
            self.assertNotIn("frozenExcerpt", card)
            self.assertNotIn("PRIVATE_SOURCE_61AF", json.dumps(card))
            ref = json.loads(info["指定参考"].split("只读资料摘录\n", 1)[1])
            self.assertEqual(ref, dict(text=EXCERPT, label="合成摘录", version="SYN-1"))
            if phase in ("summary", "work"):
                self.assertIn("工程详表", prompt)
                self.assertIn("aw-calc", prompt)
            if phase == "check":
                self.assertIn("算术", prompt)
        self.assertNotIn("PRIVATE_SOURCE_61AF", json.dumps(self.d.view()))
        self.restart()
        self.assertEqual(self.d.rows[key]["frozenExcerpt"], EXCERPT)
        unrelated = self.start(goal="单独的新任务")
        self.drain()
        self.assertNotIn("sourceDigest", self.d.detail(unrelated))
        self.assertNotIn("PRIVATE_SOURCE_61AF", self.calls[-1][1]["指定参考"])

    def test_changed_excerpt_stops_before_dispatch_without_resubmission(self):
        key = self.start(group=True, evidence=evidence())
        self.d.tick()
        self.wait()
        self.assertEqual(len(self.calls), 1)
        self.d.rows[key]["frozenExcerpt"] = "模拟内容变化"
        self.drain()
        group = self.phases(key)
        self.assertEqual(group["work"]["state"], "failed")
        self.assertEqual(group["summary"]["state"], "blocked")
        self.assertNotIn("模拟内容变化", str(group))
        self.assertEqual(len(self.calls), 1)

    def test_bad_structured_response_stays_failed_without_creating_children(self):
        self.malformed = True
        key = self.start(group=True, evidence=evidence())
        self.drain()
        self.assertEqual(self.d.detail(key)["state"], "failed")
        self.assertFalse(self.d._pending)
        self.assertEqual(len(self.d.rows), 1)
        self.assertEqual(len(self.calls), 1)

    def test_invalid_blocks_and_invalid_numeric_values_are_not_accepted(self):
        invalid = (
            "~~~aw-calc\n[{\n~~~",
            "~~~aw-calc\n[]\n~~~",
            "~~~aw-calc\n[" + json.dumps(row()) + "]",
            table(row()) + "\n" + table(row()),
            table(row(claimed="NaN")),
            table(row(expression="3 / 0")),
            table(row(claimed=True)),
            table(row(tolerance="-1")),
            table(*[row(str(i)) for i in range(33)]),
            table(row()).replace('"claimed":', '"claimed":"4","claimed":', 1),
        )
        for n, body in enumerate(invalid):
            self.answers = [body]
            k = self.start(goal=f"无效样例{n}")
            self.drain()
            card = self.d.detail(k)
            self.assertTrue(card.get("mathPending"))
            self.assertEqual(jobs.current(card)["checks"][0]["status"], "invalid")
            self.assert_blocked(card)
        self.assertEqual(len(self.calls), len(invalid))

    def test_missing_failed_rows_do_not_silently_become_clean(self):
        failed = table(row("甲", "9"), row("乙", "8"), row("丙", "4"))
        for idx, replacement in enumerate(
            ("保留错误结论但删除原算式", table(row("甲")), table(row("同义替换")))
        ):
            self.answers = [failed]
            k = self.start(goal=f"跟踪原行{idx}")
            self.drain()
            v1 = self.d.detail(k)
            first = jobs.current(v1)
            self.assertEqual([x["status"] for x in first["checks"]], ["mismatch", "mismatch", "pass"])
            self.assert_blocked(v1)
            v2 = self.revise(k, replacement)
            self.assertEqual(jobs.current(v2)["version"], 2)
            self.assertTrue(v2["mathPending"])
            self.assert_blocked(v2)
            self.restart()
            self.assert_blocked(self.d.detail(k))
            v3 = self.revise(k, table(row("甲"), row("乙"), row("丙")))
            self.assertEqual(jobs.current(v3)["version"], 3)
            self.assertEqual(first, next(r for r in v3["history"] if r["kind"] == "result"))
            self.assertTrue(all(r["status"] == "pass" for r in jobs.current(v3)["checks"]))
            self.assert_clear(v3)

    def test_invalid_block_requires_a_valid_replacement(self):
        self.answers = ["~~~aw-calc\n[{\n~~~"]
        k = self.start()
        self.drain()
        self.assert_blocked(self.d.detail(k))
        self.assert_blocked(self.revise(k, "未附更正计算行"))
        self.assert_clear(self.revise(k, table(row(), delimiter="~~~")))

    def test_same_label_different_unit_and_duplicate_rows_still_require_full_correction(self):
        self.answers = [table(row("峰值", "9"), row("峰值", "8"))]
        k = self.start()
        self.drain()
        for replacement in (table(row("峰值")), table(row("峰值", unit="mV"))):
            card = self.revise(k, replacement)
            self.assertTrue(card["mathPending"])
            self.assert_blocked(card)
        self.assert_clear(self.revise(k, table(row("峰值"), row("峰值"))))

    def test_excess_carryover_must_not_wedge_the_desktop_or_lose_old_findings(self):
        def batch(prefix, claimed):
            return table(*(row(f"{prefix}{i}", claimed) for i in range(32)))

        self.answers = [batch("A", "5")]
        key = self.start()
        self.drain()
        second = self.revise(key, batch("B", "5"))
        self.assertTrue(second["mathPending"])
        self.assertEqual(len(jobs.current(second)["checks"]), 64)
        # A full third set of unrelated labels exceeds the outstanding-row cap.
        self.answers = [batch("C", "5")]
        self.operate(key, "return", note="请逐项复核")
        self.d.tick()
        self.wait()
        self.assertEqual(len(self.d._pending), 0)
        self.restart()
        self.drain()
        stopped = self.d.detail(key)
        self.assertNotIn(stopped["state"], ("running", "queued", "approved", "done"))
        self.assertTrue(stopped["mathPending"])
        self.assertEqual(len(self.calls), 3)
        self.assert_blocked(stopped)
        self.assertEqual(jobs.current(stopped), jobs.current(second))
        self.answers = [batch("A", "4")]
        self.operate(key, "retry", note="分批更正")
        self.drain()
        self.assert_blocked(self.d.detail(key))
        self.assert_clear(self.revise(key, batch("B", "4")))

    def test_restart_with_existing_overflow_receipt_does_not_retry_or_drop_old_version(self):
        def batch(prefix):
            return table(*(row(f"{prefix}{i}", "5") for i in range(32)))

        self.answers = [batch("A")]
        key = self.start()
        self.drain()
        prior = self.revise(key, batch("B"))
        self.operate(key, "return", note="重新逐行核查")
        claim = uuid4().hex[:24]
        self.d.change(lambda: self.d._start(self.d.rows[key], claim))
        self.d._stage(claim, key, dict(response=response(final(batch("C")))))
        for _ in range(2):
            self.restart()
            self.drain()
            item = self.d.detail(key)
            self.assertEqual(item["state"], "failed")
            self.assertEqual(jobs.current(item), jobs.current(prior))
            self.assertTrue(item["mathPending"])
            self.assertEqual(len(self.calls), 2)
            self.assertFalse(list(self.d.pending_dir.iterdir()))
            self.assert_blocked(item)

    def test_validator_value_error_is_a_finding_not_a_dispatch_failure(self):
        self.answers = [table(row())]
        with patch.object(calc_verify, "verify_rows", side_effect=ValueError("fixture-validation-internal")):
            k = self.start()
            self.drain()
        card = self.d.detail(k)
        self.assert_blocked(card)
        self.assertNotIn("fixture-validation-internal", str(card))
        self.assertEqual(card["attempts"], 1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.d._pending)

    def test_followup_never_substitutes_for_a_corrected_result(self):
        self.answers = [table(row(claimed="9"))]
        k = self.start(evidence=evidence())
        self.drain()
        original = self.d.detail(k)
        self.operate(k, "ask", note="请说明依据")
        self.drain()
        after = self.d.detail(k)
        self.assertEqual(jobs.current(after), jobs.current(original))
        self.assertEqual(after["history"][-1]["kind"], "answer")
        self.assertTrue(after["mathPending"])
        self.assert_blocked(after)
        new = self.revise(k, table(row()))
        self.assert_clear(new)
        with self.assertRaises(ValueError):
            self.operate(k, "approve", rev=original["rev"])
        self.assertEqual([call[1]["受控摘录指纹"] for call in self.calls], [SHA] * 3)

    def test_same_revision_math_evidence_drives_automatic_rework(self):
        self.answers = [table(row(claimed="5")), table(row()), table(row())]
        key = self.start(group=True, evidence=evidence())
        self.drain()
        phases = self.phases(key)
        work, check, summary = phases["work"], phases["check"], phases["summary"]
        self.assertEqual([x[0] for x in self.calls], ["plan", "work", "check", "work", "check", "summary"])
        notes = [next(iter(data["输入工作成果"].values())) for p, data, _ in self.calls if p == "check"]
        self.assertIn("mismatch", notes[0])
        self.assertNotIn("mismatch", notes[1])
        self.assertIn("pass", notes[1])
        self.assertIn("复核", self.calls[3][1]["最新要求"])
        self.assertEqual(jobs.current(work)["version"], 2)
        self.assertEqual(check["reviewedVersions"], {work["id"]: 2})
        self.assertEqual(summary["reviewedVersions"], {work["id"]: 2, check["id"]: 2})
        self.assertFalse(check["open_findings"])
        self.assertEqual(
            [r["checks"][0]["status"] for r in work["history"] if r["kind"] == "result"], ["mismatch", "pass"]
        )
        self.assertTrue(all(data["受控摘录指纹"] == SHA for _, data, _ in self.calls))
        self.assert_clear(summary)

    def test_an_optimistic_summary_cannot_hide_source_errors_or_lock_rework(self):
        self.answers = [table(row(claimed="5"))] * 2 + [table(row())]
        key = self.start(group=True)
        self.drain()
        held = self.phases(key)
        work, check = held["work"], held["check"]
        self.assertTrue(work["mathPending"])
        self.assertTrue(check["summaryPaused"])
        self.assertEqual(held["summary"]["attempts"], 0)
        self.assertIn(work["id"], check["pendingFixes"])
        self.assert_blocked(work)
        self.restart()
        self.operate(check["id"], "continueSummary", confirmed=True)
        self.drain()
        risk = self.phases(key)["summary"]
        self.assertEqual(jobs.current(risk)["checks"][0]["status"], "pass")
        self.assertTrue(risk["open_findings"])
        self.assertEqual(risk["state"], "review")
        self.assertIn(work["id"], jobs.body(risk))
        self.assert_blocked(risk)
        self.assert_blocked(self.d.detail(check["id"]))
        self.answers = [table(row()), table(row())]
        self.operate(work["id"], "return", note="请按原版更正算式")
        self.drain()
        final = self.phases(key)["summary"]
        self.assertEqual(final["reviewedVersions"][work["id"]], 3)
        self.assertEqual(jobs.current(final)["version"], 2)
        self.assertFalse(final["open_findings"])
        self.assert_clear(final)

    def test_summary_own_error_is_not_excused_by_valid_source(self):
        self.answers = [table(row()), table(row(claimed="8"))]
        key = self.start(group=True)
        self.drain()
        phases = self.phases(key)
        self.assertFalse(phases["work"]["mathPending"])
        self.assertFalse(phases["check"]["open_findings"])
        summary = phases["summary"]
        self.assertTrue(summary["mathPending"])
        self.assert_blocked(summary)
        corrected = self.revise(summary["id"], table(row()))
        self.assert_clear(corrected)
        self.assertEqual(self.phases(key)["work"]["attempts"], 1)

    def test_stop_ignores_late_output_and_restart_retries_only_by_choice(self):
        self.pause = True
        self.answers = [table(row(claimed="99")), table(row())]
        k = self.start(evidence=evidence())
        self.d.tick()
        self.assertTrue(self.held.wait(2))
        self.operate(k, "stop")
        self.resume.set()
        self.wait()
        self.assertEqual(self.d.detail(k)["state"], "stopped")
        self.assertIsNone(jobs.current(self.d.detail(k)))
        self.restart()
        self.drain()
        self.assertEqual(len(self.calls), 1)
        self.operate(k, "retry")
        self.drain()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[-1][1]["受控摘录指纹"], SHA)
        self.assert_clear(self.d.detail(k))

    def test_staged_receipt_recovers_checks_once_without_a_second_model_call(self):
        k = self.start(evidence=evidence())
        claim = uuid4().hex[:24]
        self.d.change(lambda: self.d._start(self.d.rows[k], claim))
        self.d._stage(claim, k, dict(response=response(final(table(row(claimed="7"))))))
        for _ in range(2):
            self.restart()
            self.drain()
            card = self.d.detail(k)
            self.assertEqual(jobs.current(card)["version"], 1)
            self.assertTrue(card["mathPending"])
            self.assert_blocked(card)
            self.assertFalse(list(self.d.pending_dir.iterdir()))
        self.assertFalse(self.calls)

    def test_department_packet_is_not_an_opt_in_for_extra_material(self):
        request = authorized_import()
        for extension in (
            dict(evidence=evidence()),
            dict(reportMode="engineering"),
            dict(reportMode="standard"),
            dict(reportMode="engineering", evidence=evidence()),
        ):
            with self.assertRaises(ValueError):
                self.d.action(dict(request, **extension))
        self.assertFalse(self.d.rows)
        self.answers = [table(row()), table(row()), "交付正文"]
        k = self.d.action(request)[0]
        self.drain()
        phases = self.phases(k)
        for card in self.d.members(self.d.rows[k]):
            self.assertNotIn("reportMode", card)
            self.assertNotIn("sourceDigest", card)
            self.assertNotIn("checks", jobs.current(card))
        self.assertFalse(any("工程详表" in prompt for _, _, prompt in self.calls))
        result = self.d.result_packet(phases["summary"]["id"], phases["summary"]["rev"])
        self.assertEqual(result["sha"], request["packet"]["sha"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
