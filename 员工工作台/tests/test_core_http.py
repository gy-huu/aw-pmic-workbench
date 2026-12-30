"""Core-only loopback integration with ephemeral credentials, stores and synthetic receipts.

Run with py -B -X utf8 tests/test_core_http.py. No port, profile or design data
is inherited from a desktop installation. The only worker is the stub below.
"""

from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPConnection, RemoteDisconnected
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_review
import core_store
import design_gate
try:
    import eda_bridge
except ModuleNotFoundError:
    eda_bridge = None
import jobs
import runner
import server


TAG = "SYNTHETIC_CORE_PRIVATE"
OTHER = "ONLY_SECOND_PROJECT"
API = "/api/core"


def uid():
    return str(uuid4())


def hex_hash(data):
    return sha256(data).hexdigest()


def proof(item):
    return {k: item[k] for k in ("id", "rev", "sha")}


def proposal(**changes):
    return dict(
        dict(
            title="模拟接口提案",
            subject="隔离单元",
            baseHash="",
            summary=TAG + " 仅用于测试",
            changes=[dict(name="占用宽度", before=1, after=2, unit="µm", why="合成变化")],
            checks=[dict(name="连接范围", status="unverified", detail="未接入工具")],
            geometry=dict(
                schema="aw.design.geometry.v1",
                layout=dict(
                    bbox=[0, 0, 10, 12], shapes=[dict(type="rect", bbox=[1, 1, 3, 4], layer="TEST")]
                ),
            ),
        ),
        **changes,
    )


def refused(*_args, **_kwargs):
    raise AssertionError("no access to installed models, trial stores or EDA")


class ServerLifetime(unittest.TestCase):
    def test_recovery_precedes_dispatch_in_both_workspaces_even_with_only_a_store(self):
        for mode in ("core", "group", "store", "empty"):
            with (
                self.subTest(mode=mode),
                tempfile.TemporaryDirectory() as tmp,
                patch.object(server, "HOME", Path(tmp)),
                patch.object(server, "CORE_ONLY", False),
                patch.object(sys, "argv", ["server"] + (["--core"] if mode == "core" else [])),
                patch.object(server, "Local") as local,
                patch.object(jobs, "Desk") as desk,
                patch.object(threading, "Thread") as thread,
                patch("builtins.print"),
            ):
                if mode == "store":
                    (Path(tmp) / "core").mkdir()
                    (Path(tmp) / "core" / "core.sqlite3").touch()
                desk.return_value._core_groups = {"run": ["W-001"]} if mode == "group" else {}
                desk.return_value.active = {}
                events = []
                local.return_value.core.return_value.recover.side_effect = lambda: events.append("recover")
                thread.return_value.start.side_effect = lambda: events.append("dispatch")
                server.run()
                self.assertEqual(events, ["dispatch"] if mode == "empty" else ["recover", "dispatch"])

    def test_close_releases_socket_and_singleton_even_on_cleanup_failure(self):
        srv = server.Local(0)
        srv._core = Mock()
        srv._core.close.side_effect = RuntimeError("cleanup")
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            srv.server_close()
        self.assertEqual(srv.socket.fileno(), -1)
        with server.Local(0) as replacement:
            self.assertTrue(replacement._owned)


