"""PMIC knowledge and private design locators. Disposable stores only, no HTTP or model."""

from copy import deepcopy
import json
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_intake
import core_service
import core_sysread
import core_wave
import design_gate
import jobs
import model_router
import runner
import server


def pin(item):
    return dict(id=item["id"], rev=item["rev"])


def proposal(**fields):
    return dict(dict(subject="VREF", title="基准电路", summary="测试材料", domain="circuit"), **fields)


class TargetPrecision(unittest.TestCase):
    @staticmethod
    def target(name, value, condition="TT"):
        spec = dict(name=name, target=value, condition=condition, loc="p.1", needsCheck=False, checkReason="")
        groups = dict(hardBoundaries=[], targetSpecs=[spec], openQuestions=[])
        card, = core_service._spec_cards(groups, "test.pdf", "0" * 64, [])
        return {key: card[key] for key in ("kind", "title", "body", "scope")}

    @staticmethod
    def audit(new, old):
        return core_intake.analyze_knowledge(new, [dict(old, id="K-old", code="K001", state="active")])

    def test_pmic_aliases_have_the_same_structured_and_inline_metrics(self):
        cases = [
            ("uvlo", "欠压锁定", "V"), ("ovp", "过压保护", "V"), ("ocp", "过流保护", "A"),
            ("otp", "热关断", "°C"), ("ilim", "限流", "A"), ("iq", "静态电流", "µA"),
            ("isd", "关断电流", "nA"), ("rdson", "RDS(on)", "mΩ"), ("rdson", "RDS_ON", "mΩ"),
            ("rdson", "导通电阻", "mΩ"), ("fsw", "开关频率", "MHz"), ("tss", "软启动时间", "ms"),
            ("vfb", "反馈电压", "mV"), ("vpg", "VPG", "V"), ("rthja", "RθJA", "°C/W"),
            ("rthja", "热阻", "K/W"), ("vin", "输入电压", "V"), ("vout", "输出电压", "V"),
        ]
        for canonical, name, unit in cases:
            with self.subTest(name=name):
                card = self.target(name, f"2.50 {unit}")
                profile = core_intake._profile(card["body"], "")
                inline = core_intake._profile(f"{canonical.upper()}=2.5{unit}", "")
                self.assertEqual(profile["spec_item"], canonical)
                self.assertEqual(set(profile["metrics"]), {canonical})
                self.assertEqual(profile["metrics"], inline["metrics"])
                self.assertEqual(self.audit(self.target(canonical, f"2.5{unit}"), card)["verdict"], "merge")
                self.assertEqual(self.audit(self.target(canonical, f"2.9{unit}"), card)["verdict"], "conflict")

    def test_structured_conflicts_include_thresholds_qualifiers_and_unparsed_targets(self):
        for name, before, after in (
            ("UVLO", "2.5 V", "2.9 V"), ("IQ", "2.5 mA", "2.9 mA"), ("ILIM", "2.5 A", "2.9 A"),
            ("UVLO 上升阈值", "≤2.5 V", "≥2.5 V"), ("FSW", "1 MHz", "1 mHz"),
            ("VOUT", "Min 1 / Typ 2 / Max 3 V", "Min 1 / Typ 2 / Max 4 V"), ("UVLO", "TBD", "2.5 V"),
        ):
            with self.subTest(name=name, before=before):
                result = self.audit(self.target(name, after), self.target(name, before))
                self.assertEqual(result["verdict"], "conflict")
                self.assertIsNone(result["combined"])
                self.assertEqual(result["conflicts"][0]["issue"], name.replace(" ", "") + " 的目标规格或阈值不一致")
        self.assertEqual(self.audit(self.target("欠压锁定", "2500 mV"), self.target("UVLO", "2.5 V"))["verdict"],
                         "merge")
        self.assertEqual(self.audit(self.target("UVLO", "2.9 V", "高温"),
                                    self.target("UVLO", "2.5 V", "低温"))["verdict"], "clean")
        # The target signature agrees, but a second measured threshold differs.
        old, new = self.target("IQ", "3 mA"), self.target("IQ", "3 mA")
        old["body"] += "\nISD=3 µA"
        new["body"] += "\nISD=5 µA"
        self.assertEqual(self.audit(new, old)["verdict"], "conflict")

    def test_different_items_never_merge_despite_common_labels_title_and_scope(self):
        for a, b in (("UVLO", "OVP"), ("VOUT", "VIN"), ("UVLO 上升阈值", "欠压锁定下降阈值")):
            with self.subTest(a=a, b=b):
                old, new = self.target(a, "2.5 V"), self.target(b, "2.9 V")
                for card in (old, new):
                    card.update(title="共同的规格标题", body=card["body"] + "\n核对提示：共同说明")
                profiles = [core_intake._profile(card["body"], card["title"]) for card in (new, old)]
                self.assertEqual(core_intake._similarity(*profiles), 0)
                self.assertEqual(self.audit(new, old)["verdict"], "clean")
        body = "指标项：UVLO\n目标规格：2.5 V\n测试工况：原文未注明完整工况\n核对提示：TT"
        self.assertEqual(core_intake._profile(body, "")["terms"], {"uvlo", "tt"})
        self.assertEqual(core_intake._profile("指标项: 欠压锁定 上升阈值\r\n目标规格: 2.5 V", "")["spec_item"],
                         "uvlo上升阈值")

    def test_combine_checked_respects_duplicates_separators_and_omissions(self):
        for addition, limit, expected, omitted in (
            ("原文", 2, "原文", False), ("补充", 5, "原文\n补充", False),
            ("补充", 4, "原文", True), ("原文，补充", 5, "原文，补充", False),
            ("补充。后续条款。", 6, "原文\n补充。", True), ("很长的前提。好。", 5, "原文", True),
        ):
            with self.subTest(addition=addition, limit=limit):
                self.assertEqual(core_intake._combine_checked("原文", addition, limit), (expected, omitted))
                self.assertEqual(core_intake._combine("原文", addition, limit), expected)

    def test_merge_never_discards_new_scope_or_body(self):
        for body, scope in (("文" * 32000, "TT"), ("已有说明", "域" * 2000)):
            with self.subTest(body_len=len(body), scope_len=len(scope)):
                old = dict(title="电源启动策略", body=body, scope=scope)
                result = self.audit(dict(title=old["title"], body="补充说明", scope="新版本"), old)
                self.assertEqual(result["verdict"], "needs_detail")
                self.assertIsNone(result["combined"])
                self.assertIn("与 K001 主题重合，但合并后超出字段长度上限无法完整保留新增适用范围或补充条款，请精简后手动合并修订。",
                              result["questions"])
                self.assertEqual(self.audit(old, old)["verdict"], "merge")

    def test_partial_fit_is_not_a_merge_but_exact_fit_keeps_tags_and_nullable_fields(self):
        title = "输出信号复核"
        tags = [f"标签{i}" for i in range(23)]
        old = dict(title=title, body="甲" * 31996, scope="乙" * 1996, tags=tags)
        candidate = dict(title=title, body="补充。不能截断工况。", scope="温度。更多说明。", tags=["标签0", "一", "二"])
        result = self.audit(candidate, old)
        self.assertEqual(result["verdict"], "needs_detail")
        self.assertIsNone(result["combined"])
        combined = self.audit(dict(candidate, body="补充。", scope="温度。"), old)["combined"]
        self.assertEqual(combined["body"], old["body"] + "\n补充。")
        self.assertEqual(combined["scope"], old["scope"] + "\n温度。")
        self.assertEqual(combined["tags"], tags + ["一"])
        nullable = dict(body="复核信号。", title=None, scope=None, tags=None)
        combined = self.audit(dict(body=nullable["body"], scope="满载", tags=["信号"]), nullable)["combined"]
        self.assertEqual((combined["scope"], combined["tags"]), ("满载", ["信号"]))
        self.assertTrue(combined["title"])


