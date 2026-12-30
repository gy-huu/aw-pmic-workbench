"""PMIC knowledge, document capture and handoff regressions with isolated local stores."""

import base64
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_basis
import core_capture
import core_context
import core_export
import core_intake
import core_service
import core_store
import core_sysread
import jobs
import knowledge


def pin(card):
    return dict(id=card["id"], rev=card["rev"])


class KnowledgeFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="aw-kb-audit-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        executor = Mock(side_effect=AssertionError("unexpected model execution"))
        self.addCleanup(executor.assert_not_called)
        desk = jobs.Desk(root / "desk", execute=executor, enabled=True)
        self.addCleanup(desk.close)
        self.core = core_service.CoreService(desk, root / "knowledge")
        self.addCleanup(self.core.close)
        self.store = self.core.store
        self.pid = self.project("测试项目")

    def project(self, name):
        return self.core.operate(dict(action="project", name=name, goal="复核基准源", requestId=uuid4().hex))["id"]

    def change(self, action, **fields):
        return self.core.operate(dict(dict(action=action, projectId=self.pid, requestId=uuid4().hex), **fields))

    def head(self, card):
        return self.store.history(self.pid, card["id"])[-1]

    def bundle(self):
        data, _ = self.core.export(self.pid, self.store.view(self.pid)["version"])
        with ZipFile(BytesIO(data)) as z:
            return (json.loads(z.read("knowledge.json"))["history"], json.loads(z.read("index.json")),
                    "".join(z.read(f).decode() for f in z.namelist()))

    def test_private_project_names_do_not_cross_libraries(self):
        for left in "《〈（〔「『`‘“":
            self.assertTrue(core_export._private(left + "/home/demo/dut.scs》"))
            self.assertTrue(core_export._private(left + "/unknown/dut.scs》"))
        for name in ("/home/demo/dut.scs", "验证/home/demo", r"C:\demo\dut.scs", r"\\host\share\dut.scs",
                     "token=local_only"):
            pid = self.project(name)
            source = self.change("capture", projectId=pid, body="核对温度")
            copy = self.change("convertKnowledgeCard", projectId=pid, cardId=source["id"], targetLibrary="personal")
            trace = self.head(copy)["source"]
            self.assertNotIn(name, trace)
            self.assertIn(f"源自项目《{pid[:10]}》", trace)
            self.assertFalse(core_export._private(trace))

    def test_provenance_on_its_own_line_does_not_block_close(self):
        self.assertTrue(core_export._private("执行回执\t具体内容"))
        local = self.change("capture", library="personal", body="仿真条件", source="不含执行回执")
        copy = self.change("convertKnowledgeCard", cardId=local["id"], targetLibrary="project")
        self.assertIn("不含执行回执\n源自本人知识 M001@r1", self.head(copy)["source"])
        closed = self.change("archiveAndDeleteProject", confirmName="测试项目")
        self.assertEqual(closed["archivedCount"], 1)

    def test_conversion_uses_source_revision_and_retry_identity(self):
        source = self.change("capture", body="第一版")
        cmd = dict(cardId=source["id"], targetLibrary="personal", sourceRev=1, requestId=uuid4().hex)
        first = self.change("convertKnowledgeCard", **cmd)
        self.change("revise", **pin(source), reason="复核", body="第二版")
        self.assertEqual(first, self.change("convertKnowledgeCard", **cmd))
        with self.assertRaises(core_store.Conflict):
            self.change("convertKnowledgeCard", **dict(cmd, sourceRev=2))
        with self.assertRaisesRegex(core_store.Conflict, "来源知识卡已有新修订"):
            self.change("convertKnowledgeCard", **dict(cmd, requestId=uuid4().hex))
        for rev in (False, True, "1", 0, -1, 1.5):
            with self.subTest(rev=rev), self.assertRaises(ValueError):
                self.store.convert_card(self.pid, source["id"], target_library="personal",
                                        request_id=uuid4().hex, source_rev=rev)
        self.assertEqual(len(self.store.view(self.pid)["cards"]), 2)

    def test_export_stops_at_historical_pin_and_omits_future_dependencies(self):
        personal = self.change("capture", body="首次依据", library="personal", state="active")
        project = self.change("capture", body="项目结论", refs=[pin(personal)], state="active")
        self.change("revise", **pin(project), refs=[], reason="取消引用")
        private = self.change("capture", body="新增上游", library="personal", state="active")
        self.change("revise", **pin(personal), refs=[pin(private)], body="后续私人草稿", reason="补充", state="draft")
        view = self.store.view(self.pid)
        snapshot, history = self.store.export_snapshot(self.pid, view["version"])
        self.assertEqual(snapshot["omittedPersonalRevisions"], 2)
        self.assertEqual(set(history), {project["id"], personal["id"]})
        self.assertEqual([r["rev"] for r in history[personal["id"]]], [1])
        self.assertTrue(history[personal["id"]][0]["stale"])
        exported, _, raw = self.bundle()
        self.assertEqual(exported[personal["id"]][0]["body"], "首次依据")
        for value in ("后续私人草稿", "新增上游", private["id"], private["code"]):
            self.assertNotIn(value, raw)
        # A caller supplying the full interactive view must not bypass the storage filter.
        full = {c["id"]: self.store.history(self.pid, c["id"]) for c in view["cards"]}
        with self.assertRaisesRegex(ValueError, "未引用的本人知识"):
            core_export.build_export(view, [], full)

    def test_transitive_history_keeps_earlier_pins_and_marks_live_dependents_stale(self):
        root = self.change("capture", body="基线", state="active", library="personal")
        middle = self.change("capture", body="中间结论", state="active", library="personal", refs=[pin(root)])
        middle = self.change("revise", **pin(middle), refs=[], reason="独立复核")
        result = self.change("capture", body="项目依据", state="active", refs=[pin(middle)])
        self.change("revise", **pin(root), body="根卡新版", reason="更正")
        latest = self.change("revise", **pin(middle), body="中间卡新版", reason="更新")
        # A job pin may be newer than the maximum pin in the project ledger.
        spec = dict(projectId=self.pid, flow="technical", task="核实测量边界", accept="标明假设与反例",
                    include=[latest["id"]], budget=2800)
        preview = self.core.preview(spec)
        run = self.core.operate(dict(action="dispatch", spec=spec, digest=preview["digest"],
                                     confirmed=True, requestId=uuid4().hex))
        steps = [self.core.desk.rows[key] for key in run["ids"]]
        self.assertTrue(any(pin(latest) in s["coreRefs"] for s in steps))
        history, index, raw = self.bundle()
        self.assertEqual([r["rev"] for r in history[middle["id"]]], [1, 2])
        self.assertEqual([r["rev"] for r in history[root["id"]]], [1])
        self.assertTrue(history[result["id"]][0]["stale"])
        self.assertIn(result["id"], index["sections"]["stale"])
        self.assertTrue(index["runs"][0]["stale"])
        self.assertTrue(any(s["needsReview"] for s in index["runs"][0]["steps"]))
        self.assertNotIn("根卡新版", raw)
        self.assertNotIn("中间卡新版", raw)

    def test_worker_draft_stays_unverified_after_copy_and_allows_revalidation(self):
        draft = self.store.candidate(dict(projectId=self.pid, body="未核 AI 建议", sourceKey="W-101/v1",
                                          requestId=uuid4().hex))
        local = self.change("convertKnowledgeCard", cardId=draft["id"], targetLibrary="personal")
        copy = self.change("convertKnowledgeCard", cardId=local["id"], targetLibrary="project")
        for card in (local, copy):
            head = self.head(card)
            self.assertEqual(head["origin"], "worker")
            self.assertFalse(head.get("sourceKey"))
            ctx = core_context.build_context(self.core.view(self.pid), task="检查", role="custom", notes=[card["id"]])
            self.assertTrue(ctx["blockers"])
            self.assertFalse(ctx["text"])
        history, _, raw = self.bundle()
        self.assertTrue(history[copy["id"]][0]["bodyOmitted"])
        self.assertNotIn("未核 AI 建议", raw)
        base = self.change("capture", body="台架测量", state="active")
        copy = self.change("revise", **pin(copy), reason="补依据", refs=[pin(base)])
        self.change("revise", **pin(base), reason="复测", body="复测结果")
        self.change("revise", **pin(copy), reason="核对复测结果", source="复测记录第 2 行", refs=[], state="active")
        history, _, _ = self.bundle()
        latest = history[copy["id"]][-1]
        self.assertEqual(latest["revalidatedRev"], latest["rev"])
        self.assertFalse(latest["bodyOmitted"])

    def test_removed_member_cannot_collect_even_automatically(self):
        with (patch.object(self.core.collab, "is_removed_member", create=True, return_value=True),
              patch.object(self.store, "candidate") as write):
            for automatic in (True, False):
                with self.assertRaisesRegex(core_store.Conflict, "只读"):
                    self.core._collect(self.pid, "W-010", version=1, automatic=automatic)
            write.assert_not_called()

    def test_batch_duplicate_rolls_back_and_rechecks_after_another_tab_adopts(self):
        self.core.pmic_only = True
        first, second = [self.change("capture", kind="lesson", body="采样走线应远离开关节点。") for _ in range(2)]
        before = self.store.view(self.pid)
        with self.assertRaisesRegex(ValueError, f"{second['code']} 与现行 {first['code']}.*融合"):
            self.change("batchAdoptCards", pmicModule="memory", items=[pin(first), pin(second)])
        self.assertEqual(self.store.view(self.pid), before)

        # Two independent previews see a clean library. The second writer must re-read it.
        with patch.object(self.core, "_advisory_profile", return_value=None):
            for draft in (first, second):
                preview = self.core.operate(dict(action="batchAnalyzeKnowledge", projectId=self.pid,
                                                 pmicModule="memory", cardIds=[draft["id"]]))
                self.assertTrue(preview["items"][0]["adoptable"])
        with patch.object(core_intake, "analyze_knowledge", wraps=core_intake.analyze_knowledge) as audit:
            self.change("batchAdoptCards", pmicModule="memory", items=[pin(first)])
        candidate, pool = audit.call_args.args
        self.assertNotIn("targetId", candidate)
        self.assertNotIn(first["id"], [c["id"] for c in pool])
        with self.assertRaisesRegex(ValueError, f"{second['code']} 与现行 {first['code']}.*融合"):
            self.change("batchAdoptCards", pmicModule="memory", items=[pin(second)])
        self.assertEqual([self.head(c)["state"] for c in (first, second)], ["active", "draft"])

    def test_batch_revalidation_keeps_the_existing_active_card_as_revision_target(self):
        self.core.pmic_only = True
        worker = self.store.candidate(dict(projectId=self.pid, requestId=uuid4().hex, sourceKey="job|W-101",
                                           body="采样走线远离开关节点。", source="复查记录第 2 页"))
        active = self.store.change(dict(action="activate", projectId=self.pid, requestId=uuid4().hex,
                                        reason="已核对采样路径", **pin(worker)))
        self.assertTrue(self.core.view(self.pid)["cards"][0]["stale"])
        with patch.object(core_intake, "analyze_knowledge", wraps=core_intake.analyze_knowledge) as audit:
            self.change("batchAdoptCards", pmicModule="memory", items=[pin(active)])
        candidate, pool = audit.call_args.args
        self.assertEqual(candidate["targetId"], active["id"])
        self.assertEqual(pool, [])
        self.assertFalse(self.core.view(self.pid)["cards"][0]["stale"])

    def test_collab_can_defer_a_direct_edit_without_consuming_the_revision(self):
        original = self.change("capture", body="现行依据", state="active")
        before = self.store.view(self.pid)

        def defer(db, data, answer):
            self.assertTrue(core_store.DIRECT_CARD_SAVEPOINT)
            db.execute("ROLLBACK TO aw_direct_card")
            answer.update(queued=True, rev=data["rev"])

        with patch.object(self.core.collab, "on_store", side_effect=defer) as hook:
            for action, fields in (("revise", {"body": "待主机确认"}), ("retire", {})):
                cmd = dict(**pin(original), **fields, requestId=uuid4().hex, reason="待主机确认")
                receipt = self.change(action, **cmd)
                self.assertTrue(receipt["queued"])
                self.assertEqual(receipt, self.change(action, **cmd))
                self.assertEqual(self.store.view(self.pid), before)
            self.assertEqual(hook.call_count, 2)
        next_rev = self.change("revise", **pin(original), reason="已复核", body="新版依据")
        self.assertEqual(next_rev["rev"], 2)

    def test_advisory_skips_private_values_in_candidates_evidence_and_document_drafts(self):
        with (patch.object(self.core, "_advisory_profile", return_value={"provider": "fixture"}),
              patch.object(self.core, "_advisory_json") as model):
            for value in ("《/home/demo/dut.scs》", r"C:\spec\a.csv", "token=local_only", "%2Ftmp%2Ffile"):
                result = self.core.operate(dict(action="analyzeKnowledge", projectId=self.pid,
                                                candidate=dict(body="核对指标", source=value)))
                self.assertEqual(result["source"], "template")
            self.change("capture", body="测量条件\n/home/demo/secret.scs", state="active")
            result = self.core.operate(dict(action="analyzeKnowledge", projectId=self.pid, body="比较测量条件"))
            self.assertEqual(result["source"], "template")
            data = base64.b64encode("VREF 目标 1.25 V，见《/home/demo/dut.scs》".encode()).decode()
            result = self.change("ingestDocument", fileName="spec.txt", contentBase64=data)
            self.assertIn("/home/demo/dut.scs", result["goalDraft"])
            self.assertEqual(result["source"], "template")
            model.assert_not_called()

    def test_close_detects_same_count_drawing_and_sandbox_edits(self):
        proposal = dict(subject="VREF", title="参考源", summary="核对温漂", domain="circuit")
        drawing = self.change("stage", proposal=proposal)
        sketch = self.change("saveSandbox", sketch=proposal)
        for item in (drawing, sketch):
            preview = self.change("previewProjectArchive")
            self.assertEqual(preview["drawingCount"], 2)
            self.assertNotIn("/home/demo", str(preview))
            self.change("updateLocalSource", **pin(item), localSource={"designPath": "/home/demo"})
            self.assert_stale_preview(preview)
        preview = self.change("previewProjectArchive")
        self.change("saveSandbox", sketch=dict(proposal, **pin(sketch), summary="改版"))
        self.assert_stale_preview(preview)

    def assert_stale_preview(self, preview):
        with self.assertRaisesRegex(core_store.Conflict, "结项预览"):
            self.change("archiveAndDeleteProject", confirmName="测试项目", previewDigest=preview["previewDigest"])
        self.assertTrue(self.store.has_project(self.pid))
        self.assertEqual(self.store.archive_summary()["archiveCount"], 0)


