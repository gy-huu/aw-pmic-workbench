"""Offline PMIC document ingestion with a synthetic PDF and a stub advisory router."""

import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_capture as capture
import core_intake
import core_service
from core_service import CoreService
from core_store import Conflict
import jobs
import model_router
import runner
import server

if __package__:
    from .test_core_capture import _docx, _pdf, _REL, _SHEET, _xlsx
else:
    from test_core_capture import _docx, _pdf, _REL, _SHEET, _xlsx


class FastIngestModel(unittest.TestCase):
    def test_explicit_levels_must_include_low_and_bad_json_is_cached_until_stamp_changes(self):
        slug = runner.FAST_INGEST_MODELS[0]
        for levels in ([{}], [None], [{"effort": ""}], ["high"], [], None):
            with self.subTest(levels=levels):
                model = dict(slug=slug, supported_reasoning_levels=levels)
                self.assertIsNone(runner._select_ingest_model([model]))
        self.assertEqual(runner._select_ingest_model([dict(slug=slug)]), slug)
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "models_cache.json"
            env = {"CODEX_HOME": home}
            path.write_text("{", encoding="utf8")
            with patch.object(runner.json, "loads", wraps=json.loads) as parse:
                self.assertIsNone(runner.fast_ingest_model(env))
                self.assertIsNone(runner.fast_ingest_model(env))
                parse.assert_called_once()
                path.write_text(json.dumps([dict(slug=slug)]), encoding="utf8")
                self.assertEqual(runner.fast_ingest_model(env), slug)
                self.assertEqual(parse.call_count, 2)

    def test_runner_timeout_defaults_and_router_deadlines_without_external_calls(self):
        stop = threading.Event()
        local = runner.ModelProfile(runner.MODEL, "default")
        with (patch.object(runner, "_exe", return_value="synthetic"),
              patch.object(runner, "_http_only_transport_args", return_value=[]),
              patch.object(runner.time, "monotonic", return_value=100.0),
              patch.object(runner, "_check_active", side_effect=RuntimeError("stop before spawn")) as check):
            for timeout, budget in ((None, runner.TIMEOUT), (0, runner.TIMEOUT), (-1, runner.TIMEOUT), (14.5, 14.5)):
                with self.subTest(timeout=timeout), self.assertRaisesRegex(RuntimeError, "stop before spawn"):
                    runner.run("probe", Mock(), stop, profile=local, timeout=timeout)
                check.assert_called_with(stop, 100.0 + budget)

        with tempfile.TemporaryDirectory() as home:
            router = model_router.Router(home, {})
            codex = dict(provider="codex", model=runner.MODEL, effort="low", tier="default")
            with patch.object(runner, "run", return_value=dict(text="ok")) as run:
                router.run(codex, "probe", Mock(), stop)
                self.assertNotIn("timeout", run.call_args.kwargs)
                router.run(codex, "probe", Mock(), stop, timeout=18.5)
                self.assertEqual(run.call_args.kwargs["timeout"], 18.5)
            gemini = dict(codex, provider="gemini", model="gemini-4-neon")
            with (patch.object(router, "_credential", return_value=("test", "FixtureOnly_1234")),
                  patch.object(model_router.time, "monotonic", return_value=100.0),
                  patch.object(model_router, "_gemini_request", return_value=b'{"outputs":"ok"}') as request):
                for timeout, budget in ((None, runner.TIMEOUT), (0, runner.TIMEOUT), (21.5, 21.5)):
                    router.run(gemini, "probe", Mock(), stop, timeout=timeout)
                    self.assertEqual(request.call_args.args[2], 100.0 + budget)

    def test_effort_deadlines_for_direct_codex_and_both_router_providers(self):
        self.assertEqual(runner.TIMEOUT, 420)
        self.assertEqual(runner.timeout_for_effort(None), 420)
        self.assertEqual(runner.timeout_for_effort("unknown"), 420)
        stop = threading.Event()
        local = runner.ModelProfile(runner.MODEL, "default")
        router = model_router.Router(self.enterContext(tempfile.TemporaryDirectory()), {})
        with (patch.object(router, "_credential", return_value=("test", "FixtureOnly_1234")),
              patch.object(runner, "_exe", return_value="synthetic"),
              patch.object(runner, "_http_only_transport_args", return_value=[]),
              patch.object(runner.time, "monotonic", return_value=100.0),
              patch.object(runner, "_check_active", side_effect=RuntimeError("before launch")) as check):
            for effort, seconds in (("low", 420), ("medium", 420), ("high", 660), ("xhigh", 1200)):
                self.assertEqual(runner.timeout_for_effort(effort), seconds)
                codex = dict(provider="codex", model=runner.MODEL, effort=effort, tier="default")
                gemini = dict(codex, provider="gemini", model="gemini-4-neon")
                for timeout, expected in ((None, seconds), (0, seconds), (-1, seconds), (18.5, 18.5)):
                    with self.subTest(effort=effort, timeout=timeout, provider="direct"):
                        with self.assertRaisesRegex(RuntimeError, "before launch"):
                            runner.run("probe", Mock(), stop, profile=local, effort=effort, timeout=timeout)
                        check.assert_called_with(stop, 100.0 + expected)
                    for profile in (codex, gemini):
                        with self.subTest(effort=effort, timeout=timeout, provider=profile["provider"]):
                            with self.assertRaisesRegex(RuntimeError, "before launch"):
                                router.run(profile, "probe", Mock(), stop, timeout=timeout)
                            check.assert_called_with(stop, 100.0 + expected)

    def test_model_preference_cached_across_threads_and_refreshed_on_mtime(self):
        with tempfile.TemporaryDirectory() as home:
            cache = Path(home) / ".codex" / "models_cache.json"
            cache.parent.mkdir()
            models = [dict(id="gpt-6.2-sol"), dict(slug="gpt-5.6-luna", supported_reasoning_levels=["low"]),
                      dict(slug="gpt-6-luna", supported_reasoning_levels=[dict(effort="low")])]
            raw = json.dumps(dict(models=models))
            cache.write_text(raw, encoding="utf-8")
            env = {"CODEX_HOME": str(cache.parent), "USERPROFILE": str(cache.parent)}
            with patch.object(runner.json, "loads", wraps=json.loads) as parse, ThreadPoolExecutor(4) as pool:
                self.assertEqual(list(pool.map(runner.fast_ingest_model, [env] * 8)), ["gpt-6-luna"] * 8)
                parse.assert_called_once()
            stamp = cache.stat().st_mtime_ns + 2_000_000_000
            cache.write_text(raw.replace("gpt-6-luna", "gpt-0-luna"), encoding="utf-8")
            os.utime(cache, ns=(stamp, stamp))
            self.assertEqual(runner.fast_ingest_model({"USERPROFILE": home}), "gpt-5.6-luna")
            cache.write_text(json.dumps([dict(slug="gpt-6-luna", supported_reasoning_levels=[]), models[0]]),
                             encoding="utf-8")
            self.assertEqual(runner.fast_ingest_model({"HOME": home}), "gpt-6.2-sol")

    def test_unavailable_or_oversized_cache_does_not_select_a_model(self):
        self.assertIsNone(runner.fast_ingest_model({}))
        with tempfile.TemporaryDirectory() as home:
            env = {"CODEX_HOME": home}
            cache = Path(home) / "models_cache.json"
            self.assertIsNone(runner.fast_ingest_model(env))
            for raw in ("", "{", '{"models":[{"id":"other"}]}'):
                cache.write_text(raw, encoding="utf-8")
                self.assertIsNone(runner.fast_ingest_model(env))
            with cache.open("wb") as stream:
                stream.truncate(4 * 1024 * 1024 + 1)
            with patch.object(Path, "open", side_effect=AssertionError("oversized cache read")):
                self.assertIsNone(runner.fast_ingest_model(env))

    def test_fast_route_only_replaces_inherited_codex_defaults(self):
        profile = dict(provider="codex", model=runner.MODEL, effort="xhigh", tier="default")
        route = core_service._ingest_profile
        expected = dict(profile, model="gpt-6-luna", effort="low", tier="priority")
        for model in (runner.MODEL, "default"):
            self.assertEqual(route(dict(profile, model=model), {"workers": {"architect": {"effort": "medium"}}},
                                   fast_model="gpt-6-luna"), expected)
        for level, key in (("workers", "architect"), ("departments", "总体架构部"),
                           ("departments", "系统架构部"), ("centers", "研发中心")):
            with self.subTest(level=level, key=key):
                routing = {level: {key: {"model": runner.MODEL}}}
                self.assertEqual(route(profile, routing, fast_model="gpt-6-luna"), dict(profile, effort="low"))
        routing = {"centers": {"技术中心": {"model": runner.MODEL}}}
        self.assertEqual(route(profile, routing, fast_model="gpt-6-luna"), expected)
        routing["workers"] = {"architect": {"tier": "default"}}
        self.assertEqual(route(profile, routing, fast_model="gpt-6-luna"), dict(expected, tier="default"))
        for pinned in (dict(profile, model="custom"), dict(profile, provider="gemini", model="default")):
            self.assertEqual(route(pinned, fast_model="gpt-6-luna"), dict(pinned, effort="low"))
        self.assertEqual(profile["effort"], "xhigh")


def datasheet(late_note=""):
    # Low-priority prose exceeds both the 24k preview and 18k advisory budgets.
    caption = "The typical plots illustrate transient response at different loads. " * 4
    pages = ["\n".join([caption] * 11) for _ in range(30)]
    pages[0] = "Synchronous buck converter\nFeatures\nPWM operation\nChart\x01\nwww.ti.com\n1"
    pages[1] = ("Table of Contents\n输出电压 ........ 6\n版图约束 ........ 25\n"
                "2 提交文档反馈 Copyright © 2023")
    pages[3] = ("7.1 Absolute Maximum Ratings\nVIN ≤ 6 V\n7.3 Recommended Operating Conditions\n"
                "VIN 2.4 V to 5.5 V\nSubmit Document Feedback")
    pages[5] = ("7.5 Electrical Characteristics\nVOUT Min 0.98 Typ 1.00 Max 1.02 V, VIN=3.3 V\n"
                "40 | 45 | 50 | 55 | 60\n0.49 0.492 0.494 0.496\nti.com")
    pages[6] = ""  # Preserve the scan warning alongside glyph and truncation warnings.
    pages[15] = "Matrix of Output Capacitor and Inductor Combinations\nPWM: 1 µH with 22 µF"
    pages[24] = "Layout Guidelines\nKeep FB away from SW.\n" + late_note
    pages[29] = "PACKAGE OUTLINE\nMechanical drawing"
    return _pdf(*(b"BT /EN 10 Tf <FEFF" + page.encode("utf-16-be").hex().encode() + b"> Tj ET"
                  for page in pages))