class LocalFileChecks(unittest.TestCase):
    def test_only_cloud_placeholders_can_be_reparse_points(self):
        path = Mock()
        path.is_symlink.return_value = path.is_junction.return_value = False
        info = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400)
        self.assertTrue(runner._is_disallowed_reparse(path, info))  # Unknown tag.
        for variant in range(16):
            info.st_reparse_tag = 0x9000001A | (variant << 12)
            self.assertFalse(runner._is_disallowed_reparse(path, info))
        for tag in (0, 0x9000001B, 0x9001001A, 0xA0000003, 0xA000000C):
            info.st_reparse_tag = tag
            self.assertTrue(runner._is_disallowed_reparse(path, info))
        info.st_reparse_tag = 0x9000001A
        for predicate in (path.is_symlink, path.is_junction):
            predicate.return_value = True
            self.assertTrue(runner._is_disallowed_reparse(path, info))
            predicate.return_value = False
        info.st_mode = stat.S_IFLNK
        self.assertTrue(runner._is_disallowed_reparse(path, info))

    def test_cloud_files_and_parents_use_the_same_checks_across_readers(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        guide = root / "docs" / "guide.txt"
        config = root / "AW-Workers" / "config.json"
        routes = root / model_router.ROUTES
        for path in (guide, config, routes):
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'{"model":"fixture"}')
        lstat = Path.lstat
        invalid = set()

        def metadata(path):
            info = lstat(path)
            if not path.is_relative_to(root):
                return info
            return SimpleNamespace(st_mode=info.st_mode, st_nlink=info.st_nlink, st_size=info.st_size,
                                   st_dev=info.st_dev, st_ino=info.st_ino, st_file_attributes=0x400,
                                   st_reparse_tag=0xA0000003 if path in invalid else 0x9000F01A)

        def assert_rejected():
            self.assertIsNone(server._read_regular_package_file(guide))
            self.assertIsNone(runner._plain_path(guide, file=True))
            with self.assertRaises(ValueError):
                runner._read_model_config(root)
            with self.assertRaises(ValueError):
                model_router._check_path(routes)
            with self.assertRaises(ValueError):
                core_sysread._checked(guide, file=True)

        with patch.object(Path, "lstat", metadata):
            self.assertEqual(server._read_regular_package_file(guide), guide.read_bytes())
            self.assertIsNotNone(runner._plain_path(guide.parent))
            self.assertIsNotNone(runner._plain_path(guide, file=True))
            self.assertEqual(runner._read_model_config(root), {"model": "fixture"})
            self.assertIsNotNone(model_router._check_path(routes))
            self.assertEqual(list(core_sysread._tree(root, core_sysread._limits(5))),
                             [("docs/guide.txt", guide.stat().st_size)])
            self.assertEqual(core_sysread._file(root, "docs/guide.txt")[0], guide.read_text())
            for invalid in ({root}, {guide, config, routes}):
                with self.subTest(invalid=invalid):
                    assert_rejected()
            invalid.clear()
            with patch.object(Path, "resolve", return_value=root / "redirected"):
                assert_rejected()
                self.assertIsNone(runner._plain_path(guide.parent))
                with self.assertRaises(ValueError):
                    model_router._check_path(root / model_router.VAULT, create=True)

    def test_system_reads_block_workbench_data_in_any_directory(self):
        for name in ("AW-PMIC-Workbench", "aw-pmic-workbench", "Aw-Pmic-WorkBench"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                core_sysread.relative(f"project/{name}/notes.txt")


class LocalService(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="aw-pmic-local-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.executor = Mock(side_effect=AssertionError("unexpected external execution"))
        self.addCleanup(self.executor.assert_not_called)
        desk = jobs.Desk(self.root / "desk", execute=self.executor, enabled=True)
        self.addCleanup(desk.close)
        self.core = core_service.CoreService(desk, self.root / "knowledge")
        self.addCleanup(self.core.close)
        self.reviews = self.core.reviews
        self.gate = self.reviews.gate
        self.pid = self.project("参考源")

    def project(self, name):
        return self.core.operate(dict(action="project", name=name, requestId=uuid4().hex))["id"]

    def change(self, action, **fields):
        request = dict(action=action, projectId=self.pid, requestId=uuid4().hex)
        return self.core.operate(dict(request, **fields))


class KnowledgeConversion(LocalService):
    def test_more_than_32_conflicts_return_the_complete_local_audit_without_model(self):
        for i in range(33):
            self.change("capture", kind="target", body=f"UVLO={i + 1} V", state="active")
        with (patch.object(self.core, "_advisory_json") as advise,
              patch.object(self.core, "_protect_material", wraps=self.core._protect_material) as protect):
            for mode in (False, True):
                self.core.pmic_only = mode
                result = self.core.operate(dict(action="analyzeKnowledge", projectId=self.pid,
                                                kind="target", body="UVLO=0.5 V"))
                self.assertEqual(result["source"], "template")
                self.assertEqual(len(result["conflicts"]), 33)
                self.assertEqual(protect.call_args.args[0], result)
            advise.assert_not_called()
            result = self.core.operate(dict(action="analyzeKnowledge", projectId=self.pid,
                                            kind="target", body="UVLO=1 V"))
            self.assertEqual(len(result["conflicts"]), 32)
            advise.assert_called_once()

    def head(self, receipt, pid=None):
        cards = self.core.view(pid or self.pid)["cards"]
        return next(c for c in cards if c["id"] == receipt["id"])

    def convert(self, card, library, **fields):
        return self.change("convertKnowledgeCard", cardId=card["id"], targetLibrary=library, **fields)

    def assert_copy(self, source, library, code, **options):
        request = uuid4().hex
        receipt = self.convert(source, library, requestId=request, **options)
        self.assertEqual(receipt, dict(
            ok=True, id=receipt["id"], code=code, rev=1, library=library, state="draft",
            sourceId=source["id"], sourceCode=source["code"], sourceRev=source["rev"],
        ))
        self.assertNotEqual(receipt["id"], source["id"])
        self.assertEqual(self.convert(source, library, requestId=request, **options), receipt)
        copy = self.head(receipt, options.get("projectId"))
        self.assertEqual((copy["library"], copy["state"], copy["refs"]), (library, "draft", []))
        self.assertFalse(copy.get("shared"))
        self.assertEqual(copy["body"], self.head(source)["body"])
        return copy

    def test_round_trip_is_a_private_draft_with_current_source_revision(self):
        parent = self.change("capture", body="偏置依据", state="active")
        original = self.change("capture", body="VREF 1.20 V", scope="室温", source="台架",
                               state="active", refs=[pin(parent)])
        original = self.change("revise", **pin(original), body="VREF 1.21 V", reason="复测")
        personal = self.assert_copy(original, "personal", "M001")
        self.assertEqual(personal["scope"], "室温")
        self.assertEqual(personal["source"], "台架\n源自项目《参考源》· K002@r2（跨项目复用前请核对通用工况）")
        self.assertEqual(self.head(original)["refs"], [pin(parent)])
        other = self.project("负载")
        project = self.assert_copy(personal, "project", "K001", projectId=other)
        self.assertEqual(project["source"], personal["source"] + "\n源自本人知识 M001@r1（启用前请核对本项目指标与工况）")
        self.assertEqual({c["id"] for c in self.core.view(other)["cards"]}, {personal["id"], project["id"]})
        self.assertEqual(len(self.core.view(self.pid)["cards"]), 3)

    def test_stale_and_draft_warnings_preserve_trace_within_editor_limits(self):
        prefix = "[原项目卡状态：待核或需复查 · 复用前须重新核验]\n"
        pending = self.change("capture", body="待核", scope="甲" * 2000, source="乙" * 2000)
        copy = self.assert_copy(pending, "personal", "M001")
        self.assertTrue(copy["scope"].startswith(prefix + "甲"))
        self.assertTrue(copy["source"].endswith("源自项目《参考源》· K001@r1（跨项目复用前请核对通用工况）"))
        for field in ("source", "scope"):
            self.assertLessEqual(len(copy[field]), 2000)
        ref = self.change("capture", body="原始参考", state="active")
        dependent = self.change("capture", body="派生值", state="active", scope="高温", refs=[pin(ref)])
        self.change("revise", **pin(ref), body="更新参考", reason="重测")
        self.assertTrue(self.head(dependent)["stale"])
        # Exercise the store's own graph check even without caller-supplied stale IDs.
        copy = self.core.store.convert_card(self.pid, dependent["id"], target_library="personal",
                                            request_id=uuid4().hex)
        self.assertEqual(self.head(copy)["scope"], prefix + "高温")
        # A delivery invalidated by a changed drawing is stale only in the service snapshot.
        view = self.core.view(self.pid)
        next(c for c in view["cards"] if c["id"] == ref["id"])["stale"] = True
        with patch.object(self.core, "view", return_value=view):
            copy = self.convert(ref, "personal")
        self.assertTrue(self.head(copy)["scope"].startswith(prefix.rstrip()))

    def test_conversion_rejects_wrong_library_project_retired_and_reused_request(self):
        card = self.change("capture", body="输入限值", state="active")
        request = uuid4().hex
        mine = self.convert(card, "personal", requestId=request)
        for source, target, options in (
            (card, "personal", dict(projectId=self.project("其他项目"))),
            (card, "personal", dict(requestId="bad")),
            (card, "wrong", {}), (card, "project", {}), (mine, "personal", {}),
            (mine, "project", dict(requestId=request)),
        ):
            with self.subTest(target=target, options=options), self.assertRaises(ValueError):
                self.convert(source, target, **options)
        for source, target in ((card, "personal"), (mine, "project")):
            self.change("retire", **pin(source), reason="取消")
            with self.assertRaisesRegex(ValueError, "撤回"):
                self.convert(source, target)
        self.assertEqual(self.convert(card, "personal", requestId=request), mine)
        self.assertEqual(len(self.core.view(self.pid)["cards"]), 2)

    def audit(self, body, **fields):
        candidate = dict(dict(body=body, library="personal"), **fields)
        result = self.core.operate(dict(action="analyzeKnowledge", projectId=self.pid, candidate=candidate))
        self.assertEqual((result["source"], result["engine"]), ("template", "本机工程规则"))
        return result

    def test_personal_audit_never_calls_model_and_merge_revises_only_m001(self):
        project = self.change("capture", body="VREF 1.25 V", state="active")
        mine = self.change("capture", body="VREF 1.20 V", library="personal", state="active")
        rule = self.change("capture", body="禁止自动重试", library="personal", state="active")
        with patch.object(self.core, "_advisory_json") as advisory:
            for text, old in (("VREF 1.25 V", mine), ("VREF 1.20 A", mine), ("允许自动重试", rule)):
                with self.subTest(text=text):
                    audit = self.audit(text)
                    self.assertEqual(audit["verdict"], "conflict")
                    self.assertEqual([c["code"] for c in audit["conflicts"]], [old["code"]])
            self.assertEqual(self.audit("不确定是否有噪声？")["verdict"], "clean")
            self.assertEqual(self.audit("VREF 1.25 V", targetId=mine["id"])["verdict"], "clean")
            for target, library in ((project["id"], "personal"), (mine["id"], "project"),
                                    ("K-" + uuid4().hex, "personal")):
                with self.assertRaises(ValueError):
                    self.audit("核查", library=library, targetId=target)
            self.assertEqual(self.audit("VREF 1200 mV")["verdict"], "merge")
            result = self.audit("VREF 1.20 V，补测温漂")
            self.assertEqual(result["verdict"], "merge")
            combined = result["combined"]
            self.assertEqual((combined["targetId"], combined["targetCode"], combined["targetRev"]),
                             (mine["id"], "M001", 1))
            advisory.assert_not_called()
        with self.assertRaisesRegex(ValueError, "归属"):
            self.change("revise", **pin(mine), library="project", body=combined["body"], reason="禁止转库")
        revised = self.change("revise", id=combined["targetId"], rev=combined["targetRev"],
                              library="personal", body=combined["body"], reason="合并观察", checkProjectConflict=True)
        self.assertEqual((revised["code"], revised["rev"]), ("M001", 2))
        self.assertIn("补测温漂", self.head(mine)["body"])
        self.assertEqual(self.head(project)["rev"], 1)

    def test_strict_guard_checks_effective_library_for_capture_activate_and_revise(self):
        self.change("capture", body="过冲 ≤ 50 V", state="active", library="personal")
        bad = "过冲 52.4 V"
        pending = self.change("capture", body=bad, library="personal")
        other = self.change("capture", body="纹波 10 mV", state="active", library="personal")
        for action, args in (
            ("capture", dict(body=bad, library="personal")),
            ("activate", dict(pin(pending), reason="启用")),
            ("revise", dict(pin(other), body=bad, reason="更新")),
        ):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "M001"):
                self.change(action, checkProjectConflict=True, confirmConflict=True, **args)
        self.assertEqual(self.head(pending)["state"], "draft")
        self.assertEqual(self.head(other)["rev"], 1)
        self.change("capture", body=bad, checkProjectConflict=True)

    def test_personal_sentinel_does_not_hide_mixed_projects_or_outdated_heads(self):
        active = dict(id="K-" + uuid4().hex, code="K001", projectId=self.pid, body="纹波 25 mV", state="active")
        mine = dict(active, id="K-" + uuid4().hex, code="M001", projectId="__personal__", library="personal")
        candidate = dict(body="纹波 35 mV", library="personal")
        for fields in (dict(stale=True), dict(state="draft"), dict(state="retired")):
            result = core_intake.analyze_knowledge(candidate, [active, dict(mine, **fields)])
            self.assertEqual(result["verdict"], "clean")
        self.assertEqual(core_intake.analyze_knowledge(candidate, [active, mine])["conflicts"][0]["code"], "M001")
        for pid in (None, "P-" + uuid4().hex):
            extra = dict(active, id="K-" + uuid4().hex, projectId=pid)
            with self.assertRaisesRegex(ValueError, "同一项目"):
                core_intake.analyze_knowledge(candidate, [active, mine, extra])


class LocalSources(LocalService):
    def setUp(self):
        super().setUp()
        self.geometry = dict(
            schema="aw.design.geometry.v1",
            layout=dict(bbox=[0, 0, 5, 5], shapes=[dict(type="rect", bbox=[1, 2, 3, 4])]),
            wave=core_wave.summarize("t [us],V(out) [V]\n0,0\n1,1.2\n2,1.1"),
        )
        self.source = dict(libCellView="TEST/VREF/layout", designPath="/private_vref/layout",
                           geometryFile="private_vref.json", wavePath="/private_vref/psf",
                           simCondition="TT 27°C", waveFile="private_vref.csv", verifyHint="仅供本机复核")

    def stage(self, **fields):
        return self.change("stage", proposal=proposal(**fields))

    def approve(self, item):
        return self.change("decide", **pin(item), sha=item["sha"], decision="approve", confirmed=True,
                           ackUnknown=True, note="仅接收材料")

    def detail(self, item):
        return self.reviews.detail(self.pid, item["id"])

    def assert_public(self, payload):
        wire = json.dumps(payload, ensure_ascii=False)
        for secret in ("sourceMeta", "localSource", *self.source.values()):
            self.assertNotIn(secret, wire)

    def test_stage_extracts_before_validation_and_sealing_then_inherits_by_revision(self):
        geometry = dict(self.geometry, sourceMeta=dict(self.source, designPath="/old", exporter="ignore"),
                        localSource=dict(waveFile="private_vref.csv"))
        data = proposal(geometry=geometry, localSource=dict(designPath="  /private_vref/layout  "))
        original, request = deepcopy(data), uuid4().hex
        item = self.change("stage", proposal=data, requestId=request)
        self.assertEqual(data, original)
        self.assertEqual(self.change("stage", proposal=data, requestId=request), item)
        with self.assertRaises(ValueError):
            self.change("stage", proposal=dict(data, localSource=dict(designPath="/other")), requestId=request)
        detail = self.detail(item)
        self.assertEqual(detail["geometry"], self.geometry)
        self.assertEqual(detail["localSource"], self.source)
        self.assertEqual(self.reviews.listing(self.pid)["items"][0]["localSource"], self.source)
        _, material, pure = design_gate._material(proposal_without_domain(self.geometry))
        digest = design_gate._sha(pure)
        self.assertEqual(detail["geometryHash"], digest)
        self.assertEqual(item["sha"], design_gate._seal(self.pid, item["id"], 1, material, digest))
        revised = self.stage(**pin(item), geometry=self.geometry)
        self.assertEqual(revised["rev"], 2)
        self.assertEqual(self.detail(revised)["localSource"], self.source)
        self.approve(revised)
        self.assertEqual(self.detail(revised)["localSource"], self.source)
        next_major = self.stage(baseHash=revised["sha"])
        self.assertEqual((self.detail(next_major)["major"], next_major["rev"]), (2, 1))
        expected = {k: self.source[k] for k in ("libCellView", "designPath")}
        self.assertEqual(self.detail(next_major)["localSource"], expected)
        cleared = self.stage(**pin(next_major), baseHash=revised["sha"], geometry=geometry, localSource={})
        self.assertEqual(self.detail(cleared)["localSource"], {})

    def test_update_preserves_approval_archive_and_refreshes_offline_export(self):
        item = self.stage(geometry=self.geometry)
        self.assertEqual(self.detail(item)["localSource"], {})
        self.change("updateLocalSource", **pin(item), localSource=self.source)
        self.assertEqual(self.detail(item)["sha"], item["sha"])
        approval = self.approve(item)
        page = self.reviews.root / approval["artifact"]
        archive = page.with_name("material.json")
        original = archive.read_bytes()
        before = self.detail(item)
        self.assertEqual(before["localSource"], self.source)
        updated = dict(designPath="/changed", waveFile="new.csv")
        request = uuid4().hex
        for _ in range(2):
            receipt = self.change("updateLocalSource", **pin(item), requestId=request, localSource=updated)
            self.assertEqual(receipt, dict(ok=True, **pin(item), localSource=updated))
        with self.assertRaises(ValueError):
            self.change("updateLocalSource", **pin(item), requestId=request, localSource={})
        self.assertEqual(self.detail(item), dict(before, localSource=updated))
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(self.reviews.recover_archives(), [])
        offline, _ = self.reviews.export(self.pid, item["id"], sha=item["sha"], rev="1")
        record = json.loads(offline.split(b'id="aw-material">', 1)[1].split(b"</script>", 1)[0])
        self.assertEqual(record["localSource"], updated)
        self.assertEqual(record["sha"], item["sha"])

    def test_inherited_fields_merge_with_metadata_and_explicit_fields_in_new_revisions(self):
        first = self.stage(localSource=self.source)
        self.approve(first)
        defaults = dict(designPath="/geometry", wavePath="/new", simCondition=25, waveFile="a\x00b")
        second = self.stage(baseHash=first["sha"], geometry=dict(self.geometry, sourceMeta=defaults),
                            localSource=dict(designPath="/explicit"))
        expected = dict(designPath="/explicit", wavePath="/new")
        self.assertEqual(self.detail(second)["localSource"], expected)
        self.change("updateLocalSource", **pin(first), localSource=dict(designPath="/historical"))
        self.assertEqual(self.detail(second)["localSource"], expected)
        sketch = self.gate.save_sandbox(self.pid, proposal(localSource=self.source), uuid4().hex)
        request = uuid4().hex
        edit = proposal(**pin(sketch), geometry=dict(self.geometry, sourceMeta=dict(waveFile="new.csv")))
        revised = self.gate.save_sandbox(self.pid, edit, request)
        self.assertEqual(self.detail(revised)["localSource"], dict(self.source, waveFile="new.csv"))
        with self.assertRaises(ValueError):
            self.gate.save_sandbox(self.pid, dict(edit, localSource={}), request)
        with self.assertRaises(ValueError):
            self.change("updateLocalSource", **pin(sketch), localSource={})
        self.gate.delete_sandbox(self.pid, revised["id"], uuid4().hex, rev=revised["rev"])
        with self.gate._open() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM local_sources WHERE id=?", (sketch["id"],)).fetchone())

    def test_sandbox_metadata_is_not_in_the_signed_sketch_or_handoff(self):
        geometry = dict(self.geometry, localSource=self.source)
        sketch = proposal(geometry=geometry)
        request = uuid4().hex
        item = self.change("saveSandbox", sketch=sketch, requestId=request)
        self.assertEqual(self.change("stageSandbox", proposal=sketch, requestId=request), item)
        changed = proposal(geometry=dict(self.geometry, sourceMeta=dict(self.source, wavePath="/other")))
        with self.assertRaises(ValueError):
            self.change("saveSandbox", sketch=changed, requestId=request)
        self.assertEqual(self.detail(item)["localSource"], self.source)
        self.assertEqual(self.reviews.listing(self.pid)["sandboxes"][0]["localSource"], self.source)
        _, material, pure = design_gate._material(dict(proposal_without_domain(self.geometry), parameters=[]))
        expected = design_gate._sandbox_seal(self.pid, item["id"], 1, material, design_gate._sha(pure))
        self.assertEqual(item["sha"], expected)
        envelope = self.gate.sketch_envelope(self.pid, item["id"])
        self.assert_public(envelope)
        self.assertEqual(envelope["geometry"], self.geometry)
        self.change("updateLocalSource", **pin(item), localSource=dict(wavePath=" /moved "))
        self.assertEqual(self.detail(item)["localSource"], {"wavePath": "/moved"})
        self.assertEqual(self.detail(item)["sha"], expected)
        self.assertEqual(self.gate.sketch_envelope(self.pid, item["id"]), envelope)
        self.change("updateLocalSource", **pin(item), localSource={})
        self.assertEqual(self.detail(item)["localSource"], {})

    def test_publication_and_receive_never_expose_local_locator_or_allow_peer_edits(self):
        member = dict(memberId="owner", name="设计", domains=["circuit"], projectId=self.pid)
        with patch.object(self.gate, "identity", return_value=member):
            item = self.stage(geometry=dict(self.geometry, sourceMeta=self.source))
            self.approve(item)
            self.assertEqual(self.detail(item)["localSource"], self.source)
            payload = self.gate.publication(self.pid, item["id"], item["rev"], item["sha"])
            self.assert_public(payload)
            self.change("updateLocalSource", **pin(item), localSource={})
            self.assertEqual(self.gate.publication(self.pid, item["id"], item["rev"], item["sha"]), payload)
        peer = design_gate.ReviewGate(self.root / "peer")
        pid = "P-" + uuid4().hex
        for bad in (dict(payload, localSource=self.source),
                    dict(payload, material=dict(payload["material"], localSource=self.source))):
            with self.assertRaises(ValueError):
                peer.receive(pid, bad, member)
        for field in ("sourceMeta", "localSource"):
            geometry = dict(payload["geometry"], **{field: self.source})
            digest = design_gate._sha(design_gate._dump(geometry))
            seal = design_gate._seal(self.pid, item["id"], item["rev"], payload["material"], digest)
            with self.assertRaisesRegex(ValueError, "本机原始文件位置"):
                peer.receive(pid, dict(payload, geometry=geometry, geometryHash=digest, sha=seal), member)
        peer.receive(pid, payload, member)
        received = peer.detail(pid, item["id"])
        self.assertEqual((received["origin"], received["sha"]), ("peer", item["sha"]))
        self.assert_public(received)
        self.assert_public(peer.view(pid))
        with self.assertRaisesRegex(ValueError, "同事的交接版为只读"):
            peer.update_local_source(pid, item["id"], item["rev"], self.source, uuid4().hex)

    def test_nested_locators_cannot_travel_as_layout_or_wave_extensions(self):
        for name in ("localSource", "sourceMeta"):
            geometry = deepcopy(self.geometry)
            geometry["layout"]["shapes"][0][name] = self.source
            with self.assertRaisesRegex(ValueError, "本机原始文件位置"):
                self.stage(geometry=geometry)
            wave = dict(self.geometry["wave"], **{name: self.source})
            with self.assertRaisesRegex(ValueError, "本机原始文件位置"):
                self.change("saveSandbox", sketch=proposal(geometry=dict(self.geometry, wave=wave)))
        self.assertEqual(self.gate.view(self.pid), [])
        self.assertEqual(self.gate.list_sandboxes(self.pid), [])

    def test_invalid_and_cleared_sources_and_rev_checks(self):
        limits = dict(libCellView=240, designPath=512, geometryFile=240, wavePath=512,
                      simCondition=240, waveFile=240, verifyHint=500)
        maximum = {k: "甲" * n for k, n in limits.items()}
        item = self.stage(localSource=maximum)
        invalid = [[], "abc", dict(path="unknown"), dict(waveFile=True), dict(simCondition="a\x00b"),
                   dict(verifyHint="\u202e")] + [{k: value + "乙"} for k, value in maximum.items()]
        for source in invalid:
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.change("updateLocalSource", **pin(item), localSource=source)
        for target in (dict(id=item["id"], rev=2), dict(id="D-" + uuid4().hex, rev=1),
                       dict(pin(item), projectId=self.project("副项目"))):
            with self.assertRaises(ValueError):
                self.change("updateLocalSource", **target, localSource={})
        self.assertEqual(self.detail(item)["localSource"], maximum)
        self.change("updateLocalSource", **pin(item), localSource=dict(waveFile="   "))
        with self.gate._open() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM local_sources").fetchone())

    def test_legacy_database_reads_without_migration_until_a_write_and_project_cleanup(self):
        item = self.stage()
        self.approve(item)
        with self.gate._open(write=True) as db:
            db.execute("DROP TABLE local_sources")
            db.execute("DROP TABLE design_seats")
        self.assertEqual(self.detail(item)["localSource"], {})
        self.assertEqual(self.gate.view(self.pid)[0]["localSource"], {})
        with self.gate._open() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='local_sources'").fetchone())
        self.change("updateLocalSource", **pin(item), localSource=self.source)
        newer = self.stage(baseHash=item["sha"])
        self.assertEqual(self.detail(newer)["localSource"], {k: self.source[k] for k in ("libCellView", "designPath")})
        other = self.project("保留项目")
        kept = self.change("stage", projectId=other, proposal=proposal(localSource=self.source))
        self.gate.delete_project(self.pid)
        with self.gate._open() as db:
            rows = [tuple(r) for r in db.execute("SELECT project,id,rev FROM local_sources")]
        self.assertEqual(rows, [(other, kept["id"], 1)])


def proposal_without_domain(geometry):
    data = proposal(geometry=geometry)
    del data["domain"]
    return data


if __name__ == "__main__":
    unittest.main()