@unittest.skipUnless(os.name == "nt", "core-only desktop uses Windows scratch storage")
class CoreHTTP(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-core-http-"))).resolve()
        self.trial_dir = self.root / "isolated-trial"
        stack.enter_context(patch.object(core_review, "_trial_path", return_value=self.trial_dir))
        stack.enter_context(patch.object(server, "HOME", self.root / "unused-workers"))
        guarded = [(runner, "run"), (runner, "available")]
        if eda_bridge is not None:
            guarded.extend((
                (eda_bridge, "execute"),
                (eda_bridge, "make_book"),
                (eda_bridge, "has_trial"),
                (eda_bridge, "trial_snapshot"),
            ))
        self.guards = [
            stack.enter_context(patch.object(module, name, side_effect=refused))
            for module, name in guarded
        ]
        stack.enter_context(patch.object(runner, "model_label", return_value="offline-fixture"))
        stack.enter_context(
            patch.object(
                runner,
                "model_status",
                lambda enabled, warning="": dict(enabled=enabled, model="offline-fixture", warning=warning),
            )
        )
        self.calls = []
        self.factory = Mock(side_effect=refused)
        self.desk = jobs.Desk(self.root / "owner", execute=self.fake, enabled=True, limit=1)
        stack.callback(self.desk.close)
        self.srv = stack.enter_context(server.Local(0, core_only=True, book_factory=self.factory))
        self.srv.desk = self.desk
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        self.assertNotIn(self.srv.server_port, (server.PORT, server.CORE_PORT, 8743))
        self.thread = threading.Thread(
            target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()
        stack.callback(self.stop)
        self.auth = {}
        self.login()

    def tearDown(self):
        self.assertEqual(self.factory.call_count, 0)
        self.assertTrue(all(m.call_count == 0 for m in self.guards))
        self.assertFalse(self.desk.active)

    def stop(self):
        self.srv.shutdown()
        self.thread.join(4)
        self.assertFalse(self.thread.is_alive())

    def fake(self, prompt, progress, stop, schema):
        fields = json.loads(prompt.split("工作包 JSON\n", 1)[1])
        self.calls.append(fields["phase"])
        if fields["phase"] == "work":
            answer = "合成工作交付。"
        elif fields["phase"] == "check":
            answer = dict(report="合成复核", fixes=[])
        else:
            answer = dict(
                deliverable=TAG + " 本轮只做记录。",
                needs_decision=False,
                decision="",
                next_step="按范围复验。",
            )
        return dict(
            text=answer if type(answer) is str else json.dumps(answer, ensure_ascii=False),
            proof="synthetic",
            engine="isolated",
        )

    def drain(self):
        for _ in range(16):
            self.desk.tick()
            deadline = time.monotonic() + 5
            while self.desk.active and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertFalse(self.desk.active)
            with self.desk.lock:
                if not self.desk.select() and not self.desk._pending:
                    return
        self.fail("synthetic work did not settle")

    def request(self, path, body=None, *, auth=None, expected=200):
        headers = dict(self.auth if auth is None else auth)
        headers["Sec-Fetch-Site"] = "same-origin"
        if body is not None:
            headers.update({"Origin": self.srv.origin, "Content-Type": "application/json"})
        conn = HTTPConnection("127.0.0.1", self.srv.server_port, timeout=8)
        try:
            raw = (
                None
                if body is None
                else json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf8")
            )
            conn.request("GET" if raw is None else "POST", path, raw, headers)
            reply = conn.getresponse()
            data = reply.read()
            valid = (expected,) if type(expected) is int else expected
            self.assertIn(reply.status, valid, msg=f"unexpected HTTP status at {path.split('?')[0]}")
            if reply.status >= 400:
                self.assertFalse(
                    any(v.encode() in data for v in (TAG, OTHER, str(self.root), self.srv.token))
                )
                self.assertNotIn("X-AW-Token", reply.headers)
            decoded = (
                json.loads(data)
                if data and reply.headers.get_content_type() == "application/json"
                else data
            )
            return decoded, reply.headers
        finally:
            conn.close()

    def login(self):
        user, h = self.request("/api/session", dict(ticket=self.srv.access.issue()), auth={})
        self.assertTrue("HttpOnly" in h.get("Set-Cookie", ""))
        self.auth = {"Cookie": h.get("Set-Cookie").split(";", 1)[0], "X-AW-Session": user["proof"]}
        initial, h = self.request(API + "?read=state")
        self.assertTrue(initial["coreOnly"])
        self.assertEqual(initial["schema"], "aw.core.v1")
        self.auth["X-AW-Token"] = h["X-AW-Token"]

    def get(self, mode="state", expected=200, **args):
        return self.request(API + "?" + urlencode(dict(read=mode, **args)), expected=expected)[0]

    def post(self, action, expected=200, **extra):
        body = dict(dict(action=action, requestId=uid()), **extra)
        return self.request(API, body, expected=expected)[0]

    def project(self, name="测试项目", goal="只审阅合成材料"):
        return self.post("project", name=name, goal=goal)["id"]

    def capture(self, pid):
        return self.post(
            "capture",
            projectId=pid,
            kind="rule",
            state="active",
            body="只核对样本，严禁工程签核。",
            title="核验边界",
            scope="本次测试",
            source="人工输入",
        )

    def stage(self, pid, expected=200, **fields):
        return self.post("stage", projectId=pid, proposal=proposal(**fields), expected=expected)

    def decide(self, pid, card, decision="approve", expected=200, **changes):
        payload = dict(
            dict(
                projectId=pid,
                decision=decision,
                confirmed=True,
                ackUnknown=True,
                note="仅接收当前材料" if decision == "approve" else "补充证据与复验方法",
                **proof(card),
            ),
            **changes,
        )
        return self.post("decide", expected=expected, **payload)

    def test_review_list_supplies_gate_subject_identity_without_mutating_frozen_material(self):
        pid = self.project()
        original = self.stage(pid, subject="　Ｓtraße Ⅰ　")
        self.decide(pid, original)
        self.stage(pid, subject="STRASSE I", baseHash=original["sha"])
        self.stage(pid, subject="不同对象")
        items = self.get("reviews", project=pid)["items"]
        self.assertEqual(sum(v["subjectKey"] == "strasse i" for v in items), 2)
        self.assertNotIn("subjectKey", self.get("review", project=pid, id=original["id"]))
        self.stage(pid, subject="straße i", baseHash=original["sha"], expected=409)

    def test_login_private_reads_and_core_only_route_set(self):
        initial = self.get()
        self.assertFalse(initial["hasTrial"])
        self.assertFalse(initial["projects"])
        data, h = self.request(API + "?read=state&after=" + initial["cursor"], expected=204)
        self.assertEqual(data, b"")
        self.assertTrue(bool(h.get("X-AW-Token")))
        pid = self.project(goal=TAG)
        self.assertEqual(self.get(project=pid)["project"]["goal"], TAG)
        for auth in ({}, {"Cookie": self.auth["Cookie"]}, {"X-AW-Session": self.auth["X-AW-Session"]}):
            self.request(API + "?read=state", auth=auth, expected=401)
            self.request(API, dict(action="project", name="never"), auth=auth, expected=401)
        self.request(
            API,
            dict(action="project", name="never"),
            auth={k: v for k, v in self.auth.items() if k != "X-AW-Token"},
            expected=403,
        )
        for route in (
            "/api/action",
            "/api/state",
            "/api/feed",
            "/api/engineering",
            "/api/engineering?trial=1",
            "/api/engineering?summary=1",
            "/api/preview",
            "/engineering",
            "/receive",
            "/packets.js",
        ):
            self.request(route, expected=404)
        self.request("/api/action", dict(action="create", goal="test", workers=["design"]), expected=403)
        for route in ("/api/engineering", "/api/preview", "/api/parse", "/api/recompute"):
            self.request(route, dict(action="probe", requestId=uid()), expected=404)
        self.assertFalse(self.calls)
        self.assertFalse(self.desk.rows)
        self.assertEqual(len(self.get()["projects"]), 1)
        self.request("/api/lock", {})
        self.request(API + "?read=state", expected=401)
        self.login()
        self.assertEqual(self.get()["project"]["goal"], TAG)

    def test_core_only_knowledge_assets_are_allowlisted(self):
        root = self.root / "static"
        root.mkdir()
        assets = (
            ("core_knowledge.js", "application/javascript", b"window.CoreKnowledge = {};"),
            ("core_knowledge.css", "text/css", b".ck-root { display: block; }"),
        )
        for name, _, content in assets:
            (root / name).write_bytes(content)
        (root / "unknown.js").write_text(TAG, encoding="utf8")
        (self.root / "core_knowledge.js").write_text(TAG, encoding="utf8")
        with patch.object(server, "ROOT", root):
            for name, mime, content in assets:
                with self.subTest(asset=name):
                    data, headers = self.request("/" + name, auth={})
                    self.assertEqual(data, content)
                    self.assertEqual(headers["Content-Type"], mime + "; charset=utf-8")
                    self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(headers["Cache-Control"], "no-store")
                    self.assertEqual(headers["Referrer-Policy"], "no-referrer")
                    csp = headers["Content-Security-Policy"].split("; ")
                    self.assertIn("script-src 'self'", csp)
                    self.assertIn("frame-ancestors 'none'", csp)
            for path in ("/unknown.js", "/../core_knowledge.js", "/%2e%2e/core_knowledge.js"):
                with self.subTest(path=path):
                    self.request(path, auth={}, expected=404)

    def test_core_shutdown_requires_login_and_can_close_idle_workspace(self):
        self.request("/api/action", dict(action="shutdown"), auth={}, expected=401)
        self.assertFalse(self.desk.shutdown)
        ack, _ = self.request("/api/action", dict(action="shutdown"))
        self.assertTrue(ack["ok"])
        self.assertTrue(self.desk.shutdown)

    def test_wait_lanes_reserve_normal_api_and_shutdown_wakes_all_waiters(self):
        collab = self.srv.core().collab
        room = Mock(tick="initial")
        ready = threading.Barrier(9, timeout=4)
        wait = collab.wait

        def entered(pid, tick):
            ready.wait()
            return wait(pid, tick)

        path = API + "?read=collabWait&project=fixture&tick=initial"
        with (
            patch.dict(collab.rooms, fixture=room),
            patch.object(collab, "wait", side_effect=entered),
            ThreadPoolExecutor(8) as pool,
        ):
            pending = [pool.submit(self.request, path) for _ in range(8)]
            try:
                ready.wait()
                error, headers = self.request(path, expected=429)
                self.assertIn("error", error)
                self.assertEqual(headers["Retry-After"], "2")
                self.assertTrue(self.get()["coreOnly"])
                self.assertTrue(self.project())
                self.srv.begin_shutdown()
                for task in pending:
                    self.assertTrue(task.result(timeout=2)[0]["changed"])
            finally:
                collab._signal("fixture")
        for _ in range(8):
            self.assertTrue(self.srv.wait_lanes.acquire(blocking=False))
            self.addCleanup(self.srv.wait_lanes.release)

    def test_storage_failure_is_retryable_and_conflict_is_distinct(self):
        for module in (core_store, design_gate):
            with self.subTest(module=module.__name__):
                with patch.object(self.srv.core(), "state", side_effect=module.StorageError(TAG)):
                    self.assertIn("重试", self.get(expected=503)["error"])
                with patch.object(self.srv.core(), "operate", side_effect=module.Conflict("changed")):
                    self.assertEqual(self.post("capture", expected=409)["error"], "changed")

    def test_credential_check_failure_returns_only_fixed_error_without_recursing(self):
        for owner in (self.srv.core().router, self.srv.core().collab):
            with (
                patch.object(self.srv.core(), "state", return_value={"data": TAG}),
                patch.object(owner, "contains_key", side_effect=OSError(TAG)) as check,
            ):
                data, headers = self.request(API, expected=503)
                self.assertEqual(set(data), {"error"})
                self.assertNotIn("Set-Cookie", headers)
                check.assert_called_once()

    @patch.dict(os.environ, GEMINI_API_KEY="", GOOGLE_API_KEY="")
    def test_corrupt_vault_exposes_only_settings_then_clear_restores_projects(self):
        pid = self.project(name=TAG, goal=OTHER)
        card, _ = self.dispatch(pid)
        svc = self.srv.core()
        svc.failures[pid] = {"fixture": TAG}
        svc.router.vault_file.write_bytes(b"invalid DPAPI payload")
        self.auth.pop("X-AW-Token")
        state, headers = self.request(API)
        self.assertEqual(headers["X-AW-Token"], self.srv.token)
        self.auth["X-AW-Token"] = headers["X-AW-Token"]
        self.assertEqual(set(state), {
            "schema", "cursor", "providers", "modelRouting", "modelPresets", "roles", "archiveStats",
            "coreOnly", "model", "projects", "project", "projectHistory", "cards", "runs", "collab",
            "enabled", "hasTrial", "failures", "warning",
        })
        self.assertTrue(state["coreOnly"] and state["providers"]["gemini"]["vaultPresent"])
        self.assertIn("清除或重新保存", state["warning"])
        self.assertIsNone(state["project"])
        self.assertEqual(state["collab"], {"enabled": False})
        for key in ("projects", "projectHistory", "cards", "runs", "enabled", "hasTrial", "failures"):
            self.assertFalse(state[key])
        for marker in (TAG, OTHER, pid, card["id"], "核验边界", "核对材料接口"):
            self.assertNotIn(marker, json.dumps(state, ensure_ascii=False))
        self.assertEqual(self.get(project=pid, after=state["cursor"]), state)
        self.get("reviews", project=pid, expected=400)
        self.get("history", project=pid, id=card["id"], expected=400)
        ack, _ = self.request(API, dict(action="saveProviderKey", provider="gemini", clear=True))
        self.assertEqual(ack, dict(ok=True, gemini=dict(configured=False, source="none")))
        self.assertFalse(svc.router.vault_file.exists())
        restored = self.get(project=pid, after=state["cursor"])
        self.assertEqual(restored["project"]["goal"], OTHER)
        self.assertIn(card["id"], {c["id"] for c in restored["cards"]})
        self.assertEqual(restored["runs"][0]["task"], "核对材料接口")

    @patch.dict(os.environ, GEMINI_API_KEY="", GOOGLE_API_KEY="")
    def test_corrupt_vault_only_permits_safe_settings_receipts_and_checks_known_keys(self):
        svc = self.srv.core()
        routing = svc.router.public_config()
        receipt = dict(ok=True, modelRouting=routing)
        operate = svc.operate

        # The vault can become unreadable between committing settings and sending their receipt.
        def corrupt_after_commit(body):
            result = operate(body)
            svc.router.vault_file.write_bytes(b"invalid DPAPI payload")
            return result

        with patch.object(svc, "operate", side_effect=corrupt_after_commit):
            self.assertEqual(self.request(API, dict(action="saveModelRouting", routing=routing))[0], receipt)
            ack, _ = self.request(API, dict(action="saveProviderKey", provider="gemini", clear=True))
            self.assertEqual(ack, dict(ok=True, gemini=dict(configured=False, source="none")))
        with patch.object(svc, "operate", return_value=receipt):
            self.post("capture", expected=400)
        with patch.object(svc, "operate", return_value=dict(receipt, cards=[TAG])):
            self.request(API, dict(action="saveModelRouting", routing=routing), expected=400)
        with patch.dict(os.environ, GEMINI_API_KEY=TAG), patch.object(svc, "state", return_value={"data": TAG}):
            self.request(API, expected=400)

    def test_shared_core_tasks_have_no_legacy_recovery_or_download_exception(self):
        self.srv.core_only = False
        _, proof = self.dispatch(self.project())
        row = self.desk.rows[proof["sourceJob"]]
        self.assertTrue(row["coreRun"])
        query = "?" + urlencode(dict(id=row["id"], rev=row["rev"]))
        group = ",".join(sorted(t["id"] + ":" + str(t["rev"]) for t in self.desk.members(row)))
        archive = "/api/archive" + query + "&" + urlencode(dict(group=group))
        cursor = self.desk.feed()[0]
        with_delivery = ("/api/task" + query, "/api/state", "/api/result" + query, "/api/handoff" + query)
        paths = (*with_delivery, "/api/feed", archive)
        svc = self.srv.core()
        with patch.object(self.desk, "result_packet", return_value={"result": TAG}):
            for path in paths:
                self.request(path)
            with patch.dict(os.environ, OPENAI_API_KEY=TAG):
                for path in with_delivery:
                    self.request(path, expected=400)
            svc.router.vault_file.write_bytes(b"invalid DPAPI payload")
            for path in paths:
                with self.subTest(path=path):
                    data, headers = self.request(path, expected=400)
                    self.assertEqual(data, {"error": "资料包含本机凭据，请先核对并脱敏。"})
                    self.assertNotIn("Content-Disposition", headers)
            empty, headers = self.request("/api/feed?after=" + cursor, expected=204)
            self.assertEqual(empty, b"")
            self.assertEqual(headers["X-AW-Token"], self.srv.token)
            self.assertEqual(self.get()["projects"], [])
            self.request("/api/lock", {})
            self.request("/api/session", dict(ticket=self.srv.access.issue()), auth={})

    def test_invite_exception_is_limited_to_core_invite_and_does_not_allow_model_keys(self):
        self.srv.core_only = False
        svc = self.srv.core()
        code = "AW12@10.0.0.1:1234/R-" + "a" * 32 + "/" + "b" * 32
        with patch.object(svc, "operate", return_value=dict(ok=True, code=code)):
            self.assertEqual(self.post("collabInvite")["code"], code)
            self.post("capture", expected=400)
            with patch.dict(os.environ, OPENAI_API_KEY=code):
                self.post("collabInvite", expected=400)
        with patch.object(self.srv, "peer_origin", code):
            self.request("/api/preview", expected=400)
        with patch.object(svc.collab, "contains_key", side_effect=OSError(TAG)) as check:
            self.request("/api/feed", expected=503)
            check.assert_called_once()

    def test_legacy_preview_checks_result_before_sealing(self):
        self.srv.core_only = False
        body = dict(action="return", nonce="fixture", job="W-001", rev=1)
        preview = self.srv.preview
        with (patch.object(preview, "check"), patch.object(preview, "verify"),
              patch.object(preview, "seal", return_value="sealed") as seal,
              patch.object(self.desk, "result_packet", return_value=dict(sha="fixture", result=TAG))):
            with patch.dict(os.environ, OPENAI_API_KEY=TAG):
                self.request("/api/preview", body, expected=409)
                seal.assert_not_called()
            data, _ = self.request("/api/preview", body)
            self.assertEqual(data, {"sealed": "sealed"})
            seal.assert_called_once()

    def test_changed_archive_preview_returns_conflict_and_preserves_project(self):
        pid = self.project()
        preview = self.post("previewProjectArchive", projectId=pid)
        card = self.capture(pid)
        close = dict(projectId=pid, confirmName=preview["projectName"], previewDigest=preview["previewDigest"])
        error = self.post("archiveAndDeleteProject", expected=409, **close)
        self.assertIn("重新打开结项预览", error["error"])
        self.assertEqual(self.get(project=pid)["cards"][0]["id"], card["id"])
        current = self.post("previewProjectArchive", projectId=pid)
        self.assertNotEqual(close["previewDigest"], current["previewDigest"])
        close["previewDigest"] = current["previewDigest"]
        self.assertTrue(self.post("archiveAndDeleteProject", **close)["archiveId"])

    def test_short_session_body_cannot_consume_a_complete_ticket(self):
        ticket = self.srv.access.issue()
        body = json.dumps({"ticket": ticket}).encode()
        with socket.create_connection(self.srv.server_address, timeout=3) as client:
            origin = self.srv.origin
            client.sendall((
                f"POST /api/session HTTP/1.0\r\nHost: {origin[7:]}\r\nOrigin: {origin}\r\n"
                "Sec-Fetch-Site: same-origin\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)+1}\r\n\r\n"
            ).encode() + body)
            client.shutdown(socket.SHUT_WR)
            self.assertIn(b" 401 ", client.recv(1024).split(b"\r\n")[0])
        self.request("/api/session", {"ticket": ticket}, auth={})

    def test_shutdown_still_runs_if_client_disconnects_before_headers(self):
        with patch.object(server.Http, "end_headers", side_effect=BrokenPipeError):
            with self.assertRaises(RemoteDisconnected):
                self.request("/api/action", dict(action="shutdown"))
            self.thread.join(2)
            self.assertFalse(self.thread.is_alive())
            self.assertTrue(self.srv._closing and self.desk.shutdown)

    def test_shutdown_runs_off_request_thread_even_when_reply_itself_fails(self):
        shutdown = self.srv.shutdown
        daemon = []

        def observe():
            daemon.append(threading.current_thread().daemon)
            shutdown()

        with (
            patch.object(server.Http, "reply", side_effect=BrokenPipeError) as reply,
            patch.object(self.srv, "shutdown", side_effect=observe),
        ):
            with self.assertRaises(RemoteDisconnected):
                self.request("/api/action", dict(action="shutdown"))
            self.thread.join(2)
            self.assertFalse(self.thread.is_alive())
            self.assertEqual(daemon, [False])
            reply.assert_called_once()

    def test_empty_trial_never_exposes_another_store_or_falls_back_to_live_eda(self):
        pid = self.project()
        self.assertFalse(self.get(project=pid)["hasTrial"])
        for name in ("review", "page"):
            unavailable = self.get(name, id="TEST", project=pid, expected=(400, 404))
            self.assertEqual(set(unavailable), {"error"})
        self.assertFalse(self.trial_dir.exists())
        self.assertFalse(self.get("reviews", project=pid)["items"])
        self.assertFalse(self.calls)

    def test_isolated_reference_allows_no_project_but_never_accepts_an_unknown_project(self):
        self.trial_dir.mkdir()
        for kind in ("layout", "circuit"):
            view = dict(
                bbox=[0, 0, 10, 12],
                instances=[],
                terminals=[dict(name="TEST_PIN", pins=0)],
                shapes=[dict(type="rect", bbox=[0, 0, 2, 3], layer=1, purpose=2)],
            )
            raw = json.dumps(view).encode()
            (self.trial_dir / (kind + "-view.json")).write_bytes(raw)
            proof_data = dict(copy_hash_match=True, sha256={"view.json": hex_hash(raw)})
            (self.trial_dir / (kind + "-check.json")).write_text(json.dumps(proof_data), encoding="utf8")
        self.assertTrue(self.get()["hasTrial"])
        self.request(API + "?read=review&id=TEST", auth={}, expected=401)
        reference = self.get("review", id="TEST")
        self.assertEqual(reference["state"], "reference")
        self.assertFalse(reference["engineeringApproved"])
        self.assertTrue(any(c["status"] == "unverified" for c in reference["checks"]))
        self.assertIn(b"aw-material", self.get("page", id="TEST"))
        pid = self.project()
        self.assertEqual(self.get("review", id="TEST", project=pid)["sha"], reference["sha"])
        unknown = "P-" + uuid4().hex
        for route in ("review", "page"):
            self.get(route, id="TEST", project=unknown, expected=(400, 409))
        (self.trial_dir / "layout-view.json").write_bytes(b'{"changed":true}')
        for route in ("review", "page"):
            self.get(route, id="TEST", project=pid, expected=(400, 409))
        self.assertFalse(self.calls)

    def test_unknown_project_and_cross_project_operations_fail_without_leaks(self):
        p = self.project()
        foreign = self.project("另一项目", OTHER)
        unknown = "P-" + uuid4().hex
        stored = self.capture(p)
        design = self.stage(p)
        self.assertNotIn(OTHER, json.dumps(self.get(project=p)))
        self.assertNotIn(TAG, json.dumps(self.get("reviews", project=foreign)))
        self.get(project=unknown, expected=409)
        for pid in (unknown, foreign):
            self.get("history", project=pid, id=stored["id"], expected=(400, 409))
            self.get("review", project=pid, id=design["id"], expected=(400, 409))
            self.get("page", project=pid, id=design["id"], expected=(400, 409))
            self.decide(pid, design, expected=(400, 409))
        self.get("reviews", project=unknown, expected=(400, 409))
        self.stage(unknown, expected=(400, 409))
        self.post("wave", projectId=unknown, text="time,v\n0,0\n1,1\n", expected=(400, 409))
        self.get("reviews", project="other", expected=400)
        self.get("review", project=p, id="unknown", expected=400)
        self.stage(p, subject="not/a/logical/subject", expected=400)
        self.stage(
            p, geometry=dict(schema="aw.design.geometry.v1", layout=dict(bbox=[0, 0, -1, 2])), expected=400
        )
        self.assertEqual(self.get("review", project=p, id=design["id"])["state"], "proposed")

    def dispatch(self, pid):
        source = self.capture(pid)
        spec = dict(projectId=pid, task="核对材料接口", flow="technical", include=[source["id"]])
        preview = self.post("preview", spec=spec)
        self.assertFalse(preview["blockers"])
        self.assertEqual(preview["count"], 3)
        self.assertTrue(all(source["id"] in {c["id"] for c in s["selected"]} for s in preview["steps"]))
        submit = dict(
            action="dispatch", spec=spec, digest=preview["digest"], confirmed=True, requestId=uid()
        )
        self.request(API, dict(submit, confirmed=False), expected=400)
        self.assertFalse(self.desk.rows)
        run, _ = self.request(API, submit)
        replay, _ = self.request(API, submit)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["ids"], run["ids"])
        self.drain()
        self.assertEqual(self.calls, ["work", "check", "summary"])
        delivery = self.get("run", project=pid, id=run["id"])
        self.assertEqual(delivery["state"], "done")
        last = delivery["steps"][-1]
        event = next(e for e in last["history"] if e["kind"] == "result")
        self.assertIn(TAG, event["text"])
        return source, dict(
            sourceJob=last["id"], sourceRev=event["version"], sourceHash=hex_hash(event["text"].encode())
        )

    def test_stale_root_http_revalidation_requires_reason_and_a_confirmed_basis(self):
        pid = self.project()
        spec = dict(projectId=pid, task="核对外部资料", flow="technical")
        preview = self.post("preview", spec=spec)
        self.post("dispatch", spec=spec, digest=preview["digest"], confirmed=True)
        self.drain()
        (draft,) = self.get(project=pid)["cards"]
        self.assertEqual((draft["code"], draft["refs"]), ("K001", []))
        self.assertTrue(draft["source"])
        self.post("goal", projectId=pid, rev=1, goal="按新负载核实", reason="负载变化")
        state = self.get(project=pid)
        self.assertTrue(state["cards"][0]["stale"])
        args = dict(projectId=pid, id=draft["id"], rev=1, reason="复核原交付")
        self.post("activate", **args, expected=409)
        self.post("revise", **args, expected=409)
        body = dict(action="revise", requestId=uid(), refs=[], state="active", **args)
        for bad in ("", " 　\n"):
            error, _ = self.request(API, dict(body, source=bad), expected=400)
            self.assertEqual(error["error"], "重验修订须勾选现行依据卡，或写明核实后的外部依据与定位。")
            self.request(API, dict(body, reason=bad), expected=400)
        self.assertEqual(self.get(project=pid)["version"], state["version"])
        # Omitting source keeps the original locator. Supplying a blank source above clears it.
        result, _ = self.request(API, body)
        self.assertEqual(self.request(API, body)[0], result)
        self.assertEqual((result["id"], result["rev"]), (draft["id"], 2))
        after = self.get(project=pid)
        (head,) = after["cards"]
        self.assertEqual((head["stale"], head["source"]), (False, draft["source"]))
        self.assertEqual(after["version"], state["version"] + 1)
        with ZipFile(BytesIO(self.get("export", project=pid, version=after["version"]))) as archive:
            self.assertTrue(json.loads(archive.read("index.json"))["cards"][0]["usable"])

    def test_delivery_return_revise_accept_exact_version_and_archive(self):
        pid = self.project()
        _, source = self.dispatch(pid)
        plain = self.get("page", project=pid, id=source["sourceJob"])
        self.assertIn(b"aw-material", plain)
        self.assertNotIn(b"coreContext", plain)
        self.stage(pid, expected=409, **dict(source, sourceHash="0" * 64))
        draft = self.stage(pid, **source)
        overview = self.get("reviews", project=pid)
        self.assertEqual(len(overview["items"]), 1)
        self.assertNotIn("geometry", overview["items"][0])
        self.assertTrue(self.get("review", project=pid, id=draft["id"])["sourceCurrent"])
        self.decide(pid, draft, confirmed=False, expected=400)
        self.decide(pid, draft, ackUnknown=False, expected=400)
        self.decide(pid, draft, sha="0" * 64, expected=(400, 409))
        back = self.decide(pid, draft, decision="return")
        self.assertEqual(back["state"], "returned")
        self.assertFalse((self.desk.root / "core" / "projects" / pid / draft["id"] / "index.html").exists())
        current = self.stage(pid, id=draft["id"], rev=draft["rev"], summary=TAG + " 已补充资料", **source)
        self.assertEqual((current["id"], current["rev"]), (draft["id"], 2))
        self.assertNotEqual(current["sha"], draft["sha"])
        self.decide(pid, draft, expected=(400, 409))
        token = uid()
        approved = self.decide(pid, current, requestId=token)
        self.assertEqual(approved["state"], "approved")
        self.assertFalse(approved.get("engineeringApproved"))
        self.assertNotIn("warning", approved)
        self.assertNotIn("noteWarning", approved)
        repeat = self.decide(pid, current, requestId=token)
        self.assertEqual(repeat["id"], current["id"])
        final = self.get("review", project=pid, id=current["id"])
        self.assertEqual(final["sha"], current["sha"])
        self.assertTrue(final["materialOnly"])
        self.assertFalse(final["engineeringApproved"])
        self.assertTrue(final["sourceCurrent"])
        self.assertEqual(len(final["feedback"]), 2)
        path = self.desk.root / "core" / "projects" / pid / current["id"]
        self.assertEqual(json.loads((path / "material.json").read_bytes())["sha"], current["sha"])
        self.assertTrue((path / "index.html").is_file())
        html, headers = self.request(
            API + "?" + urlencode(dict(read="page", project=pid, id=current["id"]))
        )
        self.assertEqual(headers.get_content_type(), "text/html")
        self.assertTrue(headers["Content-Disposition"].startswith("attachment"))
        self.assertIn(b"connect-src 'none'", html)
        self.assertIn(current["sha"].encode(), html)
        state = self.get(project=pid)
        reviews = [c for c in state["cards"] if c["kind"] == "decision"]
        self.assertEqual(len(reviews), 2)
        self.assertTrue(all(c["state"] == "draft" for c in reviews))
        zipped = self.get("export", project=pid, version=state["version"])
        with ZipFile(BytesIO(zipped)) as z:
            self.assertIsNone(z.testzip())
            self.assertFalse(json.loads(z.read("index.json"))["engineeringApproval"])
        self.assertEqual(self.calls, ["work", "check", "summary"])

    def test_expired_source_rejects_approval_but_allows_return(self):
        pid = self.project()
        knowledge, source = self.dispatch(pid)
        item = self.stage(pid, **source)
        self.post(
            "revise",
            projectId=pid,
            id=knowledge["id"],
            rev=knowledge["rev"],
            body="核对新条件",
            reason="合成测试",
        )
        detail = self.get("review", project=pid, id=item["id"])
        self.assertFalse(detail["sourceCurrent"])
        self.decide(pid, item, expected=(400, 409))
        self.stage(pid, subject="另一方案", expected=409, **source)
        self.assertEqual(self.decide(pid, item, decision="return")["state"], "returned")

    def test_accepted_milestone_keeps_its_version_after_source_change(self):
        pid = self.project()
        rule, source = self.dispatch(pid)
        pending = self.stage(pid, **source)
        approved = self.decide(pid, pending)
        path = self.desk.root / "core" / "projects" / pid / pending["id"]
        before = {name: hex_hash((path / name).read_bytes()) for name in ("index.html", "material.json")}
        self.post(
            "revise",
            projectId=pid,
            id=rule["id"],
            rev=rule["rev"],
            reason="修订上游",
            body="新边界条件，需另行复核",
        )
        archived = self.get("review", project=pid, id=approved["id"])
        self.assertEqual(archived["state"], "approved")
        self.assertFalse(archived["sourceCurrent"])
        self.assertFalse(archived["engineeringApproved"])
        self.assertEqual(proof(archived), proof(pending))
        self.assertEqual(before, {name: hex_hash((path / name).read_bytes()) for name in before})

    def test_prior_return_replay_never_acquires_next_revisions_artifact(self):
        pid = self.project()
        draft = self.stage(pid)
        rid = uid()
        back = self.decide(pid, draft, decision="return", requestId=rid)
        replacement = self.stage(pid, id=draft["id"], rev=draft["rev"], summary="已按反馈修订")
        approved = self.decide(pid, replacement)
        self.assertIn("artifact", approved)
        replay = self.decide(pid, draft, decision="return", requestId=rid)
        self.assertEqual(replay, back)
        self.assertNotIn("artifact", replay)
        self.assertEqual(len(self.get("review", project=pid, id=draft["id"])["feedback"]), 2)

    def test_wave_replay_matches_the_request_across_retries(self):
        pid = self.project()
        text = "time [us],vout [V]\n0,1\n1,2\n"
        data = dict(action="wave", requestId=uid(), projectId=pid, text=text)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.request(API, data)[0], range(6)))
        self.assertTrue(all(x == results[0] for x in results))
        self.assertEqual(self.request(API, data)[0], results[0])
        self.request(API, dict(data, text=text + "2,3\n"), expected=(400, 409))
        scratch = self.get("reviews", project=pid)["scratch"]
        self.assertEqual((len(scratch["units"]), scratch["sealed"], scratch["releasedCount"]), (1, 1, 1))
        self.assertEqual(scratch["releasedBytes"], len(text.encode("utf8")))

    def test_orphan_cleanup_guards_each_project_all_approved_and_returned_waves_and_retries(self):
        pid = self.project()
        other = self.project("独立验证项目")

        def upload(i, project=pid):
            return self.post("wave", projectId=project, text=f"time [us],vout [V]\n0,1\n1,{i}\n")

        def attach(data, **args):
            return self.stage(
                pid, geometry=dict(schema="aw.design.geometry.v1", wave=data["wave"]), **args
            )

        def path(data):
            return self.desk.root / "core" / "scratch" / data["receipt"]["id"] / "waveform.json"

        base, current, returned, orphan, protected, other_wave = (
            upload(2),
            upload(3),
            upload(4),
            upload(5),
            upload(6),
            upload(5, other),
        )
        first = attach(base)
        self.decide(pid, first)
        self.decide(pid, attach(current, baseHash=first["sha"]))
        self.decide(pid, attach(returned, subject="退回件"), decision="return")
        # Re-encoding the same trace can change the summary SHA. The CSV digest still protects it.
        edited = dict(protected["wave"], note="合成的额外说明")
        attach(dict(wave=edited), subject="在途件")
        before = self.get("reviews", project=pid)["scratch"]
        self.assertEqual(before["orphanCount"], 1)
        size = path(orphan).stat().st_size
        self.assertEqual(before["orphanBytes"], size)
        self.assertNotIn("waveIdentity", json.dumps(before))
        data = dict(
            action="cleanupOrphans",
            projectId=pid,
            requestId=uid(),
            confirmed=True,
            snapshot=before["cleanupSnapshot"],
        )
        for changes in (
            dict(confirmed=False),
            dict(path="elsewhere"),
            dict(referenced=[]),
            dict(snapshot=""),
            dict(projectId=other),
            dict(requestId=""),
        ):
            self.request(API, dict(data, **changes), expected=(400, 409))
        self.assertTrue(path(orphan).is_file())
        before_version = self.get(project=pid)["version"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(lambda _: self.request(API, data)[0], range(3)))
        self.assertEqual(sum(r["releasedBytes"] for r in responses), size)
        self.assertEqual(sum(bool(r.get("replayed")) for r in responses), 2)
        self.assertFalse(path(orphan).exists())
        for item in (base, current, returned, protected, other_wave):
            self.assertEqual(hex_hash(path(item).read_bytes()), item["receipt"]["summarySHA"])
        after = self.get("reviews", project=pid)["scratch"]
        self.assertEqual((after["orphanCount"], after["sealed"], after["cleaned"]), (0, 4, 1))
        self.assertEqual(after["releasedBytes"] - before["releasedBytes"], size)
        self.assertEqual(self.get(project=pid)["version"], before_version)
        self.assertEqual(self.get("reviews", project=other)["scratch"]["orphanCount"], 1)
        self.assertFalse(self.calls)

    def test_orphan_plan_invalidated_by_attachment_and_recomputed_after_replacement(self):
        pid = self.project()
        raw = "time [us],vin [V]\n0,1\n1,2\n"
        first = self.post("wave", projectId=pid, text=raw)
        old = self.get("reviews", project=pid)["scratch"]
        folder = self.desk.root / "core" / "scratch" / first["receipt"]["id"]
        card = self.stage(pid, geometry=dict(schema="aw.design.geometry.v1", wave=first["wave"]))
        self.post(
            "cleanupOrphans",
            projectId=pid,
            confirmed=True,
            snapshot=old["cleanupSnapshot"],
            expected=409,
        )
        self.assertTrue((folder / "waveform.json").is_file())
        self.assertEqual(self.get("reviews", project=pid)["scratch"]["orphanCount"], 0)
        self.stage(pid, id=card["id"], rev=1, geometry=None)
        plan = self.get("reviews", project=pid)["scratch"]
        self.assertEqual(plan["orphanCount"], 1)
        self.post("cleanupOrphans", projectId=pid, confirmed=True, snapshot=plan["cleanupSnapshot"])
        self.assertFalse(folder.exists())

    def test_geometry_rejects_unsupported_wave_or_mismatched_axis(self):
        pid = self.project()
        raw = "time [us],vin [V],vout [V]\n0,0,0\n1,1,0.1\n2,1,0.2\n"
        good = self.post("wave", projectId=pid, text=raw)["wave"]
        for bad in (dict(invalid=True), dict(good, t=[0]), dict(good, series=[])):
            self.stage(pid, geometry=dict(schema="aw.design.geometry.v1", wave=bad), expected=(400, 409))
        self.assertFalse(self.get("reviews", project=pid)["items"])
        accepted = self.stage(pid, geometry=dict(schema="aw.design.geometry.v1", wave=good))
        restored = self.get("review", project=pid, id=accepted["id"])
        self.assertEqual(restored["geometry"]["wave"], good)

    def test_negative_check_cannot_be_overridden_by_acknowledgement(self):
        pid = self.project()
        item = self.stage(pid, checks=[dict(name="合成核验", status="failed", detail="试验不通过")])
        self.decide(pid, item, expected=400)
        self.assertEqual(self.get("review", project=pid, id=item["id"])["state"], "proposed")
        self.assertEqual(self.decide(pid, item, decision="return")["state"], "returned")

    def test_wave_retains_true_extrema_receipt_and_only_releases_its_own_cache(self):
        pid = self.project()
        other = self.project("独立项目", OTHER)
        before = self.get(project=pid)
        lines = ["time [us],Vin [V],Vout [V]"] + [
            f"{i},{20 if i == 117 else 0},{-7 if i == 905 else 1}" for i in range(1201)
        ]
        raw = "\r\n".join(lines) + "\r\n"
        output = self.post("wave", projectId=pid, text=raw)
        wave, receipt = output["wave"], output["receipt"]
        self.assertEqual(wave["count"], 1201)
        self.assertLessEqual(len(wave["t"]), 600)
        self.assertEqual(wave["digest"], hex_hash(raw.encode("utf8")))
        self.assertEqual(wave["unit"], "s")
        vin, vout = wave["series"]
        self.assertEqual((vin["max"], vout["min"]), (20, -7))
        self.assertAlmostEqual(vin["atMax"], 117e-6, places=12)
        self.assertAlmostEqual(vout["atMin"], 905e-6, places=12)
        self.assertEqual(vin["values"][wave["t"].index(vin["atMax"])], 20)
        self.assertEqual(vout["values"][wave["t"].index(vout["atMin"])], -7)
        self.assertEqual(receipt["state"], "sealed")
        self.assertEqual(receipt["releasedBytes"], len(raw.encode("utf8")))
        folder = self.desk.root / "core" / "scratch" / receipt["id"]
        self.assertFalse((folder / "cache-trace.tmp").exists())
        original = (folder / "waveform.json").read_bytes()
        self.assertEqual(receipt["summarySHA"], hex_hash(original))
        self.assertEqual(json.loads(original), wave)
        data = self.get("reviews", project=pid)["scratch"]
        self.assertEqual(data["sealed"], 1)
        self.assertEqual(data["releasedCount"], 1)
        self.assertEqual(data["units"][0]["kept"][0]["sha256"], receipt["summarySHA"])
        self.assertTrue(data["units"][0]["metrics"])
        self.assertEqual(self.get("reviews", project=other)["scratch"]["units"], [])
        self.assertEqual(self.get(project=pid)["version"], before["version"])
        self.assertFalse(self.calls)
        for invalid in ("time,v\n0,1\n0,2\n", "time,v\n0,NaN\n1,1\n", "junk"):
            self.post("wave", projectId=pid, text=invalid, expected=400)
        self.assertEqual(self.get("reviews", project=pid)["scratch"], data)
        self.assertEqual((folder / "waveform.json").read_bytes(), original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
