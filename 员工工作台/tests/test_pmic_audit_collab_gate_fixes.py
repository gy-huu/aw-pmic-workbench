"""PMIC audit regressions using disposable workbench stores."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

if __package__:
    from . import test_core_collab as lan, test_core_delta as delta, test_core_retention as retention
    from . import test_pmic_kb_provenance as provenance
else:
    import test_core_collab as lan
    import test_core_delta as delta
    import test_core_retention as retention
    import test_pmic_kb_provenance as provenance

import core_collab
import core_peer as peer
import core_store
import design_gate
import model_router


class LocatorRegressions(unittest.TestCase):
    def setUp(self):
        self.p = provenance.LocalSources()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()

    def test_candidate_and_new_major_explicit_forms_replace_inherited_fields(self):
        p = self.p
        first = p.stage(localSource=p.source)
        retained = dict(designPath="/new", libCellView="L/C/layout")
        second = p.stage(**provenance.pin(first), localSource=retained)
        self.assertEqual(p.detail(second)["localSource"], retained)
        implicit = p.stage(**provenance.pin(second))
        self.assertEqual(p.detail(implicit)["localSource"], retained)
        p.approve(implicit)
        geometry = dict(p.geometry, sourceMeta=dict(designPath="/export", waveFile="new.csv"),
                        localSource=dict(designPath="/geometry", waveFile="preferred.csv"))
        major = p.stage(baseHash=implicit["sha"], geometry=geometry, localSource={"designPath": "/form"})
        self.assertEqual(p.detail(major)["localSource"], dict(designPath="/form", waveFile="preferred.csv"))
        cleared = p.stage(**provenance.pin(major), baseHash=implicit["sha"], localSource={})
        self.assertEqual(p.detail(cleared)["localSource"], {})
        self.assertEqual(p.detail(implicit)["localSource"], retained)

    def test_sandbox_service_preserves_geometry_defaults_and_explicit_blanks(self):
        p = self.p
        old = p.change("saveSandbox", sketch=provenance.proposal(localSource=p.source))
        geometry = dict(p.geometry, sourceMeta=dict(wavePath="/old", waveFile="a.csv"),
                        localSource=dict(wavePath="/preferred"))
        edit = provenance.proposal(**provenance.pin(old), geometry=geometry)
        current = p.change("stageSandbox", proposal=edit)
        self.assertEqual(current["localSource"], dict(p.source, wavePath="/preferred", waveFile="a.csv"))
        form = provenance.proposal(**provenance.pin(current), geometry=geometry,
                                   localSource=dict(wavePath=" ", verifyHint="check"))
        latest = p.change("saveSandbox", sketch=form)
        self.assertEqual(latest["localSource"], dict(verifyHint="check", waveFile="a.csv"))
        self.assertEqual(p.detail(latest)["geometry"], p.geometry)

    def test_source_fields_reject_all_unicode_control_characters_before_trimming(self):
        p = self.p
        for code in (*range(32), *range(127, 160)):
            with self.subTest(code=code), self.assertRaises(ValueError):
                p.stage(localSource=dict(wavePath=chr(code) + "data"))
        self.assertEqual(p.gate.view(p.pid), [])

    def test_required_object_and_normalized_expected_value_in_receipt_digest(self):
        p = self.p
        item = provenance.pin(p.stage(localSource=dict(waveFile="sample.csv")))
        for fields in ({}, dict(localSource=None), dict(localSource=[]), dict(localSource={}, expectedLocalSource=[])):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "请提交本机原始文件位置对象"):
                p.change("updateLocalSource", **item, **fields)
        request = dict(**item, requestId=uuid4().hex, localSource=dict(designPath="/new"))
        expected = dict(waveFile=" sample.csv ", wavePath=" ")
        saved = p.change("updateLocalSource", **request, expectedLocalSource=expected)
        self.assertEqual(p.change("updateLocalSource", **request, expectedLocalSource={"waveFile": "sample.csv"}), saved)
        with self.assertRaisesRegex(design_gate.Conflict, "同一请求编号"):
            p.change("updateLocalSource", **request, expectedLocalSource={})
        with self.assertRaisesRegex(design_gate.Conflict, "已在其他窗口更新"):
            p.change("updateLocalSource", **item, localSource={}, expectedLocalSource=expected)
        self.assertEqual(p.detail(item)["localSource"], saved["localSource"])

    def test_independent_windows_have_only_one_successful_conditional_write(self):
        p = self.p
        item, ready = p.stage(), Barrier(2)

        def update(path):
            gate = design_gate.ReviewGate(p.gate.root)
            ready.wait(timeout=5)
            try:
                return gate.update_local_source(p.pid, item["id"], 1, {"wavePath": path}, uuid4().hex,
                                                expected_local_source={})["localSource"]
            except design_gate.Conflict as error:
                self.assertIn("已在其他窗口更新", str(error))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(update, ("/one", "/two")))
        self.assertEqual(results.count(None), 1)
        self.assertIn(p.detail(item)["localSource"], results)

    def test_receipts_follow_live_locations_after_edit_clear_delete_and_project_close(self):
        p = self.p
        create, edit = uuid4().hex, uuid4().hex
        draft = provenance.proposal(localSource={"wavePath": "/original"})
        item = p.gate.save_sandbox(p.pid, draft, create)
        fields = (p.pid, item["id"], 1, {"wavePath": "/moved"}, edit)
        p.gate.update_local_source(*fields)
        self.assertEqual(p.gate.save_sandbox(p.pid, draft, create)["localSource"], fields[3])
        p.gate.update_local_source(p.pid, item["id"], 1, {}, uuid4().hex)
        self.assertEqual(p.gate.update_local_source(*fields)["localSource"], {})
        with p.gate._open() as db:
            self.assertNotRegex("\n".join(db.iterdump()), "/original|/moved")
        p.gate.update_local_source(p.pid, item["id"], 1, {"wavePath": "/deleted"}, uuid4().hex)
        p.gate.delete_sandbox(p.pid, item["id"])
        self.assertEqual(p.gate.save_sandbox(p.pid, draft, create)["localSource"], {})
        item = p.stage()
        saved = (p.pid, item["id"], 1, {"designPath": "/closed"}, uuid4().hex)
        p.gate.update_local_source(*saved)
        p.gate.delete_project(p.pid)
        self.assertEqual(p.gate.update_local_source(*saved)["localSource"], {})
        with p.gate._open() as db:
            self.assertNotRegex("\n".join(db.iterdump()), "/deleted|/closed")

    def test_legacy_receipt_redaction_is_atomic_and_restores_append_only_guard(self):
        p = self.p
        rid = uuid4().hex
        draft = provenance.proposal(localSource={"wavePath": "/legacy"})
        item = p.gate.stage_sandbox(p.pid, draft, rid)
        with p.gate._open(write=True) as db:
            db.execute("PRAGMA user_version=1")
            db.execute("DROP TRIGGER requests_UPDATE")
            db.execute("UPDATE requests SET response=?", (json.dumps(item),))
            design_gate._protect_table(db, "requests", "UPDATE")
        with self.assertRaises(design_gate.Conflict):
            p.gate.update_local_source(p.pid, item["id"], 1, {}, uuid4().hex, expected_local_source={})
        with p.gate._open() as db:
            self.assertIn("/legacy", db.execute("SELECT response FROM requests").fetchone()[0])
        p.gate.update_local_source(p.pid, item["id"], 1, {}, uuid4().hex)
        self.assertEqual(p.gate.stage_sandbox(p.pid, draft, rid)["localSource"], {})
        with p.gate._open(write=True) as db:
            self.assertNotIn("/legacy", "\n".join(db.iterdump()))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE requests SET response='{}'")


class CollaborationRegressions(unittest.TestCase):
    def setUp(self):
        self.p = lan.Replication()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()

    def test_corrupt_keyring_does_not_block_desktop_and_requires_explicit_recovery(self):
        p = self.p
        service = p.a
        vault = service.store.root / peer.KEY_FILE
        self.assertFalse(service.collab.contains_key("warm cache"))
        for blob in (b"invalid", b"x" * (peer.KEY_LIMIT + 1)):
            vault.write_bytes(blob)
            self.assertFalse(service.collab.contains_key("local"))
            self.assertTrue(service.state(p.x)["collab"]["keyringError"])
            lan.call(service, "capture", projectId=p.x, body="本机知识")
            service.operate(dict(action="saveProviderKey", provider="gemini", apiKey="FixtureLocal_key2026"))
            lan.stage(service, p.x, "本机图纸" + str(len(blob)))
            with patch.object(service.collab, "_bind", side_effect=AssertionError):
                with self.assertRaises(peer.KeyringUnavailable):
                    p.host()
            with self.assertRaises(peer.KeyringUnavailable):
                lan.call(service, "collabJoin", code="无效", name="隔离", domains=["layout"])
            with self.assertRaises(ValueError):
                lan.call(service, "collabClearCorruptKeys")
            self.assertEqual(vault.stat().st_size, len(blob))
            self.assertTrue(lan.call(service, "collabClearCorruptKeys", confirmed=True)["cleared"])
            self.assertFalse(vault.exists())
        p.join()
        with self.assertRaises(ValueError):
            lan.call(service, "collabClearCorruptKeys", confirmed=True)
        self.assertTrue(vault.is_file())
        vault.write_bytes(b"broken while running")
        with self.assertRaises(peer.KeyringUnavailable):
            p.invite()
        self.assertFalse(service.collab.snapshot(p.x)["online"])
        service.close()
        with patch.object(core_collab.Collaboration, "_bind", side_effect=AssertionError):
            p.a = p.start("A")
            status = p.a.state(p.x)["collab"]
            self.assertTrue(status["paused"] and status["issue"])
            self.assertFalse(status["online"])

    def test_draft_publication_needs_approval_but_verified_handover_survives(self):
        p = self.p
        self.assertFalse(p.b.collab.is_removed_member(p.y))
        p.join()
        private = lan.call(p.b, "capture", projectId=p.y, library="personal", body="本地草稿")
        draft = lan.call(p.b, "convertKnowledgeCard", projectId=p.y, cardId=private["id"], targetLibrary="project")
        for action, kwargs in (("activate", {}), ("revise", dict(state="active", body="擅自转现行"))):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "提案"):
                lan.call(p.b, action, projectId=p.y, **lan.pin(draft), reason="启用", shared=True, **kwargs)
        current = lan.call(p.b, "activate", projectId=p.y, **lan.pin(draft), reason="本机启用")
        with self.assertRaisesRegex(ValueError, "提案"):
            lan.call(p.b, "shareCard", projectId=p.y, **lan.pin(current))
        card = dict(lan.knowledge("现行"), **lan.pin(current), code=current["code"], state="active",
                    domain="layout", at=core_store._now(), reason="本机启用")
        client = p.client()
        for data in (card, dict(card, takeoverId="TKO-" + lan.uid())):
            self.assertEqual(client.send(peer.PUSH, p.event("card.published", data)), dict(rejected=True))
        self.assertEqual(p.a.view(p.x)["cards"], [])
        request = lan.call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")
        p.align()
        result = lan.call(p.b, "collabTakeoverDecide", projectId=p.y, id=request["id"], decision="approve")
        self.assertEqual(result["bundledCards"], 1)
        p.align()
        self.assertEqual(p.a.store.history(p.x, current["id"])[0]["rev"], 2)
        self.assertFalse(p.b.collab.is_removed_member(p.y))  # still seated with no domains
        lan.call(p.b, "collabLeave", projectId=p.y)
        lan.wait_until(lambda: p.b.collab.is_removed_member(p.y))
        self.assertFalse(p.a.collab.is_removed_member(p.x))

    def test_offline_direct_edit_forks_private_draft_and_accepts_following_events(self):
        p = self.p
        p.join(domains=["architecture"])
        first = lan.call(p.a, "capture", projectId=p.x, shared=True, state="active", body="初稿")
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        lan.call(p.b, "revise", projectId=p.y, **lan.pin(first), body="未确认修订", reason="离线")
        authoritative = lan.call(p.a, "revise", projectId=p.x, **lan.pin(first), body="主机修订", reason="核实")
        lan.call(p.a, "revise", projectId=p.x, **lan.pin(authoritative), body="下一版", reason="补充")
        lan.call(p.a, "capture", projectId=p.x, shared=True, state="active", body="后续知识")
        lan.call(p.b, "collabSync", projectId=p.y)
        seq = p.a.collab.snapshot(p.x)["lastSeq"]
        lan.wait_until(lambda: p.b.collab.snapshot(p.y)["lastSeq"] == seq)
        self.assertEqual([c["body"] for c in p.b.store.history(p.y, first["id"])], ["初稿", "主机修订", "下一版"])
        drafts = [c for c in p.b.view(p.y)["cards"] if c["state"] == "draft"]
        self.assertEqual([c["body"] for c in drafts], ["未确认修订"])
        self.assertFalse(drafts[0].get("shared"))
        self.assertNotEqual(drafts[0]["id"], first["id"])
        self.assertEqual(p.logs(p.b, p.y), p.logs(p.a, p.x))
        self.assertNotIn("未确认修订", str(p.a.view(p.x)))
        with p.b.store._open(write=True) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM card_revisions")

    def test_host_retries_unavailable_model_vault_on_authenticated_push(self):
        p = self.p
        p.join(domains=["architecture"])
        event = p.event("project.goal", dict(name="隔离项目", goal="补充目标", reason="修改"))
        client = p.client()
        with patch.object(p.a.router, "protect", side_effect=model_router.VaultUnavailable("暂时不可用")):
            self.assertEqual(client.send(peer.PUSH, event), dict(retry=True))
        self.assertIn("seq", client.send(peer.PUSH, event))
        self.assertEqual(p.logs(p.a, p.x)[-1], event)

    def test_bad_geometry_is_rejected_on_publish_and_redacted_in_history(self):
        p = self.p
        p.join()
        lan.call(p.b, "collabPause", projectId=p.y)
        for field in ("Access_Token", "RefreshToken", "API_KEY", "private_key", "clientSecret", "session_token"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                core_collab._public(dict(extension=[{field: "sensitive"}]))
        bad = lan.stage(p.a, p.x, "受限图纸", geometry=dict(lan.drawing(), extra={"client_secret": "sensitive"}))
        with self.assertRaises(ValueError):
            lan.decide(p.a, p.x, bad)
        after = p.b.collab.snapshot(p.y)["lastSeq"]
        lan.approve(p.a, p.x, "旧图纸")
        material = p.logs(p.a, p.x)[-1]
        material["payload"]["geometry"]["extra"] = {"access_token": "sensitive"}
        with p.a.store._open(write=True) as db:
            db.execute("UPDATE collab_events SET body=? WHERE event_id=?",
                       (core_store._dump(material), material["eventId"]))
        lan.call(p.a, "capture", projectId=p.x, shared=True, state="active", body="正常事件")
        result = p.client().send(f"/peer/poll?after={after}&wait=0", dict(after=after, wait=0))
        self.assertNotIn("sensitive", str(result))
        self.assertTrue(result["events"][0]["event"]["payload"]["quarantined"])
        # An older host could also return the unredacted record directly.
        result["events"][0]["event"] = material
        with p.b.collab.lock:
            p.b.collab._ingest(p.b.collab.rooms[p.y], result)
        status = p.b.collab.snapshot(p.y)
        self.assertEqual(status["lastSeq"], after + 2)
        self.assertEqual(status["conflicts"], [after + 1])
        self.assertNotIn("sensitive", str(p.logs(p.b, p.y)))
        self.assertEqual([c["body"] for c in p.b.view(p.y)["cards"]], ["正常事件"])
        self.assertFalse(p.b.reviews.gate.view(p.y))


class StorageRegressions(unittest.TestCase):
    def test_boolean_parameter_is_not_numeric_even_if_nested_value_masks_it(self):
        for before, after in ((1, True), (0, False), (True, 1), (False, 0)):
            with self.subTest(before=before, after=after):
                old, new = delta.pair()
                a, b = [item["geometry"]["schematic"]["instances"][0] for item in (old, new)]
                a.update(nf=before, params={"nf": before})
                b.update(nf=after, params={"nf": before})
                report = delta.compare(old, new)
                self.assertEqual(report["changed"], 1)
                row = report["rows"][0]
                self.assertEqual((row["before"], row["after"]), (json.dumps(before), json.dumps(after)))
                b["params"]["nf"] = after
                self.assertEqual(delta.compare(old, new)["changed"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows file handles")
    def test_missing_orphan_does_not_block_remaining_waveforms(self):
        p = retention.Retention()
        self.addCleanup(p.doCleanups)
        p.setUp()
        first, last = p.waveform(), p.waveform()
        snapshot = p.s.status(retention.ONE, referenced=set())["cleanupSnapshot"]
        size = last.stat().st_size
        first.unlink()
        args = dict(referenced=set(), snapshot=snapshot, request=uuid4().hex)
        result = p.s.cleanup_orphans(retention.ONE, **args)
        self.assertEqual(result, dict(ok=True, cleaned=1, skipped=1, releasedBytes=size))
        self.assertFalse(last.exists())
        self.assertEqual(p.s.cleanup_orphans(retention.ONE, **args), dict(result, releasedBytes=0, replayed=True))

    def test_oversized_gemini_vault_can_be_reset_but_hardlinks_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            router = model_router.Router(Path(tmp), {})
            path = router.vault_file
            blob = b"x" * (model_router.LIMITS[model_router.VAULT] + 1)
            reset = dict(provider="gemini", apiKey="FixtureLocal_key2026")
            path.write_bytes(blob)
            with self.assertRaises(ValueError):
                router._read(model_router.VAULT)
            router.clear_key("gemini")
            self.assertFalse(path.exists())
            path.write_bytes(blob)
            self.assertTrue(router.save_key(reset)["configured"])
            self.assertLessEqual(path.stat().st_size, model_router.LIMITS[model_router.VAULT])
            path.write_bytes(blob)
            os.link(path, Path(tmp) / "alias")
            with self.assertRaises(ValueError):
                router.clear_key("gemini")
            with self.assertRaises(ValueError):
                router.save_key(reset)
            self.assertEqual(path.read_bytes(), blob)


if __name__ == "__main__":
    unittest.main()