class SpecContext(unittest.TestCase):
    def test_table_rows_compare_quantities_before_suggesting_a_merge(self):
        old = dict(id="K001", code="K001", state="active", title="输出电压目标", body="VOUT | 1.2 V | TT")
        for row in ("VOUT | 1.8 V | TT", "|输出电压|1800 mV|TT|", "VOUT | ≤ 1.2 V | TT"):
            with self.subTest(row=row):
                audit = core_intake.analyze_knowledge(dict(body=row, title=old["title"]), [old])
                self.assertEqual(audit["verdict"], "conflict")
                self.assertIn("VOUT", audit["conflicts"][0]["issue"])
                self.assertIsNone(audit["combined"])
        same = core_intake.analyze_knowledge(dict(body="VOUT | 1200 mV | TT"), [old])
        self.assertEqual(same["verdict"], "merge")

    def test_xlsx_percent_styles_scale_numeric_cells_only(self):
        formats = (
            '<numFmt numFmtId="164" formatCode="0.0%"/>'
            r'<numFmt numFmtId="165" formatCode="0.0\%"/>'
            '<numFmt numFmtId="166" formatCode="0.0&quot;%&quot;"/>'
        )
        styles = "".join(f'<xf numFmtId="{n}"/>' for n in (0, 9, 10, 164, 165, 166))
        xml = (f'<styleSheet xmlns="{_SHEET}"><numFmts>{formats}</numFmts>'
               f'<cellXfs>{styles}</cellXfs></styleSheet>')
        rows = ('<row><c t="inlineStr"><is><t>效率</t></is></c><c s="1"><v>0.95</v></c>'
                '<c s="2" t="n"><v>0.9532</v></c><c s="3"><v>9.25e-3</v></c>'
                '<c s="3"><f>A1/A2</f><v>0.915</v></c></row>'
                '<row><c s="4"><v>0.95</v></c><c s="5"><v>0.95</v></c><c><v>0.95</v></c>'
                '<c s="1" t="str"><v>0.95</v></c><c s="1" t="b"><v>1</v></c></row>')
        doc = capture.parse_spec_document("efficiency.xlsx", _xlsx(rows, extra={"xl/styles.xml": xml}))
        self.assertEqual(doc["blocks"][0]["cells"], ["效率", "95%", "95.32%", "0.925%", "91.5% [公式待核]"])
        self.assertEqual(doc["blocks"][1]["cells"], ["0.95"] * 4 + ["1"])
        self.assertIn("效率 | 95%", capture.build_ai_spec_context(doc)["sections"][0]["text"])

    def test_xlsx_percent_format_must_be_enabled_and_consistent_across_numeric_branches(self):
        xml = (f'<styleSheet xmlns="{_SHEET}"><numFmts>'
               '<numFmt numFmtId="164" formatCode="[&gt;1]0.0;0.0%"/>'
               '<numFmt numFmtId="165" formatCode="0%;[Red]-0%;0.0"/>'
               '<numFmt numFmtId="166" formatCode="0%;[Red]-0%;0%;@"/>'
               '</numFmts><cellXfs><xf numFmtId="9" applyNumberFormat="0"/>'
               '<xf numFmtId="166" applyNumberFormat="false"/><xf numFmtId="164"/>'
               '<xf numFmtId="165"/><xf numFmtId="166" applyNumberFormat="1"/></cellXfs></styleSheet>')
        rows = "<row>" + "".join(f'<c s="{i}"><v>0.95</v></c>' for i in range(5)) + "</row>"
        doc = capture.parse_spec_document("styles.xlsx", _xlsx(rows, extra={"xl/styles.xml": xml}))
        self.assertEqual(doc["blocks"][0]["cells"], ["0.95"] * 4 + ["95%"])

    def test_vertical_merges_keep_the_parameter_on_each_condition_row(self):
        def word_row(cells, merge=""):
            return "<w:tr>" + "".join(
                f'<w:tc><w:tcPr>{merge if not i else ""}</w:tcPr><w:p><w:r><w:t>{text}</w:t>'
                '</w:r></w:p></w:tc>' for i, text in enumerate(cells)) + "</w:tr>"

        rows = [("参数", "条件", "目标"), ("静态电流", "VIN=3 V", "12 uA"),
                ("", "VIN=4 V", "15 uA"), ("", "VIN=5 V", "18 uA"), ("", "其他", "20 uA")]
        merges = ["", '<w:vMerge w:val="restart"/>', "<w:vMerge/>", '<w:vMerge w:val="continue"/>', ""]
        word = _docx("<w:tbl>" + "".join(word_row(row, m) for row, m in zip(rows, merges)) + "</w:tbl>")
        sheet = "".join(
            f'<row r="{i}">' + "".join(f'<c r="{col}{i}" t="inlineStr"><is><t>{value}</t></is></c>'
                                        for col, value in zip("ABC", row) if value) + "</row>"
            for i, row in enumerate(rows, 1))
        xml = (f'<worksheet xmlns="{_SHEET}"><sheetData>{sheet}</sheetData>'
               '<mergeCells><mergeCell ref="A2:A4"/></mergeCells></worksheet>')
        xlsx = _xlsx("", extra={"xl/worksheets/sheet1.xml": xml})
        for name, data in (("params.docx", word), ("params.xlsx", xlsx)):
            with self.subTest(name=name):
                doc = capture.parse_spec_document(name, data)
                self.assertEqual([b["cells"][0] for b in doc["blocks"]], ["参数"] + ["静态电流"] * 3 + [""])
                metrics = capture.organize_spec_document(doc)["metrics"]
                self.assertEqual([(m["name"], m["condition"]) for m in metrics[:3]],
                                 [("静态电流", row[1]) for row in rows[1:4]])

    def test_xlsx_never_propagates_a_hidden_merge_anchor(self):
        for cols, hidden in (("", 'hidden="1"'), ('<cols><col min="1" max="1" hidden="1"/></cols>', "")):
            with self.subTest(cols=cols, hidden=hidden):
                xml = (f'<worksheet xmlns="{_SHEET}">{cols}<sheetData>'
                       f'<row r="1" {hidden}><c r="A1" t="s"><v>1</v></c></row>'
                       '<row r="2"><c r="B2"><v>25</v></c></row></sheetData>'
                       '<mergeCells><mergeCell ref="A1:A2"/></mergeCells></worksheet>')
                doc = capture.parse_spec_document("hidden.xlsx", _xlsx("", extra={"xl/worksheets/sheet1.xml": xml}))
                self.assertEqual(doc["blocks"][0]["cells"], ["", "25"])
                self.assertNotIn("静态电流", doc["text"])

    def test_slew_rate_scaling_and_direction_are_local_to_each_column(self):
        values = capture._metric_values("Max 500 mV/us | 2 V/us | Min 1 V/µs | 500 mV/μs")
        self.assertEqual([d for _, _, d in values], ["≤", "=", "≥", "="])
        self.assertEqual(values, capture._metric_values("≤ 0.5 V/µs | 2 V/μs | ≥ 1000 mV/us | 0.5 V/us"))
        self.assertNotEqual(capture._metric_values("1 mV/us"), capture._metric_values("1 V/us"))

    def test_pdf_dotted_registers_survive_url_filtering(self):
        pins = "Buck1.VOUT\nREG01.EN\nVIN.min\nVOUT.max\nI2C.SDA\n25.degC"
        links = "https://vendor.test\nwww.vendor.test/app\nvendor.co.uk/a\n" + "\n".join(
            "vendor." + tld for tld in "com cn net org io gov edu jp de uk tw hk co".split())
        self.assertEqual(capture._clean_spec_page(pins + "\n" + links), pins)

    def test_pdf_only_removes_long_monotonic_axis_ticks_outside_table_context(self):
        for ticks in ("0 10 20 30 40", "4.5 2.5 0 −1.0 −2.5 −4"):
            with self.subTest(ticks=ticks):
                self.assertEqual(capture._clean_spec_page("Chart\n" + ticks), "Chart")
                for label in ("参数 最小 典型 最大", "Parameter Min Typ Max", "Minimum Typical Maximum", "VOUT", "单位 (mV)"):
                    table = label + "\nrow one\nrow two\n" + ticks
                    self.assertEqual(capture._clean_spec_page(table), table)
        for row in ("0 1 2 3", "0 | 1 | 2 | 3 | 4", "5 4 0 3 2", "1 2 3 3 5"):
            self.assertEqual(capture._clean_spec_page(row), row)

    def test_pdf_number_after_channel_or_condition_label_is_not_a_footer(self):
        for label in ("LDO2 输出电压 (V)", "静态电流 (TA=25°C)", "CH2 (mA)", "测试项 (TJ=25)", "IOUT2"):
            with self.subTest(label=label):
                page = label + "\n3"
                self.assertEqual(capture._clean_spec_page(page, 3), page)
                self.assertEqual(capture._clean_spec_page(page + "\nSubmit Document Feedback\n3", 3), page)

    def test_pdf_footer_retains_temperature_limits_and_matching_numeric_targets(self):
        limits = "Electrical Characteristics\nTJ [deg C]\n-40\n125"
        pages = [limits, "VIN [V]\n2", "Operating range\n3\n125", "IOUT\n4",
                 "PWM operation\n5", "PWM operation\n125", limits + "\nSubmit Document Feedback\n7"]
        for page in pages[:4]:
            with self.subTest(page=page):
                self.assertEqual(capture._clean_spec_page(page), page)
        ctx = capture.build_ai_spec_context({}, pages=pages)
        self.assertEqual([s["text"] for s in ctx["sections"]], [*pages[:4], "PWM operation", pages[5], limits])

    def test_pdf_page_numbers_are_removed_only_at_margins_of_vertical_tables(self):
        table = "Electrical Characteristics\nVIN\nMin\n3\nTyp\n5\nMax\n12\nV\nTJ\n125\n°C"
        page = "\n\nHeader\n\n1\nwww.ti.com\n" + table + "\nSubmit Document Feedback\n9999\nFooter\n"
        self.assertEqual(capture._clean_spec_page(page), "Header\n" + table + "\nFooter")
        self.assertEqual(capture._clean_spec_page(table), table)
        self.assertEqual(capture._clean_spec_page("0\n" + table + "\n10000"), "0\n" + table + "\n10000")
        self.assertEqual(capture._clean_spec_page("00001\n" + table + "\n2"), table)

    def test_word_content_controls_preserve_block_order_without_double_counting_cells(self):
        def paragraph(value):
            return f"<w:p><w:r><w:t>{value}</w:t></w:r></w:p>"

        def table(*rows):
            return "<w:tbl>" + "".join(f"<w:tr><w:tc>{row}</w:tc></w:tr>" for row in rows) + "</w:tbl>"

        wrapped = ("<w:sdt><w:sdtPr>" + paragraph("ignore") + "</w:sdtPr><w:sdtContent>"
                   "<w:customXml><w:smartTag>" + paragraph("UVLO") + "</w:smartTag></w:customXml>"
                   + table(paragraph("VIN"), paragraph("5 V") + table(paragraph("nested")))
                   + "</w:sdtContent></w:sdt>")
        raw = _docx(paragraph("start") + wrapped + "<w:customXml>" + table(paragraph("IQ"))
                    + "</w:customXml>" + paragraph("end"))
        doc = capture.parse_spec_document("wrapped.docx", raw)
        self.assertEqual([b["loc"] for b in doc["blocks"]],
                         ["[段落 1]", "[段落 2]", "[表1·行1]", "[表1·行2]", "[表2·行1]", "[段落 3]"])
        self.assertEqual(doc["text"].count("nested"), 1)
        self.assertNotIn("ignore", doc["text"])
        self.assertIn("UVLO", doc["blocks"][1]["text"])

    def test_full_pdf_survives_preview_truncation_without_a_second_reader(self):
        raw = datasheet()
        with patch.object(capture.subprocess, "run", side_effect=OSError("use stdlib")) as reader:
            doc = capture.parse_spec_document("buck.pdf", raw)
            ctx = capture.build_ai_spec_context(doc)
            reader.assert_called_once()
        self.assertEqual(set(doc), {"fileName", "ext", "byteLength", "sha256", "pageCount",
                                    "blocks", "text", "truncated", "warnings"})
        self.assertTrue(doc["truncated"])
        self.assertIn("提交文档反馈", doc["text"])
        self.assertNotIn("Matrix of Output Capacitor", doc["text"])
        baseline = capture.organize_spec_document(doc)
        self.assertTrue(baseline["metrics"])
        local = json.dumps(baseline, ensure_ascii=False)
        for noise in ("提交文档反馈", "Copyright", "........"):
            self.assertNotIn(noise, local)

        sections = ctx["sections"]
        order = [int(s["loc"].removeprefix("p.")) for s in sections]
        self.assertEqual(order, sorted(set(order)))
        self.assertTrue({1, 4, 6, 16, 25}.issubset(order))
        self.assertTrue({2, 7, 30}.isdisjoint(order))
        self.assertLessEqual(sum(len(s["text"]) for s in sections), 18000)
        joined = "\n".join(s["text"] for s in sections)
        for signal in ("Chart\ufffd", "Absolute Maximum Ratings", "Recommended Operating Conditions",
                       "40 | 45 | 50 | 55 | 60", "0.49 0.492 0.494 0.496",
                       "Electrical Characteristics", "1 µH with 22 µF", "Keep FB away from SW."):
            self.assertIn(signal, joined)
        for noise in ("Table of Contents", "Copyright", "Submit Document Feedback", "ti.com", "PACKAGE OUTLINE"):
            self.assertNotIn(noise, joined)
        self.assertNotIn("1", joined.splitlines())
        expected = {f"p.{i}" for i in range(1, 31)} | {b["loc"].strip("[]") for b in doc["blocks"]}
        self.assertEqual(set(ctx["validLocs"]), expected)

    def test_isolated_reader_caps_pages_and_checks_before_caching(self):
        pages = ["Overview\nBuck"] * 79 + ["Layout Guidelines\nFB and SW", "Excluded"]
        with patch.object(capture.subprocess, "run") as reader:
            reader.return_value.stdout = json.dumps([81, pages])
            doc = capture.parse_spec_document("long.pdf", b"%PDF-1.4 reader fixture")
            ctx = capture.build_ai_spec_context(doc)
            reader.assert_called_once()
            self.assertIn("p.80", ctx["validLocs"])
            self.assertNotIn("p.81", ctx["validLocs"])
            self.assertEqual(ctx["sections"][-1]["loc"], "p.80")
            raw = b"%PDF-1.4 rejected fixture"
            for rejected in (["Overview", "password=synthetic"], ["pass", "word=synthetic"]):
                reader.return_value.stdout = json.dumps([2, rejected])
                with self.assertRaisesRegex(ValueError, "脱敏"):
                    capture.parse_spec_document("reject.pdf", raw)
                self.assertNotIn(sha256(raw).hexdigest(), capture._PDF_PAGE_CACHE)

    def test_split_secret_across_last_two_pages_never_enters_cache(self):
        raw = b"%PDF-1.4 late split"
        pages = ["Overview\n" + "X" * 25000] + ["PWM"] * 77 + ["pass ", " word=synthetic"]
        with patch.object(capture.subprocess, "run") as reader:
            reader.return_value.stdout = json.dumps([80, pages])
            with self.assertRaisesRegex(ValueError, "脱敏"):
                capture.parse_spec_document("late.pdf", raw)
        self.assertNotIn(sha256(raw).hexdigest(), capture._PDF_PAGE_CACHE)

    def test_cache_eviction_uses_preview_without_rereading(self):
        with patch.object(capture.subprocess, "run") as reader:
            reader.return_value.stdout = json.dumps([1, ["PWM"]])
            docs = [capture.parse_spec_document("buck.pdf", f"%PDF-1.4 cache {i}".encode()) for i in range(33)]
            self.assertEqual(len(capture._PDF_PAGE_CACHE), 32)
            self.assertIn(docs[1]["sha256"], capture._PDF_PAGE_CACHE)
            self.assertNotIn(docs[0]["sha256"], capture._PDF_PAGE_CACHE)
            self.assertEqual(capture.build_ai_spec_context(docs[0])["validLocs"], ["p.1 行1"])
            self.assertEqual(capture.build_ai_spec_context(docs[-1])["validLocs"], ["p.1", "p.1 行1"])
            self.assertEqual(reader.call_count, 33)

    def test_trailing_support_section_and_mini_contents_keep_engineering_lines(self):
        lines = ["Buck converter", "VIN 5 V", "VOUT 1 V", "PWM operation"]
        support = "\n11 Device and Documentation Support\nVendor links"
        toc = "\nLayout Guidelines ........ 25" * 6
        for suffix, threshold in ((support, 3), (toc, 4)):
            with self.subTest(threshold=threshold):
                body = "\n".join(lines[:threshold])
                self.assertEqual(capture._clean_spec_page(body + suffix), body)
                self.assertEqual(capture._clean_spec_page("\n".join(lines[:threshold - 1]) + suffix), "")

    def test_priority_then_page_order_and_whole_line_truncation(self):
        pages = ["Buck", "曲线示例", "版图\n反馈远离开关节点", "电气特性\nVIN 5 V\nPACKAGE OUTLINE ........ 30",
                 "目录\n索引", "同页索引\n" + "References ........ 3\n" * 5, "重要声明和免责声明\n条款"]
        with patch.object(capture.subprocess, "run") as reader:
            reader.return_value.stdout = json.dumps([len(pages), pages])
            doc = capture.parse_spec_document("buck.pdf", b"%PDF-1.4 priority")
        budget = len("Buck电气特性\nVIN 5 V版图\n反馈")
        ctx = capture.build_ai_spec_context(doc, budget=budget)
        self.assertEqual([(s["loc"], s["text"]) for s in ctx["sections"]],
                         [("p.1", "Buck"), ("p.3", "版图"), ("p.4", "电气特性\nVIN 5 V")])
        self.assertEqual([s["loc"] for s in capture.build_ai_spec_context(doc)["sections"]],
                         ["p.1", "p.2", "p.3", "p.4"])

    def test_no_metric_fallback_does_not_reintroduce_vendor_lines(self):
        raw = "封装必须复核\n8.1 第三方产品免责声明\n提交文档反馈\n版图规则 ..... 25".encode()
        result = capture.organize_spec_document(capture.parse_spec_document("buck.txt", raw))
        self.assertIn("封装必须复核", result["goalDraft"])
        for field in ("taskDraft", "goalDraft"):
            self.assertNotRegex(result[field], "免责声明|反馈|版图规则")

    def test_uncached_blocks_keep_exact_locators_even_when_filtered_or_out_of_budget(self):
        blocks = [dict(loc="[段落 1]", text="All rights reserved"),
                  dict(loc="[表1·行3]", text="VIN 5 V"), dict(loc="P1", text="FB")]
        for parsed in (dict(blocks=blocks), dict(ext=".pdf", sha256="missing", blocks=blocks)):
            with self.subTest(ext=parsed.get("ext")):
                ctx = capture.build_ai_spec_context(parsed, budget=7)
                self.assertEqual([(s["loc"], s["text"]) for s in ctx["sections"]], [("表1·行3", "VIN 5 V")])
                self.assertCountEqual(ctx["validLocs"], ["段落 1", "表1·行3", "P1"])

    def test_uncached_budget_never_splits_a_value_or_skips_to_a_later_block(self):
        for text, budget, expected in (
            ("VIN=12 V", 5, []),
            ("VIN=12 V", 8, ["VIN=12 V"]),
            ("VIN=12 V\nVOUT=3 V", 8, ["VIN=12 V"]),
            ("VIN=12 V\nVOUT=3 V", 12, ["VIN=12 V"]),
        ):
            blocks = [dict(loc="行1", text="A"), dict(loc="行2", text=text), dict(loc="行3", text="B")]
            for ext in (".txt", ".pdf"):
                with self.subTest(text=text, budget=budget, ext=ext):
                    ctx = capture.build_ai_spec_context(dict(ext=ext, sha256="missing", blocks=blocks), budget=budget + 1)
                    self.assertEqual([s["text"] for s in ctx["sections"]], ["A", *expected])
        for text, expected in (("VIN=12 V", []), ("PWM VIN=12 V", ["PWM"])):
            ctx = capture.build_ai_spec_context(dict(blocks=[dict(loc="行1", text=text)]), budget=len(text) - 1)
            self.assertEqual([s["text"] for s in ctx["sections"]], expected)


def synthesis():
    return dict(
        suggestedProjectName="降压电源", suggestedFlow="design", suggestedTags=["Buck", "PWM"],
        architectureSummary="- VIN 2.4～5.5 V\n- 同步降压，支持 PWM",
        hardBoundaries=[dict(title="外部 LC 组合", rule="1 µH 电感配 22 µF 输出电容。", scope="PWM", loc="p.16")],
        targetSpecs=[dict(name="VOUT", target="Min 0.98 / Typ 1.00 / Max 1.02 V", condition="VIN=3.3 V",
                          loc="p.6", needsCheck=True, checkReason="未给出结温")],
        openQuestions=[dict(title="反馈走线", detail="如何隔离 FB 和 SW？", loc="p.25")],
        deliverables=[],
    )


