"""Offline Feed protocol tests. Only synthetic jobs, a disposable DB and loopback port 0."""
from contextlib import closing
import http.client
import json
from pathlib import Path
import secrets
from socketserver import TCPServer
import sqlite3
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
try:
    import jobs
    import server
    import snapshots
finally:
    sys.path.pop(0)


# Distinct synthetic markers allow detection even if content is renamed or copied.
GOAL = "private-fixture-goal"
ACCEPT = "private-fixture-accept"
RESULT = "private-fixture-delivery"
PROOF = "private-fixture-receipt"
NOTE = "private-fixture-feedback"
INSTRUCTION = "private-fixture-instructions"
PRIVATE_KEYS = {
    "history", "goal", "accept", "mission", "reference", "proof", "runkey",
    "instructions", "token", "password", "credentials", "packet", "requestId", "prompt",
}
FIELDS = (
    "id", "title", "worker", "project", "phase", "group", "state", "mode",
    "source", "deps", "rev", "attempts", "created", "updated", "started", "live",
)
META = ("cursor", "version", "enabled", "warning", "model")


class Mirror:
    """Independent client: cursor advances only after the packet was received."""

    def __init__(self):
        self.cursor = ""
        self.tasks = {}
        self.workers = []
        self.meta = {}

    def apply(self, packet):
        if packet["full"]:
            self.tasks.clear()
            self.workers = packet["workers"]
        for row in packet["tasks"]:
            self.tasks[row["id"]] = row
        self.meta = {k: packet[k] for k in META}
        self.cursor = packet["cursor"]

    def project(self, name):
        return [t for t in reversed(self.tasks.values()) if t["project"] == name]


class Loopback(server.Local):
    # Drive the real HTTP handler one request at a time. No dispatcher, worker
    # threads, persistent listener, default application port or home directory.
    process_request = TCPServer.process_request


class FeedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="feed-contract-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.private = {GOAL, ACCEPT, RESULT, PROOF, NOTE, INSTRUCTION}
        self.on_progress = None
        self.progress_error = None
        self.calls = 0
        self.open_desk()
        self.client = Mirror()
        self.pull(self.client, full=True)

    def open_desk(self, name="db"):
        roster = [dict(w, instructions=INSTRUCTION) for w in jobs.team.WORKERS]
        with patch.object(jobs.team, "WORKERS", roster):
            self.desk = jobs.Desk(self.root / name, execute=self.simulate, enabled=True)
        self.addCleanup(self.desk.close)

    def simulate(self, prompt, progress, stop, schema):
        self.calls += 1
        if self.on_progress:
            try:
                self.on_progress(progress)
            except Exception as exc:
                # Desk.perform converts executor exceptions into failed tasks.
                # Preserve the actual assertion for unittest diagnostics.
                self.progress_error = exc
                raise
        fields = (schema or {}).get("properties", {})
        if "jobs" in fields:
            output = dict(rationale=NOTE, jobs=[dict(worker="runtime", title="分项", goal=GOAL, accept=ACCEPT)])
        elif "fixes" in fields:
            output = dict(report=RESULT, fixes=[])
        else:
            output = dict(deliverable=RESULT, needs_decision=False, decision="", next_step=NOTE)
        return dict(text=json.dumps(output) if schema else RESULT, proof=PROOF, engine="offline")

    def create(self, project="P0", *, count=1, tag="", **kwargs):
        data = dict(action="create", project=project, workers=["runtime", "layout", "design", "test"][:count],
                    title="公开摘要 " + tag, goal=GOAL + tag, accept=ACCEPT)
        data.update(kwargs)
        return self.desk.action(data)

    def act(self, key, action, rev=None):
        if rev is None:
            rev = self.desk.detail(key)["rev"]
        return self.desk.action(dict(id=key, action=action, rev=rev, note=NOTE))

    def run_one(self, key, expected="done"):
        # Exercise the real live callback, result validation and SQLite commit
        # without starting a scheduler or invoking the CLI.
        d = self.desk
        row = d.rows[key]
        self.assertEqual(row["state"], "queued")
        stop, runkey = Event(), secrets.token_hex(12)
        self.private.add(runkey)
        d.change(lambda: d._start(row, runkey))
        d.active[key] = (stop, row["worker"])
        d.perform(key, runkey, stop)
        if self.progress_error is not None:
            raise self.progress_error
        self.assertFalse(d.active or d._pending)
        self.assertEqual(d.detail(key)["state"], expected)

    def decode(self, raw):
        self.assertTrue(raw)
        packet = json.loads(raw)
        text = json.dumps(packet, ensure_ascii=False)
        for key in PRIVATE_KEYS:
            self.assertNotIn('"' + key + '":', text, "private field in Feed")
        for marker in self.private:
            if marker in text:
                self.fail("private task material leaked into a Feed value")
        ids = [t["id"] for t in packet["tasks"]]
        self.assertEqual(len(ids), len(set(ids)), "duplicate task in one batch")
        self.assertEqual("workers" in packet, packet["full"])
        return packet

    def compare(self, client):
        # Compare all fields and ordering, not just counts or persistent version.
        cursor, raw = self.desk.feed("")
        packet = self.decode(raw)
        self.assertIs(packet["full"], True)
        self.assertEqual(client.cursor, cursor)
        self.assertEqual(client.meta, {k: packet[k] for k in META})
        self.assertEqual(client.workers, packet["workers"])
        self.assertEqual(list(client.tasks.values()), packet["tasks"])
        # A fresh full Feed could itself have stale cache entries. Also compare
        # with the separate task view, without using snapshots.projection().
        view = self.desk.view()
        self.assertEqual(list(reversed(client.tasks)), [t["id"] for t in view["tasks"]])
        for name in META[1:]:
            self.assertEqual(client.meta[name], view[name])
        for task in view["tasks"]:
            summary = client.tasks[task["id"]]
            self.assertEqual({k: summary[k] for k in FIELDS}, {k: task.get(k) for k in FIELDS})
            self.assertEqual(summary["resultVersion"], (jobs.current(task) or {}).get("version", 0))
            self.assertEqual(summary.get("sourceVersion"), task.get("source_version"))
        self.assertEqual(self.desk.feed(cursor), (cursor, b""))

    def pull(self, client, *, full=False):
        cursor, raw = self.desk.feed(client.cursor)
        packet = self.decode(raw)
        self.assertEqual(packet["cursor"], cursor)
        self.assertIs(packet["full"], full)
        client.apply(packet)
        self.compare(client)
        return packet["tasks"]

    def test_disconnect_lost_batch_and_repeated_updates(self):
        key, stable = self.create(count=2)
        self.pull(self.client)
        last_ack = self.client.cursor
        self.act(key, "stop")
        lost_cursor, lost = self.desk.feed(last_ack)
        self.assertEqual(self.decode(lost)["tasks"][0]["state"], "stopped")
        self.assertEqual(self.desk.feed(last_ack), (lost_cursor, lost))
        # Drop the response. New work and two more changes arrive while offline.
        self.act(key, "retry")
        self.run_one(key)
        child = self.create(tag="linked", source=key, sourceRev=self.desk.detail(key)["rev"])[0]
        changes = self.pull(self.client)
        self.assertEqual({t["id"] for t in changes}, {key, child})
        self.assertNotIn(stable, [t["id"] for t in changes])
        self.assertEqual(self.client.tasks[key]["resultVersion"], 1)
        self.assertEqual(self.client.tasks[child]["sourceVersion"], 1)

    def test_cursor_outside_generation_or_invalid_index_requires_full(self):
        self.create()
        self.pull(self.client)
        epoch, index = self.client.cursor.split(".")
        for wrong in ("", "other." + index, epoch, epoch + ".-1", epoch + ".invalid",
                      epoch + "." + str(int(index) + 1), epoch + ".1.0", epoch + "." + "9" * 18):
            with self.subTest(cursor=wrong):
                self.client.cursor = wrong
                self.pull(self.client, full=True)

    def test_exact_retention_boundary_and_metadata_only_updates(self):
        key = self.create()[0]
        self.pull(self.client)
        version = self.client.meta["version"]
        old = self.client.cursor
        capacity = self.desk.stored.events.maxlen
        self.desk._warn("status-0")
        boundary, _ = self.desk.feed(old)
        for i in range(1, capacity):
            self.desk._warn("status-" + str(i))
        self.assertEqual(self.pull(self.client), [])
        self.assertEqual(self.client.meta["version"], version)
        self.desk._warn("status-" + str(capacity))
        self.client.cursor = boundary
        self.assertEqual(self.pull(self.client), [])
        self.client.cursor = old
        self.assertEqual([t["id"] for t in self.pull(self.client, full=True)], [key])
        self.desk._warn(self.client.meta["warning"])
        self.assertEqual(self.desk.feed(self.client.cursor)[1], b"")

    def test_restart_after_interrupted_batch_keeps_display_order(self):
        first, second = self.create(count=2)
        self.run_one(first)
        self.pull(self.client)
        self.desk.close()
        self.open_desk()
        self.assertEqual(self.desk.detail(first)["state"], "done")
        self.assertEqual(self.desk.detail(second)["state"], "stopped")
        self.assertEqual(self.calls, 1)
        self.pull(self.client, full=True)

    def test_restart_same_db_equal_serial_and_switch_instance(self):
        first, second = self.create(count=2)
        self.run_one(first)
        self.run_one(second)
        self.pull(self.client)
        # Reopen twice after recovery so even a matching sequence is stale.
        self.desk.close()
        self.open_desk()
        self.pull(self.client, full=True)
        epoch, seq = self.client.cursor.split(".")
        self.desk.close()
        self.open_desk()
        self.pull(self.client, full=True)
        new_epoch, new_seq = self.client.cursor.split(".")
        self.assertNotEqual(epoch, new_epoch)
        self.assertEqual(seq, new_seq)
        self.desk.close()
        self.open_desk("other")
        self.create("P1")
        self.pull(self.client, full=True)
        self.assertEqual(self.client.project("P0"), [])
        self.assertEqual(len(self.client.project("P1")), 1)

    def test_two_clients_batch_project_switch_and_reconnect(self):
        other = Mirror()
        self.pull(other, full=True)
        projects = ["P0", "P1", "P2", "P3"]
        for turn in range(8):
            ids = self.create(projects[turn % 4], count=4, tag=str(turn))
            self.assertEqual([t["id"] for t in self.pull(self.client)], ids)
            if turn % 3 == 2:
                self.assertEqual(len(self.pull(other)), 12)
        self.assertEqual(len(self.pull(other)), 8)
        view = self.desk.view()["tasks"]
        for project in projects + list(reversed(projects)):
            expected = [t["id"] for t in view if t["project"] == project]
            self.assertEqual([t["id"] for t in other.project(project)], expected)
            self.assertEqual(other.project(project), self.client.project(project))

    def test_live_progress_updates_without_a_new_revision(self):
        key = self.create()[0]
        self.pull(self.client)
        observed = []

        def watch(progress):
            start = self.pull(self.client)[0]
            self.assertEqual(start["state"], "running")
            version = self.client.meta["version"]
            for message in ("准备资料", "整理中"):
                cursor = self.client.cursor
                progress(message)
                changed = self.pull(self.client)
                self.assertNotEqual(self.client.cursor, cursor)
                self.assertEqual(self.client.meta["version"], version)
                self.assertEqual([(t["id"], t["rev"], t["live"]) for t in changed],
                                 [(key, start["rev"], message)])
                progress(message)
                self.assertEqual(self.desk.feed(self.client.cursor)[1], b"")
                observed.append(message)

        self.on_progress = watch
        self.run_one(key)
        self.assertEqual(observed, ["准备资料", "整理中"])
        row = self.pull(self.client)[0]
        self.assertEqual((row["state"], row["live"], row["resultVersion"]), ("done", "", 1))

    def test_stop_during_progress_discards_late_events_and_result(self):
        key = self.create()[0]
        self.pull(self.client)

        def cancel(progress):
            progress("处理中")
            self.assertEqual(self.pull(self.client)[0]["live"], "处理中")
            self.act(key, "stop")
            stopped = self.pull(self.client)[0]
            self.assertEqual((stopped["state"], stopped["live"]), ("stopped", ""))
            progress("已过期")

        self.on_progress = cancel
        self.run_one(key, expected="stopped")
        self.compare(self.client)
        self.assertEqual(self.client.tasks[key]["resultVersion"], 0)
        self.assertIsNone(jobs.current(self.desk.detail(key)))

    def test_group_rework_updates_downstream_versions_without_transcript(self):
        plan = self.desk.action(dict(action="delegate", title="分组摘要", project="P1",
                                     scope=["runtime"], goal=GOAL, accept=ACCEPT))[0]
        self.run_one(plan)
        cards = {t["phase"]: t["id"] for t in self.pull(self.client)}
        self.assertEqual(set(cards), {"plan", "work", "check", "summary"})
        work, review, summary = (cards[k] for k in ("work", "check", "summary"))
        for version in (1, 2):
            if version == 2:
                self.act(work, "return")
                reset = {t["id"]: t for t in self.pull(self.client)}
                self.assertEqual(set(reset), {work, review, summary})
                for key in (review, summary):
                    self.assertEqual(reset[key]["state"], "waiting")
                    self.assertEqual(reset[key]["rework"][-1]["from"], work)
            for key in (work, review, summary):
                self.run_one(key)
            changes = self.pull(self.client)
            self.assertEqual({t["id"] for t in changes}, {work, review, summary})
            for key in (review, summary):
                row = self.client.tasks[key]
                self.assertEqual(row["resultVersion"], version)
                self.assertEqual(len(row["transfers"]), version)
                self.assertEqual(row["transfers"][-1]["versions"],
                                 {dep: version for dep in row["deps"]})

    def test_publish_during_encoding_does_not_poison_cached_snapshot(self):
        # Deterministically interleave two reads and a writer at the precise
        # unlocked encoding boundary. No timing sleeps or background threads.
        old_key = self.create()[0]
        before = self.desk.feed()[0]
        self.act(old_key, "stop")  # invalidate any warm full cache
        expected = self.desk.detail(old_key)
        real_encode = snapshots.encode
        newer = []

        def interleave(packet):
            self.assertFalse(self.desk.stored.lock.locked())
            if not newer:
                newer.append(self.create("P1")[0])
                self.act(old_key, "retry")
                fresh = self.decode(self.desk.feed()[1])
                self.assertEqual(len(fresh["tasks"]), 2)
            return real_encode(packet)

        with patch.object(snapshots, "encode", interleave):
            cursor, raw = self.desk.feed()
        original = self.decode(raw)
        self.assertNotEqual(cursor, before)
        self.assertEqual(cursor, original["cursor"])
        self.assertEqual([(t["id"], t["rev"], t["state"]) for t in original["tasks"]],
                         [(old_key, expected["rev"], "stopped")])
        self.client.apply(original)
        delta = self.pull(self.client)
        self.assertEqual({t["id"] for t in delta}, {old_key, newer[0]})
        self.assertEqual(self.client.tasks[old_key]["state"], "queued")

    def test_inflight_write_and_rollback_never_expose_half_a_batch(self):
        # A read between mutation and commit must still see the last published
        # generation, even when the whole write fails and is retried.
        self.create()
        self.pull(self.client)
        cursor, previous = self.desk.feed()
        save = self.desk._save
        observed = []

        def check_during_save(changed, request):
            self.assertEqual(len(changed), 4)
            self.assertEqual(self.desk.feed(cursor), (cursor, b""))
            self.assertEqual(self.desk.feed(), (cursor, previous))
            observed.append(len(changed))
            if len(observed) == 1:
                raise sqlite3.OperationalError("offline rollback")
            return save(changed, request)

        with patch.object(self.desk, "_save", check_during_save):
            with self.assertRaisesRegex(sqlite3.OperationalError, "offline rollback"):
                self.create("P1", count=4)
            self.compare(self.client)
            keys = self.create("P1", count=4)
        self.assertEqual(observed, [4, 4])
        self.assertEqual([t["id"] for t in self.pull(self.client)], keys)

    def test_implicit_title_must_not_copy_private_goal_into_feed(self):
        cursor = self.client.cursor
        self.create(title="")
        for label, after in (("full", ""), ("delta", cursor)):
            with self.subTest(response=label):
                payload = json.loads(self.desk.feed(after)[1])
                self.assertNotIn(GOAL, payload["tasks"][0]["title"],
                                 "implicit public title must not contain the private goal")

    def test_loopback_idle_and_stale_revision_cannot_approve_new_work(self):
        with Loopback(0) as srv:
            srv.desk = self.desk
            srv.timeout = 2
            self.private.add(srv.token)
            session = srv.access.redeem(srv.access.issue())
            self.private.update(session.values())

            def request(path, data=None):
                body = json.dumps(data).encode() if data is not None else None
                headers = {"Origin": srv.origin, "Sec-Fetch-Site": "same-origin", **session}
                if data is not None:
                    headers.update({"Content-Type": "application/json", "X-AW-Token": srv.token})
                with closing(http.client.HTTPConnection(*srv.server_address, timeout=4)) as conn:
                    conn.request("POST" if data is not None else "GET", path, body, headers)
                    srv.handle_request()
                    response = conn.getresponse()
                    raw = response.read()
                    self.assertEqual(response.getheader("Content-Length"), str(len(raw)))
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    if path.startswith("/api/feed"):
                        self.assertTrue(response.getheader("X-AW-Token") == srv.token)
                        if raw:
                            self.decode(raw)
                    return response.status, raw

            key = self.create()[0]
            self.run_one(key)
            status, raw = request("/api/feed")
            self.assertEqual(status, 200)
            self.client.apply(self.decode(raw))
            self.compare(self.client)
            old_rev = self.client.tasks[key]["rev"]
            url = "/api/feed?" + urlencode({"after": self.client.cursor})
            self.assertEqual(request(url), (204, b""))
            self.act(key, "return")
            self.run_one(key)
            status, delta = request(url)
            self.assertEqual(status, 200)
            self.client.apply(self.decode(delta))
            self.compare(self.client)
            current = self.desk.detail(key)
            self.assertEqual(self.client.tasks[key]["resultVersion"], 2)
            old_url = "/api/task?" + urlencode(dict(id=key, rev=old_rev))
            self.assertEqual(request(old_url)[0], 409)
            status, details = request("/api/task?" + urlencode(dict(id=key, rev=current["rev"])))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(details), current)
            self.assertEqual(current["goal"], GOAL)
            self.assertIn(RESULT, jobs.current(current)["text"])
            self.assertEqual(jobs.current(current)["proof"], PROOF)
            approval = dict(action="approve", id=key, rev=old_rev)
            self.assertIn(request("/api/action", approval)[0], (400, 409))
            self.assertEqual(self.desk.detail(key), current)
            self.assertEqual(self.desk.feed(self.client.cursor)[1], b"")
            self.assertEqual(request("/api/action", dict(approval, rev=current["rev"]))[0], 200)
            self.assertEqual(self.pull(self.client)[0]["state"], "approved")


if __name__ == "__main__":
    unittest.main(verbosity=2)
