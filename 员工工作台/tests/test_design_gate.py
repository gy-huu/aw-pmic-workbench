"""Synthetic local proposals. No account data, HTTP, EDA, VM, model or design files."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_basis
import core_review as review
import core_wave
import design_gate as gate


def rid():
    return str(uuid4())


def proposal(**updates):
    base = dict(
        title="合成方案",
        subject="TEST-A",
        baseHash="",
        summary="仅供流程验收",
        changes=[dict(name="线宽", before=2, after=3, unit="μm", why="合成验证")],
        checks=[dict(name="间距", status="unverified", detail="未接入工具")],
        geometry=dict(
            schema="aw.design.geometry.v1",
            shapes=[dict(rect=[1.0, 2, 3, 4], owner="TEST")],
        ),
        sourceJob="",
        sourceRev=0,
        sourceHash="",
        note="合成说明",
    )
    return {**base, **updates}


class DesignReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="design-review-synthetic-")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.root = self.folder / "独立材料区"
        self.project = "P-" + uuid4().hex
        fake = patch.object(gate, "_owner", return_value="a" * 64)
        fake.start()
        self.addCleanup(fake.stop)
        self.store = gate.ReviewGate(self.root)

    def stage(self, **kwargs):
        return self.store.stage(self.project, proposal(**kwargs), rid())

    def decide(self, item, decision="approve", note="仅接收材料", request=None, **options):
        return self.store.decide(
            self.project,
            item["id"],
            item["rev"],
            item["sha"],
            decision,
            note,
            request or rid(),
            **options,
        )

    def detail(self, item):
        return self.store.detail(self.project, item["id"], item["rev"])

    def counts(self):
        with closing(sqlite3.connect(self.store.db)) as db:
            return tuple(
                db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                for name in ("candidates", "accepted", "feedback")
            )

    def test_basis_and_gate_share_the_safe_integer_revision_limit(self):
        def pin(rev):
            return f"D-{'a' * 32}|{rev}|{'b' * 64}|approved"

        for rev in (1, 10**14, 2**53 - 1):
            self.assertEqual(gate._rev(rev), rev)
            self.assertEqual(core_basis.validate(pin(rev)), pin(rev))
        for rev in (0, -1, 2**53, 10**16, True, 1.5):
            with self.subTest(rev=rev), self.assertRaises(ValueError):
                gate._rev(rev)
            with self.subTest(rev=rev), self.assertRaises(ValueError):
                core_basis.validate(pin(rev))

    def test_blank_view_and_pending_geometry_are_private(self):
        self.assertEqual(self.store.view(self.project), [])
        self.assertFalse(self.root.exists())
        data = proposal()
        original = deepcopy(data)
        item = self.store.stage(self.project, data, rid())
        self.assertEqual(data, original)
        self.assertEqual((item["state"], item["rev"]), ("proposed", 1))
        self.assertTrue(item["materialOnly"])
        self.assertFalse(item["engineeringApproved"])
        self.assertEqual(self.counts(), (1, 0, 0))
        (row,) = self.store.view(self.project)
        self.assertEqual(row["id"], item["id"])
        self.assertTrue(row["hasGeometry"])
        self.assertNotIn("geometry", row)
        self.assertNotIn("aw.design.geometry", json.dumps(row))
        self.assertEqual(self.detail(item)["geometry"], data["geometry"])
        self.assertEqual({p.name for p in self.root.iterdir()}, {"design.sqlite3"})

    def test_cleanup_rechecks_geometry_and_reserves_review_ledger_against_writers(self):
        wave = dict(schema="aw.core.wave.v1", digest="7" * 64)
        item = self.stage(geometry=dict(schema="aw.design.geometry.v1", wave=wave))
        expected = {wave["digest"], gate._sha(gate._dump(wave))}
        with self.store.wave_references(self.project) as seen:
            self.assertEqual(seen, expected)
        with patch.object(
            gate, "_render", side_effect=AssertionError("unchanged preview decoded twice")
        ):
            with self.store.wave_references(self.project) as seen:
                self.assertEqual(seen, expected)
        with closing(sqlite3.connect(self.store.db, timeout=0)) as other:
            with self.store.wave_references(self.project, reserve=True) as seen:
                self.assertEqual(seen, expected)
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("BEGIN IMMEDIATE")
            with other:
                other.execute("UPDATE candidates SET geometry='null' WHERE id=?", (item["id"],))
            with (
                self.assertRaises(gate.Conflict),
                self.store.wave_references(self.project, reserve=True),
            ):
                self.fail("an unverified geometry cannot authorize cleanup")

    def test_return_resubmit_keeps_feedback_without_growing_geometry_copies(self):
        old = self.stage()
        self.decide(old, "return", "说明间距依据")
        self.assertEqual(self.counts(), (1, 0, 1))
        with self.assertRaises(gate.Conflict):
            self.decide(old)
        new = self.stage(id=old["id"], rev=1, geometry={"new": [1, 2, 3]}, summary="补充依据")
        self.assertEqual((new["id"], new["rev"]), (old["id"], 2))
        self.assertNotEqual(new["sha"], old["sha"])
        with self.assertRaises(gate.Conflict):
            self.detail(old)
        snapshot = self.detail(new)
        self.assertEqual(snapshot["geometry"], {"new": [1, 2, 3]})
        self.assertEqual(snapshot["feedback"][0]["sha"], old["sha"])
        self.assertEqual(snapshot["feedback"][0]["note"], "说明间距依据")
        with closing(sqlite3.connect(self.store.db)) as db:
            for table in ("requests", "feedback", "accepted"):
                for row in db.execute(f"SELECT * FROM {table}"):
                    self.assertNotIn("aw.design.geometry.v1", str(row))
        self.decide(new)
        self.assertEqual(self.counts(), (0, 1, 2))
        self.assertEqual([e["decision"] for e in self.detail(new)["feedback"]], ["return", "approve"])

    def test_stale_edited_or_replayed_approvals_do_not_publish(self):
        first = self.stage()
        revised = self.stage(id=first["id"], rev=1, summary="人工更新")
        for invalid in (first, {**revised, "sha": first["sha"]}, {**revised, "rev": 1}):
            with self.assertRaises(gate.Conflict):
                self.decide(invalid)
        for decision, note in (
            ("approve", " "),
            ("return", ""),
            ("signoff", "验收"),
            ("approve", "a" * 4001),
        ):
            with self.assertRaises(ValueError):
                self.decide(revised, decision, note)
        self.assertEqual(self.counts(), (1, 0, 0))
        self.decide(revised)
        with self.assertRaises(gate.Conflict):
            self.decide(revised)
        with self.assertRaises(gate.Conflict):
            self.stage(id=revised["id"], rev=revised["rev"], baseHash=revised["sha"])
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_accepted_versions_preserve_baseline_and_are_immutable(self):
        first = self.stage()
        self.decide(first)
        for change in (dict(), dict(subject="test-a"), dict(baseHash="f" * 64)):
            with self.assertRaises(gate.Conflict):
                self.stage(**change)
        second = self.stage(baseHash=first["sha"], geometry=None)
        self.assertEqual(self.detail(second)["currentHash"], first["sha"])
        self.decide(second)
        self.assertEqual(self.counts(), (0, 2, 2))
        history = gate.ReviewGate(self.root).view(self.project)
        self.assertEqual([x["id"] for x in history], [second["id"], first["id"]])
        self.assertEqual([x["isCurrent"] for x in history], [True, False])
        self.assertEqual(self.detail(first)["geometry"], proposal()["geometry"])
        self.assertIsNone(self.detail(second)["geometry"])
        with self.assertRaises(gate.Conflict):
            self.stage(baseHash=first["sha"])
        with closing(sqlite3.connect(self.store.db)) as db:
            for statement in (
                "DELETE FROM accepted",
                "UPDATE accepted SET rev=99",
                "DELETE FROM feedback",
                "DELETE FROM requests",
            ):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_approving_with_missing_failed_or_passed_checks_is_still_material_only(
        self,
    ):
        for i, status in enumerate(("passed", "failed", "unverified", None)):
            checks = [] if status is None else [dict(name="验证", status=status, detail="说明")]
            card = self.stage(subject="测试" + str(i), checks=checks)
            self.decide(card)
            got = self.detail(card)
            self.assertEqual(got["verification"], status or "unverified")
            self.assertEqual(got["state"], "approved")
            self.assertTrue(got["materialOnly"])
            self.assertFalse(got["engineeringApproved"])
            self.assertIn("仅接收", got["notice"])

    def test_source_and_project_are_checked(self):
        item = self.stage(sourceJob="W-100", sourceRev=5, sourceHash="1" * 64)
        for invalid in (False, 1, "true", None):
            with self.assertRaises(gate.Conflict):
                self.decide(item, source_ok=invalid)
        other = "P-" + uuid4().hex
        self.assertEqual(self.store.view(other), [])
        with self.assertRaises(gate.Conflict):
            self.store.detail(other, item["id"])
        with self.assertRaises(gate.Conflict):
            self.store.decide(other, item["id"], 1, item["sha"], "approve", "试验", rid())
        independent = self.store.stage(other, proposal(), rid())
        self.assertNotEqual(item["id"], independent["id"])
        with self.assertRaises(gate.Conflict):
            self.stage(id=item["id"], rev=1, subject="TEST-B")
        self.assertEqual(self.counts(), (2, 0, 0))

    def test_request_idempotency_is_durable_and_scoped(self):
        token = rid()
        item = self.store.stage(self.project, proposal(), token)
        self.assertEqual(
            self.store.stage(self.project, proposal(), token.replace("-", "").upper()),
            item,
        )
        with self.assertRaises(gate.Conflict):
            self.store.stage(self.project, proposal(geometry={"other": True}), token)
        with self.assertRaises(gate.Conflict):
            self.decide(item, request=token)
        decision = rid()
        result = self.decide(item, request=decision)
        self.store = gate.ReviewGate(self.root)
        self.assertEqual(self.decide(item, request=decision), result)
        self.assertEqual(self.store.stage(self.project, proposal(), token), item)
        with self.assertRaises(gate.Conflict):
            self.decide(item, note="更改反馈", request=decision)
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_cross_account_and_redirected_paths(self):
        item = self.stage()
        with patch.object(gate, "_owner", return_value="b" * 64):
            foreign = gate.ReviewGate(self.root)
            with self.assertRaises(ValueError):
                foreign.view(self.project)
            with self.assertRaises(ValueError):
                foreign.stage(self.project, proposal(subject="B"), rid())
        other = gate.ReviewGate(self.folder / "另一私有目录")
        self.assertEqual(other.view(self.project), [])
        self.assertEqual(self.detail(item)["state"], "proposed")
        link = self.folder / "redirect"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(self.root), str(link))
        else:
            link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            gate.ReviewGate(link / "nested").stage(self.project, proposal(), rid())
        self.assertFalse((self.root / "nested").exists())
        os.link(self.store.db, self.folder / "shadow")
        with self.assertRaises(ValueError):
            self.store.view(self.project)

    def test_extended_busy_and_locked_are_retryable(self):
        self.stage()
        for code in (261, 517, 262):
            exc = sqlite3.OperationalError()
            exc.sqlite_errorcode = code
            with self.subTest(code=code), patch.object(sqlite3, "connect", side_effect=exc):
                with self.assertRaisesRegex(gate.StorageError, "重试"):
                    self.store.view(self.project)

    @unittest.skipUnless(os.name == "nt", "Windows WAL file deletion")
    def test_transient_sidecars_retry_but_main_database_and_redirects_never_do(self):
        self.store.wal = True
        item = self.stage()
        original = Path.lstat
        transient = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0, st_ino=0, st_file_attributes=32)
        hardlink = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2, st_ino=1, st_file_attributes=32)
        redirect = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0, st_ino=0, st_file_attributes=0x400)
        for suffix, readings, error in (
            ("-wal", [transient, FileNotFoundError()], None),
            ("-shm", [transient, transient, FileNotFoundError()], None),
            ("-journal", [transient, transient, FileNotFoundError()], None),
            ("-shm", [transient] * 3, gate.StorageError),
            ("-wal", [transient] * 3, gate.StorageError),
            ("-journal", [transient] * 3, gate.StorageError),
            ("-wal", [transient, hardlink], ValueError),
            ("-wal", [hardlink], ValueError),
            ("-wal", [redirect], ValueError),
            ("", [transient], ValueError),
        ):
            path = self.store.db.with_name(self.store.db.name + suffix)
            probe = Mock(side_effect=readings)

            def inspect(entry):
                return probe() if entry == path else original(entry)

            with self.subTest(suffix=suffix, readings=readings), patch.object(Path, "lstat", inspect):
                if error is None:
                    self.assertEqual(self.detail(item)["sha"], item["sha"])
                else:
                    with self.assertRaises(error) as caught:
                        self.detail(item)
                    self.assertIs(type(caught.exception), error)
                self.assertEqual(probe.call_count, len(readings))

    def test_single_seat_lookup_and_legacy_database(self):
        item = self.stage(domain="layout")
        with patch.object(gate, "_metadata", side_effect=AssertionError("read every seat")):
            self.assertEqual(self.detail(item)["domain"], "layout")
            with self.store._open(write=True) as db:
                db.execute("DROP TABLE design_seats")
            self.assertEqual(self.detail(item)["domain"], "")

    def test_unchanged_attachment_inherits_latest_annotation_not_editor_snapshot(self):
        service = self.reviews()
        original = dict(designPath="old", waveFile="original.csv")
        latest = dict(designPath="moved", verifyHint="另一窗口已更正")
        for stage in (self.store.stage, self.store.stage_sandbox):
            with self.subTest(stage=stage.__name__):
                data = proposal(domain="layout")
                item = stage(self.project, dict(data, localSource=original), rid())
                key = item["id"]
                other = gate.ReviewGate(self.root)
                other.update_local_source(self.project, key, 1, latest, rid())
                edit = dict(data, id=key, rev=1, title="仅修订标题")
                revised = stage(self.project, edit, rid())
                self.assertEqual(revised["rev"], 2)
                self.assertEqual(service.detail(self.project, key)["localSource"], latest)

                # Re-reading unchanged evidence with old exporter defaults cannot revive deleted fields.
                other.update_local_source(self.project, key, 2, {}, rid())
                same = dict(data["geometry"], sourceMeta=original)
                stage(self.project, dict(edit, rev=2, geometry=same), rid())
                self.assertEqual(service.detail(self.project, key)["localSource"], {})
                with self.store._open() as db:
                    self.assertFalse(db.execute("SELECT 1 FROM local_sources WHERE id=?", (key,)).fetchone())

    def test_revision_checks_annotation_snapshot_and_replays_before_checking_again(self):
        latest = dict(designPath="private-moved", waveFile="latest.csv")
        edited = dict(waveFile="replacement.csv")
        wave = core_wave.summarize("time [ns],VOUT [V]\n0,0\n1,1.8\n")
        data = proposal(domain="circuit", geometry=dict(schema="aw.design.geometry.v1", wave=wave))
        service = self.reviews()

        def candidate(prop, request):
            return service.change(dict(action="stage", projectId=self.project, proposal=prop, requestId=request))

        def sandbox(prop, request):
            return self.store.stage_sandbox(self.project, gate._local_proposal(prop), request)

        for submit in (candidate, sandbox):
            with self.subTest(stage=submit.__name__):
                item = submit(data, rid())
                key = item["id"]
                service.change(dict(action="updateLocalSource", projectId=self.project, id=key,
                                    rev=1, localSource=latest, requestId=rid()))
                stale = dict(data, id=key, rev=1, localSource=edited, expectedLocalSource={})
                for change in (stale, dict(stale, localSource={}, geometry=None)):
                    with self.assertRaisesRegex(gate.Conflict, "本地源文件标注已在其他窗口更新，请刷新核对后再提交。"):
                        submit(change, rid())
                current = service.detail(self.project, key)
                self.assertEqual((current["sha"], current["rev"], current["localSource"]), (item["sha"], 1, latest))

                edit = dict(stale, expectedLocalSource=latest)
                request = rid()
                revised = submit(edit, request)
                stored = service.detail(self.project, key)
                self.assertEqual((stored["rev"], stored["localSource"]), (2, edited))
                self.assertNotIn("expectedLocalSource", stored)
                self.assertEqual(submit(edit, request), revised)
                with self.assertRaisesRegex(gate.Conflict, "同一请求编号"):
                    submit(stale, request)
                with self.store._open() as db:
                    responses = [row["response"] for row in db.execute("SELECT response FROM requests")]
                    self.assertNotIn("private-moved", "".join(responses))
                submit(dict(edit, rev=2, expectedLocalSource=edited, localSource={}), rid())
                cleared = service.detail(self.project, key)
                self.assertEqual(cleared["localSource"], {})
                self.assertEqual(cleared["geometry"], data["geometry"])

    def test_stage_rechecks_annotations_after_preflight(self):
        before, latest = {"waveFile": "a.csv"}, {"waveFile": "b.csv"}
        item = self.stage(localSource=before)
        edit = proposal(id=item["id"], rev=1, expectedLocalSource=before, localSource={})

        def preflight():
            gate.ReviewGate(self.root).update_local_source(self.project, item["id"], 1, latest, rid())

        with self.assertRaisesRegex(gate.Conflict, "本地源文件标注已在其他窗口更新"):
            self.store.stage(self.project, edit, rid(), validate=preflight)
        self.assertEqual(self.detail(item)["localSource"], latest)

    def test_replacing_or_removing_evidence_does_not_reuse_old_file_paths(self):
        service = self.reviews()
        for stage in (self.store.stage, self.store.stage_sandbox):
            with self.subTest(stage=stage.__name__):
                data = proposal(domain="layout")
                item = stage(self.project, dict(data, localSource=dict(waveFile="old.csv")), rid())
                replacement = dict(data["geometry"], shapes=[], sourceMeta=dict(geometryFile="new.json"))
                edit = dict(data, id=item["id"], rev=1, geometry=replacement)
                stage(self.project, edit, rid())
                self.assertEqual(service.detail(self.project, item["id"])["localSource"], {"geometryFile": "new.json"})
                stage(self.project, dict(edit, rev=2, geometry=None), rid())
                self.assertEqual(service.detail(self.project, item["id"])["localSource"], {})

    def test_wave_only_revision_keeps_unchanged_drawing_locators(self):
        service = self.reviews()
        drawing = dict(libCellView="TEST/REG/layout", designPath="/local/layout", geometryFile="reg.json")
        view = dict(bbox=[0, 0, 5, 5], shapes=[dict(type="rect", bbox=[1, 2, 3, 4])])
        geometry = dict(schema="aw.design.geometry.v1", schematic=view, layout=view)
        first = core_wave.summarize("time [ns],VOUT [V]\n0,0\n1,1.8\n")
        second = core_wave.summarize("time [ns],VOUT [V]\n0,0\n1,1.7\n")
        wave_source = dict(wavePath="/local/tran", simCondition="TT 25°C", waveFile="first.csv")
        for stage in (self.store.stage, self.store.stage_sandbox):
            with self.subTest(stage=stage.__name__):
                data = proposal(domain="circuit", geometry=geometry)
                item = stage(self.project, dict(data, localSource=drawing), rid())
                edit = dict(data, id=item["id"])
                for rev, (attachment, expected) in enumerate((
                    (dict(geometry, wave=first, sourceMeta=wave_source), {**drawing, **wave_source}),
                    (dict(geometry, wave=second, sourceMeta=dict(waveFile="second.csv")),
                     dict(drawing, waveFile="second.csv")),
                    (dict(geometry, wave=first), drawing),
                    (geometry, drawing),
                    (None, {}),
                ), start=1):
                    stage(self.project, dict(edit, rev=rev, geometry=attachment), rid())
                    stored = service.detail(self.project, item["id"])
                    self.assertEqual(stored["localSource"], expected, rev)
                    self.assertNotIn("sourceMeta", stored["geometry"] or {})

    def test_changed_layout_does_not_inherit_locators_when_replacing_wave(self):
        view = dict(bbox=[0, 0, 5, 5], shapes=[dict(type="rect", bbox=[1, 2, 3, 4])])
        geometry = dict(schema="aw.design.geometry.v1", schematic=view, layout=view)
        wave = core_wave.summarize("time [ns],VOUT [V]\n0,0\n1,1.8\n")
        item = self.stage(geometry=geometry, localSource=dict(designPath="/old", geometryFile="old.json"))
        replacement = dict(geometry, layout=dict(view, bbox=[0, 0, 6, 6]), wave=wave)
        changed = self.stage(id=item["id"], rev=1, geometry=replacement)
        self.assertEqual(self.detail(changed)["localSource"], {})

    def test_source_snapshot_must_be_valid_and_belong_to_a_revision(self):
        with self.assertRaises(ValueError):
            self.stage(expectedLocalSource={})
        with self.assertRaises(ValueError):
            self.stage(geometry={"layout": {"expectedLocalSource": {"designPath": "private"}}})
        item = self.stage(geometry=None)
        edit = proposal(id=item["id"], rev=1, geometry=None, localSource={})
        for bad in (None, [], {"unknown": "private"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.store.stage(self.project, dict(edit, expectedLocalSource=bad), rid())
        with self.assertRaisesRegex(ValueError, "提案内"):
            self.reviews().change(dict(action="stage", projectId=self.project, requestId=rid(),
                                       proposal=edit, expectedLocalSource={}))

    def test_sandbox_unpinned_update_is_never_last_writer_wins(self):
        data = proposal(domain="layout")
        first = self.store.stage_sandbox(self.project, data, rid())
        update = dict(data, id=first["id"], title="新草稿")
        for invalid in (update, dict(update, rev=None), dict(update, sha=None)):
            with self.assertRaises(ValueError):
                self.store.stage_sandbox(self.project, invalid, rid())

        self.store.identity = lambda _: {"domains": ["layout"]}
        request = rid()
        second = self.store.stage_sandbox(self.project, update, request)
        self.assertEqual(second["rev"], 2)
        self.assertEqual(self.store.stage_sandbox(self.project, update, request), second)
        with self.assertRaises(gate.Conflict):
            self.store.stage_sandbox(self.project, dict(update, title="另一窗口"), rid())
        for guards in (dict(sha=first["sha"]), dict(rev=1, sha=second["sha"]), dict(rev=2, sha=first["sha"])):
            with self.assertRaises(gate.Conflict):
                self.store.stage_sandbox(self.project, dict(update, **guards), rid())
            with self.assertRaises(gate.Conflict):
                self.store.delete_sandbox(self.project, first["id"], rid(), **guards)
        self.assertEqual(self.store.sandbox_detail(self.project, first["id"])["sha"], second["sha"])

    def test_sandbox_envelope_optional_fields_and_private_note(self):
        checks = [dict(name="后仿过冲", status="failed", detail="峰值超过限制")]
        data = proposal(domain="circuit", checks=checks, baseHash="a" * 64, basisSha="b" * 64, note="仅本机")
        for rev in (1, 2):
            item = self.store.stage_sandbox(self.project, data, rid())
            self.assertEqual(item["rev"], rev)
            local = self.store.sandbox_detail(self.project, item["id"])
            for field in ("baseHash", "basisSha", "checks", "note"):
                self.assertEqual(local[field], data[field])
            expected = {k: local[k] for k in gate.SKETCH_FIELDS}
            expected.update(checks=checks, baseHash=data["baseHash"] or data["basisSha"])
            self.assertEqual(self.store.sketch_envelope(self.project, item["id"]), expected)
            data.update(id=item["id"], rev=rev, sha=item["sha"], baseHash="", basisSha="c" * 64, note="本机复查")
        blank = self.store.stage_sandbox(self.project, proposal(domain="circuit", checks=[]), rid())
        self.assertEqual(tuple(self.store.sketch_envelope(self.project, blank["id"])), gate.SKETCH_FIELDS)

    def test_sandbox_compares_pinned_local_approval_only(self):
        service = self.reviews()
        first = self.decide(self.stage(parameters={"C": 20}))
        latest = self.decide(self.stage(baseHash=first["sha"], parameters={"C": 30}))
        data = proposal(domain="circuit", baseHash=first["sha"], basisSha=latest["sha"], parameters={"C": 25})
        sketch = self.store.stage_sandbox(self.project, data, rid())
        comparison = service.detail(self.project, sketch["id"])["comparison"]
        self.assertEqual(comparison["baseId"], first["id"])
        self.assertEqual(comparison["baseSha"], first["sha"])
        self.assertIn(dict(group="设计参数", name="C", before="20", after="25", unit=""), comparison["rows"])
        pending = self.stage(baseHash=latest["sha"])
        for sha in (pending["sha"], "f" * 64):
            draft = self.store.stage_sandbox(self.project, dict(data, baseHash=sha), rid())
            self.assertNotIn("comparison", service.detail(self.project, draft["id"]))
        listing = service.listing(self.project)["sandboxes"]
        self.assertEqual([row["id"] for row in listing if "comparison" in row], [sketch["id"]])

    def test_sandbox_peer_circuit_compares_parameters_and_post_layout_wave(self):
        def circuit(width, peak):
            wave = core_wave.summarize(f"time [ns],VOUT [V]\n0,0\n1,{peak}\n2,1.8\n")
            geometry = review.geometry_check(dict(schema="aw.design.geometry.v1", wave=wave))
            return proposal(domain="circuit", parameters=[dict(name="W", value=width, unit="um")],
                            geometry=geometry, checks=[dict(name="后仿", status="passed", detail="合成波形")])

        service = self.reviews()
        pid = "P-" + uuid4().hex
        peer = dict(memberId="M-" + uuid4().hex, name="电路同事", domains=["circuit"], projectId=pid)
        remote = gate.ReviewGate(self.folder / "peer")
        remote.identity = lambda _: peer
        item = remote.stage(pid, circuit(3, 2.1), rid())
        pin = pid, item["id"], item["rev"], item["sha"]
        remote.decide(*pin, "approve", "允许交接", rid(), shared=True)
        self.store.receive(self.project, remote.publication(*pin), peer)
        self.assertEqual(self.store.detail(self.project, item["id"])["origin"], "peer")
        draft = self.store.stage_sandbox(self.project, dict(circuit(5, 1.9), basisSha=item["sha"]), rid())

        detail = service.detail(self.project, draft["id"])
        self.assertEqual((detail["major"], detail["sha"], detail["baseHash"]), (0, draft["sha"], ""))
        comparison = detail["comparison"]
        self.assertEqual((comparison["baseId"], comparison["baseSha"]), (item["id"], item["sha"]))
        self.assertIn(dict(group="设计参数", name="W", before="3", after="5", unit="um"), comparison["rows"])
        self.assertIn(dict(group="波形", name="VOUT · 最大值", before="2.1", after="1.9", unit="V"), comparison["rows"])
        (listed,) = service.listing(self.project)["sandboxes"]
        self.assertNotIn("geometry", listed)
        self.assertEqual(listed["comparison"], comparison)

    def test_malformed_fields_and_path_injection(self):
        for invalid in (
            dict(subject="../other"),
            dict(subject="C:\\test"),
            dict(subject="..／evil"),
            dict(title=" "),
            dict(summary="\0"),
            dict(baseHash="bad"),
            dict(id="D-" + uuid4().hex),
            dict(sourceHash="1" * 64),
            dict(sourceRev=True),
            dict(sourceJob="W-01"),
            dict(sourceJob="external", sourceRev=1, sourceHash="1" * 64),
            dict(state="approved"),
            dict(materialOnly=False),
            dict(checks=[{"name": "A", "status": "verified", "detail": ""}]),
            dict(geometry=[1, 2]),
            dict(geometry={"x": float("nan")}),
            dict(geometry={"x": {1, 2}}),
            dict(geometry={1: "bad"}),
            dict(geometry={"size": 2**54}),
            dict(changes=[{"name": "A", "before": True, "after": 2, "unit": "", "why": "test"}]),
        ):
            with self.subTest(fields=list(invalid)), self.assertRaises(ValueError):
                self.stage(**invalid)
        cyclic = {}
        cyclic["self"] = cyclic
        with self.assertRaises(ValueError):
            self.stage(geometry=cyclic)
        with patch.object(gate, "_LIMIT", 100), self.assertRaises(ValueError):
            self.stage(geometry={"points": [1] * 103})
        for project in ("../other", "P-../../a", "C:\\demo", False):
            with self.assertRaises(ValueError):
                self.store.stage(project, proposal(), rid())
        with self.assertRaises(ValueError):
            self.store.stage(self.project, proposal(), "bad")
        self.assertFalse(self.store.db.exists())

    def test_interrupted_publish_is_all_or_nothing(self):
        item = self.stage()
        token = rid()
        with patch.object(gate, "_answer", side_effect=RuntimeError("fixture crash")):
            with self.assertRaises(RuntimeError):
                self.decide(item, request=token)
        self.assertEqual(self.counts(), (1, 0, 0))
        self.assertEqual(self.detail(item)["feedback"], [])
        self.decide(item, request=token)
        self.assertEqual(self.counts(), (0, 1, 1))

    def reviews(self):
        core = SimpleNamespace(
            store=SimpleNamespace(root=self.root, view=lambda pid: {"project": {"id": pid}}),
            desk=SimpleNamespace(lock=threading.RLock()),
            record_decision=Mock(),
        )
        with patch.object(review.core_retention, "Scratch"):
            return review.Reviews(core)

    def test_startup_recovers_both_sides_of_interrupted_pairs_across_projects(self):
        service = self.reviews()
        first = self.stage()
        self.decide(first)
        folder = self.root / "projects" / self.project / first["id"]
        publish = review._publish_new

        def crash(path, raw):
            if path.name == "index.html":
                raise SystemExit
            publish(path, raw)

        with patch.object(review, "_publish_new", crash), self.assertRaises(SystemExit):
            service.recover_archives()
        before = (folder / "material.json").read_bytes()
        self.assertFalse((folder / "index.html").exists())
        second = self.stage(baseHash=first["sha"])
        self.decide(second)
        other = "P-" + uuid4().hex
        third = self.store.stage(other, proposal(), rid())
        self.store.decide(other, third["id"], 1, third["sha"], "approve", "接收", rid())
        with patch.object(gate, "_metadata", side_effect=AssertionError("full project scan")):
            restarted = self.reviews()
        self.assertEqual(restarted.archive_warnings, [])
        self.assertEqual((folder / "material.json").read_bytes(), before)
        self.assertIn(first["sha"].encode(), (folder / "index.html").read_bytes())
        self.assertFalse(self.detail(first)["isCurrent"])
        self.assertEqual(len(list(self.root.glob("projects/*/*/index.html"))), 3)
        other_folder = self.root / "projects" / other / third["id"]
        page = (other_folder / "index.html").read_bytes()
        (other_folder / "material.json").unlink()
        (folder / "material.json").write_bytes(b"mismatch")
        (folder / "index.html").unlink()
        self.assertEqual(len(restarted.recover_archives()), 1)
        self.assertEqual((folder / "material.json").read_bytes(), b"mismatch")
        self.assertFalse((folder / "index.html").exists())
        self.assertEqual((other_folder / "index.html").read_bytes(), page)
        self.assertEqual(json.loads((other_folder / "material.json").read_bytes())["sha"], third["sha"])
        with patch.object(review, "_publish_new", side_effect=AssertionError("rewritten")):
            self.assertEqual(len(restarted.recover_archives()), 1)
        restarted.core.record_decision.assert_not_called()
        self.assertEqual(self.counts(), (0, 3, 3))

    def test_archive_retry_is_bounded_and_only_for_sharing_violations(self):
        item = self.stage()
        self.decide(item)
        original = review._publish_new
        attempts = {}

        def busy(path, raw):
            count = attempts[path.name] = attempts.get(path.name, 0) + 1
            if count < 3:
                exc = OSError()
                exc.winerror = 32
                raise exc
            original(path, raw)

        with patch.object(review, "_publish_new", busy), patch.object(review.time, "sleep") as sleep:
            service = self.reviews()
            self.assertEqual(service.archive_warnings, [])
            self.assertEqual(attempts, {"material.json": 3, "index.html": 3})
            self.assertEqual(sleep.call_args_list, [call(0.04), call(0.12)] * 2)
        for code, count in ((5, 1), (32, 3)):
            exc = OSError()
            exc.winerror = code
            with patch.object(review, "_check_archive", side_effect=exc) as read, patch.object(review.time, "sleep"):
                self.assertEqual(len(service.recover_archives()), 1)
                self.assertEqual(read.call_count, count)
        with patch.object(gate.ReviewGate, "accepted_pins", side_effect=gate.StorageError("busy")):
            self.assertTrue(self.reviews().archive_warnings)

    def test_concurrent_mismatching_archive_blocks_companion_creation(self):
        item = self.stage()
        self.decide(item)
        publish = review._publish_new

        def race(path, raw):
            path.write_bytes(b"concurrent content")
            publish(path, raw)

        with patch.object(review, "_publish_new", race):
            self.assertEqual(len(self.reviews().archive_warnings), 1)
        folder = self.root / "projects" / self.project / item["id"]
        self.assertEqual((folder / "material.json").read_bytes(), b"concurrent content")
        self.assertFalse((folder / "index.html").exists())

    def test_replay_uses_durable_receipt_before_live_source_and_authority_checks(self):
        service = self.reviews()
        stage = dict(action="stage", requestId=rid(), projectId=self.project, proposal=proposal(geometry=None))
        item = service.change(stage)
        decision = dict(action="decide", requestId=rid(), projectId=self.project, id=item["id"],
                        rev=1, sha=item["sha"], decision="approve", note="审批", confirmed=True, ackUnknown=True)
        response = service.change(decision)
        self.assertIn("artifact", response)
        with (
            patch.object(service, "_valid", side_effect=AssertionError("source changed")),
            patch.object(service.gate, "identity", side_effect=AssertionError("seat changed")),
        ):
            self.assertEqual(service.change(stage), item)
            self.assertEqual(service.change(decision), response)
            with self.assertRaisesRegex(gate.Conflict, "同一请求编号"):
                service.change(dict(decision, note="不同反馈"))
        self.assertEqual(self.counts(), (0, 1, 1))

    def test_geometry_or_summary_tampering_blocks_publication(self):
        for column in ("geometry", "material", "subject"):
            item = self.stage(subject="TEST-" + column)
            with closing(sqlite3.connect(self.store.db)) as db:
                if column == "material":
                    data = proposal()
                    data["summary"] = "forged"
                    payload = json.dumps(data)
                elif column == "subject":
                    payload = "other-logical-material"
                else:
                    payload = '{"x":1}'
                db.execute(
                    f"UPDATE candidates SET {column}=? WHERE id=?",
                    (payload, item["id"]),
                )
                db.commit()
            with self.assertRaises(gate.Conflict):
                self.decide(item)
        self.assertEqual(self.counts(), (3, 0, 0))

    def test_concurrent_submit_and_review_single_winner(self):
        def race(operations):
            start = threading.Barrier(len(operations))

            def run(operation):
                start.wait(timeout=5)
                try:
                    return operation()
                except gate.Conflict:
                    return None

            with ThreadPoolExecutor(len(operations)) as pool:
                result = list(pool.map(run, operations))
            self.assertEqual(sum(v is not None for v in result), 1)
            return next(v for v in result if v is not None)

        first = race(
            [lambda: gate.ReviewGate(self.root).stage(self.project, proposal(), rid()) for _ in range(5)]
        )
        winner = race(
            [
                lambda: self.decide(first),
                lambda: self.stage(id=first["id"], rev=1, title="另一稿"),
            ]
        )
        self.assertIn(self.counts(), [(0, 1, 1), (1, 0, 0)])
        (current,) = self.store.view(self.project)
        self.assertEqual((current["sha"], current["state"]), (winner["sha"], winner["state"]))


if __name__ == "__main__":
    unittest.main()