class SpecIngest(unittest.TestCase):
    AI_FAILURE = "AI 智能提炼连接超时或返回格式未通过校验，已回退本机规则草稿（可重试提炼）。"
    OMITTED = "规格书篇幅较长，AI 仅提炼前 18000 字 / 240 段核心章节，未覆盖章节与附表请人工补核原件。"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="aw-spec-ingest-")
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, CODEX_HOME=temp.name))
        desk = jobs.Desk(Path(temp.name) / "desk", enabled=True)
        self.addCleanup(desk.close)
        self.core = CoreService(desk, pmic_only=True)
        self.addCleanup(self.core.close)
        self.profile = dict(provider="codex", effort="high")
        self.core._advisory_profile = Mock(return_value=self.profile)
        self.model = self.core.router.run = Mock()
        self.raw = datasheet()
        self.request = dict(action="ingestDocument", mode="project_spec", fileName="buck.pdf",
                            contentBase64=base64.b64encode(self.raw).decode(), existingGoal="保留原始目标")
        reader = patch.object(capture.subprocess, "run", side_effect=OSError("use stdlib"))
        self.reader = reader.start()
        self.addCleanup(reader.stop)

    def ingest(self, data):
        self.model.return_value = dict(text=json.dumps(data, ensure_ascii=False), engine="synthetic")
        return self.core.operate(self.request)

    def test_reimport_drops_pending_goal_from_project_or_explicit_input(self):
        placeholder = "正在从《Buck Rev.2.pdf》后台提炼长期目标，请稍候…"
        pid = self.core.operate(dict(action="project", requestId=uuid4().hex, name="降压", goal=placeholder))["id"]
        self.request.update(projectId=pid)
        self.request.pop("existingGoal")
        with patch.object(self.core, "_advisory_profile", return_value=None):
            local = self.core.operate(self.request)
        self.request.update(existingGoal="  " + placeholder)
        ai = self.ingest(synthesis())
        self.assertEqual((local["source"], ai["source"]), ("template", "ai"))
        for result in (local, ai):
            self.assertTrue(result["goalDraft"].strip())
            self.assertNotIn("后台提炼长期目标", result["goalDraft"])
        self.assertEqual(self.core.view(pid)["project"]["goal"], placeholder)

    def test_two_imports_can_parse_while_a_third_is_rejected_and_state_remains_available(self):
        entered, resume = threading.Barrier(3, timeout=6), threading.Event()
        parse = capture.parse_spec_document

        def paused_parse(*args):
            entered.wait()
            self.assertTrue(resume.wait(6))
            return parse(*args)

        self.core._advisory_profile.return_value = None
        with self.assertRaisesRegex(ValueError, "不支持此文档整理模式"):
            self.core.operate(dict(self.request, mode="invalid"))
        with (patch.object(capture, "parse_spec_document", side_effect=paused_parse) as reader,
              ThreadPoolExecutor(2) as pool):
            active = [pool.submit(self.core.operate, self.request) for _ in range(2)]
            try:
                entered.wait()
                with self.assertRaisesRegex(ValueError, "已有两份规格文档正在提炼，请稍后再试。"):
                    self.core.operate(self.request)
                self.assertEqual(reader.call_count, 2)
                self.assertIn("cursor", self.core.state())
            finally:
                resume.set()
            self.assertTrue(all(future.result()["ok"] for future in active))
        self.assertTrue(self.core.operate(self.request)["ok"])

    def test_four_advisories_have_a_bounded_wait_and_release_on_invalid_reply(self):
        entered, resume = threading.Barrier(5, timeout=6), threading.Event()

        def paused_model(*args, **kwargs):
            entered.wait()
            self.assertTrue(resume.wait(6))
            return dict(text="{}", engine="synthetic")

        self.profile.update(model=runner.MODEL, tier="default")
        args = self.profile, "核对规格", {}
        self.model.return_value = dict(text="invalid")
        with self.assertRaises(json.JSONDecodeError):
            self.core._advisory_json(*args)
        self.model.side_effect = paused_model
        lanes = self.core._advisory_lanes
        with ThreadPoolExecutor(4) as pool:
            active = [pool.submit(self.core._advisory_json, *args) for _ in range(4)]
            try:
                entered.wait()
                # Use the real capacity check without waiting out the production timeout.
                acquire = lanes.acquire
                with patch.object(lanes, "acquire", side_effect=lambda timeout: acquire(blocking=False)) as wait:
                    with self.assertRaisesRegex(ValueError, "模型辅助通道繁忙，请稍后再试。"):
                        self.core._advisory_json(*args)
                    wait.assert_called_once_with(timeout=15)
                self.assertIn("cursor", self.core.state())
            finally:
                resume.set()
            for future in active:
                self.assertEqual(future.result(), ({}, "synthetic"))
        for _ in range(4):
            self.assertTrue(lanes.acquire(blocking=False))
            self.addCleanup(lanes.release)

    def test_spec_prompt_separates_core_targets_from_subsystem_cards(self):
        prompt = core_service._spec_prompt([], [])
        self.assertNotIn("TI_TPS62088.pdf", prompt)
        self.assertNotIn("优先该子型号", prompt)
        self.assertEqual(core_service._spec_schema([])["properties"]["architectureSummary"]["maxLength"], 360)
        summary, cards = prompt.split("hardBoundaries", 1)
        rules, specs = cards.split("targetSpecs", 1)
        targets, questions = specs.split("openQuestions", 1)
        self.assertIn("suggestedProjectName ≤36 字", summary)
        self.assertRegex(summary, r"(禁止|严禁)[^。]*厂商[^。]*型号")
        for term in ("内部项目代号", "子型号", "固定输出", "TPS62088", "原文件名"):
            self.assertIn(term, summary)
        self.assertIn("architectureSummary ≤220 字", summary)
        self.assertRegex(summary, r"4～6\s*行")
        self.assertIn("分行列点", summary)
        self.assertIn("- ", summary)
        for term in ("VIN", "VOUT", "IOUT", "拓扑", "开关频率", "纹波", "精度", "LC", "电感", "电容",
                     "IQ", "ISD", "RDS(on)", "TJ", "PWM", "PFM", "UVLO", "OCP"):
            self.assertIn(term, summary)
        self.assertRegex(prompt, r"(?:轻载|PFM)[^。\n]*电流[^。\n]*(?:打嗝|锁存)[^。\n]*openQuestions")
        self.assertRegex(summary, r"禁止[^。]*面向[^。]*营销[^。]*定位")
        self.assertIn("不复述卡片条款", summary)
        self.assertIn("规格与边界", summary)
        self.assertIn("缺失工况", questions)
        for term in ("OCP 触发周期", "打嗝", "锁存", "结温降额", "LC 稳定组合矩阵", "PWM/PFM 切换条件", "禁悬空"):
            self.assertIn(term, rules)
        for term in ("UVLO 上升/下降阈值与迟滞", "高低侧限流", "持续/峰值负载", "RDS(on)", "tSS"):
            self.assertIn(term, targets)

    def test_pmic_goal_contains_only_summary_and_explicit_deliverables(self):
        self.request["existingGoal"] = ""
        data = synthesis()
        heading = data["architectureSummary"]
        for deliveries, suffix in (
            ([], ""),
            ([dict(item="版图报告", loc="p.25")], "\n\n【项目交付物要求】\n[p.25] 交付：版图报告"),
        ):
            with self.subTest(deliverables=deliveries):
                result = self.ingest(dict(data, deliverables=deliveries))
                self.assertEqual(result["source"], "ai")
                self.assertEqual(result["goalDraft"], heading + suffix)
                cards = {c["kind"]: c["body"] for c in result["candidateCards"]}
                for kind, detail in (("rule", data["hardBoundaries"][0]["rule"]),
                                     ("target", data["targetSpecs"][0]["target"]),
                                     ("question", data["openQuestions"][0]["detail"])):
                    self.assertNotIn(detail, result["goalDraft"])
                    self.assertIn(detail, cards[kind])
                    self.assertIn(detail, result["taskDraft"])
                    self.assertIn(detail, result["acceptDraft"])

    def test_summary_cleanup_applies_only_to_pmic_goals_after_citation_checks(self):
        raw = ("【项目定位与拓扑架构（源自 TI_TPS62088.pdf）】\n"
               "面向电池供电及嵌入式设备的同步降压转换器(p.1、p.7)\n"
               "- 高低侧 RDS(on)（参见 p.4～6）")
        clean = "同步降压转换器\n- 高低侧 RDS(on)"
        self.assertEqual(core_service._clean_pmic_goal_summary(raw), clean)
        self.assertEqual(core_service._clean_pmic_goal_summary("  【仅标题】  "), "【仅标题】")
        parsed = dict(fileName="buck.pdf", sha256=sha256(self.raw).hexdigest())
        data = dict(synthesis(), architectureSummary=raw)
        for pmic in (True, False):
            result = core_service._spec_synthesis(data, parsed, "", pmic_only=pmic)
            if pmic:
                self.assertEqual(result["goalDraft"], clean)
            else:
                self.assertTrue(result["goalDraft"].startswith("【项目定位与拓扑架构（源自 buck.pdf）】\n" + raw))

        self.request["existingGoal"] = ""
        # Page 7 of the synthetic PDF has no text and was excluded from the evidence.
        valid = self.ingest(dict(synthesis(), architectureSummary="同步降压(p.1、p.6)"))
        self.assertEqual((valid["source"], valid["goalDraft"]), ("ai", "同步降压"))
        for bad in ("(p.1、p.7)", "（参见 p.99）", "[见 p.99]"):
            with self.subTest(citation=bad):
                invalid = self.ingest(dict(synthesis(), architectureSummary="同步降压" + bad))
                self.assertEqual((invalid["source"], invalid["aiFallbackReason"]), ("template", self.AI_FAILURE))

    def test_non_pmic_synthesis_keeps_detailed_goal(self):
        data = synthesis()
        parsed = dict(fileName="buck.pdf", sha256=sha256(self.raw).hexdigest())
        result = core_service._spec_synthesis(data, parsed, "原目标", pmic_only=False)
        self.assertTrue(result["goalDraft"].startswith(
            "原目标\n\n【文档导入补充（buck.pdf · AI 提炼待核对）】\n【项目定位与拓扑架构（源自 buck.pdf）】"))
        for text in (data["hardBoundaries"][0]["rule"], data["targetSpecs"][0]["target"],
                     data["openQuestions"][0]["detail"]):
            self.assertIn(text, result["goalDraft"])

    def test_structured_synthesis_uses_late_pages_and_only_returns_drafts(self):
        data = synthesis()
        with patch.object(capture, "_cached_pdf_pages", wraps=capture._cached_pdf_pages) as fetch:
            result = self.ingest(data)
            fetch.assert_called_once()
        self.reader.assert_called_once()
        self.model.assert_called_once()
        profile, prompt, _, _, schema = self.model.call_args.args
        self.assertEqual((profile["effort"], self.profile["effort"]), ("low", "high"))
        self.assertIn("Matrix of Output Capacitor", prompt)
        self.assertIn("Keep FB away from SW.", prompt)
        for term in ("Min/Typ/Max", "LC", "RDS(on)", "ILIM", "UVLO", "OVP", "RθJA",
                     "每条目的出处仅填写在其 loc 字段", "禁止在 architectureSummary"):
            self.assertIn(term, prompt)
        locs = schema["properties"]["hardBoundaries"]["items"]["properties"]["loc"]["enum"]
        self.assertIn("p.16", locs)
        evidence = json.loads(prompt.split("规格资料 JSON\n", 1)[1])
        self.assertEqual(locs, evidence["locs"])
        self.assertEqual(locs, [s["loc"] for s in evidence["sections"]])
        self.assertTrue({"p.1 行1", "p.2", "p.7"}.isdisjoint(locs))
        self.assertEqual((result["source"], result["engine"]), ("ai", "synthetic"))
        self.assertIn(self.OMITTED, result["checkNotes"])
        self.assertEqual(result["goalDraft"], "保留原始目标\n\n【补充核心指标（待核对）】\n"
                         + data["architectureSummary"])
        for text in ("【不可越过的硬性边界与设计约束】", "【核心电气规格基线（待核对）】",
                     data["architectureSummary"], "[p.16] 外部 LC 组合", "[p.6][待核] VOUT",
                     "[p.25] 待拍板 · 反馈走线"):
            self.assertIn(text, result["taskDraft"])
            self.assertIn(text, result["acceptDraft"])
        self.assertEqual(result["metrics"], [dict(data["targetSpecs"][0], loc="[p.6]")])
        self.assertEqual(result["constraints"][0]["loc"], "[p.16]")
        self.assertEqual(result["deliverables"], [])
        for warning in ("编码替换符", "第 7 页", "24000", "反馈走线", "未给出结温"):
            self.assertIn(warning, "\n".join(result["checkNotes"]))
        cards = result["candidateCards"]
        self.assertEqual([c["kind"] for c in cards], ["rule", "target", "question"])
        self.assertEqual(result["suggestedTags"], ["Buck", "PWM"])
        self.assertEqual([c["needsCheck"] for c in cards], [False, True, True])
        self.assertIn("测试工况：VIN=3.3 V", cards[1]["body"])
        self.assertIn("核对提示：未给出结温", cards[1]["body"])
        digest = sha256(self.raw).hexdigest()[:12]
        for card, page in zip(cards, (16, 6, 25)):
            self.assertEqual(card["state"], "draft")
            self.assertEqual(card["tags"], ["规格基线", "Buck", "PWM"])
            self.assertEqual(card["source"], f"buck.pdf · [p.{page}] · SHA-256 {digest}")
        for field, limit in (("goalDraft", 12000), ("taskDraft", 4000), ("acceptDraft", 1500)):
            self.assertLessEqual(len(result[field]), limit)
        self.assertIn(digest, result["taskDraft"])

    def test_synthesis_deduplicates_baseline(self):
        data = dict(synthesis(), suggestedTags=["Buck", "规格基线", "PWM"])
        result = self.ingest(data)
        self.assertEqual(result["source"], "ai")
        self.assertEqual([c["tags"] for c in result["candidateCards"]], [["规格基线", "Buck", "PWM"]] * 3)

    def test_all_local_integrity_markers_survive_ai_synthesis(self):
        notes = [f"[行{i}] {marker}" for i, marker in enumerate(
            ("待定", "TBD", "缺少单位", "未注明", "冲突", "矛盾", "不同数值", "已截断"), 1)]
        parsed = dict(fileName="buck.pdf", sha256="0" * 64)
        result = core_service._spec_synthesis(synthesis(), parsed, "", baseline_notes=notes)
        self.assertTrue(set(notes).issubset(result["checkNotes"]))

    def test_invalid_tag_types_cannot_be_silently_dropped_or_truncated(self):
        schema = core_service._spec_schema(["p.6", "p.16", "p.25"])
        for bad in (None, 1, False, [], {}):
            with self.subTest(bad=bad):
                data = dict(synthesis(), suggestedTags=[" ", " Buck ", "Buck", bad])
                normalized = core_service._normalize_spec_response(data, schema)
                self.assertEqual(normalized["suggestedTags"], ["Buck", bad])
                with self.assertRaises(ValueError):
                    core_service._check_spec_response(data, schema, ["p.6", "p.16", "p.25"], None)
        tags = [*list("12345678"), 9]
        self.assertEqual(self.ingest(dict(synthesis(), suggestedTags=tags))["source"], "template")

    def test_spec_clip_uses_last_boundary_and_never_leaves_a_partial_value_or_comparator(self):
        clip = core_service._clip_spec_text
        self.assertEqual(clip("  5.0 V  ", 5), ("5.0 V", False))
        for mark in "。；;，, \n":
            with self.subTest(mark=mark):
                self.assertEqual(clip("甲" * 8 + "，乙" + mark + "无关内容", 12), ("甲" * 8 + "，乙", True))
        for value in ("-12.345mV", "+10.01°C", "90.00%", "0.45Ω", "2.54µA", "2.54μA", "45.0°C/W", "1.23 mA"):
            with self.subTest(value=value):
                self.assertEqual(clip("电气参数≤" + value + "正文", 8), ("电气参数", True))
        for op in ("<", ">", "≤", "≥", "=", "±", "~", "～", "-", ":", "：", ">="):
            with self.subTest(op=op):
                self.assertEqual(clip("限值" + op + "123.456V", 6), ("限值", True))
        self.assertEqual(clip("温度≤125 °C及其他", 7), ("温度", True))

    def test_missing_conditions_tbd_and_clipped_fields_always_require_review(self):
        base = dict(synthesis()["targetSpecs"][0], target="5 V", condition="TT", needsCheck=False, checkReason=" ")
        cases = [
            (dict(condition="  "), "工况"), (dict(target="tBd"), "待定"),
            (dict(condition="VIN=TBD"), "待定"), (dict(condition="待确认"), "待定"),
            (dict(target="待定"), "待定"), (dict(target="范围" * 88 + "≤2.9999mV"), "截断"),
            (dict(condition="工况" * 98 + "≥125.01°C"), "截断"),
            (dict(target="2.5 V", condition="A_TBD", checkReason="保留原提示"), "保留原提示"),
        ]
        rows = [dict(base, **change) for change, _ in cases] + [dict(base, condition="TBDX")]
        result = self.ingest(dict(synthesis(), targetSpecs=rows))
        self.assertEqual(result["source"], "ai")
        cards = [c for c in result["candidateCards"] if c["kind"] == "target"]
        self.assertEqual(len(cards), len(rows))
        for index, (_, hint) in enumerate(cases):
            metric, card = result["metrics"][index], cards[index]
            with self.subTest(row=index):
                self.assertTrue(metric["needsCheck"] and card["needsCheck"])
                self.assertIn(hint, metric["checkReason"])
                self.assertEqual(metric["checkReason"], card["checkReason"])
                self.assertIn("核对提示：" + metric["checkReason"], card["body"])
                self.assertIn(metric["checkReason"], "\n".join(result["checkNotes"]))
        self.assertEqual(result["metrics"][5]["target"], "范围" * 88)
        self.assertEqual(result["metrics"][6]["condition"], "工况" * 98)
        self.assertFalse(cards[-1]["needsCheck"])
        self.assertFalse(rows[0]["needsCheck"])
        clean = self.ingest(dict(synthesis(), targetSpecs=rows[:5]))
        self.assertNotIn("AI 提炼的部分字段", "\n".join(clean["checkNotes"]))
        for override in (dict(needsCheck=0), dict(checkReason=None)):
            self.assertEqual(self.ingest(dict(synthesis(), targetSpecs=[dict(rows[0], **override)]))["source"],
                             "template")

    def test_schema_overflow_keeps_ai_drafts_without_changing_original_response(self):
        data = synthesis()
        data.update(suggestedProjectName="  " + "电" * 61, architectureSummary="  " + "稳" * 361,
                    suggestedTags=[" ", " Buck ", "Buck", "A" * 25, "A" * 24, *list("1234567")])
        data["hardBoundaries"] = [dict(data["hardBoundaries"][0], rule=" " + "界" * 421)] * 10
        data["targetSpecs"] = [dict(data["targetSpecs"][0], name=f"  VOUT{i} ", condition="载" * 201)
                               for i in range(12)]
        data["openQuestions"] *= 2
        data["deliverables"] = [dict(item="报告", loc="p.1")] * 9
        with patch.object(self.core, "_advisory_json", return_value=(data, "synthetic")):
            result = self.core.operate(self.request)
        self.assertEqual(result["source"], "ai")
        self.assertNotIn("aiFallbackReason", result)
        self.assertIn("AI 提炼的部分字段或条目超出上限", "\n".join(result["checkNotes"]))
        self.assertEqual(result["suggestedProjectName"], "电" * 60)
        self.assertEqual(result["suggestedTags"], ["Buck", "A" * 24, *list("123456")])
        self.assertIn("稳" * 360, result["goalDraft"])
        self.assertNotIn("稳" * 361, result["goalDraft"])
        self.assertEqual(len(result["constraints"]), 9)
        self.assertEqual(result["candidateCards"][0]["body"], "界" * 420)
        self.assertEqual([s["name"] for s in result["metrics"]], [f"VOUT{i}" for i in range(11)])
        self.assertEqual(result["metrics"][0]["condition"], "载" * 200)
        self.assertEqual(len(result["deliverables"]), 8)
        self.assertEqual(len(data["targetSpecs"]), 12)
        self.assertEqual(data["targetSpecs"][0]["name"], "  VOUT0 ")

    def test_only_actual_clipping_warns_about_missing_spec_text(self):
        data = synthesis()
        data["targetSpecs"][0].update(target="  5 V  ")
        result = self.ingest(data)
        self.assertEqual(result["metrics"][0]["target"], "5 V")
        self.assertNotIn("AI 提炼的部分字段", "\n".join(result["checkNotes"]))
        data["targetSpecs"][0].update(target="限" * 181)
        result = self.ingest(data)
        self.assertEqual(result["metrics"][0]["target"], "限" * 180)
        self.assertIn("AI 提炼的部分字段", "\n".join(result["checkNotes"]))

    def test_clipping_does_not_hide_invalid_evidence_or_blank_rows(self):
        data = synthesis()
        data["targetSpecs"] *= 11
        for changes in (dict(target=" "), dict(loc="p.99"), dict(state="active"), dict(needsCheck=1),
                        dict(condition="a" * 201 + "[p.99]"),
                        dict(checkReason="a" * 181 + " password=synthetic")):
            with self.subTest(changes=changes):
                bad = dict(data["targetSpecs"][0], **changes)
                self.assertEqual(self.ingest(dict(data, targetSpecs=[*data["targetSpecs"], bad]))["source"], "template")

    def test_required_fields_cannot_be_empty_after_clipping_even_past_the_row_cap(self):
        locs = ["p.6", "p.16", "p.25"]
        schema = core_service._spec_schema(locs)
        for group, keys in (("hardBoundaries", ("title", "rule")), ("targetSpecs", ("name", "target")),
                            ("openQuestions", ("title", "detail")), ("deliverables", ("item",))):
            limits = schema["properties"][group]
            for field in keys:
                for n in (0, limits["maxItems"]):
                    data = dict(synthesis(), deliverables=[dict(item="规格报告", loc="p.6")])
                    text = "A" * (limits["items"]["properties"][field]["maxLength"] + 1)
                    row = data[group][0]
                    data[group] = [row] * n + [dict(row, **{field: text})]
                    with self.subTest(group=group, field=field, row=n), self.assertRaisesRegex(
                            ValueError, "文档提炼条目为空"):
                        core_service._check_spec_response(data, schema, locs, None)
        data = synthesis()
        data["hardBoundaries"][0]["rule"] = "A" * 421
        result = self.ingest(data)
        self.assertEqual((result["source"], result["aiFallbackReason"]), ("template", self.AI_FAILURE))
        self.assertTrue(all(card["body"].strip() for card in result["candidateCards"]))

    def test_pdf_pin_and_table_prose_are_not_unverified_locators(self):
        check = core_service._check_free_text_citations
        prose = "（引脚 P12 接功率地）（P1、P2 两相）（原文表 2 推荐组合）（P12）"
        self.assertEqual(self.ingest(dict(synthesis(), architectureSummary=prose))["source"], "ai")
        check(prose + " [p.4] [p4] (p.4, 7) (RDS(on), p.6)", {"p.4", "p.6", "p.7"})
        for ref in ("[表9]", "（表9·行2）", "[p4]", "[p.4]", "(p.1, 7)", "(RDS(on), p.6)"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "引用位置无效"):
                check(ref, {"p.1"})
        with self.assertRaisesRegex(ValueError, "引用位置无效"):
            check("（见表9）", {"表1·行1"})

    def test_docx_whole_table_citations_require_a_sent_row_and_keep_exact_row_checks(self):
        row = "<w:tr><w:tc><w:p><w:r><w:t>VIN 5 V</w:t></w:r></w:p></w:tc></w:tr>"
        raw = _docx(f"<w:tbl><w:tr/><w:tr/>{row}</w:tbl><w:tbl>{row}</w:tbl>")
        self.request.update(fileName="规格.docx", contentBase64=base64.b64encode(raw).decode())
        data = dict(synthesis(), hardBoundaries=[], openQuestions=[],
                    targetSpecs=[dict(synthesis()["targetSpecs"][0], loc="表1·行3", name="VIN", target="5 V")])
        for ref in ("[表1]", "[表 1, 表2]", "[表1·行3]"):
            with self.subTest(ref=ref):
                result = self.ingest(dict(data, architectureSummary="供电范围 " + ref))
                self.assertEqual(result["source"], "ai")
                self.assertEqual(result["metrics"][0]["loc"], "[表1·行3]")
        for ref in ("[表9]", "[表1, 表9]", "[表1·行2]"):
            with self.subTest(ref=ref):
                result = self.ingest(dict(data, architectureSummary="供电范围 " + ref))
                self.assertEqual(result["source"], "template")
                self.assertEqual(result["aiFallbackReason"], self.AI_FAILURE)
        data["targetSpecs"][0]["loc"] = "表1"
        self.assertEqual(self.ingest(data)["source"], "template")

    def test_citations_are_bound_to_sent_pages_and_ranges_have_two_bounded_endpoints(self):
        citations = ("[p.1, p.4] [p.4-6] [p.4~p.6] [p.4–6] [p.4-p.6] [P1，p. 4、6] "
                     "(p.4) (P1; p.4) [V] [A] [µF] [1] [待核]")
        self.assertEqual(self.ingest(dict(synthesis(), architectureSummary=citations))["source"], "ai")
        for loc in ("p.2", "p.7", "p.1 行1"):
            data = synthesis()
            data["targetSpecs"][0]["loc"] = loc
            with self.subTest(loc=loc):
                self.assertEqual(self.ingest(data)["source"], "template")
        for bad in ("[p.99]", "(p.99)", "[p.1，p.2]", "(p.4, 7)", "[p.1-99]", "[p.6-4]", "[p.1-25]",
                    "[p.2]", "[p.7]", "[行1]", "[表1·行3]"):
            with self.subTest(bad=bad):
                data = synthesis()
                data["targetSpecs"][0]["checkReason"] = "请核对 " + bad
                self.assertEqual(self.ingest(data)["source"], "template")

    def test_embedded_page_references_validate_every_endpoint_but_skip_exact_locators(self):
        locs = {"p.1", "p.4", "p.6", "p.25", "1、电气特性·行2", "见 p.99·行3", "电源（p.99）·行2"}
        core_service._check_free_text_citations(
            "[1、电气特性·行2] [见 p.99·行3] [电源（p.99）·行2] [见 p.4～P6] （参见 p.1） (Table 6-1, p.4) "
            "(100pF) (pMOS) [V] [1] [待核] [TP99] (RDS(on), p.6)", locs)
        for ref in ("[见 p.99]", "(见 p.99)", "（参见 p.99）", "[Table 6-1, p.99]", "[p.1, p.99]",
                    "[见 p.1, p.99]", "[见 p.4–7]", "(见 p.6-p.4)", "（页 P1—25）", "(RDS(on), p.99)"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "引用位置无效"):
                core_service._check_free_text_citations(ref, locs)
        self.assertEqual(self.ingest(dict(synthesis(), architectureSummary="[见 p.99]"))["source"], "template")

    def test_embedded_tables_and_abbreviated_page_lists_require_sent_evidence(self):
        locs = {"p.4", "p.6", "表1·行3", "表2·行1"}
        check = core_service._check_free_text_citations
        check("[见表1] （详见表 1·行3） [见表2·行1] (见 p.4, 6) (RDS(on), p.4) (RDS(on), p.4, 6) "
              "[见 P4，p.6、4；6] (100pF) (见 p.4, 100pF)", locs)
        for ref in ("[见表9]", "（表9·行2）", "[见表1·行2]", "(见表1和表2·行2)", "(见 p.4, 7)",
                    "(RDS(on), p.4, 7)", "（参见 P4；6、7）", "[参见 p.4，7, p.6]"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "引用位置无效"):
                check(ref, locs)

    def test_sheet_locators_fit_schema_after_normalization_and_remain_distinct(self):
        def workbook(*names):
            sheets = "".join(f'<sheet name="{name}" r:id="rId{i}"/>' for i, name in enumerate(names, 1))
            xml = f'<workbook xmlns="{_SHEET}" xmlns:r="{_REL}"><sheets>{sheets}</sheets></workbook>'
            return _xlsx('<row r="2"><c><v>VIN 5 V</v></c></row>', len(names), {"xl/workbook.xml": xml})

        long_name = "电气" * 100
        raw = workbook("Sheet1", "指标1", "  1、电气特性  ", "  VIN   条件 ", long_name, long_name + "B", "  ")
        self.request.update(fileName="规格.xlsx", contentBase64=base64.b64encode(raw).decode())
        loc = long_name[:120] + "·行2"
        data = dict(synthesis(), architectureSummary="规格 [1、电气特性·行2]", hardBoundaries=[], openQuestions=[],
                    targetSpecs=[dict(synthesis()["targetSpecs"][0], loc=loc)])
        result = self.ingest(data)
        self.assertEqual(result["source"], "ai")
        schema = self.model.call_args.args[4]["properties"]["targetSpecs"]["items"]["properties"]["loc"]
        self.assertEqual(schema["enum"], ["Sheet1·行2", "指标1·行2", "1、电气特性·行2", "VIN 条件·行2",
                                          loc, loc + "#2", "sheet7·行2"])
        self.assertTrue(all(len(ref) <= schema["maxLength"] for ref in schema["enum"]))
        with self.assertRaisesRegex(ValueError, "工作表名称无效"):
            capture.parse_spec_document("规格.xlsx", workbook("X" * 256))

    def test_non_pdf_section_cap_applies_before_locator_enum(self):
        lines = "\n".join(f"核对第{i}项" for i in range(1, 243))
        self.request.update(fileName="列表.txt", contentBase64=base64.b64encode(lines.encode()).decode())
        data = dict(synthesis(), hardBoundaries=[], targetSpecs=[], openQuestions=[],
                    deliverables=[dict(item="核对第240项", loc="行240")])
        result = self.ingest(data)
        self.assertEqual(result["source"], "ai")
        self.assertIn(self.OMITTED, result["checkNotes"])
        _, prompt, _, _, schema = self.model.call_args.args
        evidence = json.loads(prompt.split("规格资料 JSON\n", 1)[1])
        locs = schema["properties"]["deliverables"]["items"]["properties"]["loc"]["enum"]
        self.assertEqual(locs, [f"行{i}" for i in range(1, 241)])
        self.assertEqual(locs, [s["loc"] for s in evidence["sections"]])
        self.assertEqual(locs, evidence["locs"])
        data["deliverables"][0]["loc"] = "行241"
        self.assertEqual(self.ingest(data)["source"], "template")

    def test_ai_synthesis_keeps_local_conflict_locations(self):
        raw = b"VOUT=1 V @ TT\nVOUT=2 V @ TT"
        self.request.update(fileName="冲突.txt", contentBase64=base64.b64encode(raw).decode())
        data = dict(synthesis(), hardBoundaries=[], openQuestions=[],
                    targetSpecs=[dict(synthesis()["targetSpecs"][0], loc="行1", target="1 V", condition="TT")])
        result = self.ingest(data)
        self.assertEqual(result["source"], "ai")
        self.assertNotIn(self.OMITTED, result["checkNotes"])
        conflicts = [note for note in result["checkNotes"] if "不同数值" in note]
        self.assertEqual(len(conflicts), 1)
        self.assertIn("[行1] 与 [行2]", conflicts[0])
        self.assertIn("未给出结温", "\n".join(result["checkNotes"]))

    def test_core_advisory_sees_only_visible_drafts_and_only_marks_existing_lines(self):
        self.core.pmic_only = False
        parsed = dict(blocks=[dict(loc="[行1]", text="VIN=5 V"), dict(loc="[行2]", text="仅限本机原文")])
        drafts = dict(goalDraft="[行1] VIN=5 V", taskDraft="核对 [行1]", acceptDraft="待核 [行99]")
        baseline = dict(drafts, candidateCards=[dict(body="本机卡片")], checkNotes=["本机核对项"])
        with (patch.object(capture, "parse_spec_document", return_value=parsed),
              patch.object(capture, "organize_spec_document", return_value=baseline),
              patch.object(capture, "build_ai_spec_context") as build):
            result = self.ingest(dict(priorityLocs=["行1"]))
            self.assertEqual(result["source"], "ai")
            self.assertEqual(result["goalDraft"], "优先核对 · " + drafts["goalDraft"])
            profile, prompt, _, _, schema = self.model.call_args.args
            self.assertEqual(profile["effort"], "high")
            self.assertEqual(set(schema["properties"]), {"priorityLocs"})
            self.assertEqual(schema["properties"]["priorityLocs"]["items"]["enum"], ["行1"])
            self.assertEqual(json.loads(prompt.split("\n", 1)[1]), dict(drafts=drafts, locs=["行1"]))
            for reply in (synthesis(), dict(priorityLocs=["行2"]), dict(priorityLocs=["行99"])):
                self.assertEqual(self.ingest(reply)["source"], "template")
            build.assert_not_called()

    def test_pmic_keeps_priority_only_executor_compatibility(self):
        self.request.update(fileName="输入.txt", contentBase64=base64.b64encode(b"VIN=5 V @ TT").decode())
        result = self.ingest(dict(priorityLocs=["行1"]))
        self.assertEqual(result["source"], "ai")
        self.assertIn("优先核对", result["goalDraft"])
        self.assertIn("targetSpecs", self.model.call_args.args[4]["properties"])

    def test_priority_annotation_only_marks_the_appended_goal_suffix_in_both_modes(self):
        goal = "校准目标 [行1]\n[行1] 已由工程师确认"
        self.request.update(fileName="输入.txt", contentBase64=base64.b64encode(b"VIN=5 V @ TT").decode(),
                            existingGoal=goal)
        for mode in (True, False):
            with self.subTest(pmic=mode):
                self.core.pmic_only = mode
                result = self.ingest(dict(priorityLocs=["行1"]))
                self.assertEqual(result["source"], "ai")
                self.assertTrue(result["goalDraft"].startswith(goal))
                self.assertIn("优先核对 · ", result["goalDraft"][len(goal):])
                self.assertEqual("timeout" in self.model.call_args.kwargs, mode)

    def test_state_uses_one_snapshot_and_only_pmic_labels_the_architect_ingest_model(self):
        del self.core._advisory_profile
        models = self.core.router.snapshot(synthetic=True)
        models["routing"]["workers"]["architect"] = dict(provider="gemini", model="gemini-4-neon", effort="high")
        models["gemini"]["configured"] = True
        with patch.object(self.core.router, "snapshot", return_value=models) as snapshot:
            state = self.core.state()
            snapshot.assert_called_once()
            self.assertTrue(state["ingestReady"])
            self.assertEqual(state["ingestModel"], "Gemini · gemini-4-neon · low")
            self.assertEqual(state["modelRouting"]["workers"]["architect"]["effort"], "high")
            self.assertIsNone(self.core.state(after=state["cursor"]))
            models["gemini"]["configured"] = False
            offline = self.core.state(after=state["cursor"])
            self.assertTrue(offline["enabled"])  # Codex is available, the architect provider is not.
            self.assertEqual((offline["ingestReady"], offline["ingestModel"]), (False, ""))
            self.assertIsNone(self.core.state(after=offline["cursor"]))
            self.core.pmic_only = False
            with patch.object(runner, "fast_ingest_model") as discover:
                core_state = self.core.state(after=offline["cursor"])
            discover.assert_not_called()
            pmic_only_keys = {
                "ingestReady", "ingestModel", "cadenceEnv", "projectCadence", "crossProjectRuns", "assistantHistory",
            }
            self.assertTrue(set(state) >= pmic_only_keys)
            self.assertEqual(set(core_state), set(state) - pmic_only_keys)

    def test_discovery_outside_desk_lock_and_advisory_changes_invalidate_cursor(self):
        self.profile.update(model=runner.MODEL, tier="default")
        models = self.core.router.snapshot(synthetic=True)

        def discover():
            self.assertFalse(self.core.desk.lock._is_owned())
            return "gpt-6-luna"

        with (patch.object(self.core.router, "snapshot", return_value=models),
              patch.object(runner, "fast_ingest_model", side_effect=discover) as check):
            state = self.core.state()
            self.assertTrue(state["ingestReady"])
            self.assertIn("gpt-6-luna", state["ingestModel"])
            self.core._advisory_profile.return_value = None
            changed = self.core.state(after=state["cursor"])
            self.assertEqual((changed["ingestReady"], changed["ingestModel"]), (False, ""))
            self.assertIsNone(self.core.state(after=changed["cursor"]))
            self.assertEqual(check.call_count, 3)

    def test_state_and_ingest_use_one_route_and_retry_once_with_original_low_profile(self):
        del self.core._advisory_profile  # Exercise the real architect resolver against a synthetic snapshot.
        models = self.core.router.snapshot(synthetic=True)
        profile = models["routing"]["global"]
        profile.update(provider="codex", model=runner.MODEL, effort="high", tier="default")
        self.model.side_effect = [RuntimeError("unavailable"), dict(text=json.dumps(synthesis()))]
        with (patch.object(self.core.router, "snapshot", return_value=models) as snapshot,
              patch.object(runner, "fast_ingest_model", return_value="gpt-6-luna")):
            state = self.core.state()
            self.assertEqual(state["ingestModel"], "Codex · gpt-6-luna · low · priority")
            self.assertEqual(state["modelPresets"]["codex"], (runner.MODEL, "gpt-6.2-sol", "gpt-6-luna", "default"))
            result = self.core.operate(self.request)
            self.assertEqual(snapshot.call_count, 2)
        self.assertEqual(result["source"], "ai")
        self.assertEqual(result["engine"], f"Codex · {runner.MODEL} · low · default")
        self.assertNotIn("aiFallbackReason", result)
        first, retry = [call.args for call in self.model.call_args_list]
        self.assertEqual(first[0], dict(profile, model="gpt-6-luna", effort="low", tier="priority"))
        self.assertEqual(retry[0], dict(profile, effort="low"))
        self.assertEqual((first[1], first[4]), (retry[1], retry[4]))
        self.assertEqual(profile["effort"], "high")

    def test_invalid_schema_citation_and_empty_synthesis_retry_with_remaining_budget(self):
        self.profile.update(model=runner.MODEL, tier="default")
        bad_loc = synthesis()
        bad_loc["targetSpecs"][0]["loc"] = "p.99"
        for invalid in ({}, bad_loc, dict(synthesis(), architectureSummary="[见表9]"),
                        dict(synthesis(), architectureSummary=" ")):
            self.model.reset_mock()
            self.model.side_effect = [dict(text=json.dumps(invalid)), dict(text=json.dumps(synthesis()))]
            clock = SimpleNamespace(monotonic=Mock(side_effect=[100.0, 101.0, 148.0]))
            with (self.subTest(response=invalid), patch.object(core_service, "time", clock),
                  patch.object(runner, "fast_ingest_model", return_value="gpt-6-luna")):
                result = self.core.operate(self.request)
                self.assertEqual(result["source"], "ai")
                self.assertNotIn("aiFallbackReason", result)
                fast, retry = self.model.call_args_list
                self.assertEqual([fast.args[0]["model"], retry.args[0]["model"]], ["gpt-6-luna", runner.MODEL])
                self.assertEqual([fast.kwargs["timeout"], retry.kwargs["timeout"]], [48.0, 47.0])

    def test_no_retry_below_fifteen_seconds_or_on_same_profile(self):
        self.profile.update(model=runner.MODEL, tier="default")
        self.model.return_value = dict(text="{}")
        for fast, elapsed, expected in (("gpt-6-luna", 80.0, [48.0, 15.0]),
                                        ("gpt-6-luna", 80.1, [48.0]), (None, 1.0, [48.0])):
            self.model.reset_mock()
            clock = SimpleNamespace(monotonic=Mock(side_effect=[0.0, 0.0, elapsed]))
            with (self.subTest(fast=fast, elapsed=elapsed), patch.object(core_service, "time", clock),
                  patch.object(runner, "fast_ingest_model", return_value=fast)):
                result = self.core.operate(self.request)
                self.assertEqual(result["source"], "template")
                self.assertEqual(result["aiFallbackReason"], self.AI_FAILURE)
                self.assertEqual([c.kwargs["timeout"] for c in self.model.call_args_list], expected)

    def test_failed_retry_and_pinned_model_return_sanitized_reason(self):
        models = self.core.router.snapshot(synthetic=True)
        self.profile.update(model=runner.MODEL, tier="default")
        self.model.side_effect = RuntimeError("sensitive executor stderr")
        with (patch.object(self.core.router, "snapshot", return_value=models),
              patch.object(runner, "fast_ingest_model", return_value="gpt-6-luna")):
            for pinned, count in ((False, 2), (True, 1)):
                if pinned:
                    models["routing"]["workers"]["architect"] = {"model": runner.MODEL}
                self.model.reset_mock()
                result = self.core.operate(self.request)
                self.assertEqual(self.model.call_count, count)
                self.assertEqual(result["source"], "template")
                self.assertEqual(result["aiFallbackReason"], self.AI_FAILURE)
                self.assertNotIn("sensitive executor stderr", str(result))

    def test_custom_executor_skips_auto_discovery(self):
        models = self.core.router.snapshot(synthetic=True)
        models["routing"]["global"].update(model=runner.MODEL, tier="default")
        self.profile.update(model=runner.MODEL, tier="default")
        with (patch.object(self.core.router, "snapshot", return_value=models),
              patch.object(self.core.desk, "custom_executor", True),
              patch.object(self.core.desk, "execute", return_value=dict(text=json.dumps(synthesis()))) as execute,
              patch.object(runner, "fast_ingest_model") as discover):
            state = self.core.state()
            result = self.core.operate(self.request)
        discover.assert_not_called()
        self.assertEqual(execute.call_args.kwargs, {})
        self.assertTrue(state["ingestReady"])
        self.assertEqual(state["ingestModel"], f"Codex · {runner.MODEL} · low · default")
        self.assertEqual((result["source"], result["engine"]), ("ai", state["ingestModel"]))

    def test_invalid_response_returns_unchanged_template(self):
        with patch.object(self.core, "_advisory_profile", return_value=None):
            baseline = self.core.operate(self.request)
        self.assertEqual(baseline["source"], "template")
        self.assertNotIn("aiFallbackReason", baseline)
        expected = dict(baseline, aiFallbackReason=self.AI_FAILURE)
        for changes in (dict(loc="p.99"), dict(state="active"), dict(needsCheck=1), dict(target=" "),
                        dict(checkReason="password=synthetic")):
            data = synthesis()
            data["targetSpecs"][0].update(changes)
            with self.subTest(changes=changes):
                self.assertEqual(self.ingest(data), expected)
        for data in (dict(synthesis(), architectureSummary="拓扑 [p.99]"),
                     dict(synthesis(), architectureSummary="  "),
                     dict(synthesis(), hardBoundaries=[], targetSpecs=[], openQuestions=[]),
                     dict(synthesis(), suggestedFlow="active"), dict(synthesis(), candidateCards=[])):
            with self.subTest(keys=data.keys()):
                self.assertEqual(self.ingest(data), expected)
        self.assertEqual(self.model.call_count, 10)

    def test_text_delivery_and_effort_not_mutated(self):
        self.request.update(fileName="研制.txt", contentBase64=base64.b64encode("交付版图报告".encode()).decode())
        data = dict(synthesis(), architectureSummary="立项交付待核对。", hardBoundaries=[], targetSpecs=[],
                    openQuestions=[], deliverables=[dict(item="版图报告", loc="行1")])
        for effort, capped in (("xhigh", "low"), ("medium", "low"), ("low", "low")):
            with self.subTest(effort=effort):
                self.profile["effort"] = effort
                result = self.ingest(data)
                self.assertEqual(self.model.call_args.args[0]["effort"], capped)
                self.assertEqual(self.profile["effort"], effort)
                self.assertEqual(result["source"], "ai")
                self.assertEqual(result["candidateCards"], [])
                self.assertEqual(result["deliverables"], [
                    dict(item="版图报告", loc="[行1]", needsCheck=False, checkReason=""),
                ])
                for field in ("goalDraft", "taskDraft", "acceptDraft"):
                    self.assertIn("[行1] 交付：版图报告", result[field])
        self.reader.assert_not_called()

    def test_long_goals_preserve_local_and_ai_cards_at_their_respective_limits(self):
        note = "当前项目目标已接近 12000 字上限，未自动附加新目标文本，可先勾选导入下方规格与边界条目并手动精简目标。"
        data = synthesis()
        expected = self.ingest(data)["candidateCards"]
        supplement = "\n\n【补充核心指标（待核对）】\n" + data["architectureSummary"]
        for length in (11000, 12000 - len(supplement), 12000):
            with self.subTest(length=length):
                goal = self.request["existingGoal"] = "原" * length
                with patch.object(self.core, "_advisory_profile", return_value=None):
                    local = self.core.operate(self.request)
                self.assertEqual(local["goalDraft"], goal)
                self.assertIn(note, local["checkNotes"])
                self.assertTrue(local["candidateCards"])
                ai = self.ingest(data)
                self.assertEqual(ai["source"], "ai")
                self.assertEqual(ai["candidateCards"], expected)
                if length == 12000:
                    self.assertEqual(ai["goalDraft"], goal)
                    self.assertIn(note, ai["checkNotes"])
                else:
                    self.assertEqual(ai["goalDraft"], goal + supplement)
                    self.assertNotIn(note, ai["checkNotes"])

    def test_task_and_card_modes_validate_but_never_append_existing_goals(self):
        goal = "现有项目目标" * 2000
        pid = self.core.operate(dict(action="project", requestId=uuid4().hex, name="导入", goal=goal))["id"]
        self.request.pop("existingGoal")
        for mode in ("task_spec", "cards_only"):
            self.request.update(mode=mode, projectId=pid)
            with self.subTest(mode=mode), patch.object(self.core, "_advisory_profile", return_value=None):
                local = self.core.operate(self.request)
                self.assertNotIn("现有项目目标", local["goalDraft"])
                self.assertTrue(local["candidateCards"])
            self.request["existingGoal"] = goal
            ai = self.ingest(synthesis())
            self.assertEqual(ai["source"], "ai")
            self.assertNotIn("现有项目目标", ai["goalDraft"])
            self.assertEqual(len(ai["candidateCards"]), 3)
            with self.assertRaisesRegex(ValueError, "脱敏"):
                self.core.operate(dict(self.request, existingGoal="password=synthetic"))
            with self.assertRaises(Conflict):
                self.core.operate(dict(self.request, projectId="P-" + uuid4().hex))
            self.request.pop("existingGoal")

    def test_large_synthesis_preserves_goal_whole_rows_and_interleaved_card_cap(self):
        data = synthesis()
        self.request["existingGoal"] = "原目标" * 3200
        data["hardBoundaries"] = [dict(data["hardBoundaries"][0], rule="复核" * 208, scope="") for _ in range(9)]
        data["targetSpecs"] = [dict(data["targetSpecs"][0], condition="") for _ in range(11)]
        data["openQuestions"] *= 4
        result = self.ingest(data)
        self.assertEqual(result["source"], "ai")
        self.assertEqual(result["goalDraft"], self.request["existingGoal"] + "\n\n【补充核心指标（待核对）】\n"
                         + data["architectureSummary"])
        for field, limit in (("taskDraft", 4000), ("acceptDraft", 1500)):
            self.assertLessEqual(len(result[field]), limit)
            self.assertIn("部分条目未列出", result[field])
            for line in result[field].splitlines():
                if line.startswith("[p.16]"):
                    self.assertTrue(line.endswith("复核" * 208))
        cards = result["candidateCards"]
        self.assertEqual(len(cards), 24)
        self.assertEqual([c["kind"] for c in cards],
                         ["rule", "target", "question"] * 4 + ["rule", "target"] * 5 + ["target"] * 2)
        for group in ("hardBoundaries", "targetSpecs", "openQuestions"):
            with self.subTest(group=group):
                extra = {group: data[group] + [data[group][0]]}
                self.assertEqual(self.ingest(dict(data, **extra))["source"], "template")
        self.assertTrue(all(c["state"] == "draft" for c in cards))
        self.assertIn("核对原件", cards[0]["scope"])
        self.assertIn("原文未注明完整工况", cards[1]["scope"])
        self.assertLessEqual(len(result["checkNotes"]), 24)

    def test_private_path_beyond_preview_stops_model(self):
        for note in ("/home/user/dut.scs", "PACKAGE OUTLINE\n/home/user/dut.scs"):
            self.request["contentBase64"] = base64.b64encode(datasheet(note)).decode()
            result = self.ingest(synthesis())
            self.assertTrue(result["truncated"])
            self.assertNotIn("dut.scs", result["goalDraft"])
            self.assertEqual(result["source"], "template")
            self.assertEqual(result["aiFallbackReason"], "文档包含本机路径或私有标识，已自动启用离线隐私保护并采用本机规则提取。")
        self.model.assert_not_called()

    def test_truncated_cache_miss_stops_before_context_or_model(self):
        with (patch.object(capture, "_cached_pdf_pages", return_value=()) as fetch,
              patch.object(capture, "build_ai_spec_context") as build):
            result = self.ingest(synthesis())
        self.assertTrue(result["truncated"])
        self.assertEqual(result["source"], "template")
        self.assertTrue(result["candidateCards"])
        fetch.assert_called_once()
        build.assert_not_called()
        self.core._advisory_profile.assert_not_called()
        self.model.assert_not_called()

    def test_no_model_for_document_without_usable_evidence(self):
        self.reader.side_effect = None
        self.reader.return_value.stdout = json.dumps([2, ["Table of Contents", "PACKAGE OUTLINE\nDrawing"]])
        result = self.ingest(synthesis())
        self.assertEqual(result["source"], "template")
        self.model.assert_not_called()

    def test_many_scan_warnings_are_retained_within_note_cap(self):
        self.reader.side_effect = None
        self.reader.return_value.stdout = json.dumps([30, ["PWM\x01\nKeep FB away from SW."] + [""] * 29])
        question = dict(synthesis()["openQuestions"][0], loc="p.1")
        result = self.ingest(dict(synthesis(), hardBoundaries=[], targetSpecs=[], openQuestions=[question]))
        self.assertEqual(result["source"], "ai")
        self.assertLessEqual(len(result["checkNotes"]), 24)
        text = "\n".join(result["checkNotes"])
        self.assertEqual(text.count("编码替换符"), 1)
        self.assertIn("反馈走线", text)
        for page in range(2, 31):
            self.assertEqual(text.count(f"第 {page} 页未检出"), 1)

    def test_dense_multiline_pdf_retains_late_page_locators_in_schema_enum(self):
        self.reader.side_effect = None
        pages = ["\n".join(f"Line {i} transient curve note" for i in range(60)) for _ in range(36)]
        pages[0] = "TPS628303 Buck Converter\n" + pages[0]
        pages[3] = "7.1 Absolute Maximum Ratings\nVIN -0.3 V to 6.0 V"
        pages[5] = "7.5 Electrical Characteristics\nVFB 0.5 V +/-1%"
        pages[15] = "Matrix of Output Capacitor and Inductor Combinations\n0.47 uH + 20 uF"
        pages[24] = "Layout Guidelines\nIsolate FB trace from SW node"
        self.reader.return_value.stdout = json.dumps([36, pages])
        self.request["contentBase64"] = base64.b64encode(b"%PDF-1.4 dense 36-page datasheet").decode()
        result = self.ingest(synthesis())
        self.assertEqual(result["source"], "ai")
        self.assertIn(self.OMITTED, result["checkNotes"])
        locs = self.model.call_args.args[4]["properties"]["hardBoundaries"]["items"]["properties"]["loc"]["enum"]
        for expected in ("p.1", "p.4", "p.6", "p.16", "p.25"):
            self.assertIn(expected, locs)


