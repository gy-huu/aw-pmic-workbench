"""Disposable vaults and loopback-only Gemini cancellation tests."""

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import model_router as mr


KEY = "FixtureOnly_1234"
PROFILE = dict(provider="gemini", model="gemini-4-carbon", effort="high", tier="default")


class Vault(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory(prefix="router-test-"))
        self.router = mr.Router(root, {})
        self.path = self.router.vault_file
        self.enterContext(patch.dict(os.environ, GEMINI_API_KEY="", GOOGLE_API_KEY="", OPENAI_API_KEY=""))

    def test_openai_proxy_key_is_protected_but_never_a_gemini_credential(self):
        os.environ["OPENAI_API_KEY"] = KEY
        self.assertEqual(self.router._credential(), ("none", ""))
        self.assertFalse(self.router.status()["configured"])
        self.assertTrue(self.router.contains_key(("回执 " + KEY).encode()))
        with self.assertRaises(ValueError):
            self.router.protect({"body": KEY}, allow_unreadable=True)

        os.environ["GEMINI_API_KEY"] = "GeminiOnly_9876"
        self.assertEqual(self.router._credential(), ("env", "GeminiOnly_9876"))
        with patch.object(mr, "run_gemini") as send:
            with self.assertRaises(ValueError) as error:
                self.router.run(PROFILE, "输入 " + KEY, Mock(), threading.Event())
            send.assert_not_called()
        self.assertNotIn(KEY, str(error.exception))

    def test_parallel_checks_decrypt_once_and_notice_external_changes(self):
        self.path.write_bytes(KEY.encode())
        decrypt = self.enterContext(patch.object(mr.desk_access, "_user_data", side_effect=lambda b, **kw: b))
        read = self.enterContext(patch.object(self.router, "_read", wraps=self.router._read))
        with ThreadPoolExecutor(8) as pool:
            self.assertTrue(all(pool.map(self.router.contains_key, [KEY.encode()] * 32)))
        self.assertEqual((read.call_count, decrypt.call_count), (1, 1))
        stamp = self.path.stat().st_mtime_ns + 2_000_000_000
        self.path.write_bytes(b"FixtureOnly_5678")
        os.utime(self.path, ns=(stamp, stamp))
        self.assertFalse(self.router.contains_key(KEY))
        self.path.write_bytes(b"FixtureOnly_56789")
        os.utime(self.path, ns=(stamp, stamp))
        self.assertEqual(self.router._credential(), ("vault", "FixtureOnly_56789"))
        self.assertEqual((read.call_count, decrypt.call_count), (3, 3))
        self.router.clear_key("gemini")
        self.assertEqual(self.router._credential(), ("none", ""))

    def test_corruption_fails_closed_and_does_not_fall_back_to_environment(self):
        os.environ["GEMINI_API_KEY"] = KEY
        self.path.write_bytes(b"bad vault")
        with patch.object(mr.desk_access, "_user_data", side_effect=OSError(KEY)):
            self.assertTrue(self.router.contains_key(b"unverified"))
            with self.assertRaises(ValueError):
                self.router.protect(KEY, allow_unreadable=True)
            self.assertFalse(self.router.status()["configured"])
            with self.assertRaises(mr.VaultUnavailable):
                self.router.protect("unverified")
            with self.assertRaises(ValueError):
                self.router._credential()
        self.router.clear_key("gemini")
        self.assertEqual(self.router._credential(), ("env", KEY))

    def test_permission_errors_are_retried_and_write_temporaries_cleaned(self):
        replace, open_file = os.replace, Path.open
        writes = reads = 0

        def busy_replace(src, dst):
            nonlocal writes
            writes += 1
            if writes == 1:
                raise PermissionError
            return replace(src, dst)

        def busy_open(path, *args):
            nonlocal reads
            reads += 1
            if reads == 1:
                raise PermissionError
            return open_file(path, *args)

        with patch.object(os, "replace", busy_replace), patch.object(Path, "open", busy_open):
            self.router._write(mr.VAULT, b"fixture")
            self.assertEqual(self.router._read(mr.VAULT), b"fixture")
        self.assertEqual((writes, reads), (2, 2))
        self.assertEqual(list(self.router.root.iterdir()), [self.path])


