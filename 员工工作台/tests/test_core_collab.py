"""AW V1.2 protocol, business invariants and real local replication. No personal data or services."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from email.message import Message
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import inspect
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_collab
import core_demand
import core_peer as peer
import core_service
import core_store
import core_wave
import design_gate
import desk_access
import jobs
import runner
import server


def uid():
    return uuid4().hex


def call(svc, action, **values):
    fields = dict(action=action, requestId=uid())
    fields.update(values)
    return svc.operate(fields)


def wait_until(test, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(0.008)
    raise AssertionError("隔离协同事件未在限时内到达。")


def pin(card):
    return dict(id=card["id"], rev=card["rev"])


def knowledge(body, **changes):
    fields = dict(kind="rule", title="电源纹波", body=body, scope="稳态", source="接口规范",
                  tags=["纹波"], refs=[], pinned=False)
    return dict(fields, **changes)


def drawing(width="1u"):
    return dict(
        schema="aw.design.geometry.v1",
        unit="µm",
        schematic=dict(
            bbox=[0, 0, 10, 8],
            instances=[
                dict(
                    id="MMN1",
                    name="MMN1",
                    bbox=[1, 1, 4, 5],
                    params=dict(w=width),
                    pins=[dict(name="G", net="VREF", x=1, y=3)],
                )
            ],
        ),
        layout=dict(bbox=[0, 0, 8, 6], shapes=[dict(type="rect", id="m", layer="M1", bbox=[1, 1, 5, 2])]),
    )


def tuning(width, peak):
    wave = core_wave.summarize(f"time [us],VREF [V]\n0,0\n1,{peak}\n2,1.2\n")
    return dict(
        domain="circuit", subject="VREF", title=f"微调至 {width} µm", summary="版图后仿核对",
        parameters={"MMN1.w": width, "MMN1.l": 0.6},
        changes=[dict(name="MMN1.w", before=1, after=width, unit="µm", why="减小过冲")],
        checks=[dict(name="后仿峰值", status="passed", detail=f"{peak} V")],
        geometry=dict(drawing(f"{width}u"), wave=wave),
    )


def sandbox_pin(item):
    return dict(sandboxId=item["id"], sandboxRev=item["rev"], sandboxSha=item["sha"])


def stage(svc, pid, subject, **fields):
    proposal = dict(subject=subject, title=subject + " 合成", summary="核对尺寸", geometry=drawing())
    proposal.update(fields)
    return call(svc, "stage", projectId=pid, proposal=proposal)


def decide(svc, pid, item, shared=True, *, note="隔离验证"):
    return call(
        svc,
        "decide",
        projectId=pid,
        **pin(item),
        sha=item["sha"],
        confirmed=True,
        decision="approve",
        ackUnknown=True,
        shared=shared,
        note=note,
    )


def approve(svc, pid, subject, *, shared=True, **fields):
    item = stage(svc, pid, subject, **fields)
    decide(svc, pid, item, shared=shared)
    return svc.reviews.detail(pid, item["id"])


def dump_archive(svc, project):
    raw, _ = svc.export(project, svc.view(project)["version"])
    with ZipFile(BytesIO(raw)) as archive:
        return json.loads(archive.read("knowledge.json")), b"\n".join(
            archive.read(f) for f in archive.namelist()
        )


class LocalAccess(unittest.TestCase):
    def setUp(self):
        self.access = desk_access.Access("http://127.0.0.1:0")

    def session(self):
        headers = Message()
        for name, value in self.access.redeem(self.access.issue()).items():
            headers[name] = value
        return headers

    def test_malformed_siblings_and_duplicate_cookies_do_not_mask_matching_session(self):
        current, other = self.session(), self.session()
        valid = current["Cookie"]
        stale = self.access.cookie + "=" + "x" * 43
        cases = (
            'state={"a":1}; ' + valid,
            "filter[x]=1; " + valid,
            valid + "; " + stale,
            stale + "; " + valid,
            other["Cookie"] + "; " + valid + "; " + other["Cookie"],
            "broken; " + valid.replace("=", " = ") + " ; " + self.access.cookie + "=!",
        )
        for i, raw in enumerate(cases):
            with self.subTest(case=i):
                current.replace_header("Cookie", raw)
                self.assertTrue(self.access.valid(current))
        current.replace_header("Cookie", other["Cookie"] + "; " + valid)
        self.assertTrue(self.access.valid(current, revoke=True))
        self.assertFalse(self.access.valid(current))
        self.assertTrue(self.access.valid(other))

    def test_matching_proof_and_one_header_pair_still_required(self):
        headers, other = self.session(), self.session()
        valid = headers["Cookie"]
        for raw in (other["Cookie"], "x" + valid, valid + "!", valid.replace("=", '="') + '"'):
            headers.replace_header("Cookie", raw)
            self.assertFalse(self.access.valid(headers))
        headers.replace_header("Cookie", valid)
        for name in ("Cookie", desk_access.PROOF_HEADER):
            duplicate = deepcopy(headers)
            duplicate[name] = headers[name]
            self.assertFalse(self.access.valid(duplicate))
        with patch.object(desk_access.time, "monotonic", return_value=float("inf")):
            self.assertFalse(self.access.valid(headers))

    def test_windows_ticket_clock_skew_expiry_and_single_use(self):
        with patch.object(desk_access, "_user_data", side_effect=lambda raw, **kw: raw), patch.object(
            desk_access, "time"
        ) as clock:
            clock.time.return_value = 1000
            clock.monotonic.return_value = 100
            ticket = desk_access.windows_ticket(self.access.origin, self.access.generation)
            for delta in (-2.01, desk_access.GRANT_LIFETIME):
                clock.time.return_value = 1000 + delta
                with self.assertRaises(ValueError):
                    self.access.redeem(ticket)
            clock.time.return_value = 998
            self.assertIn("Cookie", self.access.redeem(ticket))
            # The nonce must cover the extra two seconds of ticket validity too.
            clock.time.return_value = 999 + desk_access.GRANT_LIFETIME
            clock.monotonic.return_value = 101 + desk_access.GRANT_LIFETIME
            with self.assertRaises(ValueError):
                self.access.redeem(ticket)


class Wire(unittest.TestCase):
    def test_private_network_allowlist_and_explicit_test_loopback(self):
        for value in ("10.0.0.1", "172.16.0.10", "172.31.255.254", "192.168.5.5", "169.254.1.2"):
            self.assertEqual(peer.private_ipv4(value), value)
        for value in (
            "0.0.0.0",
            "172.15.1.2",
            "172.32.0.1",
            "192.0.2.4",
            "127.0.0.2",
            "127.0.0.1",
            "100.64.1.1",
            "198.18.0.1",
            "224.0.0.1",
            "8.8.8.8",
            "localhost",
            "192.168.1.1.evil",
            "010.0.0.1",
            "10.1",
            "10.0.0.1 ",
            "::1",
            "::ffff:10.0.0.1",
            167772161,
            None,
            r"\\server\room",
            "10.1.2.3@outside.example",
            "http://10.0.1.1",
            "169.254.255.255",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                peer.private_ipv4(value)
        self.assertEqual(peer.private_ipv4("127.0.0.1", allow_loopback=True), "127.0.0.1")
        for port in (True, 0, -1, "8080", 65536):
            with self.assertRaises(ValueError):
                peer.endpoint("10.1.1.1", port)
        with patch("core_peer.local_addresses", return_value=["192.168.1.2"]), self.assertRaises(ValueError):
            peer.PeerServer("192.168.1.3", 0, None)
        with self.assertRaises(ValueError):
            server.Local(0, allow_loopback=True)
        with self.assertRaises(ValueError):
            peer.parse_invite("AW12@127.0.0.1:1/R-" + uid() + "/" + uid())

    def test_encrypt_then_mac_context_tamper_replay_and_skew(self):
        secret, content = secrets.token_bytes(32), dict(title="私有电路尺寸", value="4.123456789")
        route = "room/member/peer/push"
        packet = peer.seal(secret, route, content, now=5000)
        self.assertNotIn(content["title"].encode(), packet)
        self.assertNotIn(content["value"].encode(), packet)
        self.assertNotEqual(packet, peer.seal(secret, route, content, now=5000))
        seen = peer.Nonces()
        for index in (0, 10, 19, 31, -1):
            altered = bytearray(packet)
            altered[index] ^= 4
            with self.assertRaises(ValueError):
                peer.unseal(secret, route, bytes(altered), seen, now=5000)
        for wrong_secret, wrong_path, stamp in (
            (secrets.token_bytes(32), route, 5000),
            (secret, route + "?", 5000),
            (secret, route, 4879),
            (secret, route, 5121),
            (secret, peer.reply_scope(route, packet), 5000),
        ):
            with self.assertRaises(ValueError):
                peer.unseal(wrong_secret, wrong_path, packet, seen, now=stamp)
        self.assertFalse(seen.seen)
        self.assertEqual(peer.unseal(secret, route, packet, seen, now=4880), content)
        with self.assertRaises(ValueError):
            peer.unseal(secret, route, packet, seen, now=5120)
        self.assertEqual(peer.unseal(secret, route, packet, peer.Nonces(), now=5120), content)

    def test_nonce_limit_expires_then_evicts_oldest_without_lockout(self):
        remember = peer.Nonces()
        for nonce in range(16384):
            remember(nonce, 880 if nonce == 7 else 1000, 1000)
        remember(16384, 1001, 1001)
        self.assertNotIn(7, remember.seen)
        with self.assertRaises(ValueError):
            remember(0, 1001, 1001)
        remember(16385, 1001, 1001)
        self.assertEqual(len(remember.seen), 16384)
        self.assertNotIn(0, remember.seen)
        with self.assertRaises(ValueError):
            remember(16385, 1001, 1001)

    def test_slow_request_bytes_do_not_renew_the_read_deadline(self):
        sender, receiver = socket.socketpair()
        with sender, receiver, peer._DeadlineReader(receiver.makefile("rb"), receiver, 108) as reader:
            with patch.object(peer.time, "monotonic", side_effect=[100, 107, 109]):
                for value in (b"a", b"b"):
                    sender.sendall(value)
                    self.assertEqual(reader.read(1), value)
                sender.sendall(b"c")
                with self.assertRaises(TimeoutError):
                    reader.read(1)

    def test_direct_no_proxy_and_no_redirect(self):
        calls = []

        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(self.path)
                self.send_response(307)
                self.send_header("Location", "/must-not-follow")
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as http, ExitStack() as stack:
            self.assertNotIn(http.server_port, (18745, 18743))
            t = threading.Thread(target=http.serve_forever, args=(0.03,), daemon=True)
            t.start()
            stack.callback(t.join, 3)
            stack.callback(http.shutdown)
            with patch("urllib.request.getproxies", side_effect=AssertionError("不可咨询外部代理配置")):
                client = peer.Client(
                    "127.0.0.1",
                    http.server_port,
                    "R-" + uid(),
                    "M-" + uid(),
                    secrets.token_bytes(32),
                    allow_loopback=True,
                )
                with self.assertRaises(ValueError):
                    client.send(peer.PUSH, dict(test="isolated"))
            client.close()
        self.assertEqual(calls, [peer.PUSH])


class Replication(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-core-lan-"))).resolve()
        stack.enter_context(
            patch.dict(
                os.environ,
                LOCALAPPDATA=str(self.root / "local"),
                APPDATA=str(self.root / "roaming"),
                CODEX_HOME=str(self.root / "empty"),
            )
        )
        for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            os.environ.pop(key, None)
        for attr in ("run", "available"):
            stack.enter_context(patch.object(runner, attr, side_effect=AssertionError("禁止执行真实模型")))
        self.a = self.start("A")
        self.b = self.start("B")
        self.x = call(self.a, "project", name="隔离项目", goal="VREF 目标")["id"]
        self.y = call(self.b, "project", name="本机版图", goal="原目标")["id"]

    def start(self, folder):
        desk = jobs.Desk(self.root / folder, enabled=True, execute=lambda *a: self.fail("不可执行"))
        self.stack.callback(desk.close)
        service = core_service.CoreService(desk, allow_loopback=True)
        self.stack.callback(service.close)
        return service

    def job_source(self, svc, pid, **options):
        """Run the actual desk workflow with local synthetic work, check and summary replies."""
        spec = dict(projectId=pid, flow="technical", task="核对接口", budget=5800, **options)
        run = call(svc, "dispatch", spec=spec, digest=svc.preview(spec)["digest"], confirmed=True)
        replies = [
            "核对接口",
            json.dumps(dict(report="隔离核对", fixes=[])),
            json.dumps(dict(deliverable="合成接口说明", needs_decision=False, decision="", next_step="复核")),
        ]
        responses = [dict(text=text, proof="isolated", engine="synthetic") for text in replies]
        with patch.object(svc.desk, "execute", side_effect=responses):
            for job in run["ids"]:
                svc.desk.tick()
                wait_until(lambda: not svc.desk.active)
                self.assertEqual(svc.desk.rows[job]["state"], "done")
        receipt = svc.reviews._job(pid, run["ids"][-1])
        return {k: receipt[k] for k in ("sourceJob", "sourceRev", "sourceHash")}

    def host(self):
        result = call(
            self.a, "collabHost", projectId=self.x, ip="127.0.0.1", port=0, name="李工", domains=["circuit"]
        )
        self.port, self.li = result["port"], result["memberId"]
        self.assertNotIn(self.port, (18743, 18745, 8743))
        self.rt = self.a.collab.rooms[self.x]
        return self.invite()

    def invite(self):
        return call(self.a, "collabInvite", projectId=self.x)["code"]

    def join(self, code=None, domains=None):
        self.code = code or self.host()
        result = call(
            self.b, "collabJoin", projectId=self.y, code=self.code, name="钱工", domains=domains or ["layout"]
        )
        self.qian = result["memberId"]
        self.align()

    def align(self):
        def synced():
            # A push can move from pending to sent before the peer receives its echo.
            # Read the host after the peer so its sequence includes that acknowledgement.
            b = self.b.collab.snapshot(self.y)
            a = self.a.collab.snapshot(self.x)
            return a["lastSeq"] == b["lastSeq"] and not b["pending"] and b["online"] and not b["catchingUp"]

        wait_until(synced)
        self.assertEqual(self.b.collab.snapshot(self.y)["blocked"], 0)

    def logs(self, svc, project):
        with svc.store._open() as db:
            rows = list(
                db.execute("SELECT seq,body FROM collab_events WHERE project=? ORDER BY seq", (project,))
            )
        self.assertEqual([r[0] for r in rows], list(range(1, len(rows) + 1)))
        return [json.loads(r[1]) for r in rows]

    def client(self):
        secret = self.b.collab.keys.get(self.rt.room, self.qian)
        client = peer.Client("127.0.0.1", self.port, self.rt.room, self.qian, secret, allow_loopback=True)
        self.stack.callback(client.close)
        return client

    def event(self, kind, fields, actor=None):
        return dict(
            kind=kind,
            eventId="E-" + uid(),
            memberId=actor or self.qian,
            roomId=self.rt.room,
            at=core_store._now(),
            payload=fields,
        )

    def ask(self, svc=None, **fields):
        defaults = dict(
            title="确认接口",
            body="匹配引脚",
            acceptance="对照连接",
            toDomain="layout" if svc is self.a else "circuit",
        )
        defaults.update(fields)
        return call(
            svc or self.b, "createDemand", projectId=self.x if svc is self.a else self.y, demand=defaults
        )

    def offline_clarification(self, author):
        self.join()
        key = self.ask(author)["id"]
        self.align()
        target, pid = (self.b, self.y) if author is self.a else (self.a, self.x)
        call(target, "demand", projectId=pid, id=key, op="clarify", note="请确认尺寸")
        self.align()
        call(self.b, "collabPause", projectId=self.y)
        for svc, project in ((self.a, self.x), (self.b, self.y)):
            state = svc.collab.snapshot(project)
            self.assertEqual((state["lastSeq"], state["demands"][0]["state"]), (4, "clarify"))
        return key

    def test_single_use_expiration_five_failures_membership_and_dpapi(self):
        code = self.host()
        self.rt.invite["expires"] = time.monotonic() - 1
        with self.assertRaises(ValueError):
            call(self.b, "collabInspect", code=code)
        code = self.invite()
        ip, port, room, _ = peer.parse_invite(code, allow_loopback=True)
        wrong = peer.Client(ip, port, room, "M-" + uid(), secrets.token_bytes(32), allow_loopback=True)
        for _ in range(5):
            with self.assertRaises(ValueError):
                wrong.send(peer.PAIR, dict(op="inspect"))
        wrong.close()
        self.assertIsNone(self.rt.invite)
        with self.assertRaises(ValueError):
            call(self.b, "collabInspect", code=code)
        code = self.invite()
        with self.assertRaisesRegex(ValueError, "认领"):
            call(self.b, "collabJoin", projectId=self.y, code=code, name="钱工", domains=["circuit"])
        self.join(code)
        third = self.start("C")
        with self.assertRaises(ValueError):
            call(third, "collabInspect", code=code)
        secret = self.a.collab.keys.get(room, self.qian)
        self.assertEqual(len(secret), 32)
        self.assertEqual(secret, self.b.collab.keys.get(room, self.qian))
        for service, project in ((self.a, self.x), (self.b, self.y)):
            blob = (service.store.root / "collab_keys.dpapi").read_bytes()
            self.assertNotIn(secret.hex().encode(), blob)
            self.assertIn(
                secret.hex().encode(), desk_access._user_data(blob, decrypt=True, limit=peer.KEY_LIMIT)
            )
            _, archive = dump_archive(service, project)
            visible = archive + peer.wire(service.state(project)) + service.store.db.read_bytes()
            for item in (
                code.encode(),
                code.rsplit("/", 1)[-1].encode(),
                secret,
                secret.hex().encode(),
                b"peerSecret",
            ):
                self.assertFalse(item in visible)
            self.assertEqual(service.view(project)["project"]["name"], "隔离项目")
        other = call(third, "collabJoin", code=self.invite(), name="王工", domains=["architecture"])
        self.assertNotEqual(secret, self.a.collab.keys.get(room, other["memberId"]))
        self.assertEqual(len(self.a.state(self.x)["collab"]["members"]), 3)

    def test_minimal_listener_has_no_desktop_routes_or_plaintext_requests(self):
        with self.assertRaisesRegex(ValueError, "私有内网 IPv4"):
            call(self.a, "collabHost", projectId=self.x, ip="0.0.0.0", port=0, domains=["layout"], name="错误")
        self.join()
        for url in (
            "/",
            "/entry",
            "/api/core",
            "/api/action",
            "/health",
            "/core.js",
            "/peer/poll",
            peer.PAIR,
            "/peer/poll?after=0&wait=20",
        ):
            conn = HTTPConnection("127.0.0.1", self.port, timeout=2)
            try:
                conn.request("GET", url)
                response = conn.getresponse()
                self.assertIn(response.status, (403, 404))
                self.assertEqual(response.read(), b"")
            finally:
                conn.close()
        self.assertFalse(any(rt.server for rt in self.b.collab.rooms.values()))

    def test_cold_host_screens_persisted_keys_before_first_peer_request(self):
        self.join()
        call(self.b, "collabPause", projectId=self.y)
        secret = self.b.collab.keys.get(self.rt.room, self.qian).hex()
        self.a.close()
        self.a = self.start("A")
        with self.assertRaisesRegex(ValueError, "协同密钥"):
            call(self.a, "capture", projectId=self.x, body="意外粘贴 " + secret)
        self.assertFalse(self.a.view(self.x)["cards"])
        for peers in (None, [], {"invalid": 1}):
            raw = peer.wire(dict(schema="aw.lan.keys.v1", peers=peers))
            with self.subTest(peers=peers), patch.object(desk_access, "_user_data", return_value=raw):
                with self.assertRaises(ValueError):
                    peer.Keyring(self.a.router).contains_key(b"test")

    def test_prune_orphan_keys_uses_persisted_rooms_even_while_detached(self):
        collab = self.a.collab
        old_room, member = "R-" + uid(), "M-" + uid()
        collab.keys.put(old_room, member, secrets.token_bytes(32))
        collab.prune_orphan_keys()  # No room table yet: ownership is unknown.
        self.assertTrue(collab.keys.known(old_room, member))
        self.host()
        secret = secrets.token_bytes(32)
        collab.keys.put(self.rt.room, member, secret)
        paused = collab.detach_deleted_project(self.x)
        try:
            collab.prune_orphan_keys()
            collab.prune_orphan_keys()
            saved = peer.Keyring(self.a.router)
            self.assertFalse(saved.known(old_room, member))
            self.assertEqual(saved.get(self.rt.room, member), secret)
        finally:
            collab.resume_project(self.x, paused)

    def test_concurrent_key_updates_persist_one_consistent_snapshot(self):
        room = "R-" + uid()
        keys = {"M-" + uid(): secrets.token_bytes(32) for _ in range(12)}
        start = threading.Barrier(len(keys))

        def save(member):
            start.wait(5)
            self.b.collab.keys.put(room, member, keys[member])
            self.assertTrue(self.b.collab.keys.contains_key(keys[member].hex().encode()))
            self.assertEqual(self.b.collab.keys.get(room, member), keys[member])

        with ThreadPoolExecutor(len(keys)) as pool:
            list(pool.map(save, keys))
        persisted = peer.Keyring(self.b.router)
        for member, value in keys.items():
            self.assertEqual(persisted.get(room, member), value)

    def test_closing_project_refuses_incoming_and_local_pairing(self):
        code = self.host()
        join = dict(action="collabJoin", projectId=self.y, code=code, name="钱工", domains=["layout"])
        for svc, pid in ((self.a, self.x), (self.b, self.y)):
            with svc.desk.lock:
                svc._closing_projects.add(pid)
            try:
                with self.assertRaises(ValueError):
                    self.b.collab.operate(join)
                self.assertFalse(self.b.collab._pairings)
                self.assertFalse(self.b.collab.rooms)
                self.assertEqual(len(self.a.collab.snapshot(self.x)["members"]), 1)
            finally:
                with svc.desk.lock:
                    svc._closing_projects.discard(pid)
        self.join(code)

    def test_initial_replay_blocks_tasks_and_architecture_until_caught_up(self):
        code = self.host()
        spec = dict(projectId=self.y, flow="technical", task="核对接口", budget=5800)
        digest = self.b.preview(spec)["digest"]
        text = "基准电压由片内带隙模块产生，启动后核对负载变化下的稳态偏差。"
        collab = self.b.collab
        self.assertFalse(collab.is_catching_up(self.y))
        # Hold the peer's lock so neither worker can advance the signed join receipt.
        with collab.lock:
            call(self.b, "collabJoin", projectId=self.y, code=code, name="钱工", domains=["architecture"])
            self.assertTrue(collab.is_catching_up(self.y))
            self.assertFalse(collab.is_removed_member(self.y))
            with patch.dict(collab.rooms, clear=True):
                self.assertTrue(collab.is_catching_up(self.y))
            for action, fields in (
                ("dispatch", dict(spec=spec, digest=digest, confirmed=True)),
                ("saveArchitecture", dict(projectId=self.y, title="系统方案", markdown=text)),
                ("publishRunArchitecture", dict(projectId=self.y, runId="R-" + uid())),
                ("distillArchitectureCards", dict(projectId=self.y, text=text)),
            ):
                with self.subTest(action=action), self.assertRaisesRegex(
                    core_store.Conflict, "正在同步初始交接记录，请稍后再试。"
                ):
                    call(self.b, action, **fields)
        self.align()
        self.assertFalse(collab.is_catching_up(self.y))
        digest = self.b.preview(spec)["digest"]
        self.assertTrue(call(self.b, "dispatch", spec=spec, digest=digest, confirmed=True)["ok"])

    def test_join_distinguishes_real_project_named_personal_from_internal_library(self):
        self.x = call(self.a, "project", name="__PERSONAL__", goal="团队目标")["id"]
        self.y = call(self.b, "project", name="__personal__", goal="本机目标")["id"]
        code = self.host()
        with self.assertRaisesRegex(core_store.Conflict, "已有同名项目"):
            call(self.b, "collabJoin", code=code, name="钱工", domains=["layout"])
        personal = call(self.b, "capture", projectId=self.y, library="personal", body="本人记录")
        self.assertEqual(personal["code"], "M001")
        self.join(code)
        self.assertEqual(self.b.view(self.y)["project"]["name"], "__PERSONAL__")

    def test_slow_pairing_releases_desk_and_excludes_a_second_join(self):
        code = self.host()
        args = dict(projectId=self.y, code=code, name="钱工", domains=["layout"])
        other = call(self.b, "project", name="并行项目")["id"]
        send = peer.Client.send
        for op in ("inspect", "join"):
            started, release = threading.Event(), threading.Event()

            def slow(client, path, fields):
                if path == peer.PAIR and fields["op"] == op:
                    started.set()
                    if not release.wait(5):
                        raise AssertionError("配对测试超时")
                return send(client, path, fields)

            with self.subTest(op=op), patch.object(peer.Client, "send", slow), ThreadPoolExecutor(2) as pool:
                pending = (pool.submit(call, self.b, "collabInspect", code=code) if op == "inspect"
                           else pool.submit(call, self.b, "collabJoin", **args))
                try:
                    self.assertTrue(started.wait(3))
                    self.assertTrue(self.b.desk.lock.acquire(timeout=0.5))
                    self.b.desk.lock.release()
                    self.assertTrue(call(self.b, "capture", projectId=other, body=op)["ok"])
                    with self.assertRaisesRegex(core_store.Conflict, "正在配对"):
                        call(self.b, "collabJoin", **args)
                    if op == "join":
                        with self.assertRaisesRegex(core_store.Conflict, "正在配对"):
                            call(self.b, "collabHost", projectId=self.y, ip="127.0.0.1", name="钱工", domains=["layout"])
                        with self.assertRaisesRegex(core_store.Conflict, "正在配对"):
                            call(self.b, "archiveAndDeleteProject", projectId=self.y, confirmName="本机版图")
                finally:
                    release.set()
                self.assertTrue(pending.result(3)["ok"])
        self.align()
        self.assertEqual(len(self.logs(self.a, self.x)), 2)

    def test_close_cancels_pair_and_discards_late_signed_join_receipt(self):
        code = self.host()
        send = peer.Client.send
        started, release = threading.Event(), threading.Event()
        active = []

        def slow(client, path, fields):
            reply = send(client, path, fields)
            if path == peer.PAIR and fields["op"] == "join":
                active.append(client)
                started.set()
                release.wait(5)
            return reply

        with patch.object(peer.Client, "send", slow), ThreadPoolExecutor(2) as pool:
            joining = pool.submit(call, self.b, "collabJoin", projectId=self.y, code=code, name="钱工", domains=["layout"])
            try:
                self.assertTrue(started.wait(3))
                pool.submit(self.b.close).result(1)
                self.assertTrue(active[0].closed)
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, "关闭"):
                joining.result(3)
        self.assertFalse(self.b.collab.rooms)
        self.assertFalse(self.b.collab._pairings)
        self.assertFalse(self.b.collab._pair_clients)
        self.assertEqual(self.b.view(self.y)["project"]["goal"], "原目标")

    def test_failed_membership_commits_remove_only_the_new_key_and_allow_retry(self):
        code = self.host()
        other_room, other_member, other_key = "R-" + uid(), "M-" + uid(), secrets.token_bytes(32)
        for svc, table in ((self.a, "collab_events"), (self.b, "collab_rooms")):
            svc.collab.keys.put(other_room, other_member, other_key)
            with svc.store._open(write=True) as db:
                core_collab._schema(db)
                db.execute("CREATE TABLE fail_join(pid TEXT REFERENCES projects(id) DEFERRABLE INITIALLY DEFERRED)")
                db.execute(f"""CREATE TRIGGER fail_join_commit AFTER INSERT ON {table}
                               BEGIN INSERT INTO fail_join VALUES('missing'); END""")
            with patch.object(svc.collab.keys, "put", wraps=svc.collab.keys.put) as put:
                with self.assertRaises(core_store.Conflict):
                    call(self.b, "collabJoin", projectId=self.y, code=code, name="钱工", domains=["layout"])
                room, member, _ = put.call_args_list[0].args
                put.assert_called_with(room, member, None)
            with svc.store._open(write=True) as db:
                db.execute("DROP TRIGGER fail_join_commit")
                db.execute("DROP TABLE fail_join")
            saved = peer.Keyring(svc.router)
            self.assertFalse(saved.known(room, member))
            self.assertEqual(saved.get(other_room, other_member), other_key)
            self.assertFalse(self.b.collab.rooms)
        self.join(code)
        self.assertEqual(len(self.logs(self.a, self.x)), 2)

    def test_durable_replay_guard_and_exact_event_idempotence(self):
        self.join()
        self.ask()
        self.align()
        event = self.logs(self.b, self.y)[-1]
        client = self.client()
        self.assertEqual(client.send(peer.PUSH, event), {"seq": 3})
        altered = deepcopy(event)
        altered["payload"]["title"] = "替换"
        self.assertTrue(client.send(peer.PUSH, altered)["rejected"])
        self.assertEqual(len(self.logs(self.a, self.x)), 3)
        path = "/peer/poll?after=2&wait=0"
        scope = self.rt.room + "/" + self.qian + path
        packet = peer.seal(client.secret, scope, dict(after=2, wait=0))
        raw = self.a.collab._receive(self.x, self.rt.room, self.qian, path, packet)
        self.assertNotIn("匹配引脚".encode(), raw)
        reply = peer.unseal(client.secret, peer.reply_scope(scope, packet), raw, peer.Nonces())
        self.assertEqual(reply["events"][0]["event"], event)
        self.a.close()
        self.a = self.start("A")
        with self.assertRaises(ValueError):
            self.a.collab._receive(self.x, self.rt.room, self.qian, path, packet)

    def test_upgrade_recovers_already_replaced_publications_but_never_accepts_changed_payload(self):
        self.join()
        call(self.b, "collabPause", projectId=self.y)
        call(self.b, "capture", projectId=self.y, body="共享依据", shared=True, state="active")
        approve(self.b, self.y, "跨库回声")
        with self.b.store._open() as db:
            sent = [json.loads(body) for (body,) in db.execute("SELECT body FROM collab_outbox ORDER BY rowid")]
        client = self.client()
        for event in sent:
            self.assertIn("seq", client.send(peer.PUSH, event))
        batch = client.send("/peer/poll?after=2&wait=0", dict(after=2, wait=0))
        replica = self.b.collab
        rt = replica.rooms[self.y]
        with replica.lock:
            with self.b.store._open(write=True) as db:
                # Simulate a client which regenerated these publications before upgrading.
                for event in sent:
                    key = "E-" + uid() if event["kind"] == "card.published" else event["eventId"]
                    replaced = dict(event, eventId=key, at="2025-04-01T12:00:00+08:00")
                    db.execute("UPDATE collab_outbox SET event_id=?,body=? WHERE event_id=?",
                               (key, core_store._dump(replaced), event["eventId"]))
            with self.assertRaisesRegex(core_store.Conflict, "返回的本机事件不匹配"):
                replica._ingest(rt, batch)
            with self.b.store._open(write=True) as db:
                db.execute("ALTER TABLE collab_outbox DROP COLUMN attempted")
                core_collab._schema(db)
            forged = deepcopy(batch)
            forged["events"][1]["event"]["payload"]["sha"] = "0" * 64
            with self.assertRaisesRegex(core_store.Conflict, "返回的本机事件不匹配"):
                replica._ingest(rt, forged)
            self.assertEqual(replica.snapshot(self.y)["lastSeq"], 2)
            replica._ingest(rt, batch)
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        with self.b.store._open() as db:
            self.assertFalse(db.execute("SELECT 1 FROM collab_outbox").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM collab_legacy_publications").fetchone())

    def test_domains_and_normalized_subject_lock_in_gate_and_signed_protocol(self):
        old = stage(self.b, self.y, "本机旧候选", domain="circuit")
        self.join()
        with self.assertRaisesRegex(ValueError, "负责"):
            decide(self.b, self.y, old, shared=False)
        with self.assertRaisesRegex(ValueError, "负责"):
            stage(self.b, self.y, "越权设计", domain="circuit")
        with self.assertRaisesRegex(ValueError, "负责"):
            self.b.reviews.gate.stage(
                self.y, dict(subject="其它", title="X", summary="X", domain="verification"), uid()
            )
        data = approve(self.a, self.x, "BandGap")
        self.align()
        self.assertEqual(self.b.reviews.detail(self.y, data["id"])["origin"], "peer")
        with self.assertRaisesRegex(ValueError, "负责"):
            stage(self.b, self.y, " ＢＡＮＤｇａｐ ", baseHash=data["sha"])
        with self.assertRaisesRegex(ValueError, "只读"):
            decide(self.b, self.y, data, shared=False)
        with self.assertRaisesRegex(ValueError, "负责"):
            self.b.reviews.gate.decide(self.y, data["id"], 1, data["sha"], "approve", "假审批", uid())
        client = self.client()
        event = self.logs(self.a, self.x)[-1]
        # A valid MAC from a real member cannot impersonate a different author.
        self.assertTrue(client.send(peer.PUSH, event)["rejected"])
        fake = approve(self.b, self.y, "局部版图", shared=False)
        wire = self.b.reviews.gate.publication(self.y, fake["id"], fake["rev"], fake["sha"])
        for mutation in ("domain", "subject", "geometry", "hash", "approval", "state", "source", "owner"):
            forged = deepcopy(wire)
            if mutation == "domain":
                forged["domain"] = "circuit"
            if mutation == "subject":
                forged["material"]["subject"] = "ＢａｎｄＧＡＰ"
            if mutation == "geometry":
                forged["geometry"]["schematic"]["bbox"] = [1, 2, -1, 5]
                forged["geometryHash"] = design_gate._sha(design_gate._dump(forged["geometry"]))
            if mutation == "hash":
                forged["geometry"]["schematic"]["instances"][0]["params"]["w"] = "9u"
            if mutation == "approval":
                forged["material"]["checks"] = [dict(name="DRC", detail="error", status="failed")]
            if mutation == "state":
                forged["state"] = "proposed"
            if mutation == "source":
                forged["material"]["systemRoots"] = ["private"]
            if mutation == "owner":
                forged["material"]["domainPin"][1] = self.li
            forged["sha"] = design_gate._seal(self.y, fake["id"], 1, forged["material"], forged["geometryHash"])
            packet = self.event("material.published", forged)
            packet["eventId"] = core_collab._event_id(fake["id"])
            with self.subTest(attack=mutation):
                self.assertTrue(client.send(peer.PUSH, packet).get("rejected"))
        self.assertEqual(len(self.a.reviews.gate.view(self.x)), 1)
        self.assertEqual(len(self.logs(self.a, self.x)), 3)

    def test_peer_approved_basis_delta_and_late_join_replay(self):
        old = approve(self.a, self.x, "BG", shared=False)
        code = self.host()
        call(self.a, "shareMaterial", projectId=self.x, **pin(old), sha=old["sha"])
        self.join(code)
        material = self.b.reviews.detail(self.y, old["id"])
        self.assertTrue(material["shared"] and material["sourceCurrent"] and material["isCurrent"])
        self.assertEqual(material["ownerName"], "李工")
        self.assertEqual(old["sha"], material["sha"])
        basis = f"{old['id']}|{old['rev']}|{old['sha']}|approved"
        preview = self.b.preview(
            dict(projectId=self.y, task="核对匹配", flow="design", workers=["layout"], basis=basis, budget=6400)
        )
        self.assertFalse(preview["blockers"])
        self.assertIn("MMN1", preview["steps"][0]["text"])
        g = drawing("2u")
        g["schematic"]["instances"][0]["pins"][0]["net"] = "VREF_NEW"
        new = approve(self.a, self.x, "BG", baseHash=old["sha"], geometry=g)
        self.align()
        other = self.b.reviews.detail(self.y, new["id"])
        self.assertEqual((other["major"], other["sha"]), (2, new["sha"]))
        self.assertEqual(other["comparison"]["baseSha"], old["sha"])
        self.assertGreaterEqual(other["comparison"]["changed"], 2)
        third = self.start("late")
        p = call(third, "collabJoin", code=self.invite(), name="王工", domains=["verification"])["projectId"]
        wait_until(lambda: not third.collab.snapshot(p)["catchingUp"])
        self.assertEqual(other["comparison"], third.reviews.detail(p, new["id"])["comparison"])
        self.assertEqual(self.logs(self.a, self.x), self.logs(third, p))
        self.assertFalse(third.view(p)["cards"], "未共享的本地审批草稿不能外发")

    def test_rejected_offline_goal_restores_join_baseline_and_latest_confirmed_goal(self):
        self.join(domains=["layout", "architecture"])
        for count, expected in enumerate(("VREF 目标", "已确认的下一版"), 1):
            with self.subTest(goal=expected):
                if count > 1:
                    call(self.a, "goal", projectId=self.x, rev=1, goal=expected, reason="确认")
                    wait_until(lambda: self.b.view(self.y)["project"]["goal"] == expected)
                call(self.b, "collabPause", projectId=self.y)
                rev = self.b.view(self.y)["project"]["rev"]
                call(self.b, "goal", projectId=self.y, rev=rev, goal="未提交修改", reason="离线修订")
                self.assertEqual(self.b.view(self.y)["project"]["goal"], "未提交修改")
                with patch.object(self.a.collab, "_push", side_effect=core_store.Conflict("拒绝离线修订")):
                    call(self.b, "collabSync", projectId=self.y)
                    wait_until(lambda: self.b.collab.snapshot(self.y)["blocked"] == count)
                self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
                self.assertEqual(self.b.view(self.y)["project"]["goal"], self.a.view(self.x)["project"]["goal"])
                self.assertEqual(self.b.view(self.y)["project"]["goal"], expected)

    def test_upgrade_restores_initial_goal_when_architecture_seat_was_lost_offline(self):
        self.join(domains=["layout", "architecture"])
        call(self.b, "collabPause", projectId=self.y)
        for rev in (2, 3):
            call(self.b, "goal", projectId=self.y, rev=rev, goal=f"未同步目标{rev}", reason="离线")
        self.b.close()
        with self.b.store._open(write=True) as db:
            db.execute("DROP TABLE collab_goals")
            db.execute("ALTER TABLE collab_outbox DROP COLUMN attempted")
        call(self.a, "collabSeat", projectId=self.x, op="release", memberId=self.qian, domain="architecture")
        self.b = self.start("B")
        wait_until(lambda: self.b.collab.snapshot(self.y)["blocked"] == 2)
        wait_until(lambda: self.b.collab.snapshot(self.y)["lastSeq"] == 3)
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        self.assertEqual(self.b.view(self.y)["project"]["goal"], "VREF 目标")
        self.assertEqual(self.b.collab.identity(self.y)["domains"], ["layout"])

    def test_upgrade_repairs_previously_blocked_goal_even_without_new_host_events(self):
        self.join(domains=["architecture"])
        call(self.b, "collabPause", projectId=self.y)
        call(self.b, "goal", projectId=self.y, rev=2, goal="旧版残留目标", reason="已拒绝")
        self.b.close()
        with self.b.store._open(write=True) as db:
            db.execute("DROP TABLE collab_goals")
            db.execute("UPDATE collab_outbox SET state='blocked' WHERE project=?", (self.y,))
        self.b = self.start("B")
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        self.assertEqual(self.b.view(self.y)["project"]["goal"], "VREF 目标")
        self.assertEqual(self.b.collab.snapshot(self.y)["blocked"], 1)

    def test_goals_vacant_seats_migration_and_release(self):
        self.join()
        with self.assertRaisesRegex(ValueError, "架构"):
            call(self.b, "goal", projectId=self.y, rev=2, goal="越权")
        self.assertEqual(self.b.view(self.y)["project"]["goal"], "VREF 目标")
        with self.assertRaises(ValueError):
            call(self.b, "collabSeat", projectId=self.y, op="release", memberId=self.li, domain="circuit")
        with self.assertRaises(ValueError):
            call(self.a, "collabSeat", projectId=self.x, op="assign", memberId=self.qian, domain="circuit")
        call(self.a, "collabSeat", projectId=self.x, op="assign", memberId=self.qian, domain="architecture")
        self.align()
        call(self.b, "goal", projectId=self.y, rev=2, goal="统一目标", reason="系统与架构")
        self.align()
        self.assertEqual(self.a.view(self.x)["project"]["goal"], "统一目标")
        call(self.a, "collabSeat", projectId=self.x, op="release", memberId=self.qian, domain="architecture")
        call(self.a, "collabSeat", projectId=self.x, op="assign", memberId=self.li, domain="architecture")
        self.align()
        self.assertEqual(self.b.collab.identity(self.y)["domains"], ["layout"])
        client = self.client()
        for event in (
            self.event("project.goal", dict(name="隔离项目", goal="擅改", reason="")),
            self.event("seats.changed", {}),
        ):
            self.assertTrue(client.send(peer.PUSH, event)["rejected"])
        call(self.a, "collabSeat", projectId=self.x, op="release", memberId=self.qian, domain="layout")
        wait_until(lambda: self.b.collab.snapshot(self.y)["paused"])
        self.assertEqual(self.b.collab.identity(self.y)["domains"], [])
        released = self.b.collab.rooms[self.y]
        with patch.object(released, "finish", wraps=released.finish) as finish:
            with self.assertRaisesRegex(ValueError, "释放本机席位"):
                call(self.b, "collabSync", projectId=self.y)
            finish.assert_called_once_with()
        self.assertFalse(any(worker.is_alive() for worker in released.threads))
        with self.assertRaises(ValueError):
            stage(self.b, self.y, "已离席")
        self.assertEqual(client.send("/peer/poll?after=0&wait=0", dict(after=0, wait=0)), {"released": True})

    def test_leave_returns_all_domains_and_preserves_target_and_drawing(self):
        self.join(domains=["layout", "verification"])
        evidence = call(self.b, "capture", projectId=self.y, kind="evidence", body="测量记录",
                        state="active", shared=True)
        target = call(self.b, "capture", projectId=self.y, kind="target", body="VREF 偏差上限 2mV",
                      refs=[pin(evidence)], state="active", shared=True)
        material = approve(self.b, self.y, "已交付版图", domain="layout")
        self.align()
        client = self.client()
        cmd = dict(action="collabLeave", requestId=uid(), projectId=self.y)
        answer = self.b.operate(cmd)
        wait_until(lambda: self.b.collab.snapshot(self.y)["paused"])
        self.assertEqual(self.b.operate(cmd), answer)
        host = self.a.state(self.x)["collab"]
        local = self.b.state(self.y)["collab"]
        log = self.logs(self.a, self.x)
        self.assertEqual(self.logs(self.b, self.y), log)
        self.assertEqual([e["kind"] for e in log].count("member.left"), 1)
        self.assertEqual(log[-1]["memberId"], self.qian)
        self.assertEqual(log[-1]["payload"], {"to": self.li})
        self.assertEqual(client.send(peer.PUSH, log[-1]), {"seq": len(log)})
        self.assertEqual(client.send(peer.PUSH, dict(log[-1], at=log[0]["at"])), {"rejected": True})
        self.assertEqual([m["memberId"] for m in host["members"]], [self.li])
        self.assertEqual(host["members"][0]["domains"], ["circuit", "layout", "verification"])
        self.assertEqual(local["occupied"], host["occupied"])
        self.assertEqual(local["history"], host["history"])
        self.assertEqual(host["history"], [
            dict(at=log[-1]["at"], kind="left", name="钱工", domains=["layout", "verification"], to="李工"),
            dict(at=log[1]["at"], kind="joined", name="钱工", domains=["layout", "verification"], to=""),
            dict(at=log[0]["at"], kind="joined", name="李工", domains=["circuit"], to=""),
        ])
        self.assertFalse(local["online"] or local["pending"] or local["blocked"])
        self.assertIn("仅供查阅", local["issue"])
        self.assertFalse(self.b.collab.identity(self.y)["domains"])
        card = self.a.store.history(self.x, target["id"])[-1]
        self.assertEqual((card["kind"], card["refs"], card["remoteAuthor"]), ("target", [pin(evidence)], "钱工"))
        self.assertTrue(card["peerReadOnly"])
        self.assertIn("设计指标".encode(), dump_archive(self.a, self.x)[1])
        self.assertEqual(self.a.reviews.detail(self.x, material["id"])["ownerId"], self.qian)
        for action, fields in (
            ("collabSync", {}), ("collabLeave", {}), ("shareCard", pin(target)),
            ("capture", dict(body="只读副本不可新增卡片")),
            ("stageSandbox", dict(proposal={"domain": "layout"})),
            ("revise", dict(**pin(target), reason="越权", body="修改历史")),
        ):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "释放"):
                call(self.b, action, projectId=self.y, **fields)
        with self.assertRaises(ValueError):
            stage(self.b, self.y, "离席后的图纸", domain="layout")
        call(self.a, "capture", projectId=self.x, body="退出后的新记录", state="active", shared=True)
        self.assertEqual(client.send(f"/peer/poll?after={len(log)}&wait=0", dict(after=len(log), wait=0)),
                         {"released": True})
        self.b.close()
        call(self.a, "collabPause", projectId=self.x)
        self.b = self.start("B")
        self.assertTrue(self.b.collab.snapshot(self.y)["paused"])
        self.assertFalse(self.b.collab.rooms[self.y].threads)
        self.assertEqual(self.b.reviews.detail(self.y, material["id"])["sha"], material["sha"])
        self.assertEqual(self.logs(self.b, self.y), log)

    def test_leave_rejects_host_invalid_recipient_and_forged_wire_events(self):
        self.join()
        initial = self.a.collab.snapshot(self.x)
        with self.assertRaisesRegex(ValueError, "主机"):
            call(self.a, "collabLeave", projectId=self.x, to=self.qian)
        client = self.client()
        for to in (self.qian, "M-" + uid(), "", "李工", None, 1, False, [], {}):
            with self.subTest(to=to):
                with self.assertRaises(ValueError):
                    call(self.b, "collabLeave", projectId=self.y, to=to)
                self.assertEqual(client.send(peer.PUSH, self.event("member.left", dict(to=to))), {"rejected": True})
        for forged in (
            self.event("member.left", {"to": self.qian}, actor=self.li),
            self.event("member.left", {"to": self.li, "domains": ["circuit"]}),
            self.event("member.left", {"to": self.li, "memberId": self.li}),
        ):
            self.assertEqual(client.send(peer.PUSH, forged), {"rejected": True})
        with self.assertRaises(ValueError):
            call(self.b, "collabLeave", projectId=self.y, memberId=self.li)
        self.align()
        current = self.a.collab.snapshot(self.x)
        for field in ("occupied", "lastSeq", "history"):
            self.assertEqual(current[field], initial[field])

    def test_leave_to_member_transfers_both_sides_of_demands_and_replays_for_late_joiner(self):
        self.join()
        c = self.start("C")
        receipt = call(c, "collabJoin", code=self.invite(), name="王工", domains=["verification"])
        pid, wang = receipt["projectId"], receipt["memberId"]
        self.align()
        target = approve(self.b, self.y, "首版版图", domain="layout")
        self.align()
        incoming = self.ask(self.a, targetMaterial={k: target[k] for k in core_demand.PIN})["id"]
        outgoing = self.ask()["id"]
        self.align()
        call(self.b, "demand", projectId=self.y, id=incoming, op="accept")
        call(self.a, "demand", projectId=self.x, id=outgoing, op="clarify", note="请补充约束")
        self.align()
        call(self.b, "collabLeave", projectId=self.y, to=wang)
        wait_until(lambda: self.b.collab.snapshot(self.y)["paused"])
        host = self.a.collab.snapshot(self.x)
        wait_until(lambda: c.collab.snapshot(pid)["lastSeq"] == host["lastSeq"])
        self.assertEqual(host["occupied"]["layout"], dict(memberId=wang, name="王工"))
        self.assertEqual(host["history"][0]["to"], "王工")
        self.assertEqual(c.collab.identity(pid)["domains"], ["verification", "layout"])
        c.collab.check_assignment(pid, incoming)
        with self.assertRaises(ValueError):
            self.b.collab.check_assignment(self.y, incoming)
        call(c, "demand", projectId=pid, id=outgoing, op="supplement", note="接手人补充")
        drawing = approve(c, pid, "接手续版", domain="layout", shared=False)
        call(c, "demand", projectId=pid, id=incoming, op="deliver", materialId=drawing["id"], note="接手后交付")

        def states(svc, project):
            return {d["id"]: d["state"] for d in svc.collab.snapshot(project)["demands"]}

        wait_until(lambda: states(self.a, self.x) == {incoming: "delivered", outgoing: "open"})
        call(self.a, "demand", projectId=self.x, id=incoming, op="verify",
             verifiedMaterial=dict(pin(drawing), sha=drawing["sha"]))
        call(self.a, "demand", projectId=self.x, id=outgoing, op="accept")
        circuit = approve(self.a, self.x, "电路接口", domain="circuit", shared=False)
        call(self.a, "demand", projectId=self.x, id=outgoing, op="deliver", materialId=circuit["id"], note="核对")
        wait_until(lambda: states(c, pid)[outgoing] == "delivered")
        call(c, "demand", projectId=pid, id=outgoing, op="verify",
             verifiedMaterial=dict(pin(circuit), sha=circuit["sha"]))
        wait_until(lambda: states(self.a, self.x)[outgoing] == "verified")
        late = self.start("late")
        z = call(late, "collabJoin", code=self.invite(), name="赵工", domains=["architecture"])["projectId"]
        wait_until(lambda: not late.collab.snapshot(z)["catchingUp"])
        final = self.a.collab.snapshot(self.x)
        self.assertEqual(states(late, z), {incoming: "verified", outgoing: "verified"})
        self.assertEqual(self.logs(self.a, self.x), self.logs(late, z))
        self.assertEqual(late.collab.snapshot(z)["history"], final["history"])
        demand = next(d for d in late.collab.snapshot(z)["demands"] if d["id"] == outgoing)
        self.assertEqual(demand["fromMemberId"], self.qian)
        self.assertEqual(demand["comments"][-1]["memberId"], wang)
        self.assertEqual(late.reviews.detail(z, target["id"])["ownerId"], self.qian)

    def test_membership_history_uses_log_order_and_caps_real_roster_changes(self):
        self.host()
        self.assertEqual(self.b.state(self.y)["collab"]["history"], [])
        with self.a.collab.lock, self.a.store._open(write=True) as db:
            roster = core_collab._room(db, self.x)["roster"]
            for i in range(27):
                key = "M-" + uid()
                roster[key] = core_collab._member(key, f"同事{i}", ["layout"], "P-" + uid())
                self.a.collab._seat_event(db, self.x, roster)
                roster[key]["domains"].append("verification")
                self.a.collab._seat_event(db, self.x, roster)
                del roster[key]
                self.a.collab._seat_event(db, self.x, roster)
        history = self.a.collab.snapshot(self.x)["history"]
        self.assertEqual(len(history), 50)
        self.assertEqual([(e["kind"], e["name"]) for e in history],
                         [(kind, f"同事{i}") for i in range(26, 1, -1) for kind in ("left", "joined")])
        self.assertEqual(history[0]["domains"], ["layout", "verification"])
        self.assertEqual(history[1]["domains"], ["layout"])

    def test_private_k001_collision_shared_revisions_and_downstream_tasks(self):
        first = call(self.a, "capture", projectId=self.x, body="作者未核实的个人笔记")
        private = call(self.b, "capture", projectId=self.y, body="对端私有笔记", state="active")
        self.assertEqual(first["code"], private["code"])
        self.join()
        active = call(
            self.a,
            "revise",
            projectId=self.x,
            **pin(first),
            reason="人工核对",
            state="active",
            body="已核实 VREF 标准",
            title="接口规则",
            shared=True,
        )
        self.align()
        incoming = self.b.history(self.y, active["id"])["history"][-1]
        self.assertEqual(
            (
                incoming["code"],
                incoming["remoteCode"],
                incoming["remoteAuthor"],
                incoming["remoteDomain"],
                incoming["rev"],
            ),
            ("K002", "K001", "李工", "circuit", 2),
        )
        self.assertTrue(incoming["peerReadOnly"])
        self.assertFalse(self.b.collab.can_edit_shared_card(self.y, incoming))
        self.assertEqual(self.b.search(self.y, "VREF")["ids"], [active["id"]])
        for op in ("revise", "retire"):
            edit = dict(action=op, requestId=uid(), projectId=self.y, **pin(incoming), reason="越权修改")
            with self.assertRaisesRegex(ValueError, "只读"):
                self.b.operate(edit)
            with self.assertRaisesRegex(ValueError, "只读"):
                self.b.store.change(edit)
        local = call(
            self.b, "capture", projectId=self.y, body="按接口规则画图", refs=[pin(incoming)], state="active"
        )
        spec = dict(projectId=self.y, flow="technical", task="比较接口", include=[incoming["id"]], budget=5800)
        preview = self.b.preview(spec)
        self.assertFalse(preview["blockers"])
        call(self.b, "dispatch", spec=spec, digest=preview["digest"], confirmed=True)
        self.assertFalse(self.b.state(self.y)["runs"][0]["stale"])
        updated = call(
            self.a, "revise", projectId=self.x, **pin(active), reason="核对规范", body="VREF 条件变化"
        )
        self.align()
        state = self.b.state(self.y)
        self.assertTrue(state["runs"][0]["stale"])
        self.assertTrue(next(c["stale"] for c in state["cards"] if c["id"] == local["id"]))
        self.assertEqual(next(c["rev"] for c in state["cards"] if c["id"] == private["id"]), 1)
        call(self.a, "retire", projectId=self.x, **pin(updated), reason="撤销")
        self.align()
        series = self.b.history(self.y, active["id"])["history"]
        self.assertEqual(
            [(c["rev"], c["state"]) for c in series], [(2, "active"), (3, "active"), (4, "retired")]
        )
        for svc, pid, revisions in ((self.a, self.x, [1, 2, 3, 4]), (self.b, self.y, [2, 3, 4])):
            head = next(c for c in svc.view(pid)["cards"] if c["id"] == active["id"])
            for history in (svc.store.history(pid, active["id"]), svc.history(pid, active["id"])["history"]):
                self.assertEqual([c["rev"] for c in history], revisions)
                for card in [head, *history]:
                    keys = ("shared", "domain", "sharedFromRev")
                    if card["rev"] == 1:
                        self.assertTrue(set(keys).isdisjoint(card))
                    else:
                        self.assertEqual(tuple(card.get(k) for k in keys), (True, "circuit", 2))
        self.assertNotIn("shared", self.b.store.history(self.y, private["id"])[0])
        archive, content = dump_archive(self.b, self.y)
        self.assertNotIn("作者未核实的个人笔记".encode(), content)
        self.assertEqual(archive["history"][active["id"]][0]["rev"], 2)
        self.assertEqual(len(archive["history"][active["id"]]), 3)
        self.assertFalse(any("对端私有笔记" in str(row) for row in self.logs(self.a, self.x)))

    def synced_proposal(self, key):
        self.align()
        host = self.a.collab.snapshot(self.x)["cardProposals"]
        self.assertEqual(self.b.collab.snapshot(self.y)["cardProposals"], host)
        return next(p for p in host if p["id"] == key)

    def test_proposal_supplement_and_decision_require_the_seen_event_when_supplied(self):
        self.join()
        card = knowledge("必须核对稳态输出纹波。")
        key = call(self.b, "proposeCard", projectId=self.y, card=card)["id"]
        original = self.synced_proposal(key)["lastEventId"]
        call(self.a, "decideCardProposal", projectId=self.x, id=key, decision="needs_detail",
             note="请补充负载条件", expectedLastEventId=original)
        returned = self.synced_proposal(key)
        supplement = dict(projectId=self.y, id=key, card=dict(card, scope="轻载稳态"), note="已补充负载")
        with self.assertRaisesRegex(core_store.Conflict, "该知识提案已有新补充或状态更新"):
            call(self.b, "supplementCardProposal", **supplement, expectedLastEventId=original)
        self.assertEqual(self.synced_proposal(key), returned)
        call(self.b, "supplementCardProposal", **supplement, expectedLastEventId=returned["lastEventId"])
        latest = self.synced_proposal(key)
        approve = dict(projectId=self.x, id=key, decision="approve")
        with self.assertRaisesRegex(core_store.Conflict, "该知识提案已有新补充或状态更新"):
            call(self.a, "decideCardProposal", **approve, expectedLastEventId=returned["lastEventId"])
        self.assertEqual(self.synced_proposal(key), latest)
        self.assertFalse(self.a.view(self.x)["cards"])
        call(self.a, "decideCardProposal", **approve, expectedLastEventId=latest["lastEventId"])
        self.assertEqual(self.synced_proposal(key)["state"], "approved")

    def test_member_conflict_supplement_merge_and_automatic_knowledge_sync(self):
        self.join()
        first = call(self.a, "capture", projectId=self.x, state="active", shared=True,
                     **knowledge("VIN=5 V 时必须复核输出纹波。"))
        self.align()
        self.assertEqual(first["code"], "K001")
        request = dict(action="proposeCard", projectId=self.y, requestId=uid(),
                       card=knowledge("VIN=3 V 时必须复核输出纹波。"))
        result = self.b.operate(request)
        self.assertEqual(result, self.b.operate(request))
        key, audit = result["id"], result["audit"]
        self.assertRegex(key, "^KPR-[0-9a-f]{32}$")
        self.assertEqual((result["state"], audit["verdict"]), ("needs_detail", "conflict"))
        self.assertTrue(audit["questions"])
        self.assertIn("K001", str(audit))
        proposal = self.synced_proposal(key)
        self.assertEqual((proposal["fromMemberId"], proposal["fromDomain"], proposal["fromName"]),
                         (self.qian, "layout", "钱工"))
        self.assertEqual((proposal["state"], proposal["audit"]), ("needs_detail", audit))
        with self.assertRaisesRegex(ValueError, "仍与现有项目知识存在冲突，请先通知上传者补充适用边界或合并内容。"):
            call(self.a, "decideCardProposal", projectId=self.x, id=key, decision="approve")
        self.assertEqual(len(self.a.view(self.x)["cards"]), 1)
        combined = knowledge("常规模式 VIN=5 V，低压模式 VIN=3 V，均须复核输出纹波。", scope="稳态，区分供电模式")
        note = "3 V 只适用于低压模式，补入同一条规则。"
        call(self.b, "supplementCardProposal", projectId=self.y, id=key, note=note, card=combined,
             op="merge", targetId=first["id"], baseRev=1)
        pending = self.synced_proposal(key)
        self.assertEqual((pending["state"], pending["op"], pending["targetId"], pending["baseRev"]),
                         ("pending", "merge", first["id"], 1))
        self.assertEqual(pending["comments"][-1]["note"], note)
        final = dict(combined, title="稳态纹波复核", pinned=True)
        command = dict(action="decideCardProposal", requestId=uid(), projectId=self.x, id=key,
                       decision="approve", mergedCard=final, note="已核对两种供电模式")
        receipt = self.a.operate(command)
        self.assertEqual(receipt, self.a.operate(command))
        accepted = self.synced_proposal(key)
        self.assertEqual((accepted["state"], accepted["resolvedCardId"], accepted["resolvedRev"]),
                         ("approved", first["id"], 2))
        self.assertEqual(accepted["comments"][-1]["note"], command["note"])
        for svc, pid in ((self.a, self.x), (self.b, self.y)):
            (head,) = svc.view(pid)["cards"]
            self.assertEqual((head["id"], head["code"], head["rev"], head["state"]),
                             (first["id"], "K001", 2, "active"))
            self.assertEqual({k: head[k] for k in final}, final)
            self.assertEqual([e["kind"] for e in self.logs(svc, pid)[-4:]],
                             ["card.proposed", "card.supplemented", "card.published", "card.decided"])
        with self.assertRaises(ValueError):
            self.a.operate(dict(command, requestId=uid()))
        late = self.start("C")
        pid = call(late, "collabJoin", code=self.invite(), name="王工", domains=["verification"])["projectId"]
        wait_until(lambda: not late.collab.snapshot(pid)["catchingUp"])
        self.assertEqual(late.collab.snapshot(pid)["cardProposals"], [accepted])
        self.assertEqual(late.store.history(pid, first["id"])[-1]["body"], final["body"])

    def test_return_to_uploader_and_reject_unauthorized_commands_and_signed_events(self):
        self.join()
        card = knowledge("必须核对稳态输出纹波。")
        key = call(self.b, "proposeCard", projectId=self.y, card=card)["id"]
        self.assertEqual(self.synced_proposal(key)["state"], "pending")
        with self.assertRaises(ValueError):
            call(self.a, "supplementCardProposal", projectId=self.x, id=key, note="冒名补充", card=card)
        for decision in ("needs_detail", "decline", "approve"):
            with self.assertRaises(ValueError):
                call(self.b, "decideCardProposal", projectId=self.y, id=key, decision=decision, note="越权")
            if decision != "approve":
                with self.assertRaises(ValueError):
                    call(self.a, "decideCardProposal", projectId=self.x, id=key, decision=decision, note=" ")
        note = "请补充轻载下的测量条件"
        call(self.a, "decideCardProposal", projectId=self.x, id=key, decision="needs_detail", note=note)
        returned = self.synced_proposal(key)
        self.assertEqual((returned["state"], returned["comments"][-1]["note"]), ("needs_detail", note))
        payload = self.logs(self.a, self.x)[-1]["payload"]
        with self.assertRaises(ValueError):
            call(self.b, "supplementCardProposal", projectId=self.y, id=key, note="", card=card)
        call(self.b, "supplementCardProposal", projectId=self.y, id=key, note="已补充测量条件",
             card=dict(card, scope="轻载，室温"))
        before = self.synced_proposal(key)
        self.assertEqual(before["state"], "pending")
        # Reuse a valid decision payload with a fresh event ID and the uploader's own signing key.
        forged = self.event("card.decided", dict(payload, previous=before["lastEventId"]))
        self.assertEqual(self.client().send(peer.PUSH, forged), {"rejected": True})
        self.assertEqual(self.synced_proposal(key), before)
        call(self.a, "decideCardProposal", projectId=self.x, id=key, decision="decline", note="缺少测试记录")
        self.assertEqual(self.synced_proposal(key)["state"], "declined")
        with self.assertRaises(ValueError):
            call(self.b, "supplementCardProposal", projectId=self.y, id=key, card=card, note="已关闭")
        self.assertFalse(self.b.view(self.y)["cards"])

    def test_approver_selects_a_merge_target_despite_different_local_card_codes(self):
        private = call(self.a, "capture", projectId=self.x, state="active", title="未公开的测量记录",
                       body="VIN=3 V 时必须复核输出纹波。")
        self.join()
        first = call(self.a, "capture", projectId=self.x, state="active", shared=True,
                     **knowledge("VIN=5 V 时必须复核输出纹波。"))
        self.align()
        (remote,) = self.b.view(self.y)["cards"]
        self.assertEqual((remote["code"], remote["remoteCode"]), ("K001", "K002"))
        key = call(self.b, "proposeCard", projectId=self.y,
                   card=knowledge("VIN=3 V 时必须复核输出纹波。"))["id"]
        self.assertEqual(self.synced_proposal(key)["state"], "needs_detail")
        merged = knowledge("常规模式与低压模式都必须复核输出纹波。", scope="稳态，常规 5 V 及低压 3 V")
        params = dict(projectId=self.x, id=key, decision="approve", mergedCard=merged, mergeTargetId=first["id"])
        with self.assertRaises(ValueError):
            call(self.a, "decideCardProposal", **params, mergeTargetRev=2)
        call(self.a, "decideCardProposal", **params, mergeTargetRev=1)
        result = self.synced_proposal(key)
        self.assertEqual((result["resolvedCardId"], result["resolvedRev"]), (first["id"], 2))
        (updated,) = self.b.view(self.y)["cards"]
        self.assertEqual((updated["code"], updated["body"]), ("K001", merged["body"]))
        wire = str(self.logs(self.a, self.x))
        self.assertNotIn(private["id"], wire)
        self.assertNotIn("未公开的测量记录", wire)

    def test_audit_scope_questions_duplicates_and_explicit_conflict_override(self):
        self.join()
        first = call(self.a, "capture", projectId=self.x, state="active", shared=True,
                     **knowledge("VIN=5 V 时必须复核输出纹波。", scope="满载"))
        self.align()
        unclear = call(self.b, "proposeCard", projectId=self.y, card=knowledge("是否复核纹波？"))
        self.assertEqual(unclear["state"], "needs_detail")
        self.assertTrue(self.synced_proposal(unclear["id"])["audit"]["questions"])
        duplicate = call(self.b, "proposeCard", projectId=self.y,
                         card=knowledge("VIN=5 V 时必须复核输出纹波。", scope="满载"))
        self.assertEqual(duplicate["state"], "pending")
        self.assertIn(duplicate["audit"]["verdict"], ("duplicate", "merge"))
        self.assertIn(first["id"], str(duplicate["audit"]))
        changed = knowledge("VIN=3 V 时必须复核输出纹波。", scope="满载")
        proposal = call(self.b, "proposeCard", projectId=self.y, card=changed)
        self.assertEqual(self.synced_proposal(proposal["id"])["state"], "needs_detail")
        update = call(self.b, "supplementCardProposal", projectId=self.y, id=proposal["id"],
                      card=dict(changed, scope="仅适用于轻载"), note="已确认两项要求分属不同负载。")
        self.assertEqual(self.synced_proposal(update["id"])["state"], "pending")
        decision = dict(projectId=self.x, id=proposal["id"], decision="approve", mergedCard=changed)
        for bypass in (False, 1, "true"):
            with self.assertRaises(ValueError):
                call(self.a, "decideCardProposal", **decision, allowConflict=bypass)
        call(self.a, "decideCardProposal", **decision, allowConflict=True, note="已核实两种供电模式")
        self.assertEqual(self.synced_proposal(proposal["id"])["state"], "approved")
        self.assertEqual(len(self.b.view(self.y)["cards"]), 2)

    def test_knowledge_pins_privacy_and_retirement_require_a_current_shared_target(self):
        self.join()
        original = call(self.a, "capture", projectId=self.x, state="active", shared=True, body="待撤回的规范")
        private = call(self.b, "capture", projectId=self.y, state="active", body="个人记录")
        self.align()
        card = knowledge("必须配置纹波测量带宽。")
        target = dict(targetId=original["id"], baseRev=1)
        for fields in (
            dict(card=dict(card, source=r"C:\private\measurement.csv")),
            dict(card=dict(card, refs=[pin(private)])),
            dict(card=dict(card, refs=[dict(pin(original), rev=99)])),
            dict(card=dict(card, title="文" * 161)),
            dict(card=dict(card, state="active")),
            dict(card=card, op="revise", targetId=private["id"], baseRev=1),
            dict(card=card, op="merge", targetId=original["id"], baseRev=True),
            dict(op="retire", **target),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                call(self.b, "proposeCard", projectId=self.y, **fields)
        self.assertFalse(self.b.collab.snapshot(self.y)["cardProposals"])
        sender = self.client()
        payload = self.logs(self.a, self.x)[-1]["payload"]
        for domain in ("circuit", "layout"):
            forged = dict(payload, rev=2, body="伪造修订", domain=domain)
            self.assertEqual(sender.send(peer.PUSH, self.event("card.published", forged)), {"rejected": True})
        stale = call(self.b, "proposeCard", projectId=self.y, op="retire", reason="测试更新", **target)["id"]
        self.synced_proposal(stale)
        current = call(self.a, "revise", projectId=self.x, **pin(original), body="修订后的规范", reason="重新复核")
        self.align()
        with self.assertRaises(ValueError):
            call(self.a, "decideCardProposal", projectId=self.x, id=stale, decision="approve")
        key = call(self.b, "proposeCard", projectId=self.y, op="retire", reason="新规范已经取代此项",
                   targetId=current["id"], baseRev=current["rev"])["id"]
        self.synced_proposal(key)
        call(self.a, "decideCardProposal", projectId=self.x, id=key, decision="approve")
        self.assertEqual(self.synced_proposal(key)["resolvedRev"], 3)
        self.assertEqual(self.b.store.history(self.y, original["id"])[-1]["state"], "retired")
        with self.assertRaises(ValueError):
            call(self.b, "proposeCard", projectId=self.y, op="merge", targetId=current["id"], baseRev=3, card=card)

    def test_architect_approval_rolls_back_publication_and_retries_once(self):
        self.join(domains=["architecture"])
        card = knowledge("必须核对输出纹波峰峰值。")
        key = call(self.a, "proposeCard", projectId=self.x, card=card)["id"]
        self.synced_proposal(key)
        call(self.b, "collabPause", projectId=self.y)
        command = dict(action="decideCardProposal", projectId=self.y, requestId=uid(), id=key, decision="approve")
        with self.b.store._open(write=True) as db:
            db.execute("""CREATE TRIGGER fail_decision BEFORE INSERT ON collab_outbox
                          WHEN json_extract(NEW.body,'$.kind')='card.decided'
                          BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        with self.assertRaises(core_store.Conflict):
            self.b.operate(command)
        self.assertFalse(self.b.view(self.y)["cards"])
        self.assertEqual(self.b.collab.snapshot(self.y)["cardProposals"][0]["state"], "pending")
        with self.b.store._open(write=True) as db:
            self.assertFalse(db.execute("SELECT 1 FROM collab_outbox").fetchone())
            db.execute("DROP TRIGGER fail_decision")
        write_card = self.b.store._write_card

        def require_author(db, project, data, worker, revalidate, allow_peer_edit, author_name):
            self.assertEqual((revalidate, allow_peer_edit, author_name), (False, True, "李工"))
            options = dict(revalidate=revalidate, allow_peer_edit=allow_peer_edit, author_name=author_name)
            params = inspect.signature(write_card).parameters
            return write_card(db, project, data, worker, **{k: v for k, v in options.items() if k in params})

        with patch.object(self.b.store, "_write_card", require_author):
            receipt = self.b.operate(command)
            self.assertEqual(self.b.operate(command), receipt)
        call(self.b, "collabSync", projectId=self.y)
        resolved = self.synced_proposal(key)
        self.assertEqual((resolved["state"], resolved["resolvedRev"]), ("approved", 1))
        for svc, pid in ((self.a, self.x), (self.b, self.y)):
            (head,) = svc.view(pid)["cards"]
            self.assertEqual((head["id"], head["body"]), (resolved["resolvedCardId"], card["body"]))
            self.assertEqual([e["kind"] for e in self.logs(svc, pid)[-2:]], ["card.published", "card.decided"])

    def sync_rejected_proposal(self):
        call(self.b, "collabSync", projectId=self.y)

        def settled():
            replica = self.b.collab.snapshot(self.y)
            return (replica["blocked"] and not replica["pending"]
                    and replica["lastSeq"] == self.a.collab.snapshot(self.x)["lastSeq"])

        wait_until(settled)
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        self.assertEqual(self.a.collab.snapshot(self.x)["cardProposals"], self.b.collab.snapshot(self.y)["cardProposals"])

    def test_rejected_offline_proposal_restores_the_host_projection(self):
        self.join()
        first = call(self.a, "capture", projectId=self.x, state="active", shared=True, body="原版核验规范")
        self.align()
        call(self.b, "collabPause", projectId=self.y)
        call(self.b, "proposeCard", projectId=self.y, op="revise", targetId=first["id"], baseRev=1,
             card=knowledge("必须复核输出纹波。"))
        self.assertEqual(len(self.b.collab.snapshot(self.y)["cardProposals"]), 1)
        call(self.a, "revise", projectId=self.x, **pin(first), reason="工况更新", body="新版核验规范")
        self.sync_rejected_proposal()
        self.assertFalse(self.b.collab.snapshot(self.y)["cardProposals"])
        self.assertEqual(self.b.store.history(self.y, first["id"])[-1]["rev"], 2)

    def test_host_decline_supersedes_offline_architect_approval_and_publication(self):
        self.join(domains=["architecture"])
        key = call(self.a, "proposeCard", projectId=self.x, card=knowledge("必须复核纹波测量带宽。"))["id"]
        self.synced_proposal(key)
        call(self.b, "collabPause", projectId=self.y)
        call(self.b, "decideCardProposal", projectId=self.y, id=key, decision="approve")
        call(self.a, "decideCardProposal", projectId=self.x, id=key, decision="decline", note="依据不完整")
        self.sync_rejected_proposal()
        self.assertFalse(self.a.view(self.x)["cards"])
        self.assertFalse(self.b.view(self.y)["cards"])
        self.assertNotIn("card.published", [e["kind"] for e in self.logs(self.a, self.x)])
        (decision,) = self.b.collab.snapshot(self.y)["cardProposals"]
        self.assertEqual((decision["state"], decision["comments"][-1]["note"]), ("declined", "依据不完整"))

    def test_architect_offline_merge_does_not_shadow_a_concurrent_host_revision(self):
        self.join(domains=["architecture"])
        first = call(self.a, "capture", projectId=self.x, state="active", shared=True, body="原规范")
        key = call(self.a, "proposeCard", projectId=self.x, op="revise", targetId=first["id"],
                   baseRev=1, card=knowledge("必须核对纹波测量位置。"))["id"]
        self.synced_proposal(key)
        call(self.b, "collabPause", projectId=self.y)
        call(self.b, "decideCardProposal", projectId=self.y, id=key, decision="approve")
        call(self.a, "revise", projectId=self.x, **pin(first), body="主机已修订", reason="适用范围变化")
        self.sync_rejected_proposal()
        for svc, pid in ((self.a, self.x), (self.b, self.y)):
            self.assertEqual([c["body"] for c in svc.store.history(pid, first["id"])], ["原规范", "主机已修订"])
            self.assertEqual(svc.collab.snapshot(pid)["cardProposals"][0]["state"], "pending")

    def test_export_after_two_offline_edits_lose_to_one_host_revision(self):
        self.join(domains=["architecture"])
        first = call(self.b, "capture", projectId=self.y, body="原始规范", state="active", shared=True)
        self.align()
        call(self.b, "collabPause", projectId=self.y)
        second = call(self.b, "revise", projectId=self.y, **pin(first), body="离线修订甲", reason="核实")
        third = call(self.b, "revise", projectId=self.y, **pin(second), body="离线修订乙", reason="补充")
        self.job_source(self.b, self.y, deliveryTarget="architecture", include=[first["id"]])
        self.assertEqual(self.b.get_architecture(self.y)["architecture"]["refs"], [pin(third)])
        call(self.a, "revise", projectId=self.x, **pin(first), body="主机修订", reason="主机已核实")
        self.sync_rejected_proposal()
        view = self.b.view(self.y)
        self.assertEqual([c["body"] for c in self.b.store.history(self.y, first["id"])], ["原始规范", "主机修订"])
        self.assertEqual({c["body"] for c in view["cards"] if c["state"] == "draft"}, {"离线修订甲", "离线修订乙"})
        blob, _ = self.b.export(self.y, view["version"])
        with ZipFile(BytesIO(blob)) as bundle:
            run, = json.loads(bundle.read("index.json"))["runs"]
            doc, = json.loads(bundle.read("architectures.json"))
        self.assertEqual(doc["refs"], [])
        self.assertTrue(run["stale"])
        for step in run["steps"]:
            self.assertTrue(step["needsReview"])
            self.assertNotIn(pin(third), step["coreRefs"])
            self.assertIn(pin(third), self.b.desk.rows[step["id"]]["coreRefs"])
        self.assertEqual(self.b.get_architecture(self.y)["architecture"]["refs"], [pin(third)])

    def test_responsible_members_revise_and_retire_each_others_shared_card(self):
        call(self.a, "capture", projectId=self.x, body="占用本机 K001")
        self.join(domains=["architecture"])
        original = call(self.b, "capture", projectId=self.y, body="架构规则", state="active", shared=True)
        self.align()

        def edit(svc, pid, op, **changes):
            head = next(c for c in svc.view(pid)["cards"] if c["id"] == original["id"])
            self.assertTrue(svc.collab.can_edit_shared_card(pid, head))
            data = dict(action=op, projectId=pid, requestId=uid(), **pin(head), reason="负责人核实", **changes)
            if not head.get("peerReadOnly") or "allow_peer_edit" in inspect.signature(svc.store._write_card).parameters:
                svc.operate(data)
            else:
                # The standalone protocol branch predates the service's peer-edit keyword.
                with svc.collab.lock, svc.store._open(write=True) as db:
                    svc.collab._write_shared_card(db, pid, data, svc.collab.identity(pid)["name"])
            self.align()

        edit(self.a, self.x, "revise", body="主机修订架构规则")
        edit(self.a, self.x, "revise", body="主机补充适用范围")
        edit(self.b, self.y, "retire")
        for svc, pid, code in ((self.a, self.x, "K002"), (self.b, self.y, "K001")):
            history = svc.store.history(pid, original["id"])
            self.assertEqual([(c["rev"], c["state"]) for c in history],
                             [(1, "active"), (2, "active"), (3, "active"), (4, "retired")])
            self.assertEqual({c["code"] for c in history}, {code})
            self.assertEqual(history[1]["body"], "主机修订架构规则")
            self.assertEqual(history[-1]["body"], "主机补充适用范围")
            self.assertEqual(svc.collab.snapshot(pid)["conflicts"], [])
            events = [e for e in self.logs(svc, pid) if e["kind"] == "card.published"]
            self.assertEqual([(e["memberId"], e["payload"]["domain"]) for e in events],
                             [(self.qian, "architecture"), (self.li, "circuit"), (self.li, "circuit"),
                              (self.qian, "architecture")])

    def test_copied_private_card_id_quarantines_descendants_but_advances_poll(self):
        with patch.object(core_store.uuid, "uuid4", return_value=uuid4()):
            root = call(self.a, "capture", projectId=self.x, body="团队原件", state="active")
            private = call(self.b, "capture", projectId=self.y, body="本机副本", state="active")
        self.assertEqual(root["id"], private["id"])
        self.join()
        call(self.b, "collabPause", projectId=self.y)
        call(self.a, "shareCard", projectId=self.x, **pin(root))
        child = call(self.a, "capture", projectId=self.x, body="派生", state="active", refs=[pin(root)], shared=True)
        call(self.a, "capture", projectId=self.x, body="下游", state="active", refs=[pin(child)], shared=True)
        call(self.a, "revise", projectId=self.x, **pin(child), refs=[], reason="移除依据")
        other = call(self.a, "capture", projectId=self.x, body="独立", state="active", shared=True)
        call(self.b, "collabSync", projectId=self.y)
        self.align()
        self.assertEqual(self.b.collab.snapshot(self.y)["conflicts"], [3, 4, 5, 6])
        cards = {card["id"]: card for card in self.b.view(self.y)["cards"]}
        self.assertEqual(set(cards), {private["id"], other["id"]})
        self.assertEqual(cards[private["id"]]["body"], "本机副本")
        self.assertFalse(cards[private["id"]].get("shared"))
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))

    def test_unshared_upstream_ref_atomic_refusal_and_valid_graph(self):
        self.join()
        root = call(self.a, "capture", projectId=self.x, body="本机依据", state="active")
        child = call(self.a, "capture", projectId=self.x, body="派生规则", refs=[pin(root)], state="active")
        with self.assertRaisesRegex(ValueError, "^请先共享所引用的上游依据卡。$"):
            call(self.a, "shareCard", projectId=self.x, **pin(child))
        with self.assertRaisesRegex(ValueError, "^请先共享所引用的上游依据卡。$"):
            call(
                self.a,
                "capture",
                projectId=self.x,
                body="不得落库",
                state="active",
                refs=[pin(root)],
                shared=True,
            )
        self.assertEqual(len(self.a.view(self.x)["cards"]), 2)
        call(self.a, "shareCard", projectId=self.x, **pin(root))
        command = dict(action="shareCard", requestId=uid(), projectId=self.x, **pin(child))
        receipt = self.a.operate(command)
        self.align()
        self.assertEqual(self.b.view(self.y)["version"], 4)
        archive, _ = dump_archive(self.b, self.y)
        self.assertEqual(archive["history"][child["id"]][0]["refs"], [pin(root)])
        local = call(self.a, "capture", projectId=self.x, body="保密依据", state="active")
        with self.assertRaisesRegex(ValueError, "请先共享"):
            call(self.a, "revise", projectId=self.x, **pin(child), refs=[pin(local)], reason="不允许")
        self.assertEqual(len(self.a.store.history(self.x, child["id"])), 1)
        with self.assertRaises(ValueError):
            call(self.a, "capture", projectId=self.x, body="没核实", shared=True)
        with self.assertRaises(ValueError):
            call(self.a, "revise", projectId=self.x, **pin(child), state="draft", reason="改回草稿")
        with self.assertRaisesRegex(ValueError, "脱敏"):
            call(self.a, "capture", projectId=self.x, state="active", shared=True, body=r"C:\fake\design.txt")
        with self.assertRaisesRegex(ValueError, "脱敏"):
            call(self.a, "capture", projectId=self.x, state="active", shared=True, body=self.code)
        call(self.a, "revise", projectId=self.x, **pin(root), body="修订依据", reason="更新")
        with self.assertRaisesRegex(core_store.Conflict, "核实现行"):
            self.a.operate(dict(command, requestId=uid()))
        self.assertEqual(self.a.operate(command), receipt)

    def test_approval_and_event_gap_is_recoverable(self):
        self.join()
        proposal = stage(self.a, self.x, "原件")
        with patch.object(self.a.collab, "share_approved", side_effect=ValueError("模拟批准后中断")):
            with self.assertRaisesRegex(ValueError, "中断"):
                decide(self.a, self.x, proposal)
        self.assertTrue(self.a.reviews.detail(self.x, proposal["id"])["shared"])
        self.a.close()
        self.a = self.start("A")
        self.align()
        self.assertEqual(self.b.reviews.detail(self.y, proposal["id"])["sha"], proposal["sha"])
        self.assertEqual(len(self.logs(self.a, self.x)), 3)
        self.a.close()
        self.a = self.start("A")
        self.assertEqual(len(self.logs(self.a, self.x)), 3)

    def test_invalid_shared_decision_is_refused_before_material_preparation(self):
        self.join()
        item = stage(self.a, self.x, "待审材料")
        with patch.object(self.a.collab, "check_material") as prepare, patch.object(
            self.a.reviews.gate, "decide"
        ) as decide_gate:
            for shared, decision in ((True, "return"), (True, "other"), ("false", "approve"),
                                     (1, "approve"), (0, "return"), (None, "approve")):
                with self.subTest(shared=shared, decision=decision):
                    with self.assertRaisesRegex(ValueError, "^仅协同批准时可交接。$"):
                        call(
                            self.a, "decide", projectId=self.x, **pin(item), sha=item["sha"],
                            confirmed=True, ackUnknown=True, shared=shared, decision=decision, note="核对",
                        )
            prepare.assert_not_called()
            decide_gate.assert_not_called()
        self.assertEqual(self.a.reviews.detail(self.x, item["id"])["state"], "proposed")
        self.assertEqual(len(self.logs(self.a, self.x)), 2)

    def test_offline_decline_rebases_over_host_supplement(self):
        key = self.offline_clarification(self.a)
        call(self.a, "demand", projectId=self.x, id=key, op="supplement", note="宽度 2u")
        call(self.b, "demand", projectId=self.y, id=key, op="decline", note="超出工艺范围")
        self.assertEqual(self.b.collab.snapshot(self.y)["demands"][0]["state"], "declined")
        call(self.b, "collabSync", projectId=self.y)
        self.align()
        for svc, pid in ((self.a, self.x), (self.b, self.y)):
            events = self.logs(svc, pid)
            self.assertEqual([e["payload"]["op"] for e in events[3:]], ["clarify", "supplement", "decline"])
            ticket = svc.collab.snapshot(pid)["demands"][0]
            self.assertEqual(ticket["state"], "declined")
            self.assertCountEqual(
                [c["eventId"] for c in ticket["comments"]], [e["eventId"] for e in events[3:]]
            )
        self.ask(self.a, title="下一单")
        self.align()
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))

    def test_host_decline_blocks_offline_supplement_before_push_and_poll_continues(self):
        key = self.offline_clarification(self.b)
        call(self.a, "demand", projectId=self.x, id=key, op="decline", note="无法实现")
        call(self.b, "demand", projectId=self.y, id=key, op="supplement", note="以新版为准")
        self.assertEqual(self.b.collab.snapshot(self.y)["demands"][0]["state"], "open")
        # Let the poll lane see the conflict before the push lane can submit it.
        release = threading.Event()
        replicate = self.b.collab._replicate

        def poll_first(rt, room, lane):
            if lane == "push":
                release.wait(8)
            replicate(rt, room, lane)

        try:
            with patch.object(self.b.collab, "_replicate", poll_first):
                call(self.b, "collabSync", projectId=self.y)
            wait_until(lambda: self.b.collab.snapshot(self.y)["lastSeq"] == 5)
            member = self.b.collab.snapshot(self.y)
            self.assertEqual((member["pending"], member["blocked"], member["issue"]), (0, 1, ""))
            self.assertTrue(member["online"])
            ticket = member["demands"][0]
            self.assertEqual(ticket["state"], "declined")
            self.assertEqual(ticket, dict(self.a.collab.snapshot(self.x)["demands"][0], projectId=self.y))
            with self.b.store._open() as db:
                row = db.execute("SELECT state,body FROM collab_outbox WHERE project=?", (self.y,)).fetchone()
                self.assertEqual(
                    (row["state"], json.loads(row["body"])["payload"]["op"]), ("blocked", "supplement")
                )
        finally:
            release.set()
        self.ask(self.a, title="下一单")
        wait_until(lambda: self.b.collab.snapshot(self.y)["lastSeq"] == 6)
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        self.assertEqual(self.b.collab.snapshot(self.y)["blocked"], 1)

    def test_push_rejection_removes_optimistic_demand_and_blocks_dependent_comment(self):
        self.join()
        call(self.b, "collabPause", projectId=self.y)
        rejected = self.ask()["id"]
        call(self.b, "demand", projectId=self.y, id=rejected, op="comment", note="随单说明")
        kept = self.ask(title="可独立同步")["id"]
        original = self.a.collab._push
        attempts = []

        def reject_one(pid, actor, event):
            attempts.append(event["payload"]["id"])
            if attempts[-1] == rejected:
                raise core_store.Conflict("主机拒绝")
            return original(pid, actor, event)

        with patch.object(self.a.collab, "_push", reject_one):
            call(self.b, "collabSync", projectId=self.y)
            wait_until(lambda: self.b.collab.snapshot(self.y)["lastSeq"] == 3)
        self.assertEqual(attempts, [rejected, kept])
        member = self.b.collab.snapshot(self.y)
        self.assertEqual((member["pending"], member["blocked"]), (0, 2))
        self.assertEqual([d["id"] for d in member["demands"]], [kept])
        self.assertTrue(self.ask(title="拒绝后仍能开单")["code"].startswith("版图需求-003·"))
        wait_until(lambda: self.b.collab.snapshot(self.y)["lastSeq"] == 4)
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))

    def test_sent_open_and_pending_comment_survive_an_earlier_card_only_poll(self):
        self.join()
        call(self.b, "collabPause", projectId=self.y)
        call(self.a, "capture", projectId=self.x, body="独立共享卡", state="active", shared=True)
        client = self.client()
        earlier = client.send("/peer/poll?after=2&wait=0", dict(after=2, wait=0))
        key = self.ask()["id"]
        call(self.b, "demand", projectId=self.y, id=key, op="comment", note="唯一一次留言")
        # Deliver the opening PUSH first, then process the POLL that was already in flight.
        with self.b.store._open(write=True) as db:
            row = db.execute(
                "SELECT body FROM collab_outbox WHERE project=? ORDER BY rowid LIMIT 1", (self.y,)
            ).fetchone()
            opened = json.loads(row["body"])
            self.assertEqual(client.send(peer.PUSH, opened), {"seq": 4})
            db.execute(
                "UPDATE collab_outbox SET state='sent' WHERE project=? AND event_id=?",
                (self.y, opened["eventId"]),
            )
        replica = self.b.collab
        rt = replica.rooms[self.y]
        with replica.lock:
            # Transient storage failures roll back the cursor and projection together.
            with patch.object(core_demand, "apply", side_effect=design_gate.StorageError("暂时不可用")):
                with self.assertRaises(design_gate.StorageError):
                    replica._ingest(rt, earlier)
            self.assertEqual(replica.snapshot(self.y)["lastSeq"], 2)
            self.assertFalse(self.b.view(self.y)["cards"])
            replica._ingest(rt, earlier)
        state = replica.snapshot(self.y)
        self.assertEqual((state["lastSeq"], state["pending"], state["blocked"]), (3, 1, 0))
        (ticket,) = state["demands"]
        self.assertEqual(ticket["id"], key)
        self.assertEqual([c["note"] for c in ticket["comments"]], ["唯一一次留言"])
        call(self.b, "collabSync", projectId=self.y)
        self.align()
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        self.assertEqual(replica.snapshot(self.y)["demands"], [ticket])
        with self.b.store._open() as db:
            self.assertFalse(db.execute("SELECT 1 FROM collab_outbox WHERE project=?", (self.y,)).fetchone())

    def test_seat_change_blocks_stale_sent_demand_but_keeps_prior_authorized_actions(self):
        self.join(domains=["layout", "verification"])
        key = self.ask(self.a)["id"]
        self.align()
        call(self.b, "demand", projectId=self.y, id=key, op="accept")
        self.align()
        call(self.b, "collabPause", projectId=self.y)
        call(self.b, "demand", projectId=self.y, id=key, op="clarify", note="核对边界")
        with self.b.store._open(write=True) as db:
            db.execute("UPDATE collab_outbox SET state='sent' WHERE project=?", (self.y,))
        call(self.a, "collabSeat", projectId=self.x, op="release", memberId=self.qian, domain="layout")
        call(self.b, "collabSync", projectId=self.y)
        wait_until(lambda: self.b.collab.snapshot(self.y)["lastSeq"] == 5)
        state = self.b.collab.snapshot(self.y)
        self.assertEqual((state["pending"], state["blocked"]), (0, 1))
        self.assertEqual(self.b.collab.identity(self.y)["domains"], ["verification"])
        (ticket,) = state["demands"]
        self.assertEqual(ticket["state"], "accepted")
        self.assertEqual([c["op"] for c in ticket["comments"]], ["accept"])
        self.assertEqual(ticket, dict(self.a.collab.snapshot(self.x)["demands"][0], projectId=self.y))

    def test_offline_concurrent_milestones_demands_restart_and_outbox_replay(self):
        self.join()
        call(self.b, "collabPause", projectId=self.y)
        call(self.a, "collabPause", projectId=self.x)
        with ThreadPoolExecutor(2) as pool:
            asks = [pool.submit(self.ask, worker) for worker in (self.a, self.b)]
            x, y = [op.result() for op in asks]
            cases = [
                pool.submit(approve, self.a, self.x, "原理图"),
                pool.submit(approve, self.b, self.y, "版图"),
            ]
            circuit, layout = [op.result() for op in cases]
        self.assertNotEqual(x["id"], y["id"])
        self.assertTrue(x["code"].startswith("电路需求-001") and y["code"].startswith("版图需求-001"))
        self.assertEqual(self.b.collab.snapshot(self.y)["pending"], 2)
        self.assertEqual(len(self.a.collab.snapshot(self.x)["demands"]), 1)
        self.assertEqual(len(self.b.collab.snapshot(self.y)["demands"]), 1)
        self.b.close()
        self.a.close()
        self.a, self.b = self.start("A"), self.start("B")
        self.align()
        for svc, pid in ((self.a, self.x), (self.b, self.y)):
            r = svc.collab.snapshot(pid)
            self.assertEqual(r["pending"], 0)
            self.assertEqual({item["id"] for item in r["demands"]}, {x["id"], y["id"]})
            self.assertEqual(
                {item["sha"] for item in svc.reviews.gate.view(pid)}, {layout["sha"], circuit["sha"]}
            )
            self.assertEqual(len(self.logs(svc, pid)), 6)
            dump_archive(svc, pid)
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        call(self.a, "collabPause", projectId=self.x)
        wait_until(lambda: not self.b.collab.snapshot(self.y)["online"])
        card = call(self.b, "capture", projectId=self.y, body="离线知识卡", state="active", shared=True)
        call(self.a, "collabSync", projectId=self.x)
        self.align()
        self.assertEqual(self.a.history(self.x, card["id"])["history"][0]["body"], "离线知识卡")

    def test_live_bidirectional_latency_with_sleeping_poll_and_browser_cursor(self):
        self.join()
        measurements = []
        for origin, dest, pid in ((self.a, self.b, self.y), (self.b, self.a, self.x)) * 2:
            cursor = dest.state(pid)["cursor"]
            tick = dest.collab.snapshot(pid)["tick"]
            with ThreadPoolExecutor(1) as pool:
                wakeup = pool.submit(dest.collab.wait, pid, tick)
                start = time.perf_counter()
                ticket = self.ask(origin)
                self.assertTrue(wakeup.result(1)["changed"])
                wait_until(
                    lambda d=dest, key=pid, req=ticket["id"]: any(
                        t["id"] == req for t in d.collab.snapshot(key)["demands"]
                    ),
                    1,
                )
                measurements.append(time.perf_counter() - start)
            self.assertIsNotNone(dest.state(pid, cursor))
            self.align()
        self.assertLess(max(measurements), 0.300, measurements)
        print("协同回环双向写入至对端可读，毫秒", [round(m * 1000, 1) for m in measurements])

    def assert_circuit_sketch(self, key, expected):
        self.align()
        self.assertEqual(self.logs(self.a, self.x)[-1]["payload"]["proposalSketch"], expected)
        detail = self.a.collab.demand_sketch(self.x, key)
        self.assertEqual((detail["ownerName"], detail["fromDomain"]), ("钱工", "layout"))
        self.assertEqual({k: detail[k] for k in expected}, expected)
        ticket = next(d for d in self.a.collab.snapshot(self.x)["demands"] if d["id"] == key)
        summary = ticket["proposalSketch"]
        self.assertNotIn("geometry", summary)
        self.assertTrue(summary["hasGeometry"])
        self.assertEqual(summary["checks"], expected["checks"])
        self.assertEqual(summary["baseHash"], expected["baseHash"])
        return ticket

    def test_cosync_preserves_post_layout_checks_baseline_and_wave(self):
        self.join()
        base = approve(self.a, self.x, "VREF")
        self.align()
        proposal = dict(tuning(1.2, 1.24), baseHash=base["sha"])
        local = call(self.b, "stageSandbox", projectId=self.y, proposal=dict(proposal, note="仅限本机"))
        fields = dict(
            toDomain="circuit", title="核对过冲", body="请审阅",
            targetMaterial={k: base[k] for k in core_demand.PIN},
        )
        for selection in (sandbox_pin(local), dict(sandboxId=local["id"])):
            with self.subTest(selection=selection):
                opened = call(self.b, "collabCoSync", projectId=self.y, demand=fields, **selection)
                self.assert_circuit_sketch(opened["id"], dict(proposal, id=local["id"]))

        envelope = self.b.reviews.gate.sketch_envelope(self.y, local["id"])
        with patch.object(self.b.reviews.gate, "sketch_envelope", return_value=dict(envelope, title="旧稿")):
            with self.assertRaises(core_store.Conflict):
                call(self.b, "collabCoSync", projectId=self.y, demand=fields, sandboxId=local["id"])

        plain = dict(domain="circuit", subject="VREF", title="初稿", summary="待复核")
        draft = call(self.b, "stageSandbox", projectId=self.y, proposal=plain)
        call(self.b, "collabCoSync", projectId=self.y, demand=fields, **sandbox_pin(draft))
        self.align()
        sketch = self.logs(self.a, self.x)[-1]["payload"]["proposalSketch"]
        self.assertEqual(sketch, dict(plain, id=draft["id"], parameters=[], changes=[], geometry=None))

    def test_layout_replies_with_versioned_circuit_tuning_and_post_layout_wave(self):
        self.join()
        base = approve(self.a, self.x, "VREF")
        key = self.ask(self.a)["id"]
        self.align()

        def reply(op, **fields):
            return call(self.b, "demand", projectId=self.y, id=key, op=op, note="核对后仿", **fields)

        first = tuning(1.2, 1.24)
        old = call(self.b, "stageSandbox", projectId=self.y, proposal=dict(first, basisSha=base["sha"]))
        with self.assertRaises(ValueError):
            reply("accept", **sandbox_pin(old))
        other = call(self.b, "stageSandbox", projectId=self.y, proposal=dict(first, domain="verification"))
        with self.assertRaises(ValueError):
            reply("comment", **sandbox_pin(other))
        private = dict(first, checks=[dict(first["checks"][0], detail=r"C:\private\wave")])
        unsafe = self.b.reviews.gate.stage_sandbox(self.y, private, uid())
        with self.assertRaisesRegex(ValueError, "脱敏"):
            reply("comment", **sandbox_pin(unsafe))
        invalid = self.b.reviews.gate.stage_sandbox(self.y, dict(first, geometry={}), uid())
        with self.assertRaisesRegex(ValueError, "geometry"):
            reply("comment", **sandbox_pin(invalid))
        reply("accept")
        reply("comment", **sandbox_pin(old))
        ticket = self.assert_circuit_sketch(key, dict(first, id=old["id"], baseHash=base["sha"]))
        self.assertEqual(ticket["state"], "accepted")

        second = dict(tuning(1.3, 1.22), baseHash=base["sha"])
        edited = dict(second, **pin(old), sha=old["sha"])
        current = call(self.b, "stageSandbox", projectId=self.y, proposal=edited)
        layout = approve(self.b, self.y, "VREF 版图", domain="layout", shared=False)
        pins = sandbox_pin(current)
        for missing in ({"sandboxRev"}, {"sandboxSha"}, {"sandboxRev", "sandboxSha"}):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                reply("comment", **{k: v for k, v in pins.items() if k not in missing})
        for stale in (dict(sandboxRev=old["rev"]), dict(sandboxSha=old["sha"])):
            with self.subTest(stale=stale), self.assertRaises(core_store.Conflict):
                reply("deliver", materialId=layout["id"], **dict(pins, **stale))
        self.assertFalse(self.b.reviews.detail(self.y, layout["id"])["shared"])
        reply("deliver", materialId=layout["id"], **pins)
        ticket = self.assert_circuit_sketch(key, dict(second, id=current["id"]))
        self.assertEqual(ticket["state"], "delivered")
        self.assertEqual(ticket["resolvedMaterial"]["id"], layout["id"])
        self.assertCountEqual(
            [(c["op"], c.get("sketchDomain"), c.get("sketchTitle")) for c in ticket["comments"]],
            [
                ("accept", None, None),
                ("comment", "circuit", first["title"]),
                ("deliver", "circuit", second["title"]),
            ],
        )

    def test_request_workflow_permissions_delivery_reopen_and_verification(self):
        self.join()
        v1 = approve(self.a, self.x, "BG")
        self.align()
        target = {k: v1[k] for k in core_demand.PIN}
        for wrong in (
            dict(title="长" * 161),
            dict(body="长" * 6001),
            dict(acceptance="长" * 2001),
            dict(anchors=[dict(label="引脚", mode="layout")] * 17),
            dict(priority="x"),
            dict(fromDomain="architecture"),
            dict(toDomain="layout"),
            dict(targetMaterial=dict(target, sha="0" * 64)),
            dict(state="accepted"),
        ):
            with self.assertRaises(ValueError):
                self.ask(**dict(dict(targetMaterial=target), **wrong))
        ticket = self.ask(targetMaterial=target)
        self.align()

        def act(svc, op, note="", **more):
            return call(
                svc,
                "demand",
                projectId=self.x if svc is self.a else self.y,
                id=ticket["id"],
                op=op,
                note=note,
                **more,
            )

        with self.assertRaises(ValueError):
            act(self.b, "accept")
        with self.assertRaises(ValueError):
            act(self.a, "decline")
        client = self.client()
        forged = self.event("demand.changed", dict(id=ticket["id"], op="accept", note="冒领"))
        self.assertTrue(client.send(peer.PUSH, forged)["rejected"])
        act(self.a, "clarify", "请给出目标尺寸")
        self.align()
        act(self.b, "supplement", "改为 2u")
        self.align()
        act(self.a, "accept")
        self.align()
        act(self.b, "comment", "检查对称性")
        self.align()
        unrelated = approve(self.a, self.x, "其它设计", shared=False)
        for wrong in (unrelated, v1):
            with self.assertRaisesRegex(ValueError, "更新主版本"):
                act(self.a, "deliver", "不合规", materialId=wrong["id"])
        self.assertFalse(self.a.reviews.detail(self.x, unrelated["id"])["shared"])
        second = approve(self.a, self.x, "BG", shared=False, baseHash=v1["sha"])
        act(self.a, "deliver", "已修改", materialId=second["id"])
        self.align()
        with self.assertRaises(ValueError):
            act(self.a, "verify")
        previous = dict(pin(second), sha=second["sha"])
        act(self.b, "reopen", "不足，继续改", verifiedMaterial=previous)
        self.align()
        with self.assertRaises(ValueError):
            act(self.a, "deliver", "同一版本", materialId=second["id"])
        third = approve(self.a, self.x, "BG", baseHash=second["sha"])
        act(self.a, "deliver", "新版本", materialId=third["id"])
        self.align()
        reviewed = dict(pin(third), sha=third["sha"])
        for op in ("verify", "reopen"):
            with self.subTest(op=op):
                with self.assertRaises(ValueError):
                    act(self.b, op, "漏传版本")
                with self.assertRaisesRegex(core_store.Conflict, "交付图纸已更新"):
                    act(self.b, op, "上次打开的交付", verifiedMaterial=previous)
                for extra in ({}, dict(verifiedMaterial=previous)):
                    payload = dict(id=ticket["id"], op=op, note="过期提交", **extra)
                    self.assertTrue(client.send(peer.PUSH, self.event("demand.changed", payload))["rejected"])
        for stale in (dict(id=second["id"]), dict(rev=third["rev"] + 1), dict(sha=second["sha"])):
            with self.subTest(stale=stale), self.assertRaisesRegex(core_store.Conflict, "交付图纸已更新"):
                act(self.b, "verify", verifiedMaterial=dict(reviewed, **stale))
        with self.assertRaises(ValueError):
            act(self.b, "verify", verifiedMaterial=dict(reviewed, rev=True))
        with self.assertRaises(ValueError):
            act(self.b, "comment", "误传版本", verifiedMaterial=reviewed)
        act(self.b, "verify", verifiedMaterial=reviewed)
        self.align()
        self.assertEqual(self.logs(self.a, self.x)[-1]["payload"]["verifiedMaterial"], reviewed)
        with self.assertRaises(ValueError):
            act(self.b, "reopen", "重复提交")
        for svc, pid in ((self.a, self.x), (self.b, self.y)):
            d = svc.collab.snapshot(pid)["demands"][0]
            self.assertEqual(d["state"], "verified")
            self.assertEqual(d["resolvedMaterial"]["major"], 3)
            self.assertEqual(
                [row["op"] for row in d["comments"]],
                ["clarify", "supplement", "accept", "comment", "deliver", "reopen", "deliver", "verify"],
            )
        ticket = self.ask()
        self.align()
        act(self.a, "decline", "与工艺边界冲突")
        self.align()
        self.assertEqual(self.b.collab.snapshot(self.y)["demands"][0]["state"], "declined")

    def test_solo_defaults_and_project_isolation(self):
        self.join()
        other = call(self.b, "project", name="单机项目", goal="隔离")["id"]
        for domain in core_collab.DOMAINS:
            m = approve(self.b, other, domain, domain=domain, shared=False)
            self.assertEqual(m["domain"], domain)
        self.assertFalse(self.b.state(other)["collab"]["enabled"])
        with self.assertRaises(ValueError):
            call(self.b, "capture", projectId=other, shared=True, state="active", body="不可外发")
        self.assertEqual(len(self.logs(self.a, self.x)), 2)
        self.assertEqual(len(self.logs(self.b, self.y)), 2)

    def test_long_request_ai_binding_requires_responsible_current_assignee(self):
        self.join()
        body, acceptance = "器件长度调整" * 1000, "核对" * 1000
        d = self.ask(body=body, acceptance=acceptance)
        self.align()
        spec = dict(
            projectId=self.x,
            task=body + "\n回验条件\n" + acceptance,
            accept=acceptance,
            budget=12000,
            flow="design",
            workers=["design"],
            demandId=d["id"],
        )
        with self.assertRaisesRegex(ValueError, "接单人"):
            self.a.preview(spec)
        call(self.a, "demand", projectId=self.x, id=d["id"], op="accept")
        self.align()
        with self.assertRaisesRegex(ValueError, "接单人"):
            self.b.preview(dict(spec, projectId=self.y))
        preview = self.a.preview(spec)
        self.assertFalse(preview["blockers"])
        self.assertIn(acceptance, preview["steps"][0]["text"])
        result = call(self.a, "dispatch", spec=spec, digest=preview["digest"], confirmed=True)
        self.assertEqual(self.a.desk.rows[result["ids"][0]]["coreDemand"], d["id"])
        call(self.a, "demand", projectId=self.x, id=d["id"], op="clarify", note="请核对")
        with self.assertRaisesRegex(ValueError, "接单人"):
            call(self.a, "dispatch", spec=spec, digest=preview["digest"], confirmed=True)

    def test_author_job_pins_are_sealed_but_not_replicated(self):
        self.join()
        gate = self.a.reviews.gate
        proposal = dict(
            subject="BG",
            title="BG",
            summary="手动核准",
            geometry=drawing(),
            sourceJob="W-7744",
            sourceRev=3,
            sourceHash="a" * 64,
        )
        candidate = gate.stage(self.x, proposal, uid())
        gate.decide(self.x, candidate["id"], 1, candidate["sha"], "approve", "仅在本机", uid())
        with self.assertRaisesRegex(ValueError, "本机工作依据已失效"):
            call(self.a, "shareMaterial", projectId=self.x, **pin(candidate), sha=candidate["sha"])
        self.assertFalse(gate.detail(self.x, candidate["id"])["shared"])

        source = self.job_source(self.a, self.x)
        valid_candidate = stage(self.a, self.x, "BG_VALID", **source)
        decide(self.a, self.x, valid_candidate, shared=False, note="仅在本机")
        approved = gate.detail(self.x, valid_candidate["id"])
        self.assertEqual({key: approved[key] for key in source}, source)
        self.assertFalse(approved["shared"])
        call(self.a, "shareMaterial", projectId=self.x, **pin(valid_candidate), sha=valid_candidate["sha"])
        self.align()
        self.assertEqual(self.logs(self.a, self.x), self.logs(self.b, self.y))
        self.assertTrue(gate.detail(self.x, valid_candidate["id"])["shared"])
        record = self.b.reviews.detail(self.y, valid_candidate["id"])
        self.assertEqual(record["sha"], valid_candidate["sha"])
        self.assertEqual(record["sourceJob"], "")
        self.assertIs(record["sourceCurrent"], True)
        raw = str(self.logs(self.b, self.y))
        for local in (
            candidate["id"], "W-7744", "a" * 64, source["sourceJob"], source["sourceHash"],
            "仅在本机", "sourceHistory", "sourceJob",
        ):
            self.assertNotIn(local, raw)

    def test_only_deliberately_shared_majors_cross_and_late_baseline_restores_delta(self):
        self.join()
        old = approve(self.a, self.x, "BG", shared=False)
        newer = approve(self.a, self.x, "BG", baseHash=old["sha"], geometry=drawing("2u"))
        self.align()
        received = self.b.reviews.detail(self.y, newer["id"])
        self.assertEqual(received["major"], 2)
        self.assertIsNone(received["comparison"])
        self.assertEqual(len(self.b.reviews.gate.view(self.y)), 1)
        call(self.a, "shareMaterial", projectId=self.x, **pin(old), sha=old["sha"])
        self.align()
        self.assertEqual([i["major"] for i in self.b.reviews.gate.view(self.y)], [2, 1])
        latest = self.b.reviews.detail(self.y, newer["id"])
        self.assertTrue(latest["isCurrent"])
        self.assertEqual(latest["comparison"]["baseSha"], old["sha"])
        self.assertFalse(self.b.reviews.detail(self.y, old["id"])["isCurrent"])

    def test_binding_renamed_project_keeps_original_job_seal_and_exports(self):
        spec = dict(projectId=self.y, flow="technical", task="本机任务", budget=5800)
        preview = self.b.preview(spec)
        issued = call(self.b, "dispatch", spec=spec, digest=preview["digest"], confirmed=True)
        original = deepcopy(self.b.desk.rows[issued["ids"][0]])
        self.join()
        self.assertEqual(self.b.desk.rows[issued["ids"][0]], original)
        self.assertTrue(self.b.state(self.y)["runs"][0]["stale"])
        archive, content = dump_archive(self.b, self.y)
        self.assertEqual(archive["project"]["name"], "隔离项目")
        self.assertIn(issued["id"].encode(), content)

    def test_local_name_collision_is_quarantined_without_holding_back_unrelated_events(self):
        old = approve(self.b, self.y, "ＢＧ", shared=False)
        code = self.host()
        shared = approve(self.a, self.x, "bg")
        third = self.start("third")
        pid = call(third, "collabJoin", code=code, name="王工", domains=["verification"])["projectId"]
        wait_until(lambda: not third.collab.snapshot(pid)["catchingUp"])
        ticket = call(
            third, "createDemand", projectId=pid,
            demand=dict(title="核对 BG", body="核对版本", toDomain="circuit",
                        targetMaterial={k: shared[k] for k in core_demand.PIN}),
        )
        wait_until(lambda: self.a.collab.snapshot(self.x)["lastSeq"] == 4)
        call(self.a, "demand", projectId=self.x, id=ticket["id"], op="decline", note="暂缓")
        self.join(self.invite())
        room = self.b.collab.snapshot(self.y)
        self.assertEqual(room["conflicts"], [2, 4, 5])
        self.assertFalse(room["demands"])
        self.assertEqual([m["sha"] for m in self.b.reviews.gate.view(self.y)], [old["sha"]])
        other = approve(self.a, self.x, "其它")
        independent = self.ask(self.a)
        self.align()
        room = self.b.collab.snapshot(self.y)
        self.assertEqual(room["conflicts"], [2, 4, 5])
        self.assertEqual([d["id"] for d in room["demands"]], [independent["id"]])
        self.assertEqual(self.b.reviews.detail(self.y, other["id"])["origin"], "peer")
        self.assertEqual(self.b.reviews.detail(self.y, old["id"])["origin"], "local")
        with self.b.reviews.gate._open() as db:
            self.assertEqual(db.execute("pragma journal_mode").fetchone()[0], "wal")

    def test_transient_write_failures_back_off_while_online_without_duplicate(self):
        self.join()
        original = self.a.collab._push
        rt = self.b.collab.rooms[self.y]
        wait = rt.wake["push"].wait
        attempts, pauses = [], []

        def busy(pid, actor, event):
            attempts.append(event["eventId"])
            if len(attempts) <= 2:
                raise core_store.StorageError("短暂故障")
            return original(pid, actor, event)

        def observe(delay):
            if delay != 20:
                pauses.append((delay, rt.online, rt.issue))
            return wait(delay)

        with patch.object(self.a.collab, "_push", busy), patch.object(rt.wake["push"], "wait", observe):
            self.ask()
            self.align()
        self.assertEqual(len(pauses), 2)
        for (delay, online, issue), expected in zip(pauses, (0.25, 0.5)):
            self.assertAlmostEqual(delay, expected, delta=expected * 0.05)
            self.assertEqual((online, issue), (True, ""))
        self.assertEqual(len(attempts), 3)
        self.assertEqual(len(set(attempts)), 1)
        self.assertEqual(len(self.a.collab.snapshot(self.x)["demands"]), 1)

    def test_another_room_cannot_interrupt_offline_push_or_poll_backoff(self):
        self.join()
        call(self.b, "collabPause", projectId=self.y)
        self.ask()
        other = call(self.b, "project", name="活跃房间", goal="并行设计")["id"]
        call(self.b, "collabHost", projectId=other, ip="127.0.0.1", name="钱工", domains=["layout"])
        attempts = {"push": [], "poll": []}
        send = peer.Client.send

        def offline(client, path, body):
            if client.room == self.rt.room:
                attempts["push" if path == peer.PUSH else "poll"].append(time.monotonic())
                raise OSError("本房间离线")
            return send(client, path, body)

        with patch.object(peer.Client, "send", offline):
            call(self.b, "collabSync", projectId=self.y)
            wait_until(lambda: all(attempts.values()))
            deadline = time.monotonic() + 3
            while min(map(len, attempts.values())) < 3 and time.monotonic() < deadline:
                self.b.collab._signal(other)
                call(self.b, "collabSync", projectId=other)
                time.sleep(0.01)
            for lane, times in attempts.items():
                self.assertEqual(len(times), 3, lane)
                self.assertGreaterEqual(times[1] - times[0], 0.22, lane)
                self.assertGreaterEqual(times[2] - times[1], 0.44, lane)
        call(self.b, "collabSync", projectId=self.y)
        self.align()

    def test_failed_room_start_interrupts_runtime_and_releases_listener(self):
        collab = self.a.collab
        for owner, method in ((collab.gate, "bind_existing"), (collab, "_recover_publications"),
                              (core_collab._Runtime, "start")):
            with self.subTest(method=method):
                pid = call(self.a, "project", name=method, goal="隔离测试")["id"]
                with patch.object(collab, "_bind", wraps=collab._bind) as bind, patch.object(
                    owner, method, side_effect=RuntimeError("模拟启动失败")
                ), self.assertRaisesRegex(RuntimeError, "模拟启动失败"):
                    call(self.a, "collabHost", projectId=pid, ip="127.0.0.1", name="李工", domains=["circuit"])
                runtime = bind.call_args.args[0]
                self.assertNotIn(pid, collab.rooms)
                self.assertTrue(runtime.stop.is_set())
                self.assertEqual(runtime.server.fileno(), -1)
                with self.assertRaisesRegex(core_store.Conflict, "项目暂时只读"):
                    call(self.a, "capture", projectId=pid, body="不能绕过原协同席位")
                collab.resume_project(pid, False)
                wait_until(lambda: collab.snapshot(pid)["online"])
                self.assertTrue(call(self.a, "capture", projectId=pid, body="席位已恢复")["ok"])

    def test_failed_detach_keeps_seat_checks_until_retry(self):
        self.host()
        with patch.object(self.rt, "finish", side_effect=OSError("模拟监听关闭失败")):
            with self.assertRaisesRegex(OSError, "模拟监听关闭失败"):
                self.a.collab.detach_deleted_project(self.x)
        self.assertIs(self.a.collab.rooms[self.x], self.rt)
        self.assertEqual(self.a.collab.identity(self.x)["memberId"], self.li)
        self.assertTrue(self.a.collab.detach_deleted_project(self.x))

    def test_concurrent_pause_and_sync_wait_for_one_server_close_outside_desk_lock(self):
        self.host()
        closing, release, closed = threading.Event(), threading.Event(), threading.Event()
        syncing = threading.Event()
        close_server = self.rt.server.server_close
        finish = self.rt.finish
        start = self.a.collab._start
        starts = []

        def slow_close():
            closing.set()
            if not release.wait(5):
                raise AssertionError("未能解除旧监听关闭拦截")
            close_server()
            closed.set()

        def finish_runtime():
            if closing.is_set():
                syncing.set()
            finish()

        def start_runtime(room):
            starts.append(closed.is_set())
            syncing.set()
            start(room)

        with patch.object(self.rt.server, "server_close", side_effect=slow_close) as close, patch.object(
            self.rt, "finish", finish_runtime
        ), patch.object(self.a.collab, "_start", start_runtime), ThreadPoolExecutor(3) as pool:
            pause = pool.submit(call, self.a, "collabPause", projectId=self.x)
            try:
                self.assertTrue(closing.wait(2))
                syncs = [pool.submit(call, self.a, "collabSync", projectId=self.x) for _ in range(2)]
                self.assertTrue(syncing.wait(2))
                self.assertTrue(self.a.collab.lock.acquire(timeout=1))
                self.a.collab.lock.release()
            finally:
                release.set()
            for operation in (pause, *syncs):
                self.assertTrue(operation.result(3)["ok"])
            self.rt.finish()
            close.assert_called_once_with()
        self.assertEqual(starts, [True])
        wait_until(lambda: self.a.collab.snapshot(self.x)["online"])
        current = self.a.collab.rooms[self.x]
        self.assertIsNot(current, self.rt)
        self.assertEqual(current.server.server_port, self.port)
        self.assertFalse(current.issue)
        _, _, room, token = peer.parse_invite(self.invite(), allow_loopback=True)
        actor = "M-" + uid()
        scope = room + "/" + actor + peer.PAIR
        packet = peer.seal(peer.handshake(token, room), scope, {"op": "inspect"})
        with self.assertRaises(ValueError):
            self.rt.server.receive(room, actor, peer.PAIR, packet)
        self.assertTrue(current.server.receive(room, actor, peer.PAIR, packet))

    def test_posted_secrets_never_become_card_material_or_demand_content(self):
        self.join()
        for secret in (self.code, self.b.collab.keys.get(self.rt.room, self.qian).hex()):
            with self.assertRaises(ValueError):
                self.ask(body=secret)
            with self.assertRaises(ValueError):
                call(self.a, "capture", projectId=self.x, body=secret)
            with self.assertRaises(ValueError):
                stage(self.a, self.x, "BG", note=secret)
        self.assertFalse(self.a.reviews.gate.view(self.x))
        self.assertFalse(self.a.view(self.x)["cards"])
        self.assertFalse(self.b.collab.snapshot(self.y)["demands"])

    def test_concurrent_pair_attempts_consume_only_one_invitation(self):
        code = self.host()
        third = self.start("C")

        def enter(svc, domain):
            try:
                return call(svc, "collabJoin", code=code, name="候选人", domains=[domain])
            except ValueError:
                return None

        with ThreadPoolExecutor(2) as pool:
            attempts = [pool.submit(enter, self.b, "layout"), pool.submit(enter, third, "architecture")]
            self.assertEqual(sum(bool(v.result()) for v in attempts), 1)
        self.assertEqual(len(self.a.collab.snapshot(self.x)["members"]), 2)
        self.assertEqual(len(self.logs(self.a, self.x)), 2)


if __name__ == "__main__":
    unittest.main()
