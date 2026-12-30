"""Regression checks for peer keys, legacy publication and demand seat changes."""

from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_collab
import core_demand
import core_peer
import core_store
import design_gate


class KeyringValidation(unittest.TestCase):
    def test_bad_peer_invalidates_every_read_until_repaired(self):
        files = Mock(spec=["_read", "_write"])
        good = b"a" * 32
        peers = {"room/good": good.hex()}
        with patch.object(core_peer.desk_access, "_user_data", side_effect=lambda raw, **kw: raw):
            for bad in ("", "aa" * 31, "bb" * 33, "zz"):
                with self.subTest(bad=bad):
                    ring = core_peer.Keyring(files)
                    peers["room/bad"] = bad
                    files._read.return_value = core_peer.wire(dict(schema="aw.lan.keys.v1", peers=peers))
                    with self.assertRaises(ValueError):
                        ring.get("room", "good")
                    self.assertIsNone(ring.cache)
                    with self.assertRaises(ValueError):
                        ring.known("room", "bad")
                    self.assertIsNone(ring.cache)
                    with self.assertRaises(ValueError):
                        ring.put("room", "new", good)
                    files._write.assert_not_called()

                    peers["room/bad"] = "bb" * 32
                    files._read.return_value = core_peer.wire(dict(schema="aw.lan.keys.v1", peers=peers))
                    self.assertEqual(ring.get("room", "bad"), b"\xbb" * 32)
                    files._read.reset_mock()
                    self.assertEqual(ring.get("room", "good"), good)
                    files._read.assert_not_called()


class Publication(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(design_gate, "_owner", return_value="a" * 64))
        self.gate = design_gate.ReviewGate(root / "sender")
        self.peer = design_gate.ReviewGate(root / "receiver")
        self.project = "P-" + uuid4().hex
        self.member = dict(memberId="M-" + uuid4().hex, name="B", domains=["layout"], projectId=self.project)
        self.gate.identity = lambda project: self.member
        self.proposal = dict(subject="BG_LAY", title="版图", summary="核对尺寸")

    def legacy(self, subject="BG_LAY", **source):
        # V1.0/1.1 sealed the entire material and had no design_seats entry.
        name, data, geometry = design_gate._material(dict(self.proposal, subject=subject))
        data.update(source)
        key, at = "D-" + uuid4().hex, design_gate._now()
        digest = design_gate._sha(geometry)
        sha = design_gate._seal(self.project, key, 1, data, digest)
        with self.gate._open(write=True) as db:
            db.execute(
                "INSERT INTO accepted VALUES(?,?,?,?,?,?,?,?,?,?,'approved',?)",
                (key, self.project, name, 1, sha, "", design_gate._dump(data), digest, at, at, geometry),
            )
        self.gate.bind_existing(self.project, self.member)
        return self.gate.detail(self.project, key)

    def publish(self, item, **options):
        return self.gate.publication(self.project, item["id"], item["rev"], item["sha"], **options)

    def assert_received(self, packet):
        destination = "P-" + uuid4().hex
        self.peer.receive(destination, packet, self.member)
        remote = self.peer.detail(destination, packet["id"])
        self.assertEqual(remote["sha"], packet["sha"])
        self.assertEqual(remote["sourceJob"], "")
        self.assertNotIn("sourceHistory", remote)

    def test_legacy_job_or_history_cannot_leave_in_either_publication_path(self):
        job = dict(sourceJob="W-7744", sourceRev=1, sourceHash="a" * 64)
        history = [dict(job, rev=1, sha="b" * 64, at=design_gate._now())]
        sources = (
            job,
            dict(job, sourceHistory=history),
            dict(sourceHistory=history),
            dict(sourceJob="W-1"),
            dict(sourceRev=1),
            dict(sourceHash="c" * 64),
        )
        for index, source in enumerate(sources):
            item = self.legacy(f"BG_{index}", **source)
            for record in (None, item):
                with self.subTest(source=source, cached=bool(record)):
                    with self.assertRaisesRegex(
                        design_gate.Conflict, "旧版任务关联图纸含本机工作号，请基于该版修订批准新里程碑后再交接。"
                    ):
                        self.publish(item, record=record)
            self.assertEqual(self.gate.detail(self.project, item["id"]), item)

    def test_legacy_manual_drawing_keeps_its_seal(self):
        item = self.legacy()
        packet = self.publish(item)
        self.assertNotIn("sourceDigest", packet["material"])
        self.assertEqual(packet["sha"], item["sha"])
        self.assert_received(packet)

    def test_new_approval_on_legacy_base_seals_local_job_and_history(self):
        old = self.legacy(sourceJob="W-1", sourceRev=1, sourceHash="a" * 64)
        proposal = dict(
            self.proposal, baseHash=old["sha"], sourceJob="W-2", sourceRev=1, sourceHash="b" * 64
        )
        draft = self.gate.stage(self.project, proposal, uuid4().hex)
        proposal.update(id=draft["id"], rev=1, sourceRev=2, sourceHash="c" * 64)
        item = self.gate.stage(self.project, proposal, uuid4().hex)
        self.gate.decide(self.project, item["id"], item["rev"], item["sha"], "approve", "同意", uuid4().hex)
        local = self.gate.detail(self.project, item["id"])
        self.assertEqual(local["sourceHistory"][0]["sourceRev"], 1)
        packet = self.publish(item, record=local)
        self.assertEqual(packet["major"], 2)
        self.assertIn("sourceDigest", packet["material"])
        for field in ("sourceJob", "sourceRev", "sourceHash", "sourceHistory"):
            self.assertNotIn(field, packet["material"])
        self.assert_received(packet)