class Gemini(unittest.TestCase):
    def run_turn(self, stop):
        return mr.run_gemini(PROFILE, KEY, "isolated", Mock(), stop)

    def test_missing_keys_and_both_output_formats(self):
        for bad in (None, {}, {"steps": [None, {}]}, {"outputs": [{}, None, {"text": 0}]}):
            self.assertEqual(mr._gemini_text(bad), "")
        parts = [{"type": "thought", "text": "hidden"}, {"type": "text", "text": "ok"}]
        self.assertEqual(mr._gemini_text({"outputs": parts}), "ok")
        step = {"type": "model_output", "content": parts}
        self.assertEqual(mr._gemini_text({"steps": [step], "outputs": [{"text": "old"}]}), "ok")
        self.assertEqual(mr._gemini_text({"outputs": [step]}), "ok")
        missing = {"type": "model_output"}
        self.assertEqual(mr._gemini_text({"steps": [step, missing]}), "")
        self.assertEqual(mr._gemini_text({"steps": [missing], "outputs": parts}), "ok")

    def test_read_blocks_and_total_response_limit(self):
        sizes = []

        class Response(io.BytesIO):
            def read(self, size=-1):
                sizes.append(size)
                return super().read(size)

        limit = 2 * 1024 * 1024
        payload = json.dumps({"outputs": [{"text": "ok"}]}).encode().ljust(limit)
        with patch.object(mr.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = [Response(payload), Response(payload + b" ")]
            self.assertEqual(self.run_turn(threading.Event())["text"], "ok")
            with self.assertRaises(RuntimeError):
                self.run_turn(threading.Event())
        self.assertEqual(max(sizes), 64 * 1024)
        self.assertTrue(all(n > 0 for n in sizes))

    def check_interruption(self, *, headers, cancel):
        started, disconnected, stop = (threading.Event() for _ in range(3))

        class SlowPeer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if headers:
                    self.send_response(200)
                    self.send_header("Content-Length", "65536")
                    self.end_headers()
                    self.wfile.write(b"{")
                started.set()
                self.connection.settimeout(0.03)
                until = time.monotonic() + 3
                try:
                    while time.monotonic() < until:
                        try:
                            if not self.connection.recv(1):
                                disconnected.set()
                                return
                        except TimeoutError:
                            if not cancel:
                                self.wfile.write(b" ")  # prevent an idle socket timeout
                except OSError:
                    disconnected.set()

        with (
            ThreadingHTTPServer(("127.0.0.1", 0), SlowPeer) as server,
            patch.object(mr.urllib.request, "getproxies", return_value={}),
            patch.object(mr, "GEMINI_URL", f"http://127.0.0.1:{server.server_port}/"),
            patch.object(mr.runner, "TIMEOUT", 5 if cancel else 0.5),
            ThreadPoolExecutor(2) as pool,
        ):
            listener = pool.submit(server.serve_forever, 0.02)
            try:
                turn = pool.submit(self.run_turn, stop)
                self.assertTrue(started.wait(2))
                if cancel:
                    stop.set()
                with self.assertRaisesRegex(RuntimeError, "任务已停止" if cancel else "执行时限"):
                    turn.result(timeout=1)
                self.assertTrue(disconnected.wait(1))
            finally:
                stop.set()
                server.shutdown()
                listener.result()

    def test_stop_interrupts_stalled_tls_handshake(self):
        stop = threading.Event()
        with (
            socket.create_server(("127.0.0.1", 0)) as server,
            patch.object(mr.urllib.request, "getproxies", return_value={}),
            patch.object(mr, "GEMINI_URL", f"https://127.0.0.1:{server.getsockname()[1]}/"),
            patch.object(mr.runner, "TIMEOUT", 5),
            ThreadPoolExecutor(1) as pool,
        ):
            server.settimeout(2)
            turn = pool.submit(self.run_turn, stop)
            with server.accept()[0] as peer:
                peer.settimeout(1)
                self.assertTrue(peer.recv(4096))
                stop.set()
                with self.assertRaisesRegex(RuntimeError, "任务已停止"):
                    turn.result(timeout=1)
                try:
                    while peer.recv(4096):
                        pass
                except ConnectionResetError:
                    pass

    def test_stop_interrupts_header_and_body_reads_and_disconnects_peer(self):
        for headers in (False, True):
            with self.subTest(headers=headers):
                self.check_interruption(headers=headers, cancel=True)

    def test_total_deadline_disconnects_even_if_data_keeps_arriving(self):
        self.check_interruption(headers=True, cancel=False)


if __name__ == "__main__":
    unittest.main()
