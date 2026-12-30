"""Interrupted team handoffs on isolated, loopback-only CoreService instances."""

import hmac
import json
import time
import unittest
from unittest.mock import patch

if __package__:
    from . import test_core_collab as lan
else:
    import test_core_collab as lan

import core_collab
import core_demand
import core_peer as peer
import core_store


call, approve, pin, wait_until = lan.call, lan.approve, lan.pin, lan.wait_until


def drawing_pin(item):
    return {k: item[k] for k in core_demand.PIN}


def share(svc, pid, item):
    return call(svc, "shareMaterial", projectId=pid, **pin(item), sha=item["sha"])


def outbox(svc, pid):
    with svc.store._open() as db:
        return [
            (state, json.loads(body))
            for state, body in db.execute(
                "SELECT state,body FROM collab_outbox WHERE project=? ORDER BY rowid", (pid,)
            )
        ]


class RuntimeSync(unittest.TestCase):
    def setUp(self):
        # Reuse the isolated desks and network helpers without inheriting the original tests.
        self.lan = lan.Replication()
        self.addCleanup(self.lan.doCleanups)
        self.lan.setUp()

    def settle(self):
        p = self.lan
        wait_until(lambda: not outbox(p.b, p.y))  # Include sent events still waiting for their echo.
        p.align()
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))

    def interrupted(self, svc, pid, subject, **fields):
        proposal = lan.stage(svc, pid, subject, **fields)
        with patch.object(svc.collab, "share_approved", side_effect=OSError("模拟交接中断")):
            with self.assertRaisesRegex(OSError, "交接中断"):
                lan.decide(svc, pid, proposal)
        item = svc.reviews.detail(pid, proposal["id"])
        self.assertTrue(item["shared"])
        return item

    def test_rt01_open_requires_publication_on_both_sender_and_host(self):
        p = self.lan
        p.join()
        call(p.b, "collabPause", projectId=p.y)
        item = self.interrupted(p.a, p.x, "BG")
        payload = p.a.reviews.gate.publication(p.x, item["id"], item["rev"], item["sha"])
        with p.b.store._open() as db:
            room = core_collab._room(db, p.y)
            fields = dict(title="核对", body="接口", toDomain="circuit", targetMaterial=drawing_pin(item))
            opened = core_demand.prepare(db, p.y, fields, core_collab._me(room))
        # Also interrupt the receiver between its design commit and its cursor commit.
        p.b.reviews.gate.receive(p.y, payload, room["roster"][p.li])
        with self.assertRaisesRegex(core_store.Conflict, "请先完成目标图纸的团队交接"):
            p.ask(targetMaterial=drawing_pin(item))
        self.assertFalse(outbox(p.b, p.y))
        request = p.event("demand.opened", opened)
        self.assertEqual(p.client().send(peer.PUSH, request), {"rejected": True})
        self.assertFalse(p.a.collab.snapshot(p.x)["demands"])
        share(p.a, p.x, item)
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        p.ask(targetMaterial=drawing_pin(item))
        self.settle()
        self.assertEqual([e["kind"] for e in p.logs(p.a, p.x)[2:]], ["material.published", "demand.opened"])

    def test_rt01_delivery_requires_logged_pin_on_host_and_requeues_blocked_publication(self):
        p = self.lan
        p.join()
        ticket = p.ask(p.a)["id"]
        self.settle()
        call(p.b, "demand", projectId=p.y, id=ticket, op="accept")
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        item = approve(p.b, p.y, "版图")
        ((_, publication),) = outbox(p.b, p.y)
        with p.a.store._open() as db:
            member = core_collab._room(db, p.x)["roster"][p.qian]
        p.a.reviews.gate.receive(p.x, publication["payload"], member)
        delivery = p.event(
            "demand.changed", dict(id=ticket, op="deliver", note="交接", resolvedMaterial=drawing_pin(item))
        )
        self.assertEqual(p.client().send(peer.PUSH, delivery), {"rejected": True})
        self.assertEqual(p.a.collab.snapshot(p.x)["demands"][0]["state"], "accepted")
        with p.b.store._open(write=True) as db:
            for state in ("pending", "sent", "blocked"):
                db.execute("UPDATE collab_outbox SET state=? WHERE project=?", (state, p.y))
                self.assertEqual(core_collab._material_committed(db, p.y, item["id"]), state != "blocked")
                self.assertFalse(core_collab._material_committed(db, p.x, item["id"]))
                self.assertFalse(core_collab._material_committed(db, p.y, item["id"], allow_queued=False))
        call(p.b, "demand", projectId=p.y, id=ticket, op="deliver", note="交接", materialId=item["id"])
        self.assertEqual(
            [(state, e["kind"]) for state, e in outbox(p.b, p.y)],
            [("pending", "material.published"), ("pending", "demand.changed")],
        )
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        self.assertEqual(p.a.collab.snapshot(p.x)["demands"][0]["state"], "delivered")

    def test_rt02_recovery_skips_lost_domain_and_io_error_and_starts_other_rooms(self):
        p = self.lan
        p.host()
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, op="assign", domain="layout")
        self.interrupted(p.a, p.x, "已释放", domain="layout")
        failed = self.interrupted(p.a, p.x, "存储故障")
        good = self.interrupted(p.a, p.x, "应当恢复", **p.job_source(p.a, p.x))
        call(p.a, "goal", projectId=p.x, rev=1, goal="目标已修订", reason="中断后更新")
        self.assertFalse(p.a.reviews.detail(p.x, good["id"])["sourceCurrent"])
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, op="release", domain="layout")
        other = call(p.a, "project", name="第二项目", goal="独立启动")["id"]
        call(p.a, "collabHost", projectId=other, ip="127.0.0.1", port=0, name="李工", domains=["circuit"])
        p.a.close()
        original = core_collab.Collaboration.share_approved

        def fail_one(collab, pid, key, *args, **kwargs):
            if key == failed["id"]:
                raise OSError("模拟存储故障")
            return original(collab, pid, key, *args, **kwargs)

        with patch.object(core_collab.Collaboration, "share_approved", fail_one):
            p.a = p.start("A")
        wait_until(lambda: all(p.a.collab.snapshot(pid)["online"] for pid in (p.x, other)))
        self.assertIn("交接", p.a.collab.snapshot(p.x)["issue"])
        self.assertFalse(p.a.collab.snapshot(other)["issue"])
        events = [e["payload"]["id"] for e in p.logs(p.a, p.x) if e["kind"] == "material.published"]
        self.assertEqual(events, [good["id"]])

    def test_rt06_binding_invalidates_source_for_manual_publication_and_delivery(self):
        p = self.lan
        source = p.job_source(p.b, p.y)
        item = approve(p.b, p.y, "原项目", shared=False, domain="layout", **source)
        self.assertTrue(item["sourceCurrent"])
        p.join()
        self.assertFalse(p.b.reviews.detail(p.y, item["id"])["sourceCurrent"])
        ticket = p.ask(p.a)["id"]
        self.settle()
        call(p.b, "demand", projectId=p.y, id=ticket, op="accept")
        self.settle()
        with self.assertRaisesRegex(core_store.Conflict, "本机工作依据已失效"):
            share(p.b, p.y, item)
        with self.assertRaisesRegex(core_store.Conflict, "本机工作依据已失效"):
            call(p.b, "demand", projectId=p.y, id=ticket, op="deliver", note="过期", materialId=item["id"])
        self.assertFalse(p.b.reviews.detail(p.y, item["id"])["shared"])
        self.assertFalse(outbox(p.b, p.y))
        self.assertEqual(p.b.collab.snapshot(p.y)["demands"][0]["state"], "accepted")
        self.assertFalse(p.a.reviews.gate.view(p.x))

    def test_rt03_rt04_guards_run_before_publication(self):
        p = self.lan
        p.join()
        v1 = approve(p.a, p.x, "BG")
        self.settle()
        ticket = p.ask(targetMaterial=drawing_pin(v1))["id"]
        self.settle()

        def guard_seat(demand, member, op, note, roster=None):
            self.assertEqual(set(roster), {p.li, p.qian})
            self.assertEqual(roster[p.li], member)
            raise core_store.Conflict("模拟席位检查")

        with patch.object(core_demand, "check_transition", guard_seat):
            with self.assertRaisesRegex(core_store.Conflict, "席位检查"):
                call(p.a, "demand", projectId=p.x, id=ticket, op="accept")
        call(p.a, "demand", projectId=p.x, id=ticket, op="accept")
        for previous in (1, 2):
            current = approve(p.a, p.x, "BG", shared=False, baseHash=v1["sha"])

            def guard_version(demand, material, previous_item=None):
                self.assertEqual(previous_item["major"], previous)
                self.assertEqual(previous_item["id"], v1["id"])
                self.assertEqual(previous_item["ownerId"], p.li)
                raise core_store.Conflict("模拟基线检查")

            delivery = dict(projectId=p.x, id=ticket, op="deliver", materialId=current["id"], note="交接")
            with patch.object(core_demand, "check_version", guard_version):
                with self.assertRaisesRegex(core_store.Conflict, "基线检查"):
                    call(p.a, "demand", **delivery)
            self.assertFalse(p.a.reviews.detail(p.x, current["id"])["shared"])
            if previous == 1:
                call(p.a, "demand", **delivery)
                self.settle()
                call(
                    p.b, "demand", projectId=p.y, id=ticket, op="reopen", note="继续修订",
                    verifiedMaterial={k: current[k] for k in ("id", "rev", "sha")},
                )
                self.settle()
                v1 = current

    def test_rt05_rt11_rejected_edits_catch_up_on_reshare_revision_and_retirement(self):
        p = self.lan
        p.join(domains=["layout", "verification"])
        source = p.job_source(p.b, p.y)
        draft = call(
            p.b, "collect", projectId=p.y, job=source["sourceJob"], version=source["sourceRev"], confirmed=True
        )
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="assign", domain="architecture")
        self.settle()
        worker = call(p.b, "activate", projectId=p.y, **pin(draft), reason="已核实", shared=True)
        self.settle()
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="architecture")
        self.settle()
        manual, private = [
            call(p.b, "capture", projectId=p.y, state="active", shared=True, body="记录", source=locator)
            for locator in ("公开规范", r"C:\local\private.txt")
        ]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")

        def revise(card, body):
            return call(p.b, "revise", projectId=p.y, **pin(card), reason="核对", body=body)

        worker, manual, private = [revise(card, "离线修订") for card in (worker, manual, private)]
        worker = revise(worker, "再次离线修订")
        call(p.b, "collabSync", projectId=p.y)
        wait_until(lambda: p.b.collab.snapshot(p.y)["blocked"] == 4)
        self.assertEqual(len(p.a.store.history(p.x, worker["id"])), 1)
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="assign", domain="layout")
        wait_until(lambda: p.b.collab.snapshot(p.y)["lastSeq"] == p.a.collab.snapshot(p.x)["lastSeq"])
        call(p.b, "collabPause", projectId=p.y)
        call(p.b, "shareCard", projectId=p.y, **pin(manual))
        self.assertEqual(p.b.collab.snapshot(p.y)["blocked"], 3)
        call(p.b, "shareCard", projectId=p.y, **pin(manual))
        worker = revise(worker, "重新分配后修订")
        call(p.b, "retire", projectId=p.y, **pin(private), reason="终止使用")
        queued = outbox(p.b, p.y)
        self.assertEqual([state for state, _ in queued], ["pending"] * 6)
        self.assertEqual([event["payload"]["rev"] for _, event in queued], [2, 3, 4, 5, 2, 3])
        self.assertNotIn(source["sourceJob"], str(queued))
        self.assertNotIn(source["sourceHash"], str(queued))
        # A sent revision with no echo yet is already covered, just like a pending one.
        event = queued[0][1]
        self.assertIn("seq", p.client().send(peer.PUSH, event))
        with p.b.store._open(write=True) as db:
            db.execute(
                "UPDATE collab_outbox SET state='sent' WHERE project=? AND event_id=?", (p.y, event["eventId"])
            )
        call(p.b, "shareCard", projectId=p.y, **pin(manual))
        self.assertEqual(len(outbox(p.b, p.y)), 6)
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        for card, revisions, locator in (
            (worker, [2, 3, 4, 5], ""),
            (manual, [1, 2], "公开规范"),
            (private, [1, 2, 3], ""),
        ):
            series = p.a.store.history(p.x, card["id"])
            self.assertEqual([row["rev"] for row in series], revisions)
            self.assertEqual({row["source"] for row in series}, {locator})
        self.assertEqual(p.a.store.history(p.x, private["id"])[-1]["state"], "retired")
        self.assertIn(source["sourceJob"], p.b.store.history(p.y, worker["id"])[-1]["source"])
        history = p.logs(p.a, p.x)
        self.assertNotIn(source["sourceHash"], str(history))
        call(p.b, "shareCard", projectId=p.y, **pin(worker))
        self.assertFalse(outbox(p.b, p.y))
        self.assertEqual(history, p.logs(p.a, p.x))

    def test_rt05_retry_precedes_already_queued_retirement_without_replacing_it(self):
        p = self.lan
        p.join()
        card = call(p.b, "capture", projectId=p.y, body="原稿", state="active", shared=True)
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        edit = call(p.b, "revise", projectId=p.y, **pin(card), body="修订", reason="更新")
        final = call(p.b, "retire", projectId=p.y, **pin(edit), reason="不再使用")
        (_, rejected), (_, pending) = outbox(p.b, p.y)
        with p.b.store._open(write=True) as db:
            db.execute(
                "UPDATE collab_outbox SET state='blocked' WHERE project=? AND event_id=?",
                (p.y, rejected["eventId"]),
            )
        call(p.b, "shareCard", projectId=p.y, **pin(final))
        (_, retry), (_, still_pending) = outbox(p.b, p.y)
        self.assertEqual(retry["payload"], rejected["payload"])
        self.assertEqual(still_pending, pending)
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        history = p.a.store.history(p.x, card["id"])
        self.assertEqual([(c["rev"], c["state"]) for c in history], [(1, "active"), (2, "active"), (3, "retired")])
        private = call(p.b, "capture", projectId=p.y, body="仅本机")
        retired = call(p.b, "retire", projectId=p.y, **pin(private), reason="终止")
        with self.assertRaises(core_store.Conflict):
            call(p.b, "shareCard", projectId=p.y, **pin(retired))

    def test_rt07_conflicting_delivery_removes_accepted_demand_across_rebuilds(self):
        p = self.lan
        p.join()
        old = approve(p.a, p.x, "BG", shared=False)
        ticket = p.ask()["id"]
        self.settle()
        call(p.a, "demand", projectId=p.x, id=ticket, op="accept")
        new = approve(p.a, p.x, "BG", shared=False, baseHash=old["sha"])
        call(p.a, "demand", projectId=p.x, id=ticket, op="deliver", materialId=new["id"], note="交付 V2")
        self.settle()
        c = p.start("C")
        pid = call(c, "project", name="独立项目", goal="单机")["id"]
        private = approve(c, pid, "ＢＧ", shared=False, domain="verification")
        call(c, "collabJoin", projectId=pid, code=p.invite(), name="王工", domains=["verification"])
        wait_until(lambda: not c.collab.snapshot(pid)["catchingUp"])
        self.assertEqual(c.collab.snapshot(pid)["conflicts"], [5, 6])
        self.assertFalse(c.collab.snapshot(pid)["demands"])
        self.assertEqual(c.reviews.gate.view(pid)[0]["id"], private["id"])
        independent = p.ask(title="下个独立需求")
        self.settle()
        wait_until(lambda: c.collab.snapshot(pid)["lastSeq"] == p.a.collab.snapshot(p.x)["lastSeq"])
        self.assertEqual([d["id"] for d in c.collab.snapshot(pid)["demands"]], [independent["id"]])
        with c.store._open() as db, self.assertRaises(core_store.Conflict):
            core_demand.get(db, pid, ticket)
        with p.a.store._open() as db:
            self.assertEqual(core_demand.get(db, p.x, ticket)["state"], "delivered")

    def test_quarantined_and_blocked_openings_reserve_the_authors_sequence(self):
        p = self.lan
        p.join(domains=["layout", "verification"])
        approve(p.b, p.y, "ＢＧ", shared=False)
        ticket = p.ask()
        self.assertIn("-001·", ticket["code"])
        self.settle()
        call(p.a, "demand", projectId=p.x, id=ticket["id"], op="accept")
        item = approve(p.a, p.x, "BG", shared=False)
        call(p.a, "demand", projectId=p.x, id=ticket["id"], op="deliver", materialId=item["id"], note="交接")
        self.settle()
        self.assertFalse(p.b.collab.snapshot(p.y)["demands"])
        self.assertEqual(p.b.collab.snapshot(p.y)["conflicts"], [5, 6])
        with patch.object(p.a.collab, "_push", side_effect=core_store.Conflict("拒绝")):
            self.assertIn("-002·", p.ask()["code"])
            wait_until(lambda: p.b.collab.snapshot(p.y)["blocked"] == 1)
        self.assertIn("-003·", p.ask()["code"])
        self.assertIn("-001·", p.ask(fromDomain="verification")["code"])
        wait_until(lambda: p.b.collab.snapshot(p.y)["lastSeq"] == 8)
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))

    def test_rt08_pause_resume_at_64_of_67_before_own_seat_appears(self):
        p = self.lan
        code = p.host()
        with p.a.collab.lock, p.a.store._open(write=True) as db:
            for n in range(65):
                goal = dict(name="隔离项目", goal="VREF 目标", reason=f"历史记录 {n}")
                p.a.collab._emit(db, p.x, "project.goal", goal)
        # Drive the first actual POLL manually so the pause lands exactly on the batch boundary.
        with patch.object(p.b.collab, "_replicate", lambda *args: None):
            joined = call(p.b, "collabJoin", projectId=p.y, code=code, name="钱工", domains=["layout"])
        p.qian = joined["memberId"]
        batch = p.client().send("/peer/poll?after=0&wait=0", dict(after=0, wait=0))
        with p.b.collab.lock:
            p.b.collab._ingest(p.b.collab.rooms[p.y], batch)
        state = p.b.collab.snapshot(p.y)
        self.assertTrue(state["catchingUp"])
        self.assertEqual(state["lastSeq"], 64)
        self.assertNotIn(p.qian, [m["memberId"] for m in state["members"]])
        with self.assertRaisesRegex(core_store.Conflict, "同步初始"):
            p.ask()
        call(p.b, "collabPause", projectId=p.y)
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        self.assertEqual(p.b.collab.snapshot(p.y)["lastSeq"], 67)
        self.assertEqual(p.b.collab.identity(p.y)["domains"], ["layout"])

    def lost_join(self, *, bind):
        p = self.lan
        code = p.host()
        args = dict(code=code, name="钱工", domains=["layout"])
        if bind:
            args["projectId"] = p.y
        send = peer.Client.send
        identities = []

        def drop_reply(client, path, fields):
            result = send(client, path, fields)
            if path == peer.PAIR:
                identities.append(client.member)
                if fields["op"] == "join":
                    self.assertTrue(result["ok"])
                    raise ValueError(peer.UNAVAILABLE)
            return result

        with patch.object(peer.Client, "send", drop_reply):
            call(p.b, "collabInspect", code=code)
            with self.assertRaisesRegex(ValueError, "连接协同主机"):
                call(p.b, "collabJoin", **args)
        self.assertFalse(p.b.collab.rooms)
        self.assertEqual(len(set(identities)), len(identities))
        initial = p.logs(p.a, p.x)
        self.assertEqual(len(initial), 2)
        member, fields, receipt = p.rt.invite["completed"]
        self.assertEqual(identities[-1], member)
        ip, port, room, token = peer.parse_invite(code, allow_loopback=True)
        secret = peer.handshake(token, room)
        label = args.get("projectId") or args["name"]
        expected = hmac.digest(secret, b"member/" + label.encode("utf-8"), "sha256")[:16].hex()
        self.assertEqual(member, "M-" + expected)
        with self.assertRaises(ValueError):
            call(p.b, "collabInspect", code=code)
        for actor, altered in (
            ("M-" + lan.uid(), fields),
            (member, dict(fields, name="另一人")),
            (member, dict(fields, domains=["verification"])),
            (member, dict(fields, projectId="P-" + lan.uid())),
        ):
            client = peer.Client(ip, port, room, actor, secret, allow_loopback=True)
            self.addCleanup(client.close)
            with self.assertRaises(ValueError):
                client.send(peer.PAIR, altered)

        # The same command in a fresh envelope is allowed. Replaying a packet is still forbidden.
        scope = room + "/" + member + peer.PAIR
        packet = peer.seal(secret, scope, fields)
        response = p.a.collab._receive(p.x, room, member, peer.PAIR, packet)
        self.assertEqual(peer.unseal(secret, peer.reply_scope(scope, packet), response, peer.Nonces()), receipt)
        with self.assertRaises(ValueError):
            p.a.collab._receive(p.x, room, member, peer.PAIR, packet)
        joined = call(p.b, "collabJoin", **args)
        self.assertEqual((joined["memberId"], joined["projectId"]), (member, fields["projectId"]))
        p.y = joined["projectId"]
        self.settle()
        self.assertEqual(p.logs(p.a, p.x), initial)
        self.assertEqual(p.b.collab.keys.get(room, member), p.a.collab.keys.get(room, member))
        self.assertFalse(p.b.collab._pending_joins)
        p.rt.invite["expires"] = time.monotonic() - 1
        with self.assertRaises(ValueError):
            p.a.collab._receive(p.x, room, member, peer.PAIR, peer.seal(secret, scope, fields))

    def test_rt09_lost_join_reply_binding_existing_project(self):
        self.lost_join(bind=True)

    def test_rt09_lost_join_reply_creating_new_project(self):
        self.lost_join(bind=False)


if __name__ == "__main__":
    unittest.main()