class SimplifyGoal(unittest.TestCase):
    R1 = ("【项目定位与拓扑架构（源自 TI_TPS62088.pdf）】面向电池供电及嵌入式设备的微型高效率同步降压转换器，"
          "输入电压 2.4～5.5 V，输出电压 0.6～5.5 V，开关频率 4 MHz(p.1、p.7)。"
          "主型号 TPS62088 支持 3 A 输出，静态电流 IQ 4 μA，支持软启动、UVLO、OTP [p.1]。"
          "TPS62088A 和 TPS62089A 分别为 3 A 和 2 A 可调输出强制 PWM 版本。"
          "固定输出版本包括 TPS6208818、TPS6208833。")
    SPECS = [
        dict(kind="rule", title="外围 LC", body="电感 0.47 μH，输出电容 10～47 μF", scope="额定负载"),
        dict(kind="target", title="纹波与精度", body="输出纹波 ≤ 12 mV，反馈精度 ±1%", scope="PWM"),
    ]
    CLEAN = ("- 同步降压，VIN 2.4～5.5 V，VOUT 0.6～5.5 V，4 MHz\n"
             "- 负载 3 A，输出纹波 ≤ 12 mV，反馈精度 ±1%\n"
             "- 电感 0.47 μH，输出电容 10～47 μF\n"
             "- IQ 4 μA\n"
             "- 软启动、UVLO、OTP")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="aw-simplify-goal-")
        self.addCleanup(temp.cleanup)
        desk = jobs.Desk(Path(temp.name) / "desk", enabled=True)
        self.addCleanup(desk.close)
        self.core = CoreService(desk, pmic_only=True)
        self.addCleanup(self.core.close)
        self.pid = self.core.operate(dict(action="project", requestId=uuid4().hex, name="同步降压", goal=self.R1))["id"]
        self.request = dict(action="simplifyGoal", projectId=self.pid)
        for row in self.SPECS:
            self.change("capture", state="active", tags=["规格基线"], **row)
        self.models = self.core.router.snapshot(synthetic=True)
        self.models["routing"]["global"].update(provider="codex", model=runner.MODEL, effort="high", tier="default")
        self.enterContext(patch.object(self.core.router, "snapshot", return_value=self.models))
        self.discover = self.enterContext(patch.object(runner, "fast_ingest_model", return_value="gpt-6-luna"))
        self.model = self.enterContext(patch.object(self.core.router, "run", return_value=self.reply(self.CLEAN)))

    def change(self, action, **fields):
        return self.core.operate(dict(action=action, projectId=self.pid, requestId=uuid4().hex, **fields))

    @staticmethod
    def reply(goal):
        return dict(text=json.dumps(dict(goal=goal), ensure_ascii=False), engine="synthetic")

    def assert_bullets(self, goal):
        self.assertLessEqual(len(goal), 340)
        lines = goal.splitlines()
        self.assertIn(len(lines), (4, 5, 6))
        self.assertTrue(all(line.startswith("- ") and line[2:].strip() for line in lines))

    def assert_clean(self, goal):
        self.assert_bullets(goal)
        for noise in ("TPS62088", "TPS62089A", ".pdf", "【", "面向", "微型高效率", "p.1", "p.7",
                      "主型号", "固定输出版本", "强制 PWM 版本", "2 A"):
            self.assertNotIn(noise, goal)
        for value in ("2.4", "0.6", "5.5", "3 A", "4 MHz", "0.47", "10～47", "12 mV", "±1%", "4 μA"):
            self.assertIn(value, goal)

    def test_ai_uses_only_project_specs_and_returns_a_protected_draft_without_writing_r1(self):
        self.change("capture", kind="rule", library="personal", body="私人设计经验")
        self.change("capture", kind="question", body="待拍板的轻载模式")
        old = self.change("capture", kind="target", body="旧指标")
        self.change("retire", id=old["id"], rev=old["rev"], reason="撤回旧指标")
        before = self.core.view(self.pid)
        self.model.return_value = self.reply("【来自参考手册】\n" + self.CLEAN + "(p.1、p.7)")
        with (patch.object(self.core.router, "protect", wraps=self.core.router.protect) as protect,
              patch.object(self.core.collab, "contains_key", wraps=self.core.collab.contains_key) as check):
            result = self.core.operate(self.request)
        self.assertEqual(result, dict(ok=True, source="ai", engine="synthetic", goal=self.CLEAN, warning="",
                                      reason="精简项目目标为纯芯片核心指标，剔除参考型号版本与营销描述"))
        self.assert_clean(result["goal"])
        protect.assert_any_call(result)
        check.assert_any_call(result)
        self.model.assert_called_once()
        profile, prompt, _, _, schema = self.model.call_args.args
        self.assertEqual((profile["model"], profile["effort"], self.model.call_args.kwargs["timeout"]),
                         ("gpt-6-luna", "low", 35))
        self.assertEqual(schema["properties"], dict(goal=dict(type="string", minLength=1, maxLength=360)))
        self.assertEqual(schema["required"], ["goal"])
        self.assertFalse(schema["additionalProperties"])
        instructions, payload = prompt.rsplit("\n", 1)
        self.assertIn("220", instructions)
        for term in ("型号", "营销", "纹波", "电感", "电容", "编造"):
            self.assertIn(term, instructions)
        data = json.loads(payload)
        self.assertEqual(data["raw_goal"], self.R1)
        self.assertCountEqual(data["specCards"], self.SPECS)
        self.assertEqual(self.core.view(self.pid), before)
        self.assertFalse(self.core.desk.rows)

    def test_pending_stored_and_unsaved_goals_cannot_be_simplified(self):
        placeholder = "正在从《Buck Rev.2.pdf》后台提炼长期目标，请稍候…"
        self.change("goal", goal=placeholder, rev=1, reason="开始导入")
        for request in (self.request, dict(self.request, goal="  " + placeholder)):
            with self.assertRaisesRegex(ValueError, "后台规格提炼尚未写入正式目标，请重新导入规格书或直接填写目标。"):
                self.core.operate(request)
        self.model.assert_not_called()
        self.assertEqual(self.core.view(self.pid)["project"]["goal"], placeholder)
        self.assertEqual(self.core.operate(dict(self.request, goal=self.R1))["source"], "ai")

    def test_unsaved_goal_and_bounded_card_fields_reach_the_same_prompt_on_retry(self):
        cards = [dict(kind="target", title=str(i), body="供" * 181, scope="载" * 101) for i in range(17)]
        for row in cards:
            self.change("capture", state="active", **row)
        self.model.side_effect = [RuntimeError("private diagnostic"), self.reply(self.CLEAN)]
        draft = self.CLEAN + "\n- 继续核实芯片目标"
        result = self.core.operate(dict(self.request, goal=draft))
        self.assertEqual((result["source"], result["goal"]), ("ai", self.CLEAN))
        self.assertNotIn("private diagnostic", str(result))
        fast, retry = self.model.call_args_list
        self.assertEqual([c.kwargs["timeout"] for c in (fast, retry)], [35, 40])
        self.assertEqual(retry.args[0], dict(self.models["routing"]["global"], effort="low"))
        self.assertEqual(fast.args[1], retry.args[1])
        payload = json.loads(fast.args[1].rsplit("\n", 1)[1])
        self.assertEqual(payload["raw_goal"], draft)
        items = payload["specCards"]
        self.assertEqual((len(items), max(len(c["body"]) for c in items), max(len(c["scope"]) for c in items)),
                         (16, 180, 100))
        self.assertEqual(self.core.view(self.pid)["project"]["goal"], self.R1)

    def test_unavailable_or_disabled_provider_falls_back_to_deterministic_rules(self):
        expected = core_service._offline_simplify_goal(self.R1, self.SPECS)
        self.assert_clean(expected)
        for enabled, available in ((False, True), (True, False)):
            self.models["codex"] = available
            with self.subTest(enabled=enabled), patch.object(self.core.desk, "enabled", enabled):
                result = self.core.operate(dict(self.request, goal=None))
                self.assertEqual((result["source"], result["goal"]), ("template", expected))
        self.model.assert_not_called()

    def test_private_goal_or_spec_never_reaches_model(self):
        path = r"C:\private\dut.scs"
        for private_card in (False, True):
            with self.subTest(private_card=private_card):
                if private_card:
                    self.change("capture", kind="rule", state="active", tags=["规格基线"], body="电感 0.47 μH", scope=path)
                goal = self.R1 if private_card else self.R1 + "\n" + path
                result = self.core.operate(dict(self.request, goal=goal))
                self.assertEqual(result["source"], "template")
                self.assertEqual(result["warning"], "目标或规格含本机路径或受保护字样，已改用本机规则精简，请核对数值。")
                self.assert_clean(result["goal"])
                self.assertNotIn("dut.scs", str(result))
        self.model.assert_not_called()

    def test_sparse_offline_input_does_not_turn_skus_or_locators_into_numbers(self):
        raw = "【选型】LMR12345-A、mpm1234B、LTC1234、ADP1234；同步降压[表3]（见行7）[段落15]"
        result = core_service._offline_simplify_goal(raw, [])
        self.assert_bullets(result)
        self.assertNotRegex(result, r"[\d【】\[\]]|选型|段落")

    def test_offline_retains_named_ranges_and_resistances_without_promoting_test_conditions(self):
        raw = ("- VIN 2.4～5.5 V，VOUT 0.6～5.5 V，4 MHz\n"
               "- IQ 0.2 mA，高低侧 RDS(on) 分别为 25 mΩ 和 50 mΩ\n"
               "- TJ -40～125°C，OCP、UVLO")
        card = dict(kind="target", title="输出纹波", body="指标项：输出纹波\n目标规格：≤ 12 mV\n测试工况：VIN 3.7 V")
        goal = core_service._offline_simplify_goal(raw, [card])
        self.assert_bullets(goal)
        for text in ("VOUT 0.6～5.5 V", "IQ 0.2 mA", "25 mΩ 和 50 mΩ", "TJ -40～125°C", "输出纹波：≤ 12 mV"):
            self.assertIn(text, goal)
        self.assertNotIn("3.7 V", goal)
        self.assertNotIn("待核对", goal)

    def test_unusable_ai_draft_falls_back_after_both_routes(self):
        for reply in (self.CLEAN + " TPS62088A", self.CLEAN + " TI_TPS62088.pdf", "一整段未整理的内容"):
            with self.subTest(reply=reply):
                self.model.reset_mock()
                self.model.return_value = self.reply(reply)
                result = self.core.operate(self.request)
                self.assertEqual([c.kwargs["timeout"] for c in self.model.call_args_list], [35, 40])
                self.assertEqual(result["source"], "template")
                self.assert_clean(result["goal"])

    def test_same_profile_invalid_reply_does_not_retry_or_return_unchecked_text(self):
        self.discover.return_value = None
        self.model.return_value = dict(text='{"goal": ""}')
        result = self.core.operate(self.request)
        self.model.assert_called_once()
        self.assertEqual(result["source"], "template")
        self.assert_clean(result["goal"])

    def test_rejects_unknown_fields_bad_goals_or_projects_before_model(self):
        with self.assertRaisesRegex(ValueError, "当前目标为空"):
            self.core.operate(dict(self.request, goal="  "))
        for invalid in (dict(requestId=uuid4().hex), dict(goal=1), dict(goal="长" * 12001),
                        dict(projectId=""), dict(projectId="bad-id"), dict(projectId="P-" + uuid4().hex)):
            with self.subTest(fields=list(invalid)), self.assertRaises(ValueError):
                self.core.operate(dict(self.request, **invalid))
        with patch.object(self.core, "_closing_projects", {self.pid}), self.assertRaises(Conflict):
            self.core.operate(self.request)
        self.model.assert_not_called()

    def test_requires_goal_edit_authority_even_for_a_preview(self):
        with patch.object(self.core.collab, "is_removed_member", return_value=True), self.assertRaises(Conflict):
            self.core.operate(self.request)
        for domains in ([], ["circuit"]):
            with (patch.object(self.core.collab, "identity", return_value=dict(isHost=False, domains=domains)),
                  self.assertRaisesRegex(ValueError, "共同目标")):
                self.core.operate(self.request)
        self.model.assert_not_called()
        for member in (dict(isHost=True, domains=["circuit"]), dict(isHost=False, domains=["architecture"])):
            with patch.object(self.core.collab, "identity", return_value=member):
                self.assertEqual(self.core.operate(self.request)["source"], "ai")


