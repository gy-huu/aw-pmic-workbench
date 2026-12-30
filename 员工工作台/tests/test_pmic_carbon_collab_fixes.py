"""Carbon audit regressions. Real loopback rooms and disposable stores only."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import test_core_collab as lan
else:
    import test_core_collab as lan

import core_collab
import core_export
import core_peer as peer
import core_store
import knowledge


class CollaborationFixes(unittest.TestCase):
    def setUp(self):
        self.p = lan.Replication()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()

    def pending(self):
        with self.p.b.store._open() as db:
            return [json.loads(body) for (body,) in db.execute(
                "SELECT body FROM collab_outbox WHERE project=? ORDER BY rowid", (self.p.y,)
            )]

    def local_rows(self):
        with self.p.b.store._open() as db:
            return [tuple(row) for row in db.execute(
                "SELECT local_source,revalidated FROM collab_outbox_local WHERE project=?", (self.p.y,)
            )]

    def poll_paused_replica(self):
        p = self.p
        seq = p.b.collab.snapshot(p.y)["lastSeq"]
        batch = p.client().send(f"/peer/poll?after={seq}&wait=0", dict(after=seq, wait=0))
        with p.b.collab.lock:
            p.b.collab._ingest(p.b.collab.rooms[p.y], batch)
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))

    def test_author_can_revise_twice_and_retire_before_sync(self):
        p = self.p
        p.join()
        card = lan.call(p.b, "capture", projectId=p.y, body="原版", state="active", shared=True)
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        version = p.b.view(p.y)["version"]
        for action, fields in (("revise", dict(body="第一次修订")), ("revise", dict(body="第二次修订")), ("retire", {})):
            card = lan.call(p.b, action, projectId=p.y, **lan.pin(card), reason="复核", **fields)
            self.assertFalse(card.get("pending"))
        local = p.b.store.history(p.y, card["id"])
        self.assertEqual([(c["rev"], c["state"]) for c in local],
                         [(1, "active"), (2, "active"), (3, "active"), (4, "retired")])
        self.assertEqual(p.b.view(p.y)["version"], version + 3)
        self.assertEqual([e["payload"]["rev"] for e in self.pending()], [2, 3, 4])
        lan.call(p.b, "collabSync", projectId=p.y)
        p.align()
        self.assertEqual(p.b.store.history(p.y, card["id"]), local)
        self.assertEqual(p.b.view(p.y)["version"], version + 3)
        self.assertEqual(p.a.store.history(p.x, card["id"])[-1]["state"], "retired")
        lan.dump_archive(p.b, p.y)

    def test_architect_peer_revision_and_retirement_wait_for_exact_echo(self):
        p = self.p
        p.join(domains=["architecture"])
        card = lan.call(p.a, "capture", projectId=p.x, body="原结论", state="active", shared=True)
        p.align()
        for op, fields in (("revise", dict(body="新结论", source="本机记录")), ("retire", {})):
            lan.call(p.b, "collabPause", projectId=p.y)
            version = p.b.view(p.y)["version"]
            edit = dict(action=op, projectId=p.y, requestId=lan.uid(), **lan.pin(card), reason="复核", **fields)
            receipt = p.b.operate(edit)
            self.assertTrue(receipt.get("pending"))
            self.assertEqual(p.b.operate(edit), receipt)
            self.assertEqual(p.b.view(p.y)["version"], version)
            self.assertEqual(p.b.store.history(p.y, card["id"])[-1]["rev"], card["rev"])
            with self.assertRaisesRegex(core_store.Conflict, "等待主机确认"):
                p.b.operate(dict(edit, requestId=lan.uid()))
            self.assertEqual(len(self.pending()), 1)
            self.assertEqual(self.local_rows(), [("本机记录", 0)])
            lan.call(p.b, "collabSync", projectId=p.y)
            p.align()
            card = p.b.store.history(p.y, card["id"])[-1]
            self.assertEqual((card["rev"], card["body"]), (receipt["rev"], "新结论"))
            self.assertEqual(card["state"], "retired" if op == "retire" else "active")
            self.assertTrue(card["peerReadOnly"])
            self.assertTrue(card["shared"])
            self.assertEqual(card["sharedFromRev"], 1)
            self.assertEqual(p.b.view(p.y)["version"], version + 1)
            self.assertEqual(self.local_rows(), [])
            self.assertEqual(self.pending(), [])
            self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))
        lan.dump_archive(p.b, p.y)

    def test_mismatched_echo_preserves_optimistic_revision_and_private_source(self):
        p = self.p
        p.join()
        card = lan.call(p.b, "capture", projectId=p.y, state="active", shared=True, body="原结论")
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        source = "/home/example/local-reference"
        edit = lan.call(p.b, "revise", projectId=p.y, **lan.pin(card), source=source, body="复核结论", reason="换版")
        self.assertFalse(edit.get("pending"))
        local = p.b.store.history(p.y, card["id"])[-1]
        self.assertEqual((local["rev"], local["source"]), (2, source))
        self.assertFalse(local.get("peerReadOnly"))
        event, = self.pending()
        self.assertEqual(event["payload"]["source"], "")
        seq = p.b.collab.snapshot(p.y)["lastSeq"]
        changed = dict(event, payload=dict(event["payload"], body="与待发版本不同"))
        with p.b.collab.lock, self.assertRaisesRegex(core_store.Conflict, "返回的本机事件不匹配"):
            p.b.collab._ingest(p.b.collab.rooms[p.y], dict(events=[dict(seq=seq + 1, event=changed)], online=[]))
        self.assertEqual(p.b.collab.snapshot(p.y)["lastSeq"], seq)
        self.assertEqual(self.local_rows(), [])
        self.assertEqual(p.b.store.history(p.y, card["id"])[-1], local)
        self.assertEqual(self.pending(), [event])
        self.assertIn("seq", p.client().send(peer.PUSH, event))
        self.poll_paused_replica()
        self.assertEqual(self.local_rows(), [])
        self.assertEqual(p.b.store.history(p.y, card["id"])[-1], local)
        self.assertNotIn(source, str(p.logs(p.a, p.x)))
        lan.dump_archive(p.b, p.y)

    def test_worker_revalidation_is_durable_but_local_only(self):
        p = self.p
        p.join(domains=["architecture", "layout"])
        upstream = lan.call(p.a, "capture", projectId=p.x, body="原依据", state="active", shared=True)
        p.align()
        key, source = "review|local-worker-receipt", "只在本机保留的重验依据"
        draft = p.b.store.candidate(dict(projectId=p.y, requestId=lan.uid(), sourceKey=key, body="待核结论",
                                         source="初始来源", refs=[lan.pin(upstream)]))
        active = lan.call(p.b, "activate", projectId=p.y, **lan.pin(draft), reason="复核启用", shared=True)
        p.align()
        lan.call(p.a, "revise", projectId=p.x, **lan.pin(upstream), reason="换版", body="新依据")
        p.align()
        self.assertTrue(next(c for c in p.b.view(p.y)["cards"] if c["id"] == draft["id"])["stale"])
        lan.call(p.b, "collabPause", projectId=p.y)
        edit = lan.call(p.b, "revise", projectId=p.y, **lan.pin(active), refs=[], source=source, reason="重验")
        self.assertFalse(edit.get("pending"))
        local = p.b.store.history(p.y, draft["id"])[-1]
        self.assertEqual((local["rev"], local["source"], local["revalidatedRev"]), (3, source, 3))
        self.assertFalse(local.get("peerReadOnly"))
        self.assertEqual(self.local_rows(), [])
        event, = self.pending()
        self.assertEqual(event["payload"]["source"], "")
        for private in (source, key, "local_source", "revalidated"):
            self.assertNotIn(private, str(event))
        p.b.close()
        p.b = p.start("B")
        p.align()
        self.assertFalse(next(c for c in p.b.view(p.y)["cards"] if c["id"] == draft["id"])["stale"])
        head = p.b.store.history(p.y, draft["id"])[-1]
        self.assertEqual(head, local)
        self.assertEqual(self.local_rows(), [])
        lan.call(p.b, "revise", projectId=p.y, **lan.pin(edit), body="补全结论", reason="补充")
        p.align()
        for row in p.b.store.history(p.y, draft["id"])[-2:]:
            self.assertEqual((row["origin"], row["sourceKey"], row["source"]), ("worker", key, source))
            self.assertEqual((row["sharedFromRev"], row["revalidatedRev"]), (2, 3))
            self.assertFalse(row.get("peerReadOnly") or row.get("localThroughRev"))
        for private in (source, key, "revalidatedRev"):
            self.assertNotIn(private, str(p.logs(p.a, p.x)))
        remote = p.a.store.history(p.x, draft["id"])[-1]
        self.assertEqual((remote["source"], remote["sourceKey"]), ("", ""))
        self.assertNotIn("revalidatedRev", remote)
        lan.dump_archive(p.b, p.y)

    def test_author_and_peer_edits_survive_later_loss_of_approval_role(self):
        p = self.p
        p.join(domains=["layout", "architecture"])
        own = lan.call(p.b, "capture", projectId=p.y, body="本人维护", state="active", shared=True)
        other = lan.call(p.a, "capture", projectId=p.x, body="他人维护", state="active", shared=True)
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        version = p.b.view(p.y)["version"]
        private = "/home/example/author"
        for card, source in ((own, private), (other, "核对记录")):
            edit = lan.call(p.b, "revise", projectId=p.y, **lan.pin(card), body="已核实", source=source, reason="补充")
            self.assertEqual(bool(edit.get("pending")), card is other)
            head = p.b.store.history(p.y, card["id"])[-1]
            self.assertEqual(head["rev"], 1 if card is other else 2)
        self.assertEqual(p.b.view(p.y)["version"], version + 1)
        self.assertEqual(self.local_rows(), [("核对记录", 0)])
        client = p.client()
        for event in self.pending():
            self.assertIn("seq", client.send(peer.PUSH, event))
        lan.call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="architecture")
        # Model the seat snapshot arriving ahead of the two accepted log entries.
        with p.a.store._open() as host, p.b.store._open(write=True) as db:
            roster = host.execute("SELECT roster FROM collab_rooms WHERE project=?", (p.x,)).fetchone()[0]
            db.execute("UPDATE collab_rooms SET roster=? WHERE project=?", (roster, p.y))
        self.assertFalse(p.b.collab.approver_identity(p.y))
        self.poll_paused_replica()
        for card, source in ((own, private), (other, "核对记录")):
            head = p.b.store.history(p.y, card["id"])[-1]
            self.assertEqual((head["rev"], head["body"], head["source"]), (2, "已核实", source))
            self.assertEqual(bool(head.get("peerReadOnly")), card is other)
        self.assertEqual(p.b.view(p.y)["version"], version + 2)
        self.assertNotIn(private, str(p.logs(p.a, p.x)))
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.local_rows(), [])
        lan.dump_archive(p.b, p.y)
        with self.assertRaisesRegex(core_store.Conflict, "只读"):
            lan.call(p.b, "retire", projectId=p.y, id=other["id"], rev=2, reason="不可越权")

    def test_legacy_pending_edit_uses_wire_source_after_schema_upgrade(self):
        p = self.p
        p.join(domains=["architecture"])
        card = lan.call(p.b, "capture", projectId=p.y, body="原版", state="active", shared=True)
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        # Legacy clients deferred even the author's own edit. Keep only its wire event.
        with p.b.store._open(write=True) as db:
            db.execute("SAVEPOINT legacy_edit")
            p.b.store.change(dict(action="revise", projectId=p.y, requestId=lan.uid(), **lan.pin(card),
                                  source="旧版来源", reason="补充"), _db=db)
            event = db.execute("SELECT body FROM collab_outbox WHERE project=?", (p.y,)).fetchone()[0]
            db.execute("ROLLBACK TO legacy_edit")
            db.execute("RELEASE legacy_edit")
            core_collab._enqueue(db, p.y, json.loads(event))
        self.assertEqual(p.b.store.history(p.y, card["id"])[-1]["rev"], 1)
        p.b.close()
        # Simulate a pending publication saved before the local metadata table existed.
        with p.b.store._open(write=True) as db:
            db.execute("DROP TRIGGER IF EXISTS collab_outbox_blocked")
            db.execute("DROP TABLE IF EXISTS collab_outbox_local")
        p.b = p.start("B")
        p.align()
        head = p.b.store.history(p.y, card["id"])[-1]
        self.assertEqual((head["rev"], head["source"]), (2, "旧版来源"))
        self.assertFalse(head.get("peerReadOnly"))
        self.assertEqual(self.local_rows(), [])

    def test_author_offline_tail_forks_drafts_and_rewinds_downstream_history(self):
        p = self.p
        p.join(domains=["layout"])
        card = lan.call(p.b, "capture", projectId=p.y, body="原版", state="active", shared=True)
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        version = p.b.view(p.y)["version"]
        second = lan.call(p.b, "revise", projectId=p.y, **lan.pin(card), body="离线第一版", reason="修订")
        child = lan.call(p.b, "capture", projectId=p.y, body="下游", state="active", refs=[lan.pin(second)])
        third = lan.call(p.b, "revise", projectId=p.y, **lan.pin(second), body="离线第二版", reason="补充")
        lan.call(p.b, "revise", projectId=p.y, **lan.pin(child), refs=[lan.pin(third)], reason="更新依据")
        self.assertFalse(second.get("pending") or third.get("pending"))
        self.assertEqual([c["rev"] for c in p.b.store.history(p.y, card["id"])], [1, 2, 3])
        self.assertEqual(p.b.store.history(p.y, child["id"])[-1]["refs"], [lan.pin(third)])
        self.assertEqual(self.local_rows(), [])
        lan.call(p.a, "revise", projectId=p.x, **lan.pin(card), body="主机确认", reason="主机复核")
        lan.call(p.b, "collabSync", projectId=p.y)
        seq = p.a.collab.snapshot(p.x)["lastSeq"]
        lan.wait_until(lambda: p.b.collab.snapshot(p.y)["lastSeq"] == seq)
        view = p.b.view(p.y)
        self.assertEqual(view["version"], version + 5)
        drafts = [c for c in view["cards"] if c["state"] == "draft"]
        self.assertCountEqual([c["body"] for c in drafts], ["离线第一版", "离线第二版"])
        self.assertTrue(all(not c.get("shared") and not c["refs"] for c in drafts))
        self.assertEqual([c["body"] for c in p.b.store.history(p.y, card["id"])], ["原版", "主机确认"])
        downstream = next(c for c in view["cards"] if c["id"] == child["id"])
        self.assertEqual(downstream["refs"], [lan.pin(card)])
        self.assertTrue(downstream["stale"])
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))
        self.assertEqual(p.b.collab.snapshot(p.y)["blocked"], 2)
        archive, _ = lan.dump_archive(p.b, p.y)
        self.assertEqual([c["refs"] for c in archive["history"][child["id"]]], [[lan.pin(card)]] * 2)
        with p.b.store._open(write=True) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append only"):
                db.execute("UPDATE card_revisions SET refs=refs WHERE project_id=?", (p.y,))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append only"):
                db.execute("DELETE FROM card_revisions WHERE project_id=?", (p.y,))

    def test_rewind_blocks_only_pending_publications_using_losing_revisions(self):
        p = self.p
        p.join()
        card, known = [lan.call(p.b, "capture", projectId=p.y, body=body, state="active", shared=True)
                       for body in ("依据", "已共享下游")]
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        safe = lan.call(p.b, "capture", projectId=p.y, body="已确认依据", state="active", shared=True,
                        refs=[lan.pin(card)])
        edit = lan.call(p.b, "revise", projectId=p.y, **lan.pin(card), body="离线依据", reason="修订")
        child = lan.call(p.b, "capture", projectId=p.y, body="待共享下游", state="active", shared=True,
                         refs=[lan.pin(known), lan.pin(edit)])
        lan.call(p.b, "revise", projectId=p.y, **lan.pin(known), refs=[lan.pin(edit)], reason="更新依据")
        with p.b.store._open(write=True) as db:
            db.execute("UPDATE collab_outbox SET attempted=1 WHERE project=? AND json_extract(body,'$.payload.id')=?",
                       (p.y, child["id"]))
        lan.call(p.a, "revise", projectId=p.x, **lan.pin(card), body="主机依据", reason="主机复核")
        self.poll_paused_replica()  # Inspect pending work before the push lane can run.
        with p.b.store._open() as db:
            rows = db.execute(
                """SELECT json_extract(body,'$.payload.id'),state,attempted FROM collab_outbox
                   WHERE project=? ORDER BY rowid""", (p.y,)
            )
            self.assertEqual([tuple(row) for row in rows], [
                (safe["id"], "pending", 0), (card["id"], "blocked", 0),
                (child["id"], "blocked", 0), (known["id"], "blocked", 0),
            ])
        heads = {c["id"]: c for c in p.b.view(p.y)["cards"]}
        self.assertEqual(heads[child["id"]]["refs"], [lan.pin(known), lan.pin(card)])
        self.assertFalse(heads[child["id"]].get("shared"))
        self.assertTrue(heads[known["id"]]["shared"])
        self.assertEqual(heads[known["id"]]["refs"], [lan.pin(card)])
        self.assertTrue(heads[safe["id"]]["shared"])
        lan.dump_archive(p.b, p.y)

    def test_architect_losing_peer_edit_forks_one_private_draft(self):
        p = self.p
        p.join(domains=["architecture"])
        card = lan.call(p.a, "capture", projectId=p.x, body="原版", state="active", shared=True)
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        edit = lan.call(p.b, "revise", projectId=p.y, **lan.pin(card), body="待确认修订", reason="复核")
        self.assertTrue(edit["pending"])
        self.assertEqual(p.b.store.history(p.y, card["id"])[-1]["rev"], 1)
        lan.call(p.a, "revise", projectId=p.x, **lan.pin(card), body="主机确认", reason="主机复核")
        self.poll_paused_replica()
        head = p.b.store.history(p.y, card["id"])[-1]
        self.assertEqual((head["rev"], head["body"], head["peerReadOnly"]), (2, "主机确认", True))
        draft, = [c for c in p.b.view(p.y)["cards"] if c["state"] == "draft"]
        self.assertEqual(draft["body"], "待确认修订")
        self.assertFalse(draft.get("shared") or draft.get("peerReadOnly"))
        self.assertEqual(p.b.collab.snapshot(p.y)["blocked"], 1)
        self.assertEqual(self.local_rows(), [])
        lan.dump_archive(p.b, p.y)

    def test_corrupt_member_key_releases_copy_and_allows_archive_then_pairing(self):
        p = self.p
        p.join()
        card = lan.call(p.b, "capture", projectId=p.y, body="已共享", state="active", shared=True)
        p.align()
        lan.call(p.b, "collabPause", projectId=p.y)
        lan.call(p.b, "revise", projectId=p.y, **lan.pin(card), body="待发", reason="补充", source="本机资料")
        vault = p.b.store.root / peer.KEY_FILE
        vault.write_bytes(b"invalid")
        p.b.close()
        p.b = p.start("B")
        self.assertTrue(p.b.collab.snapshot(p.y)["keyringError"])
        self.assertFalse(p.b.collab.is_removed_member(p.y))
        self.assertTrue(lan.call(p.b, "collabClearCorruptKeys", confirmed=True)["cleared"])
        self.assertFalse(vault.exists())
        snap = p.b.collab.snapshot(p.y)
        self.assertTrue(snap["paused"] and p.b.collab.is_removed_member(p.y))
        self.assertEqual((snap["pending"], snap["blocked"]), (0, 1))
        self.assertEqual(self.local_rows(), [])
        self.assertIn("本机副本已转为只读", snap["issue"])
        copy = lan.call(p.b, "convertKnowledgeCard", projectId=p.y, cardId=card["id"], targetLibrary="personal")
        self.assertEqual((copy["library"], copy["state"]), ("personal", "draft"))
        preview = lan.call(p.b, "previewProjectArchive", projectId=p.y)
        self.assertEqual(preview["blockers"], [])
        lan.call(p.b, "archiveAndDeleteProject", projectId=p.y, confirmName=preview["projectName"])
        lan.call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        joined = lan.call(p.b, "collabJoin", code=p.invite(), name="钱工", domains=["layout"])
        self.assertNotEqual(joined["memberId"], p.qian)
        p.y = joined["projectId"]
        p.align()

    def test_missing_key_on_restart_releases_without_replication_threads(self):
        p = self.p
        p.join()
        p.b.close()
        (p.b.store.root / peer.KEY_FILE).unlink()
        p.b = p.start("B")
        self.assertEqual(p.b.collab.rooms[p.y].threads, [])
        self.assertTrue(p.b.collab.is_removed_member(p.y))
        self.assertIn("协同密钥已清理或缺失", p.b.collab.snapshot(p.y)["issue"])
        self.assertEqual(p.b.collab.project_delete_blockers(p.y), [])
        p.b.close()
        p.b = p.start("B")
        self.assertTrue(p.b.collab.is_removed_member(p.y))

    def test_host_can_release_old_seats_locally_after_clear(self):
        p = self.p
        p.join()
        (p.a.store.root / peer.KEY_FILE).write_bytes(b"invalid")
        lan.call(p.a, "collabClearCorruptKeys", confirmed=True)
        self.assertTrue(p.a.collab.snapshot(p.x)["paused"])
        self.assertFalse(p.a.collab.is_removed_member(p.x))
        self.assertTrue(p.a.collab.project_delete_blockers(p.x))
        lan.call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        self.assertEqual(p.a.collab.project_delete_blockers(p.x), [])

    def test_missing_key_during_initial_replay_does_not_leave_archive_blocked(self):
        p = self.p
        p.join()
        p.b.close()
        # Only the first host roster has been replayed. The joining seat is still ahead of the cursor.
        with p.b.store._open(write=True) as db:
            first = db.execute("SELECT body FROM collab_events WHERE project=? AND seq=1", (p.y,)).fetchone()
            db.execute("DELETE FROM collab_events WHERE project=? AND seq>1", (p.y,))
            db.execute("UPDATE collab_rooms SET last_seq=1,roster=? WHERE project=?",
                       (json.dumps(json.loads(first[0])["payload"]), p.y))
        (p.b.store.root / peer.KEY_FILE).unlink()
        p.b = p.start("B")
        self.assertFalse(p.b.collab.snapshot(p.y)["catchingUp"])
        self.assertTrue(p.b.collab.is_removed_member(p.y))
        self.assertEqual(p.b.collab.project_delete_blockers(p.y), [])

    def test_removed_member_cannot_preview_dispatch_mutate_or_answer(self):
        p = self.p
        p.join()
        spec = dict(projectId=p.y, flow="technical", task="核对接口")
        digest = p.b.preview(spec)["digest"]
        lan.call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        lan.wait_until(lambda: p.b.collab.is_removed_member(p.y))
        task = dict(id="W-1", coreRun="R-" + lan.uid(), coreProject=p.y, rev=1)
        with patch.dict(p.b.desk.rows, {"W-1": task}):
            for op, args in (
                ("preview", dict(spec=spec)),
                ("dispatch", dict(spec=spec, digest=digest, confirmed=True)),
                ("work", dict(projectId=p.y, id="W-1", rev=1, op="stop", confirmed=True)),
                ("answerChoice", dict(id="W-1", rev=1, selectedOptionIds=["A"])),
            ):
                with self.subTest(op=op), self.assertRaisesRegex(core_store.Conflict, "已退出协同项目，本机副本只读。"):
                    lan.call(p.b, op, **args)
        self.assertEqual(p.b.desk.rows, {})


class KnowledgeFixes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="aw-carbon-knowledge-")
        self.addCleanup(tmp.cleanup)
        self.store = core_store.CoreStore(Path(tmp.name))
        self.pid = self.project("复用目标")

    def project(self, name):
        return self.store.change(dict(action="project", requestId=lan.uid(), name=name))["id"]

    def capture(self, pid, **fields):
        return self.store.change(dict(action="capture", requestId=lan.uid(), projectId=pid, body="设计依据", **fields))

    def test_converted_provenance_checks_roots_and_completed_phrase(self):
        for name in ("验证/HOME/u", "设计/Users/u", "验证/root/u", "仿真/tmp/u", "样片/mnt/u",
                     "测试/var/u", "结果/etc/u", "前仿/opt/u", r"设计\\share", "测试执行回执"):
            with self.subTest(name=name):
                pid = self.project(name)
                card = self.capture(pid)
                copy = self.store.convert_card(pid, card["id"], target_library="personal", request_id=lan.uid())
                source = self.store.history(self.pid, copy["id"])[-1]["source"]
                self.assertIn(f"源自项目《{pid[:10]}》· K001@r1", source)
                self.assertNotIn(name, source)
                self.assertFalse(core_export._private(source))
        self.assertFalse(core_export._private("测试执行回执"))
        self.assertTrue(core_export._private("源自项目《测试执行回执》· K001@r1"))

    def test_archive_promotion_and_restore_sanitize_embedded_root(self):
        name = "验证/TMP/trace"
        pid = self.project(name)
        card = self.capture(pid, state="active", source="手册 P1")
        saved = self.store.archive_and_delete_project(pid, confirm_name=name, request_id=lan.uid(),
                                                      promote_personal_ids=[card["id"]])
        self.assertEqual(saved["promotedCount"], 1)
        promoted, = self.store.view(self.pid)["cards"]
        self.assertIn(f"源自已结项存档 {pid[:10]} · K001@r1", promoted["source"])
        aid = saved["archiveId"]
        receipt = self.store.restore_archived_card(aid, card["id"], project_id=self.pid, request_id=lan.uid())
        restored = self.store.history(self.pid, receipt["id"])[-1]
        self.assertIn(f"知识存档 {aid[:10]} ({aid[:10]}) · 原 K001@r1", restored["source"])
        for copy in (promoted, restored):
            self.assertEqual(copy["state"], "draft")
            self.assertNotIn(name, copy["source"])
            self.assertFalse(core_export._private(copy["source"]))

    def test_ratio_survives_chinese_punctuation_and_provenance_assembly(self):
        for closing in "》〉〕」』”’":
            with self.subTest(closing=closing):
                self.assertFalse(core_export._private("增益比 A:/B" + closing))
                self.assertTrue(core_export._private("工程 C:/Users/demo" + closing))
        pid = self.project("增益比 A:/B")
        card = self.capture(pid)
        copy = self.store.convert_card(pid, card["id"], target_library="personal", request_id=lan.uid())
        source = self.store.history(self.pid, copy["id"])[-1]["source"]
        self.assertIn("源自项目《增益比 A:/B》", source)
        self.assertFalse(core_export._private(source))

    def test_capture_accepts_worker_draft_without_receipt_or_immediate_activation(self):
        for library in ("project", "personal"):
            draft = self.capture(self.pid, origin="worker", state="draft", library=library)
            head = self.store.history(self.pid, draft["id"])[-1]
            self.assertEqual((head["state"], head["origin"], head["sourceKey"]), ("draft", "worker", ""))
            self.assertEqual(head["library"], library)
        with self.assertRaisesRegex(ValueError, "未核 AI 草稿须先核实后再启用。"):
            self.capture(self.pid, origin="worker", state="active")
        for fields in (dict(origin="peer"), dict(origin="worker", sourceKey="forged")):
            with self.assertRaises(ValueError):
                self.capture(self.pid, state="draft", **fields)
        for fields in ({}, dict(origin="human")):
            card = self.capture(self.pid, state="active", **fields)
            self.assertEqual(self.store.history(self.pid, card["id"])[-1]["origin"], "human")

    def test_archive_waits_for_an_asking_group_member(self):
        done = dict(id="W-1", project="验证", group="g", state="done", rev=1, history=[])
        rows = {"W-1": done, "W-2": dict(done, id="W-2", state="asking")}
        with self.assertRaisesRegex(ValueError, "工作组仍在执行、排队或等待"):
            knowledge.build_archive(rows, "W-1", 1)


if __name__ == "__main__":
    unittest.main()
