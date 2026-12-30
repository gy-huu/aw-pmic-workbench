"""Synthetic knowledge, Office packages, review data and CSV. No production services."""

from io import BytesIO
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_capture as capture
import core_intake as intake
import core_review
import core_wave as wave
import design_gate as gate


class JointKnowledge(unittest.TestCase):
    def audit(self, title, body, old_title, old_body):
        old = dict(id="K-" + "a" * 32, code="K001", rev=1, state="active", title=old_title, body=old_body)
        return intake.analyze_knowledge(dict(title=title, body=body), [old])

    def assert_conflict(self, *fields):
        result = self.audit(*fields)
        self.assertEqual(result["verdict"], "conflict")
        self.assertIsNone(result["combined"])
        self.assertEqual([c["code"] for c in result["conflicts"]], ["K001"])

    def test_title_supplies_missing_object_and_matches_inline_signals(self):
        for action in ("启用", "使用"):
            with self.subTest(action=action):
                self.assert_conflict("PFM 模式", "必须" + action, "PFM 模式", "禁止" + action)
                self.assert_conflict("PFM 模式", "必须" + action, "", "PFM 模式禁止" + action)
                self.assert_conflict("", "PFM 模式禁止" + action, "PFM 模式", "必须" + action)
        self.assertEqual(intake._profile("必须启用", "PFM 模式")["directives"], {("pfm模式", True)})

    def test_bare_actions_bind_to_the_named_pin(self):
        for action in "下拉 上拉 拉高 拉低 反相 短接 浮空 悬空 接地 开启 关闭 打开 关断 导通 截止 旁路 使能 禁用".split():
            with self.subTest(action=action):
                positive, negative = "必须" + action, "禁止" + action
                self.assert_conflict("PG 引脚", positive, "PG 引脚", negative)
                self.assertEqual(self.audit("PG 引脚", positive, "EN 引脚", negative)["verdict"], "clean")
        self.assertEqual(intake._profile("必须下拉", "PG 引脚")["directives"], {("pg引脚下拉", True)})
        self.assert_conflict("PG 引脚", "必须下拉", "其他说明", "PG 引脚禁止下拉")

    def test_only_short_modal_free_titles_supply_missing_subjects(self):
        for title in ("", "X", "X" * 25, "必须使用 PFM"):
            with self.subTest(title=title):
                self.assertEqual(intake._profile("必须启用", title)["directives"],
                                 intake._profile("", title)["directives"])
        self.assertEqual(intake._profile("必须启用", "X" * 24)["directives"], {("x" * 24, True)})
        self.assertFalse(intake._profile("并非必须启用", "PFM 模式")["directives"])

    def test_title_threshold_range_and_independent_condition_clauses(self):
        for title, low, high in (
            ("输出纹波", "<= 10 mV", "<= 20 mV"),
            ("输出纹波", "10 mV ~ 20 mV", "10 mV ~ 30 mV"),
            ("输出电压", "= 1.2 V", "= 1.3 V"),
            ("输出纹波", "VIN=5 V\n<= 10 mV", "VIN=5 V；<= 20 mV"),
            ("输出纹波", "<= 10 mV，VIN=5 V", "输出纹波 ≤ 20 mV，VIN=5 V"),
        ):
            with self.subTest(title=title, low=low):
                self.assert_conflict(title, low, title, high)
        result = self.audit("输出纹波", "<= 10 mV", "输出纹波", "≤ 0.01 V")
        self.assertEqual(result["verdict"], "merge")
        self.assertIn("纹波", result["suggestedTags"])

    def test_keep_named_metrics_and_ignore_overlong_title(self):
        metrics = intake._profile("VIN=5 V", "输出纹波")["metrics"]
        self.assertEqual(metrics, intake._profile("VIN=5 V", "")["metrics"])
        self.assertFalse(intake._profile("<= 10 mV", "甲" * 29 + "输出纹波")["metrics"])
        self.assertTrue(intake._profile("<= 10 mV", "甲" * 28 + "输出纹波")["metrics"])