class SpecKnowledgeBoundary(unittest.TestCase):
    SPEC = ("target", "question")
    REUSABLE = ("lesson", "rule", "counterexample", "decision", "evidence", "note")
    ERROR = "单项目定量规格指标与立项待拍板项仅作为当前项目标尺，不可存入跨项目本人知识库"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="aw-spec-boundary-")
        self.addCleanup(temp.cleanup)
        desk = jobs.Desk(Path(temp.name) / "desk", enabled=False)
        self.addCleanup(desk.close)
        self.core = CoreService(desk, pmic_only=True)
        self.addCleanup(self.core.close)
        self.pid = self.project("合成项目")

    def project(self, name):
        return self.core.operate(dict(action="project", requestId=uuid4().hex, name=name, goal="隔离验证"))["id"]

    def change(self, action, **fields):
        return self.core.operate(dict(action=action, projectId=self.pid, requestId=uuid4().hex, **fields))

    def heads(self):
        return {c["id"]: c for c in self.core.view(self.pid)["cards"]}

    def analyze(self, **fields):
        return self.core.operate(dict(action="analyzeKnowledge", projectId=self.pid, **fields))

    def batch_specs(self, *cards):
        return self.core.operate(dict(action="batchAnalyzeKnowledge", projectId=self.pid, pmicModule="specs",
                                      cardIds=[c["id"] for c in cards]))

    def host(self):
        # Use the real host event and store paths without creating a listener.
        with patch.object(self.core.collab, "_bind") as bind, patch("core_collab._Runtime.start"):
            bind.return_value.server_port = 53000
            self.change("collabHost", ip="127.0.0.1", port=0, name="李工", domains=["circuit"])

    def test_local_core_tracks_mode_changes_without_opening_a_socket(self):
        srv = SimpleNamespace(_gate=self.core.desk.lock, _closing=False, _core=None, desk=self.core.desk,
                              _isolated=True, pmic_only=False)
        with patch("core_service.CoreService", return_value=self.core) as factory:
            for mode in (False, True, False):
                srv.pmic_only = mode
                self.assertIs(server.Local.core(srv), self.core)
                self.assertIs(self.core.pmic_only, mode)
            factory.assert_called_once_with(srv.desk, allow_loopback=True, pmic_only=False)

    def test_background_goal_blocks_dispatch_and_archive_until_manually_revised(self):
        self.enterContext(patch.object(self.core.desk, "enabled", True))
        self.enterContext(patch.object(self.core.desk, "custom_executor", True))
        self.enterContext(patch.object(self.core.desk, "execute", side_effect=AssertionError("unexpected dispatch")))
        placeholder = "正在从《Buck Rev.2.pdf》后台提炼长期目标，请稍候…"
        self.assertTrue(core_service._PENDING_GOAL_RE.match("  " + placeholder))
        self.change("goal", rev=1, goal=placeholder, reason="开始导入")
        spec = dict(projectId=self.pid, flow="technical", task="检查规格与边界")
        dispatch_reason = "规格书后台提炼尚未完成，请等待目标自动更新或先手动修订确认项目目标后再派工。"
        archive_reason = "规格书后台提炼尚未完成，请等待导入结束或手动修订确认项目目标后再结项。"
        preview = self.core.preview(spec)
        self.assertEqual(preview["blockers"], [dispatch_reason])
        with self.assertRaisesRegex(ValueError, "阻塞"):
            self.core.dispatch(dict(action="dispatch", spec=spec, digest=preview["digest"],
                                    requestId=uuid4().hex, confirmed=True))
        self.assertFalse(self.core.desk.rows)
        archive = self.change("previewProjectArchive")
        self.assertIn(archive_reason, archive["blockers"])
        with self.assertRaisesRegex(Conflict, "后台提炼尚未完成"):
            self.change("archiveAndDeleteProject", confirmName="合成项目", previewDigest=archive["previewDigest"])
        self.change("goal", rev=2, goal="已确认 VIN 5 V。历史提示：" + placeholder, reason="人工复核")
        self.assertFalse(self.core.preview(spec)["blockers"])
        self.assertFalse(self.change("previewProjectArchive")["blockers"])

    def test_pending_goal_blocks_host_before_bind_and_at_publication(self):
        placeholder = "正在从《Buck.pdf》后台提炼长期目标…"
        host = dict(ip="127.0.0.1", port=0, name="李工", domains=["circuit"], autoShareCards=True)
        listener = Mock(server_port=53000)

        def change_during_bind(*args):
            self.change("goal", rev=1, goal=placeholder, reason="开始导入")
            return listener

        with patch.object(self.core.collab, "_bind", side_effect=change_during_bind) as bind:
            for _ in range(2):
                with self.assertRaisesRegex(Conflict, "后台提炼尚未完成.*再开启团队协同"):
                    self.change("collabHost", **host)
                self.assertNotIn(self.pid, self.core.collab.rooms)
            bind.assert_called_once()
            listener.server_close.assert_called_once()
        self.change("goal", rev=2, goal="确认 VIN 5 V", reason="核对规格")
        self.host()
        self.assertIn(self.pid, self.core.collab.rooms)

    def test_released_read_only_replica_can_archive_a_legacy_pending_goal(self):
        self.change("goal", rev=1, goal="正在从《Buck.pdf》后台提炼长期目标…", reason="旧版协同副本")
        self.assertTrue(self.change("previewProjectArchive")["blockers"])
        with patch.object(self.core.collab, "is_removed_member", return_value=True):
            with patch.object(self.core.desk, "active_project_jobs", return_value=["W-1"]):
                self.assertIn("W-1", self.change("previewProjectArchive")["blockers"][0])
            archive = self.change("previewProjectArchive")
            self.assertEqual(archive["blockers"], [])
            self.change("archiveAndDeleteProject", confirmName="合成项目", previewDigest=archive["previewDigest"])
        self.assertFalse(self.core.store.has_project(self.pid))

    def test_batch_tags_are_mode_specific_and_keep_validated_project_drafts(self):
        tags = [f"T{i}" for i in range(24)]
        rows = [dict(kind="target", body="VIN 2.25~5.5 V", tags=tags, library="personal", state="active"),
                dict(kind="rule", body="FB 远离 SW", tags=["FB", "规格基线", "FB"]),
                dict(kind="question", body="负载工况？")]
        for pmic, expected in (
            (True, [["规格基线", *tags[:23]], ["规格基线", "FB"], ["规格基线"]]),
            (False, [tags, ["FB", "规格基线"], []]),
        ):
            with self.subTest(pmic=pmic):
                self.core.pmic_only = pmic
                request = dict(action="batchCaptureDrafts", projectId=self.pid, requestId=uuid4().hex, cards=rows)
                result = self.core.operate(request)
                self.assertEqual(self.core.operate(request), result)
                heads = self.heads()
                saved = [heads[c["id"]] for c in result["created"]]
                self.assertEqual([c["tags"] for c in saved], expected)
                for c in saved:
                    self.assertEqual((c["library"], c["state"], c["refs"]), ("project", "draft", []))
                    self.assertFalse(c.get("shared"))

    def test_batch_validates_tags_before_truncating_and_writes_nothing_on_error(self):
        for tags in ("VIN", [{}], ["VIN"] * 25, [str(i) for i in range(23)] + [" "]):
            with self.subTest(tags=tags), self.assertRaisesRegex(ValueError, "标签"):
                self.change("batchCaptureDrafts", cards=[dict(body="有效草稿"), dict(body="无效标签", tags=tags)])
        self.assertFalse(self.heads())

    def test_batch_keeps_knowledge_kinds_out_of_baseline(self):
        tags = ["规格基线", "FB", "文档导入"]
        rows = [dict(kind=kind, tags=tags, body=kind) for kind in ("lesson", "counterexample", "decision", "evidence")]
        result = self.change("batchCaptureDrafts", cards=rows + [dict(body="默认备注")])
        heads = self.heads()
        self.assertEqual([heads[row["id"]]["tags"] for row in result["created"]], [["FB"]] * 4 + [["规格基线"]])

    def test_batch_analyze_imported_specs_keeps_check_hints_and_open_decisions_pending(self):
        data = synthesis()
        data["openQuestions"][0]["detail"] = "同步整流与异步整流的取舍"
        cards = core_service._spec_cards(data, "示例.pdf", "a" * 64, ["文档导入"])
        self.assertTrue(cards[1]["needsCheck"])
        cards.extend([dict(kind="target", body="IQ 10 µA", scope="TT，25 ℃"),
                      dict(kind="target", body="VREF 1.20 V", needsCheck=True)])
        created = self.change("batchCaptureDrafts", cards=cards)["created"]
        before = self.heads()
        result = self.batch_specs(*created)
        self.assertEqual((result["ok"], result["source"], result["engine"]), (True, "template", "本机工程规则"))
        items = result["items"]
        self.assertEqual([row["verdict"] for row in items],
                         ["clean", "needs_detail", "needs_detail", "clean", "needs_detail"])
        self.assertEqual(items[2]["suggestedKind"], "question")
        self.assertIn("立项待拍板", " ".join(items[2]["questions"]))
        for row, card in zip(items, created):
            self.assertEqual(set(row), {"id", "code", "rev", "verdict", "summary", "suggestedKind",
                                        "suggestedTags", "questions", "conflicts", "combined", "adoptable"})
            self.assertEqual([row[k] for k in ("id", "code", "rev")], [card[k] for k in ("id", "code", "rev")])
            self.assertIs(row["adoptable"], row["verdict"] == "clean")
            self.assertTrue(row["summary"])
            self.assertIsNone(row["combined"])
            self.assertTrue({"规格基线", "文档导入"}.isdisjoint(row["suggestedTags"]))
        self.assertEqual(self.heads(), before)

    def test_batch_adopt_cannot_reclassify_unresolved_specs_to_bypass_review(self):
        clean, question, target = self.change("batchCaptureDrafts", cards=[
            dict(kind="target", body="IQ 10 µA", scope="TT，25 ℃"),
            dict(kind="question", body="同步整流与异步整流的取舍"),
            dict(kind="target", body="VIN 5 V", needsCheck=True),
        ])["created"]
        before = self.heads()
        for blocked in (question, target):
            with self.subTest(code=blocked["code"]), self.assertRaisesRegex(ValueError, "待拍板|指标待核"):
                self.change("batchAdoptCards", pmicModule="specs", items=[
                    dict(id=clean["id"], rev=1),
                    dict(id=blocked["id"], rev=1, applySuggested=True, suggestedKind="rule"),
                ])
            self.assertEqual(self.heads(), before)

    def test_batch_rechecks_condition_after_suggestion_in_preview_and_adoption(self):
        self.change("capture", kind="target", body="VIN 5 V", state="active")
        cards = self.change("batchCaptureDrafts", cards=[
            dict(kind="note", body="开关频率 TBD"),
            dict(kind="rule", body="VIN 5 V，原文未注明完整工况"),
            dict(kind="target", body="IQ 10 µA", scope="温度 TBD"),
            dict(kind="note", body="VREF 1.20 V", scope="TT，25 ℃"),
        ])["created"]
        self.assertEqual(self.batch_specs(cards[1])["items"][0]["verdict"], "merge")
        suggestions = [dict(id=c["id"], suggestedKind="target", suggestedTags=[], summary="建议转为指标",
                            needsDetail=False, question="") for c in cards]
        suggestions[0].update(needsDetail=True, question="请确认开关频率。")
        profile = dict(provider="codex", model="stub", effort="high")
        with (patch.object(self.core, "_advisory_profile", return_value=profile),
              patch.object(self.core, "_advisory_json", return_value=(dict(items=suggestions), "stub"))):
            result = self.batch_specs(*cards)
        self.assertEqual(result["source"], "ai")
        self.assertIn(suggestions[0]["question"], result["items"][0]["questions"])
        before = self.heads()
        entries = [dict(id=c["id"], rev=c["rev"], applySuggested=True, suggestedKind="target") for c in cards]
        for item, entry in zip(result["items"][:-1], entries[:-1]):
            with self.subTest(code=item["code"]):
                self.assertEqual((item["verdict"], item["combined"], item["adoptable"]), ("needs_detail", None, False))
                self.assertEqual(item["questions"].count(core_service._SPEC_CHECK_REASON), 1)
                self.assertIn(core_service._SPEC_CHECK_REASON, item["summary"])
                with self.assertRaisesRegex(ValueError, "规格指标待核"):
                    self.change("batchAdoptCards", pmicModule="specs", items=[entries[-1], entry])
                self.assertEqual(self.heads(), before)
        self.assertTrue(result["items"][-1]["adoptable"])
        self.change("batchAdoptCards", pmicModule="specs", items=[entries[-1]])
        self.assertEqual(self.heads()[cards[-1]["id"]]["kind"], "target")

    def test_batch_analyze_only_earlier_clean_drafts_affect_later_specs(self):
        first, duplicate, different = self.change("batchCaptureDrafts", cards=[
            dict(kind="target", body="VREF 1.20 V"), dict(kind="target", body="VREF 1.20 V"),
            dict(kind="target", body="VREF 1.25 V")])["created"]
        for a, b in ((first, duplicate), (duplicate, first)):
            items = self.batch_specs(a, b, different)["items"]
            self.assertEqual([row["verdict"] for row in items], ["clean", "needs_detail", "conflict"])
            self.assertIsNone(items[1]["combined"])
            self.assertIn("同批待核草稿 " + a["code"], items[1]["summary"])
            self.assertEqual([hit["id"] for hit in items[2]["conflicts"]], [a["id"]])
            self.assertIn(a["code"], items[2]["summary"])
        self.assertTrue(all(c["state"] == "draft" for c in self.heads().values()))

    def test_batch_analyze_stale_active_spec_requires_revalidation_after_basis_changes(self):
        basis = self.change("capture", kind="rule", body="电源分域供电", state="active")
        spec = self.change("capture", kind="target", body="VREF 1.20 V", state="active",
                           refs=[dict(id=basis["id"], rev=1)])
        self.change("revise", id=basis["id"], rev=1, body="模拟电源独立供电", reason="更新供电方案")
        self.assertTrue(self.heads()[spec["id"]]["stale"])
        with patch.object(core_intake, "analyze_knowledge", wraps=core_intake.analyze_knowledge) as audit:
            row, = self.batch_specs(spec)["items"]
        self.assertEqual(audit.call_args.args[0]["targetId"], spec["id"])
        self.assertEqual(row["verdict"], "needs_detail")
        self.assertIn("重验修订", " ".join(row["questions"]))
        self.assertFalse(row["adoptable"])

    def test_batch_analyze_single_fast_advice_can_only_tighten_local_results(self):
        active = self.change("capture", kind="target", body="VREF 1.20 V", state="active")
        self.change("capture", library="personal", body="PERSONAL_ONLY", state="active")
        self.change("capture", kind="lesson", body="MEMORY_ONLY", state="active")
        cards = self.change("batchCaptureDrafts", cards=[
            dict(kind="target", body="VREF 1.25 V"), dict(kind="target", body="VREF 1.20 V"),
            dict(kind="question", body="架构取舍"), dict(kind="target", body="IQ 10 µA"),
            dict(kind="note", body="反馈走线远离开关节点")])["created"]
        local = self.batch_specs(*cards)["items"]
        self.assertEqual([row["verdict"] for row in local], ["conflict", "merge", "needs_detail", "clean", "clean"])
        self.assertEqual(local[0]["conflicts"][0]["id"], active["id"])
        self.assertEqual(local[1]["combined"]["targetId"], active["id"])
        suggestions = [dict(id=c["id"], suggestedKind="rule", suggestedTags=["规格基线", "FB"],
                            summary="核对走线边界", needsDetail=False, question="") for c in cards]
        suggestions[3].update(needsDetail=True, question="请补充静态电流的负载工况。")
        profile = dict(provider="codex", model="stub", effort="high")
        reply = dict(items=suggestions[::-1])
        with (patch.object(self.core, "_advisory_profile", return_value=profile),
              patch.object(self.core, "_advisory_json", return_value=(reply, "stub")) as model):
            result = self.batch_specs(*cards)
        model.assert_called_once()
        fast, prompt, schema = model.call_args.args
        self.assertEqual((fast["effort"], model.call_args.kwargs["timeout"]), ("low", 45))
        self.assertIs(schema, core_service.BATCH_KNOWLEDGE_AUDIT_SCHEMA)
        for card in cards:
            self.assertIn(card["id"], prompt)
        self.assertNotIn("PERSONAL_ONLY", prompt)
        self.assertNotIn("MEMORY_ONLY", prompt)
        self.assertEqual((result["source"], result["engine"]), ("ai", "stub"))
        items = result["items"]
        self.assertEqual([row["id"] for row in items], [c["id"] for c in cards])
        self.assertEqual([row["verdict"] for row in items],
                         ["conflict", "merge", "needs_detail", "needs_detail", "clean"])
        self.assertEqual([row["adoptable"] for row in items], [False] * 4 + [True])
        self.assertEqual(items[0]["conflicts"], local[0]["conflicts"])
        self.assertEqual(items[1]["combined"], local[1]["combined"])
        self.assertEqual(items[2]["suggestedKind"], "question")
        self.assertIn(suggestions[3]["question"], items[3]["questions"])
        self.assertEqual(items[4]["suggestedKind"], "rule")
        self.assertEqual(items[4]["summary"], "核对走线边界")
        self.assertIn("FB", items[4]["suggestedTags"])
        self.assertNotIn("规格基线", items[4]["suggestedTags"])

    def test_batch_analyze_falls_back_on_timeout_private_input_and_protected_reply(self):
        card = self.change("capture", kind="target", body="VIN 5 V")
        private = self.change("capture", kind="target", body=r"原件 D:\private\spec.pdf")
        baseline = self.batch_specs(card)
        reply = dict(items=[dict(id=card["id"], suggestedKind="rule", suggestedTags=["FB"],
                                 summary="SENSITIVE_RESULT", needsDetail=False, question="")])
        self.enterContext(patch.object(self.core, "_advisory_profile",
                                       return_value=dict(provider="codex", model="stub", effort="low")))
        with patch.object(self.core, "_advisory_json", side_effect=TimeoutError("diagnostic")) as model:
            self.assertEqual(self.batch_specs(private)["source"], "template")
            model.assert_not_called()
            self.assertEqual(self.batch_specs(card), baseline)
            model.assert_called_once()
        with (patch.object(self.core, "_advisory_json", return_value=(reply, "stub")) as model,
              patch.object(self.core.collab, "contains_key", side_effect=lambda obj: "SENSITIVE_RESULT" in str(obj))):
            self.assertEqual(self.batch_specs(card), baseline)
            model.assert_called_once()
        protect = self.core.router.protect

        def guard(obj, **kwargs):
            if "SENSITIVE_RESULT" in str(obj):
                raise ValueError("受保护资料")
            return protect(obj, **kwargs)

        with (patch.object(self.core, "_advisory_json", return_value=(reply, "stub")) as model,
              patch.object(self.core.router, "protect", side_effect=guard)):
            self.assertEqual(self.batch_specs(card), baseline)
            model.assert_called_once()

    def test_batch_analyze_invalid_ai_mapping_discards_all_refinements(self):
        cards = self.change("batchCaptureDrafts", cards=[
            dict(kind="target", body="VIN 5 V"), dict(kind="rule", body="反馈走线远离开关节点")])["created"]
        baseline = self.batch_specs(*cards)
        suggestion = dict(id=cards[0]["id"], suggestedKind="rule", suggestedTags=["FB"],
                          summary="补充工况", needsDetail=True, question="输入范围是多少？")
        with patch.object(self.core, "_advisory_profile", return_value=dict(provider="codex", model="stub")):
            for extra in ([], [suggestion], [dict(suggestion, id="K-" + uuid4().hex)]):
                reply = dict(items=[suggestion, *extra])
                with self.subTest(extra=extra), patch.object(
                        self.core, "_advisory_json", return_value=(reply, "stub")) as model:
                    self.assertEqual(self.batch_specs(*cards), baseline)
                    model.assert_called_once()

    def test_batch_analyze_rejects_invalid_selection_before_model_call(self):
        draft = self.change("capture", kind="target", body="VIN 5 V")["id"]
        active = self.change("capture", kind="target", body="VREF 1.20 V", state="active")["id"]
        memory = self.change("capture", kind="lesson", body="布线经验")["id"]
        retired = self.change("capture", kind="target", body="IQ 10 µA")["id"]
        self.change("retire", id=retired, rev=1, reason="撤回")
        request = dict(action="batchAnalyzeKnowledge", projectId=self.pid, pmicModule="specs", cardIds=[draft])
        invalid_ids = ([], [draft, draft], [draft, {}], [draft, active], [draft, retired], [draft, memory],
                       ["K-" + uuid4().hex], ["K-" + uuid4().hex for _ in range(25)])
        with patch.object(self.core, "_advisory_profile") as profile:
            for changes in [dict(cardIds=ids) for ids in invalid_ids] + [
                    dict(pmicModule="other"), dict(library="personal"), dict(library="other"), dict(extra=True)]:
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    self.core.operate(dict(request, **changes))
            profile.assert_not_called()

    def test_personal_capture_revision_and_conversion_reject_both_spec_kinds(self):
        note = self.change("capture", library="personal", kind="note", body="设计笔记")
        for kind in self.SPEC:
            with self.subTest(kind=kind):
                source = self.change("capture", kind=kind, body="项目条目")
                with self.assertRaisesRegex(ValueError, self.ERROR):
                    self.change("capture", library="personal", kind=kind, body="项目条目")
                for fields in ({}, dict(library="personal"), dict(library="project")):
                    with self.assertRaisesRegex(ValueError, self.ERROR):
                        self.change("revise", id=note["id"], rev=1, reason="调整分类", kind=kind, **fields)
                with self.assertRaisesRegex(ValueError, self.ERROR):
                    self.change("convertKnowledgeCard", cardId=source["id"], targetLibrary="personal", sourceRev=1)
        personal = [c for c in self.heads().values() if c["library"] == "personal"]
        self.assertEqual([(c["id"], c["kind"], c["rev"]) for c in personal], [(note["id"], "note", 1)])

    def test_legacy_personal_spec_requires_reclassification_on_pmic_revision(self):
        for kind in self.SPEC:
            with self.subTest(kind=kind):
                self.core.pmic_only = False
                old = self.change("capture", library="personal", kind=kind, body="原始记录")
                self.core.pmic_only = True
                edits = dict(id=old["id"], rev=1, reason="补充说明", body="更新记录")
                with self.assertRaisesRegex(ValueError, self.ERROR):
                    self.change("revise", **edits)
                self.change("revise", kind="lesson", **edits)
                self.assertEqual(self.heads()[old["id"]]["kind"], "lesson")

    def test_implicit_personal_tag_cleanup_is_replayable_after_another_edit(self):
        self.core.pmic_only = False
        old = self.change("capture", library="personal", kind="rule", body="布线",
                          tags=["规格基线", "FB", "文档导入"])
        self.core.pmic_only = True
        request = dict(action="revise", projectId=self.pid, requestId=uuid4().hex, id=old["id"], rev=1,
                       reason="补充工况", body="FB 布线")
        revised = self.core.operate(request)
        self.assertNotIn("tags", request)
        self.assertEqual(self.heads()[old["id"]]["tags"], ["FB"])
        self.change("revise", id=old["id"], rev=2, reason="更新标签", tags=["PCB"])
        self.assertEqual(self.core.operate(request), revised)
        with self.assertRaises(Conflict):
            self.core.operate(dict(request, body="更改请求"))
        self.assertEqual(self.heads()[old["id"]]["tags"], ["PCB"])

    def test_reusable_tags_on_personal_edits_and_both_conversion_directions(self):
        tags = [" 规格基线 ", "PWM", "文档导入"]
        request = dict(action="capture", projectId=self.pid, requestId=uuid4().hex, library="personal",
                       body="手册复核", kind="rule", tags=tags)
        personal = self.core.operate(request)
        self.assertEqual(self.heads()[personal["id"]]["tags"], ["PWM"])
        edit = dict(action="revise", projectId=self.pid, requestId=uuid4().hex, id=personal["id"], rev=1,
                    reason="调整标签", tags=tags + ["FB"])
        revised = self.core.operate(edit)
        self.assertEqual(self.heads()[personal["id"]]["tags"], ["PWM", "FB"])
        for fields, receipt in ((request, personal), (edit, revised)):
            self.assertEqual(self.core.operate(fields), receipt)
            with self.assertRaises(Conflict):
                self.core.operate(dict(fields, tags=["SW"]))
        self.assertEqual(request["tags"], [" 规格基线 ", "PWM", "文档导入"])
        with self.assertRaisesRegex(ValueError, "标签"):
            self.change("capture", library="personal", body="无效标签", tags=["规格基线"] * 25)
        source = self.change("capture", kind="rule", body="项目规则", tags=tags)
        self.core.pmic_only = False
        legacy = self.change("capture", library="personal", kind="note", body="旧版记录", tags=tags)
        self.core.pmic_only = True
        for card, library in ((source, "personal"), (legacy, "project")):
            copied = self.change("convertKnowledgeCard", cardId=card["id"], targetLibrary=library)
            heads = self.heads()
            self.assertEqual(heads[card["id"]]["tags"], ["规格基线", "PWM", "文档导入"])
            draft = heads[copied["id"]]
            self.assertEqual((draft["library"], draft["state"], draft["rev"], draft["tags"]),
                             (library, "draft", 1, ["PWM"]))

    def test_archive_promotion_and_restore_clean_draft_tags_but_keep_the_snapshot(self):
        tags = ["文档导入", "FB", "规格基线"]
        original = self.change("capture", kind="rule", body="FB 走线", state="active", tags=tags)
        receipt = self.change("archiveAndDeleteProject", confirmName="合成项目", promotePersonalIds=[original["id"]])
        self.pid = self.project("新项目")
        archive = self.core.get_archive(receipt["archiveId"])
        self.assertEqual(archive["cards"][0]["tags"], tags)
        self.assertEqual(receipt["promotedCount"], 1)
        for library in ("personal", "project"):
            self.change("restoreArchivedCard", library=library, archiveId=receipt["archiveId"], cardId=original["id"])
        drafts = self.heads().values()
        self.assertCountEqual([c["library"] for c in drafts], ["personal", "personal", "project"])
        for card in drafts:
            self.assertEqual((card["tags"], card["rev"], card["state"]), (["FB"], 1, "draft"))

    def test_replay_precedes_current_kind_check_and_legacy_cards_can_retire(self):
        source = self.change("capture", kind="rule", body="项目规则")
        convert = dict(action="convertKnowledgeCard", projectId=self.pid, requestId=uuid4().hex,
                       cardId=source["id"], sourceRev=1, targetLibrary="personal")
        copied = self.core.operate(convert)
        self.change("revise", id=source["id"], rev=1, reason="修正分类", kind="target")
        self.assertEqual(self.core.operate(convert), copied)
        with self.assertRaisesRegex(ValueError, self.ERROR):
            self.core.operate(dict(convert, requestId=uuid4().hex, sourceRev=2))
        with self.assertRaises(Conflict):
            self.core.operate(dict(convert, sourceRev=2))

        self.core.pmic_only = False
        create = dict(action="capture", projectId=self.pid, requestId=uuid4().hex, library="personal",
                      kind="question", body="旧项目问题", tags=["规格基线"])
        old = self.core.operate(create)
        archive = self.change("archiveAndDeleteProject", confirmName="合成项目")
        self.pid = self.project("另一个项目")
        restore = dict(action="restoreArchivedCard", requestId=uuid4().hex, projectId=self.pid, library="personal",
                       archiveId=archive["archiveId"], cardId=source["id"])
        restored = self.core.operate(restore)
        self.core.pmic_only = True
        for request, receipt in ((create, old), (restore, restored)):
            self.assertEqual(self.core.operate(request), receipt)
            with self.assertRaisesRegex(ValueError, self.ERROR):
                self.core.operate(dict(request, requestId=uuid4().hex, projectId=self.pid))
            fields = dict(id=receipt["id"], rev=1, reason="核对旧卡")
            with self.assertRaisesRegex(ValueError, self.ERROR):
                self.change("activate", **fields)
            self.change("retire", **fields)
            self.assertEqual(self.heads()[receipt["id"]]["state"], "retired")
            self.assertEqual(self.core.operate(request), receipt)

    def test_advice_respects_personal_classification_and_disallows_cross_module_merges(self):
        with patch.object(self.core, "_advisory_profile") as model:
            for body, kind in (("VREF 稳态 1.20 V", "rule"), ("VREF 应该是多少？", "note")):
                local = self.analyze(body=body, library="personal", tags=["规格基线", "文档导入"])
                self.assertEqual((local["suggestedLibrary"], local["suggestedKind"]), ("personal", kind))
                self.assertTrue({"规格基线", "文档导入"}.isdisjoint(local["suggestedTags"]))
            model.assert_not_called()
        question = self.analyze(body="个人备忘 VREF 应该是多少？")
        self.assertEqual((question["suggestedKind"], question["suggestedLibrary"]), ("question", "project"))
        fields = dict(body="VREF 稳态 1.20 V", kind="target")
        self.change("capture", kind="evidence", state="active", body=fields["body"])
        baseline = core_intake.analyze_knowledge(fields, list(self.heads().values()))
        self.assertEqual(baseline["verdict"], "merge")
        local = self.analyze(**fields)
        with (patch.object(self.core, "_advisory_profile", return_value={"provider": "codex"}),
              patch.object(self.core, "_advisory_json", return_value=(dict(baseline, suggestedLibrary="personal"), "stub"))):
            ai = self.analyze(**fields)
        self.assertEqual((local["source"], ai["source"]), ("template", "ai"))
        for advice in (local, ai):
            self.assertEqual((advice["suggestedKind"], advice["suggestedLibrary"]), ("target", "project"))
            self.assertIsNone(advice["combined"])
            self.assertEqual(advice["verdict"], "needs_detail")
            self.assertTrue(advice["questions"])
        self.change("capture", kind="target", state="active", body="VIN=5 V")
        self.assertIsNone(self.analyze(kind="lesson", body="VIN=5 V")["combined"])
        self.assertIsNotNone(self.analyze(kind="target", body="VIN=5 V")["combined"])

    def test_module_filters_local_conflicts_and_model_evidence(self):
        def save(kind, tags, library="project"):
            return self.change("capture", library=library, state="active", kind=kind, body="VREF 1.20 V", tags=tags)["id"]

        specs = {save("rule", ["文档导入"]), save("note", ["规格基线"]), save("target", [])}
        memory = {save("rule", []), save("lesson", [])}
        personal = save("note", [], "personal")
        candidate = dict(body="VREF 1.25 V", kind="rule", tags=["规格基线", "文档导入", "FB"])
        all_cards = self.heads()
        unfiltered = self.analyze(**candidate)
        self.assertEqual({c["id"] for c in unfiltered["conflicts"]}, specs | memory)
        for module, allowed in (("specs", specs), ("memory", memory)):
            nested = dict(candidate, pmicModule=module)
            with self.subTest(module=module), patch.object(
                    core_intake, "analyze_knowledge", wraps=core_intake.analyze_knowledge) as audit:
                local = self.analyze(candidate=nested)
                self.assertEqual(nested["pmicModule"], module)
                self.assertEqual({c["id"] for c in audit.call_args.args[1]}, allowed | {personal})
                self.assertEqual({c["id"] for c in local["conflicts"]}, allowed)
                self.assertEqual(local["suggestedKind"], "target" if module == "specs" else "rule")
            reply = core_intake.analyze_knowledge(candidate, [all_cards[k] for k in allowed])
            reply.update(suggestedLibrary="personal", suggestedKind="evidence" if module == "specs" else "question")
            with (patch.object(self.core, "_advisory_profile", return_value={"provider": "codex"}),
                  patch.object(self.core, "_advisory_json", return_value=(reply, "stub")) as model):
                ai = self.analyze(pmicModule=module, candidate=candidate)
            prompt = model.call_args.args[1]
            evidence = json.loads(prompt.split("知识审核输入 JSON\n", 1)[1])
            self.assertEqual({c["id"] for c in evidence["cards"]}, allowed)
            self.assertEqual(evidence["candidate"], candidate)
            self.assertEqual(ai["source"], "ai")
            self.assertEqual(ai["suggestedKind"], "rule" if module == "specs" else "note")
            for result in (local, ai):
                self.assertTrue({"规格基线", "文档导入"}.isdisjoint(result["suggestedTags"]))
                self.assertIn("FB", result["suggestedTags"])
                if module == "specs":
                    self.assertEqual(result["suggestedLibrary"], "project")
                    self.assertEqual(result["libraryReason"], "项目规格基线与硬边界仅适用于当前芯片项目。")

    def test_module_validation_and_spec_note_suggestion(self):
        for fields in (dict(pmicModule="other", body="复核"),
                       dict(pmicModule="memory", candidate=dict(pmicModule="specs", body="复核"))):
            with self.assertRaisesRegex(ValueError, "不支持此知识分区"):
                self.analyze(**fields)
        result = self.analyze(pmicModule="specs", kind="lesson", body="布线记录")
        self.assertEqual((result["suggestedKind"], result["suggestedLibrary"]), ("note", "project"))
        self.core.pmic_only = False
        with self.assertRaisesRegex(ValueError, "不支持此知识分区"):
            self.analyze(candidate=dict(pmicModule="memory", body="复核"))

    def test_local_and_shared_audits_reject_merges_across_tagged_rule_boundary(self):
        self.host()
        body = "反馈走线远离开关节点"
        target = self.change("capture", state="active", shared=True, kind="rule", body=body, tags=["文档导入"])
        candidate = dict(kind="note", body=body)
        unfiltered = self.analyze(**candidate)
        self.assertEqual(unfiltered["verdict"], "needs_detail")
        self.assertEqual(unfiltered["questions"][0], "项目规格与工程经验需分开记录，请核对分类和适用范围。")
        for tags, module, expected in (([], "memory", "clean"), (["规格基线"], "specs", "merge")):
            fields = dict(candidate, tags=tags)
            local = self.analyze(pmicModule=module, **fields)
            shared = self.core.collab._audit_card_candidate(self.pid, fields)
            for advice in (local, shared):
                self.assertEqual(advice["verdict"], expected)
                if expected == "merge":
                    self.assertEqual(advice["combined"]["targetId"], target["id"])
                else:
                    self.assertIsNone(advice["combined"])
                    self.assertEqual(advice["questions"], [])
        self.assertEqual(self.analyze(pmicModule="specs", **candidate)["verdict"], "merge")
        self.assertIsNone(self.analyze(pmicModule="memory", **candidate)["combined"])

    def test_shared_and_strict_conflict_checks_use_the_effective_pmic_partition(self):
        self.host()
        spec = self.change("capture", kind="rule", tags=["文档导入"], body="VREF 1.20 V",
                           state="active", shared=True)
        candidate = dict(kind="rule", title="参考电压", body="VREF 1.25 V")
        audit = self.core.collab._audit_card_candidate
        self.assertEqual(audit(self.pid, candidate)["verdict"], "clean")
        draft = self.change("capture", **candidate, checkProjectConflict=True)
        self.change("activate", id=draft["id"], rev=1, reason="核实", checkProjectConflict=True)
        self.change("revise", id=draft["id"], rev=2, reason="修订", body="VREF 1.27 V",
                    checkProjectConflict=True)
        for tags, prior in (([], draft), (["规格基线"], spec)):
            with self.subTest(tags=tags), self.assertRaisesRegex(ValueError, prior["code"]):
                self.change("capture", **candidate, tags=tags, checkProjectConflict=True)
        with self.assertRaisesRegex(ValueError, spec["code"]):
            self.change("capture", body="VREF 1.27 V", tags=[" 规格基线 "], checkProjectConflict=True)
        fields = dict(candidate, tags=["规格基线"])
        self.assertEqual([c["id"] for c in audit(self.pid, fields)["conflicts"]], [spec["id"]])
        self.core.pmic_only = False
        self.assertEqual(audit(self.pid, candidate)["verdict"], "conflict")
        with self.assertRaisesRegex(ValueError, spec["code"]):
            self.change("capture", kind="rule", body="VREF 1.27 V", checkProjectConflict=True)

    def test_revise_rejects_cross_module_kinds_and_injected_markers(self):
        self.host()
        spec = self.change("capture", state="active", shared=True, kind="target", body="规格")
        memory = self.change("capture", state="active", shared=True, kind="lesson", body="经验")
        for card, kind, tags in ((spec, "lesson", []), (memory, "target", []), (memory, "question", []),
                                 (memory, "rule", ["规格基线"]), (memory, "note", ["文档导入"])):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "跨模块修订"):
                self.change("proposeCard", op="revise", targetId=card["id"], baseRev=1,
                            card=dict(kind=kind, body="修订", tags=tags))
        self.assertEqual(self.core.collab.snapshot(self.pid)["cardProposals"], [])

    def test_approval_and_peer_push_cannot_disguise_cross_module_revision(self):
        self.host()
        target = self.change("capture", state="active", shared=True, kind="lesson", body="经验")
        # A pending proposal from a legacy client may predate the module checks.
        self.core.pmic_only = False
        proposal = self.change("proposeCard", op="revise", targetId=target["id"], baseRev=1,
                               card=dict(kind="target", body="规格"))
        self.core.pmic_only = True
        with self.assertRaisesRegex(ValueError, "跨模块修订"):
            self.change("decideCardProposal", id=proposal["id"], decision="approve", mergedCard=dict(kind="lesson"))
        publication = dict(kind="card.published", eventId="E-" + uuid4().hex,
                           payload=dict(self.heads()[target["id"]], rev=2, body="规格"))
        decision = dict(kind="card.decided", eventId="E-" + uuid4().hex, memberId="peer",
                        payload=dict(id=proposal["id"], decision="approve"))
        room = dict(host="host", roster={"peer": {"domains": ["architecture"]}})
        with patch("core_collab._room", return_value=room), self.assertRaisesRegex(ValueError, "跨模块修订"):
            self.core.collab._push(self.pid, "peer", dict(publication=publication, decision=decision))
        self.assertEqual(self.heads()[target["id"]]["rev"], 1)

    def test_pmic_proposals_preserve_baseline_and_reject_cross_module_merges(self):
        self.host()
        target = self.change("capture", state="active", shared=True, kind="rule", body="核对反馈走线", tags=["文档导入"])
        pin = dict(targetId=target["id"], baseRev=1)
        lesson = dict(kind="lesson", body="走线复盘")
        with self.assertRaisesRegex(ValueError, "跨模块合并"):
            self.change("proposeCard", op="merge", card=lesson, **pin)
        key = self.change("proposeCard", card=lesson)["id"]
        with self.assertRaisesRegex(ValueError, "跨模块合并"):
            self.change("supplementCardProposal", id=key, note="补充合并", op="merge", card=lesson, **pin)
        merge = dict(mergeTargetId=target["id"], mergeTargetRev=1)
        with self.assertRaisesRegex(ValueError, "跨模块合并"):
            self.change("decideCardProposal", id=key, decision="approve", mergedCard=dict(kind="target"), **merge)
        self.assertEqual(self.heads()[target["id"]]["rev"], 1)
        tags = [f"T{i}" for i in range(24)]
        revision = dict(kind="rule", body="反馈走线远离开关节点", tags=tags)
        key = self.change("proposeCard", op="revise", card=revision, **pin)["id"]

        def proposal_tags():
            proposals = self.core.collab.snapshot(self.pid)["cardProposals"]
            return next(p["card"]["tags"] for p in proposals if p["id"] == key)

        self.assertEqual(proposal_tags(), ["规格基线", *tags[:23]])
        self.change("supplementCardProposal", id=key, note="调整分类", card=dict(revision, kind="note", tags=["FB"]))
        self.assertEqual(proposal_tags(), ["规格基线", "FB"])
        self.change("decideCardProposal", id=key, decision="approve", mergedCard=dict(tags=["走线"]), **merge)
        head = self.heads()[target["id"]]
        self.assertEqual((head["rev"], head["kind"], head["tags"]), (2, "note", ["规格基线", "走线"]))
        knowledge = self.change("capture", state="active", shared=True, kind="lesson", body="归纳失效原因")
        with self.assertRaisesRegex(ValueError, "跨模块合并"):
            self.change("proposeCard", op="merge", card=dict(kind="question", body="工况待核"),
                        targetId=knowledge["id"], baseRev=1)
        self.core.pmic_only = False
        self.change("proposeCard", op="merge", card=lesson, targetId=target["id"], baseRev=2)

    def test_core_keeps_personal_spec_conversion_promotion_and_restore(self):
        self.core.pmic_only = False
        tags = ["规格基线", "文档导入"]
        target = self.change("capture", kind="target", body="VIN 5 V", state="active", tags=tags)
        copy = self.change("convertKnowledgeCard", cardId=target["id"], targetLibrary="personal")
        self.change("revise", id=copy["id"], rev=1, kind="question", reason="待核对")
        self.assertEqual(self.heads()[copy["id"]]["kind"], "question")
        preview = self.change("previewProjectArchive")
        self.assertTrue(preview["cards"][0]["canPromotePersonal"])
        receipt = self.change("archiveAndDeleteProject", confirmName="合成项目", promotePersonalIds=[target["id"]],
                              previewDigest=preview["previewDigest"])
        self.assertEqual(receipt["promotedCount"], 1)
        self.assertTrue(self.core.get_archive(receipt["archiveId"])["cards"][0]["canPromotePersonal"])
        self.assertTrue(self.core.list_archives()["archives"][0]["matchedCards"][0]["canPromotePersonal"])
        self.pid = self.project("接续项目")
        self.change("restoreArchivedCard", library="personal", archiveId=receipt["archiveId"], cardId=target["id"])
        self.assertCountEqual([c["kind"] for c in self.heads().values()], ["question", "target", "target"])
        self.assertTrue(all(c["tags"] == tags for c in self.heads().values()))

    def test_reusable_personal_cards_can_be_saved_revised_and_converted(self):
        for kind in self.REUSABLE:
            with self.subTest(kind=kind):
                personal = self.change("capture", library="personal", kind=kind, body="通用记录")
                self.change("revise", id=personal["id"], rev=1, reason="补充工况", body="补充记录", kind=kind)
                source = self.change("capture", kind=kind, body="项目经验", tags=["规格基线"])
                copied = self.change("convertKnowledgeCard", targetLibrary="personal", cardId=source["id"])
                heads = self.heads()
                for receipt, rev in ((personal, 2), (copied, 1)):
                    card = heads[receipt["id"]]
                    self.assertEqual((card["library"], card["kind"], card["rev"], card["state"]),
                                     ("personal", kind, rev, "draft"))
                    self.assertTrue(card["code"].startswith("M"))

    def test_archive_preview_commit_and_restore_enforce_the_same_boundary(self):
        ids = {kind: self.change("capture", kind=kind, body=kind, state="active")["id"]
               for kind in self.SPEC + self.REUSABLE}
        preview = self.change("previewProjectArchive")
        self.assertTrue(preview["previewDigest"])
        self.assertEqual({c["id"]: c["canPromotePersonal"] for c in preview["cards"]},
                         {key: kind in self.REUSABLE for kind, key in ids.items()})
        allowed = [ids[k] for k in self.REUSABLE]
        close = dict(confirmName="合成项目", previewDigest=preview["previewDigest"])
        for kind in self.SPEC:
            with self.subTest(promote=kind), self.assertRaisesRegex(ValueError, self.ERROR):
                self.change("archiveAndDeleteProject", promotePersonalIds=allowed + [ids[kind]], **close)
        with self.assertRaisesRegex(ValueError, self.ERROR):
            self.change("archiveAndDeleteProject", promotePersonalIds=[ids["target"]], confirmName="合成项目")
        self.assertEqual(set(self.heads()), set(ids.values()))
        receipt = self.change("archiveAndDeleteProject", promotePersonalIds=allowed, **close)
        self.assertEqual((receipt["archivedCount"], receipt["promotedCount"]), (len(ids), len(allowed)))
        archive = self.core.get_archive(receipt["archiveId"])
        self.assertEqual({c["id"]: c["canPromotePersonal"] for c in archive["cards"]},
                         {c["id"]: c["canPromotePersonal"] for c in preview["cards"]})
        matches = self.core.list_archives()["archives"][0]["matchedCards"]
        self.assertEqual({c["kind"]: c["canPromotePersonal"] for c in matches},
                         {kind: kind in self.REUSABLE for kind in ids})
        for kind in self.SPEC:
            filtered = self.core.list_archives(query=kind)["archives"][0]["matchedCards"]
            self.assertEqual([(c["kind"], c["canPromotePersonal"]) for c in filtered], [(kind, False)])
        self.pid = self.project("接续项目")
        self.assertCountEqual([c["kind"] for c in self.heads().values()], self.REUSABLE)
        for kind, key in ids.items():
            with self.subTest(restore=kind):
                source = dict(archiveId=receipt["archiveId"], cardId=key)
                library = "personal"
                if kind in self.SPEC:
                    with self.assertRaisesRegex(ValueError, self.ERROR):
                        self.change("restoreArchivedCard", library="personal", **source)
                    library = "project"
                restored = self.change("restoreArchivedCard", library=library, **source)
                card = self.heads()[restored["id"]]
                self.assertEqual((card["library"], card["kind"], card["state"]), (library, kind, "draft"))
        personal = [c for c in self.heads().values() if c["library"] == "personal"]
        self.assertCountEqual([c["kind"] for c in personal], self.REUSABLE * 2)
        self.assertTrue(all(c["state"] == "draft" for c in personal))


