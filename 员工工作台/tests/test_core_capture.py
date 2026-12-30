"""Synthetic results only. The integration test uses a fresh, temporary knowledge store."""

import base64
import copy
import hashlib
import io
import json
import lzma
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_capture as capture
from core_capture import extract_candidate
from core_store import CoreStore


def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def result(text, version=1, **other):
    return dict(kind="result", version=version, text=text, **other)


def task(text="结论：同版输入才能直接对照。", **fields):
    return dict(
        dict(
            id="W-001",
            rev=13,
            project="合成",
            phase="manual",
            state="done",
            worker="design",
            history=[result(text)],
        ),
        **fields,
    )


class Capture(unittest.TestCase):
    def refuse(self, t, **options):
        with self.assertRaises(ValueError):
            extract_candidate(t, **options)

    def test_turkish_i_in_case_insensitive_findings_heading(self):
        for heading in ("FİNDINGS", "Fındings"):
            with self.subTest(heading=heading):
                row = extract_candidate(task(f"{heading}: 结温需独立记录。"))
                self.assertEqual(row["body"], "【结论】\n结温需独立记录。")

    def test_exact_contract_and_only_result(self):
        t = task(
            title="私有工作目标",
            goal="不复制目标",
            accept="不复制验收",
            source="不复制引用",
            evidenceLabel="不复制附件",
            attachment="附件正文",
            proof="外部执行回执",
            frozenExcerpt="受控摘录",
            live="执行进度",
        )
        t["history"] = [
            dict(kind="assign", text="原始输入"),
            result("前版观点", engine="旧引擎"),
            dict(kind="feedback", text="返工意见"),
            result("结论：保留两个独立测点。", 2, proof="机密回执", engine="未公开引擎", by="署名"),
            dict(kind="question", version=2, text="补充问题"),
            dict(kind="answer", version=2, text="补充答复"),
        ]
        before = copy.deepcopy(t)
        row = extract_candidate(t, version=2)
        self.assertEqual(set(row), {"title", "body", "kind", "scope", "source", "tags", "sourceKey"})
        self.assertEqual(row["kind"], "lesson")
        self.assertIn("保留两个独立测点。", row["body"])
        self.assertIn("W-001", row["source"])
        self.assertIn("V2", row["source"])
        self.assertEqual(t, before)
        self.assertEqual(row, extract_candidate(t))
        rendered = json.dumps(row, ensure_ascii=False)
        for hidden in (
            "私有工作目标",
            "不复制",
            "附件正文",
            "外部执行回执",
            "受控摘录",
            "执行进度",
            "原始输入",
            "前版观点",
            "返工意见",
            "机密回执",
            "未公开引擎",
            "署名",
            "补充问题",
            "补充答复",
        ):
            self.assertNotIn(hidden, rendered)
        row["tags"].append("编辑")
        self.assertNotIn("编辑", extract_candidate(t)["tags"])

    def test_markdown_four_parts_inline_and_multiline(self):
        raw = (
            "## 核心结论\n电压差不能省略符号。\n电压差不能省略符号。\n"
            "1. **适用条件**：共用参考地。\n【反例】改变参考点。\n"
            "- 验证方法：对调输入再复测。\n\n建议下一步\n另安排时间。"
        )
        row = extract_candidate(task(raw))
        self.assertEqual(row["body"].count("电压差不能省略符号。"), 1)
        self.assertEqual(row["scope"], "共用参考地。")
        for text in ("结论", "适用条件", "反例", "验证方法", "改变参考点。", "对调输入再复测。"):
            self.assertIn(text, row["body"])
        self.assertNotIn("另安排时间", row["body"])
        actual = extract_candidate(task("结论：A。条件：B。反例：C。复验：D。"))
        self.assertEqual(actual["scope"], "B。")
        self.assertIn("【验证方法】\nD。", actual["body"])

    def test_exact_hash_excerpt_and_locator(self):
        clip = " +0.02 mA。\r\n复验：重新取样。 "
        raw = "无关前文\r\n条件：" + clip + "\r\n反例：未选内容。"
        picked = extract_candidate(task(raw), excerpt=clip)
        self.assertEqual(picked["sourceKey"], f"job|W-001|1|{digest(raw)}|{digest(clip)}")
        self.assertIn(digest(raw), picked["source"])
        self.assertIn(digest(clip), picked["source"])
        self.assertIn("重新取样", picked["body"])
        self.assertNotIn("无关前文", str(picked))
        self.assertNotIn("未选内容", str(picked))
        self.assertEqual(picked["scope"], "+0.02 mA。")
        self.assertNotEqual(
            picked["sourceKey"], extract_candidate(task(raw), excerpt=clip.strip())["sourceKey"]
        )
        self.assertNotEqual(
            picked["sourceKey"], extract_candidate(task(raw + "!"), excerpt=clip)["sourceKey"]
        )
        for invalid in (clip.replace("\r\n", "\n"), "0.02mA。", " ", "\n", 1, False, ["+0.02"]):
            self.refuse(task(raw), excerpt=invalid)
        full = extract_candidate(task(raw))
        self.assertEqual(full["sourceKey"], f"job|W-001|1|{digest(raw)}|{digest(raw)}")
        self.assertEqual(full, extract_candidate(task(raw), excerpt=""))
        self.assertEqual(full, extract_candidate(task(raw), excerpt=raw))

    def test_versions_are_not_card_revisions(self):
        t = task(rev=42, history=[result("旧版"), result("合成新版", 2)])
        for invalid in (1, 42, "2", 2.0, True, -2, 0, 2**53):
            self.refuse(t, version=invalid)
        self.refuse(t, excerpt="旧版")
        self.refuse(dict(t, resultVersion=1))
        self.assertIn("合成新版", extract_candidate(t, version=2)["body"])
        for history in (
            [result("x"), result("y")],
            [result("x", 3), result("y", 1)],
            [result("x"), result("y", 3)],
            [result("x", True)],
            [result("x", 0)],
            [result("x"), result("", 2)],
            [dict(kind="answer", text="只答疑")],
        ):
            self.refuse(task(history=history))

    def test_approval_must_follow_matching_result(self):
        approved = dict(kind="approve", version=1, text="接收说明")
        t = task(state="approved")
        self.refuse(t)
        self.refuse(dict(t, history=[approved, result("a")]))
        self.refuse(dict(t, history=[result("a"), approved, result("b", 2)]))
        for wrong in (0, True, None, 2):
            self.refuse(dict(t, history=[result("a"), dict(approved, version=wrong)]))
        t["history"].append(approved)
        self.assertNotIn("接收说明", str(extract_candidate(t)))

    def test_no_intermediate_state_or_gate(self):
        for state in (
            "review",
            "planned",
            "running",
            "waiting",
            "stopped",
            "failed",
            "queued",
            "blocked",
            "cancelled",
            "",
            None,
            [],
            "DONE",
        ):
            self.refuse(task(state=state))
        for phase in ("plan", "check", "unknown"):
            self.refuse(task(phase=phase))
        for name, value in (
            ("staleSource", "W-002"),
            ("supersededBy", "W-003"),
            ("open_findings", True),
            ("pendingFixes", {"W-004": "未决"}),
            ("summaryPaused", True),
            ("mathPending", True),
            ("needs_decision", True),
            ("confirmed", False),
            ("stale", True),
        ):
            with self.subTest(name=name):
                self.refuse(task(**{name: value}))
                self.refuse(task(history=[result("原文", **{name: value})]))
        for kind in (
            "supersede",
            "invalidate",
            "revoke",
            "revokeAuthorization",
            "continueSummary",
            "retry",
            "pauseSummary",
            "summaryPaused",
            "feedback",
        ):
            self.refuse(task(history=[result("原文"), {"kind": kind}]))

    def test_unresolved_calculation_cannot_disappear(self):
        bad = dict(label="裕量", unit="mA", status="mismatch")
        good = dict(bad, status="pass", expression="不得摘录原算式字段")
        for checks in (None, {}, [None], [bad], [dict(bad, status="invalid")], [{}], [good, bad]):
            self.refuse(task(history=[result("结论", checks=checks)]))
        prior = result("前一版", checks=[bad, bad])
        for checks in ([], [good], [good, dict(good, unit="A")]):
            self.refuse(task(history=[prior, result("新版", 2, checks=checks)]))
        corrected = task(history=[prior, result("逐行检查。", 2, checks=[good, good])])
        self.assertNotIn("不得摘录", str(extract_candidate(corrected)))
        self.assertNotIn("前一版", str(extract_candidate(corrected)))

    def test_restricted_material_never_enters_knowledge(self):
        for key, value in (
            ("packet", {}),
            ("packet", {"schema": "aw.department.task.v1"}),
            ("packetRoot", "W-100"),
            ("packetBoundary", "只读"),
            ("collaborate", True),
            ("collaborationScope", ["design"]),
            ("collaborationScope", []),
            ("restricted", True),
        ):
            self.refuse(task(**{key: value}))
        self.refuse(task(history=[{"kind": "authorize"}, result("文字")]))
        self.refuse(task(history=[result("文字", packetSHA="f" * 64)]))

    def test_final_core_knowledge_and_existing_delivery(self):
        for flow, phase in (("technical", "summary"), ("design", "summary"), ("distill", "manual")):
            t = task(worker="knowledge", phase=phase, coreFlow=flow, coreRun="R-" + "0" * 32)
            self.assertEqual(extract_candidate(t)["kind"], "lesson")
            self.refuse(dict(t, worker="research"))
            self.refuse(dict(t, phase="work"))
        self.assertEqual(extract_candidate(task(phase="work"))["kind"], "lesson")
        self.assertEqual(extract_candidate(task(phase="summary", worker="delivery"))["kind"], "lesson")

    def test_no_promotion_of_runtime_data_or_unverified_assertions(self):
        for warning in (
            "请你决定\n两项选择",
            "仍有未决缺陷",
            "未确认",
            "待人工确认",
            "差异未修复",
            "本轮尚未实测",
            "结论待验证。",
        ):
            self.refuse(task("结论：可以沿用。\n" + warning), excerpt="可以沿用。")
        self.refuse(task("状态：正在运行"))
        self.refuse(task("结果由附件给出。\n附件：受限文本"), excerpt="受限文本")
        t = task("工作目标：不应出现\n结论：先核对证据。\n~~~aw-calc\n[1,2]\n~~~\n附件：不要摘录")
        row = extract_candidate(t)
        self.assertIn("先核对证据。", row["body"])
        for text in ("不应出现", "不要摘录", "[1,2]"):
            self.assertNotIn(text, str(row))

    def test_secret_and_malformed_input_rejections_do_not_echo_material(self):
        for sample in (
            "password=synthetic",
            "Authorization: Bearer synthetic",
            "令牌：synthetic",
            "-----BEGIN PRIVATE KEY-----",
            "api_key: synthetic",
            "aw.department.task.v1",
        ):
            with self.assertRaises(ValueError) as failure:
                extract_candidate(task("安全片段。\n" + sample), excerpt="安全片段。")
            self.assertNotIn(sample, str(failure.exception))
        for item in (
            None,
            [],
            {},
            task(id="W-01|X"),
            task(id="W-001\n"),
            task(id=[]),
            task(history=[]),
            task(history=[None]),
            task(history=[dict(kind=[])]),
            task(history=[result(None)]),
            task("\0"),
            task(" \r\n"),
            task("\u202e"),
            task("\ud800"),
        ):
            self.refuse(item)

    def test_compact_summary_and_store_limits(self):
        text = "\n".join(
            k + "：" + "此处有条件限制，不能丢失单位。" * 420 for k in ("结论", "条件", "反例", "验证方法")
        )
        c = extract_candidate(task(text))
        self.assertLess(len(c["body"]), len(text))
        self.assertIn("省略", c["scope"])
        self.assertIn("仅摘录", c["body"])
        for k, n in {"body": 32000, "scope": 2000, "source": 2000, "sourceKey": 512, "title": 160}.items():
            self.assertGreater(len(c[k]), 0)
            self.assertLessEqual(len(c[k]), n)
        self.assertLessEqual(len(c["tags"]), 24)
        self.assertTrue(all(0 < len(t) <= 40 for t in c["tags"]))

    def test_selection_keeps_negation_and_qualifiers(self):
        t = task("结论：该结果不可以复用。条件：环境一致。")
        self.refuse(t, excerpt="可以复用。")
        clipped = extract_candidate(t, excerpt="结果不可以")
        self.assertIn("【原文摘录】", clipped["body"])
        self.assertNotIn("【结论】", clipped["body"])
        self.assertEqual(extract_candidate(t, excerpt="该结果不可以复用。")["title"], "该结果不可以复用。")
        # An explicitly selected complete sentence remains locatable even if it is repeated.
        repeated = task("条件：先对齐。\n反例：先对齐。")
        self.assertIn("首次匹配", extract_candidate(repeated, excerpt="先对齐。")["source"])

    def test_knowledge_summary_keeps_future_checks_separate(self):
        raw = (
            "结论：记录必须可定位。\n依据版本：第三版。\n适用条件：同一组。\n"
            "例外：源件已变。\n待复验项：另选样本检查。\n下一步：安排日程。"
        )
        t = task(raw, phase="summary", worker="knowledge", coreFlow="technical", coreRun="R-" + "a" * 32)
        c = extract_candidate(t)
        self.assertIn("第三版。", c["scope"])
        self.assertIn("【反例】\n源件已变。", c["body"])
        self.assertIn("【验证方法】\n另选样本检查。", c["body"])
        self.assertNotIn("安排日程", c["body"])
        self.assertIn("不代表已经执行", c["source"])

    def test_status_phrases_and_negative_clearance(self):
        for msg in ("本台当前正在执行任务。", "任务正在运行。", "已完成执行。", "本轮待确认。", "运行中"):
            self.refuse(task("结论：" + msg))
        clear = extract_candidate(task("结论：采用统一参照。没有未决风险，无需人工确认。"))
        self.assertIn("采用统一参照。", clear["body"])
        mixed = task("进度：正在运行。\n条件：两个时点采用同一基准。")
        picked = extract_candidate(mixed)
        self.assertNotIn("正在运行", str(picked))
        self.assertIn("同一基准", picked["scope"])
        self.refuse(task("结论：可以沿用。\n仍需验证。"), excerpt="可以沿用。")
        self.refuse(task("结论：可以沿用。\n请你决\u200b定"), excerpt="可以沿用。")
        self.refuse(task(validity="unconfirmed"))

    def test_current_result_integrity_and_local_summary_pins(self):
        raw = "适用条件：样本属于相同修订。"
        t = task(
            phase="summary",
            deps=["W-071"],
            reviewedVersions={"W-071": 2},
            history=[{"kind": "assign", "source_versions": {"W-071": 2}}, result(raw, sha256=digest(raw))],
        )
        self.assertIn(digest(raw), extract_candidate(t)["sourceKey"])
        self.refuse(dict(t, reviewedVersions={"W-071": 1}))
        self.refuse(dict(t, reviewedVersions={}))
        self.refuse(dict(t, checks=[{"status": "mismatch"}]))
        t["history"][-1]["text"] += "有变更"
        self.refuse(t)

    def test_single_long_line_is_downgraded_to_an_explicit_fragment(self):
        raw = "结论：" + "一段未分句的材料" * 9000
        c = extract_candidate(task(raw))
        self.assertIn("【原文摘录】", c["body"])
        self.assertNotIn("【结论】", c["body"])
        self.assertIn("仅摘录", c["body"])
        self.assertLess(len(c["body"]), 1100)
        self.assertEqual(c["sourceKey"], "job|W-001|1|" + digest(raw) + "|" + digest(raw))

    def test_synthetic_store_idempotence_and_editability(self):
        with tempfile.TemporaryDirectory(prefix="capture-synthetic-") as folder:
            store = CoreStore(Path(folder) / "only-knowledge")
            project = store.change(dict(action="project", name="合成项目", requestId=uuid4().hex))["id"]
            t = task("结论：不重复登记。\n条件：同一来源。")
            c = extract_candidate(t)

            def save(card):
                return store.candidate(dict(card, requestId=uuid4().hex, projectId=project))

            a = save(c)
            self.assertEqual(a, save(c))
            b = save(extract_candidate(t, excerpt="不重复登记。"))
            self.assertNotEqual(a["id"], b["id"])
            stored = {x["id"]: x for x in store.view(project)["cards"]}
            self.assertEqual(len(stored), 2)
            self.assertTrue(all(x["origin"] == "worker" and x["state"] == "draft" for x in stored.values()))
            store.change(
                dict(
                    action="revise",
                    requestId=uuid4().hex,
                    projectId=project,
                    id=a["id"],
                    rev=1,
                    body="人工修改草稿",
                    reason="收窄条件",
                )
            )
            self.assertEqual(save(c), a)
            edited = next(x for x in store.view(project)["cards"] if x["id"] == a["id"])
            self.assertEqual(
                (edited["rev"], edited["state"], edited["sourceKey"], edited["body"]),
                (2, "draft", c["sourceKey"], "人工修改草稿"),
            )


