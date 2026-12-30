"""Synthetic, Windows-only material binding on the real isolated scheduler and review gate."""

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_core_service as base
import core_basis
import core_jobs


def key(data):
    return f"{data['id']}|{data['rev']}|{data['sha']}|{data['state']}"


def diagram(**args):
    return dict(
        dict(
            subject="合成单元",
            title="同版验收",
            summary="本机图纸测试",
            geometry=dict(
                schema="aw.design.geometry.v1",
                layout=dict(
                    bbox=[0, 0, 3.7, 8.2],
                    unit="µm",
                    shapes=[dict(type="rect", layer="DEMO", id="L1", bbox=[1, 2, 3, 4])],
                ),
                schematic=dict(
                    bbox=[0, 0, 100, 100],
                    instances=[
                        dict(
                            name="R1",
                            id="r1",
                            bbox=[2, 3, 4, 5],
                            params=dict(w="910n", l="100n", unneeded="NOT_MODEL_MATERIAL"),
                            pins=[dict(name="G", net="TEST_IN")],
                        )
                    ],
                ),
            ),
        ),
        **args,
    )


@unittest.skipUnless(os.name == "nt", "Windows local data boundary")
class DrawingLink(unittest.TestCase):
    def setUp(self):
        self.s = base.ServiceFlow()
        self.addCleanup(self.s.doCleanups)
        self.s.setUp()
        self.rec = self.s.change("stage", proposal=diagram())

    def revise(self):
        return self.s.change(
            "stage",
            proposal=diagram(id=self.rec["id"], rev=self.rec["rev"], title="新提交"),
        )

    def decide(self, what="approve", item=None):
        item = item or self.rec
        return self.s.change(
            "decide",
            id=item["id"],
            rev=item["rev"],
            sha=item["sha"],
            decision=what,
            confirmed=True,
            ackUnknown=True,
            note="测试隔离材料操作",
        )

    def source(self, reference):
        s = self.s
        run = s.dispatch(s.spec(basis=key(reference)))
        s.drain()
        step = s.service.detail(s.pid, run["id"])["steps"][-1]
        return dict(sourceJob=step["id"], sourceRev=step["resultVersion"], sourceHash=step["resultHash"])

    def test_changed_input_blocks_approval_and_publication_but_allows_return(self):
        s = self.s
        reviews = s.service.reviews
        reviews.gate.identity = lambda _: dict(memberId="M-" + "1" * 32, name="测试", domains=["circuit"])
        source = self.source(self.rec)
        pending = s.change("stage", proposal=diagram(subject="待审对象", **source))
        approved = self.decide(item=s.change("stage", proposal=diagram(subject="交接对象", **source)))
        pin = (s.pid, approved["id"], approved["rev"], approved["sha"])
        self.assertEqual(s.service.collab.check_material(*pin)["sha"], approved["sha"])
        self.revise()
        for item in (pending, approved):
            self.assertFalse(reviews.detail(s.pid, item["id"])["sourceCurrent"])
        with self.assertRaisesRegex(ValueError, "依据已失效"):
            self.decide(item=pending)
        with self.assertRaisesRegex(ValueError, "依据已失效"):
            s.service.collab.check_material(*pin)
        self.assertEqual(self.decide("return", pending)["state"], "returned")

    def test_replacement_of_approved_basis_only_valid_for_same_subject(self):
        s = self.s
        first = self.decide()
        source = self.source(first)
        other = s.change("stage", proposal=diagram(subject="依赖对象", **source))
        successor = s.change("stage", proposal=diagram(baseHash=first["sha"], **source))
        saved = self.decide(item=successor)
        self.assertTrue(s.service.reviews.detail(s.pid, saved["id"])["sourceCurrent"])
        self.assertFalse(s.service.reviews.detail(s.pid, other["id"])["sourceCurrent"])
        with self.assertRaisesRegex(ValueError, "依据已失效"):
            self.decide(item=other)
        self.assertEqual(s.service._drawing(s.pid, key(saved))["sha"], saved["sha"])

    def test_candidate_can_revise_its_own_input_and_keep_the_verified_pin(self):
        s = self.s
        source = self.source(self.rec)
        revised = s.change("stage", proposal=diagram(
            id=self.rec["id"], rev=1, replaceSourceHash=self.rec["sha"], **source
        ))
        self.assertTrue(s.service.reviews.detail(s.pid, revised["id"])["sourceCurrent"])
        for fields in (source, {}):
            revised = s.change("stage", proposal=diagram(id=revised["id"], rev=revised["rev"], **fields))
        saved = self.decide(item=revised)
        self.assertEqual(s.service._drawing(s.pid, key(saved))["sourceJob"], source["sourceJob"])

    def test_stale_first_attachment_to_same_candidate_is_rejected(self):
        source = self.source(self.rec)
        current = self.revise()
        with self.assertRaises(ValueError):
            self.s.change("stage", proposal=diagram(
                id=current["id"], rev=current["rev"], replaceSourceHash=current["sha"], **source
            ))

    def test_explicit_version_and_local_only_geometry(self):
        s = self.s
        accepted = self.decide()
        spec = s.spec(basis=key(accepted))
        shown = s.preview(spec)
        for item in shown["steps"]:
            self.assertIn("910n", item["text"])
            self.assertIn("TEST_IN", item["text"])
            self.assertNotIn("NOT_MODEL_MATERIAL", item["text"])
        entry = s.dispatch(spec)
        s.drain()
        self.assertEqual(len(s.calls), 3)
        self.assertNotIn("NOT_MODEL_MATERIAL", json.dumps(s.calls))
        report = s.service.detail(s.pid, entry["id"])
        for item in report["steps"]:
            self.assertEqual(item["coreBasis"], key(accepted))
            self.assertEqual(item["state"], "done")
            payload, _ = s.service.reviews.export(
                s.pid,
                item["id"],
                sha=item["resultHash"],
                rev=str(item["resultVersion"]),
            )
            self.assertIn(b"NOT_MODEL_MATERIAL", payload)
            self.assertIn(accepted["sha"].encode(), payload)
            with self.assertRaises(ValueError):
                s.service.reviews.export(
                    s.pid,
                    item["id"],
                    sha=item["resultHash"],
                    rev=str(item["resultVersion"] + 1),
                )
        s.restart()
        self.assertEqual(s.service.detail(s.pid, entry["id"])["steps"][0]["coreBasis"], key(accepted))

    def test_revision_and_mutation_stale_before_dispatch(self):
        s = self.s
        spec = s.spec(basis=key(self.rec))
        shown = s.preview(spec)
        self.revise()
        with self.assertRaises(ValueError):
            s.service.operate(base.command(spec, shown))
        self.assertEqual(len(s.d.rows), 0)
        self.assertFalse(s.calls)

    def test_sandbox_planner_uses_only_disclosed_parameters_and_failed_checks(self):
        s = self.s
        local = s.change("stageSandbox", proposal=diagram(
            domain="circuit", parameters={"偏置": "2uA", "超长参数": "HIDDEN_VALUE" * 60},
            checks=[dict(name="寄生后仿", status="failed", detail="启动过冲超限")],
        ))
        request = dict(action="planTask", projectId=s.pid, idea="解决未过项", basis=key(local))
        with patch.object(s.d, "execute", return_value=base.agent_response(report="旧格式")) as model:
            plan = s.service.operate(request)["plan"]
        for text in (model.call_args.args[0], plan["task"]):
            for expected in ("沙盒 r1", "2uA", "启动过冲超限"):
                self.assertIn(expected, text)
            for hidden in ("HIDDEN_VALUE", "NOT_MODEL_MATERIAL", "DEMO"):
                self.assertNotIn(hidden, text)
        self.assertEqual(set(plan["workers"]), {"layout", "rd_budget", "design"})
        s.d.enabled = False
        summary = s.service.operate(dict(request, idea="整理意见"))["plan"]
        self.assertEqual(summary["flow"], "distill")
        self.assertNotIn("2uA", summary["task"])

    def test_sandbox_preview_and_dispatch_pin_the_exact_local_revision(self):
        s = self.s
        gate = s.service.reviews.gate
        local = s.change("stageSandbox", proposal=diagram(
            domain="circuit", parameters={"偏置": "2uA"},
            checks=[dict(name="寄生后仿", status="failed", detail="启动过冲超限")],
        ))
        spec = s.spec(basis=key(local))
        preview = s.preview(spec)
        self.assertIn("沙盒 r1", " ".join(preview["warnings"]))
        for step in preview["steps"]:
            for expected in ("本机独立验证与微调沙盒（未外发主线）", "沙盒 r1", "2uA", "启动过冲超限"):
                self.assertIn(expected, step["text"])
            self.assertNotIn("NOT_MODEL_MATERIAL", step["text"])
        run = s.dispatch(spec)
        s.drain()
        self.assertEqual(len(s.calls), 3)
        self.assertNotIn("NOT_MODEL_MATERIAL", json.dumps(s.calls))
        report = s.service.detail(s.pid, run["id"])
        self.assertFalse(report["stale"])
        for step in report["steps"]:
            self.assertEqual((step["state"], step["coreBasis"]), ("done", key(local)))
        job = s.service.reviews._job(s.pid, run["ids"][0])
        self.assertEqual(key(job["basis"]), key(local))
        self.assertTrue(job["hasGeometry"])

        updated = s.change("stageSandbox", proposal=diagram(domain="circuit", id=local["id"], rev=1))
        with patch.object(gate, "sandbox_detail", side_effect=AssertionError("不应加载几何")):
            report = s.service.detail(s.pid, run["id"])
        self.assertTrue(report["stale"])
        self.assertIn(core_basis.NOTICE, report["reasons"])
        job = s.service.reviews._job(s.pid, run["ids"][0])
        self.assertTrue(job["basisUnavailable"])
        self.assertIsNone(job["geometry"])
        with self.assertRaisesRegex(ValueError, core_basis.NOTICE):
            core_basis.resolve(gate, s.pid, key(local), historical=True)
        self.assertIn("沙盒 r2", s.preview(s.spec(basis=key(updated)))["steps"][0]["text"])

    def test_sandbox_rejects_mismatched_pins_and_deletion_after_preview(self):
        s = self.s
        local = s.change("stageSandbox", proposal=diagram(domain="circuit"))
        for bad in (dict(local, state="approved"), dict(self.rec, state="sandbox"), dict(local, rev=2**53)):
            with self.subTest(pin=key(bad)), self.assertRaises(ValueError):
                core_basis.validate(key(bad))
        other = s.project("另一个项目", "隔离本机沙盒")
        for pid, item in ((other, local), (s.pid, dict(local, rev=2)), (s.pid, dict(local, sha="0" * 64))):
            with self.subTest(pid=pid, pin=key(item)), self.assertRaisesRegex(ValueError, core_basis.NOTICE):
                core_basis.resolve(s.service.reviews.gate, pid, key(item))
        spec = s.spec(basis=key(local))
        preview = s.preview(spec)
        s.change("deleteSandbox", id=local["id"], rev=local["rev"], sha=local["sha"])
        with self.assertRaisesRegex(ValueError, core_basis.NOTICE):
            core_basis.resolve(s.service.reviews.gate, s.pid, key(local))
        with self.assertRaisesRegex(ValueError, core_basis.NOTICE):
            s.service.operate(base.command(spec, preview))
        self.assertFalse(s.d.rows or s.calls)

    def test_return_between_preview_and_submit(self):
        spec = self.s.spec(basis=key(self.rec))
        shown = self.s.preview(spec)
        self.decide("return")
        with self.assertRaises(ValueError):
            self.s.service.operate(base.command(spec, shown))
        self.assertFalse(self.s.calls)

    def test_other_project_and_unknown_key(self):
        s = self.s
        for bad in ("TEST", "", {}, False, 1, "D-" + uuid4().hex, "./files"):
            with self.assertRaises(ValueError):
                s.preview(s.spec(basis=bad))
        other = s.project("只测试隔离", "不能引用他项资料")
        with self.assertRaises(ValueError):
            s.preview(s.spec(projectId=other, basis=key(self.rec)))
        self.assertFalse(s.calls)

    def test_changed_material_interrupts_pending_model(self):
        s = self.s
        report = s.dispatch(s.spec(basis=key(self.rec)))
        self.revise()
        s.drain()
        self.assertFalse(s.calls)
        self.assertTrue(s.service.detail(s.pid, report["id"])["stale"])

    def test_old_view_never_replaced_and_queue_cannot_rebind(self):
        s = self.s
        report = s.dispatch(s.spec(basis=key(self.rec)))
        s.drain()
        latest = self.revise()
        t = s.d.rows[report["ids"][0]]
        output = s.service.reviews._job(s.pid, t["id"])
        self.assertTrue(output["basisUnavailable"])
        self.assertIsNone(output["geometry"])
        old = core_jobs.seal(t)
        self.assertNotEqual(old, core_jobs.seal(dict(t, coreBasis=key(latest))))
        self.assertNotEqual(old, core_jobs.seal(dict(t, coreBasis=None)))

    def test_changed_input_after_delivery_cannot_be_silently_reused(self):
        s = self.s
        run = s.dispatch(s.spec(basis=key(self.rec)))
        s.drain()
        step = s.service.detail(s.pid, run["id"])["steps"][-1]
        self.revise()
        proposal = diagram(
            subject="另一新单元",
            sourceJob=step["id"],
            sourceRev=step["resultVersion"],
            sourceHash=step["resultHash"],
        )
        with self.assertRaises(ValueError):
            s.change("stage", proposal=proposal)
        self.assertEqual(len(s.service.reviews.gate.view(s.pid)), 1)

    def test_disabled_role_visible_before_submit(self):
        import team

        with patch.dict(team.ROLES["design"], active=False):
            data = self.s.preview(self.s.spec("design", workers=["design"]))
            self.assertTrue(any("停用" in issue for issue in data["blockers"]))
            self.assertFalse(self.s.calls)

    def test_crash_between_return_and_note_has_recoverable_receipt(self):
        s = self.s
        with patch.object(s.service, "record_decision", side_effect=OSError("test boundary")):
            result = self.decide("return")
            self.assertIn("noteWarning", result)
        self.assertFalse(s.heads())
        self.revise()
        s.restart()
        s.service.recover()
        cards = s.heads()
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["state"], "draft")
        self.assertIn(self.rec["sha"], cards[0]["sourceKey"])
        self.assertFalse(s.calls)
        self.assertEqual(s.service.reviews.gate.detail(s.pid, self.rec["id"])["state"], "proposed")

    def test_excerpt_bounded_and_nonessential_params_not_sent(self):
        d = self.s.service.reviews.gate.detail(self.s.pid, self.rec["id"])
        d["geometry"]["schematic"]["instances"] *= 500
        brief, omit = core_basis.describe(d)
        self.assertGreater(omit, 400)
        self.assertLess(len(brief), 1900)
        self.assertNotIn("NOT_MODEL_MATERIAL", brief)
        self.assertIn("未转交", brief)

    def test_excerpt_includes_both_parameter_forms_and_direct_instance_fields(self):
        d = self.s.service.reviews.gate.detail(self.s.pid, self.rec["id"])
        device = d["geometry"]["schematic"]["instances"][0]
        device.pop("params")
        device.update(W="2u", L="3n", m=2, nf=4, fingers=6, r=7, c=8, mult=9, wf=10, wt=11)
        device["private"] = "NOT_MODEL_MATERIAL"
        d["geometry"]["layout"]["instances"] = [dict(name="M2", w="5u", l="30n", bbox=[0, 0, 1, 1])]
        d["parameters"] = {"偏置": 0}
        brief, omitted = core_basis.describe(d)
        self.assertEqual(omitted, 0)
        self.assertNotIn("NOT_MODEL_MATERIAL", brief)
        for field in ('"偏置"', '"after":0', '"W":"2u"', '"L":"3n"', '"w":"5u"', '"l":"30n"',
                      '"m":2', '"nf":4', '"fingers":6', '"r":7', '"c":8', '"mult":9', '"wf":10', '"wt":11'):
            self.assertIn(field, brief)
        d["parameters"] = [dict(label="偏置", value=0, detail="NOT_MODEL_MATERIAL")]
        self.assertEqual(core_basis.describe(d), (brief, omitted))
        d["parameters"] = [dict(name="电流", after=2, unit="mA")]
        self.assertIn('"unit":"mA"', core_basis.describe(d)[0])

    def test_legacy_nested_net_and_unit_never_reach_the_model(self):
        d = self.s.service.reviews.gate.detail(self.s.pid, self.rec["id"])
        geometry = d["geometry"]
        pin = geometry["schematic"]["instances"][0]["pins"][0]
        for row, field in ((pin, "net"), (geometry["layout"], "unit")):
            old = row[field]
            row[field] = {"private": "NOT_MODEL_MATERIAL"}
            with self.subTest(field=field), self.assertRaises(ValueError):
                core_basis.describe(d)
            row[field] = old


if __name__ == "__main__":
    unittest.main()