class DocumentAndEvidence(unittest.TestCase):
    def test_hidden_columns_and_absolute_value_names_keep_column_positions(self):
        rows = [("参数", "仅本机", "隐藏", "最大值", "工况"), ("|VOS|", "仅本机", "隐藏", "1 mV", "TT"),
                ("|VOS|", "仅本机", "隐藏", "2 mV", "TT")]
        data = "".join("<row>" + "".join(f"<c><v>{v}</v></c>" for v in row) + "</row>" for row in rows)
        for flag in ("1", "true"):
            buf = BytesIO()
            with ZipFile(buf, "w") as z:
                z.writestr("xl/worksheets/sheet1.xml",
                           f'<worksheet><cols><col min="2" max="3" hidden="{flag}"/></cols>'
                           f"<sheetData>{data}</sheetData></worksheet>")
            doc = core_capture.parse_spec_document("spec.xlsx", buf.getvalue())
            self.assertNotIn("仅本机", str(doc))
            self.assertIn("隐藏列", str(doc["warnings"]))
            self.assertEqual(doc["blocks"][1]["cells"], ["|VOS|", "", "", "1 mV", "TT"])
            result = core_capture.organize_spec_document(doc)
            self.assertEqual([(m["name"], m["condition"]) for m in result["metrics"]], [("|VOS|", "TT")] * 2)
            self.assertIn("不同数值", str(result["checkNotes"]))
        doc = core_capture.parse_spec_document("spec.csv", "参数,最大值,工况\n|TC|,5 ppm,TT".encode())
        self.assertEqual(doc["blocks"][1]["cells"], ["|TC|", "5 ppm", "TT"])

    def test_sidecars_and_local_geometry_are_inaccessible_to_search_and_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "design"
            root.mkdir()
            files = {
                "a.SOURCE.JSON": "ONLY_LOCAL",
                "b.json": '{"schema":"aw.design.geometry.v1","sourceMeta":{"designPath":"ONLY_LOCAL"}}',
                "c.json": r'{"schema":"aw.design.geometry.v1","local\u0053ource":{"wavePath":"ONLY_LOCAL"}}',
            }
            for name, body in files.items():
                (root / name).write_text(body, encoding="utf8")
            (root / "clean.json").write_text('{"schema":"aw.design.geometry.v1","label":"VISIBLE"}', encoding="utf8")
            grants = core_sysread.authorize([str(root)])
            read = core_sysread.read_system_files
            self.assertNotIn("a.SOURCE.JSON", read(grants, "list")["text"])
            self.assertEqual(read(grants, "search", queries=["ONLY_LOCAL"])["text"], "")
            self.assertIn("VISIBLE", read(grants, "search", queries=["VISIBLE"])["text"])
            result = read(grants, "read", root="R1", files=[dict(path=k) for k in files])
            self.assertNotIn("ONLY_LOCAL", result["text"])
            self.assertEqual([r["status"] for r in result["audit"]], ["denied"] * 3)

    def test_knowledge_directives_numeric_comparisons_and_qualifiers(self):
        old = dict(id="K-1", code="K001", projectId="P-1", state="active", body="允许自动重试")
        audit = core_intake.analyze_knowledge
        item = dict(title="禁止自动重试", body="必须保存日志")
        self.assertEqual(audit(item, [old])["verdict"], "conflict")
        for before, new, verdict in [("1e-3 V", "1e-2 V", "conflict"), ("1e-3 V", "1mV", "merge"),
                                     ("2.5E+2 V", "250 V", "merge")]:
            result = audit(dict(body="VOUT=" + new), [dict(old, body="VOUT=" + before)])
            self.assertEqual(result["verdict"], verdict)
        self.assertEqual(core_intake._combine("原文", "仅限完整复核条件。通过。", 8), "原文")
        for pid in ("__personal__", core_store.PERSONAL_PROJECT_ID):
            with self.assertRaises(ValueError):
                audit(item, [old, dict(old, id="K-2", projectId=pid, library="project")])

    def test_conditions_keep_milli_and_mega_distinct(self):
        for label, unit in (("FSW", "Hz"), ("VIN", "V"), ("IOUT", "A"), ("电阻", "Ω")):
            for parse in (core_context._conditions, lambda t: core_context._terms(t)[2]):
                self.assertNotEqual(parse(f"{label}=1 m{unit}"), parse(f"{label}=1 M{unit}"))
                self.assertEqual(parse(f"{label}=1 m{unit}"), parse(f"{label}=0.001 {unit}"))
                self.assertEqual(parse(f"{label}=1 M{unit}"), parse(f"{label}=1000000 {unit}"))

    def test_decimal_claims_are_never_rounded_to_a_pass(self):
        report = """~~~aw-calc
[{"label":"a","expression":"1","claimed":1.0000000000000001,"unit":"V","tolerance":0},
 {"label":"b","expression":"0","claimed":1e-500,"unit":"V","tolerance":0}]
~~~"""
        rows = jobs.arithmetic(report)
        self.assertEqual([(r["claimed"], r["status"]) for r in rows],
                         [("1.0000000000000001", "mismatch"), ("1e-500", "invalid")])

    def test_long_failed_and_unverified_checks_keep_name_and_status(self):
        checks = [dict(name="过冲", status="failed", detail="超" * 2000),
                  dict(name="裕量", status="unverified", detail='"' * 550)]
        rows = []
        drawing = dict(state="sandbox", rev=1, sha="a" * 64, subject="测试", changes=[], checks=checks)
        text, omitted = core_basis.describe(drawing, rows=rows)
        self.assertEqual(omitted, 0)
        for (_, shown), original in zip(rows[1:], checks, strict=True):
            self.assertIn(original["name"], text)
            self.assertIn(original["status"], text)
            self.assertLess(len(shown["detail"]), len(original["detail"]))
        self.assertLessEqual(max(map(len, text.splitlines())), 540)

    def test_parameter_merge_does_not_equate_boolean_with_number(self):
        for value, explicit in ((True, 1), (0, False), (False, 0.0)):
            _, conflicts = core_basis.instance_parameters(dict(nf=value, params={"NF": explicit}))
            self.assertIs(conflicts["nf"], value)
        self.assertEqual(core_basis.instance_parameters(dict(nf=1, params={"nf": 1.0}))[1], {})

    def test_approval_without_version_does_not_accept_multiple_deliveries(self):
        for n, explicit, expected in [(1, False, 1), (2, False, None), (2, True, 2)]:
            history = [dict(kind="result", text=str(i)) for i in range(n)]
            history.append(dict(kind="approve", text="接收", **({"version": n} if explicit else {})))
            task = dict(id="W-001", project="测试", state="approved", rev=3, history=history)
            data, _ = knowledge.build_archive({"W-001": task}, "W-001", 3)
            with ZipFile(BytesIO(data)) as z:
                rec = json.loads(z.read("index.json"))["tasks"][0]
            self.assertEqual(rec["acceptanceVersion"], expected)
            self.assertEqual(rec["usableVersion"], expected)
            self.assertEqual(rec["validity"], "accepted" if expected else "unconfirmed")


if __name__ == "__main__":
    unittest.main()
