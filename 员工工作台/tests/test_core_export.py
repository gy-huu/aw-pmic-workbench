"""Only synthetic inputs. Read ZIP members in memory; never extract to disk."""

import copy
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_export as export
from core_store import CoreStore


def ref(card):
    return dict(id=card["id"], rev=card["rev"])


def run(*refs, **extra):
    return (
        dict(
            id="R-" + "c" * 32,
            flow="distill",
            state="done",
            stale=False,
            created="2031-05-16T12:21:11+08:00",
            updated="2031-05-16T12:23:17+08:00",
            task="原始输入不出包",
            accept="原始验收不出包",
            steps=[
                dict(
                    id="W-010",
                    worker="knowledge",
                    phase="manual",
                    state="done",
                    rev=4,
                    resultVersion=3,
                    coreRefs=list(refs),
                )
            ],
        )
        | extra
    )


def unpack(blob):
    with ZipFile(BytesIO(blob)) as z:
        assert z.testzip() is None
        assert len(z.infolist()) == 5
        return {n: z.read(n) for n in z.namelist()}


class Continuation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="export-fixtures-")
        self.addCleanup(tmp.cleanup)
        self.store = CoreStore(Path(tmp.name))
        self.pid = self.project("独立测试项目")

    def project(self, name):
        return self.store.change(
            dict(action="project", requestId=uuid4().hex, name=name, goal="验证版本与反证")
        )["id"]

    def card(self, kind="note", body="合成记录", **options):
        d = dict(
            action="capture",
            requestId=uuid4().hex,
            projectId=self.pid,
            kind=kind,
            state="active",
            body=body,
        )
        return self.store.change(d | options)

    def edit(self, card, op="revise", **options):
        return self.store.change(
            dict(action=op, requestId=uuid4().hex, projectId=self.pid, reason="条件变化", **ref(card))
            | options
        )

    def snapshot(self, *runs):
        v = self.store.view(self.pid)
        return v, list(runs), {c["id"]: self.store.history(self.pid, c["id"]) for c in v["cards"]}

    def bundle(self, *runs):
        files = unpack(export.build_export(*self.snapshot(*runs))[0])
        return files, json.loads(files["index.json"]), json.loads(files["knowledge.json"])

    def test_store_snapshot_zip_checksums_exact_versions_and_pure_calls(self):
        self.store.change(
            dict(
                requestId=uuid4().hex,
                action="goal",
                projectId=self.pid,
                rev=1,
                goal="新目标",
                reason="范围调整",
            )
        )
        original = "  第一行 \r\n第二行 °C 与 µH　\n"
        a = self.card("rule", original, scope="边界 A", source="资料第 7 页", tags=["核实"], pinned=True)
        revised = self.edit(a, body="修订正文", reason="更换依据")
        self.card("decision", "采用候选结构", refs=[ref(revised)])
        self.card("lesson", "先测基线")
        self.card("counterexample", "反例材料")
        self.card("question", "还缺哪些证据？")
        self.card("evidence", "证据位置")
        self.card("note", "人工待核记录", state="draft")
        args = self.snapshot(run(ref(revised)))
        saved = copy.deepcopy(args)
        with (
            patch("builtins.open", side_effect=AssertionError("文件访问")),
            patch("sqlite3.connect", side_effect=AssertionError("读库")),
        ):
            payload, name = export.build_export(*args)
            self.assertEqual((payload, name), export.build_export(*args))
        self.assertEqual(args, saved)
        self.assertTrue(name.isascii())
        self.assertRegex(name, r"^knowledge-P-[a-f0-9]{32}-v[0-9]+\.zip$")
        self.assertNotIn(args[0]["project"]["name"], name)
        files = unpack(payload)
        self.assertEqual(
            set(files), {"从这里继续.md", "版本与复验.md", "knowledge.json", "index.json", "SHA256SUMS.txt"}
        )
        manifest = files.pop("SHA256SUMS.txt").decode("utf8")
        self.assertEqual(
            manifest, "".join(f"{hashlib.sha256(files[k]).hexdigest()}  {k}\n" for k in sorted(files))
        )
        idx, data = json.loads(files["index.json"]), json.loads(files["knowledge.json"])
        self.assertEqual(idx["schema"], "aw.core.export.v1")
        self.assertEqual(data["projectHistory"], args[0]["projectHistory"])
        self.assertEqual(data["project"]["goal"], "新目标")
        self.assertEqual(data["history"][a["id"]][0]["body"].encode(), original.encode())
        self.assertEqual(data["history"][a["id"]][1]["reason"], "更换依据")
        self.assertEqual(data["history"][a["id"]][1]["changedFields"], ["body"])
        self.assertEqual(idx["counts"]["revisions"], 8)
        for group in ("rule", "decision", "lesson", "counterexample", "draft", "question", "evidence"):
            self.assertEqual(len(idx["sections"][group]), 1)
        self.assertNotIn("人工待核记录", str([c for c in idx["cards"] if c["usable"]]))
        guide = files["从这里继续.md"].decode()
        for s in ("本地敏感", "待核", "原件", "现行规则", "反例", "架构决定", "可用经验"):
            self.assertIn(s, guide)
        self.assertIn("W-010", files["版本与复验.md"].decode())

    def test_target_section_retains_provenance_and_excludes_unusable_revisions(self):
        source = self.card("evidence", "试验记录")
        target = self.card("target", "VREF 偏差小于 2mV", refs=[ref(source)])
        draft = self.card("target", "待核输入范围", state="draft")
        retired = self.card("target", "旧电源范围")
        self.edit(retired, "retire")
        files, index, archive = self.bundle(run(ref(target)))
        self.assertEqual(index["sections"]["target"], [target["id"]])
        self.assertEqual(index["sections"]["draft"], [draft["id"]])
        self.assertEqual(index["sections"]["retired"], [retired["id"]])
        self.assertIn("## 设计指标（1）", files["从这里继续.md"].decode())
        self.assertIn("VREF 偏差小于 2mV", files["从这里继续.md"].decode())
        self.assertEqual(archive["history"][target["id"]][0]["refs"], [ref(source)])
        self.assertEqual({c["id"] for c in index["cards"] if c["usable"]}, {target["id"], source["id"]})
        self.edit(source, body="验证条件更正")
        _, index, _ = self.bundle()
        self.assertFalse(index["sections"]["target"])
        self.assertEqual(index["sections"]["stale"], [target["id"]])
        self.assertEqual([c["id"] for c in index["cards"] if c["usable"]], [source["id"]])

    def test_no_other_projects_inputs_credentials_or_job_transcript(self):
        other = self.project("另一项目名称不出包")
        self.card(body="外部项目正文不出包", projectId=other)
        c = self.card("rule", "本项目原文")
        r = run(ref(c), proof="内部凭据不出包", history=[{"text": "历史消息不出包"}])
        r["steps"][0].update(
            goal="任务目标不出包",
            packet="方案不出包",
            result="原结果不出包",
            receipt={"token": "不出包"},
            coreSeal="不出包",
            privateKey="不出包",
        )
        args = self.snapshot(r)
        args[0]["secret"] = "不出包"
        args[0]["project"]["password"] = "不出包"
        args[2][c["id"]][0]["runtime"] = {"authorization": "不出包"}
        files = unpack(export.build_export(*args)[0])
        contents = b"".join(files.values()).decode()
        self.assertIn("本项目原文", contents)
        for value in (other, "不出包", "sourceKey", "coreSeal", "password", "authorization"):
            self.assertNotIn(value, contents)

    def test_cross_project_missing_or_inconsistent_revisions_fail_closed(self):
        other = self.project("外部")
        c = self.card()
        self.edit(c, body="修订")
        current = self.snapshot(run(ref(c)))
        for label, change in (
            ("foreign-head", lambda v, r, h: v["cards"][0].update(projectId=other)),
            ("foreign-old", lambda v, r, h: h[c["id"]][0].update(projectId=other)),
            ("foreign-run", lambda v, r, h: r[0].update(projectId=other)),
            ("foreign-run-name", lambda v, r, h: r[0].update(project="外部")),
            ("foreign-step-name", lambda v, r, h: r[0]["steps"][0].update(project="外部")),
            ("foreign-step", lambda v, r, h: r[0]["steps"][0].update(coreProject=other)),
            ("foreign-ref", lambda v, r, h: r[0]["steps"][0]["coreRefs"][0].update(projectId=other)),
            ("foreign-goal", lambda v, r, h: v["projectHistory"][0].update(projectId=other)),
            ("extra-card", lambda v, r, h: h.update({"K-" + "e" * 32: []})),
            ("truncated", lambda v, r, h: h[c["id"]].pop(0)),
            ("gap", lambda v, r, h: h[c["id"]][0].update(rev=2)),
            ("stale-read", lambda v, r, h: h[c["id"]][-1].update(body="未同步")),
            ("project-version", lambda v, r, h: v.update(version=100)),
            ("old-goal", lambda v, r, h: v["projectHistory"][0].update(goal="冲突")),
            ("missing-revision", lambda v, r, h: r[0]["steps"][0]["coreRefs"][0].update(rev=100)),
            ("bad-run", lambda v, r, h: r[0].update(id="../run")),
            ("reused-run", lambda v, r, h: r.append(r[0])),
            ("foreign-role", lambda v, r, h: r[0]["steps"][0].update(worker="private_account")),
            ("wrong-type", lambda v, r, h: r[0]["steps"][0].update(rev=True)),
        ):
            with self.subTest(label=label):
                args = copy.deepcopy(current)
                change(*args)
                with self.assertRaises(ValueError):
                    export.build_export(*args)

    def test_current_stale_retirement_and_transitive_pins(self):
        root = self.card("rule", "原规则")
        counter = self.card("counterexample", "反证", refs=[ref(root)])
        decision = self.card("decision", "旧决定", refs=[ref(counter)], pinned=True)
        held = self.card("question", "待核事项", state="draft")
        self.edit(root, "retire", reason="条件不适用")
        files, idx, archive = self.bundle(run(ref(decision), ref(held)))
        self.assertEqual(idx["sections"]["retired"], [root["id"]])
        self.assertEqual(set(idx["sections"]["stale"]), {counter["id"], decision["id"]})
        self.assertFalse(idx["sections"]["decision"])
        self.assertFalse(idx["sections"]["rule"])
        self.assertTrue(idx["runs"][0]["stale"])
        self.assertEqual(idx["runs"][0]["steps"][0]["reviewRefs"], ["K003@r1", "K004@r1"])
        self.assertEqual(archive["history"][counter["id"]][0]["refs"], [ref(root)])
        self.assertEqual(archive["history"][root["id"]][1]["state"], "retired")
        trace = files["版本与复验.md"].decode()
        self.assertIn("条件不适用", trace)
        self.assertIn("逐级复验", trace)
        self.assertIn("K003@r1 → K002@r1 → K001@r1", trace)

    def test_recomputed_staleness_and_unresolved_question_are_not_facts(self):
        a = self.card("rule", "依据")
        b = self.card("lesson", "经验", refs=[ref(a)])
        q = self.card("question", "未定项")
        self.card("decision", "基于问题的决定", refs=[ref(q)])
        self.edit(a, body="新依据")
        args = self.snapshot()
        for row in (next(c for c in args[0]["cards"] if c["id"] == b["id"]), args[2][b["id"]][0]):
            row.update(stale=False, staleReasons=[])
        idx = json.loads(unpack(export.build_export(*args)[0])["index.json"])
        self.assertFalse(idx["sections"]["lesson"] or idx["sections"]["decision"])
        self.assertEqual(idx["counts"]["stale"], 2)

    def test_cycles_and_missing_pins_rejected_without_exposing_data(self):
        a = self.card("rule", "PRIVATE_NEVER_ECHO")
        self.card("lesson", "结论", refs=[ref(a)])
        for key in (a["id"], self.store.view(self.pid)["cards"][0]["id"], "K-" + "f" * 32):
            args = self.snapshot()
            for item in (args[0]["cards"][-1], args[2][a["id"]][0]):
                item["refs"] = [dict(id=key, rev=1)]
            with self.assertRaises(ValueError) as caught:
                export.build_export(*args)
            self.assertNotIn("PRIVATE_NEVER_ECHO", str(caught.exception))

    def test_worker_source_locator_and_pending_draft_isolation(self):
        digest = "a" * 64
        draft = self.store.candidate(
            dict(
                requestId=uuid4().hex,
                projectId=self.pid,
                body="未确认任务大段原稿",
                sourceKey="job|W-010|3|" + digest + "|" + digest,
                kind="lesson",
            )
        )
        files, idx, data = self.bundle(run())
        all_text = b"".join(files.values()).decode()
        self.assertNotIn("未确认任务大段原稿", all_text)
        self.assertNotIn(digest, all_text)
        self.assertEqual(idx["cards"][0]["sourceLink"]["stepId"], "W-010")
        self.assertTrue(data["history"][draft["id"]][0]["bodyOmitted"])
        self.edit(draft, body="人工已确认片段", title="已核", state="active")
        files, idx, data = self.bundle(run())
        self.assertIn("人工已确认片段", files["knowledge.json"].decode())
        self.assertNotIn("未确认任务大段原稿", b"".join(files.values()).decode())
        self.assertEqual(idx["sections"]["lesson"], [draft["id"]])

    def test_external_only_worker_baseline_round_trips_and_invalid_anchors_fail_closed(self):
        digest = "b" * 64
        original = self.store.candidate(
            dict(
                requestId=uuid4().hex,
                projectId=self.pid,
                body="核验摘要",
                kind="lesson",
                sourceKey=f"job|W-010|3|{digest}|{digest}",
                source="交付记录第 1 页",
            )
        )
        data = dict(
            action="revise",
            requestId=uuid4().hex,
            projectId=self.pid,
            **ref(original),
            state="active",
            refs=[],
            source="实测记录 R2 第 4 页",
            reason="目标换版后重验",
        )
        saved = self.store.change(data, revalidate=True)
        self.assertEqual(self.store.change(data, revalidate=True), saved)
        files, index, archive = self.bundle(run(stale=True))
        self.assertEqual(self.bundle(run(stale=True))[0], files)
        self.assertEqual(index["sections"]["lesson"], [original["id"]])
        head = archive["history"][original["id"]][-1]
        self.assertEqual(
            (head["source"], head["refs"], head["reason"]), (data["source"], [], data["reason"])
        )
        self.assertTrue(head["usable"] and head["sourceLink"]["historical"])
        self.assertNotIn(digest, b"".join(files.values()).decode())
        for invalid in (
            dict(reason=""),
            dict(reason="　 "),
            dict(source=""),
            dict(source="\t　"),
            dict(refs=None),
        ):
            args = self.snapshot(run(stale=True))
            for row in (args[0]["cards"][0], args[2][original["id"]][-1]):
                row.update(invalid)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                export.build_export(*args)

    def test_sources_are_opaque_and_old_worker_draft_is_not_revived(self):
        a = self.store.candidate(
            dict(
                requestId=uuid4().hex,
                projectId=self.pid,
                body="未通过的原件",
                sourceKey="file:///local/non-public",
            )
        )
        self.edit(a, "retire")
        h = self.card(body="普通知识", source=r"C:\fixture\hidden.txt")
        files, _, data = self.bundle()
        for value in ("非授权", "hidden.txt", "file://", "non-public", "未通过的原件"):
            self.assertNotIn(value, b"".join(files.values()).decode())
        self.assertTrue(data["history"][h["id"]][0]["sourceOmitted"])

    def test_only_validated_sysread_receipts_allow_nested_os_directory_names(self):
        record = run()
        paths = ["models/lib/typical.lib", "src/data/x.txt", "hdl/system/logic.v"]
        entry = dict(op="read", root="R1", startLine=1, endLine=3, bytes=42, sha256="a" * 12, status="ok")
        step = record["steps"][0]
        step["sysReadAudit"] = [dict(entry, path=p) for p in paths]
        files, index, _ = self.bundle(record)
        audit = index["runs"][0]["steps"][0]["sysReadAudit"]
        self.assertEqual([item["path"] for item in audit], paths)
        for path in paths:
            self.assertIn("R1/" + path, files["版本与复验.md"].decode())
        for bad in (
            "/lib/typical.lib", r"\system\logic.v", "~/logic.v", "~user/data/x.txt", "C:models/x.txt",
            "D:/src/x.txt", r"\\host\share\x.txt", "//host/share/x.txt", "src/../data/x.txt",
            "src/%2e%2e/x.txt", "%252Fhome/user/x.txt", "%25252Ftmp/x.txt",
            "models/lib/token.txt", "src/data/secret.txt",
            "models/lib/api_key=private.lib", "src/data/ghp_abcdefghijk.txt", "src/data/%74oken.txt",
        ):
            step["sysReadAudit"] = [dict(entry, path=bad)]
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.bundle(record)
        for text in ("参见 /data/x.txt", "文件 /lib/typical.lib", "位置 /system/logic.v"):
            self.assertTrue(export._private(text))

    def test_no_path_filename_or_markdown_injection(self):
        p = self.project("项目*[路径](https://example.invalid)")
        self.pid = p
        raw = "# 标记\n![远端](https://example.invalid/p)\n<img src=x>\n> 引用\n" + chr(96) * 3
        a = self.card("rule", raw)
        files, _, data = self.bundle()
        self.assertEqual(data["history"][a["id"]][0]["body"], raw)
        for name, blob in files.items():
            self.assertNotRegex(name, r"[:/\\]")
            if name.endswith(".md"):
                self.assertNotIn("<img", blob.decode())
                self.assertNotIn("https://", blob.decode())
                self.assertNotIn("![远端]", blob.decode())

    def test_secret_or_path_in_body_blocks_zip_and_error_is_generic(self):
        card = self.card(body="普通内容")
        for secret in (
            r"C:\fixture\demo.txt",
            "file:///unit",
            "/home/unit/secret.txt",
            "~/unit/secret",
            r"\\machine\folder\secret",
            "Bearer testvalue",
            "api_key=not-for-export",
            "ＡＰＩ＿\u200dＫＥＹ：value",
            "密\u200e码：value",
            "pass%25E2%2580%258Bword%EF%BC%9Avalue",
            "AW\ufeff12@192.0.2.1：9000/R-" + "a" * 32 + "/" + "b" * 32,
            "s\u200fk-123456789012",
            "令牌：机密",
            "password%3Ddummy",
            "sk-" + "x" * 25,
            "-----BEGIN PRIVATE KEY-----",
            "模型回执 会话尾号 test0123",
            "apiKey: fake",
        ):
            with self.subTest(secret=secret):
                args = self.snapshot()
                for c in (args[2][card["id"]][0], args[0]["cards"][0]):
                    c["body"] = secret
                with self.assertRaises(ValueError) as caught:
                    export.build_export(*args)
                self.assertNotIn(secret, str(caught.exception))

    def test_token_and_root_boundaries_preserve_chip_terms_and_check_last_decoding(self):
        text = "mask-alignment 对齐 /top/data/CLK、/top/home/REF 与 /analog/etc/BIAS"
        card = self.card(body=text)
        _, _, archive = self.bundle()
        self.assertEqual(archive["history"][card["id"]][0]["body"], text)
        for value in (
            "sk-proj-abcdefgh", "令牌 ghp_abcdefgh", "(github_pat_abcdefgh)", "值=xoxb-abcdefgh",
            "/data/CLK", "目录：/home/dev", "【/etc/config】", "位置=/data/cache",
            "token%25253Ddummy", "%25252Fhome/user", "路径 %25252Fdata/archive",
        ):
            with self.subTest(value=value):
                self.assertTrue(export._private(value))

    def test_dual_function_pins_and_transistor_terminals_do_not_exempt_paths(self):
        text = (
            "SK-01 vdd-sk-1 sk-01234567890 /BOOT/RST、/RUN/SS，/SYS/EN 和 /DATA/SDA。"
            "测量 (/I_BUCK/M_HS.g) /top/X1/M1.d /I2/M2.s /I2/M2.b /X<0>/M[3].g"
        )
        card = self.card(body=text)
        _, _, archive = self.bundle()
        self.assertEqual(archive["history"][card["id"]][0]["body"], text)
        for path in (
            "/boot/RST", "/RUN/cache", "/SYS/EN/layout", "/DATA/SDA.scs", "/data/CLK",
            "/BOOT/RST、/etc/passwd", "/h\u2060ome/test", "/vars/project/example.gds",
            "/project/device.g/other.scs", "(/I_BUCK/M_HS.log)", "/project/example.scs",
            *(f"/{root}/M_HS.g" for root in ("home", "Users", "etc", "var", "tmp", "usr", "opt", "data")),
        ):
            with self.subTest(path=path):
                self.assertTrue(export._private(path))

    def test_engineering_hierarchies_ratios_and_field_locations(self):
        text = "检查 /M1/M2 耦合，路径 /top/bgr_core 和 /TOP/X1/M0，模式 A:/B 比例 W:/L。"
        card = self.card(body=text)
        new = self.edit(card, body=text + " 已核实。")
        _, _, data = self.bundle()
        self.assertEqual(data["history"][new["id"]][0]["body"], text)
        for key, field in (
            ("body", "正文"),
            ("title", "标题"),
            ("scope", "适用范围"),
            ("tags", "标签"),
            ("reason", "修订原因"),
        ):
            secret = "token=PRIVATE_DO_NOT_REPEAT"
            args = self.snapshot()
            for row in (args[0]["cards"][0], args[2][new["id"]][-1]):
                row[key] = [secret] if key == "tags" else secret
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "K001@r2 的" + field) as caught,
            ):
                export.build_export(*args)
            self.assertNotIn(secret, str(caught.exception))
        for key, label in (("name", "项目名称"), ("goal", "项目目标")):
            args = self.snapshot()
            args[0]["project"][key] = secret
            with self.assertRaisesRegex(ValueError, label) as caught:
                export.build_export(*args)
            self.assertNotIn(secret, str(caught.exception))

    def test_private_paths_and_old_revision_preserve_fail_closed_location(self):
        card = self.card(body="旧版")
        self.edit(card, body="新版")
        for path in (
            "A:/B/f",
            "W:/L.txt",
            "Z:/workspace",
            "c:/Program Files",
            "D:/数据/工程",
            "file:/D:/file",
            "//server/share",
            "~/local",
            "../local",
            "./sample",
            "/etc/config",
            "/usr/local",
            "/opt/private",
            "/scratch/report.json",
            "C%3A%252FUsers%252Ftest",
            "ｃ：／Ｕｓｅｒｓ／ｉｄ",
            "session_id=private",
            "X-AW-Session: isolated",
            "awdesk_18745=isolated",
            "/entry#D.isolated",
            "job|W-002|1|" + "d" * 64 + "|" + "a" * 64,
            "token%EF%BC%9Ddummy",
        ):
            args = self.snapshot()
            args[2][card["id"]][0]["body"] = "工程 " + path
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(ValueError, "K001@r1 的正文") as caught,
            ):
                export.build_export(*args)
            self.assertNotIn(path, str(caught.exception))

    def test_size_limits_on_encoded_bytes_and_container_counts(self):
        self.card(body="严" * 3000)
        args = self.snapshot()
        with patch.object(export, "_LIMIT", 8000), self.assertRaisesRegex(ValueError, "16 MiB"):
            export.build_export(*args)
        with patch.object(export, "_LIMIT", 10000), self.assertRaisesRegex(ValueError, "16 MiB"):
            export.build_export(*args)
        with self.assertRaises(ValueError):
            export.build_export(args[0], [run()] * 2049, args[2])
        with self.assertRaises(ValueError):
            export.build_export(args[0], [run(steps=[{}] * 7)], args[2])

    def test_real_capture_and_core_service_receipt_index_without_execution(self):
        import threading
        from types import SimpleNamespace
        import core_jobs
        from core_service import CoreService

        source = self.card("rule", "仅核对同一参考面")
        rid = run()["id"]
        raw = "结论：取同一参考面。\n适用条件：同温。\n反例：参考面变化。\n复验：复测。\n"
        step = dict(
            id="W-010",
            rev=4,
            state="done",
            worker="knowledge",
            phase="manual",
            coreProject=self.pid,
            project="独立测试项目",
            coreFlow="distill",
            coreStep=1,
            coreRun=rid,
            coreRefs=[ref(source)],
            coreGoalRev=1,
            coreAcceptance="私有验收",
            mission="私有任务",
            created=run()["created"],
            updated=run()["updated"],
            live="私有日志",
            history=[dict(kind="result", version=1, text=raw, proof="私有回执")],
        )
        desk = SimpleNamespace(lock=threading.RLock(), rows={step["id"]: step}, warning="", enabled=False)
        desk.members = lambda t: [step]
        desk.core_runs = lambda pid: [core_jobs.metadata(step, step["history"][-1]["version"])]
        desk.detail = lambda tid: copy.deepcopy(step)
        service = CoreService(desk, root=self.store.root)
        service.on_delivery(step["id"])
        view = service.view(self.pid)
        candidate = next(c for c in view["cards"] if c["origin"] == "worker")
        data = unpack(service.export(self.pid, view["version"])[0])
        index = json.loads(data["index.json"])
        self.assertEqual(index["counts"]["omittedBodies"], 1)
        self.assertFalse(index["sections"]["lesson"])
        self.assertNotIn("取同一参考面。", b"".join(data.values()).decode())
        self.edit(candidate, "activate")
        version = self.store.view(self.pid)["version"]
        with self.assertRaises(ValueError):
            service.export(self.pid, version - 1)
        data = unpack(service.export(self.pid, version)[0])
        index = json.loads(data["index.json"])
        self.assertEqual(index["sections"]["lesson"], [candidate["id"]])
        self.assertEqual(index["runs"][0]["goalRev"], 1)
        series = json.loads(data["knowledge.json"])["history"][candidate["id"]]
        self.assertEqual(series[0]["body"], series[1]["body"])
        self.assertIn("取同一参考面。", series[0]["body"])
        self.assertEqual(series[0]["sourceLink"]["resultVersion"], 1)
        self.assertNotIn("私有", b"".join(data.values()).decode())
        step["history"].append(dict(kind="result", version=2, text="新版原稿不得进入", proof="私有"))
        step["rev"] += 1
        data = unpack(service.export(self.pid, version)[0])
        index = json.loads(data["index.json"])
        self.assertEqual(index["sections"]["stale"], [candidate["id"]])
        self.assertNotIn("新版原稿不得进入", b"".join(data.values()).decode())

    def test_stopped_followup_preserves_delivered_source_only_for_valid_resume(self):
        candidate = self.store.candidate(dict(
            requestId=uuid4().hex, projectId=self.pid, body="已交付结论", kind="lesson", sourceKey="W-010/v3"
        ))
        active = self.edit(candidate, "activate")
        for options, valid in (
            (dict(followup=True), True),  # core_jobs.metadata omits resume_state.
            (dict(followup=True, resume_state="done"), True),
            (dict(followup=True, resume_state="review"), True),
            (dict(followup=True, resume_state="waiting"), False),
            (dict(followup=False), False),
        ):
            record = run(state="stopped")
            record["steps"][0].update(state="stopped", **options)
            with self.subTest(options=options):
                _, index, _ = self.bundle(record)
                self.assertEqual(index["runs"][0]["steps"][0].get("followup", False), valid)
                self.assertEqual(index["cards"][0]["sourceLink"]["needsReview"], not valid)
                self.assertIn(active["id"], index["sections"]["lesson" if valid else "stale"])

    def test_run_version_and_transitive_source_change(self):
        a = self.store.candidate(
            dict(
                requestId=uuid4().hex,
                projectId=self.pid,
                body="可复查结论",
                kind="lesson",
                sourceKey="W-010/v2",
            )
        )
        b = self.edit(a, "activate")
        c = self.card("decision", "相同依据", refs=[ref(b)])
        _, index, _ = self.bundle(run())
        self.assertEqual(set(index["sections"]["stale"]), {b["id"], c["id"]})
        self.assertFalse(index["sections"]["decision"])
        self.store.change(
            dict(
                action="goal",
                requestId=uuid4().hex,
                projectId=self.pid,
                rev=1,
                goal="替代目标",
                reason="重核范围",
            )
        )
        _, index, _ = self.bundle(run(goalRev=1))
        self.assertTrue(index["runs"][0]["stale"])
        with self.assertRaises(ValueError):
            self.bundle(run(goalRev=3))

    def test_shared_card_keeps_domain_and_author_per_revision_across_handoff(self):
        key = "K-" + uuid4().hex
        member = "M-" + uuid4().hex
        changes = [("circuit", "原名"), ("layout", "新名")]
        with self.store._open(write=True) as db:
            for rev, (domain, name) in enumerate(changes, 4):
                data = dict(
                    id=key, code="K007", rev=rev, state="active", kind="note", title="共享证据",
                    scope="", body=f"核实 {rev}", reason="接手后修订", pinned=False, tags=[], refs=[],
                    source="", at=run()["created"], domain=domain,
                )
                self.store.receive_card(db, self.pid, data, dict(memberId=member, name=name))
        view, history = self.store.export_snapshot(self.pid, 3)
        files = unpack(export.build_export(view, [], history)[0])
        series = json.loads(files["knowledge.json"])["history"][key]
        self.assertEqual([(c["remoteDomain"], c["remoteAuthor"]) for c in series], changes)
        self.assertEqual([c["rev"] for c in series], [4, 5])
        self.assertEqual(json.loads(files["index.json"])["cards"][0]["remoteDomain"], "layout")
        for bad in (
            dict(origin_member="M-" + uuid4().hex), dict(remoteCode="K008"), dict(sharedFromRev=3),
            dict(peerReadOnly=1), dict(shared=False), dict(remoteDomain="bad"), dict(state="draft"),
            dict(remoteAuthor=""), dict(remoteAuthor="token=never_export"),
        ):
            with self.subTest(bad=bad), patch.dict(history[key][0], bad), self.assertRaises(ValueError):
                export.build_export(view, [], history)

    def test_task_card_propagation_reaches_fixed_point_and_stops_at_revalidation(self):
        def output(step):
            draft = self.store.candidate(dict(
                requestId=uuid4().hex, projectId=self.pid, body="工作结论", kind="lesson",
                sourceKey=f"{step}/v3",
            ))
            return self.edit(draft, "activate")

        draft = self.card(state="draft")
        first = output("W-010")
        derived = self.card("decision", refs=[ref(first)])
        second = output("W-011")
        child = self.card("rule", refs=[ref(second)])
        earlier = run(ref(draft), ref(child))
        later = run(id="R-" + "e" * 32)
        later["steps"][0].update(id="W-011", coreDynamicRefs=[ref(derived)])
        # Reverse order and an incoming edge to the first run exercise a mixed cycle.
        _, index, data = self.bundle(later, earlier)
        self.assertEqual(index["counts"]["staleRuns"], 2)
        self.assertEqual(set(index["sections"]["stale"]), {c["id"] for c in (first, derived, second, child)})
        for task in index["runs"]:
            self.assertTrue(task["steps"][0]["needsReview"])
            self.assertTrue(task["steps"][0]["reviewRefs"])
        for item in (first, second):
            self.assertTrue(data["history"][item["id"]][-1]["sourceLink"]["needsReview"])
        self.store.change(dict(
            action="revise", requestId=uuid4().hex, projectId=self.pid, **ref(second),
            refs=[], reason="独立复核", source="新证据",
        ), revalidate=True)
        _, index, data = self.bundle(later, earlier)
        restored = data["history"][second["id"]][-1]
        self.assertTrue(restored["usable"] and restored["sourceLink"]["historical"])
        self.assertTrue(restored["sourceLink"]["needsReview"])
        self.assertIn(child["id"], index["sections"]["stale"])

    def test_deep_chain_bounds_display_but_keeps_every_edge(self):
        self.card(body="边界")
        view, _, _ = self.snapshot()
        base = view["cards"][0]
        n = 1050
        history = {}
        for i in range(n):
            item = dict(
                base,
                code=f"K{i + 1:03d}",
                id="K-" + f"{i + 1:032x}",
                refs=[] if i == 0 else [dict(id="K-" + f"{i:032x}", rev=1)],
                state="retired" if i == 0 else "active",
            )
            history[item["id"]] = [item]
        view.update(cards=[series[0] for series in history.values()], version=n + 1)
        files = unpack(export.build_export(view, [], history)[0])
        index = json.loads(files["index.json"])
        self.assertEqual(index["counts"]["stale"], n - 1)
        self.assertLessEqual(len(index["cards"][-1]["reviewPath"]), 16)
        self.assertEqual(index["cards"][-1]["reviewPath"][-1], "K001@r1")
        exported = json.loads(files["knowledge.json"])["history"]
        self.assertEqual(sum(len(rows[0]["refs"]) for rows in exported.values()), n - 1)

    def test_multiple_stages_and_nonfinal_runs_are_metadata_only(self):
        rule = self.card("rule", body="合成规则")
        base = run(ref(rule), flow="design", state="review")
        fields = {
            "project": "独立测试项目",
            "coreProject": self.pid,
            "coreRun": base["id"],
            "coreFlow": "design",
            "coreRefs": [ref(rule)],
            "coreContext": "任务原稿禁止导出",
            "raw": "不导出原文",
            "history": ["不导出历史"],
            "title": "不导出题名",
            "proof": "不导出回执",
            "live": "不导出日志",
        }
        roles = [
            ("research", "work"),
            ("rd_interface", "work"),
            ("layout", "work"),
            ("tech_challenge", "check"),
            ("knowledge", "summary"),
        ]
        base["steps"] = [
            dict(
                fields,
                id=f"W-{n:03}",
                worker=w,
                phase=phase,
                rev=5,
                resultVersion=1,
                state="review" if phase == "summary" else "done",
            )
            for n, (w, phase) in enumerate(roles, 1)
        ]
        base["steps"][3]["mathPending"] = True
        files, index, _ = self.bundle(base)
        self.assertEqual(index["counts"]["steps"], 5)
        self.assertTrue(index["runs"][0]["steps"][3]["needsReview"])
        for member in files.values():
            self.assertNotIn("不导出", member.decode())
            self.assertNotIn("任务原稿禁止导出", member.decode())
        self.assertIn("待裁决", files["版本与复验.md"].decode())
        self.assertNotIn("coreContext", files["index.json"].decode())

    def test_empty_project_and_missing_project(self):
        files, idx, archive = self.bundle()
        self.assertEqual(idx["counts"]["cards"], 0)
        self.assertEqual(archive["history"], {})
        self.assertIn("本次没有任务", files["版本与复验.md"].decode())
        with self.assertRaises(ValueError):
            export.build_export(dict(project=None, cards=[]), [], {})


if __name__ == "__main__":
    unittest.main()
