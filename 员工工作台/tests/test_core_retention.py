"""Windows-only release tests in one fresh TemporaryDirectory per case. No user workspaces."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_retention as rt

ONE = "P-" + "0" * 32
TWO = "P-" + "1" * 32
EVIDENCE = dict(summary="合成验证完成", metrics=[dict(label="有效测点", value=101, unit="点")])
CACHE = b"synthetic expendable bytes"
KEY = b"synthetic critical proof"


class LedgerRollback(unittest.TestCase):
    def test_incomplete_append_restores_exact_previous_bytes_and_syncs(self):
        for fault in ("short", "write", "flush", "fsync", "verify"):
            with self.subTest(fault=fault), tempfile.TemporaryFile("w+b", buffering=0) as raw:
                prefix = rt._line(dict(projectId=TWO, summary="既有回执"))
                raw.write(prefix)
                stream = Mock(wraps=raw)
                if fault == "short":
                    stream.write.side_effect = lambda line: raw.write(line[:7])
                elif fault == "write":
                    stream.write.side_effect = OSError("volume full")
                elif fault == "flush":
                    stream.flush.side_effect = [OSError("flush failed"), None]
                elif fault == "verify":
                    stream.read.return_value = b"corrupt"
                with patch.object(os, "fsync", wraps=os.fsync) as sync:
                    if fault == "fsync":
                        sync.side_effect = [OSError("sync failed"), None]
                    with self.assertRaises((OSError, ValueError)):
                        rt._append(stream, dict(projectId=ONE, state="cleaned"))
                    stream.truncate.assert_called_once_with(len(prefix))
                    sync.assert_called_with(raw.fileno())
                    self.assertEqual(sync.call_count, 2 if fault in ("fsync", "verify") else 1)
                raw.seek(0)
                self.assertEqual(raw.read(), prefix)
                rt._append(raw, dict(projectId=ONE))
                raw.seek(0)
                self.assertEqual(raw.read(), prefix + rt._line(dict(projectId=ONE)))

    def test_failed_undo_after_confirmed_mark_needs_manual_review(self):
        with (
            patch.object(rt, "_mark", side_effect=[None, OSError("cannot undo")]),
            patch.object(rt, "_append", side_effect=OSError("disk full")),
        ):
            with self.assertRaisesRegex(RuntimeError, "人工确认"):
                rt._commit_release(None, [1], {})


@unittest.skipUnless(os.name == "nt", "Windows owner and delete-by-handle protocol")
class Retention(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="aw-retention-contract-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "isolated"
        self.s = rt.Scratch(self.root)

    def fixture(self, pid=ONE):
        uid = self.s.begin(pid, "临时验证")
        saved = self.s.write(uid, "verified.txt", KEY)
        self.s.write(uid, "cache-step.tmp", CACHE)
        return uid, saved

    def seal(self, uid, saved, **changes):
        kwargs = dict(outcome="succeeded", evidence=EVIDENCE, keep=[saved])
        return self.s.seal(uid, **dict(kwargs, **changes))

    def unchanged(self, uid):
        self.assertEqual((self.root / uid / "verified.txt").read_bytes(), KEY)
        self.assertEqual((self.root / uid / "cache-step.tmp").read_bytes(), CACHE)

    def waveform(self, pid=ONE, *, raw=CACHE):
        digest = sha256(raw).hexdigest()
        wave = json.dumps(dict(schema="aw.core.wave.v1", digest=digest)).encode()
        uid = self.s.begin(pid, f"波形归纳 {uuid4().hex} {digest}")
        self.s.write(uid, "cache-trace.tmp", raw)
        saved = self.s.write(uid, "waveform.json", wave)
        receipt = self.seal(uid, saved)
        self.assertEqual(receipt["state"], "sealed")
        self.assertNotIn("waveIdentity", receipt)
        return self.root / uid / "waveform.json"

    def cleanup(self, pid=ONE):
        reopened = rt.Scratch(self.root)
        plan = reopened.status(pid, referenced=set())
        return reopened.cleanup_orphans(
            pid, referenced=set(), snapshot=plan["cleanupSnapshot"], request=uuid4().hex
        )

    def test_confirmed_orphan_uses_only_ledger_objects_after_reopen(self):
        target = self.waveform()
        other = self.waveform(TWO)
        active, _ = self.fixture()
        retained, proof = self.fixture()
        self.seal(retained, proof, outcome="failed")
        ordinary, proof = self.fixture()
        self.seal(ordinary, proof)
        external = self.base / "waveform.json"
        external.write_bytes(KEY)
        size = target.stat().st_size
        with (
            patch.object(os, "scandir", side_effect=AssertionError("no scan")),
            patch.object(os, "listdir", side_effect=AssertionError("no listing")),
        ):
            before = self.s.status(ONE, referenced=set())
            self.assertNotIn("waveIdentity", json.dumps(before))
            self.assertEqual((before["orphanCount"], before["orphanBytes"]), (1, size))
            self.assertEqual(self.cleanup(), dict(ok=True, cleaned=1, skipped=0, releasedBytes=size))
            after = self.s.status(ONE, referenced=set())
            self.assertEqual((after["orphanCount"], after["cleaned"], after["sealed"]), (0, 1, 1))
            self.assertEqual(after["releasedBytes"] - before["releasedBytes"], size)
            self.assertEqual(after["releasedCount"] - before["releasedCount"], 1)
        self.assertFalse(target.parent.exists())
        self.assertTrue(other.is_file())
        self.assertEqual(external.read_bytes(), KEY)
        self.assertEqual((self.root / ordinary / "verified.txt").read_bytes(), KEY)
        self.unchanged(active)
        self.unchanged(retained)

    def test_partial_batch_replay_keeps_skipped_count_without_releasing_another_file(self):
        first, second, busy, last = [self.waveform() for _ in range(4)]
        size = first.stat().st_size + second.stat().st_size
        snapshot = self.s.status(ONE, referenced=set())["cleanupSnapshot"]
        options = dict(referenced=set(), snapshot=snapshot, request=uuid4().hex)
        with busy.open("rb"):
            result = self.s.cleanup_orphans(ONE, **options)
        self.assertEqual(result, dict(ok=True, cleaned=2, skipped=2, releasedBytes=size))
        self.assertFalse(first.exists() or second.exists())
        reopened = rt.Scratch(self.root)
        self.assertEqual(reopened.cleanup_orphans(ONE, **options), dict(result, replayed=True, releasedBytes=0))
        self.assertTrue(busy.is_file() and last.is_file())
        self.assertNotIn("cleanupSkipped", json.dumps(reopened.status(ONE)))
        with self.assertRaises(ValueError):
            reopened.cleanup_orphans(ONE, **dict(options, snapshot="0" * 64))

    def test_unregistered_neighbor_remains_even_inside_reclaimed_unit(self):
        target = self.waveform()
        foreign = target.with_name("cache-not-registered.tmp")
        foreign.write_bytes(KEY)
        self.assertEqual(self.cleanup()["cleaned"], 1)
        self.assertFalse(target.exists())
        self.assertEqual(foreign.read_bytes(), KEY)

    def test_either_digest_protects_wave_and_stale_snapshot_denies_new_units(self):
        path = self.waveform()
        original = path.read_bytes()
        before = self.s.status(ONE, referenced=set())
        for digest in (sha256(CACHE).hexdigest(), sha256(original).hexdigest()):
            plan = self.s.status(ONE, referenced={digest})
            self.assertEqual(plan["orphanCount"], 0)
            with self.assertRaises(rt.PlanChanged):
                self.s.cleanup_orphans(
                    ONE, referenced={digest}, snapshot=before["cleanupSnapshot"], request=uuid4().hex
                )
        newer = self.waveform()
        with self.assertRaises(rt.PlanChanged):
            self.s.cleanup_orphans(
                ONE, referenced=set(), snapshot=before["cleanupSnapshot"], request=uuid4().hex
            )
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(newer.read_bytes(), original)

    def test_orphan_blocked_by_hardlink_busy_owner_replacement_and_content_change(self):
        path = self.waveform()
        raw, when = path.read_bytes(), path.stat().st_mtime_ns
        with path.open("rb"):
            self.assertEqual(self.cleanup()["skipped"], 1)
        link = self.base / "alias"
        os.link(path, link)
        self.assertEqual(self.cleanup()["skipped"], 1)
        self.assertEqual(link.read_bytes(), raw)
        link.unlink()
        original = rt._owned

        def uncertain(handle):
            info = rt._Info()
            return (
                original(handle)
                and rt._info(handle, rt.ct.byref(info))
                and bool(info.attrs & 0x10 or info.size_lo != len(raw))
            )

        with patch.object(rt, "_owned", side_effect=uncertain):
            self.assertEqual(self.cleanup()["skipped"], 1)
        path.write_bytes(b"X" * len(raw))
        os.utime(path, ns=(when, when))
        self.assertEqual(self.cleanup()["skipped"], 1)
        path.rename(path.with_name("old"))
        path.write_bytes(raw)
        os.utime(path, ns=(when, when))
        self.assertEqual(self.cleanup()["skipped"], 1)
        self.assertEqual(path.read_bytes(), raw)

    def test_orphan_directory_junction_and_foreign_folder_are_never_followed(self):
        import _winapi

        path = self.waveform()
        folder = path.parent
        original = self.base / "unlisted"
        self.assertEqual(folder.resolve().parent, self.root.resolve())
        self.assertEqual(original.resolve().parent, self.base.resolve())
        folder.rename(original)
        _winapi.CreateJunction(str(original), str(folder))
        try:
            self.assertEqual(self.cleanup()["skipped"], 1)
            self.assertTrue((original / path.name).is_file())
        finally:
            if folder.lstat().st_file_attributes & 0x400:
                folder.rmdir()
        folder.mkdir()
        path.write_bytes((original / path.name).read_bytes())
        self.assertEqual(self.cleanup()["skipped"], 1)
        self.assertTrue(path.exists())

    def test_orphan_final_append_failure_rolls_back_mark_and_reports_no_bytes(self):
        path = self.waveform()
        original = rt._append

        def fail(stream, event):
            if event["state"] == "cleaned":
                raise OSError("synthetic failure")
            original(stream, event)

        with patch.object(rt, "_append", side_effect=fail):
            self.assertEqual(self.cleanup(), dict(ok=True, cleaned=0, skipped=1, releasedBytes=0))
        self.assertTrue(path.exists())
        row = self.s.status(ONE)
        self.assertEqual(row["retained"], 1)
        self.assertEqual(row["releasedBytes"], len(CACHE))
        self.assertEqual(self.cleanup()["cleaned"], 1)
        self.assertFalse(path.exists())

    def test_mark_denied_and_partial_cleanup_write_preserve_other_projects_and_allow_fresh_plan(self):
        other = self.waveform(TWO)
        prior = self.s.status(TWO, referenced=set())
        original = rt._flush

        def partial(stream, raw):
            if b'"state":"cleaned"' in raw:
                stream.write(raw[:12])
                raise OSError("volume full")
            original(stream, raw)

        for fault in (
            patch.object(rt, "_mark", side_effect=OSError("denied")),
            patch.object(rt, "_flush", side_effect=partial),
        ):
            path = self.waveform()
            with fault:
                self.assertEqual(self.cleanup(), dict(ok=True, cleaned=0, skipped=1, releasedBytes=0))
            self.assertTrue(path.is_file() and other.is_file())
            reopened = rt.Scratch(self.root)
            self.assertEqual(reopened.status(TWO, referenced=set()), prior)
            self.assertEqual(reopened.status(ONE, referenced={sha256(CACHE).hexdigest()})["orphanCount"], 0)
            plan = reopened.status(ONE, referenced=set())
            self.assertEqual(plan["orphanCount"], 1)
            self.assertNotIn("cleanupPending", str(plan))
            self.assertEqual(self.cleanup()["cleaned"], 1)
            self.assertFalse(path.exists())

    def test_failed_checkpoint_rollback_sync_stops_before_any_mark_or_fallback_write(self):
        uid, saved = self.fixture()
        ledger = self.root / rt._INDEX
        before = ledger.read_bytes()
        with (
            patch.object(rt, "_mark") as marker,
            patch.object(os, "fsync", side_effect=OSError("disk unavailable")) as sync,
            self.assertRaisesRegex(OSError, "回滚"),
        ):
            self.seal(uid, saved)
        marker.assert_not_called()
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(ledger.read_bytes(), before)
        self.unchanged(uid)
        self.assertEqual(self.seal(uid, saved)["state"], "sealed")

    def test_retry_checkpoint_cannot_substitute_new_file_identity(self):
        path = self.waveform()
        with patch.object(rt, "_mark", side_effect=OSError("denied")):
            self.assertEqual(self.cleanup()["cleaned"], 0)
        ledger = self.root / rt._INDEX
        rows = [json.loads(line) for line in ledger.read_bytes().splitlines()]
        rows[-1]["waveIdentity"]["file"][2] ^= 1
        ledger.write_bytes(b"".join(rt._line(row) for row in rows))
        with self.assertRaises(ValueError):
            self.cleanup()
        self.assertTrue(path.is_file())

    def test_unverifiable_legacy_or_tampered_project_cannot_authorize_cleanup(self):
        path = self.waveform()
        ledger = self.root / rt._INDEX
        records = [json.loads(s) for s in ledger.read_bytes().splitlines()]
        records[-1].pop("waveIdentity")
        ledger.write_bytes(b"".join(rt._line(row) for row in records))
        plan = self.s.status(ONE, referenced=set())
        self.assertEqual((plan["orphanCount"], plan["unverifiedCount"]), (0, 1))
        records[-1]["projectId"] = TWO
        ledger.write_bytes(b"".join(rt._line(row) for row in records))
        with self.assertRaises(ValueError):
            self.cleanup(TWO)
        self.assertTrue(path.exists())

    def test_read_only_status_and_no_directory_scan(self):
        with (
            patch.object(os, "scandir", side_effect=AssertionError("no scan")),
            patch.object(os, "listdir", side_effect=AssertionError("no listing")),
        ):
            self.assertEqual(self.s.status(ONE)["units"], [])
            self.assertFalse(self.root.exists())
            unopened = rt.Scratch(self.base / "not-yet-created" / "new-scratch")
            self.assertEqual(unopened.status(ONE)["units"], [])
            self.assertFalse(unopened.root.parent.exists())
            uid, saved = self.fixture()
            self.assertEqual(self.s.status(ONE)["active"], 1)
            self.seal(uid, saved)
            index = self.root / rt._INDEX
            before = index.read_bytes()
            with patch.object(rt, "_append", side_effect=AssertionError("read-only status")):
                row = rt.Scratch(self.root).status(ONE)
                self.assertEqual(row["sealed"], 1)
                self.assertEqual(row["releasedBytes"], len(CACHE))
            self.assertEqual(index.read_bytes(), before)
            self.assertNotIn(CACHE, before)
            self.assertNotIn(KEY, before)

    def test_only_explicit_reproducible_noncritical_files_are_released(self):
        uid, key = self.fixture()
        self.assertEqual(UUID(uid).version, 4)
        self.assertEqual(key, dict(name="verified.txt", size=len(KEY), sha256=sha256(KEY).hexdigest()))
        self.s.write(uid, "raw.tmp", b"ordinary")
        self.s.write(uid, "render.bin", b"regenerate", regenerable=True)
        selected = self.s.write(uid, "cache-keep.tmp", b"deliberately kept")
        unrelated = self.root / uid / "cache-unregistered.tmp"
        unrelated.write_bytes(b"unknown")
        result = self.seal(uid, key, keep=[key, selected])
        self.assertEqual(result["state"], "sealed")
        self.assertEqual(result["releasedCount"], 2)
        self.assertEqual(result["releasedBytes"], len(CACHE) + len(b"regenerate"))
        self.assertEqual(result["files"], 5)
        self.assertEqual(result["kept"], [key, selected])
        self.assertEqual(result["summary"], EVIDENCE["summary"])
        self.assertEqual(result["metrics"], EVIDENCE["metrics"])
        self.assertEqual(unrelated.read_bytes(), b"unknown")
        unit = self.root / uid
        self.assertFalse((unit / "cache-step.tmp").exists())
        self.assertFalse((unit / "render.bin").exists())
        self.assertEqual((unit / key["name"]).read_bytes(), KEY)
        self.assertEqual((unit / "raw.tmp").read_bytes(), b"ordinary")
        self.assertEqual((unit / selected["name"]).read_bytes(), b"deliberately kept")
        result["kept"].clear()
        self.assertEqual(rt.Scratch(self.root).status(ONE)["units"][0]["kept"], [key, selected])
        with self.assertRaises(ValueError):
            self.seal(uid, key)
        with self.assertRaises(ValueError):
            self.s.write(uid, "late.txt", b"too late")

    def test_failed_blocked_and_unreviewed_material_is_retained(self):
        for stage in (
            "failed",
            "blocked",
            "review",
            "pending",
            "unknown",
            "stopped",
            "succeeded-with-warning",
        ):
            uid, saved = self.fixture()
            row = self.seal(uid, saved, outcome=stage)
            self.assertEqual(row["state"], "retained")
            self.assertEqual(row["releasedCount"], 0)
            self.assertEqual(row["kept"], [saved])
            self.unchanged(uid)
            with self.assertRaises(ValueError):
                self.seal(uid, saved)
        self.assertEqual(self.s.status(ONE)["retained"], 7)

    def test_missing_malformed_or_mismatched_evidence_never_releases(self):
        for evidence in (
            None,
            {},
            {"summary": " "},
            dict(summary="x", metrics=[dict(label="bad", value=float("nan"))]),
            dict(summary="x", metrics=[dict(label="bad", value=True)]),
        ):
            uid, saved = self.fixture()
            self.assertEqual(self.seal(uid, saved, evidence=evidence)["state"], "retained")
            self.unchanged(uid)
        for case in range(6):
            uid, saved = self.fixture()
            keep = (
                None,
                [],
                [saved["name"]],
                [dict(saved, sha256="0" * 64)],
                [dict(saved, size=0)],
                [saved, saved],
            )[case]
            self.assertEqual(self.seal(uid, saved, keep=keep)["state"], "retained")
            self.unchanged(uid)
        uid, saved = self.fixture()
        blank = self.s.write(uid, "blank.txt", b"")
        self.assertEqual(self.seal(uid, saved, keep=[blank])["state"], "retained")
        self.unchanged(uid)

    def test_running_and_reopened_instances_do_not_get_cleanup_rights(self):
        uid, saved = self.fixture()
        self.assertEqual(self.seal(uid, saved, outcome="running")["state"], "active")
        obj = rt.Scratch(self.root)
        self.assertEqual(obj.status(ONE)["active"], 1)
        with self.assertRaises(ValueError):
            obj.seal(uid, outcome="succeeded", evidence=EVIDENCE, keep=[saved])
        with self.assertRaises(ValueError):
            obj.write(uid, "another.txt", b"x")
        second = obj.begin(TWO, "其他项目")
        self.assertNotEqual(second, uid)
        self.assertEqual(self.s.status(TWO)["units"][0]["id"], second)
        self.assertNotIn(second, json.dumps(self.s.status(ONE)))
        self.unchanged(uid)

    def test_unknown_root_and_preexisting_file_never_overwritten(self):
        self.root.mkdir()
        sentinel = self.root / "existing.txt"
        sentinel.write_bytes(b"do not change")
        with self.assertRaises(ValueError):
            self.s.begin(ONE, "unrelated")
        self.assertFalse((self.root / rt._INDEX).exists())
        self.assertEqual(sentinel.read_bytes(), b"do not change")
        service = rt.Scratch(self.base / "new-root")
        uid = service.begin(ONE, "fixture")
        existing = service.root / uid / "cache-foreign.tmp"
        existing.write_bytes(CACHE)
        with self.assertRaises(ValueError):
            service.write(uid, existing.name, b"another")
        self.assertEqual(existing.read_bytes(), CACHE)

    def test_names_are_flat_and_never_alias_a_previous_file(self):
        uid, saved = self.fixture()
        for name in (
            "",
            "../x",
            "sub/file",
            r"sub\file",
            "a:b",
            "NUL.txt",
            "COM1",
            "name.",
            "name ",
            ".hidden",
            "VERIFIED.TXT",
            "../" + uid,
            "/guest/work",
            "a..b",
            "x\x00x",
        ):
            with self.assertRaises(ValueError):
                self.s.write(uid, name, b"x")
        with self.assertRaises(ValueError):
            self.s.write("bad", "name.txt", b"x")
        with self.assertRaises(ValueError):
            self.s.write(uid, "x.txt", "text")
        self.unchanged(uid)
        self.assertEqual(saved["size"], len(KEY))
        with self.assertRaises(ValueError):
            rt.Scratch(Path("/home/fixture"))
        with self.assertRaises(ValueError):
            rt.Scratch(self.base / "unused" / ".." / "isolated")

    def test_different_bytes_or_same_bytes_under_new_file_id_keep_the_entire_unit(self):
        for item in ("verified.txt", "cache-step.tmp"):
            for replace in (False, True):
                uid, saved = self.fixture()
                other = self.s.write(uid, "cache-second.tmp", CACHE)
                disputed = self.root / uid / item
                previous = disputed.read_bytes()
                stamp = disputed.stat().st_mtime_ns
                if replace:
                    disputed.rename(disputed.with_suffix(".original"))
                    disputed.write_bytes(previous)
                else:
                    disputed.write_bytes(b"X" * len(previous))
                os.utime(disputed, ns=(stamp, stamp))
                self.assertEqual(self.seal(uid, saved)["state"], "retained")
                self.assertTrue(disputed.is_file())
                self.assertEqual((self.root / uid / other["name"]).read_bytes(), CACHE)
                self.assertTrue((self.root / uid / "cache-step.tmp").is_file())

    def test_hard_link_or_open_file_blocks_whole_batch(self):
        uid, saved = self.fixture()
        hard = self.base / "extra-link.tmp"
        os.link(self.root / uid / "cache-step.tmp", hard)
        self.assertEqual(self.seal(uid, saved)["state"], "retained")
        self.unchanged(uid)
        self.assertEqual(hard.read_bytes(), CACHE)
        other, confirmed = self.fixture()
        with (self.root / other / "cache-step.tmp").open("rb"):
            self.assertEqual(self.seal(other, confirmed)["state"], "retained")
        self.unchanged(other)

    def test_reparse_metadata_and_owner_uncertainty_fail_closed(self):
        uid, saved = self.fixture()
        original = rt._info

        def simulated_reparse(handle, ptr):
            ok = original(handle, ptr)
            # Simulate a directory redirect solely on the disposable unit.
            if ok and ptr._obj.index_lo == self.s._active[uid]["unit"][2]:
                ptr._obj.attrs |= 0x400
            return ok

        with patch.object(rt, "_info", side_effect=simulated_reparse):
            self.assertEqual(self.seal(uid, saved)["state"], "retained")
        self.unchanged(uid)
        other, key = self.fixture()
        with patch.object(rt, "_owned", return_value=False):
            with self.assertRaises(ValueError):
                self.seal(other, key)
        self.unchanged(other)

    def test_real_symbolic_link_if_windows_permits_creation(self):
        uid, saved = self.fixture()
        p = self.root / uid / "cache-step.tmp"
        original = p.with_suffix(".copy")
        p.rename(original)
        try:
            p.symlink_to(original)
        except OSError as exc:
            if exc.winerror == 1314:
                self.skipTest(
                    "Local Windows account cannot create symlinks. Reparse metadata tested separately."
                )
            raise
        self.assertEqual(self.seal(uid, saved)["state"], "retained")
        self.assertTrue(p.is_symlink())
        self.assertEqual(original.read_bytes(), CACHE)

    def test_real_windows_directory_junction_is_not_followed(self):
        import _winapi

        uid, saved = self.fixture()
        location = self.root / uid
        original = self.root / "test-unit-original"
        self.assertEqual(location.resolve().parent, self.root.resolve())
        self.assertEqual(original.resolve().parent, self.root.resolve())
        self.assertFalse(original.exists())
        location.rename(original)
        # Even a redirect back to the very same unit is an invalid directory chain.
        _winapi.CreateJunction(str(original), str(location))
        try:
            self.assertEqual(self.seal(uid, saved)["state"], "retained")
            self.assertEqual((original / "cache-step.tmp").read_bytes(), CACHE)
            self.assertEqual((original / "verified.txt").read_bytes(), KEY)
        finally:
            if location.lstat().st_file_attributes & 0x400:
                location.rmdir()

    def test_fault_during_creation_permanently_disables_reclamation(self):
        uid, proof = self.fixture()
        path = self.root / uid / "cache-foreign.tmp"
        path.write_bytes(b"foreign")
        with self.assertRaises(ValueError):
            self.s.write(uid, path.name, b"conflicting name")
        self.assertEqual(self.seal(uid, proof)["state"], "retained")
        self.unchanged(uid)
        self.assertEqual(path.read_bytes(), b"foreign")

    def test_rollback_when_second_mark_cannot_complete(self):
        uid, saved = self.fixture()
        self.s.write(uid, "cache-other.tmp", CACHE)
        original = rt._mark
        trace = []

        def marker(handle, remove):
            trace.append(remove)
            if len(trace) == 2:
                raise OSError("synthetic second mark failure")
            return original(handle, remove)

        with patch.object(rt, "_mark", side_effect=marker):
            self.assertEqual(self.seal(uid, saved)["state"], "retained")
        self.assertEqual(trace, [True, True, False, False])
        self.unchanged(uid)
        self.assertEqual((self.root / uid / "cache-other.tmp").read_bytes(), CACHE)

    def test_rollback_when_final_ledger_write_fails(self):
        uid, saved = self.fixture()
        original = rt._append

        def save(stream, record):
            if record.get("state") == "sealed":
                raise OSError("synthetic storage failure")
            return original(stream, record)

        with patch.object(rt, "_append", side_effect=save):
            self.assertEqual(self.seal(uid, saved)["state"], "retained")
        self.unchanged(uid)
        self.assertEqual(self.s.status(ONE)["releasedCount"], 0)
        self.assertEqual(self.s.status(ONE)["units"][0]["kept"], [saved])

    def test_scratch_has_no_effect_on_knowledge_version_or_acknowledgement(self):
        from core_store import CoreStore
        from core_context import build_context
        from uuid import uuid4

        store = CoreStore(self.base / "test-knowledge")
        pid = store.change(
            dict(action="project", name="合成测试项目", goal="核查范围", requestId=uuid4().hex)
        )["id"]
        intent = dict(
            action="capture",
            projectId=pid,
            requestId=uuid4().hex,
            title="已确认边界",
            body="只核对本轮条件",
            kind="rule",
            state="active",
        )
        receipt = store.change(intent)
        before = store.view(pid)
        context = build_context(before, task="核对输入", role="custom")
        self.assertFalse(context["blockers"])
        uid, proof = self.fixture(pid)
        self.seal(uid, proof)
        self.assertEqual(self.s.status(pid)["releasedCount"], 1)
        self.assertEqual(store.change(intent), receipt)
        self.assertEqual(before, store.view(pid))
        self.assertEqual(context, build_context(store.view(pid), task="核对输入", role="custom"))

    def test_parallel_close_commits_at_most_once_and_never_touches_second_unit(self):
        uid, saved = self.fixture()
        second, _ = self.fixture()

        def attempt(_):
            try:
                return self.seal(uid, saved)["releasedCount"]
            except ValueError:
                return 0

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 1)
        self.assertEqual(self.s.status(ONE)["releasedCount"], 1)
        self.unchanged(second)


if __name__ == "__main__":
    unittest.main(verbosity=2)
