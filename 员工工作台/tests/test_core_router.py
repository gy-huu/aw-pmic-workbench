"""Synthetic provider tests. All credentials, service roots and transports are disposable."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import urllib.error
from urllib.request import build_opener
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_service
import core_store
import jobs
import model_router as mr
import runner
import team


KEY = "FakeFixtureKey_z83-ReadOnly"
GEMINI = dict(provider="gemini", model="gemini-4-carbon", effort="xhigh", tier="default")


class LegacyCredentials(unittest.TestCase):
    """Exercise the shared queue before CoreService binds a router."""

    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory(prefix="legacy-credentials-"))
        self.enterContext(patch.dict(os.environ, GEMINI_API_KEY="", GOOGLE_API_KEY="", OPENAI_API_KEY=""))
        answer = dict(deliverable="合成结果", needs_decision=False, decision="", next_step="核对")
        self.execute = Mock(return_value=dict(text=json.dumps(answer), engine="offline", proof="fixture"))
        self.desk = jobs.Desk(root, execute=self.execute, enabled=True)
        self.addCleanup(self.desk.close)
        self.core = self.desk.root / "core"

    def perform(self, goal="核对输入", expected="failed"):
        desk = self.desk
        (tid,) = desk.action(dict(action="create", project="隔离", workers=["layout"], title="检查", goal=goal))
        runkey = uuid4().hex[:24]
        desk.change(lambda: desk._start(desk.rows[tid], runkey))
        with patch.object(desk, "_stage", wraps=desk._stage) as stage:
            desk.perform(tid, runkey, threading.Event())
        stage.assert_called_once()
        self.assertNotIn(KEY[:10], str(stage.call_args.args[2]))
        task = desk.detail(tid)
        self.assertEqual(task["state"], expected)
        self.assertNotIn(KEY[:10], str(task["history"][-1]))

    def test_proxy_key_in_prompt_never_reaches_executor(self):
        os.environ["OPENAI_API_KEY"] = KEY
        self.perform("核对 " + KEY)
        self.execute.assert_not_called()
        self.assertFalse(self.core.exists())

    def test_proxy_key_never_staged_in_legacy_response_or_diagnostic(self):
        os.environ["OPENAI_API_KEY"] = KEY
        cases = {
            "proof": dict(self.execute.return_value, proof=KEY),
            "error": RuntimeError("异常 " + KEY),
            "truncated": ValueError("x" * 290 + KEY),
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                self.execute.side_effect = [value]
                self.perform()
        self.assertEqual(self.execute.call_count, len(cases))
        self.assertNotIn(KEY, str(self.desk.rows))
        self.assertFalse(self.core.exists())

    def test_legacy_progress_is_checked_before_truncating_for_feed(self):
        os.environ["OPENAI_API_KEY"] = KEY

        def execute(prompt, progress, stop, schema):
            progress("x" * 120 + KEY)
            return self.execute.return_value

        self.execute.side_effect = execute
        self.perform()
        self.execute.assert_called_once()

    def test_offline_then_unreadable_vault_prevents_execution(self):
        self.perform(expected="done")
        self.assertFalse(self.core.exists())
        self.core.mkdir()
        for name in (mr.VAULT, "collab_keys.dpapi"):
            with self.subTest(name=name):
                vault = self.core / name
                vault.write_bytes(b"invalid")
                try:
                    self.perform()
                    self.execute.assert_called_once()
                finally:
                    vault.unlink()


class Routing(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="core-route-"))).resolve()
        stack.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(root / "unrelated")}))
        for name in ("AW_CODEX_TIER", "AW_CODEX_MODEL", *mr._PROTECTED_KEY_ENV):
            os.environ.pop(name, None)
        self.exe = stack.enter_context(patch.object(runner, "_exe", return_value="fixture"))
        self.launch = stack.enter_context(patch.object(runner, "run", side_effect=AssertionError))
        self.opener = stack.enter_context(patch.object(mr.urllib.request, "build_opener"))
        self.desk = jobs.Desk(root / "team", enabled=True)
        stack.callback(self.desk.close)
        self.service = core_service.CoreService(self.desk, root / "isolated-core")
        self.router = self.service.router
        self.root = self.service.store.root
        self.assertEqual(self.root, root / "isolated-core")
        self.assertFalse(self.root.exists())
        self.pid = self.service.operate(
            dict(action="project", name="路由试验", goal="比较实现", requestId=uuid4().hex)
        )["id"]
        self.spec = dict(flow="design", workers=["design"], projectId=self.pid, task="列出依据")
        self.role = team.ROLES["design"]

    def save(self, settings):
        return self.service.operate(dict(action="saveModelRouting", routing=settings))["modelRouting"]

    def key(self, **fields):
        return self.service.operate(dict(action="saveProviderKey", provider="gemini", **fields))["gemini"]

    def request(self, pack):
        return dict(
            action="dispatch", spec=self.spec, digest=pack["digest"], requestId=uuid4().hex, confirmed=True
        )

    def test_routing_expected_snapshot_guards_both_action_names_and_remains_optional(self):
        original = self.service.state(self.pid)["modelRouting"]
        self.assertEqual(original, self.router.public_config())
        change = dict(action="saveModelRouting", routing={"global": {"effort": "low"}}, expectedRouting=original)
        saved = self.service.operate(change)["modelRouting"]
        self.assertNotEqual(saved, original)
        stale = dict(change, routing={"global": {"effort": "high"}})
        for action in ("saveModelRouting", "setModelRouting"):
            with self.subTest(action=action), self.assertRaisesRegex(
                core_store.Conflict, "模型配置已在其他窗口更新，请刷新后重试。"
            ):
                self.service.operate(dict(stale, action=action))
        for invalid in (False, [], None, "invalid"):
            with self.assertRaises(ValueError):
                self.service.operate(dict(stale, expectedRouting=invalid))
        self.assertEqual(self.router.routing(), saved)
        self.service.operate(dict(stale, action="setModelRouting", expectedRouting=saved))
        self.assertEqual(self.router.routing()["global"]["effort"], "high")
        self.assertEqual(self.save(original), original)

    def test_simultaneous_routing_saves_have_exactly_one_winner(self):
        initial = self.router.public_config()
        ready = threading.Barrier(2, timeout=5)

        def save(effort):
            ready.wait()
            try:
                return self.service.operate(dict(
                    action="saveModelRouting", routing={"global": {"effort": effort}}, expectedRouting=initial
                ))["modelRouting"]
            except core_store.Conflict:
                return None

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(save, ("low", "high")))
        self.assertEqual(outcomes.count(None), 1)
        self.assertIn(self.router.public_config(), outcomes)

    def test_unreadable_vault_is_visible_and_clearable_without_exposing_the_key(self):
        self.assertEqual(self.router.status(), dict(configured=False, source="none", vaultPresent=False))
        os.environ["GEMINI_API_KEY"] = KEY
        self.router.vault_file.write_bytes(b"invalid DPAPI payload")
        with patch.object(mr.desk_access, "_user_data", side_effect=OSError("unreadable")):
            before = self.service.state(self.pid)
            self.assertEqual(before["providers"]["gemini"], dict(configured=False, source="none", vaultPresent=True))
            self.assertNotIn(KEY, str(before))
            with self.assertRaises(ValueError):
                self.router.clear_key("codex")
            self.assertTrue(self.router.vault_file.is_file())
            self.assertEqual(self.key(clear=True), dict(configured=True, source="env"))
            self.assertFalse(self.router.status()["vaultPresent"])
            self.assertFalse(self.router.vault_file.exists())
            self.assertIsNotNone(self.service.state(self.pid, before["cursor"]))

    def test_environment_fallback_per_dimension_and_persistence(self):
        os.environ.update(AW_CODEX_MODEL="custom-x", AW_CODEX_TIER="fast")
        p = self.router.routing()["global"]
        self.assertEqual(p, dict(mr.DEFAULT, model="custom-x"))
        os.environ["AW_CODEX_TIER"] = "default"
        self.assertEqual(self.router.routing()["global"]["tier"], "default")
        saved = self.save(
            {
                "global": dict(mr.DEFAULT, tier="fast"),
                "centers": {
                    self.role["center"]: dict(provider="gemini", model="gemini-helium", effort="xhigh")
                },
                "departments": {self.role["department"]: dict(model="gemini-4-neon", effort="inherit")},
                "workers": {"design": dict(effort="low"), "research": "inherit"},
            }
        )
        self.assertEqual(mr.resolve(saved, self.role), dict(GEMINI, effort="low", model="gemini-4-neon"))
        self.assertEqual(mr.resolve(saved, team.ROLES["research"]), mr.DEFAULT)
        self.assertEqual(saved, mr.Router(self.root, team.ROLES).routing())
        self.assertFalse(Path(os.environ["LOCALAPPDATA"]).exists())
        self.assertEqual(json.loads((self.root / mr.ROUTES).read_bytes()), saved)
        for model in ("gemini-helium", "gemini-3.5-flash-lite", "gemini-4-carbon", "gemma-3-custom"):
            config = self.save({"global": dict(GEMINI, model=model)})
            self.assertEqual(
                mr.resolve(config, self.role)["effort"],
                "high" if model in mr.PRESETS["gemini"][2:] else "xhigh",
            )

    def test_rejects_bad_models_unknown_ids_and_secret_fields_without_echo(self):
        for name in (
            "gemini-1.5-pro",
            "gemini-2.0-flash",
            "gemini-2.5-pro",
            "other",
            "gemini-",
            "gemini-XX!bad",
            "a" * 81,
            "sk-private",
            "AIza" + KEY,
        ):
            with self.subTest(model=name), self.assertRaises(ValueError):
                self.save({"global": dict(GEMINI, model=name)})
        for value in (
            {"global": dict(mr.DEFAULT, apiKey=KEY)},
            {"global": {}, "workers": {KEY: dict(effort="high")}},
            {"global": dict(mr.DEFAULT, effort="maximum")},
            {"global": dict(mr.DEFAULT, tier="vip")},
            {"global": dict(mr.DEFAULT, provider="other")},
            {"global": {}, "departments": {self.role["department"]: False}},
        ):
            with self.assertRaises(ValueError) as message:
                self.save(value)
            self.assertNotIn(KEY, str(message.exception))
        self.assertFalse((self.root / mr.ROUTES).exists())

    def test_each_provider_is_checked_per_worker_before_any_execution(self):
        self.exe.return_value = None
        self.save({"global": {}, "workers": {"design": GEMINI}})
        pack = self.service.preview(self.spec)
        self.assertEqual(len(pack["blockers"]), 4)
        self.assertTrue(any("design" in x and "Gemini" in x for x in pack["blockers"]))
        self.assertTrue(any("research" in x and "Codex" in x for x in pack["blockers"]))
        with self.assertRaises(ValueError):
            self.service.operate(self.request(pack))
        self.assertFalse(self.desk.rows)
        self.assertFalse(self.launch.called or self.opener.called)
        self.save({"global": GEMINI})
        os.environ["GOOGLE_API_KEY"] = KEY
        self.assertFalse(self.service.preview(self.spec)["blockers"])
        self.assertTrue(self.service.state(self.pid)["enabled"])

    def test_key_cannot_be_reused_as_a_custom_model_prompt_or_archived_body(self):
        os.environ["GOOGLE_API_KEY"] = KEY
        for attempt in (
            lambda: self.save({"global": dict(model=KEY)}),
            lambda: self.service.preview(dict(self.spec, task=KEY)),
            lambda: self.service.operate(
                dict(action="capture", projectId=self.pid, requestId=uuid4().hex, body=KEY)
            ),
        ):
            with self.assertRaises(ValueError) as msg:
                attempt()
            self.assertNotIn(KEY[:8], str(msg.exception))
        os.environ["AW_CODEX_MODEL"] = KEY
        state = self.service.state(self.pid)
        self.assertNotIn(KEY, str(state))
        self.assertFalse(state["enabled"])
        self.service.store.change(
            dict(action="capture", projectId=self.pid, requestId=uuid4().hex, body=KEY)
        )
        with self.assertRaises(ValueError):
            self.service.view(self.pid)
        with self.assertRaises(ValueError):
            self.service.export(self.pid, self.service.store.view(self.pid)["version"])

    def test_change_invalidates_preview_but_never_rebinds_work(self):
        state = self.service.state(self.pid)
        before = self.service.preview(self.spec)
        os.environ["GEMINI_API_KEY"] = KEY
        self.save({"global": {}, "workers": {"design": GEMINI}})
        self.assertIsNotNone(self.service.state(self.pid, state["cursor"]))
        with self.assertRaises(core_store.Conflict):
            self.service.operate(self.request(before))
        current = self.service.preview(self.spec)
        self.assertNotEqual(before["digest"], current["previewDigest"])
        self.assertEqual(current["steps"][1]["resolvedModel"], GEMINI)
        command = self.request(current)
        ids = self.service.operate(command)["ids"]
        self.save({"global": mr.DEFAULT})
        self.assertTrue(self.service.operate(command)["replayed"])
        self.assertEqual(self.desk.rows[ids[1]]["resolvedModel"], GEMINI)
        self.assertEqual(self.service.preview(self.spec)["steps"][1]["resolvedModel"], mr.DEFAULT)
        self.desk.rows[ids[1]]["resolvedModel"]["effort"] = "low"
        self.assertTrue(self.desk._core_conflict(self.desk.rows[ids[0]]))

    @unittest.skipUnless(os.name == "nt", "current-user Windows DPAPI")
    def test_dpapi_is_one_way_and_scoped_and_clearing_restores_environment(self):
        os.environ["GOOGLE_API_KEY"] = "FakeGoogleKey_84"
        os.environ["GEMINI_API_KEY"] = "OtherFakeKey_55"
        self.assertEqual(self.router._credential(), ("env", "OtherFakeKey_55"))
        stored = self.key(apiKey=KEY)
        self.assertEqual(stored, dict(source="vault", configured=True))
        self.assertTrue(self.router.status()["vaultPresent"])
        encrypted = (self.root / mr.VAULT).read_bytes()
        self.assertNotIn(KEY.encode(), encrypted)
        self.assertEqual(mr.Router(self.root, team.ROLES)._credential(), ("vault", KEY))
        self.save({"global": GEMINI})
        pack = self.service.preview(self.spec)
        state = self.service.state(self.pid)
        content = json.dumps([stored, pack, state, self.service.view(self.pid)])
        with ZipFile(io.BytesIO(self.service.export(self.pid, state["version"])[0])) as archive:
            content += "".join(archive.read(n).decode() for n in archive.namelist())
        for part in (KEY[:8], KEY[-8:], "OtherFake", "FakeGoogle"):
            self.assertNotIn(part, content)
        self.assertEqual(self.key(clear=True), dict(source="env", configured=True))
        self.assertFalse((self.root / mr.VAULT).exists())
        self.assertFalse(Path(os.environ["LOCALAPPDATA"]).exists())

    def test_rejects_bad_credentials_and_corrupt_config_without_silent_fallback(self):
        for fields in (
            dict(apiKey=KEY, clear=True),
            dict(clear=False),
            dict(apiKey=KEY + "\n"),
            dict(apiKey=[]),
            dict(apiKey=""),
            dict(apiKey=KEY + " "),
        ):
            with self.assertRaises(ValueError) as msg:
                self.key(**fields)
            self.assertNotIn(KEY, str(msg.exception))
        os.environ["GEMINI_API_KEY"] = KEY
        (self.root / mr.VAULT).write_bytes(b"invalid encryption")
        self.assertFalse(self.router.status()["configured"])
        for raw in (b"{", b'{"global":{},"global":{}}', b"x" * (mr.LIMITS[mr.ROUTES] + 1)):
            (self.root / mr.ROUTES).write_bytes(raw)
            self.assertTrue(self.service.preview(self.spec)["blockers"])
            self.assertFalse(self.service.state(self.pid)["enabled"])

    def test_no_hardlink_following_no_partial_overwrite_and_wal(self):
        for db in (self.desk.db, self.service.store.db):
            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            conn.close()
        self.save({"global": mr.DEFAULT})
        target = self.root / mr.ROUTES
        original = target.read_bytes()
        with (
            patch.object(os, "replace", side_effect=PermissionError(KEY)),
            self.assertRaises(ValueError) as msg,
        ):
            self.save({"global": GEMINI})
        self.assertNotIn(KEY, str(msg.exception))
        self.assertEqual(target.read_bytes(), original)
        self.assertFalse(list(self.root.glob(".routing-*")))
        other = self.root.parent / "elsewhere"
        os.link(target, other)
        with self.assertRaises(ValueError):
            self.save({"global": GEMINI})
        os.link(target, self.root / mr.VAULT)
        with self.assertRaises(ValueError):
            self.key(clear=True)
        self.assertEqual(other.read_bytes(), original)

    def test_interactions_v1_default_proxy_no_redirect_uses_last_model_output_only(self):
        os.environ["GEMINI_API_KEY"] = KEY
        response = dict(
            steps=[
                dict(type="model_output", text="prior"),
                dict(
                    type="model_output",
                    content=[
                        dict(type="thought", text="not for display"),
                        dict(type="text", text='{"ok":true}'),
                    ],
                ),
                dict(type="thought", text="not for display"),
            ],
            usage=dict(total_input_tokens=112, total_output_tokens=36, total_thought_tokens=51),
        )
        for schema in (team.obj(ok=dict(type="boolean")), None):
            self.opener.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
            result = self.router.run(GEMINI, "合成输入", lambda msg: None, threading.Event(), schema)
            self.assertEqual(result["text"], '{"ok":true}')
            self.assertEqual(result["engine"], mr.label(GEMINI))
            self.assertIn("输入 112 / 输出 36 / 思考 51 tokens", result["proof"])
            self.assertEqual(result["usage"]["thought"], 51)
            self.assertGreaterEqual(result["usage"]["elapsedMs"], 0)
            request = self.opener.return_value.open.call_args.args[0]
            self.assertEqual((request.full_url, request.get_method()), (mr.GEMINI_URL, "POST"))
            self.assertEqual(request.get_header("X-goog-api-key"), KEY)
            self.assertEqual(request.get_header("Content-type"), "application/json")
            self.assertNotIn(KEY, request.full_url + request.data.decode())
            payload = json.loads(request.data)
            self.assertIs(payload["store"], False)
            self.assertEqual(payload["generation_config"], dict(thinking_level="xhigh"))
            if schema:
                self.assertEqual(
                    payload["response_format"],
                    dict(type="text", mime_type="application/json", schema=schema),
                )
            else:
                self.assertNotIn("response_format", payload)
            (redirects,) = self.opener.call_args.args
            self.assertIsInstance(redirects, mr._NoRedirect)
            self.assertNotIn("X-goog-api-key", request.headers)
            self.assertIsNone(redirects.redirect_request(request))
            proxies = {"https": "http://proxy.invalid:8080"}
            with patch.object(mr.urllib.request, "getproxies", return_value=proxies):
                opener = build_opener(redirects)
            handlers = [h for h in opener.handlers if isinstance(h, mr.urllib.request.ProxyHandler)]
            self.assertEqual([h.proxies for h in handlers], [proxies])
        self.launch.assert_not_called()

    def test_https_proxy_environment_routes_connect_to_disposable_gateway_only(self):
        tunnels = []

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_CONNECT(self):
                # No upstream connection or TLS interception. Stop at the tunnel handshake.
                tunnels.append((self.path, self.headers.get("x-goog-api-key") is not None))
                self.send_error(502)

        self.opener.side_effect = build_opener
        with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server, ExitStack() as stack:
            address = server.server_address
            self.assertNotIn(address[1], (18743, 18745))
            worker = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
            )
            worker.start()
            stack.callback(worker.join, 2)
            stack.callback(server.shutdown)
            original = socket.create_connection

            def loopback_only(target, *args, **kwargs):
                self.assertEqual(target, address)
                return original(target, *args, **kwargs)

            gateway = f"http://127.0.0.1:{address[1]}"
            stack.enter_context(patch.dict(os.environ, HTTPS_PROXY=gateway, NO_PROXY="127.0.0.1,localhost"))
            stack.enter_context(patch.object(socket, "create_connection", side_effect=loopback_only))
            with self.assertRaises(RuntimeError) as error:
                mr.run_gemini(GEMINI, KEY, "isolated", Mock(), threading.Event())
            self.assertNotIn(KEY, str(error.exception))
            self.assertEqual(tunnels, [("generativelanguage.googleapis.com:443", False)])

    def test_interactions_refuses_every_redirect_without_sending_any_second_request(self):
        received = []

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                received.append((self.path, self.headers.get("x-goog-api-key") == KEY))
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.path == "/elsewhere":
                    self.send_error(400)
                    return
                self.send_response(int(self.path[1:]))
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            do_GET = do_POST

        self.opener.side_effect = build_opener
        with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as server, ExitStack() as stack:
            self.assertNotIn(server.server_port, (18743, 18745))
            worker = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
            )
            worker.start()
            stack.callback(worker.join, 2)
            stack.callback(server.shutdown)
            # No host settings are used to route these temporary loopback requests.
            stack.enter_context(patch.object(mr.urllib.request, "getproxies", return_value={}))
            for status in (301, 302, 303, 307, 308):
                with (
                    self.subTest(status=status),
                    patch.object(mr, "GEMINI_URL", f"http://127.0.0.1:{server.server_port}/{status}"),
                ):
                    received.clear()
                    with self.assertRaises(RuntimeError) as error:
                        mr.run_gemini(GEMINI, KEY, "isolated", Mock(), threading.Event())
                    self.assertNotIn(KEY, str(error.exception))
                    self.assertEqual(received, [(f"/{status}", True)])

    def test_transport_errors_and_echoed_credential_never_reach_the_receipt(self):
        os.environ["GEMINI_API_KEY"] = KEY
        for fixture in (
            urllib.error.HTTPError(mr.GEMINI_URL, 403, KEY, None, io.BytesIO(KEY.encode())),
            OSError(KEY),
            ValueError(KEY),
            io.BytesIO(b"not-json"),
            io.BytesIO(json.dumps(dict(steps=[dict(type="model_output", text=KEY)])).encode()),
        ):
            self.opener.return_value.open.side_effect = [fixture]
            with self.assertRaises(RuntimeError) as msg:
                self.router.run(GEMINI, "test", Mock(), threading.Event(), None)
            self.assertNotIn(KEY, str(msg.exception))
        self.opener.reset_mock()
        stop = threading.Event()
        stop.set()
        with self.assertRaises(RuntimeError):
            self.router.run(GEMINI, "test", Mock(), stop, None)
        self.opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