_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _office(parts, *, extra=None):
    """Build a small in-memory OPC package, with real part names and relationships."""
    types = {
        "word/document.xml": "wordprocessingml.document.main",
        "xl/workbook.xml": "spreadsheetml.sheet.main",
        "xl/sharedStrings.xml": "spreadsheetml.sharedStrings",
    }
    main = "word/document.xml" if "word/document.xml" in parts else "xl/workbook.xml"
    overrides = "".join(
        f'<Override PartName="/{name}" ContentType="application/vnd.openxmlformats-officedocument.'
        f'{types.get(name, "spreadsheetml.worksheet")}+xml"/>'
        for name in parts if name.endswith(".xml")
    )
    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{_PACKAGE}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        f'{overrides}</Types>'
    )
    parts["_rels/.rels"] = (
        f'<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" '
        f'Type="{_REL}/officeDocument" Target="{main}"/></Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, data in {**parts, **(extra or {})}.items():
            archive.writestr(path, data)
    return buf.getvalue()


def _docx(body, extra=None):
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        f'xmlns:r="{_REL}" xmlns:v="urn:schemas-microsoft-com:vml"><w:body>{body}</w:body></w:document>'
    )
    return _office({"word/document.xml": xml}, extra=extra)


def _xlsx(rows, count=1, extra=None):
    sheets, links = [], []
    parts = {
        "xl/sharedStrings.xml": (
            f'<sst xmlns="{_SHEET}"><si><t>参数</t></si>'
            '<si><r><t>静态</t></r><r><t>电流</t></r></si><si><t>μA</t></si></sst>'
        )
    }
    for i in range(1, count + 1):
        sheets.append(f'<sheet name="指标{i}" sheetId="{i}" r:id="rId{i}"/>')
        links.append(f'<Relationship Id="rId{i}" Type="{_REL}/worksheet" Target="worksheets/sheet{i}.xml"/>')
        parts[f"xl/worksheets/sheet{i}.xml"] = (
            f'<worksheet xmlns="{_SHEET}"><sheetData>{rows}</sheetData></worksheet>'
        )
    parts["xl/workbook.xml"] = f'<workbook xmlns="{_SHEET}" xmlns:r="{_REL}"><sheets>{"".join(sheets)}</sheets></workbook>'
    parts["xl/_rels/workbook.xml.rels"] = (
        f'<Relationships xmlns="{_PACKAGE}/relationships">{"".join(links)}'
        f'<Relationship Id="rId0" Type="{_REL}/sharedStrings" Target="sharedStrings.xml"/></Relationships>'
    )
    return _office(parts, extra=extra)


