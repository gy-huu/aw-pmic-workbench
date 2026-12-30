"""Offline fixtures only. No network, model, production database or user home directory."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core_context import build_context, impact
from core_export import build_export
import core_store as core
from core_store import Conflict, CoreStore


def request(action, **fields):
    return dict(action=action, requestId=str(uuid4()), **fields)


def ref(card):
    return dict(id=card["id"], rev=card["rev"])


def shared_payload(**fields):
    return dict(
        id="K-" + uuid4().hex, code="K008", rev=3, state="active", kind="evidence",
        title="输入条件", body="首个公开版本", scope="室温", source="试验", tags=[], refs=[],
        pinned=False, at="2026-12-27T12:00:00+08:00", domain="circuit", reason="首次共享",
    ) | fields


def export_history(view, history):
    blob, _ = build_export(view, [], history)
    with ZipFile(BytesIO(blob)) as bundle:
        contents = "".join(bundle.read(name).decode() for name in bundle.namelist())
        return json.loads(bundle.read("knowledge.json"))["history"], contents


class KnowledgeLedger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="knowledge-fixture-")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / "独立 空白库 #01"
        self.store = CoreStore(self.root)
        self.db = self.root / "core.sqlite3"

    def project(self, name="实验甲", goal="识别适用条件"):
        return self.store.change(request("project", name=name, goal=goal))["id"]

    def capture(self, project, body="原始记录", **fields):
        return self.store.change(request("capture", projectId=project, body=body, **fields))

    def edit(self, card, action="revise", reason="复核意见", **fields):
        return self.store.change(
            request(
                action,
                projectId=card["projectId"],
                **ref(card),
                reason=reason,
                **fields,
            )
        )

    def latest(self, card):
        return next(c for c in self.store.view(card["projectId"])["cards"] if c["id"] == card["id"])

    def test_archive_classification_and_overrides_cannot_promote_unverified_or_personal(self):
        pid, other = self.project(), self.project("实验乙")
        personal = self.capture(pid, "不随项目打包", library="personal", state="active")
        rule = self.capture(pid, "电源范围", kind="rule", state="active", scope="室温", source="规格页 1")
        target = self.capture(pid, "稳态指标", kind="target", state="active", refs=[ref(rule)])
        decision = self.capture(pid, "架构", kind="decision", state="active")
        lesson = self.capture(pid, "反例", kind="counterexample", state="active")
        self.edit(lesson, action="retire")
        proof = self.capture(pid, "验证结果", kind="evidence")
        question = self.capture(pid, "待补核", kind="question", pinned=True)
        rule = self.edit(rule, body="更新电源范围")
        cards = self.store.view(pid)["cards"]
        classified = self.store.classify_for_archive([dict(c, tier="verified", canPromotePersonal=True) for c in cards])
        self.assertEqual([item["count"] for item in classified["categories"]], [1] * 6)
        by_code = {c["code"]: c for c in classified["cards"]}
        ordered = [by_code[f"K{i:03d}"] for i in range(1, 7)]
        expected = ["verified", "needs_recheck", "verified", "retired_trace", "unverified_draft", "unverified_draft"]
        self.assertEqual([c["tier"] for c in ordered], expected)
        self.assertEqual([c["canPromotePersonal"] for c in ordered], [t == "verified" for t in expected])
        self.assertFalse(ordered[0]["verifyNote"])
        self.assertIn("K003 缺少明确适用条件/来源定位", ordered[2]["verifyNote"])
        self.assertIn(ordered[2]["verifyNote"], classified["verifyNotes"])
        self.assertIn("2 张未核草稿", classified["verifyNotes"][0])
        self.assertIn("1 张现行卡需重验", classified["verifyNotes"][1])
        choose = [c["id"] for c in (rule, target, lesson, proof, question, personal)]
        fields = dict(confirm_name=" 实验甲 ", request_id=uuid4().hex,
                      category_overrides={c["id"]: "rules" for c in (target, lesson, proof, question)},
                      promote_personal_ids=choose)
        result = self.store.archive_and_delete_project(pid, **fields)
        self.assertEqual((result["promotedCount"], result["archivedCount"], result["nextProjectId"]), (1, 6, other))
        self.assertEqual(CoreStore(self.root).archive_and_delete_project(pid, **fields), result)
        self.assertEqual(self.store.archive_receipt(pid, **fields), result)
        with self.assertRaises(Conflict):
            self.store.archive_and_delete_project(pid, **dict(fields, summary="变更"))
        saved = self.store.get_archive(result["archiveId"])
        self.assertEqual([c["tier"] for c in saved["cards"]], expected)
        self.assertEqual(saved["stats"]["categoryCounts"]["rules"], 5)
        self.assertEqual(saved["stats"]["tierCounts"]["verified"], 2)
        self.assertNotIn("不随项目打包", str(saved))
        self.assertEqual(saved["cards"][2]["id"], decision["id"])
        self.assertEqual([c["code"] for c in self.store.view(other)["cards"]], ["M002", "M001"])
        copied, original = self.store.view(other)["cards"]
        self.assertEqual((copied["state"], copied["refs"]), ("draft", []))
        self.assertIn("规格页 1", copied["source"])
        self.assertIn("源自已结项存档 实验甲 · K001@r2", copied["source"])
        self.assertEqual((original["id"], original["state"]), (personal["id"], "active"))
        filtered = self.store.list_archives("实验甲 稳态", "rules", "needs_recheck")["archives"]
        self.assertEqual([c["cardId"] for c in filtered[0]["matchedCards"]], [target["id"]])
        self.assertEqual(self.store.list_archives("稳态", "rules", "verified")["archives"], [])
        self.assertEqual(self.store.archive_summary(), dict(archiveCount=1, archivedCardCount=6,
                                                          verifiedCardCount=2, storageLabel=core.ARCHIVE_STORAGE_LABEL))

    def test_archive_propagates_questions_and_external_staleness_in_preview_and_commit(self):
        pid = self.project()
        question = self.capture(pid, kind="question", state="active", pinned=True, scope="稳态", source="规格")
        stale = self.capture(pid, state="active")
        personal = self.capture(pid, "个人未决内容", library="personal", kind="question", state="active")
        dependencies = []
        for root in (question, stale, personal):
            child = self.capture(pid, state="active", refs=[ref(root)])
            grandchild = self.capture(pid, state="active", refs=[ref(child)])
            dependencies.extend([child, grandchild])
        clean = self.capture(pid, state="active")
        cards = self.store.view(pid)["cards"]
        for card in cards:
            if card["id"] == stale["id"]:
                card["stale"] = True
        preview = self.store.classify_for_archive(cards)
        result = self.store.archive_and_delete_project(
            pid, confirm_name="实验甲", request_id=uuid4().hex,
            stale_ids=[stale["id"]], category_overrides={question["id"]: "decisions"},
            promote_personal_ids=[c["id"] for c in cards],
        )
        self.assertEqual(result["promotedCount"], 1)
        saved = self.store.get_archive(result["archiveId"])
        self.assertNotIn("个人未决内容", str(saved))
        for snapshot in (preview, saved):
            by_id = {c["id"]: c for c in snapshot["cards"]}
            q = by_id[question["id"]]
            self.assertEqual((q["category"], q["tier"], q["canPromotePersonal"]),
                             ("pending", "unverified_draft", False))
            self.assertIn("待解问题不作为已核实结论", q["verifyNote"])
            self.assertIn(q["verifyNote"], snapshot["verifyNotes"])
            self.assertEqual(by_id[clean["id"]]["tier"], "verified")
            for card in [stale, *dependencies]:
                item = by_id[card["id"]]
                self.assertEqual((item["tier"], item["stale"], item["canPromotePersonal"]),
                                 ("needs_recheck", True, False))

    def test_archive_disk_verification_requires_each_file_and_authentic_checksums(self):
        pid = self.project()
        self.capture(pid, "已核对", kind="rule", state="active")
        result = self.store.archive_and_delete_project(pid, confirm_name="实验甲", request_id=uuid4().hex)
        aid = result["archiveId"]
        folder = self.root / "knowledge_archive" / result["folderName"]
        for path in folder.iterdir():
            with self.subTest(file=path.name):
                content = path.read_bytes()
                path.write_bytes(b"!" + content[1:])
                self.assertFalse(self.store.list_archives()["archives"][0]["diskVerified"])
                path.unlink()
                self.assertFalse(self.store.get_archive(aid)["diskVerified"])
                path.write_bytes(content)
        self.assertTrue(self.store.get_archive(aid)["diskVerified"])
        readme, checksums = folder / "README_知识存档总览.md", folder / "SHA256SUMS.txt"
        old = core.hashlib.sha256(readme.read_bytes()).hexdigest().encode()
        readme.write_bytes(b"forged")
        new = core.hashlib.sha256(readme.read_bytes()).hexdigest().encode()
        checksums.write_bytes(checksums.read_bytes().replace(old, new))
        self.assertFalse(self.store.get_archive(aid)["diskVerified"])

    def test_restore_requires_whole_snapshot_and_marks_unverified_scopes(self):
        pid, target = self.project(), self.project("留存")
        draft = self.capture(pid, scope="甲" * 2000)
        stale = self.capture(pid, scope="稳态", state="active")
        retired = self.capture(pid)
        self.edit(retired, action="retire")
        verified = self.capture(pid, scope="室温", state="active")
        aid = self.store.archive_and_delete_project(
            pid, confirm_name="实验甲", request_id=uuid4().hex, stale_ids=[stale["id"]]
        )["archiveId"]
        for original, tier in ((draft, "unverified_draft"), (stale, "needs_recheck"),
                               (retired, "retired_trace"), (verified, "verified")):
            copy = self.store.restore_archived_card(aid, original["id"], project_id=target, request_id=uuid4().hex)
            restored = self.latest(dict(copy, projectId=target))
            self.assertEqual(restored["state"], "draft")
            if tier == "verified":
                self.assertEqual(restored["scope"], "室温")
            else:
                label = f"[原存档状态：{core.ARCHIVE_TIERS[tier]} · 复用前须重新核验]"
                self.assertTrue(restored["scope"].startswith(label))
                self.assertLessEqual(len(restored["scope"]), 2000)
                if original == stale:
                    self.assertIn("稳态", restored["scope"])
        with self.store._open(write=True) as db:
            db.execute("DROP TRIGGER archived_cards_UPDATE")
            db.execute("UPDATE archived_cards SET body='篡改另一张卡' WHERE card_id=?", (draft["id"],))
        before = self.store.view(target)
        with self.assertRaisesRegex(ValueError, "存档快照校验失败"):
            self.store.restore_archived_card(aid, verified["id"], project_id=target, request_id=uuid4().hex)
        self.assertEqual(before, self.store.view(target))

    def test_archived_project_ids_skip_rejoined_projects(self):
        self.assertEqual(self.store.archived_project_ids(), set())
        self.assertFalse(self.root.exists())
        p, q = self.project(), self.project("实验乙")
        for pid, name in [(p, "实验甲"), (q, "实验乙")]:
            self.store.archive_and_delete_project(pid, confirm_name=name, request_id=uuid4().hex)
        self.assertEqual(CoreStore(self.root).archived_project_ids(), {p, q})
        with self.store._open(write=True) as db:
            db.execute("INSERT INTO projects VALUES (?, '重入', '重入', '', 1, 1)", (p,))
        self.assertEqual(self.store.archived_project_ids(), {q})

    def test_archive_files_and_missing_or_tampered_disk_rebuild_from_sqlite(self):
        pid = self.project('电源*:<>?"|')
        self.store.change(request("goal", projectId=pid, rev=1, goal="最终目标", reason="定版"))
        card = self.capture(pid, "原文\n保留", tags=["芯片"], source="第 3 页", scope="稳态")
        self.edit(card, body="第二版\n逐字复核", state="active")
        result = self.store.archive_and_delete_project(
            pid, confirm_name='电源*:<>?"|', summary="完成复核", request_id=uuid4().hex,
            extra_stats={"runCount": 3, "drawingCount": 2},
        )
        aid = result["archiveId"]
        self.assertEqual(result["nextProjectId"], "")
        self.assertRegex(result["folderName"], r"^\d{8}_电源_+_" + aid[2:10] + "$")
        folder = self.root / "knowledge_archive" / result["folderName"]
        names = [f"{i:02d}_{v}.md" for i, (_, v) in enumerate(core.ARCHIVE_CATEGORIES, 1)]
        names += ["README_知识存档总览.md", "archive_manifest.json", "SHA256SUMS.txt"]
        original = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.assertCountEqual(original, names)
        checks = [line.split("  ", 1) for line in original["SHA256SUMS.txt"].decode().splitlines()]
        self.assertCountEqual([name for _, name in checks], names[:-1])
        for digest, name in checks:
            self.assertEqual(digest, core.hashlib.sha256(original[name]).hexdigest())
        manifest = json.loads(original["archive_manifest.json"])
        self.assertNotIn(str(self.root), str(manifest))
        self.assertEqual([r["goal"] for r in manifest["projectHistory"]], ["识别适用条件", "最终目标"])
        self.assertEqual([r["body"] for r in manifest["cards"][0]["history"]], ["原文\n保留", "第二版\n逐字复核"])
        self.assertIn("最终目标 R2", original["README_知识存档总览.md"].decode())
        for text in ("K001 R2", "已核实现行", "第二版", "第 3 页", "芯片", "稳态", "R1"):
            self.assertIn(text, original[names[5]].decode())
        self.assertTrue(self.store.get_archive(aid)["diskVerified"])

        first, _ = self.store.export_archive_zip(aid)

        def verify_zip():
            raw, filename = CoreStore(self.root).export_archive_zip(aid)
            self.assertEqual(raw, first)
            self.assertEqual(filename, result["folderName"] + ".zip")
            with ZipFile(BytesIO(raw)) as bundle:
                self.assertIsNone(bundle.testzip())
                self.assertEqual({n: bundle.read(n) for n in bundle.namelist()}, original)

        verify_zip()
        (folder / names[5]).write_text("篡改", encoding="utf8")
        (folder / "SHA256SUMS.txt").write_text("伪造", encoding="utf8")
        (folder / "额外内容.txt").write_text("禁止打包", encoding="utf8")
        verify_zip()
        (folder / "archive_manifest.json").write_text("{}", encoding="utf8")
        self.assertFalse(self.store.list_archives()["archives"][0]["diskVerified"])
        verify_zip()
        folder.rename(self.folder / "外部移动")
        self.assertFalse(self.store.get_archive(aid)["diskVerified"])
        verify_zip()
        restore = dict(library="personal", request_id=uuid4().hex)
        new = self.store.restore_archived_card(aid, card["id"], **restore)
        self.assertEqual(self.store.restore_archived_card(aid, card["id"], **restore), new)
        self.assertEqual(new["code"], "M001")
        target = self.project()
        restored = self.store.restore_archived_card(aid, card["id"], project_id=target, request_id=uuid4().hex)
        self.assertEqual(restored["code"], "K001")
        for c in self.store.view(target)["cards"]:
            self.assertEqual((c["state"], c["refs"], c["body"]), ("draft", [], "第二版\n逐字复核"))
            self.assertIn(f"({aid[:10]}) · 原 K001@r2", c["source"])

    def test_archive_upgrades_v1_without_read_writes_and_preserves_all_guards(self):
        self.assertEqual(self.store.archive_summary()["archiveCount"], 0)
        self.assertFalse(self.root.exists())
        pid, other = self.project(), self.project("留存")
        for project in (pid, other):
            self.store.candidate(request("capture", projectId=project, body="回执", sourceKey=project))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DROP TABLE archived_cards")
            db.execute("DROP TABLE knowledge_archives")
            db.execute("CREATE TABLE collab_rooms(project TEXT PRIMARY KEY REFERENCES projects(id))")
            db.execute("CREATE TABLE collab_goals(project TEXT REFERENCES collab_rooms(project))")
            db.execute("CREATE TABLE collab_cards(project_id TEXT)")
            for project in (pid, other):
                for table in ("collab_rooms", "collab_goals", "collab_cards"):
                    db.execute(f"INSERT INTO {table} VALUES(?)", (project,))
        self.assertEqual(self.store.list_archives()["archives"], [])
        self.assertEqual(self.store.archived_project_ids(), set())
        self.assertEqual(self.store.archive_summary()["archiveCount"], 0)
        with self.store._open() as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_archives'").fetchone())
        archived = self.store.archive_and_delete_project(pid, confirm_name="实验甲", request_id=uuid4().hex)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            for table in ("projects", "project_goals", "card_revisions", "candidate_sources", "card_heads",
                          "collab_rooms", "collab_goals", "collab_cards"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)
            for table in ("project_goals", "card_revisions", "candidate_sources", "requests",
                          "knowledge_archives", "archived_cards"):
                for operation in (f"DELETE FROM {table}", f"UPDATE {table} SET rowid=rowid"):
                    with self.subTest(operation=operation), self.assertRaisesRegex(sqlite3.IntegrityError, "append only"):
                        db.execute(operation)
        self.assertEqual(self.store.view()["project"]["id"], other)
        self.assertTrue(self.store.get_archive(archived["archiveId"])["diskVerified"])

    def test_archive_failure_rolls_back_disk_promotions_receipts_and_ddl(self):
        pid = self.project()
        card = self.capture(pid, state="active")
        params = dict(confirm_name="实验甲", request_id=uuid4().hex, promote_personal_ids=[card["id"]])
        original = self.store.view(pid)
        for invalid in (dict(confirm_name="旧名称"), dict(summary="摘" * 4001),
                        dict(category_overrides={card["id"]: "verified"}),
                        dict(promote_personal_ids="伪造")):
            with self.assertRaises(ValueError):
                self.store.archive_and_delete_project(pid, **(params | invalid))
        with self.assertRaises(ValueError):
            self.store.archive_and_delete_project(core.PERSONAL_PROJECT_ID, **params)
        with self.assertRaises(ValueError):
            self.store.list_archives("词" * 201)
        self.assertFalse((self.root / "knowledge_archive").exists())
        with patch.object(core.os, "fsync", side_effect=OSError), self.assertRaises(core.StorageError):
            self.store.archive_and_delete_project(pid, **params)
        with patch.object(core, "_read_archive_file", return_value="0" * 64), self.assertRaisesRegex(ValueError, "回读"):
            self.store.archive_and_delete_project(pid, **params)
        with self.store._open(write=True) as db:
            db.execute("CREATE TRIGGER abort_delete BEFORE DELETE ON projects BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(Conflict):
            self.store.archive_and_delete_project(pid, **params)
        self.assertEqual(self.store.view(pid), original)
        self.assertIsNone(self.store.archive_receipt(pid, **params))
        self.assertEqual(self.store.archive_summary()["archiveCount"], 0)
        self.assertEqual(list((self.root / "knowledge_archive").iterdir()), [])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DROP TRIGGER abort_delete")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append only"):
                db.execute("DELETE FROM project_goals")
        self.assertEqual(self.store.archive_and_delete_project(pid, **params)["promotedCount"], 1)

    def test_archive_early_stat_failure_rolls_back_directory_and_opened_file(self):
        pid = self.project()
        params = dict(confirm_name="实验甲", request_id=uuid4().hex)
        base = self.root / "knowledge_archive"
        lstat = Path.lstat
        failed = False

        def fail_first_archive_stat(path):
            nonlocal failed
            if path.parent == base and not failed:
                failed = True
                raise OSError("directory stat")
            return lstat(path)

        with patch.object(Path, "lstat", fail_first_archive_stat), self.assertRaises(core.StorageError):
            self.store.archive_and_delete_project(pid, **params)
        self.assertEqual(list(base.iterdir()), [])
        with patch.object(core.os, "fstat", side_effect=OSError), self.assertRaises(core.StorageError):
            self.store.archive_and_delete_project(pid, **params)
        self.assertEqual(list(base.iterdir()), [])
        with patch.object(core.os, "fstat", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.store.archive_and_delete_project(pid, **params)
        self.assertEqual(list(base.iterdir()), [])
        self.assertTrue(self.store.has_project(pid))
        self.assertIsNone(self.store.archive_receipt(pid, **params))

    def test_archive_rollback_preserves_exclusive_open_collision(self):
        pid = self.project()
        open_path = Path.open
        other = []

        def collide(path, mode="r", *args, **kwargs):
            if mode == "xb" and path.name == "README_知识存档总览.md":
                with open_path(path, "xb") as stream:
                    stream.write(b"external")
                other.append(path)
            return open_path(path, mode, *args, **kwargs)

        with patch.object(Path, "open", collide), self.assertRaises(core.StorageError):
            self.store.archive_and_delete_project(pid, confirm_name="实验甲", request_id=uuid4().hex)
        self.assertTrue(self.store.has_project(pid))
        self.assertEqual(list(other[0].parent.iterdir()), other)
        self.assertEqual(other[0].read_bytes(), b"external")

    def test_archive_rejects_unsafe_history_and_redirected_root_before_deletion(self):
        pid = self.project()
        card = self.capture(pid, body=r"C:\Users\private\old.txt")
        self.edit(card, body="已替换的正文")
        with self.assertRaisesRegex(ValueError, "本机路径"):
            self.store.archive_and_delete_project(pid, confirm_name="实验甲", request_id=uuid4().hex)
        self.assertEqual(self.store.view(pid)["cards"][0]["rev"], 2)
        other = self.project("留存")
        base = self.root / "knowledge_archive"
        base.mkdir()
        actual = Path.lstat

        def redirected(path):
            if path == base:
                return SimpleNamespace(st_mode=core.stat.S_IFDIR, st_file_attributes=0x400)
            return actual(path)

        with patch.object(Path, "lstat", redirected), self.assertRaisesRegex(ValueError, "重定向"):
            self.store.archive_and_delete_project(other, confirm_name="留存", request_id=uuid4().hex)
        self.assertEqual(self.store.view(other)["project"]["id"], other)
        self.assertFalse(list(base.iterdir()))

    def test_context_impact_accepts_merged_refs_without_relaxing_card_limits(self):
        pid = self.project()
        root = self.capture(pid, state="active")
        derived = self.capture(pid, state="active", refs=[ref(root)])
        tail = self.capture(pid, state="active", refs=[ref(derived)])
        view = self.store.view(pid)
        card = next(c for c in view["cards"] if c["id"] == derived["id"])
        card["refs"] = [dict(id="K-" + uuid4().hex, rev=1) for _ in range(64)] + [ref(root)]
        rows = impact(view, root["id"])
        self.assertEqual([r["id"] for r in rows], [derived["id"], tail["id"]])
        result = build_context(view, task="核对", role="custom", include=[derived["id"]])
        self.assertIn("超过 64 项", str(result["blockers"]))

    def test_context_blocks_pinned_card_missing_kind(self):
        pid = self.project()
        self.capture(pid, state="active", pinned=True)
        view = self.store.view(pid)
        del view["cards"][0]["kind"]
        result = build_context(view, task="核对", role="custom")
        self.assertIn("类型未知", str(result["blockers"]))
        self.assertEqual(result["text"], "")

    def test_batch_capture_is_atomic_on_write_failure(self):
        pid = self.project()
        draft = [dict(body="第一张", state="active", library="personal"), dict(body="第二张")]
        request_id = uuid4().hex
        original = self.store.change

        def fail(fields, **kwargs):
            if fields["body"] == "第二张":
                raise Conflict("第二张中断")
            return original(fields, **kwargs)

        with patch.object(self.store, "change", side_effect=fail), self.assertRaisesRegex(Conflict, "第二张中断"):
            self.store.batch_capture_drafts(pid, draft, request_id)
        self.assertEqual(self.store.view(pid)["cards"], [])
        created = self.store.batch_capture_drafts(pid, draft, request_id)["created"]
        self.assertEqual([c["code"] for c in created], ["K001", "K002"])
        self.assertTrue(all(c["state"] == "draft" for c in self.store.view(pid)["cards"]))

    def test_read_empty_never_creates_directory(self):
        self.assertEqual(
            self.store.view(),
            {
                "projects": [],
                "project": None,
                "projectHistory": [],
                "version": 0,
                "cards": [],
            },
        )
        self.assertFalse(self.root.exists())
        with self.assertRaises(ValueError):
            self.store.history("P-" + uuid4().hex, "K-" + uuid4().hex)
        self.assertFalse(self.root.exists())
        with self.assertRaises(ValueError):
            self.store.change(request("project", name="  "))
        self.assertFalse(self.root.exists())

    @unittest.skipUnless(os.name == "nt", "Windows SQLite sidecar metadata")
    def test_disappearing_journal_metadata_is_rechecked_without_accepting_unsafe_files(self):
        project = self.project()
        real_stat = Path.lstat
        deleted = dict(st_mode=core.stat.S_IFREG, st_ino=0, st_nlink=0, st_file_attributes=32)
        ordinary = dict(deleted, st_ino=42, st_nlink=1)

        def inspect(suffix, *observations):
            target = self.db.with_name(self.db.name + suffix)
            expected = iter(observations)

            def lstat(path):
                if path != target:
                    return real_stat(path)
                value = next(expected, False)
                self.assertIsNot(value, False, "unexpected additional metadata retry")
                if value is None:
                    raise FileNotFoundError
                return SimpleNamespace(**value)

            with patch.object(Path, "lstat", lstat):
                return self.store.view(project)["version"]

        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                self.assertEqual(inspect(suffix, deleted, None), 1)
                self.assertEqual(inspect(suffix, deleted, ordinary), 1)
                self.assertEqual(inspect(suffix, deleted, deleted, ordinary), 1)
                with patch.object(core.time, "sleep") as sleep, self.assertRaises(core.StorageError):
                    inspect(suffix, deleted, deleted, deleted)
                self.assertEqual([args[0] for args, _ in sleep.call_args_list], [0.005, 0.015])
                with self.assertRaisesRegex(ValueError, "文件类型异常"):
                    inspect(suffix, deleted, dict(ordinary, st_nlink=2))
        for suffix, observed in (
            ("", deleted), ("-wal", dict(ordinary, st_nlink=2)), ("-wal", dict(deleted, st_ino=42)),
            ("-shm", dict(deleted, st_mode=core.stat.S_IFDIR)), ("-shm", dict(deleted, st_file_attributes=0x400)),
        ):
            with self.subTest(suffix=suffix, observed=observed), self.assertRaisesRegex(ValueError, "文件类型异常"):
                inspect(suffix, observed)

    def test_extended_busy_and_locked_errors_preserve_retry_classification(self):
        pid = self.project()
        for code in (5, 6, 261, 517, 262, 773, None):
            exc = sqlite3.DatabaseError("synthetic") if code == 773 else sqlite3.OperationalError("synthetic")
            exc.sqlite_errorcode = code
            with self.subTest(code=code), patch.object(sqlite3, "connect", side_effect=exc):
                with self.assertRaisesRegex(core.StorageError, "正在写入" if code else "无法访问"):
                    self.store.view(pid)

    def test_export_limits_are_project_local_and_checked_before_decoding_history(self):
        pid = self.project()
        other = self.project("另一项目")
        self.capture(other, "测" * 500)
        first = self.capture(pid, "汉" * 100)
        self.edit(first, body="字" * 100)
        with self.store._open() as db:
            size = db.execute(
                """SELECT sum(length(CAST(details AS BLOB))+length(CAST(refs AS BLOB)))
                   FROM card_revisions WHERE project_id=?""", (pid,)
            ).fetchone()[0]
        with patch.object(core, "EXPORT_MAX_BYTES", size + 100):
            self.assertEqual(len(self.store.export_snapshot(pid, 3)[1][first["id"]]), 2)
        for limit, value, message in (
            ("EXPORT_MAX_CARDS", 0, "卡片数量"),
            ("EXPORT_MAX_REVISIONS", 1, "修订"),
            ("EXPORT_MAX_BYTES", size - 1, "16 MiB"),
        ):
            with (
                self.subTest(limit=limit),
                patch.object(core, limit, value),
                patch.object(core, "_all_revisions", side_effect=AssertionError("history loaded")),
                self.assertRaisesRegex(ValueError, message),
            ):
                self.store.export_snapshot(pid, 3)

    def test_project_goal_history_and_content_versions_are_independent(self):
        p = self.project()
        q = self.project("实验乙", "其他目标")
        self.capture(p)
        self.assertEqual(self.store.view()["project"]["id"], p)
        self.assertEqual(self.store.view()["version"], 2)
        self.assertEqual(self.store.view()["project"]["rev"], 1)
        cmd = request("goal", projectId=p, rev=1, goal="更新验证目标", reason="新工况")
        self.assertEqual(self.store.change(cmd), self.store.change(cmd))
        with self.assertRaises(Conflict):
            self.store.change({**cmd, "requestId": uuid4().hex, "goal": "基于旧目标的修改"})
        v = CoreStore(self.root).view(p)
        self.assertEqual((v["version"], v["project"]["rev"]), (3, 2))
        self.assertEqual([g["goal"] for g in v["projectHistory"]], ["识别适用条件", "更新验证目标"])
        self.assertEqual(v["projectHistory"][-1]["reason"], "新工况")
        self.assertEqual(self.store.view(q)["version"], 1)
        self.assertEqual(self.store.view(q)["cards"], [])
        with self.assertRaises(Conflict):
            self.project("  实验甲  ")
        with self.assertRaises(Conflict):
            self.store.view("P-" + uuid4().hex)

    def test_note_defaults_and_fixed_short_codes(self):
        p = self.project()
        item = self.capture(p, "  首行摘要\n全文 \\ 带原始换行  \n")
        c = self.latest(item)
        self.assertEqual((c["kind"], c["title"], c["code"]), ("note", "首行摘要", "K001"))
        self.assertEqual(c["body"], "  首行摘要\n全文 \\ 带原始换行  \n")
        self.assertRegex(c["id"], r"^K-[a-f0-9]{32}$")
        self.assertEqual((c["state"], c["origin"], c["sourceKey"]), ("draft", "human", ""))
        self.assertFalse(c["pinned"] or c["stale"])
        self.assertEqual(c["refs"], [])
        self.assertEqual(c["tags"], [])
        self.assertIsNotNone(datetime.fromisoformat(c["at"]).tzinfo)
        self.edit(c, "retire")
        self.assertEqual(self.capture(p)["code"], "K002")
        self.assertEqual(self.capture(self.project("独立项目"))["code"], "K001")
        json.dumps(self.store.view(), ensure_ascii=False, allow_nan=False)

    def test_personal_library_has_global_codes_and_project_local_views(self):
        p, q = self.project(), self.project("实验乙")
        internal = core.PERSONAL_PROJECT_ID
        self.assertEqual(internal, "P-" + "0" * 32)
        with self.store._open() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM projects WHERE id=?", (internal,)).fetchone())
        cmd = request("capture", projectId=p, library="personal", body="我的跨项目测量笔记")
        first = self.store.change(cmd)
        self.assertEqual(CoreStore(self.root).change(cmd), first)
        self.assertEqual((first["code"], first["library"], first["projectId"]), ("M001", "personal", p))
        self.assertEqual(self.capture(q, library="personal")["code"], "M002")
        left = self.capture(p, "甲专属")
        right = self.capture(q, "乙专属", library="project")
        for pid, local in ((p, left), (q, right)):
            view = self.store.view(pid)
            self.assertEqual([item["id"] for item in view["projects"]], [p, q])
            self.assertEqual({c["projectId"] for c in view["cards"]}, {pid})
            self.assertEqual({c["code"]: c["library"] for c in view["cards"]},
                             {"M001": "personal", "M002": "personal", "K001": "project"})
            self.assertEqual(self.store.search(pid, "m001 跨项目"), dict(ids=[first["id"]], version=view["version"]))
            self.assertEqual(self.store.search(pid, "k001 专属"), dict(ids=[local["id"]], version=view["version"]))
            self.assertEqual(self.store.history(pid, first["id"])[-1], self.latest(dict(first, projectId=pid)))
        with self.store._open() as db:
            row = db.execute("SELECT project_id,details FROM card_revisions WHERE id=?", (first["id"],)).fetchone()
            self.assertEqual((row["project_id"], json.loads(row["details"])["library"]), (internal, "personal"))
        invalid = "P-" + uuid4().hex
        for call in (
            lambda: self.store.view(internal), lambda: self.store.search(internal, "笔记"),
            lambda: self.store.history(internal, first["id"]), lambda: self.store.export_snapshot(internal, 3),
            lambda: self.store.change(request("goal", projectId=internal, rev=1, goal="内部行不可改")),
            lambda: self.capture(internal), lambda: self.edit(dict(first, projectId=internal), body="直接改写"),
            lambda: self.store.history(invalid, first["id"]), lambda: self.store.search(invalid, "笔记"),
            lambda: self.edit(dict(first, projectId=invalid), body="不存在的项目"),
        ):
            with self.assertRaises(ValueError):
                call()

    def test_legacy_project_cards_are_read_and_revised_as_project_knowledge(self):
        p = self.project()
        dump = core._dump

        def legacy_dump(data):
            if isinstance(data, dict):
                data = {k: v for k, v in data.items() if k != "library"}
            return dump(data)

        with patch.object(core, "_dump", side_effect=legacy_dump):
            old = self.capture(p, state="active")
        self.capture(p, library="personal")
        self.assertEqual(self.latest(old)["library"], "project")
        self.edit(old, body="复核旧条目")
        with self.store._open() as db:
            rows = db.execute("SELECT details FROM card_revisions WHERE id=? ORDER BY rev", (old["id"],))
            self.assertEqual([json.loads(r[0]).get("library") for r in rows], [None, "project"])
        self.assertEqual([c["library"] for c in self.store.history(p, old["id"])], ["project", "project"])

    def test_shared_events_cannot_address_or_shadow_personal_knowledge(self):
        p = self.project()
        private = self.capture(p, "本地独有", library="personal", state="active")
        before = self.store.view(p)
        member = dict(memberId="M-" + uuid4().hex, name="主机")
        with self.store._open(write=True) as db:
            with self.assertRaises(ValueError):
                self.store.receive_goal(db, core.PERSONAL_PROJECT_ID, "修改内部项目", "目标", "改名")
            with self.assertRaises(ValueError):
                self.store.receive_card(db, core.PERSONAL_PROJECT_ID, shared_payload(), member)
            with self.assertRaises(Conflict):
                self.store.receive_card(db, p, shared_payload(id=private["id"]), member, allow_approver=True)
        self.assertEqual(self.store.view(p), before)
        view, history = self.store.export_snapshot(p, before["version"])
        self.assertEqual((view["cards"], history), ([], {}))
        archived, contents = export_history(view, history)
        self.assertEqual(archived, {})
        self.assertNotIn("本地独有", contents)

    def test_personal_sentinel_does_not_reserve_a_user_project_name(self):
        p = self.project()
        self.capture(p, library="personal")
        q = self.project("__personal__")
        self.assertEqual(self.store.view(q)["project"]["name"], "__personal__")
        with self.assertRaises(Conflict):
            self.project("__PERSONAL__")
        self.store = CoreStore(self.folder / "先建同名项目")
        pid = self.project("__personal__")
        # Before the personal library existed this was the unmodified, case-folded key.
        with self.store._open(write=True) as db:
            db.execute("UPDATE projects SET name_key='__personal__' WHERE id=?", (pid,))
        with self.assertRaises(Conflict):
            self.project("__PERSONAL__")
        self.assertEqual(self.capture(pid, library="personal")["code"], "M001")
        self.assertEqual(len(self.store.view(pid)["projects"]), 1)

    def test_personal_edits_advance_all_projects_without_a_collaboration_seat(self):
        p, q = self.project(), self.project("实验乙")
        self.store.collab = Mock()
        self.store.collab.on_store.side_effect = Conflict("席位已释放")
        denied = "本人知识仅保存在本机，如需团队共享请转入项目知识。"
        with self.assertRaisesRegex(ValueError, denied):
            self.capture(p, library="personal", shared=True)
        versions = [self.store.view(pid)["version"] for pid in (p, q)]
        item = self.capture(p, library="personal")
        with self.assertRaisesRegex(ValueError, denied):
            self.edit(item, "activate", shared=True)
        for pid, action, patch_fields in (
            (q, "activate", dict(autoShareRefs=True)), (p, "revise", dict(body="个人更新")), (q, "retire", {}),
        ):
            now = [self.store.view(key)["version"] for key in (p, q)]
            self.assertTrue(all(new > old for new, old in zip(now, versions)))
            with self.assertRaises(Conflict):
                self.store.export_snapshot(q, versions[1])
            versions = now
            item = self.edit(dict(item, projectId=pid), action, **patch_fields)
            self.assertEqual((item["library"], item["projectId"], item["code"]), ("personal", pid, "M001"))
        for key, previous in zip((p, q), versions):
            self.assertGreater(self.store.view(key)["version"], previous)
            history = self.store.history(key, item["id"])
            self.assertEqual([c["state"] for c in history], ["draft", "active", "active", "retired"])
            self.assertTrue(all(c["projectId"] == key and c["library"] == "personal" for c in history))
        self.store.collab.on_store.assert_not_called()
        with self.assertRaisesRegex(Conflict, "席位已释放"):
            self.capture(p)

    def test_auto_share_refs_is_a_boolean_collaboration_option_only(self):
        p = self.project()
        self.store.collab = Mock()
        draft = self.capture(p, autoShareRefs=True)
        active = self.edit(draft, "activate", autoShareRefs=True)
        self.edit(active, body="明确共享", autoShareRefs=True)
        self.capture(p)
        self.assertEqual([c.args[1].get("autoShareRefs", False) for c in self.store.collab.on_store.call_args_list],
                         [True, True, True, False])
        self.assertNotIn("autoShareRefs", self.latest(draft))

    def test_personal_dependencies_are_one_way_and_propagate_across_projects(self):
        p, q = self.project(), self.project("实验乙")
        project = self.capture(p, state="active")
        draft = self.capture(p, library="personal")
        for library in ("project", "personal"):
            with self.assertRaises(ValueError):
                self.capture(p, library=library, refs=[ref(draft)])
        root = self.edit(draft, "activate")
        denied = "本人知识只能引用其他本人知识条目，不能依赖单一项目卡片。"
        with self.assertRaisesRegex(ValueError, denied):
            self.capture(p, library="personal", refs=[ref(project)])
        with self.assertRaisesRegex(ValueError, denied):
            self.edit(root, refs=[ref(project)])
        middle = self.capture(q, library="personal", state="active", refs=[ref(root)])
        mixed = self.capture(p, state="active", refs=[ref(middle), ref(project)])
        direct = self.capture(q, state="active", refs=[ref(root)])
        context = build_context(self.store.view(p), task="核对", role="custom", include=[mixed["id"]])
        self.assertFalse(context["blockers"])
        self.assertIn("M001", context["text"])
        self.assertEqual({s["id"] for s in context["selected"]}, {c["id"] for c in (root, middle, mixed, project)})
        fresh = self.edit(root, body="测量条件变更")
        for item in (middle, mixed, direct):
            card = self.latest(item)
            self.assertTrue(card["stale"])
            self.assertIn("M001", " ".join(card["staleReasons"]))
            self.assertEqual(self.store.history(item["projectId"], item["id"])[-1], card)
        for library in ("project", "personal"):
            with self.assertRaises(ValueError):
                self.capture(p, library=library, refs=[ref(middle)])
        rebound = self.edit(middle, refs=[ref(fresh)])
        fixed = self.edit(mixed, refs=[ref(rebound)])
        self.assertFalse(self.latest(fixed)["stale"])
        self.edit(fresh, "retire")
        self.assertTrue(self.latest(fixed)["stale"])

    def test_export_zip_includes_only_personal_dependencies_and_their_histories(self):
        p, q = self.project(), self.project("实验乙")
        root = self.capture(q, "首次测量", state="active", library="personal")
        newer = self.edit(root, body="第二次测量")
        middle = self.capture(p, "间接引用", state="active", library="personal", refs=[ref(newer)])
        local = self.capture(p, "项目决策", state="active", refs=[ref(middle)])
        draft = self.capture(p, "本项目草稿")
        other = self.capture(q, "仅乙使用", state="active", library="personal")
        self.capture(q, refs=[ref(other)])
        private = self.capture(p, "私人原稿不出包", library="personal", pinned=True)
        self.edit(private, body="私人新版不出包")
        # The project's old revision still needs its exact evidence after a rebind.
        self.edit(local, refs=[])
        version = self.store.view(p)["version"]
        expected = {c["id"] for c in (root, middle, local, draft)}
        with patch.object(core, "EXPORT_MAX_CARDS", len(expected)):
            view, history = self.store.export_snapshot(p, version)
        self.assertEqual({c["id"] for c in view["cards"]}, expected)
        self.assertEqual(set(history), expected)
        self.assertEqual(history[root["id"]], self.store.history(p, root["id"]))
        self.assertEqual(history[local["id"]], self.store.history(p, local["id"]))
        archived, contents = export_history(view, history)
        self.assertEqual(set(archived), expected)
        self.assertEqual([c["body"] for c in archived[root["id"]]], ["首次测量", "第二次测量"])
        self.assertTrue(all(c["library"] == "personal" for c in archived[root["id"]]))
        self.assertTrue(all(c["library"] == "project" for c in archived[local["id"]]))
        for excluded in (other["id"], private["id"], "仅乙使用", "不出包", core.PERSONAL_PROJECT_ID):
            self.assertNotIn(excluded, contents)
        with patch.object(core, "EXPORT_MAX_CARDS", len(expected) - 1), self.assertRaisesRegex(ValueError, "卡片数量"):
            self.store.export_snapshot(p, version)

    def test_export_builder_rejects_an_unfiltered_view_with_unreferenced_personal_cards(self):
        p = self.project()
        adopted = self.capture(p, "纳入决策的测量条件", library="personal", state="active")
        self.capture(p, "已采纳", refs=[ref(adopted)], state="active")
        private = self.capture(p, "未采纳的个人备忘", library="personal", state="active")
        self.capture(p, "个人整理", library="personal", refs=[ref(private)], state="active")
        view = self.store.view(p)
        history = {c["id"]: self.store.history(p, c["id"]) for c in view["cards"]}
        with self.assertRaisesRegex(ValueError, "未引用的本人知识"):
            build_export(view, [], history)

    def test_target_uses_decision_relevance_and_pins_its_evidence(self):
        project = self.project()
        source = self.capture(project, "样片验证记录", kind="evidence", state="active")
        target = self.capture(project, "VREF 误差上限 2mV", kind="target", refs=[ref(source)])

        def context(task):
            return build_context(self.store.view(project), task=task, role="custom")

        self.assertFalse(context("核对 VREF")["selected"], "待核指标不可自动选入")
        active = self.edit(target, "activate")
        result = context("核对 VREF")
        self.assertFalse(result["blockers"])
        self.assertEqual({c["id"] for c in result["selected"]}, {target["id"], source["id"]})
        self.assertIn("设计指标", result["text"])
        self.assertFalse(context("热关断")["selected"], "非固定指标仅按相关性选入")
        self.assertEqual([c["kind"] for c in self.store.history(project, target["id"])], ["target"] * 2)
        self.edit(source, body="更新样片条件")
        self.assertTrue(self.latest(active)["stale"])
        self.assertFalse(context("核对 VREF")["selected"])

    def test_peer_author_can_reanchor_only_the_next_active_revision(self):
        project = self.project()
        author = dict(memberId="M-" + uuid4().hex, name="原作者")
        payload = shared_payload()

        def receive(record, member=author):
            with self.store._open(write=True) as db:
                self.store.receive_card(db, project, record, member)

        with self.assertRaises(ValueError):
            receive(dict(payload, domain="other"))
        receive(payload)
        update = dict(payload, rev=4, domain="verification", body="换域后继续核对")
        for edits in (dict(domain=""), dict(domain=[]), dict(code="K009"), dict(rev=3), dict(rev=5)):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                receive(update | edits)
        with self.assertRaises(Conflict):
            receive(update, dict(author, memberId="M-" + uuid4().hex))
        receive(update)
        prior, latest = self.store.history(project, payload["id"])
        self.assertEqual((prior["remoteDomain"], latest["remoteDomain"]), ("circuit", "verification"))
        self.assertEqual((latest["code"], latest["remoteCode"], latest["sharedFromRev"]), ("K001", "K008", 3))
        self.assertEqual(latest["origin_member"], author["memberId"])
        self.assertTrue(latest["peerReadOnly"])
        receive(dict(update, rev=5, state="retired", domain="architecture"))
        with self.assertRaises(Conflict):
            receive(dict(update, rev=6, domain="layout"))
        self.assertEqual(self.store.view(project)["version"], 4)

    def test_peer_edit_permission_and_author_are_not_browser_fields(self):
        p = self.project()
        author = dict(memberId="M-" + uuid4().hex, name="原作者")
        payload = shared_payload()
        with self.store._open(write=True) as db:
            self.store.receive_card(db, p, payload, author)
        cmd = request("revise", projectId=p, **ref(payload), body="负责人复核", reason="核对工况")
        with self.assertRaisesRegex(Conflict, "只读"):
            self.store.change(cmd, author_name="仅署名")
        for field in ("allow_peer_edit", "allowPeerEdit", "authorName"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.store.change(dict(cmd, **{field: True}))
        changed = self.store.change(cmd, allow_peer_edit=True, author_name="架构负责人")
        retire = request("retire", projectId=p, **ref(changed), reason="试验已更新")
        with self.assertRaisesRegex(Conflict, "只读"):
            self.store.change(retire)
        self.store.change(retire, allow_peer_edit=True, author_name="主机")
        old, revised, retired = self.store.history(p, payload["id"])
        self.assertEqual(old["remoteAuthor"], "原作者")
        for card, name in ((revised, "架构负责人"), (retired, "主机")):
            self.assertEqual((card["authorName"], card["remoteAuthor"]), (name, name))
            self.assertEqual((card["origin_member"], card["code"]), (author["memberId"], "K001"))
        self.assertEqual((revised["body"], retired["state"]), ("负责人复核", "retired"))

    def test_receive_approver_preserves_publication_identity_and_wire_contract(self):
        p = self.project()
        original = dict(memberId="M-" + uuid4().hex, name="原作者")
        approver = dict(memberId="M-" + uuid4().hex, name="架构负责人")
        payload = shared_payload()
        with self.store._open(write=True) as db:
            self.store.receive_card(db, p, payload, original)
        update = dict(payload, rev=4, code="K023", domain="architecture", body="整合工况")

        def receive(record, approved=True):
            with self.store._open(write=True) as db:
                self.store.receive_card(db, p, record, approver, allow_approver=approved)

        with self.assertRaises(Conflict):
            receive(update, False)
        for edits in (dict(rev=3), dict(rev=5), dict(library="project"), dict(authorName="冒名")):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                receive(update | edits)
        receive(update)
        receive(dict(update, rev=5, state="retired"))
        with self.assertRaises(Conflict):
            receive(dict(update, rev=6))
        old, merged, retired = self.store.history(p, payload["id"])
        self.assertEqual((merged["body"], retired["state"]), ("整合工况", "retired"))
        for card in (merged, retired):
            self.assertTrue(card["peerReadOnly"])
            for key in ("code", "remoteCode", "sharedFromRev", "origin_member"):
                self.assertEqual(card[key], old[key])
            self.assertEqual((card["remoteAuthor"], card["authorName"], card["remoteDomain"]),
                             ("架构负责人", "架构负责人", "architecture"))

    def test_approver_can_only_merge_local_cards_published_in_this_project(self):
        p, q = self.project(), self.project("实验乙")
        draft = self.capture(p, "原作者的草稿")
        local = self.edit(draft, "activate")
        member = dict(memberId="M-" + uuid4().hex, name="主机")
        payload = shared_payload(id=local["id"], rev=3, body="负责人合入修订")
        with self.store._open(write=True) as db:
            db.execute("CREATE TABLE collab_cards(project TEXT, id TEXT, PRIMARY KEY(project,id))")
            db.execute("INSERT INTO collab_cards VALUES(?,?)", (q, local["id"]))
            with self.assertRaises(Conflict):
                self.store.receive_card(db, p, payload, member, allow_approver=True)
            db.execute("INSERT INTO collab_cards VALUES(?,?)", (p, local["id"]))
            with self.assertRaises(Conflict):
                self.store.receive_card(db, p, payload, member)
            self.store.receive_card(db, p, payload, member, allow_approver=True)
        merged = self.latest(local)
        self.assertEqual((merged["code"], merged["remoteCode"], merged["sharedFromRev"]), ("K001", "K008", 1))
        self.assertEqual((merged["authorName"], merged["origin_member"]), ("主机", member["memberId"]))
        self.assertTrue(merged["peerReadOnly"])
        view, history = self.store.export_snapshot(p, self.store.view(p)["version"])
        archived, _ = export_history(view, history)
        past = archived[local["id"]]
        self.assertEqual([c["rev"] for c in past], [1, 2, 3])
        self.assertEqual((past[0]["state"], past[2]["remoteAuthor"]), ("draft", "主机"))

    def test_patch_preserves_scope_and_previous_bytes(self):
        p = self.project()
        first = self.capture(
            p,
            " \n试验 A\n",
            title="证据",
            scope="温度 25℃",
            source="实验台 #1",
            pinned=True,
            tags=["幅度", "幅度", "输入"],
            kind="evidence",
        )
        second = self.edit(first, body="试验 B\n")
        third = self.edit(second, "activate", reason="确认原始记录")
        fourth = self.edit(third, title="电源输入")
        history = CoreStore(self.root).history(p, first["id"])
        self.assertEqual([c["rev"] for c in history], [1, 2, 3, 4])
        self.assertEqual([c["state"] for c in history], ["draft", "draft", "active", "active"])
        self.assertEqual(history[0]["body"], " \n试验 A\n")
        self.assertEqual(history[0]["title"], "证据")
        self.assertEqual(history[-1]["body"], "试验 B\n")
        self.assertTrue(
            all(
                c["pinned"]
                and c["scope"] == "温度 25℃"
                and c["tags"] == ["幅度", "输入"]
                and c["source"] == "实验台 #1"
                and c["code"] == "K001"
                and c["revisions"] == 4
                for c in history
            )
        )
        self.assertTrue(all(c["stale"] for c in history[:-1]))
        self.assertEqual(self.latest(fourth), history[-1])
        self.assertEqual(len(self.store.view()["cards"]), 1)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            for statement in (
                "DELETE FROM card_revisions",
                "UPDATE card_revisions SET rev=8",
                "DELETE FROM project_goals",
                "DELETE FROM requests",
            ):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)

    def test_projects_cannot_reference_mutate_or_read_each_others_cards(self):
        p, q = self.project(), self.project("实验乙")
        a = self.capture(p, state="active")
        with self.assertRaises(Conflict):
            self.capture(q, refs=[ref(a)])
        with self.assertRaises(Conflict):
            self.store.history(q, a["id"])
        with self.assertRaises(Conflict):
            self.edit({**a, "projectId": q}, title="跨项目修改")
        self.assertEqual(self.store.view(q)["version"], 1)
        self.assertEqual(self.latest(a)["rev"], 1)

    def test_only_current_active_unbroken_references(self):
        p = self.project()
        a = self.capture(p)
        with self.assertRaises(Conflict):
            self.capture(p, refs=[ref(a)])
        a = self.edit(a, "activate")
        with self.assertRaises(Conflict):
            self.capture(p, refs=[dict(id=a["id"], rev=1)])
        with self.assertRaises(Conflict):
            self.capture(p, refs=[dict(id=a["id"], rev=999)])
        with self.assertRaises(ValueError):
            self.capture(p, refs=[ref(a), ref(a)])
        dependent = self.capture(p, refs=[ref(a)], state="active")
        self.edit(a, "retire")
        with self.assertRaises(Conflict):
            self.capture(p, refs=[ref(dependent)])
        self.assertTrue(self.latest(dependent)["stale"])

    def test_direct_and_transitive_cycles_have_no_side_effects(self):
        p = self.project()
        a = self.capture(p, state="active")
        b = self.capture(p, state="active", refs=[ref(a)])
        c = self.capture(p, state="active", refs=[ref(b)])
        snapshot = self.store.view(p)
        for parent in (a, b, c):
            with (
                self.subTest(parent=parent["code"]),
                self.assertRaisesRegex(Conflict, "循环"),
            ):
                self.edit(a, refs=[ref(parent)])
        self.assertEqual(snapshot, self.store.view(p))

    def test_counterexample_and_explicit_rebinding_through_three_levels(self):
        p = self.project()
        source = self.capture(p, "理论规则", kind="rule", state="active")
        counter = self.capture(p, "边界失效", kind="counterexample", refs=[ref(source)], state="active")
        decision = self.capture(p, "收窄范围", kind="decision", refs=[ref(counter)], state="active")
        draft = self.capture(p, kind="question", refs=[ref(decision)])
        newer = self.edit(source, scope="限定温度范围")
        self.assertFalse(self.latest(source)["stale"])
        for item in (counter, decision, draft):
            card = self.latest(item)
            self.assertTrue(card["stale"])
            self.assertIn(source["id"], " ".join(card["staleReasons"]))
            self.assertIn(source["code"], " ".join(card["staleReasons"]))
            self.assertEqual(self.store.history(p, item["id"])[-1], card)
        with self.assertRaises(Conflict):
            self.edit(counter, title="不能跳过依据核对")
        with self.assertRaises(Conflict):
            self.edit(draft, "activate")
        rechecked = self.edit(counter, refs=[ref(newer)])
        self.assertFalse(self.latest(rechecked)["stale"])
        self.assertTrue(self.latest(decision)["stale"])
        confirmed = self.edit(decision, refs=[ref(rechecked)])
        self.assertTrue(self.latest(draft)["stale"])
        updated = self.edit(draft, refs=[ref(confirmed)])
        self.assertFalse(self.latest(updated)["stale"])
        self.assertEqual(self.store.history(p, counter["id"])[0]["refs"], [ref(source)])
        self.assertEqual(self.latest(counter)["kind"], "counterexample")

    def test_retirement_propagates_across_diamond(self):
        p = self.project()
        root = self.capture(p, state="active")
        a = self.capture(p, state="active", refs=[ref(root)])
        b = self.capture(p, state="active", refs=[ref(root)])
        both = self.capture(p, kind="lesson", refs=[ref(a), ref(b)])
        ended = self.edit(root, "retire")
        self.assertEqual(self.latest(ended)["state"], "retired")
        self.assertEqual(len(self.latest(both)["staleReasons"]), 2)
        with self.assertRaises(Conflict):
            self.edit(ended, "activate")
        with self.assertRaises(Conflict):
            self.edit(ended, state="active")
        self.assertEqual(self.latest(self.edit(a, "retire"))["state"], "retired")
        self.assertFalse(self.latest(self.edit(b, refs=[]))["stale"])
        self.assertTrue(self.latest(both)["stale"])

    def test_deep_invalidations_do_not_use_the_python_recursion_limit(self):
        # In-memory graph deliberately longer than a recursive traversal permits.
        graph = {
            str(i): dict(
                id=str(i),
                state="active",
                rev=1,
                refs=[] if i == 0 else [dict(id=str(i - 1), rev=1)],
            )
            for i in range(3000)
        }
        graph["0"]["rev"] = 2
        outdated, _ = core._staleness(graph)
        self.assertEqual(len(outdated), 2999)
        self.assertIn("上游 0", outdated["2999"][0])
        self.assertLess(len(outdated["2999"][0]), 160)

    def test_worker_receipt_cannot_be_forged_or_duplicate_after_reopen(self):
        p = self.project()
        capture = request(
            "capture",
            projectId=p,
            body="候选原文",
            sourceKey="W-010/v3",
            state="active",
            origin="human",
        )
        for fake in (
            capture,
            {**capture, "action": "candidate"},
            request("capture", projectId=p, body="X", origin="worker"),
        ):
            with self.assertRaises(ValueError):
                self.store.change(fake)
        item = self.store.candidate(capture)
        first = self.latest(item)
        self.assertEqual(
            (first["state"], first["origin"], first["sourceKey"]),
            ("draft", "worker", "W-010/v3"),
        )
        activated = self.edit(item, "activate")
        self.assertEqual(self.latest(activated)["origin"], "worker")
        retry = {**capture, "requestId": uuid4().hex}
        self.assertEqual(CoreStore(self.root).candidate(retry), item)
        self.assertEqual(self.store.view(p)["version"], 3)
        self.assertEqual(len(self.store.view(p)["cards"]), 1)
        with self.assertRaises(Conflict):
            self.store.candidate({**retry, "requestId": uuid4().hex, "projectId": self.project("项目乙")})
        with self.assertRaises(ValueError):
            self.edit(activated, sourceKey="伪造来源")
        next_version = self.store.candidate({**retry, "sourceKey": "W-010/v4", "requestId": str(uuid4())})
        self.assertNotEqual(item["id"], next_version["id"])

    def test_worker_revalidation_requires_explicit_refs_reason_and_effective_basis(self):
        pid = self.project()
        old = self.store.candidate(
            request("capture", projectId=pid, body="待核", sourceKey="W-001/v1", source="原交付第 2 页")
        )
        data = request(
            "revise", projectId=pid, **ref(old), reason="核实原交付", refs=[], state="active"
        )
        before = self.store.view(pid)
        for bad in (
            {k: v for k, v in data.items() if k != "refs"},
            {k: v for k, v in data.items() if k != "reason"},
            dict(data, source=""),
            dict(data, source=" \t　"),
            dict(data, source=None),
            dict(data, reason=""),
            dict(data, reason=" \n　"),
            dict(data, refs=None),
            dict(data, refs=[ref(old)]),
            request("activate", projectId=pid, **ref(old), reason="不能冒充人工重验"),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.store.change(bad, revalidate=True)
        self.assertEqual(self.store.view(pid), before)
        answer = self.store.change(data, revalidate=True)
        self.assertEqual(CoreStore(self.root).change(data, revalidate=True), answer)
        latest = self.latest(answer)
        self.assertEqual(
            (latest["source"], latest["refs"], latest["revalidatedRev"]), ("原交付第 2 页", [], 2)
        )
        basis = self.capture(pid, state="active")
        new_data = request(
            "revise", projectId=pid, **ref(answer), refs=[ref(basis)], source="", reason="改绑"
        )
        with self.assertRaises(ValueError):
            self.store.change(dict(new_data, reason="　"), revalidate=True)
        new = self.store.change(new_data, revalidate=True)
        self.assertEqual((self.latest(new)["refs"], self.latest(new)["source"]), ([ref(basis)], ""))

    def test_uuid_aliases_are_idempotent_but_mutations_conflict(self):
        original = request("project", name="请求复验")
        created = self.store.change(original)
        duplicate = {
            **original,
            "requestId": original["requestId"].replace("-", "").upper(),
        }
        self.assertEqual(CoreStore(self.root).change(duplicate), created)
        with self.assertRaises(Conflict):
            self.store.change({**original, "name": "同号改写"})
        capture = request("capture", projectId=created["id"], body="保持原文")
        item = self.store.change(capture)
        edit = request(
            "revise",
            projectId=item["projectId"],
            **ref(item),
            reason="更新",
            body="审阅后正文",
        )
        changed = self.store.change(edit)
        self.assertEqual(self.store.change(edit), changed)
        self.assertEqual(self.store.change(capture), item)
        self.assertEqual(self.store.view()["version"], 3)
        with self.assertRaises(Conflict):
            self.store.change({**edit, "requestId": str(uuid4()), "body": "试图覆盖"})

    def test_malformed_payloads_do_not_advance_versions(self):
        p = self.project()
        card = self.capture(p)
        invalid = [
            None,
            {},
            request("unknown"),
            dict(action="project", name="X", requestId="x"),
            request("capture", projectId=p),
            request("goal", projectId=p, rev=1),
            request("revise", projectId=p, **ref(card), title="没有说明"),
            request("activate", projectId=p, id=card["id"], rev=True, reason="布尔版本"),
            request("activate", projectId=p, **ref(card), reason="核实", autoShareRefs=1),
            request("revise", projectId=p, **ref(card), reason="核实", body="调整", autoShareRefs="false"),
            request("retire", projectId=p, **ref(card), reason=" "),
            request("capture", body="缺少项目"),
        ]
        for bad in (
            dict(body=" " * 4),
            dict(body="x" * 32001),
            dict(body="\ud800"),
            dict(kind=[]),
            dict(kind="invalid"),
            dict(pinned=1),
            dict(tags="tag"),
            dict(tags=[" "]),
            dict(tags=["x"] * 25),
            dict(refs=[{"id": "broken", "rev": 1}]),
            dict(refs=[{"id": card["id"], "rev": False}]),
            dict(refs=[ref(card)] * 65),
            dict(scope="x" * 2001),
            dict(source=False),
            dict(state="retired"),
            dict(state=None),
            dict(library="other"),
            dict(library=[]),
            dict(autoShareRefs=None),
            dict(code="K001"),
            dict(stale=True),
        ):
            invalid.append({**request("capture", projectId=p, body="未提交"), **bad})
        expected = self.store.view()
        for index, candidate in enumerate(invalid):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.store.change(candidate)
        self.assertEqual(self.store.view(), expected)

    def test_invalid_ref_or_interruption_leaves_no_receipt(self):
        p = self.project()
        cmd = request("capture", projectId=p, body="重试后成功")
        original = core._dump

        def crash(value):
            if isinstance(value, dict) and value.get("ok") is True:
                raise RuntimeError("模拟提交前中断")
            return original(value)

        with (
            patch.object(core, "_dump", side_effect=crash),
            self.assertRaises(RuntimeError),
        ):
            self.store.change(cmd)
        self.assertEqual(self.store.view()["cards"], [])
        self.assertEqual(self.store.change(cmd)["code"], "K001")

    def test_multiple_instances_claim_one_request(self):
        cmd = request("project", name="多线程项目")
        stores = [CoreStore(self.root) for _ in range(6)]
        gate = threading.Barrier(len(stores))

        def run(store):
            gate.wait(timeout=5)
            return store.change(cmd)

        with ThreadPoolExecutor(len(stores)) as pool:
            results = list(pool.map(run, stores))
        self.assertTrue(all(r == results[0] for r in results))
        self.assertEqual(len(self.store.view()["projects"]), 1)

    def test_concurrent_receipts_and_stale_edits(self):
        p = self.project()
        stores = [CoreStore(self.root) for _ in range(8)]

        def capture(store):
            return store.candidate(request("capture", projectId=p, body="回复", sourceKey="receipt:v1"))

        with ThreadPoolExecutor(len(stores)) as pool:
            results = list(pool.map(capture, stores))
        self.assertTrue(all(v == results[0] for v in results))
        card = results[0]

        def revise(i):
            try:
                return stores[i].change(
                    request(
                        "revise",
                        projectId=p,
                        **ref(card),
                        reason="复核",
                        title=f"修订{i}",
                    )
                )
            except Conflict:
                return None

        with ThreadPoolExecutor(len(stores)) as pool:
            accepted = list(pool.map(revise, range(len(stores))))
        self.assertEqual(sum(bool(v) for v in accepted), 1)
        self.assertEqual(self.store.view()["version"], 3)

    def test_concurrent_card_codes_are_unique(self):
        p = self.project()

        def write(i):
            return CoreStore(self.root).change(request("capture", projectId=p, body=f"记录{i}"))

        with ThreadPoolExecutor(6) as pool:
            saved = list(pool.map(write, range(24)))
        self.assertEqual(sorted(c["code"] for c in saved), [f"K{i:03d}" for i in range(1, 25)])
        self.assertEqual(len(self.store.view()["cards"]), 24)

    def test_refuses_unrelated_or_linked_database(self):
        self.root.mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE unrelated(value TEXT)")
            db.commit()
        before = self.db.read_bytes()
        with self.assertRaises(ValueError):
            self.project()
        self.assertEqual(self.db.read_bytes(), before)
        os.link(self.db, self.folder / "linked.db")
        with self.assertRaisesRegex(ValueError, "文件类型"):
            self.store.view()


if __name__ == "__main__":
    unittest.main()