class DemandTransfers(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        core_collab._schema(self.db)
        self.gate = core_collab._PublishedMaterials()
        self.project = "P-" + uuid4().hex
        self.roster = {}
        self.host = self.join("architecture", host=True)
        self.circuit = self.join("circuit")
        self.layout = self.join("layout")

    def join(self, domain, host=False):
        key = "M-" + uuid4().hex
        member = dict(memberId=key, name=key[-8:], domains=[domain], isHost=host)
        self.roster[key] = member
        return member

    def publish(self, owner, subject, major=1):
        pin = dict(id="D-" + uuid4().hex, rev=1, sha=uuid4().hex * 2, major=major, subject=subject)
        data = dict(pin, domain=owner["domains"][0], state="approved", shared=True)
        data["material"] = dict(subject=data.pop("subject"))
        self.gate.publish(dict(memberId=owner["memberId"], payload=data))
        return pin

    def apply(self, member, kind, payload):
        event = dict(kind=kind, payload=payload, at=core_store._now(), eventId="E-" + uuid4().hex)
        core_demand.apply(self.db, self.project, self.roster, self.gate, member, event)
        return core_demand.get(self.db, self.project, self.key)

    def ask(self, author, domain, target=None):
        fields = dict(title="尺寸", body="核对宽度", toDomain=domain, targetMaterial=target)
        payload = core_demand.prepare(self.db, self.project, fields, author)
        self.key = payload["id"]
        return self.apply(author, "demand.opened", payload)

    def change(self, member, op, pin=None):
        payload = dict(id=self.key, op=op, note="核对")
        if pin:
            payload["resolvedMaterial"] = pin
        return self.apply(member, "demand.changed", payload)

    def test_successor_can_deliver_new_subject_then_must_advance_its_major(self):
        first = self.publish(self.layout, "BG_LAY")
        self.ask(self.circuit, "layout", first)
        del self.roster[self.layout["memberId"]]
        successor = self.join("layout")
        self.change(successor, "accept")
        with self.assertRaisesRegex(core_store.Conflict, "当前负责人"):
            self.change(successor, "deliver", first)
        replacement = self.publish(successor, "BG_LAY_V2")
        delivered = self.change(successor, "deliver", replacement)
        self.assertEqual(delivered["resolvedMaterial"], replacement)
        self.assertEqual(delivered["targetMaterial"], first)
        reopened = self.change(self.circuit, "reopen")
        for wrong in (replacement, self.publish(successor, "UNRELATED", 2)):
            with self.assertRaisesRegex(core_store.Conflict, "更新主版本"):
                self.change(successor, "deliver", wrong)
            self.assertEqual(core_demand.get(self.db, self.project, self.key), reopened)
        update = self.publish(successor, "bg_lay_v2", 2)
        self.assertEqual(self.change(successor, "deliver", update)["resolvedMaterial"], update)

    def test_reopened_unpinned_request_uses_last_delivery_owner_and_requires_publication(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(design_gate, "_owner", return_value="a" * 64))
        self.gate = design_gate.ReviewGate(root / "design")

        def approve(subject, shared):
            proposal = dict(subject=subject, title="版图", summary="尺寸")
            item = self.gate.stage(self.project, proposal, uuid4().hex)
            self.gate.decide(
                self.project, item["id"], item["rev"], item["sha"], "approve", "同意", uuid4().hex,
                shared=shared,
            )
            detail = self.gate.detail(self.project, item["id"])
            return {key: detail[key] for key in core_demand.PIN}

        self.ask(self.circuit, "layout")
        self.change(self.layout, "accept")
        self.gate.identity = lambda project: self.layout
        self.change(self.layout, "deliver", approve("BG_LAY", shared=True))
        self.change(self.circuit, "reopen")
        del self.roster[self.layout["memberId"]]
        successor = self.join("layout")
        self.gate.identity = lambda project: successor
        with self.assertRaisesRegex(design_gate.Conflict, "不能直接修改"):
            approve("BG_LAY", shared=False)
        new = approve("BG_LAY_V2", shared=False)
        with self.assertRaisesRegex(core_store.Conflict, "已交接材料不符"):
            self.change(successor, "deliver", new)
        self.gate.mark_published(self.project, new["id"], new["rev"], new["sha"])
        self.assertEqual(self.change(successor, "deliver", new)["resolvedMaterial"], new)

    def test_version_exception_requires_two_known_different_owners_and_a_new_id(self):
        previous = dict(id="old", subject="BG_LAY", major=2)
        demand = dict(targetMaterial=previous)
        new = dict(id="new", subject="OTHER", major=1, ownerId="D")
        with self.assertRaisesRegex(core_store.Conflict, "更新主版本"):
            core_demand.check_version(demand, new)
        for old_owner, new_owner in (("D", "D"), ("", "D"), ("B", "")):
            with self.subTest(old=old_owner, new=new_owner), self.assertRaises(core_store.Conflict):
                core_demand.check_version(demand, dict(new, ownerId=new_owner), dict(ownerId=old_owner))
        with self.assertRaisesRegex(core_store.Conflict, "本职责域新批准"):
            core_demand.check_version(demand, dict(new, id="old"), dict(ownerId="B"))
        core_demand.check_version(demand, dict(new, subject=" ＢＧ_lay ", major=3))
        core_demand.check_version(demand, new, dict(ownerId="B"))

    def test_requester_successor_or_vacancy_host_can_finish_existing_ticket(self):
        self.ask(self.layout, "circuit")
        self.change(self.circuit, "clarify")
        del self.roster[self.layout["memberId"]]
        other = self.join("verification")
        with self.assertRaises(core_store.Conflict):
            self.change(other, "supplement")
        self.assertEqual(self.change(self.host, "supplement")["state"], "open")
        self.change(self.circuit, "accept")
        self.change(self.circuit, "deliver", self.publish(self.circuit, "BG"))
        successor = self.join("layout")
        with self.assertRaises(core_store.Conflict):
            self.change(self.host, "reopen")
        self.change(successor, "reopen")
        self.change(self.circuit, "deliver", self.publish(self.circuit, "BG", 2))
        ticket = self.change(successor, "verify")
        self.assertEqual(ticket["state"], "verified")
        self.assertEqual(ticket["fromMemberId"], self.layout["memberId"])
        authors = {c["op"]: c["memberId"] for c in ticket["comments"]}
        self.assertEqual(authors["supplement"], self.host["memberId"])
        self.assertEqual(authors["reopen"], successor["memberId"])
        self.assertEqual(authors["verify"], successor["memberId"])

    def test_requester_permissions_follow_the_roster_only_when_supplied(self):
        opened = self.ask(self.layout, "circuit")
        del self.roster[self.layout["memberId"]]
        vacant = self.roster.copy()
        successor = self.join("layout")
        for op, state in (
            ("supplement", "clarify"),
            ("verify", "delivered"),
            ("reopen", "delivered"),
            ("comment", "open"),
        ):
            with self.subTest(op=op):
                demand = dict(opened, state=state)
                core_demand.check_transition(demand, self.layout, op, "核对")
                core_demand.check_transition(demand, successor, op, "核对", roster=self.roster)
                core_demand.check_transition(demand, self.host, op, "核对", roster=vacant)
                with self.assertRaises(core_store.Conflict):
                    core_demand.check_transition(demand, successor, op, "核对")
                with self.assertRaises(core_store.Conflict):
                    core_demand.check_transition(demand, self.host, op, "核对", roster=self.roster)
        with self.assertRaises(core_store.Conflict):
            core_demand.check_transition(opened, self.host, "accept", "", roster=vacant)


if __name__ == "__main__":
    unittest.main()
