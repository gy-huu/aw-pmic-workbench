"""V1.3 takeover, publication and co-design flows on isolated loopback desks."""

import hashlib
from threading import Event
import unittest
from unittest.mock import patch

if __package__:
    from . import test_core_collab as lan
    from .test_core_rt_sync import drawing_pin, outbox
else:
    import test_core_collab as lan
    from test_core_rt_sync import drawing_pin, outbox

import core_collab
import core_demand
import core_peer as peer
import core_store
import design_gate


call, pin, approve, wait_until = lan.call, lan.pin, lan.approve, lan.wait_until
DOMAINS = ["circuit", "layout", "architecture", "verification"]


class CollaborationV13(unittest.TestCase):
    def setUp(self):
        self.p = lan.Replication()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()

    def full_host(self):
        p = self.p
        host = call(p.a, "collabHost", projectId=p.x, ip="127.0.0.1", name="李工", domains=DOMAINS)
        p.li, p.port = host["memberId"], host["port"]
        p.rt = p.a.collab.rooms[p.x]
        return p.invite()

    def join_request(self, code, **options):
        p = self.p
        fields = dict(projectId=p.y, name="钱工", code=code, requestDomains=["layout"], note="申请接手版图")
        fields.update(options)
        p.qian = call(p.b, "collabJoin", **fields)["memberId"]

    def settle(self):
        p = self.p
        wait_until(lambda: not outbox(p.b, p.y))
        p.align()
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))
        host, peer_state = p.a.collab.snapshot(p.x), p.b.collab.snapshot(p.y)
        self.assertEqual(host["occupied"], peer_state["occupied"])
        self.assertEqual(host["takeovers"], peer_state["takeovers"])
        self.assertEqual(host["cardProposals"], peer_state["cardProposals"])
        return host

    def poll_before_push(self):
        p = self.p
        after = p.b.collab.snapshot(p.y)["lastSeq"]
        result = p.client().send(f"/peer/poll?after={after}&wait=0", dict(after=after, wait=0))
        with p.b.collab.lock:
            p.b.collab._ingest(p.b.collab.rooms[p.y], result)

    def assert_publication_rollback(self, command, item):
        # Even the receipt insert must succeed. Only COMMIT checks the deferred FK.
        p = self.p
        with p.b.store._open(write=True) as db:
            db.execute("""CREATE TABLE fail_at_commit(
                          pid TEXT REFERENCES projects(id) DEFERRABLE INITIALLY DEFERRED)""")
            db.execute("""CREATE TRIGGER fail_receipt AFTER INSERT ON requests
                          BEGIN INSERT INTO fail_at_commit VALUES('missing'); END""")
        try:
            gate = p.b.reviews.gate
            with patch.object(gate, "mark_published", wraps=gate.mark_published) as mark:
                with self.assertRaises(core_store.Conflict):
                    p.b.operate(command)
                mark.assert_not_called()
            self.assertFalse(gate.detail(p.y, item["id"])["shared"])
            self.assertFalse(outbox(p.b, p.y))
        finally:
            with p.b.store._open(write=True) as db:
                db.execute("DROP TRIGGER fail_receipt")
                db.execute("DROP TABLE fail_at_commit")

    def test_optional_host_publication_skips_private_paths_stale_cards_and_descendants(self):
        p = self.p

        def capture(body, **options):
            return call(p.a, "capture", projectId=p.x, body=body, state="active", **options)

        old = capture("原始约束")
        capture("依赖旧版", refs=[pin(old)])
        root = call(p.a, "revise", projectId=p.x, **pin(old), body="已核实约束", reason="新工况")
        child = capture("二级规则", refs=[pin(root)])
        leaf = capture("三级规则", refs=[pin(root), pin(child)])
        local = capture(r"本机目录 C:\private\project")
        capture("依赖本地目录", refs=[pin(local)])
        capture("私有来源", source=r"C:\private\source.txt")
        call(p.a, "capture", projectId=p.x, body="未核实草稿")
        host = dict(projectId=p.x, ip="127.0.0.1", port=0, name="李工", domains=["circuit"])
        with self.assertRaises(ValueError):
            call(p.a, "collabHost", **host, autoShareCards=1)
        call(p.a, "collabHost", **host, autoShareCards=True)
        events = p.logs(p.a, p.x)
        self.assertEqual([e["kind"] for e in events], ["seats.changed"] + ["card.published"] * 3)
        self.assertEqual([pin(e["payload"]) for e in events[1:]], [pin(root), pin(child), pin(leaf)])
        p.join(p.invite())
        self.settle()
        received = {c["id"]: c for c in p.b.view(p.y)["cards"]}
        self.assertEqual(set(received), {root["id"], child["id"], leaf["id"]})
        self.assertEqual(received[leaf["id"]]["refs"], [pin(root), pin(child)])
        self.assertEqual([c["rev"] for c in p.b.store.history(p.y, root["id"])], [2])

    def test_auto_refs_require_project_library_and_publish_each_dependency_once(self):
        p = self.p
        p.join()
        root = call(p.a, "capture", projectId=p.x, state="active", body="上游依据")
        mid = call(p.a, "capture", projectId=p.x, state="active", body="检查项", refs=[pin(root)])
        leaf = call(p.a, "capture", projectId=p.x, state="active", body="关联结论", refs=[pin(mid), pin(root)])
        data = dict(action="capture", shared=True, autoShareRefs=True)
        # Exercise the store callback even on versions predating the library input field.
        with p.a.store._open(write=True) as db:
            p.a.collab.on_store(db, dict(data, library="personal"), root)
            p.a.collab.on_store(db, data, dict(mid, library="personal"))
        self.assertEqual(len(p.logs(p.a, p.x)), 2)
        read_card = core_store._card

        def with_personal_root(row, *args):
            card = read_card(row, *args)
            return dict(card, library="personal") if card["id"] == root["id"] else card

        with patch.object(core_store, "_card", with_personal_root):
            with self.assertRaisesRegex(ValueError, "^团队项目知识不能直接引用仅限本机的本人知识，请先将该依据转入项目知识。$"):
                with p.a.store._open(write=True) as db:
                    p.a.collab.on_store(db, data, leaf)
        self.assertEqual(len(p.logs(p.a, p.x)), 2)
        with p.a.store._open(write=True) as db:
            p.a.collab.on_store(db, data, leaf)
        self.settle()
        self.assertEqual([pin(e["payload"]) for e in p.logs(p.a, p.x)[2:]], [pin(root), pin(mid), pin(leaf)])
        self.assertEqual(len(p.b.view(p.y)["cards"]), 3)

    def test_departed_uploaders_successor_can_answer_a_request_for_details(self):
        p = self.p
        p.join()
        card = lan.knowledge("必须核对输出纹波。")
        key = call(p.b, "proposeCard", projectId=p.y, card=card)["id"]
        self.settle()
        call(p.a, "decideCardProposal", projectId=p.x, id=key, decision="needs_detail", note="请明确适用范围")
        self.settle()
        supplement = dict(id=key, note="仅适用轻载", card=dict(card, scope="轻载"))
        with self.assertRaises(ValueError):
            call(p.a, "supplementCardProposal", projectId=p.x, **supplement)
        call(p.b, "collabLeave", projectId=p.y, to=p.li)
        wait_until(lambda: p.b.collab.snapshot(p.y)["paused"])
        self.assertIn("layout", p.a.collab.identity(p.x)["domains"])
        call(p.a, "supplementCardProposal", projectId=p.x, **supplement)
        (updated,) = p.a.collab.snapshot(p.x)["cardProposals"]
        self.assertEqual((updated["state"], updated["comments"][-1]["note"]), ("pending", "仅适用轻载"))
        c = p.start("C")
        pid = call(c, "collabJoin", code=p.invite(), name="王工", domains=["verification"])["projectId"]
        wait_until(lambda: not c.collab.snapshot(pid)["catchingUp"])
        self.assertEqual(c.collab.snapshot(pid)["cardProposals"], [updated])

    def test_full_host_join_request_and_topological_private_safe_bundle(self):
        p = self.p
        baseline = approve(p.a, p.x, "电路 V1", shared=False, domain="circuit", summary="前仿通过")

        def capture(body, **kw):
            return call(p.a, "capture", projectId=p.x, state="active", body=body, **kw)

        root = capture("接口规则")
        child = capture("派生约束", refs=[pin(root)])
        leaf = capture("第三层依据", refs=[pin(child), pin(root)])
        private = call(p.a, "capture", projectId=p.x, body="个人待核笔记")
        bad = capture(r"本机路径 C:\private\layout.gds")
        blocked = capture("依赖私有卡", refs=[pin(bad)])
        code = self.full_host()
        info = call(p.b, "collabInspect", code=code)
        self.assertEqual(info, dict(ok=True, name="隔离项目", domains=[], occupied=dict.fromkeys(DOMAINS, "李工")))
        self.join_request(code, domains=[])
        host = self.settle()
        self.assertEqual(p.b.collab.identity(p.y)["domains"], [])
        self.assertFalse(p.b.view(p.y)["cards"])
        self.assertFalse(p.b.reviews.gate.view(p.y))
        (ticket,) = host["takeovers"]
        self.assertRegex(ticket["id"], "^TKO-[a-f0-9]{32}$")
        self.assertEqual((ticket["state"], ticket["domain"], ticket["note"]), ("pending", "layout", "申请接手版图"))
        self.assertEqual((ticket["fromMemberId"], ticket["fromName"]), (p.qian, "钱工"))
        self.assertEqual((ticket["ownerMemberId"], ticket["ownerName"]), (p.li, "李工"))
        with self.assertRaisesRegex(ValueError, "职责域"):
            p.ask()
        with self.assertRaisesRegex(ValueError, "职责域"):
            call(p.b, "capture", projectId=p.y, body="没有席位", state="active", shared=True)
        with self.assertRaises(ValueError):
            call(p.b, "proposeCard", projectId=p.y, card=lan.knowledge("尚未获得职责域"))

        command = dict(action="collabTakeoverDecide", projectId=p.x, requestId=lan.uid(),
                       id=ticket["id"], decision="approve", note="请核对接口")
        result = p.a.operate(command)
        self.assertEqual(result, p.a.operate(command))
        self.assertEqual((result["bundledCards"], result["bundledMaterials"]), (3, 1))
        host = self.settle()
        (ticket,) = host["takeovers"]
        self.assertEqual((ticket["state"], ticket["decisionNote"]), ("approved", "请核对接口"))
        self.assertEqual((ticket["bundledCards"], ticket["bundledMaterials"]), (3, 1))
        self.assertEqual(host["occupied"]["layout"], dict(memberId=p.qian, name="钱工"))
        self.assertEqual(p.b.collab.identity(p.y)["domains"], ["layout"])
        self.assertEqual(p.a.collab.identity(p.x)["domains"], ["circuit", "architecture", "verification"])
        events = p.logs(p.a, p.x)
        self.assertEqual([e["kind"] for e in events], [
            "seats.changed", "seats.changed", "takeover.requested",
            "card.published", "card.published", "card.published", "material.published", "takeover.decided",
        ])
        clean = [root["id"], child["id"], leaf["id"]]
        self.assertEqual([e["payload"]["id"] for e in events[3:6]], clean)
        self.assertEqual(events[-2]["payload"]["id"], baseline["id"])
        self.assertEqual(events[-1]["payload"]["bundledCards"], 3)
        received = p.b.view(p.y)["cards"]
        self.assertCountEqual([c["id"] for c in received], clean)
        self.assertTrue(all(c["peerReadOnly"] for c in received))
        remote = p.b.reviews.detail(p.y, baseline["id"])
        self.assertEqual((remote["origin"], remote["sha"], remote["major"]), ("peer", baseline["sha"], 1))
        local = {c["id"]: c for c in p.a.view(p.x)["cards"]}
        for card in (private, bad, blocked):
            self.assertFalse(local[card["id"]].get("shared"))
            self.assertNotIn(card["id"], str(events))
        self.assertNotIn("private", str(events))

    def test_join_validation_mixed_claims_and_competing_requests(self):
        p = self.p
        for invalid in ([], ["layout"] * 2, ["other"], DOMAINS + ["layout"]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                call(p.a, "collabHost", projectId=p.x, ip="127.0.0.1", name="李工", domains=invalid)
        code = p.host()
        for bad in (
            dict(requestDomains=[]), dict(requestDomains="circuit"), dict(requestDomains=[[]]),
            dict(requestDomains=["circuit", "circuit"]), dict(requestDomains=["circuit"], domains=["circuit"]),
            dict(requestDomains=["layout"]), dict(requestDomains=["unknown"]), dict(domains="layout"),
            dict(requestDomains=["circuit"], note="字" * 501), dict(requestDomains=["circuit"], note=r"C:\secret"),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.join_request(code, **bad)
        self.assertEqual(len(p.logs(p.a, p.x)), 1)
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, domain="architecture", op="assign")
        self.join_request(code, domains=["layout"], requestDomains=["architecture", "circuit"])
        self.settle()
        with self.assertRaisesRegex(ValueError, "已提交"):
            call(p.b, "collabTakeoverRequest", projectId=p.y, domain="architecture")
        c = p.start("C")
        other = call(c, "collabJoin", name="王工", code=p.invite(), requestDomains=["architecture"])
        pid = other["projectId"]
        wait_until(lambda: len(p.a.collab.snapshot(p.x)["takeovers"]) == 3)
        tickets = p.a.collab.snapshot(p.x)["takeovers"]
        self.assertEqual(tickets, sorted(tickets, key=lambda t: (t["updatedAt"], t["id"]), reverse=True))
        winner = next(t for t in tickets if t["fromMemberId"] == p.qian and t["domain"] == "architecture")
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=winner["id"], decision="approve")
        host = self.settle()
        wait_until(lambda: c.collab.snapshot(pid)["lastSeq"] == host["lastSeq"])
        self.assertEqual(c.collab.snapshot(pid)["takeovers"], host["takeovers"])
        loser = next(t for t in host["takeovers"] if t["fromMemberId"] == other["memberId"])
        self.assertEqual((loser["state"], loser["decisionNote"]), ("declined", "该职责域已移交其他成员。"))
        self.assertEqual([t["domain"] for t in host["takeovers"] if t["state"] == "pending"], ["circuit"])
        self.assertEqual(p.b.collab.identity(p.y)["domains"], ["layout", "architecture"])

    def test_release_during_pairing_does_not_strand_a_zero_seat_member(self):
        p = self.p
        code = self.full_host()
        send = peer.Client.send

        def release_before_join(client, path, fields):
            if path == peer.PAIR and fields["op"] == "join":
                call(p.a, "collabSeat", projectId=p.x, memberId=p.li, domain="layout", op="release")
            return send(client, path, fields)

        with patch.object(peer.Client, "send", release_before_join):
            with self.assertRaisesRegex(ValueError, "配对失败"):
                self.join_request(code)
        self.assertEqual(len(p.a.collab.snapshot(p.x)["members"]), 1)
        self.assertFalse(p.b.collab.rooms)
        p.join(code)
        self.assertEqual(self.settle()["occupied"]["layout"]["memberId"], p.qian)

    def test_zero_seat_join_binds_existing_local_work_only_after_transfer(self):
        p = self.p
        own = approve(p.b, p.y, "本机版图初稿", shared=False, domain="layout")
        self.join_request(self.full_host())
        (ticket,) = self.settle()["takeovers"]
        self.assertFalse(p.b.reviews.gate.detail(p.y, own["id"])["ownerId"])
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=ticket["id"], decision="approve")
        self.settle()
        wait_until(lambda: p.b.reviews.gate.detail(p.y, own["id"])["ownerId"] == p.qian)
        self.assertFalse(p.a.reviews.gate.view(p.x))
        call(p.b, "shareMaterial", projectId=p.y, **pin(own), sha=own["sha"])
        self.settle()
        self.assertEqual(p.a.reviews.gate.detail(p.x, own["id"])["ownerId"], p.qian)

    def test_host_removes_only_zero_domain_members_and_closes_their_requests(self):
        p = self.p
        p.join()
        for member in (p.li, p.qian, "M-" + lan.uid()):
            with self.subTest(member=member), self.assertRaisesRegex(ValueError, "主机不可移除"):
                call(p.a, "collabSeat", projectId=p.x, memberId=member, op="remove")
        for i, extra in enumerate(({}, dict(domain=""))):
            c = p.start(f"waiting-{i}")
            guest = call(c, "collabJoin", name="王工", code=p.invite(), requestDomains=["layout"])
            key = guest["memberId"]
            wait_until(lambda: len(p.a.collab.snapshot(p.x)["takeovers"]) == i + 1)
            self.settle()
            with self.assertRaisesRegex(ValueError, "仅主机"):
                call(p.b, "collabSeat", projectId=p.y, memberId=key, op="remove")
            call(p.a, "collabSeat", projectId=p.x, memberId=key, op="remove", **extra)
            host = self.settle()
            self.assertNotIn(key, [m["memberId"] for m in host["members"]])
            ticket = next(t for t in host["takeovers"] if t["fromMemberId"] == key)
            self.assertEqual((ticket["state"], ticket["decisionNote"]), ("declined", "职责席位已调整，原接手申请已关闭。"))
            self.assertEqual(ticket["updatedAt"], max(ticket["at"], p.logs(p.a, p.x)[-1]["at"]))
            wait_until(lambda: c.collab.snapshot(guest["projectId"])["paused"])

    def test_forced_release_archives_offline_work_and_restores_confirmed_demands(self):
        p = self.p
        p.join()
        key = p.ask()["id"]
        self.settle()
        confirmed = p.b.collab.snapshot(p.y)["demands"]
        call(p.b, "collabPause", projectId=p.y)
        call(p.b, "demand", projectId=p.y, id=key, op="comment", note="离线留言")
        p.ask(title="离线新单")
        with patch.object(p.b.collab, "_rebuild_demands", wraps=p.b.collab._rebuild_demands) as rebuild:
            self.poll_before_push()
            rebuild.assert_not_called()
        queued = [e for _, e in outbox(p.b, p.y)]
        self.assertEqual(len(queued), 2)
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        call(p.b, "collabSync", projectId=p.y)
        wait_until(lambda: p.b.collab.snapshot(p.y)["paused"])
        for restart in (False, True):
            if restart:
                p.b.close()
                p.b = p.start("B")
            current = p.b.collab.snapshot(p.y)
            self.assertTrue(current["paused"])
            self.assertNotIn(p.qian, [m["memberId"] for m in current["members"]])
            self.assertEqual(current["demands"], confirmed)
            self.assertEqual(outbox(p.b, p.y), [("blocked", e) for e in queued])

    def test_leave_cancels_pending_takeovers_on_both_sides_without_approving_the_recipient(self):
        p = self.p
        p.join()
        call(p.a, "collabSeat", projectId=p.x, op="assign", domain="architecture", memberId=p.li)
        self.settle()
        approved = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="architecture")["id"]
        self.settle()
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=approved, decision="approve")
        self.settle()
        owner = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        requester = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="circuit")["id"]
        c = p.start("C")
        pid = call(c, "collabJoin", code=p.invite(), name="王工", domains=["verification"],
                   requestDomains=["circuit"])["projectId"]
        wait_until(lambda: len(p.a.collab.snapshot(p.x)["takeovers"]) == 4)
        before = self.settle()
        unrelated = next(t for t in before["takeovers"] if t["fromName"] == "王工")
        call(p.b, "collabLeave", projectId=p.y, to=p.li)
        wait_until(lambda: p.b.collab.snapshot(p.y)["paused"])
        after = p.a.collab.snapshot(p.x)
        wait_until(lambda: c.collab.snapshot(pid)["lastSeq"] == after["lastSeq"])
        tickets = {t["id"]: t for t in after["takeovers"]}
        self.assertEqual(tickets[approved]["state"], "approved")
        self.assertEqual(tickets[unrelated["id"]], unrelated)
        self.assertEqual(after["history"][0]["domains"], ["layout", "architecture"])
        self.assertEqual(after["history"][2]["domains"], ["layout"], "入席记录保留当时的职责域")
        for key in (owner, requester):
            self.assertEqual(tickets[key]["state"], "declined")
            self.assertIn("退出团队", tickets[key]["decisionNote"])
            with self.assertRaisesRegex(ValueError, "已处理"):
                call(p.a, "collabTakeoverDecide", projectId=p.x, id=key, decision="approve")
        for svc, project in ((p.a, p.x), (p.b, p.y), (c, pid)):
            for seats_only in (True, False):
                with svc.collab.lock, svc.store._open(write=True) as db:
                    svc.collab._rebuild_demands(db, project, restore_seats_only=seats_only)
                state = svc.collab.snapshot(project)
                for field in ("takeovers", "occupied", "history"):
                    self.assertEqual(state[field], after[field])

    def test_zero_domain_requester_can_leave_without_sharing_private_materials(self):
        p = self.p
        call(p.b, "capture", projectId=p.y, body="本机私稿", state="active")
        self.join_request(self.full_host())
        self.settle()
        call(p.b, "collabLeave", projectId=p.y)
        wait_until(lambda: p.b.collab.snapshot(p.y)["paused"])
        state = p.a.collab.snapshot(p.x)
        self.assertEqual(state["history"][0]["domains"], [])
        self.assertEqual(state["takeovers"][0]["state"], "declined")
        self.assertFalse(p.a.view(p.x)["cards"])
        self.assertEqual(len(p.b.view(p.y)["cards"]), 1)
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))

    def test_offline_leave_restarts_in_order_and_falls_back_if_recipient_has_left(self):
        p = self.p
        p.join()
        c = p.start("C")
        receipt = call(c, "collabJoin", code=p.invite(), name="王工", domains=["verification"])
        z = receipt["projectId"]
        wait_until(lambda: not c.collab.snapshot(z)["catchingUp"])
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        target = call(p.b, "capture", projectId=p.y, body="退出前的指标", kind="target", state="active", shared=True)
        command = dict(action="collabLeave", requestId=lan.uid(), projectId=p.y, to=receipt["memberId"])
        answer = p.b.operate(command)
        self.assertEqual(p.b.operate(command), answer)
        with self.assertRaisesRegex(ValueError, "已申请退出"):
            call(p.b, "collabLeave", projectId=p.y)
        with self.assertRaisesRegex(ValueError, "已申请退出"):
            call(p.b, "collabTakeoverRequest", projectId=p.y, domain="circuit")
        self.assertEqual([e["kind"] for _, e in outbox(p.b, p.y)], ["card.published", "member.left"])
        self.assertEqual(p.a.collab.snapshot(p.x)["occupied"]["layout"]["memberId"], p.qian)
        call(c, "collabLeave", projectId=z)
        wait_until(lambda: c.collab.snapshot(z)["paused"])
        p.b.close()
        p.b = p.start("B")
        wait_until(lambda: p.b.collab.snapshot(p.y)["paused"])
        self.assertEqual(p.b.operate(command), answer)
        self.assertFalse(outbox(p.b, p.y))
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))
        self.assertEqual(p.a.store.history(p.x, target["id"])[0]["kind"], "target")
        host = p.a.collab.snapshot(p.x)
        self.assertEqual(host["history"], p.b.collab.snapshot(p.y)["history"])
        self.assertEqual([e["to"] for e in host["history"][:2]], ["李工", "李工"])
        self.assertEqual(host["occupied"]["layout"]["memberId"], p.li)
        self.assertEqual(host["occupied"]["verification"]["memberId"], p.li)

    def test_leave_retries_lost_receipt_and_replays_only_through_own_exit(self):
        p = self.p
        p.join()
        call(p.b, "collabPause", projectId=p.y)
        call(p.b, "collabLeave", projectId=p.y)
        ((state, leave),) = outbox(p.b, p.y)
        self.assertEqual(state, "pending")
        with p.a.collab.lock, p.a.store._open(write=True) as db:
            for i in range(65):
                p.a.collab._emit(db, p.x, "project.goal", dict(name="隔离项目", goal="VREF 目标", reason=str(i)))
        client = p.client()
        for _ in range(2):
            self.assertEqual(client.send(peer.PUSH, leave), {"seq": 68})
        before = p.logs(p.a, p.x)
        call(p.a, "capture", projectId=p.x, body="离开后", state="active", shared=True)
        path = "/peer/poll?after=66&wait=0"
        self.assertEqual(client.send(path, dict(after=66, wait=0)), {"released": True})
        self.assertEqual(client.send(path, dict(after=66, wait=0, leaveId="E-" + lan.uid())), {"released": True})
        final = client.send(path, dict(after=66, wait=0, leaveId=leave["eventId"]))
        self.assertEqual([e["seq"] for e in final["events"]], [67, 68])
        self.assertEqual(final["online"], [])
        self.assertEqual(client.send("/peer/poll?after=68&wait=0", dict(after=68, wait=0)), {"released": True})
        call(p.b, "collabSync", projectId=p.y)
        wait_until(lambda: p.b.collab.snapshot(p.y)["paused"])
        self.assertEqual(p.logs(p.b, p.y), before)
        self.assertFalse(outbox(p.b, p.y))
        self.assertFalse(p.b.view(p.y)["cards"])

    def test_seat_assignment_binds_existing_work_on_first_domain(self):
        p = self.p
        own = approve(p.b, p.y, "旧版图", shared=False, domain="layout")
        self.join_request(p.host(), requestDomains=["circuit"])
        (ticket,) = self.settle()["takeovers"]
        self.assertFalse(p.b.reviews.gate.detail(p.y, own["id"])["ownerId"])
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, domain="layout", op="assign")
        self.assertEqual(self.settle()["takeovers"], [ticket])
        wait_until(lambda: p.b.reviews.gate.detail(p.y, own["id"])["ownerId"] == p.qian)
        call(p.b, "shareMaterial", projectId=p.y, **pin(own), sha=own["sha"])
        self.settle()
        self.assertEqual(p.a.reviews.gate.detail(p.x, own["id"])["ownerId"], p.qian)

    def test_seat_snapshot_reconciles_only_affected_tickets_on_host_and_replay(self):
        p = self.p
        self.join_request(self.full_host(), requestDomains=["layout", "architecture", "circuit"])
        initial = {t["domain"]: t for t in self.settle()["takeovers"]}
        # A single roster snapshot can directly transfer one seat and vacate another.
        with p.a.collab.lock, p.a.store._open(write=True) as db:
            roster = core_collab._room(db, p.x)["roster"]
            roster[p.li]["domains"] = ["circuit", "verification"]
            roster[p.qian]["domains"] = ["layout"]
            with patch.object(core_collab, "_now", return_value="2000-01-01T00:00:00+00:00"):
                p.a.collab._seat_event(db, p.x, roster)
        current = {t["domain"]: t for t in self.settle()["takeovers"]}
        self.assertEqual(current["layout"], dict(
            initial["layout"], state="approved", decisionNote="职责席位已直接分配给申请人。"
        ))
        self.assertEqual(current["architecture"], dict(
            initial["architecture"], state="declined", decisionNote="职责席位已调整，原接手申请已关闭。"
        ))
        self.assertEqual(current["circuit"], initial["circuit"])
        with p.b.collab.lock, p.b.store._open(write=True) as db:
            p.b.collab._rebuild_demands(db, p.y, restore_seats_only=True)
        self.assertEqual({t["domain"]: t for t in p.b.collab.snapshot(p.y)["takeovers"]}, current)

    def test_primary_domain_transfer_keeps_new_cards_editable_by_author(self):
        p = self.p
        self.join_request(self.full_host(), requestDomains=["circuit"])
        (ticket,) = self.settle()["takeovers"]
        card = call(p.a, "capture", projectId=p.x, body="待共享的约束", state="active")
        result = call(p.a, "collabTakeoverDecide", projectId=p.x, id=ticket["id"], decision="approve")
        self.assertEqual(result["bundledCards"], 1)
        self.settle()
        self.assertEqual(p.a.view(p.x)["cards"][0]["domain"], "layout")
        edit = call(p.a, "revise", projectId=p.x, **pin(card), body="修订后的约束", reason="更新")
        call(p.a, "retire", projectId=p.x, **pin(edit), reason="停用")
        self.settle()
        history = p.b.store.history(p.y, card["id"])
        self.assertEqual([(r["domain"], r["state"]) for r in history],
                         [("layout", "active"), ("layout", "active"), ("layout", "retired")])

    def test_author_reanchors_already_shared_card_after_transferring_primary_domain(self):
        p = self.p
        p.join(domains=["layout", "verification"])
        card = call(p.b, "capture", projectId=p.y, body="已共享", state="active", shared=True)
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        self.assertEqual(p.b.view(p.y)["cards"][0]["domain"], "layout")
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        call(p.b, "revise", projectId=p.y, **pin(card), body="作者继续核对", reason="移交后修订")
        ((state, event),) = outbox(p.b, p.y)
        self.assertEqual((state, event["memberId"], event["payload"]["domain"]), ("pending", p.qian, "verification"))
        head = p.b.view(p.y)["cards"][0]
        self.assertEqual((head["domain"], head["rev"], head["sharedFromRev"]), ("verification", 2, 1))

    def test_decline_last_host_domain_and_validation_before_bundling(self):
        p = self.p
        p.join()
        card = call(p.a, "capture", projectId=p.x, body="未交接的规则", state="active")
        item = approve(p.a, p.x, "仍需保密", shared=False)
        for domain in ("verification", "layout", "other"):
            with self.assertRaises(ValueError):
                call(p.b, "collabTakeoverRequest", projectId=p.y, domain=domain)
        key = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="circuit", note="可代管")["id"]
        self.settle()
        with self.assertRaisesRegex(ValueError, "负责人"):
            call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        with self.assertRaisesRegex(ValueError, "主机至少需要保留一个职责域"):
            call(p.a, "collabTakeoverDecide", projectId=p.x, id=key, decision="approve")
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=key, decision="decline", note="暂不移交")
        (ticket,) = self.settle()["takeovers"]
        self.assertEqual((ticket["state"], ticket["decisionNote"]), ("declined", "暂不移交"))
        self.assertEqual((ticket["bundledCards"], ticket["bundledMaterials"]), (0, 0))
        self.assertEqual(p.b.collab.identity(p.y)["domains"], ["layout"])
        with self.assertRaisesRegex(ValueError, "已处理"):
            call(p.a, "collabTakeoverDecide", projectId=p.x, id=key, decision="approve")
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, domain="verification", op="assign")
        retry = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="circuit")["id"]
        self.settle()
        with self.assertRaisesRegex(ValueError, "脱敏"):
            call(p.a, "collabTakeoverDecide", projectId=p.x, id=retry, decision="approve", note=r"C:\local\file")
        self.assertFalse(p.a.reviews.gate.detail(p.x, item["id"])["shared"])
        self.assertFalse(next(c for c in p.a.view(p.x)["cards"] if c["id"] == card["id"]).get("shared"))
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=retry, decision="approve")
        self.settle()
        self.assertEqual(p.a.collab.identity(p.x)["domains"], ["verification"])
        self.assertEqual(p.b.collab.identity(p.y)["domains"], ["layout", "circuit"])

    def test_initial_multibatch_join_survives_restart_before_own_seat(self):
        p = self.p
        code = p.host()
        with p.a.collab.lock, p.a.store._open(write=True) as db:
            for i in range(65):
                goal = dict(name="隔离项目", goal="VREF 目标", reason=f"历史记录 {i}")
                p.a.collab._emit(db, p.x, "project.goal", goal)
        with patch.object(p.b.collab, "_replicate", lambda *args: None):
            self.join_request(code, requestDomains=["circuit"])
        ((state, request),) = outbox(p.b, p.y)
        self.assertEqual((state, request["kind"], request["memberId"]), ("pending", "takeover.requested", p.qian))
        self.assertEqual(request["payload"]["ownerMemberId"], p.li)
        batch = p.client().send("/peer/poll?after=0&wait=0", dict(after=0, wait=0))
        with p.b.collab.lock:
            p.b.collab._ingest(p.b.collab.rooms[p.y], batch)
        partial = p.b.collab.snapshot(p.y)
        self.assertEqual((partial["lastSeq"], partial["pending"], partial["blocked"]), (64, 1, 0))
        self.assertTrue(partial["catchingUp"])
        self.assertNotIn(p.qian, [m["memberId"] for m in partial["members"]])
        p.b.close()
        p.b = p.start("B")
        host = self.settle()
        self.assertEqual(host["lastSeq"], 68)
        self.assertEqual(host["takeovers"][0]["id"], request["payload"]["id"])
        self.assertEqual(p.logs(p.a, p.x)[-1], request)

    def test_sent_request_survives_earlier_poll_then_own_echo_and_decline(self):
        p = self.p
        p.join()
        call(p.b, "collabPause", projectId=p.y)
        call(p.a, "capture", projectId=p.x, body="独立卡", state="active", shared=True)
        client = p.client()
        earlier = client.send("/peer/poll?after=2&wait=0", dict(after=2, wait=0))
        key = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="circuit")["id"]
        ((_, event),) = outbox(p.b, p.y)
        for _ in range(2):
            self.assertEqual(client.send(peer.PUSH, event), {"seq": 4})
        with p.b.store._open(write=True) as db:
            db.execute("UPDATE collab_outbox SET state='sent' WHERE project=?", (p.y,))
        with p.b.collab.lock:
            p.b.collab._ingest(p.b.collab.rooms[p.y], earlier)
        (ticket,) = p.b.collab.snapshot(p.y)["takeovers"]
        self.assertEqual((ticket["state"], ticket["id"]), ("pending", key))
        self.assertEqual(outbox(p.b, p.y), [("sent", event)])
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=key, decision="decline", note="仍由我负责")
        call(p.b, "collabSync", projectId=p.y)
        (ticket,) = self.settle()["takeovers"]
        self.assertEqual((ticket["decisionNote"], ticket["state"]), ("仍由我负责", "declined"))

    def test_non_host_offline_approval_keeps_member_and_replays_historical_demands(self):
        p = self.p
        p.join()
        demand = p.ask(p.a)["id"]
        self.settle()
        call(p.b, "demand", projectId=p.y, id=demand, op="accept")
        self.settle()
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        card = call(p.b, "capture", projectId=p.y, state="active", body="版图接口规则")
        milestone = approve(p.b, p.y, "版图 V1", shared=False)
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        self.assertEqual(p.b.collab.identity(p.y)["domains"], [])
        self.assertEqual(p.a.collab.snapshot(p.x)["occupied"]["layout"]["memberId"], p.qian)
        self.assertEqual([e["kind"] for _, e in outbox(p.b, p.y)],
                         ["card.published", "material.published", "takeover.decided"])

        # The host logs another request while the previous holder is offline.
        c = p.start("C")
        pid = call(c, "collabJoin", code=p.invite(), name="王工", requestDomains=["layout"])["projectId"]
        wait_until(lambda: len(p.a.collab.snapshot(p.x)["takeovers"]) == 2)
        p.b.close()
        p.b = p.start("B")
        host = self.settle()
        wait_until(lambda: c.collab.snapshot(pid)["lastSeq"] == host["lastSeq"])
        self.assertEqual(host["occupied"]["layout"]["memberId"], p.li)
        self.assertEqual(next(m for m in host["members"] if m["memberId"] == p.qian)["domains"], [])
        self.assertFalse(p.b.collab.snapshot(p.y)["paused"])
        self.assertEqual(c.collab.snapshot(pid)["takeovers"], host["takeovers"])
        self.assertEqual(p.a.reviews.gate.detail(p.x, milestone["id"])["origin"], "peer")
        self.assertTrue(next(x for x in p.a.view(p.x)["cards"] if x["id"] == card["id"])["peerReadOnly"])
        for svc, project in ((p.a, p.x), (p.b, p.y), (c, pid)):
            snapshot = svc.collab.snapshot(project)
            self.assertEqual(snapshot["demands"][0]["state"], "accepted")
            self.assertCountEqual([t["state"] for t in snapshot["takeovers"]], ["approved", "declined"])
        again = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="layout")["id"]
        self.settle()
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=again, decision="approve")
        self.settle()
        self.assertEqual(p.b.collab.identity(p.y)["domains"], ["layout"])
        call(p.b, "demand", projectId=p.y, id=demand, op="comment", note="重新接手")
        self.assertEqual(self.settle()["demands"][0]["comments"][-1]["note"], "重新接手")

    def test_poll_before_push_replays_v1_delivery_before_bundled_v2(self):
        p = self.p
        p.join()
        demand = p.ask(p.a)["id"]
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "demand", projectId=p.y, id=demand, op="accept")
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        first = approve(p.b, p.y, "版图", shared=False)
        call(p.b, "demand", projectId=p.y, id=demand, op="deliver", materialId=first["id"], note="交付 V1")
        latest = approve(p.b, p.y, "版图", shared=False, baseHash=first["sha"])
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        self.assertFalse(p.b.reviews.gate.detail(p.y, first["id"])["isCurrent"])
        queued = outbox(p.b, p.y)
        self.assertEqual([e["payload"]["id"] for _, e in queued], [first["id"], demand, latest["id"], key])
        replica = p.b.collab
        for state in ("pending", "sent"):
            if state == "sent":
                publication = queued[0][1]
                self.assertIn("seq", p.client().send(peer.PUSH, publication))
                with p.b.store._open(write=True) as db:
                    db.execute(
                        "UPDATE collab_outbox SET state='sent' WHERE project=? AND event_id=?",
                        (p.y, publication["eventId"]),
                    )
            with replica.lock, patch.object(replica.gate, "detail", side_effect=AssertionError("使用了未来版本")):
                replica._ingest(replica.rooms[p.y], dict(events=[], online=[]))
            self.assertEqual([s for s, _ in outbox(p.b, p.y)], [state, "pending", "pending", "pending"])
            (ticket,) = replica.snapshot(p.y)["demands"]
            self.assertEqual((ticket["state"], ticket["resolvedMaterial"]), ("delivered", drawing_pin(first)))
            self.assertEqual(replica.identity(p.y)["domains"], [])
        call(p.b, "collabSync", projectId=p.y)
        (remote,) = self.settle()["demands"]
        self.assertEqual(remote, dict(ticket, projectId=p.x))
        self.assertTrue(p.a.reviews.gate.detail(p.x, latest["id"])["isCurrent"])

    def test_bundle_skips_quarantined_subject_owned_by_another_publisher(self):
        p = self.p
        local = approve(p.b, p.y, "ＢＧ", shared=False, domain="layout")
        code = p.host()
        original = approve(p.a, p.x, "bg")
        p.join(code)
        self.assertEqual(p.b.collab.snapshot(p.y)["conflicts"], [2])
        other = approve(p.b, p.y, "独立版图", shared=False)
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        result = call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        self.assertEqual(result["bundledMaterials"], 1)
        (ticket,) = self.settle()["takeovers"]
        self.assertEqual((ticket["state"], ticket["bundledMaterials"]), ("approved", 1))
        self.assertFalse(p.b.reviews.gate.detail(p.y, local["id"])["shared"])
        self.assertCountEqual([m["id"] for m in p.a.reviews.gate.view(p.x)], [original["id"], other["id"]])

    def test_plain_share_and_delivery_marks_wait_for_commit(self):
        p = self.p
        p.join()
        key = p.ask(p.a)["id"]
        self.settle()
        call(p.b, "demand", projectId=p.y, id=key, op="accept")
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        candidate = lan.stage(p.b, p.y, "未批准图纸")
        with self.assertRaisesRegex(ValueError, "已批准"):
            call(p.b, "shareMaterial", projectId=p.y, **pin(candidate), sha=candidate["sha"])
        self.assertFalse(outbox(p.b, p.y))
        item = approve(p.b, p.y, "版图交付", shared=False)
        share = dict(action="shareMaterial", projectId=p.y, requestId=lan.uid(), **pin(item), sha=item["sha"])
        deliver = dict(action="demand", projectId=p.y, requestId=lan.uid(), id=key,
                       op="deliver", note="交付", materialId=item["id"])
        for command in (share, deliver):
            self.assert_publication_rollback(command, item)
        self.assertEqual(p.b.collab.snapshot(p.y)["demands"][0]["state"], "accepted")
        p.b.operate(deliver)
        self.assertTrue(p.b.reviews.gate.detail(p.y, item["id"])["shared"])
        call(p.b, "collabSync", projectId=p.y)
        self.assertEqual(self.settle()["demands"][0]["state"], "delivered")

    def test_takeover_marks_only_committed_materials_even_when_last_seat_moves(self):
        p = self.p
        p.join()
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        item, skipped = [approve(p.b, p.y, s, shared=False) for s in ("有效图纸", "未能交接")]
        command = dict(
            action="collabTakeoverDecide", projectId=p.y, id=key, decision="approve", requestId=lan.uid()
        )
        self.assert_publication_rollback(command, item)
        self.assertEqual(p.b.collab.identity(p.y)["domains"], ["layout"])
        self.assertEqual(p.b.collab.snapshot(p.y)["takeovers"][0]["state"], "pending")
        publish = p.b.collab.publish_material

        def fail_one(db, pid, material, *args, **options):
            publish(db, pid, material, *args, **options)
            if material == skipped["id"]:
                raise core_store.Conflict("撤销单份图纸")

        gate = p.b.reviews.gate
        with patch.object(p.b.collab, "publish_material", fail_one), patch.object(
            gate, "mark_published", wraps=gate.mark_published
        ) as mark:
            answer = p.b.operate(command)
            self.assertEqual(answer["bundledMaterials"], 1)
            self.assertEqual(p.b.operate(command), answer)
            mark.assert_called_once_with(p.y, item["id"], item["rev"], item["sha"])
        self.assertTrue(gate.detail(p.y, item["id"])["shared"])
        self.assertFalse(gate.detail(p.y, skipped["id"])["shared"])
        self.assertEqual(gate.identity(p.y)["domains"], [])
        self.assertEqual([e["payload"]["id"] for _, e in outbox(p.b, p.y)], [item["id"], key])
        call(p.b, "collabSync", projectId=p.y)
        self.settle()

    def test_interrupted_post_commit_marks_resume_on_retry_and_restart_without_new_events(self):
        p = self.p
        p.join()
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        source = approve(p.b, p.y, "发起图纸", shared=False)
        bundled = approve(p.b, p.y, "随移交共享", shared=False)

        def interrupt(command, item):
            gate = p.b.reviews.gate
            with patch.object(gate, "mark_published", side_effect=design_gate.StorageError("写入中断")):
                with self.assertRaisesRegex(design_gate.StorageError, "写入中断"):
                    p.b.operate(command)
            self.assertFalse(gate.detail(p.y, item["id"])["shared"])
            self.assertEqual(gate.identity(p.y)["domains"], p.b.collab.identity(p.y)["domains"])

        opening = dict(
            action="collabCoSync", projectId=p.y, materialId=source["id"], requestId=lan.uid(),
            demand=dict(toDomain="circuit", title="接口", body="核对"),
        )
        interrupt(opening, source)
        queued = outbox(p.b, p.y)
        self.assertEqual([e["kind"] for _, e in queued], ["material.published", "demand.opened"])
        self.assertEqual(p.b.operate(opening)["id"], queued[-1][1]["payload"]["id"])
        self.assertEqual(outbox(p.b, p.y), queued)
        self.assertTrue(p.b.reviews.gate.detail(p.y, source["id"])["shared"])

        decision = dict(
            action="collabTakeoverDecide", projectId=p.y, id=key, decision="approve", requestId=lan.uid()
        )
        interrupt(decision, bundled)
        self.assertEqual(p.b.collab.identity(p.y)["domains"], [])
        queued = [e for _, e in outbox(p.b, p.y)]
        self.assertEqual([e["kind"] for e in queued],
                         ["material.published", "demand.opened", "material.published", "takeover.decided"])
        p.b.close()
        p.b = p.start("B")
        self.settle()
        self.assertEqual(p.logs(p.a, p.x)[-4:], queued)
        self.assertTrue(p.b.reviews.gate.detail(p.y, bundled["id"])["shared"])
        self.assertEqual(p.b.reviews.gate.identity(p.y)["domains"], [])
        with p.b.store._open() as db:
            self.assertFalse(db.execute("SELECT 1 FROM collab_pending_marks").fetchone())

    def test_bundle_retries_blocked_parent_before_child_and_skips_failed_branch(self):
        p = self.p
        p.join(domains=["layout", "verification"])
        parents = [
            call(p.b, "capture", projectId=p.y, state="active", body=s, shared=True) for s in ("甲", "乙")
        ]
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        edits = [call(p.b, "revise", projectId=p.y, **pin(c), body="新依据", reason="修订") for c in parents]
        with p.b.store._open(write=True) as db:
            db.execute("UPDATE collab_outbox SET state='blocked' WHERE project=?", (p.y,))
        children = [
            call(p.b, "capture", projectId=p.y, state="active", body="下游", refs=[pin(c)]) for c in edits
        ]
        publish = p.b.collab._publish_card

        def fail_second(db, pid, card, *args, **options):
            publish(db, pid, card, *args, **options)
            if card == parents[1]["id"]:
                raise core_store.Conflict("撤销第二条分支")

        with patch.object(p.b.collab, "_publish_card", fail_second):
            result = call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        self.assertEqual(result["bundledCards"], 1)
        queued = outbox(p.b, p.y)
        self.assertEqual([(s, e["payload"]["id"]) for s, e in queued], [
            ("blocked", parents[1]["id"]), ("pending", parents[0]["id"]), ("pending", children[0]["id"]),
            ("pending", key),
        ])
        self.assertEqual([e["payload"]["domain"] for _, e in queued[1:3]], ["layout", "verification"])
        skipped = next(c for c in p.b.view(p.y)["cards"] if c["id"] == children[1]["id"])
        self.assertFalse(skipped.get("shared"))
        call(p.b, "collabSync", projectId=p.y)
        wait_until(lambda: outbox(p.b, p.y) == queued[:1])
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))
        self.assertEqual([c["rev"] for c in p.a.store.history(p.x, parents[0]["id"])], [1, 2])
        self.assertEqual(len(p.a.store.history(p.x, parents[1]["id"])), 1)

    def test_rejected_optimistic_decision_restores_roster_and_blocks_dependent_request(self):
        p = self.p
        p.join()
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        call(p.b, "collabTakeoverRequest", projectId=p.y, domain="layout")
        self.assertEqual(p.b.collab.identity(p.y)["domains"], [])
        with patch.object(p.a.collab, "_push", side_effect=core_store.Conflict("拒绝移交")) as push:
            call(p.b, "collabSync", projectId=p.y)
            wait_until(lambda: p.b.collab.snapshot(p.y)["blocked"] == 2)
            push.assert_called_once()
        current = p.b.collab.snapshot(p.y)
        self.assertEqual(current["takeovers"], p.a.collab.snapshot(p.x)["takeovers"])
        self.assertEqual(current["occupied"]["layout"]["memberId"], p.qian)
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="decline")
        wait_until(lambda: p.b.collab.snapshot(p.y)["lastSeq"] == 4)
        self.assertEqual(p.a.collab.snapshot(p.x)["takeovers"][0]["state"], "declined")
        self.assertEqual(p.logs(p.a, p.x), p.logs(p.b, p.y))

    def test_preempted_transfer_does_not_publish_its_private_bundle(self):
        p = self.p
        p.join(domains=["layout", "verification"])
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        card = call(p.b, "capture", projectId=p.y, body="随接手发布", state="active")
        item = approve(p.b, p.y, "移交附件", shared=False, domain="verification")
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        self.poll_before_push()
        self.assertEqual([state for state, _ in outbox(p.b, p.y)], ["blocked"] * 3)
        self.assertFalse(p.b.reviews.gate.detail(p.y, item["id"])["shared"])
        self.assertFalse(p.b.view(p.y)["cards"][0].get("shared"))
        call(p.b, "revise", projectId=p.y, **pin(card), body="继续私下核对", reason="修订")
        p.b.close()
        p.b = p.start("B")
        other = p.ask(fromDomain="verification")
        wait_until(lambda: p.a.collab.snapshot(p.x)["demands"])
        self.assertEqual(p.a.collab.snapshot(p.x)["demands"][0]["id"], other["id"])
        self.assertFalse(p.a.reviews.gate.view(p.x))
        self.assertFalse(p.a.view(p.x)["cards"])

    def test_independently_shared_child_keeps_queued_ancestors_after_transfer_is_blocked(self):
        p = self.p
        p.join(domains=["layout", "verification"])
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        root = call(p.b, "capture", projectId=p.y, body="上游", state="active")
        child = call(p.b, "capture", projectId=p.y, body="独立共享", state="active", refs=[pin(root)])
        call(p.b, "capture", projectId=p.y, body="仅随接手发布", state="active")
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        call(p.b, "shareCard", projectId=p.y, **pin(child))
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        self.poll_before_push()
        pending = [e["payload"]["id"] for s, e in outbox(p.b, p.y) if s == "pending"]
        self.assertEqual(pending, [root["id"], child["id"]])
        call(p.b, "collabSync", projectId=p.y)
        wait_until(lambda: len(p.a.view(p.x)["cards"]) == 2)
        self.assertCountEqual([c["id"] for c in p.a.view(p.x)["cards"]], pending)

    def test_blocked_cosync_suppresses_only_exclusively_dependent_materials(self):
        p = self.p
        code = p.host()
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, op="assign", domain="architecture")
        p.join(code)
        call(p.b, "collabPause", projectId=p.y)
        private, reused, manual = [approve(p.b, p.y, name, shared=False) for name in ("私有", "两单共用", "手动共享")]

        def sync(item, target):
            return call(p.b, "collabCoSync", projectId=p.y, materialId=item["id"],
                        demand=dict(toDomain=target, title="接口", body="核对"))

        for item in (private, reused, manual):
            sync(item, "architecture")
        live = sync(reused, "circuit")
        call(p.b, "shareMaterial", projectId=p.y, **pin(manual), sha=manual["sha"])
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, op="release", domain="architecture")
        self.poll_before_push()
        pending = [e["payload"]["id"] for s, e in outbox(p.b, p.y) if s == "pending"]
        self.assertEqual(pending, [reused["id"], manual["id"], live["id"]])
        self.assertFalse(p.b.reviews.gate.detail(p.y, private["id"])["shared"])
        call(p.b, "collabSync", projectId=p.y)
        wait_until(lambda: p.a.collab.snapshot(p.x)["demands"])
        self.assertCountEqual([m["id"] for m in p.a.reviews.gate.view(p.x)], [reused["id"], manual["id"]])
        self.assertEqual(p.a.collab.snapshot(p.x)["demands"][0]["id"], live["id"])

    def test_lost_ack_retries_exact_publication_after_consumer_is_blocked(self):
        p = self.p
        code = p.host()
        seat = dict(projectId=p.x, memberId=p.li, domain="architecture")
        call(p.a, "collabSeat", **seat, op="assign")
        p.join(code)
        call(p.b, "collabPause", projectId=p.y)
        item = approve(p.b, p.y, "发送中", shared=False)
        call(p.b, "collabCoSync", projectId=p.y, materialId=item["id"],
             demand=dict(toDomain="architecture", title="接口", body="核对"))
        (_, publication), (_, demand) = outbox(p.b, p.y)
        started, release = Event(), Event()
        attempts, receipts = [], []
        send = peer.Client.send

        def defer_reply(client, path, body):
            if path == peer.PUSH:
                with p.b.store._open() as db:
                    attempted = db.execute(
                        "SELECT attempted FROM collab_outbox WHERE project=? AND event_id=?",
                        (p.y, body["eventId"]),
                    ).fetchone()[0]
                attempts.append((attempted, body))
                if len(attempts) == 1:
                    started.set()
                    release.wait(8)
                    receipts.append(send(client, path, body))
                    raise OSError("主机提交后回执丢失")
                return send(client, path, body)
            result = send(client, path, body)
            # Force a retry before the poll lane can recover the lost acknowledgement.
            if len(attempts) < 2 and any(e["event"] == publication for e in result["events"]):
                raise OSError("推迟本机回声")
            return result

        with patch.object(peer.Client, "send", defer_reply):
            try:
                call(p.b, "collabSync", projectId=p.y)
                self.assertTrue(started.wait(5))
                call(p.a, "collabSeat", **seat, op="release")
                wait_until(lambda: p.b.collab.snapshot(p.y)["blocked"] == 1)
                self.assertTrue(p.b.reviews.gate.detail(p.y, item["id"])["shared"])
            finally:
                release.set()
            wait_until(lambda: outbox(p.b, p.y) == [("blocked", demand)])
        self.assertEqual(attempts, [(1, publication)] * 2)
        host = p.logs(p.a, p.x)
        self.assertEqual(receipts, [{"seq": len(host)}])
        self.assertEqual(host.count(publication), 1)
        self.assertEqual(host, p.logs(p.b, p.y))
        self.assertTrue(p.b.reviews.gate.detail(p.y, item["id"])["shared"])

    def test_legacy_pending_bundle_reshare_and_echo_restore_original_metadata(self):
        p = self.p
        p.join(domains=["layout", "verification"])
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        card = call(p.b, "capture", projectId=p.y, body="随接手发布", state="active")
        item = approve(p.b, p.y, "移交附件", shared=False, domain="verification")
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        (_, first), (_, second), (_, parent) = outbox(p.b, p.y)
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        after = p.b.collab.snapshot(p.y)["lastSeq"]
        client = p.client()
        seats = client.send(f"/peer/poll?after={after}&wait=0", dict(after=after, wait=0))
        # Old clients can die after a host commit with no persistent send marker.
        for event in (first, second):
            self.assertIn("seq", client.send(peer.PUSH, event))
        with p.b.store._open(write=True) as db:
            db.execute("ALTER TABLE collab_outbox DROP COLUMN attempted")
            core_collab._schema(db)
            self.assertEqual(db.execute("SELECT sum(attempted) FROM collab_outbox").fetchone()[0], 3)
        with p.b.collab.lock:
            p.b.collab._ingest(p.b.collab.rooms[p.y], seats)
        expected = [("pending", first), ("pending", second), ("blocked", parent)]
        self.assertEqual(outbox(p.b, p.y), expected)
        # Even a previously blocked attempt must retain its exact identity on explicit retry.
        with p.b.store._open(write=True) as db:
            db.execute("UPDATE collab_outbox SET state='blocked' WHERE project=?", (p.y,))
        call(p.b, "shareCard", projectId=p.y, **pin(card))
        call(p.b, "shareMaterial", projectId=p.y, **pin(item), sha=item["sha"])
        self.assertEqual(outbox(p.b, p.y), expected)
        with p.b.store._open(write=True) as db:
            db.execute("DELETE FROM collab_cards WHERE project=?", (p.y,))
        with p.b.reviews.gate._open(write=True) as db:
            db.execute("UPDATE design_seats SET shared=0 WHERE project=?", (p.y,))
        self.poll_before_push()
        self.assertEqual(outbox(p.b, p.y), [("blocked", parent)])
        self.assertEqual(p.logs(p.b, p.y), p.logs(p.a, p.x))
        self.assertTrue(p.b.reviews.gate.detail(p.y, item["id"])["shared"])
        head = next(c for c in p.b.view(p.y)["cards"] if c["id"] == card["id"])
        self.assertEqual((head["shared"], head["domain"], head["sharedFromRev"]), (True, "verification", 1))

    def test_failed_event_commit_rolls_back_received_drawing_on_host_and_member(self):
        p = self.p
        p.join()
        call(p.b, "collabPause", projectId=p.y)
        local = approve(p.a, p.x, "主机电路")
        remote = approve(p.b, p.y, "成员版图")
        ((_, event),) = outbox(p.b, p.y)
        for svc, pid, keep in ((p.a, p.x, local), (p.b, p.y, remote)):
            with self.subTest(pid=pid), svc.collab.lock:
                before = p.logs(svc, pid)
                with svc.store._open(write=True) as db:
                    db.execute("""CREATE TABLE fail_at_commit(
                                  pid TEXT REFERENCES projects(id) DEFERRABLE INITIALLY DEFERRED)""")
                    db.execute("""CREATE TRIGGER fail_append AFTER INSERT ON collab_events
                                  BEGIN INSERT INTO fail_at_commit VALUES('missing'); END""")
                try:
                    with self.assertRaises(core_store.Conflict):
                        if svc is p.a:
                            svc.collab._push(pid, p.qian, event)
                        else:
                            self.poll_before_push()
                finally:
                    with svc.store._open(write=True) as db:
                        db.execute("DROP TRIGGER fail_append")
                        db.execute("DROP TABLE fail_at_commit")
                self.assertEqual(p.logs(svc, pid), before)
                self.assertEqual([m["id"] for m in svc.reviews.gate.view(pid)], [keep["id"]])
                with svc.reviews.gate._open() as db:
                    self.assertFalse(db.execute("SELECT 1 FROM design_seats WHERE origin='peer'").fetchone())
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        for svc, pid in ((p.a, p.x), (p.b, p.y)):
            self.assertCountEqual([m["id"] for m in svc.reviews.gate.view(pid)], [local["id"], remote["id"]])

    def test_restart_removes_only_unlogged_peer_drawing_and_preserves_append_only_guard(self):
        p = self.p
        p.join()
        received = approve(p.b, p.y, "已交接")
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        ghost = approve(p.b, p.y, "未记账")
        ((_, event),) = outbox(p.b, p.y)
        with p.a.store._open() as db:
            member = core_collab._room(db, p.x)["roster"][p.qian]
        p.a.reviews.gate.receive(p.x, event["payload"], member)
        p.a.close()
        p.a = p.start("A")
        gate = p.a.reviews.gate
        self.assertEqual([m["id"] for m in gate.view(p.x)], [received["id"]])
        with gate._open() as db:
            self.assertFalse(db.execute("SELECT 1 FROM design_seats WHERE id=?", (ghost["id"],)).fetchone())
        with self.assertRaises(design_gate.Conflict), gate._open(write=True) as db:
            db.execute("DELETE FROM accepted WHERE id=?", (received["id"],))
        self.assertEqual(approve(p.a, p.x, "未记账", shared=False)["origin"], "local")

    def test_rejected_bundle_cannot_overstate_counts_and_material_can_be_reshared(self):
        p = self.p
        p.join()
        key = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        approve(p.b, p.y, "申请后独立共享的图纸")
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        item = approve(p.b, p.y, "本次交接", shared=False)
        call(p.b, "collabTakeoverDecide", projectId=p.y, id=key, decision="approve")
        (_, publication), (_, decision) = outbox(p.b, p.y)
        self.assertEqual(decision["payload"]["bundledIds"], [item["id"]])
        self.assertEqual(p.client().send(peer.PUSH, decision), {"rejected": True})
        gate, failed = p.b.reviews.gate, Event()
        original = gate._open

        def fail_first_unmark(write=False):
            if write and push.called and not failed.is_set():
                failed.set()
                raise design_gate.StorageError("模拟设计库忙")
            return original(write=write)

        with (
            patch.object(p.a.collab, "_push", side_effect=core_store.Conflict("拒收图纸")) as push,
            patch.object(gate, "_open", fail_first_unmark),
        ):
            call(p.b, "collabSync", projectId=p.y)
            wait_until(lambda: p.b.collab.snapshot(p.y)["blocked"] == 2)
            wait_until(lambda: failed.is_set() and not gate.detail(p.y, item["id"])["shared"])
            push.assert_called_once_with(p.x, p.qian, publication)
        with p.b.collab.lock:
            self.assertFalse(p.b.collab.snapshot(p.y)["issue"])
        for svc, pid in ((p.a, p.x), (p.b, p.y)):
            (ticket,) = svc.collab.snapshot(pid)["takeovers"]
            self.assertEqual((ticket["state"], ticket["bundledMaterials"]), ("pending", 0))
        call(p.b, "shareMaterial", projectId=p.y, **pin(item), sha=item["sha"])
        wait_until(lambda: len(p.a.reviews.gate.view(p.x)) == 2)
        self.assertTrue(p.b.reviews.gate.detail(p.y, item["id"])["shared"])

    def test_wire_rejects_impersonation_duplicate_request_and_wrong_decider(self):
        p = self.p
        p.join()
        request = dict(domain="circuit", fromMemberId=p.qian, fromName="钱工",
                       ownerMemberId=p.li, ownerName="李工", note="")
        client = p.client()
        for changes in (
            dict(fromName="冒名"), dict(fromMemberId=p.li), dict(ownerMemberId=p.qian),
            dict(ownerName="他人"), dict(domain="layout"), dict(domain="wrong"), dict(note="字" * 501),
        ):
            body = dict(request, id="TKO-" + lan.uid(), **changes)
            with self.subTest(changes=changes):
                self.assertEqual(client.send(peer.PUSH, p.event("takeover.requested", body)), {"rejected": True})
        key = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="circuit")["id"]
        self.settle()
        duplicate = p.event("takeover.requested", dict(request, id="TKO-" + lan.uid()))
        self.assertEqual(client.send(peer.PUSH, duplicate), {"rejected": True})
        fake = dict(id=key, domain="circuit", fromMemberId=p.qian, ownerMemberId=p.qian,
                    decision="approve", note="", bundledCards=0, bundledMaterials=0)
        self.assertEqual(client.send(peer.PUSH, p.event("takeover.decided", fake)), {"rejected": True})
        other = call(p.a, "collabTakeoverRequest", projectId=p.x, domain="layout")["id"]
        self.settle()
        decision = dict(fake, id=other, fromMemberId=p.li, domain="layout")
        for changes in (
            dict(id="bad"), dict(fromMemberId=p.qian), dict(ownerMemberId=p.li), dict(domain="circuit"),
            dict(decision="approved"), dict(bundledCards=True), dict(bundledMaterials=-1), dict(unknown=1),
            dict(bundledCards=1), dict(bundledMaterials=1), dict(bundledIds=None),
        ):
            event = p.event("takeover.decided", dict(decision, **changes))
            self.assertEqual(client.send(peer.PUSH, event), {"rejected": True})
        host = self.settle()
        self.assertEqual(host["lastSeq"], 4)
        self.assertEqual([t["state"] for t in host["takeovers"]], ["pending", "pending"])

    def test_v12_room_upgrade_and_departed_requester_cannot_trigger_sharing(self):
        p = self.p
        p.host()
        p.a.close()
        with p.a.store._open(write=True) as db:
            db.execute("DROP TABLE collab_takeovers")
            db.execute("DROP TABLE collab_auto_publications")
        p.a = p.start("A")
        wait_until(lambda: p.a.collab.snapshot(p.x)["online"])
        self.assertEqual(p.a.collab.snapshot(p.x)["takeovers"], [])
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, op="assign", domain="architecture")
        p.join(p.invite())
        key = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="architecture")["id"]
        self.settle()
        call(p.a, "collabSeat", projectId=p.x, memberId=p.qian, op="release", domain="layout")
        (ticket,) = p.a.collab.snapshot(p.x)["takeovers"]
        self.assertEqual((ticket["id"], ticket["state"]), (key, "declined"))
        with patch.object(p.a.collab, "_auto_bundle_handover") as bundle:
            with self.assertRaisesRegex(ValueError, "该接手申请已处理"):
                call(p.a, "collabTakeoverDecide", projectId=p.x, id=key, decision="approve")
            bundle.assert_not_called()

    def test_bundle_skips_stale_cards_old_majors_and_expired_work_sources(self):
        p = self.p
        source = p.job_source(p.a, p.x)
        expired = approve(p.a, p.x, "过期任务", shared=False, **source)
        call(p.a, "goal", projectId=p.x, rev=1, goal="重新核实", reason="目标修订")
        self.assertFalse(p.a.reviews.detail(p.x, expired["id"])["sourceCurrent"])
        first = approve(p.a, p.x, "接口", shared=False)
        latest = approve(p.a, p.x, "接口", shared=False, baseHash=first["sha"])
        root = call(p.a, "capture", projectId=p.x, body="初始依据", state="active")
        child = call(p.a, "capture", projectId=p.x, body="待复核", state="active", refs=[pin(root)])
        current = call(p.a, "revise", projectId=p.x, **pin(root), body="最新依据", reason="核实")
        code = self.full_host()
        call(p.a, "shareCard", projectId=p.x, **pin(current))
        self.join_request(code)
        (ticket,) = self.settle()["takeovers"]
        result = call(p.a, "collabTakeoverDecide", projectId=p.x, id=ticket["id"], decision="approve")
        self.settle()
        self.assertEqual((result["bundledCards"], result["bundledMaterials"]), (0, 1))
        self.assertEqual([m["id"] for m in p.b.reviews.gate.view(p.y)], [latest["id"]])
        self.assertEqual([c["id"] for c in p.b.view(p.y)["cards"]], [root["id"]])
        self.assertTrue(next(c for c in p.a.view(p.x)["cards"] if c["id"] == child["id"])["stale"])
        for item in (expired, first):
            self.assertFalse(p.a.reviews.gate.detail(p.x, item["id"])["shared"])

    def test_cosync_checks_source_and_sketch_before_publication_and_on_host(self):
        p = self.p
        p.join()
        source = approve(p.b, p.y, "版图基线", shared=False)
        fields = dict(toDomain="circuit", title="确认接口", body="滚动核对")
        params = dict(projectId=p.y, materialId=source["id"], demand=fields)
        with self.assertRaisesRegex(ValueError, "发起职责域"):
            call(p.b, "collabCoSync", **dict(params, demand=dict(fields, fromDomain="architecture")))
        for sketch, message in (
            (dict(domain="layout"), "目标职责域"),
            (dict(domain="circuit", geometry={}), "geometry"),
            (dict(domain="circuit", summary=r"C:\private\sketch"), "脱敏"),
        ):
            with patch.object(p.b.collab.gate, "sketch_envelope", return_value=sketch):
                with self.assertRaisesRegex(ValueError, message):
                    call(p.b, "collabCoSync", **params, sandboxId="S-" + lan.uid())
        self.assertFalse(p.b.reviews.gate.detail(p.y, source["id"])["shared"])
        self.assertFalse(outbox(p.b, p.y))
        with p.b.store._open() as db:
            opened = core_demand.prepare(db, p.y, fields, core_collab._me(core_collab._room(db, p.y)))
        unlogged = dict(opened, sourceMaterial=drawing_pin(source))
        self.assertTrue(core_collab._demand_conflicted(unlogged, {source["id"]}))
        malformed = dict(opened, proposalSketch=dict(geometry={"schema": "wrong"}))
        with patch.object(core_demand, "apply") as apply:
            for data in (unlogged, malformed):
                self.assertEqual(p.client().send(peer.PUSH, p.event("demand.opened", data)), {"rejected": True})
            apply.assert_not_called()
        vacant = p.event("demand.opened", dict(opened, toDomain="verification"))
        self.assertEqual(p.client().send(peer.PUSH, vacant), {"rejected": True})
        answer = call(p.b, "collabCoSync", projectId=p.y, demand=fields)
        host = self.settle()
        self.assertEqual(host["demands"][0]["id"], answer["id"])
        with self.assertRaisesRegex(ValueError, "未附带推演示意稿"):
            p.a.collab.demand_sketch(p.x, answer["id"])

    def test_sandbox_delete_and_offline_cosync_guard_each_revision_and_hash(self):
        p = self.p
        p.join()
        call(p.b, "collabPause", projectId=p.y)
        proposal = dict(domain="circuit", subject="ＶＲＥＦ", title="接口初稿", summary="引脚核对")
        old = call(p.b, "stageSandbox", projectId=p.y, proposal=proposal)
        current = call(p.b, "stageSandbox", projectId=p.y, proposal=dict(proposal, **pin(old), title="修订版"))
        source = approve(p.b, p.y, "版图基线", shared=False)
        for guard in (dict(rev=old["rev"]), dict(sha=old["sha"])):
            with self.subTest(guard=guard), self.assertRaisesRegex(ValueError, "沙盒稿"):
                call(p.b, "deleteSandbox", projectId=p.y, id=old["id"], **guard)
        self.assertEqual(p.b.reviews.gate.sandbox_detail(p.y, old["id"])["sha"], current["sha"])
        fields = dict(toDomain="circuit", title="核对", body="引脚匹配")
        command = dict(
            action="collabCoSync", projectId=p.y, requestId=lan.uid(), demand=fields,
            materialId=source["id"], materialRev=source["rev"], materialSha=source["sha"],
            sandboxId=current["id"], sandboxRev=current["rev"], sandboxSha=current["sha"],
        )
        for changes, message in (
            (dict(materialRev=source["rev"] + 1), "发起图纸版本已变化"),
            (dict(materialSha="0" * 64), "发起图纸版本已变化"),
            (dict(sandboxRev=old["rev"]), "本机沙盒稿已在其他窗口修改"),
            (dict(sandboxSha=old["sha"]), "本机沙盒稿已在其他窗口修改"),
            (dict(sandboxId="", demand=dict(fields, toDomain="verification")), "在席"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                p.b.operate(dict(command, **changes))
        self.assertFalse(p.b.reviews.gate.detail(p.y, source["id"])["shared"])
        self.assertFalse(outbox(p.b, p.y))
        self.assert_publication_rollback(command, source)
        self.assertFalse(p.b.collab.snapshot(p.y)["demands"])
        answer = p.b.operate(command)
        self.assertTrue(p.b.reviews.gate.detail(p.y, source["id"])["shared"])
        call(p.b, "deleteSandbox", projectId=p.y, **pin(current), sha=current["sha"])
        self.assertFalse(p.b.reviews.gate.list_sandboxes(p.y))
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        sketch = p.a.collab.demand_sketch(p.x, answer["id"])
        self.assertEqual((sketch["subjectKey"], sketch["title"]), ("vref", "修订版"))

    def test_delete_sandbox_forwards_guards_to_atomic_gate(self):
        p = self.p
        key, rid = "S-" + lan.uid(), lan.uid()
        calls = []

        def delete(pid, sandbox_id, request_id, *, rev, sha):
            calls.append((pid, sandbox_id, request_id, rev, sha))
            return dict(ok=True, id=sandbox_id)

        with patch.object(p.b.reviews.gate, "delete_sandbox", delete):
            call(p.b, "deleteSandbox", projectId=p.y, id=key, requestId=rid, rev=2, sha="a" * 64)
        self.assertEqual(calls, [(p.y, key, rid, 2, "a" * 64)])

    def test_create_demand_rejects_old_and_previous_owners_source_pins(self):
        p = self.p
        code = p.host()
        call(p.a, "collabSeat", projectId=p.x, memberId=p.li, domain="verification", op="assign")
        p.join(code)
        old = approve(p.a, p.x, "接口")
        latest = approve(p.a, p.x, "接口", baseHash=old["sha"])
        with self.assertRaisesRegex(ValueError, "本人最新"):
            p.ask(p.a, sourceMaterial=drawing_pin(old))
        p.ask(p.a, sourceMaterial=drawing_pin(latest))
        key = call(p.b, "collabTakeoverRequest", projectId=p.y, domain="circuit")["id"]
        self.settle()
        call(p.a, "collabTakeoverDecide", projectId=p.x, id=key, decision="approve")
        self.settle()
        with self.assertRaisesRegex(ValueError, "本人最新"):
            p.ask(fromDomain="circuit", toDomain="verification", sourceMaterial=drawing_pin(latest))
        self.assertEqual(len(p.b.collab.snapshot(p.y)["demands"]), 1)

    def test_solo_sandbox_and_atomic_cosync_outbox_sketch_detail_and_quarantine(self):
        p = self.p
        proposal = dict(domain="circuit", subject="接口", title="推演示意", summary="核对尺寸", geometry=lan.drawing())
        local = call(p.b, "stageSandbox", projectId=p.y, proposal=proposal)
        sketch = p.b.reviews.gate.sketch_envelope(p.y, local["id"])
        self.assertFalse(p.b.collab.snapshot(p.y)["enabled"])
        p.join()
        target = approve(p.a, p.x, "接口")
        self.settle()
        call(p.b, "collabPause", projectId=p.y)
        source = approve(p.b, p.y, "版图定稿", shared=False)
        fields = dict(toDomain="circuit", title="核实", body="接口匹配", targetMaterial=drawing_pin(target))
        command = dict(action="collabCoSync", requestId=lan.uid(), projectId=p.y, materialId=source["id"],
                       sandboxId=local["id"], demand=fields)
        for changes in (dict(title=" "), dict(toDomain="verification"), dict(targetMaterial=drawing_pin(source))):
            with self.assertRaises(ValueError):
                p.b.operate(dict(command, demand=dict(fields, **changes)))
            self.assertFalse(p.b.reviews.gate.detail(p.y, source["id"])["shared"])
            self.assertFalse(outbox(p.b, p.y))
        # Fail the second insert, after the material event and the demand projection.
        # Retrying the same request must publish exactly one drawing and one demand.
        with p.b.store._open(write=True) as db:
            db.execute(
                """CREATE TRIGGER fail_open BEFORE INSERT ON collab_outbox
                   WHEN json_extract(NEW.body,'$.kind')='demand.opened'
                   BEGIN SELECT RAISE(ABORT, 'interrupted'); END"""
            )
        with self.assertRaises(core_store.Conflict):
            p.b.operate(command)
        self.assertFalse(p.b.reviews.gate.detail(p.y, source["id"])["shared"])
        self.assertFalse(p.b.collab.snapshot(p.y)["demands"])
        self.assertFalse(outbox(p.b, p.y))
        with p.b.store._open(write=True) as db:
            db.execute("DROP TRIGGER fail_open")
        answer = p.b.operate(command)
        self.assertEqual(p.b.operate(command), answer)
        self.assertEqual([e["kind"] for _, e in outbox(p.b, p.y)], ["material.published", "demand.opened"])
        call(p.b, "deleteSandbox", projectId=p.y, id=local["id"])
        self.assertFalse(p.b.reviews.gate.list_sandboxes(p.y))
        call(p.b, "collabSync", projectId=p.y)
        self.settle()
        for svc, pid in ((p.a, p.x), (p.b, p.y)):
            (ticket,) = svc.state(pid)["collab"]["demands"]
            self.assertEqual(ticket["sourceMaterial"], drawing_pin(source))
            self.assertEqual(ticket["targetMaterial"], drawing_pin(target))
            self.assertTrue(ticket["proposalSketch"]["hasGeometry"])
            self.assertNotIn("geometry", ticket["proposalSketch"])
            detail = svc.collab.demand_sketch(pid, answer["id"])
            self.assertEqual((detail["state"], detail["origin"], detail["sandbox"]), ("sketch", "peer", True))
            self.assertEqual(
                (detail["projectId"], detail["demandCode"], detail["ownerName"]), (pid, answer["code"], "钱工")
            )
            self.assertEqual(detail["sha"], hashlib.sha256(peer.wire(sketch)).hexdigest())
            self.assertEqual(detail["geometry"], proposal["geometry"])
            detail["geometry"].clear()
            self.assertEqual(svc.collab.demand_sketch(pid, answer["id"])["geometry"], proposal["geometry"])
        c = p.start("C")
        pid = call(c, "project", name="单机项目", goal="独立试验")["id"]
        approve(c, pid, "版图定稿", shared=False, domain="verification")
        call(c, "collabJoin", projectId=pid, code=p.invite(), name="王工", domains=["verification"])
        wait_until(lambda: not c.collab.snapshot(pid)["catchingUp"])
        self.assertEqual(c.collab.snapshot(pid)["conflicts"], [4, 5])
        self.assertFalse(c.collab.snapshot(pid)["demands"])

        # Host publication goes straight into the log. A text-only sketch still has a
        # stable detail view and hasGeometry=false on the receiving desk.
        text = call(p.a, "stageSandbox", projectId=p.x, proposal=dict(proposal, domain="layout", geometry=None))
        milestone = approve(p.a, p.x, "新电路", shared=False)
        second = call(
            p.a, "collabCoSync", projectId=p.x, materialId=milestone["id"], sandboxId=text["id"],
            demand=dict(toDomain="layout", title="补充", body="确认文字说明"),
        )
        self.settle()
        self.assertEqual([e["kind"] for e in p.logs(p.a, p.x)[-2:]], ["material.published", "demand.opened"])
        summary = next(d for d in p.b.collab.snapshot(p.y)["demands"] if d["id"] == second["id"])
        self.assertFalse(summary["proposalSketch"]["hasGeometry"])
        self.assertNotIn("geometry", summary["proposalSketch"])
        self.assertIsNone(p.b.collab.demand_sketch(p.y, second["id"])["geometry"])


if __name__ == "__main__":
    unittest.main()
