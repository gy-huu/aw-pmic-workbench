"""Real loopback handler, disposable ledger, synthetic output. No model invocation."""

import http.client
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
import zipfile

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
try:
    import jobs
    import knowledge
    import server
finally:
    sys.path.pop(0)


class ArchiveHTTP(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GEMINI_API_KEY="", GOOGLE_API_KEY="", OPENAI_API_KEY=""))
        temp = tempfile.TemporaryDirectory(prefix="archive-http-")
        self.addCleanup(temp.cleanup)
        d = self.desk = jobs.Desk(Path(temp.name), execute=self.fail, enabled=False)
        self.addCleanup(d.close)

        def init():
            main = d.create("lead", "test", "never-export-input", "-", "P1")
            child = d.create("design", "test", "more-private-input", "-", "P1", parent=main)
            other = d.create("layout", "test", "-", "-", "P1")
            for row in (main, child, other):
                d.log(row, "result", "delivery-" + row["id"], state="done", proof="never-export-proof")
            return [main, child, other]

        self.main, self.child, self.other = d.change(init)
        self.tid = self.main["id"]
        srv = self.srv = server.Local(0)
        self.addCleanup(srv.server_close)
        srv.desk = d
        self.session_headers = srv.access.redeem(srv.access.issue())
        thread = threading.Thread(target=srv.serve_forever, args=(0.03,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(srv.shutdown)

    def get(self, override=None, *, auth=True, origin=None):
        d = self.desk
        with d.lock:
            group = ",".join(sorted(t["id"] + ":" + str(t["rev"]) for t in d.members(self.main)))
            args = dict(id=self.tid, rev=self.main["rev"], group=group)
        args.update(override or {})
        return self.request("/api/archive?" + urlencode(args), auth=auth, origin=origin)

    def request(self, path, *, auth=True, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=4)
        # auth=False omits only the archive token, not the browser session.
        headers = {"Origin": origin or self.srv.origin, "Sec-Fetch-Site": "same-origin"}
        headers.update(self.session_headers)
        if auth:
            headers["X-AW-Token"] = self.srv.token
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def assert_blocked(self, response):
        status, headers, body = response
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "资料包含本机凭据，请先核对并脱敏。"})
        self.assertEqual(headers.get_content_type(), "application/json")
        for field in ("Content-Disposition", "X-AW-Token", "Set-Cookie"):
            self.assertNotIn(field, headers)

    def test_proxy_key_blocks_legacy_json_feed_text_and_group_archive_before_core(self):
        key = "proxy-fixture-without-provider-prefix"
        self.desk.change(lambda: self.desk.log(self.child, "result", key, state="done"))
        self.desk._warn(key)
        query = "?" + urlencode(dict(id=self.child["id"], rev=self.child["rev"]))
        with (patch.object(self.desk, "result_packet", return_value={"result": key}),
              patch.object(self.srv, "peer_origin", key),
              patch.object(self.srv, "engineering_snapshot", return_value={"jobs": [key]}),
              patch.object(knowledge, "build_archive") as compress):
            for path in ("/api/task" + query, "/api/state", "/api/feed", "/api/result" + query,
                         "/api/handoff" + query, "/api/preview", "/api/engineering?summary=1"):
                with self.subTest(path=path):
                    status, _, body = self.request(path)
                    self.assertEqual(status, 200)
                    self.assertIn(key.encode(), body)
                    with patch.dict(os.environ, OPENAI_API_KEY=key):
                        self.assert_blocked(self.request(path))
            with patch.dict(os.environ, OPENAI_API_KEY=key):
                status, headers, body = self.get()
                self.assertIn(status, (400, 409))
                self.assertNotIn(key.encode(), body)
                self.assertNotIn("Content-Disposition", headers)
            compress.assert_not_called()
        self.assertIsNone(self.srv._core)
        self.assertIsNone(self.desk.core_router)
        self.assertFalse((self.desk.root / "core").exists())

    def test_unbound_vault_or_keyring_failure_blocks_read_and_compression(self):
        root = self.desk.root / "core"
        root.mkdir()
        with patch.object(knowledge, "build_archive") as compress:
            for name in ("gemini_key.dpapi", "collab_keys.dpapi"):
                with self.subTest(name=name):
                    vault = root / name
                    vault.write_bytes(b"unreadable synthetic data")
                    self.assert_blocked(self.request("/api/task?id=" + self.tid))
                    self.assert_blocked(self.get())
                    vault.unlink()
            compress.assert_not_called()
        self.assertEqual(self.get()[0], 200)
        self.assertIsNone(self.srv._core)
        self.assertEqual(list(root.iterdir()), [])

    def test_unbound_collaboration_keyring_checks_contents_without_starting_core(self):
        root = self.desk.root / "core"
        root.mkdir()
        key = "df" * 32
        (root / "collab_keys.dpapi").write_bytes(b"fixture")
        data = json.dumps({"schema": "aw.lan.keys.v1", "peers": {"fixture": key}}).encode()
        with patch.object(server.desk_access, "_user_data", return_value=data):
            self.assertEqual(self.get()[0], 200)
            self.desk.change(lambda: self.desk.log(self.main, "result", key.upper(), state="done"))
            self.assert_blocked(self.request("/api/task?id=" + self.tid))
            with patch.object(knowledge, "build_archive") as compress:
                self.assertIn(self.get()[0], (400, 409))
                compress.assert_not_called()
        self.assertIsNone(self.srv._core)

    def test_dormant_core_store_activates_pairing_check_without_opening_database(self):
        root = self.desk.root / "core"
        root.mkdir()
        db = root / "core.sqlite3"
        db.touch()
        code = "AW12@10.0.0.1:1234/R-" + "a" * 32 + "/" + "b" * 32
        with patch.object(self.srv, "peer_origin", code):
            self.assert_blocked(self.request("/api/preview"))
        self.assertEqual(db.stat().st_size, 0)
        self.assertIsNone(self.srv._core)

    def test_download_contains_only_the_visible_group_and_no_side_effects(self):
        prior = self.desk.version
        status, headers, body = self.get()
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/zip")
        self.assertIn(f'AW-{self.tid}-r{self.main["rev"]}.zip', headers["Content-Disposition"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            self.assertIsNone(z.testzip())
            index = json.loads(z.read("index.json"))
            self.assertFalse(index["engineeringApproval"])
            self.assertEqual({t["id"] for t in index["tasks"]}, {self.tid, self.child["id"]})
            whole = b"".join(z.read(k) for k in z.namelist())
            self.assertIn(("delivery-" + self.child["id"]).encode(), whole)
            self.assertNotIn(("delivery-" + self.other["id"]).encode(), whole)
            self.assertNotIn(b"never-export", whole)
        self.assertEqual(prior, self.desk.version)

    def test_departed_session_wrong_scope_and_parallel_requests(self):
        self.assertEqual(self.get(auth=False)[0], 403)
        self.assertEqual(self.get(origin="http://invalid.local")[0], 403)
        self.assertEqual(self.get(dict(extra=1))[0], 400)
        self.assertEqual(self.get(dict(rev=1))[0], 409)
        self.assertEqual(self.get(dict(group=self.tid + ":2"))[0], 409)
        for state in ("waiting", "queued", "running"):
            self.child["state"] = state
            self.assertEqual(self.get()[0], 409)
        self.child["state"] = "done"
        with self.srv.exports:
            self.assertEqual(self.get()[0], 429)
        self.assertEqual(self.get()[0], 200)

    def test_other_card_changes_while_compressing(self):
        original = knowledge.build_archive
        failed = []
        done = threading.Event()

        def change():
            try:
                d = self.desk
                d.change(lambda: d.log(self.child, "result", "new revision", state="done"))
            except Exception as e:
                failed.append(type(e).__name__)
            finally:
                done.set()

        def compress(*a):
            thread = threading.Thread(target=change)
            thread.start()
            if not done.wait(1.5):
                failed.append("archive held the lock")
            thread.join(1)
            return original(*a)

        with patch.object(knowledge, "build_archive", compress):
            status, _, body = self.get()
        self.assertFalse(failed)
        self.assertEqual(status, 409)
        self.assertIn("组内版本", json.loads(body)["error"])
        self.assertEqual(self.get()[0], 200)


if __name__ == "__main__":
    unittest.main()