class TransportConfig(unittest.TestCase):
    def test_http_only_override_preserves_custom_provider_auth_and_headers(self):
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / "config.toml"
            base = 'model_provider="test"\n[model_providers.test]\nsupports_websockets=false\n'
            for extra, override in (("", True), ('env_key="OPENAI_API_KEY"', True), ('env_key="CUSTOM_KEY"', False),
                                    ('http_headers={X-Test="value"}', False),
                                    ('env_http_headers={X-Test="TEST_HEADER"}', False)):
                with self.subTest(extra=extra):
                    config.write_text(base + extra, encoding="utf-8")
                    args = runner._http_only_transport_args({"CODEX_HOME": home})
                    self.assertEqual(bool(args), override)


class SpecEvidenceCoverage(unittest.TestCase):
    def test_budget_distinguishes_omitted_evidence_from_filtered_boilerplate(self):
        for sources, omitted in (
            (["PWM", "All rights reserved"], False),
            (["PWM", "All rights reserved", "IQ"], True),
            (["PWM\nVIN 5 V"], True),
            (["VIN=5 V", "IQ"], True),
        ):
            blocks = [dict(loc=f"[段落 {n}]", text=text) for n, text in enumerate(sources, 1)]
            for pages in (None, sources):
                with self.subTest(sources=sources, pages=bool(pages)):
                    ctx = capture.build_ai_spec_context(dict(blocks=blocks), pages=pages, budget=3)
                    self.assertIs(ctx["omitted"], omitted)
                    if sources[0].startswith("PWM"):
                        self.assertEqual([s["text"] for s in ctx["sections"]], ["PWM"])
                    elif pages:
                        self.assertEqual([s["loc"] for s in ctx["sections"]], ["p.2"])
                    else:
                        self.assertEqual(ctx["sections"], [])

    def test_vertical_table_preserves_compound_units_and_values(self):
        for unit, expected in (
            ("°C/W", "°c/w"), ("℃/W", "°c/w"), ("K/W", "k/w"),
            ("ppm/° C", "ppm/°c"), ("ppm/℃", "ppm/°c"), ("ppm/K", "ppm/k"),
            ("V/µs", "v/μs"), ("A/us", "a/us"), ("mV/ms", "mv/ms"),
            ("A/ns", "a/ns"), ("V/s", "v/s"),
        ):
            with self.subTest(unit=unit):
                page = f"Electrical Characteristics\nTyp\n45\n{unit}"
                self.assertEqual(capture._clean_spec_page(page), page)
                self.assertEqual(capture._metric_values("45 " + unit), [(45, expected, "=")])

    def test_word_visible_revisions_and_wrapped_rows_and_cells_keep_order(self):
        def paragraph(text):
            return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"

        def wrap(tag, content):
            if tag == "sdt":
                content = f"<w:sdtPr>{paragraph('ignored')}</w:sdtPr><w:sdtContent>{content}</w:sdtContent>"
            return f"<w:{tag}>{content}</w:{tag}>"

        rows = []
        for tag in ("sdt", "ins", "moveTo", "customXml", "smartTag"):
            cells = (wrap("tc", paragraph("IQ")) + wrap("del", wrap("tc", paragraph("old")))
                     + wrap(tag, wrap("tc", paragraph(tag))))
            rows.append(wrap(tag, wrap("tr", cells)))
        body = (wrap("ins", paragraph("start")) + wrap("moveFrom", paragraph("old"))
                + wrap("moveTo", wrap("tbl", "".join(rows))) + paragraph("end"))
        doc = capture.parse_spec_document("wrapped.docx", _docx(body))
        self.assertEqual([(b["loc"], b["text"]) for b in doc["blocks"]], [
            ("[段落 1]", "start"), ("[表1·行1]", "IQ | sdt"), ("[表1·行2]", "IQ | ins"),
            ("[表1·行3]", "IQ | moveTo"), ("[表1·行4]", "IQ | customXml"),
            ("[表1·行5]", "IQ | smartTag"), ("[段落 2]", "end"),
        ])
        self.assertIn("Word 修订痕迹", str(doc["warnings"]))


if __name__ == "__main__":
    unittest.main()