def _pdf_stream(data, compress=True):
    encoded = zlib.compress(data) if compress else data
    header = b"/Filter /FlateDecode " if compress else b""
    return b"<< " + header + b"/Length %d >>\nstream\n" % len(encoded) + encoded + b"\nendstream"


def _pdf(*pages, compress=True, extra_objects=()):
    """A complete PDF with one Type0 font, one Latin font, and a valid xref."""
    cmap = b"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Adobe-Identity-UCS def /CMapType 2 def
1 begincodespacerange
<0000> <FFFF>
endcodespacerange
2 beginbfchar
<0001> <589E>
<0002> <76CA>
endbfchar
2 beginbfrange
<0003> <0004> [<5E26> <5BBD>]
<0005> <0006> <0031>
endbfrange
endcmap CMapName currentdict /CMap defineresource pop end end"""
    kids = b" ".join(b"%d 0 R" % i for i in range(7, 7 + len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)),
        b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /Identity-H "
        b"/DescendantFonts [4 0 R] /ToUnicode 5 0 R >>",
        b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 0 >> >>",
        _pdf_stream(cmap, compress),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    objects.extend(
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /CN 3 0 R /EN 6 0 R >> >> /Contents %d 0 R >>" % (7 + len(pages) + i)
        for i in range(len(pages))
    )
    objects.extend(_pdf_stream(page, compress) for page in pages)
    objects.extend(extra_objects)
    data = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n" % index + obj + b"\nendobj\n")
    start = len(data)
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start))
    return bytes(data)


class SpecParsing(unittest.TestCase):
    def test_word_hidden_runs_and_old_moves_are_not_current_text(self):
        body = """
          <w:p>
            <w:r><w:rPr><w:vanish/></w:rPr><w:t>隐藏旧值</w:t></w:r>
            <w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>纹波</w:t></w:r>
            <w:moveFrom><w:r><w:t>作废值</w:t></w:r></w:moveFrom>
            <w:moveTo><w:r><w:t>目标</w:t></w:r></w:moveTo>
          </w:p>
          <w:tbl><w:tr><w:tc><w:p>
            <w:r><w:rPr><w:vanish w:val="1"/></w:rPr><w:t>password=old</w:t></w:r>
            <w:r><w:rPr><w:vanish w:val="false"/></w:rPr><w:t>10 mV</w:t></w:r>
          </w:p></w:tc></w:tr></w:tbl>"""
        doc = capture.parse_spec_document("可见.docx", _docx(body))
        self.assertEqual([b["text"] for b in doc["blocks"]], ["纹波目标", "10 mV"])
        self.assertIn("文档含隐藏文字或移动修订旧稿，已默认跳过隐藏内容，请人工核对原件。", doc["warnings"])

    def test_excel_hidden_sheets_hidden_rows_and_duplicate_row_locators(self):
        workbook = f"""<workbook xmlns="{_SHEET}" xmlns:r="{_REL}"><sheets>
          <sheet name="旧1" r:id="rId1" state="hidden"/>
          <sheet name="旧2" r:id="rId2" state="veryHidden"/>
          <sheet name="Sheet1" r:id="rId3"/>
        </sheets></workbook>"""
        rows = """
          <row r="1" hidden="1"><c><v>旧值</v></c></row>
          <row r="2" hidden="0"><c><v>电压</v></c><c><v>3 V</v></c></row>
          <row r="2"><c><v>电流</v></c><c><v>7 mA</v></c></row>
          <row r="3" hidden="true"><c><v>password=old</v></c></row>"""
        doc = capture.parse_spec_document("参数.xlsx", _xlsx(rows, 3, {"xl/workbook.xml": workbook}))
        self.assertEqual([b["loc"] for b in doc["blocks"]], ["[Sheet1·行2]", "[Sheet1·行2#2]"])
        self.assertIn("隐藏工作表", str(doc["warnings"]))
        self.assertIn("隐藏行", str(doc["warnings"]))
        cards = capture.organize_spec_document(doc)["candidateCards"]
        self.assertEqual([(c["title"], c["body"]) for c in cards if c["kind"] == "target"],
                         [("电压", "电压 | 3 V"), ("电流", "电流 | 7 mA")])

    def test_docx_order_revision_image_and_visible_text(self):
        body = """
        <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>电源规格</w:t></w:r></w:p>
        <w:p><w:del><w:r><w:delText>旧指标</w:delText><w:t>作废</w:t></w:r></w:del>
          <w:ins><w:r><w:t>新版</w:t><w:tab/><w:t>供电</w:t><w:br/><w:t>条件</w:t></w:r></w:ins></w:p>
        <w:tbl>
          <w:tr><w:tc><w:p><w:r><w:t>参数</w:t></w:r></w:p></w:tc>
            <w:tc><w:p><w:r><w:t>最大值</w:t></w:r></w:p></w:tc></w:tr>
          <w:tr><w:tc><w:p/></w:tc></w:tr>
          <w:tr><w:tc><w:p><w:r><w:t>静态电流</w:t></w:r></w:p></w:tc>
            <w:tc><w:p><w:del><w:r><w:t>999 μA</w:t></w:r></w:del>
              <w:r><w:t>10 μA</w:t></w:r></w:p></w:tc></w:tr>
        </w:tbl>
        <w:p><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:r><w:t>交付要求</w:t></w:r></w:p>
        <w:p><w:r><w:t>提交后仿报告</w:t><w:pict><v:imagedata r:id="rId1"/></w:pict></w:r></w:p>
        """
        raw = _docx(body, {
            "word/_rels/document.xml.rels": (
                f'<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" '
                f'Type="{_REL}/image" Target="media/image1.png"/></Relationships>'
            ),
            "word/media/image1.png": base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            ),
        })
        doc = capture.parse_spec_document("规格.docx", raw)
        self.assertEqual([(b["loc"], b["kind"]) for b in doc["blocks"]], [
            ("[段落 1]", "heading"), ("[段落 2]", "paragraph"),
            ("[表1·行1]", "table_row"), ("[表1·行3]", "table_row"),
            ("[段落 3]", "heading"), ("[段落 4]", "paragraph"),
        ])
        self.assertEqual(doc["blocks"][1]["text"].split(), ["新版", "供电", "条件"])
        self.assertEqual(doc["blocks"][3]["text"], "静态电流 | 10 μA")
        for hidden in ("旧指标", "作废", "999"):
            self.assertNotIn(hidden, doc["text"])
        self.assertIn("文档含 Word 修订痕迹，已仅提取当前可见正文，请核对是否为定稿版本。", doc["warnings"])
        self.assertIn("文档含内嵌图片或图表，图中曲线与参数无法自动读取，请人工补核。", doc["warnings"])
        result = capture.organize_spec_document(doc)
        self.assertEqual(result["suggestedProjectName"], "电源规格")
        self.assertTrue(set(doc["warnings"]).issubset(result["checkNotes"]))
        self.assertIn("[表1·行3]", [m["loc"] for m in result["metrics"]])

    def test_pdf_flate_cmap_tj_array_and_empty_page(self):
        raw = _pdf(
            b"BT /CN 12 Tf 72 720 Td <00010002> Tj /EN 12 Tf [( >= ) 10 (60 dB)] TJ "
            b"0 -20 Td /CN 12 Tf <0003000400050006> Tj /EN 12 Tf ( MHz) Tj ET",
            b"",
            b"BT /EN 12 Tf 72 720 Td (VIN = 5 V) Tj ET",
        )
        for parser in (lambda data: capture.parse_spec_document("指标.pdf", data), capture._parse_pdf_stdlib):
            with self.subTest(parser=parser):
                doc = parser(raw)
                self.assertEqual(doc["pageCount"], 3)
                self.assertIn("第 2 页未检出可选中文本（可能为扫描件或纯图页），请人工核对原件。", doc["warnings"])
                text = "".join("".join(b["text"].split()) for b in doc["blocks"])
                self.assertIn("增益>=60dB", text)
                self.assertIn("带宽12MHz", text)
                self.assertIn("VIN=5V", text)
                self.assertEqual(doc["blocks"][0]["loc"], "[p.1 行1]")
                self.assertEqual(doc["blocks"][-1]["loc"], "[p.3 行1]")

    def test_pdf_standard_library_literals_quotes_and_bom(self):
        raw = _pdf(
            br"""BT /EN 12 Tf 72 720 Td 18 TL (V\111N \(typ\) 3 V) Tj
            (PSRR 45 dB) ' 0 0 (BW 100 kHz) " <FEFF75356D41> Tj ET""",
            compress=False,
        )
        text = " ".join(b["text"] for b in capture._parse_pdf_stdlib(raw)["blocks"])
        for part in ("VIN (typ) 3 V", "PSRR 45 dB", "BW 100 kHz", "电流"):
            self.assertIn(part, text)

    def test_pdf_unmapped_glyphs_are_replaced_and_disclosed_in_drafts(self):
        # Encode U+001D with a BOM because PDFDocEncoding maps byte 0x1d to an accent.
        raw = _pdf(
            b"BT /EN 12 Tf (R1\t523 k\x01) Tj T* (Plot\x00\x02\x03\x0b) Tj "
            b"<FEFF001D> Tj ($\x0c\x7f) Tj ET"
        )
        with patch("subprocess.run", side_effect=OSError("unavailable")):
            doc = capture.parse_spec_document("schematic.pdf", raw)
        self.assertEqual([b["text"] for b in doc["blocks"]],
                         ["R1\t523 k\ufffd", "Plot" + "\ufffd" * 5 + "$\ufffd\ufffd"])
        warning = "PDF 文字含编码替换符，部分文字可能残缺，请人工核对原件。"
        self.assertIn(warning, doc["warnings"])
        self.assertIn(warning, capture.organize_spec_document(doc)["checkNotes"])

    def test_pdf_glyph_replacement_preserves_bidi_and_surrogate_rejections(self):
        error = "文档含无效控制字符，请清理后重新上传。"
        with self.assertRaisesRegex(ValueError, error):
            capture._parse_pdf_stdlib(_pdf(b"BT /EN 12 Tf (VIN\x01) Tj <FEFF202E> Tj ET"))
        for bad in ("\u2066", "\ud800", "\udfff"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, error):
                capture._pdf_result(["VIN\x01" + bad], 1)

    def test_pdf_glyphs_cannot_hide_credentials(self):
        error = "文档含疑似密钥、口令或受限凭据，请先脱敏后再上传。"
        for sample in (b"pass\x00word=synthetic", b"token\x01: synthetic",
                       b"pa\x02ss\nword=synthetic", b"Bea\x03rer\nsynthetic"):
            with self.subTest(sample=sample), self.assertRaisesRegex(ValueError, error):
                capture._parse_pdf_stdlib(_pdf(b"BT /EN 12 Tf (" + sample + b") Tj ET"))

    def test_non_pdf_documents_still_reject_controls(self):
        for bad in ("\x00", "\x0b", "\x7f"):
            text = f"VIN{bad}VOUT"
            for name, raw in (
                ("spec.txt", text.encode()), ("spec.md", text.encode()), ("spec.csv", text.encode()),
                ("spec.docx", _docx(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>")),
                ("spec.xlsx", _xlsx(f'<row r="1"><c t="inlineStr"><is><t>{text}</t></is></c></row>')),
            ):
                with self.subTest(name=name, bad=bad), self.assertRaises(ValueError):
                    capture.parse_spec_document(name, raw)

    def test_pdf_fallback_requires_header_and_discloses_skipped_or_damaged_text(self):
        valid = _pdf(b"BT /EN 12 Tf (VOUT) Tj ET")
        for raw in (valid.replace(b"%PDF-", b"FAKE-"), b" " * 1024 + valid):
            with self.assertRaisesRegex(ValueError, "PDF 文件头"):
                capture._parse_pdf_stdlib(raw)
        self.assertFalse(capture._parse_pdf_stdlib(b" " * 1019 + valid)["warnings"])
        damaged = b"BT /EN 12 Tf (VIN) Tj <FEFFD800> Tj ET"
        excluded = b"BT /EN 12 Tf (ignored) Tj ET"
        raw = _pdf(damaged, excluded)
        stream = _pdf_stream(excluded)
        for header in (b"/Filter /ASCII85Decode", b"/Filter [/FlateDecode /ASCIIHexDecode]", b"/Subtype /Image"):
            with self.subTest(header=header):
                other = stream.replace(b"/Filter /FlateDecode", header)
                doc = capture._parse_pdf_stdlib(raw.replace(stream, other))
                self.assertIn("VIN\ufffd", doc["text"])
                self.assertNotIn("ignored", doc["text"])
                self.assertIn("PDF 含未解码过滤流或内嵌图像，部分内容需人工核对原件。", doc["warnings"])
                self.assertRegex(str(doc["warnings"]), "编码.*残缺.*核对")

    def test_pdf_isolation_and_fallback_without_optional_packages(self):
        raw = _pdf(b"BT /EN 12 Tf (VDD = 3.3 V) Tj ET")
        with patch("subprocess.run", side_effect=OSError("unavailable")) as run:
            doc = capture.parse_spec_document("测试.pdf", raw)
        args, kwargs = run.call_args
        self.assertEqual(args[0][:5], [sys.executable, "-I", "-X", "utf8", "-c"])
        self.assertEqual(kwargs["input"], raw)
        self.assertEqual(kwargs["timeout"], 12)
        self.assertIn("VDD = 3.3 V", doc["text"])

    def test_pdf_encrypted_and_image_only(self):
        encrypted = _pdf(b"BT (text) Tj ET").replace(b"/Root 1 0 R", b"/Root 1 0 R /Encrypt 9 0 R")
        with self.assertRaisesRegex(ValueError, "PDF 已加密或受密码保护，请解除保护或导出未加密副本后上传。"):
            capture.parse_spec_document("加密.pdf", encrypted)
        with self.assertRaisesRegex(ValueError, "未从 PDF 检出可提取文字（可能为纯扫描图像），请人工核对或使用带文字层的文档。"):
            capture.parse_spec_document("空白.pdf", _pdf(b"q 0 0 50 50 re f Q"))

    def test_pdf_page_and_decompression_limits(self):
        page = b"BT /EN 12 Tf 72 720 Td (Test) Tj ET"
        doc = capture._parse_pdf_stdlib(_pdf(*([page] * 81)))
        self.assertEqual(doc["pageCount"], 81)
        self.assertTrue(doc["truncated"])
        self.assertIn("80", str(doc["warnings"]))
        self.assertEqual(doc["blocks"][-1]["loc"], "[p.80 行1]")
        for count, size in ((1, 8 * 1024 * 1024 + 1), (4, 7 * 1024 * 1024)):
            with self.subTest(count=count), self.assertRaises(ValueError):
                capture._parse_pdf_stdlib(_pdf(*([page.ljust(size)] * count)))

    def test_pdf_fallback_skips_large_images_and_binary_streams_before_inflation(self):
        page = b"BT /EN 12 Tf (VOUT = 1.8 V) Tj ET"
        stream = _pdf_stream(b"\0" * (25 * 1024 * 1024))
        image = b"/Type /XObject /Subtype /Image /Width 5120 /Height 5120 /ColorSpace /DeviceGray /BitsPerComponent 8"
        for header in (image, b"/Type /Metadata", b"/Type /EmbeddedFile", b"/Type /ObjStm",
                       b"/Type /XRef", b"/Length1 26214400", b"/Subtype /Type1C",
                       b"/Subtype /CIDFontType0C", b"/Subtype /OpenType"):
            with self.subTest(header=header):
                binary = stream.replace(b"<< ", b"<< " + header + b" ", 1)
                doc = capture._parse_pdf_stdlib(_pdf(page, extra_objects=[binary]))
                self.assertIn("VOUT = 1.8 V", doc["text"])
                warning = "PDF 含未解码过滤流或内嵌图像，部分内容需人工核对原件。"
                self.assertEqual(doc["warnings"], [warning] if header == image else [])

    def test_xlsx_shared_strings_formula_cache_and_review(self):
        raw = _xlsx("""
            <row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>最大值</t></is></c>
              <c r="C1" t="inlineStr"><is><t>单位</t></is></c></row>
            <row r="4"><c r="A4" t="s"><v>1</v></c><c r="B4"><f>1+1</f><v>7</v></c>
              <c r="C4" t="s"><v>2</v></c></row>
        """)
        doc = capture.parse_spec_document("电源.xlsx", raw)
        self.assertIn("参数 | 最大值 | 单位", doc["text"])
        self.assertEqual(doc["blocks"][1]["loc"], "[指标1·行4]")
        self.assertRegex(doc["blocks"][1]["text"], r"静态电流 \| 7\s*\[公式待核\] \| μA")
        self.assertNotIn("1+1", doc["text"])
        warning = "表格含公式单元格，已按缓存值读取并标注[公式待核]，请人工核对计算结果。"
        self.assertIn(warning, doc["warnings"])
        result = capture.organize_spec_document(doc)
        self.assertIn(warning, result["checkNotes"])
        metric = next(m for m in result["metrics"] if m["loc"] == "[指标1·行4]")
        self.assertTrue(metric["needsCheck"])
        self.assertIn("公式", metric["checkReason"])

    def test_xlsx_sheet_row_and_column_limits(self):
        rows = (
            '<row r="1"><c r="A1"><v>123</v></c><c r="AF1"><v>456</v></c><c r="AG1"><v>789</v></c></row>'
            + "".join(f'<row r="{i}"><c r="A{i}"><v>1</v></c></row>' for i in range(2, 402))
        )
        only_sheet = capture.parse_spec_document("列.xlsx", _xlsx(rows))
        self.assertIn("456", only_sheet["text"])
        self.assertNotIn("789", only_sheet["text"])
        self.assertIn("[指标1·行400]", only_sheet["text"])
        self.assertNotIn("[指标1·行401]", only_sheet["text"])
        many_sheets = capture.parse_spec_document("表.xlsx", _xlsx('<row r="1"><c r="A1"><v>1</v></c></row>', 13))
        self.assertIn("[指标12·行1]", many_sheets["text"])
        self.assertNotIn("[指标13·行1]", many_sheets["text"])

    def test_text_base64_metadata_and_line_numbers(self):
        raw = "# 低功耗设计\r\n\r\n功耗 ≤ 23 μW".encode("utf-8-sig")
        encoded = base64.b64encode(raw).decode()
        doc = capture.parse_spec_document("../路径\\规\x00格.MD", "data:text/markdown;base64," + encoded)
        self.assertEqual(set(doc), {
            "fileName", "ext", "byteLength", "sha256", "pageCount", "blocks", "text", "truncated", "warnings"
        })
        self.assertEqual(doc["fileName"], "规格.MD")
        self.assertEqual(doc["ext"], ".md")
        self.assertEqual(doc["byteLength"], len(raw))
        self.assertEqual(doc["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertFalse(doc["truncated"])
        self.assertEqual(doc, capture.parse_spec_document("规格.MD", raw))
        self.assertEqual(doc, capture.parse_spec_document("规格.MD", encoded))
        self.assertEqual(doc["blocks"][0]["kind"], "heading")
        self.assertIn("[行3]", doc["text"])
        self.assertEqual(doc["blocks"][1]["text"], "功耗 ≤ 23 μW")
        text = '{"设计目标": "模拟前端"}'
        for ext, encoding in ((".txt", "gb18030"), (".json", "utf-8")):
            doc = capture.parse_spec_document("spec" + ext, text.encode(encoding))
            self.assertIn(text, doc["text"])
            self.assertEqual(doc["blocks"][0]["loc"], "[行1]")

    def test_csv_quoted_fields(self):
        doc = capture.parse_spec_document("参数.csv", '参数,典型值,条件\r\n"频率,主时钟",5 MHz,TT\r\n'.encode("gb18030"))
        self.assertEqual(doc["blocks"][1]["loc"], "[CSV·行2]")
        self.assertEqual(doc["blocks"][1]["text"], "频率,主时钟 | 5 MHz | TT")

    def test_unsupported_empty_invalid_and_oversized_uploads(self):
        self.assertEqual(capture.MAX_SPEC_BYTES, 8 * 1024 * 1024)
        self.assertEqual(capture.SUPPORTED_SPEC_EXTS, (".docx", ".pdf", ".xlsx", ".csv", ".md", ".txt", ".json"))
        for name, hints in (("A.Doc", (".docx", ".pdf")), ("B.XLS", (".xlsx", ".csv")), ("C.exe", ())):
            with self.subTest(name=name), self.assertRaises(ValueError) as error:
                capture.parse_spec_document(name, b"test")
            for hint in hints:
                self.assertIn(hint, str(error.exception))
        for value in (None, 123, "", b"", "data:;base64,", "**!bad", b"x" * (capture.MAX_SPEC_BYTES + 1)):
            with self.subTest(type=type(value)), self.assertRaises(ValueError):
                capture.parse_spec_document("spec.txt", value)

    def test_zip_structure_macros_and_unsafe_xml(self):
        body = "<w:p><w:r><w:t>有效行</w:t></w:r></w:p>"
        for ext, build in (("docx", lambda extra: _docx(body, extra)),
                           ("xlsx", lambda extra: _xlsx('<row r="1"><c r="A1"><v>1</v></c></row>', extra=extra))):
            with self.subTest(ext=ext), self.assertRaises(ValueError):
                capture.parse_spec_document("损坏." + ext, b"invalid")
            with self.subTest(ext=ext, case="macro"), self.assertRaises(ValueError):
                capture.parse_spec_document("宏." + ext, build({"custom/vbaProject.bin": b"dummy"}))
            path = "word/document.xml" if ext == "docx" else "xl/sharedStrings.xml"
            with self.subTest(ext=ext, case="DTD"), self.assertRaisesRegex(ValueError, "XML|DOCTYPE|ENTITY"):
                xml = ('<document><body><p><t>&inline;</t></p></body></document>' if ext == "docx"
                       else '<sst><si><t>&inline;</t></si></sst>')
                xml = '<!DOCTYPE root [<!ENTITY inline "synthetic">]>' + xml
                capture.parse_spec_document("声明." + ext, build({path: xml.encode("utf-16")}))
        allowed = _docx(body, {f"part{i}": b"" for i in range(253)})
        self.assertIn("有效行", capture.parse_spec_document("边界.docx", allowed)["text"])
        for extra in ({f"part{i}": b"" for i in range(257)}, {"big": b" " * (24 * 1024 * 1024 + 1)}):
            with self.subTest(entries=len(extra)), self.assertRaises(ValueError):
                capture.parse_spec_document("超限.docx", _docx(body, extra))

    def test_office_stream_budget_counts_real_bytes_with_understated_headers(self):
        payload = b" " * 140000
        doc = io.BytesIO()
        with zipfile.ZipFile(doc, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("word/document.xml", b"<document><body><p><t>ok</t></p></body></document>" + payload)
        sheet = _xlsx('<row r="1"><c><v>ok</v></c></row>', extra={"xl/media/padding.bin": payload})
        for name, raw in (("单项.docx", doc.getvalue()), ("累计.xlsx", sheet)):
            with self.subTest(name=name), zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                size = sum(e.file_size for e in entries)
                with patch.object(capture, "_EXPANDED_BYTES", size), patch.object(
                    zipfile.ZipFile, "read", side_effect=AssertionError("必须分块读取")
                ):
                    self.assertIn("ok", capture.parse_spec_document(name, raw)["text"])
                # Preserve the real CRC. A reader trusting file_size would
                # silently stop one byte early and fail to count the overrun.
                entries[-1].file_size -= 1
                with patch.object(capture, "_EXPANDED_BYTES", size - 1), patch.object(
                    zipfile.ZipFile, "infolist", return_value=entries
                ), self.assertRaisesRegex(ValueError, "解压大小超过"):
                    capture.parse_spec_document(name, raw)
                with patch.object(
                    zipfile.ZipFile, "open", side_effect=lzma.LZMAError("invalid")
                ), self.assertRaisesRegex(ValueError, "无法读取文档"):
                    capture.parse_spec_document(name, raw)

    def test_credentials_and_controls_checked_before_truncation(self):
        long_text = "指标说明\n" * 5000
        doc = capture.parse_spec_document("long.txt", long_text.encode())
        self.assertTrue(doc["truncated"])
        self.assertTrue(doc["warnings"])
        self.assertLessEqual(len(doc["text"]), 24000)
        for sample in ("password=synthetic", "令牌：synthetic", "-----BEGIN PRIVATE KEY-----", "aw.department.task.v1"):
            with self.subTest(sample=sample), self.assertRaises(ValueError) as error:
                capture.parse_spec_document("long.txt", (long_text + sample).encode())
            self.assertEqual(str(error.exception), "文档含疑似密钥、口令或受限凭据，请先脱敏后再上传。")
        for bad in ("\x00", "\u202e", "\x0b"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                capture.parse_spec_document("bad.md", f"正文{bad}数据".encode())
        for name, raw in (
            ("word.docx", _docx("<w:p><w:r><w:t>api_</w:t></w:r><w:r><w:t>key: synthetic</w:t></w:r></w:p>")),
            ("sheet.xlsx", _xlsx('<row r="1"><c t="inlineStr"><is><t>口令：synthetic</t></is></c></row>')),
            ("pdf.pdf", _pdf(b"BT /EN 12 Tf [(token:) (synthetic)] TJ ET")),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "先脱敏"):
                capture.parse_spec_document(name, raw)


    def test_split_secret_and_secret_after_preview_limit(self):
        for before, after in (("令牌", "：synthetic"), ("普通段落" * 6500, "password=synthetic")):
            raw = _docx(f"<w:p><w:r><w:t>{before}</w:t></w:r></w:p>"
                        f"<w:p><w:r><w:t>{after}</w:t></w:r></w:p>")
            with self.assertRaisesRegex(ValueError, "先脱敏"):
                capture.parse_spec_document("正文.docx", raw)

    def test_secrets_split_across_cells_and_paragraphs(self):
        for name, raw in (
            ("拆分.csv", b"password,=synthetic"),
            ("拆分.xlsx", _xlsx('<row r="1"><c><v>api_</v></c><c><v>key:synthetic</v></c></row>')),
            ("拆分.docx", _docx('<w:p><w:r><w:t>pass</w:t></w:r></w:p>'
                              '<w:p><w:r><w:t>word=synthetic</w:t></w:r></w:p>')),
            ("表格.docx", _docx('<w:tbl><w:tr><w:tc><w:p><w:r><w:t>令牌</w:t></w:r></w:p></w:tc>'
                              '<w:tc><w:p><w:r><w:t>：synthetic</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "先脱敏"):
                capture.parse_spec_document(name, raw)

    def test_public_text_validation_rejects_controls_normalized_secrets_and_url_credentials(self):
        for sample in ("禁用\u202e字符", "ｐａｓｓ\u200bｗｏｒｄ＝synthetic", "to\u2060ken=synthetic", "ssh://user:p:a@host",
                       "https://user:synthetic@host", "http://user:p@host", None):
            with self.subTest(sample=sample), self.assertRaisesRegex(ValueError, "输入目标") as raised:
                capture.check_spec_text(sample, field="输入目标")
            self.assertNotIn("synthetic", str(raised.exception))
        capture.check_spec_text("https://example.com" + ":part" * 30000)

    def test_excel_relationships_override_file_order_and_formula_without_cache(self):
        rows = '<row r="3"><c r="A3" t="s"><v>1</v></c><c r="B3"><f>7+8</f></c></row>'
        first = f'<worksheet xmlns="{_SHEET}"><sheetData><row r="2"><c r="A2"><v>9</v></c></row></sheetData></worksheet>'
        rels = (
            f'<Relationships xmlns="{_PACKAGE}/relationships">'
            f'<Relationship Id="rId1" Type="{_REL}/worksheet" Target="/xl/worksheets/sheet2.xml"/>'
            f'<Relationship Id="rId2" Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>'
        )
        doc = capture.parse_spec_document("顺序.xlsx", _xlsx(rows, 2, {
            "xl/worksheets/sheet1.xml": first, "xl/_rels/workbook.xml.rels": rels,
        }))
        self.assertEqual(doc["blocks"][0]["loc"], "[指标1·行3]")
        self.assertEqual(doc["blocks"][0]["text"], "静态电流 | [公式待核]")
        self.assertEqual(doc["blocks"][1]["loc"], "[指标2·行2]")
        self.assertNotIn("7+8", doc["text"])


class SpecOrganization(unittest.TestCase):
    def test_existing_and_all_composed_fields_are_checked(self):
        doc = capture.parse_spec_document("输入.txt", b"VIN = 3.3 V")
        for value in ("原始\u202e目标", "pass\u200dword=synthetic"):
            with self.assertRaisesRegex(ValueError, "已有目标"):
                capture.organize_spec_document(doc, existing_goal=value)
        drafts = dict(goalDraft="目标", taskDraft="任务", acceptDraft="验收")
        for key in drafts:
            with self.subTest(key=key), patch.object(
                capture, "_spec_drafts", return_value={**drafts, key: "令牌：synthetic"}
            ), self.assertRaisesRegex(ValueError, "先脱敏"):
                capture.organize_spec_document(doc)

    def test_conflicts_account_for_scale_unit_and_comparator(self):
        for left, right, expected in (
            ("=1 V", "=1 mV", True), ("=1 V", ">=2 V", True), ("=1 V", ">=1 V", True),
            ("=1 V", "=1 A", True), ("=1 MHz", "=1 mHz", True), ("=1 MΩ", "=1 mΩ", True),
            ("=1 V", "=1000 mV", False), (">=1 V", "≥1e6 μV", False),
            ("<=1 mA", "不超过1000 uA", False), ("=1 MΩ", "=1000 kohm", False),
            ("=1 mm²", "=1000000 μm²", False),
        ):
            with self.subTest(left=left, right=right):
                source = f"VOUT{left} @ TT\nVOUT{right} @ TT"
                doc = capture.parse_spec_document("指标.txt", source.encode())
                result = capture.organize_spec_document(doc)
                self.assertEqual(len(result["metrics"]), 2)
                self.assertEqual("不同数值" in str(result["checkNotes"]), expected)
                for metric in result["metrics"]:
                    self.assertEqual("不同数值" in metric["checkReason"], expected)

    def test_supply_in_metric_name_does_not_supply_a_condition(self):
        raw = "VIN 纹波 <= 10 mV\nVIN 纹波 <= 12 mV VIN=3.3V".encode()
        result = capture.organize_spec_document(capture.parse_spec_document("纹波.txt", raw))
        first, second = result["metrics"]
        self.assertEqual(first["name"], "VIN 纹波")
        self.assertEqual(first["condition"], "")
        self.assertIn("未注明明确工况", first["checkReason"])
        self.assertEqual(second["name"], first["name"])
        self.assertEqual(second["condition"], "VIN=3.3V")
        self.assertFalse(second["needsCheck"])

    def test_conflicts_pending_items_and_draft_card_sources(self):
        text = (
            "# 模拟前端\n静态电流 ≤ 8 μA\n静态电流 ≤ 12 μA\n带宽 ≥ TBD MHz\n"
            "必须通过 DRC 和 LVS\n交付 GDS 和后仿报告\n"
        )
        doc = capture.parse_spec_document("目标.md", text.encode())
        result = capture.organize_spec_document(doc)
        for key in ("fileName", "ext", "sha256", "pageCount", "truncated"):
            self.assertEqual(result[key], doc[key])
        self.assertEqual(result["suggestedProjectName"], "模拟前端")
        self.assertEqual(result["suggestedFlow"], "design")
        self.assertIn("文档导入", result["suggestedTags"])
        self.assertIn("指标「静态电流」在 [行2] 与 [行3] 存在不同数值描述，请人工核对原件以哪处为准。",
                      result["checkNotes"])
        metrics = {m["loc"]: m for m in result["metrics"]}
        for n in (2, 3, 4):
            metric = metrics[f"[行{n}]"]
            self.assertEqual(set(metric), {"name", "target", "condition", "loc", "needsCheck", "checkReason"})
            self.assertTrue(metric["needsCheck"])
            self.assertIn("原文未注明明确工况（温度/供电/负载/工艺角），请人工核对适用条件", metric["checkReason"])
        self.assertIn("8", metrics["[行2]"]["target"])
        self.assertIn("12", metrics["[行3]"]["target"])
        self.assertIn("TBD", metrics["[行4]"]["target"])
        self.assertRegex(metrics["[行4]"]["checkReason"], "TBD|待定|待确认")
        self.assertRegex(str(result["checkNotes"]), "TBD|待定")
        for key, loc in (("constraints", "[行5]"), ("deliverables", "[行6]")):
            entry = next(row for row in result[key] if row["loc"] == loc)
            self.assertEqual(set(entry), {"item", "loc", "needsCheck", "checkReason"})
        cards = result["candidateCards"]
        self.assertEqual({c["kind"] for c in cards}, {"target", "rule", "question", "note"})
        for card in cards:
            self.assertEqual(set(card), {
                "kind", "title", "body", "scope", "source", "tags", "state", "needsCheck", "checkReason"
            })
            self.assertEqual(card["state"], "draft")
            self.assertIn("原文未注明完整工况，复用或转现行前须人工核对原文档。", card["scope"])
            self.assertRegex(card["source"], r"^目标\.md · \[行[2-6]\] · SHA-256 " + doc["sha256"][:12] + "$")
        for expected in ("【设计指标（源自 目标.md · 待核对）】", "【交付需求与边界约束】", "【待人工核对项】",
                         "[工况待核]", "[行2]", "[行5]", "[行6]", "8 μA", "12 μA", "TBD"):
            self.assertIn(expected, result["goalDraft"])
        for expected in ("目标.md", doc["sha256"][:12], "[行2]", "DRC", "后仿报告"):
            self.assertIn(expected, result["taskDraft"])
        self.assertIn("8 μA", result["acceptDraft"])
        self.assertIn("工况", result["acceptDraft"])

    def test_same_condition_conflict_and_different_corners(self):
        doc = capture.parse_spec_document("测试.csv", (
            "参数,最大值,单位,工况\n静态电流,11,μA,TT\n静态电流,16,μA,TT\n静态电流,21,μA,FF\n"
        ).encode())
        result = capture.organize_spec_document(doc)
        metrics = {m["loc"]: m for m in result["metrics"]}
        for n in (2, 3):
            row = metrics[f"[CSV·行{n}]"]
            self.assertTrue(row["needsCheck"])
            self.assertIn("TT", row["condition"])
        self.assertIn("FF", metrics["[CSV·行4]"]["condition"])
        conflicts = [note for note in result["checkNotes"] if "不同数值" in note]
        self.assertTrue(any("[CSV·行2]" in c and "[CSV·行3]" in c for c in conflicts))
        self.assertNotIn("[CSV·行4]", str(conflicts))

    def test_missing_unit_and_unconfirmed_values(self):
        text = (
            "带宽 ≥ 17 @ TT\n电流比 ≥ 3 @ TT\n分辨率 ≥ 10 bit @ TT\n增益 ≥ 6 倍 @ TT\n"
            "噪声 ≤ 9 μV（暂定）\n峰值电流 ≤ 2 mA？\n面积 ≤ 2 mm² 待确认"
        )
        result = capture.organize_spec_document(capture.parse_spec_document("模拟指标.txt", text.encode()))
        metrics = {m["loc"]: m for m in result["metrics"]}
        self.assertTrue(metrics["[行1]"]["needsCheck"])
        self.assertIn("单位", metrics["[行1]"]["checkReason"])
        self.assertIn("单位", str(result["checkNotes"]))
        for n in (2, 3, 4):
            self.assertNotIn("单位", metrics[f"[行{n}]"]["checkReason"])
        for n in (5, 6, 7):
            row = metrics[f"[行{n}]"]
            self.assertTrue(row["needsCheck"])
            self.assertRegex(row["checkReason"], "暂定|待定|待确认|疑问|问号|TBD")

    def test_modes_preserve_existing_goal_and_keep_cards_in_draft(self):
        doc = capture.parse_spec_document("输入.txt", "电源纹波 ≤ 25 mV\n交付测试报告".encode())
        before = copy.deepcopy(doc)
        for mode in ("project_spec", "task_spec", "cards_only"):
            result = capture.organize_spec_document(doc, mode=mode, existing_goal="原有目标\n不得删改")
            self.assertTrue(result["goalDraft"].startswith("原有目标\n不得删改"))
            self.assertIn("【文档导入补充（输入.txt · 待人工核对）】", result["goalDraft"])
            self.assertIn("[行1]", result["goalDraft"])
            self.assertTrue(result["candidateCards"])
            self.assertTrue(all(card["state"] == "draft" for card in result["candidateCards"]))
        self.assertEqual(doc, before)
        with self.assertRaises(ValueError):
            capture.organize_spec_document(doc, mode="publish")

    def test_qualitative_research_does_not_invent_targets(self):
        doc = capture.parse_spec_document("路线调研.txt", "调研低功耗方案\n输出技术路线对比报告".encode())
        result = capture.organize_spec_document(doc)
        self.assertFalse(result["metrics"])
        self.assertEqual(result["suggestedFlow"], "technical")
        self.assertEqual(result["suggestedProjectName"], "路线调研")
        self.assertIn("文档中未检出明确量化指标，已按原文段落整理待核要点，请人工核对。", result["checkNotes"])
        self.assertIn("路线对比报告", result["goalDraft"])
        self.assertNotRegex(result["goalDraft"] + result["acceptDraft"], r"\d+\s*(?:°C|℃|mV|μA|MHz|%)")

    def test_bounded_output_for_large_specs(self):
        text = "# " + "芯片设计" * 30 + "\n" + "\n".join(
            f"通道{i}带宽 ≥ {i} MHz 待定\n必须通过可靠性检查{i}\n交付仿真报告{i}" for i in range(1, 61)
        )
        result = capture.organize_spec_document(capture.parse_spec_document("large.md", text.encode()))
        for field, limit in (
            ("suggestedProjectName", 60), ("suggestedTags", 8), ("goalDraft", 11000),
            ("taskDraft", 3600), ("acceptDraft", 1400), ("candidateCards", 24),
            ("metrics", 32), ("constraints", 20), ("deliverables", 20), ("checkNotes", 24),
        ):
            with self.subTest(field=field):
                self.assertTrue(result[field])
                self.assertLessEqual(len(result[field]), limit)
        self.assertNotIn("\n", result["suggestedProjectName"])

    def test_name_normalization_and_target_are_independent_of_condition(self):
        text = (
            "VIN ≥ 3 V\nVIN ≥ 5 V\n温度范围 -40~125°C\n温度范围 -40℃~85℃\n"
            "1. 输出电压 1.2 V\n2. 输出电压 1.3 V\n"
            "静态电流 ≤ 8 μA VIN=3.3V @ TT\n静态电流 ≤ 12 μA VIN=5V @ TT\n"
            "增益 ≥ 60 dB，Vin=3.3V，TT\n增益 ≥ 70 dB，TT，Vin=3.3V\n"
            "温度系数 ≤ 50 ppm/℃\n负载调整率 ≤ 0.2%\n功耗 ≤ 1 mW（VIN=1.8~3.3V）"
        )
        res = capture.organize_spec_document(capture.parse_spec_document("工况.txt", text.encode()))
        metrics = res["metrics"]
        for metric in metrics[:6]:
            self.assertFalse(metric["condition"])
            self.assertIn("不同数值", metric["checkReason"])
        self.assertIn("125°C", metrics[2]["target"])
        for metric in metrics[6:8]:
            self.assertNotIn("不同数值", metric["checkReason"])
            self.assertIn("TT", metric["condition"])
            self.assertIn("VIN", metric["condition"])
        for metric in metrics[8:10]:
            self.assertIn("不同数值", metric["checkReason"])
        self.assertEqual([m["name"] for m in metrics[10:12]], ["温度系数", "负载调整率"])
        self.assertTrue(all(not m["condition"] for m in metrics[10:12]))
        self.assertIn("1.8~3.3V", metrics[12]["condition"])
        self.assertNotIn("3.3", metrics[12]["target"])

    def test_sparse_columns_ignore_row_numbers_and_preserve_units_in_header(self):
        text = ("序号,参数,工况,最大值(mV)\n,纹波,TT,2\n2,纹波,TT,2.0\n3,纹波,FF,3\n"
                "4,纹波,-,4\n5,纹波,未知,5\n")
        res = capture.organize_spec_document(capture.parse_spec_document("表.csv", text.encode()))
        for metric in res["metrics"][:3]:
            self.assertEqual(metric["name"], "纹波")
            self.assertFalse(metric["needsCheck"])
        for metric in res["metrics"][3:]:
            self.assertIn("未注明明确工况", metric["checkReason"])
            self.assertIn("不同数值", metric["checkReason"])
        for draft in ("taskDraft", "goalDraft", "acceptDraft"):
            self.assertIn("最大值(mV)", res[draft])
        self.assertIn("最大值(mV)", res["candidateCards"][0]["body"])
        self.assertIn("[CSV·行1]", res["candidateCards"][0]["body"])

    def test_condition_unit_cannot_supply_a_target_unit(self):
        for filename, text in (
            ("规格.txt", "带宽 ≥ 10 (VIN=3.3 V)"),
            ("规格.csv", "参数,目标\n带宽,10 (VIN=3.3 V)"),
        ):
            doc = capture.parse_spec_document(filename, text.encode())
            row = capture.organize_spec_document(doc)["metrics"][0]
            self.assertIn("单位", row["checkReason"])
            self.assertIn("VIN=3.3 V", row["condition"])

    def test_channel_numbers_and_voltage_tolerances_remain_with_their_targets(self):
        text = ("版本 v1.2\n推荐方案 A\n通道1带宽 ≥ 1 MHz\n通道2带宽 ≥ 2 MHz\n"
                "供电电压 VDD=3.3V ±5% (TT, 25℃)")
        res = capture.organize_spec_document(capture.parse_spec_document("通道.txt", text.encode()))
        self.assertEqual([m["name"] for m in res["metrics"][:2]], ["通道1带宽", "通道2带宽"])
        self.assertNotIn("不同数值", str(res["checkNotes"]))
        supply = res["metrics"][2]
        self.assertIn("3.3V ±5%", supply["target"])
        self.assertIn("25℃", supply["condition"])
        self.assertNotIn("3.3V", supply["condition"])

    def test_units_are_preserved_without_conversion(self):
        units = ("V mV uV μV A mA uA μA nA W mW uW Hz kHz MHz GHz Ω ohm kΩ MΩ dB dBc ppm "
                 "% °C ℃ K ps ns us μs ms s pF nF uF μF nH uH μH mV/V LSB bit um μm nm mm²")
        for unit in units.split():
            with self.subTest(unit=unit):
                doc = capture.parse_spec_document("核对.txt", f"参数项 2 {unit} @ TT".encode())
                metric = capture.organize_spec_document(doc)["metrics"][0]
                self.assertIn(f"2 {unit}", metric["target"])
                self.assertNotIn("单位", metric["checkReason"])

    def test_incomplete_last_line_is_flagged_and_original_goal_cannot_be_silently_clipped(self):
        text = "一" * 23973 + "\nTT 电流 ≤ 8 μA [待定，未核对]"
        doc = capture.parse_spec_document("长.txt", text.encode())
        res = capture.organize_spec_document(doc)
        self.assertTrue(res["truncated"])
        self.assertIn("截断", res["metrics"][-1]["checkReason"])
        with self.assertRaisesRegex(ValueError, "原目标过长"):
            capture.organize_spec_document(doc, existing_goal="原" * 11000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