def office(name, part, xml):
    data = BytesIO()
    with ZipFile(data, "w") as package:
        package.writestr(part, xml)
    return capture.parse_spec_document(name, data.getvalue())


def word(body):
    return office("spec.docx", "word/document.xml",
                  '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                  f"<w:body>{body}</w:body></w:document>")


class DocumentMetrics(unittest.TestCase):
    def test_absolute_values_match_in_prose_numbered_list_and_markdown(self):
        text = ("| 参数 | 最大 | 工况 |\n| --- | --- | --- |\n| |VOS| | 1 mV | TT |\n\n"
                "|VOS| ≤ 1 mV @ TT\n1. |VOS| ≤ 1.5 mV @ TT\n|VOS| ≤ 3 mV @ FF")
        for ext in (".txt", ".md"):
            with self.subTest(ext=ext):
                parsed = capture.parse_spec_document("spec" + ext, text.encode())
                metrics = capture.organize_spec_document(parsed)["metrics"]
                self.assertEqual([m["name"] for m in metrics], ["|VOS|"] * 4)
                self.assertEqual([m["condition"] for m in metrics], ["TT", "TT", "TT", "FF"])
                self.assertEqual([m["target"] for m in metrics], ["最大 1 mV", "≤ 1 mV", "≤ 1.5 mV", "≤ 3 mV"])
                for m in metrics[:3]:
                    self.assertTrue(m["needsCheck"])
                    self.assertIn("同指标存在不同数值", m["checkReason"])
                self.assertNotIn("不同数值", metrics[3]["checkReason"])

    def test_compact_markdown_and_other_absolute_symbols(self):
        text = ("|Parameter|Target|Condition|\n|---|---|---|\n|VOUT|1 mV|TT|\n"
                "| |ΔV_1| | 2 mV | FF |\n| |A/B| | 3 mV | SS |")
        metrics = capture.organize_spec_document(capture.parse_spec_document("spec.md", text.encode()))["metrics"]
        self.assertEqual([(m["name"], m["target"]) for m in metrics],
                         [("VOUT", "Target 1 mV"), ("|ΔV_1|", "Target 2 mV"), ("|A/B|", "Target 3 mV")])

    def test_line_gaps_and_pdf_page_boundaries_end_tables(self):
        for prefix in ("", "p.1 "):
            with self.subTest(prefix=prefix):
                blocks = [dict(kind="paragraph", loc=f"[{prefix}行{n}]", text=line) for n, line in (
                    (1, "| 参数 | 最大 | 工况 |"), (2, "| A | 1 mV | TT |"), (4, "| B | 2 mV | TT |"),
                    (5, "1. |VOS| ≤ 1.5 mV @ TT"), (6, "| 参数 | 最小 | 工况 |"),
                )]
                blocks.append(dict(kind="paragraph", loc="[p.2 行7]", text="| C | 3 mV | TT |"))
                originals = {}
                metrics = capture._collect_specs(blocks, originals)[0]
                self.assertEqual([m["target"] for m in metrics], ["最大 1 mV", "2 mV", "≤ 1.5 mV", "3 mV"])
                self.assertEqual(metrics[2]["name"], "|VOS|")
                self.assertEqual(set(originals), {blocks[1]["loc"]})

    def test_word_paragraphs_and_headings_do_not_define_pipe_columns(self):
        parsed = word('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
                      '<w:r><w:t>输入|通道|偏差 ≤ 2 mV @ TT</w:t></w:r></w:p>'
                      '<w:p><w:r><w:t>输出|通道|偏差 ≤ 3 mV @ TT</w:t></w:r></w:p>'
                      '<w:p><w:r><w:t>1. |VOS| ≤ 1.5 mV @ TT</w:t></w:r></w:p>')
        metrics = capture.organize_spec_document(parsed)["metrics"]
        self.assertEqual([m["name"] for m in metrics], ["输入|通道|偏差", "输出|通道|偏差", "|VOS|"])

    def test_word_grid_before_and_span_preserve_value_and_condition_columns(self):
        def cell(text, span=1):
            return (f'<w:tc><w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>'
                    f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>")

        def row(before, *cells):
            return f'<w:tr><w:trPr><w:gridBefore w:val="{before}"/></w:trPr>{"".join(cells)}</w:tr>'

        header = row(0, *(cell(h) for h in ("序号", "参数", "备注", "最大", "工况")))
        data = row(1, cell("|VOS|", 2), cell("1 mV"), cell("TT"))
        parsed = word(f"<w:tbl>{header}{data}</w:tbl>")
        self.assertEqual(parsed["blocks"][1]["cells"], ["", "|VOS|", "", "1 mV", "TT"])
        metric, = capture.organize_spec_document(parsed)["metrics"]
        self.assertEqual((metric["name"], metric["target"], metric["condition"]), ("|VOS|", "最大 1 mV", "TT"))
        for given, before, span in ((99, 32, 32), (-2, 0, 1), ("bad", 0, 1)):
            with self.subTest(given=given):
                body = row(given, cell("x", given), cell("y"))
                cells = word(f"<w:tbl>{body}</w:tbl>")["blocks"][0]["cells"]
                self.assertEqual(cells, [""] * before + ["x"] + [""] * (span - 1) + ["y"])

    def test_xlsx_mixed_visibility_warns_without_propagating_hidden_anchors(self):
        for ref, mixed in (("A1:C1", True), ("A1:B1", False), ("C1:D1", False), ("B1:AA2", True)):
            with self.subTest(ref=ref):
                parsed = office("spec.xlsx", "xl/worksheets/sheet1.xml", f"""
                    <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                      <cols><col min="1" max="2" hidden="1"/></cols>
                      <sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>HIDDEN</t></is></c>
                        <c r="E1"><v>42</v></c></row></sheetData>
                      <mergeCells><mergeCell ref="{ref}"/></mergeCells>
                    </worksheet>""")
                warning = "sheet1 含跨隐藏列的合并单元格，已跳过隐藏列锚点内容，请人工核对列对齐"
                self.assertEqual(warning in parsed["warnings"], mixed)
                self.assertEqual(parsed["blocks"][0]["cells"], ["", "", "", "", "42"])
                self.assertNotIn("HIDDEN", str(parsed))


class LocalReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pid = "P-" + uuid4().hex
        self.removed = Mock(return_value=False)
        core = SimpleNamespace(
            store=SimpleNamespace(root=Path(tmp.name), view=lambda pid: {"project": {"id": pid}}),
            desk=SimpleNamespace(lock=threading.RLock()),
            collab=SimpleNamespace(is_removed_member=self.removed),
        )
        with patch.object(gate, "_owner", return_value="a" * 64):
            self.reviews = core_review.Reviews(core)
        self.gate = self.reviews.gate
        self.proposal = dict(subject="VREF", title="合成材料", summary="测试", domain="circuit")
        self.source = dict(libCellView="TEST/ref/layout", designPath="test/ref", waveFile="old.csv")

    def approve(self):
        item = self.gate.stage(self.pid, dict(self.proposal, localSource=self.source), uuid4().hex)
        return self.gate.decide(self.pid, item["id"], item["rev"], item["sha"], "approve", "测试", uuid4().hex)

    def test_v1_migration_retains_only_exact_live_project_id_revision_triples(self):
        accepted = self.approve()
        proposal = dict(self.proposal, subject="VOUT", localSource=self.source)
        pending = self.gate.stage(self.pid, proposal, uuid4().hex)
        sketch = self.gate.stage_sandbox(self.pid, proposal, uuid4().hex)
        live = {(self.pid, row["id"], row["rev"]) for row in (accepted, pending, sketch)}
        orphans = [
            (self.pid, "D-" + uuid4().hex, 1), (self.pid, "S-" + uuid4().hex, 1),
            ("P-" + uuid4().hex, accepted["id"], accepted["rev"]),
            (self.pid, pending["id"], pending["rev"] + 1),
        ]
        with self.gate._open(write=True) as db:
            db.executemany("INSERT INTO local_sources VALUES(?,?,?,?,?)",
                           [(*key, '{"designPath":"obsolete"}', "old") for key in orphans])
            db.execute("PRAGMA user_version=1")
        with self.gate._open() as db:
            count = db.execute("SELECT count(*) FROM local_sources").fetchone()[0]
            self.assertEqual(count, len(live) + len(orphans))
        with self.gate._open(write=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual({tuple(row) for row in db.execute("SELECT project,id,rev FROM local_sources")}, live)

    def test_sandbox_basis_inherits_only_design_identity_with_base_hash_precedence(self):
        approved = self.approve()
        basis = dict(self.proposal, baseHash="", basisSha=approved["sha"])
        item = self.gate.stage_sandbox(self.pid, basis, uuid4().hex)
        inherited = dict(libCellView="TEST/ref/layout", designPath="test/ref")
        self.assertEqual(item["localSource"], inherited)
        self.assertEqual(self.gate.sandbox_detail(self.pid, item["id"])["localSource"], inherited)
        for overrides in (dict(localSource={}), dict(baseHash="b" * 64)):
            with self.subTest(overrides=overrides):
                result = self.gate.stage_sandbox(self.pid, dict(basis, **overrides), uuid4().hex)
                self.assertEqual(result["localSource"], {})

    def test_basis_request_distinguishes_metadata_defaults_from_replacement(self):
        basis = dict(self.proposal, basisSha=self.approve()["sha"])
        defaults = dict(waveFile="new.csv")
        geometry = dict(schema="aw.design.geometry.v1", shapes=[dict(rect=[1, 2, 3, 4])])
        request = uuid4().hex
        metadata = dict(basis, geometry=dict(geometry, sourceMeta=defaults))
        item = self.gate.stage_sandbox(self.pid, metadata, request)
        self.assertEqual(item["localSource"], dict(self.source, **defaults))
        self.assertEqual(self.gate.stage_sandbox(self.pid, metadata, request), item)
        explicit = dict(basis, geometry=geometry, localSource=defaults)
        with self.assertRaises(gate.Conflict):
            self.gate.stage_sandbox(self.pid, explicit, request)
        self.assertEqual(self.gate.stage_sandbox(self.pid, explicit, uuid4().hex)["localSource"], defaults)

    def test_raw_and_trimmed_source_limits_and_unicode_separators(self):
        for key, limit in gate._LOCAL_SOURCE_LIMITS.items():
            maximum = "x" * limit
            with self.subTest(key=key):
                self.assertEqual(gate._normalize_local_source({key: " " * 64 + maximum}), {key: maximum})
                for invalid in (" " * 65 + maximum, maximum + "x", "a\u2028b", "a\u2029", "\x85b"):
                    with self.subTest(invalid=repr(invalid[-6:])), self.assertRaises(ValueError):
                        gate._normalize_local_source({key: invalid})
        old = dict(designPath="bad\u2029path", waveFile="valid.csv")
        self.assertEqual(gate._normalize_local_source(old, stored=True), {"waveFile": "valid.csv"})

    def test_removed_members_can_read_but_cannot_mutate_review_data(self):
        item = self.gate.stage(self.pid, dict(self.proposal, localSource=self.source), uuid4().hex)
        self.removed.return_value = True
        self.assertEqual(self.reviews.project(self.pid)["id"], self.pid)
        with patch.object(self.reviews, "_seal_wave") as seal, patch.object(self.reviews, "_cleanup") as cleanup:
            for fields in (
                dict(action="updateLocalSource", id=item["id"], rev=item["rev"], localSource={}),
                dict(action="wave", text="t,x\n0,0\n1,1"),
                dict(action="cleanupOrphans"),
            ):
                with self.subTest(action=fields["action"]), self.assertRaisesRegex(
                    gate.Conflict, "已退出协同项目，本机副本只读"
                ):
                    self.reviews.change(dict(fields, projectId=self.pid, requestId=uuid4().hex))
            seal.assert_not_called()
            cleanup.assert_not_called()
        self.assertEqual(self.reviews.detail(self.pid, item["id"])["localSource"], self.source)

    def test_update_request_shape_and_optional_compare_and_swap(self):
        item = self.gate.stage(self.pid, self.proposal, uuid4().hex)
        update = dict(action="updateLocalSource", projectId=self.pid, id=item["id"], rev=item["rev"],
                      localSource=self.source)
        for extra in (dict(expectedLocalSource=None), dict(sourceMeta={}), dict(unknown=True)):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "请核对本机原始文件位置参数"):
                self.reviews.change(dict(update, requestId=uuid4().hex, **extra))
        self.assertEqual(self.reviews.change(dict(update, requestId=uuid4().hex))["localSource"], self.source)
        clear = dict(update, localSource={}, expectedLocalSource={}, requestId=uuid4().hex)
        with self.assertRaises(gate.Conflict):
            self.reviews.change(clear)
        self.assertEqual(self.reviews.change(dict(clear, expectedLocalSource=self.source))["localSource"], {})


class WaveHeaders(unittest.TestCase):
    def test_device_currents_and_quoted_probes_survive_csv(self):
        text = ('t,ID(M_HS),ID(M_LS),VGS(M1),"VDC(""/out"")","IDC(""/V0/PLUS"")","V(out,ref)"\n'
                "0,1,2,3,4,5,6\n1,6,5,4,3,2,1")
        series = wave.summarize(text)["series"]
        names = ["ID(M_HS)", "ID(M_LS)", "VGS(M1)", 'VDC("/out")', 'IDC("/V0/PLUS")', "V(out,ref)"]
        self.assertEqual([(s["name"], s["unit"]) for s in series], [(name, "") for name in names])
        self.assertEqual([s["values"][0] for s in series], [1, 2, 3, 4, 5, 6])

    def test_reserved_probes_non_units_and_bus_indices_are_names(self):
        for raw in ("V(out)", "I(R1)", "V(V)", "i(A)", "P(W)", "VT(V)", "it(A)", "data[0]", "data[7:0]",
                    "ID(/V)", "ID(M_1)", "ID(A,B)", 'Y("V")', "X(V2)", "X(V/s/s)", "X(unknown)"):
            with self.subTest(raw=raw):
                self.assertEqual(wave._signal(raw), (raw, ""))

    def test_attached_units_prefixes_and_ratios(self):
        units = "V A W s Hz F H Ω Ohm ohm C K dB dBm % ppm deg rad ° °C V/us A/ms megHz kΩ/mA".split()
        for unit in units + [prefix + "V" for prefix in "fpnumµμkKMGTP"]:
            with self.subTest(unit=unit):
                self.assertEqual(wave._signal(f"bias({unit})"), ("bias", unit))
        with self.assertRaisesRegex(ValueError, "重复"):
            wave.summarize("t,x [V],X(V)\n0,1,2\n1,2,3")

    def test_spaced_suffix_and_square_annotations(self):
        for raw, name, unit in (("I(R1) (mA)", "I(R1)", "mA"), ("VOUT (V)", "VOUT", "V"),
                                ("t (V)", "t", "V"), ("V (custom)", "V", "custom"),
                                ("bus[7:0] [V]", "bus[7:0]", "V"), ("VGS(M1)[mV]", "VGS(M1)", "mV")):
            with self.subTest(raw=raw):
                self.assertEqual(wave._signal(raw), (name, unit))
        for raw in ("X ( )", "X []", 'X ("V")', "X (a,b)"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                wave._signal(raw)


if __name__ == "__main__":
    unittest.main()
