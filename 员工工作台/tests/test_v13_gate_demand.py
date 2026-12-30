"""Local sandbox isolation and portable demand attachments, using synthetic ledgers."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_collab
import core_demand
import core_store
import design_gate


def uid():
    return uuid4().hex


def member(domain):
    return dict(memberId="M-" + uid(), name=domain, domains=[domain], projectId="P-" + uid())


def proposal(**fields):
    data = dict(
        domain="layout",
        subject="BG",
        title="版图方案",
        summary="核对线宽",
        parameters={"W": "2u"},
        changes=[dict(name="线宽", before=1, after=2, unit="μm", why="余量")],
        geometry=dict(schema="aw.design.geometry.v1", rect=[1, 2, 3, 4]),
    )
    return dict(data, **fields)


def approve(gate, owner, subject, *, shared=True, base=""):
    pid = owner["projectId"]
    item = gate.stage(pid, dict(subject=subject, title=subject, summary="交接", baseHash=base), uid())
    gate.decide(pid, item["id"], item["rev"], item["sha"], "approve", "同意", uid(), shared=shared)
    return gate.detail(pid, item["id"])


def pin(item):
    return {k: item[k] for k in core_demand.PIN}


class LocalProject(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(design_gate, "_owner", return_value="a" * 64))
        self.author, self.peer = member("circuit"), member("layout")
        self.pid = self.author["projectId"]
        self.gate = design_gate.ReviewGate(root / "local")
        self.gate.identity = lambda pid: self.author
        self.remote = design_gate.ReviewGate(root / "remote")
        self.remote.identity = lambda pid: self.peer

    def stage(self, **fields):
        return self.gate.stage_sandbox(self.pid, proposal(**fields), uid())

    def receive(self, base=""):
        item = approve(self.remote, self.peer, "BG", base=base)
        wire = self.remote.publication(item["projectId"], item["id"], item["rev"], item["sha"])
        self.gate.receive(self.pid, wire, self.peer)
        return self.gate.detail(self.pid, item["id"])


class Sandbox(LocalProject):
    def official_rows(self):
        with self.gate._open() as db:
            return {
                table: [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("candidates", "accepted", "design_seats", "feedback")
            }

    def test_all_domains_same_subject_and_project_scoped_crud(self):
        self.assertEqual(self.gate.list_sandboxes(self.pid), [])
        self.assertFalse(self.gate.db.exists())
        with patch.object(design_gate, "_now", side_effect=["01", "02", "03", "04", "05"]):
            drafts = [self.stage(domain=domain, subject=" ＢＧ ") for domain in design_gate.DOMAINS]
            first = drafts[0]
            key = first["id"]
            self.assertRegex(key, r"^S-[a-f0-9]{32}$")
            self.assertEqual((first["rev"], first["createdAt"], first["subjectKey"]), (1, "01", "bg"))
            edited = self.stage(id=key, rev=1, basisSha="a" * 64, title="更新", geometry=None)
        self.assertEqual((edited["id"], edited["rev"], edited["createdAt"], edited["updatedAt"]),
                         (key, 2, "01", "05"))
        self.assertNotEqual(edited["sha"], first["sha"])
        rows = self.gate.list_sandboxes(self.pid)
        self.assertEqual([r["id"] for r in rows], [key] + [r["id"] for r in drafts[:0:-1]])
        self.assertNotIn("geometry", rows[0])
        self.assertNotIn("geometryHash", rows[0])
        self.assertFalse(rows[0]["hasGeometry"])
        self.assertTrue(rows[1]["hasGeometry"])
        detail = self.gate.sandbox_detail(self.pid, key)
        self.assertEqual(detail, dict(rows[0], geometry=None, geometryHash=design_gate._sha("null")))
        self.assertEqual(detail["basisSha"], "a" * 64)
        self.assertEqual((detail["state"], detail["origin"], detail["major"]), ("sandbox", "sandbox", 0))
        self.assertTrue(detail["sandbox"])
        self.assertFalse(detail["shared"] or detail["isCurrent"] or detail["feedback"])
        other = "P-" + uid()
        self.assertEqual(self.gate.list_sandboxes(other), [])
        with self.assertRaises(design_gate.Conflict):
            self.gate.sandbox_detail(other, key)
        with self.assertRaises(design_gate.Conflict):
            self.gate.stage_sandbox(other, proposal(id=key), uid())
        self.gate.delete_sandbox(other, key)
        self.assertEqual(self.gate.sandbox_detail(self.pid, key), detail)
        self.assertEqual(self.gate.delete_sandbox(self.pid, key, uid()), dict(ok=True, id=key))
        self.assertEqual(self.gate.list_sandboxes(self.pid), rows[1:])
        with self.assertRaises(design_gate.Conflict):
            self.gate.sandbox_detail(self.pid, key)
        self.assertFalse(any(self.official_rows().values()))

    def test_peer_milestones_never_collide_or_become_editable(self):
        with self.assertRaises(design_gate.Conflict):
            self.gate.stage(self.pid, proposal(), uid())
        draft = self.stage(subject=" Ｂｇ ")
        self.assertEqual(self.gate.view(self.pid), [])
        self.assertFalse(any(self.official_rows().values()))
        first = self.receive()
        before = self.official_rows()
        revised = self.stage(id=draft["id"], basisSha=first["sha"])
        duplicate = self.stage()
        self.gate.delete_sandbox(self.pid, duplicate["id"])
        self.assertEqual(self.official_rows(), before)
        second = self.receive(base=first["sha"])
        self.assertEqual([m["id"] for m in self.gate.view(self.pid)], [second["id"], first["id"]])
        self.assertEqual(second["origin"], "peer")
        self.assertEqual(self.gate.sandbox_detail(self.pid, draft["id"])["sha"], revised["sha"])
        with self.assertRaises(design_gate.Conflict):
            self.gate.stage(self.pid, proposal(baseHash=second["sha"]), uid())
        before = self.official_rows()
        args = self.pid, revised["id"], revised["rev"], revised["sha"]
        with self.assertRaises(ValueError):
            self.gate.decide(*args, "approve", "不可批准", uid(), shared=True)
        with self.assertRaises(ValueError):
            self.gate.publication(*args, record=self.gate.sandbox_detail(self.pid, revised["id"]))
        with self.assertRaises(ValueError):
            self.gate.detail(self.pid, revised["id"])
        self.assertEqual(self.official_rows(), before)

    def test_edit_and_delete_reject_either_stale_guard_without_changing_the_draft(self):
        first = self.stage()
        key = first["id"]
        second = self.stage(id=key, sha=first["sha"], title="第二稿")
        current = self.gate.sandbox_detail(self.pid, key)
        for guards in (
            dict(rev=first["rev"]), dict(sha=first["sha"]),
            dict(rev=first["rev"], sha=second["sha"]), dict(rev=second["rev"], sha=first["sha"]),
        ):
            with self.subTest(guards=guards):
                with self.assertRaisesRegex(design_gate.Conflict, "沙盒稿已在其他窗口更新"):
                    self.stage(id=key, **guards)
                with self.assertRaisesRegex(design_gate.Conflict, "沙盒稿已变化或已删除"):
                    self.gate.delete_sandbox(self.pid, key, **guards)
                self.assertEqual(self.gate.sandbox_detail(self.pid, key), current)
        self.gate.delete_sandbox(self.pid, key, rev=second["rev"])
        self.assertEqual(self.gate.list_sandboxes(self.pid), [])

    def test_concurrent_edit_and_delete_have_one_winner(self):
        draft = self.stage()
        key = draft["id"]
        guards = dict(rev=draft["rev"], sha=draft["sha"])
        other = design_gate.ReviewGate(self.gate.root)
        start = threading.Barrier(2)

        def attempt(operation):
            start.wait(timeout=5)
            try:
                return operation()
            except design_gate.Conflict:
                return None

        with ThreadPoolExecutor(2) as pool:
            edited, deleted = pool.map(attempt, (
                lambda: self.stage(id=key, title="第二稿", **guards),
                lambda: other.delete_sandbox(self.pid, key, uid(), **guards),
            ))
        self.assertNotEqual(edited is None, deleted is None)
        if edited:
            self.assertEqual(self.gate.sandbox_detail(self.pid, key)["sha"], edited["sha"])
        else:
            self.assertEqual(self.gate.list_sandboxes(self.pid), [])

    def test_retries_after_reopen_edit_and_delete_do_not_reapply(self):
        create, edit, delete = uid(), uid(), uid()
        data = proposal(basisSha="b" * 64)
        original = deepcopy(data)
        first = self.gate.stage_sandbox(self.pid, data, create)
        self.assertEqual(data, original)
        update = dict(data, id=first["id"], rev=first["rev"], sha=first["sha"], title="第二稿")
        second = self.gate.stage_sandbox(self.pid, update, edit)
        gate = design_gate.ReviewGate(self.gate.root)
        self.assertEqual(gate.stage_sandbox(self.pid, data, create), first)
        self.assertEqual(gate.stage_sandbox(self.pid, update, edit), second)
        for changes in (dict(domain="circuit"), dict(basisSha="a" * 64), dict(geometry={}), dict(title="变更")):
            with self.subTest(changes=changes), self.assertRaises(design_gate.Conflict):
                gate.stage_sandbox(self.pid, dict(data, **changes), create)
        for changes in (dict(rev=second["rev"]), dict(sha=second["sha"])):
            with self.subTest(changes=changes), self.assertRaisesRegex(design_gate.Conflict, "同一请求编号"):
                gate.stage_sandbox(self.pid, dict(update, **changes), edit)
        self.assertEqual([s["rev"] for s in gate.list_sandboxes(self.pid)], [2])
        key = first["id"]
        guards = dict(rev=second["rev"], sha=second["sha"])
        deleted = gate.delete_sandbox(self.pid, key, delete, **guards)
        self.assertEqual(deleted, dict(ok=True, id=key))
        self.assertEqual(self.gate.delete_sandbox(self.pid, key, delete, **guards), deleted)
        for changed in (dict(rev=second["rev"]), dict(sha=second["sha"])):
            with self.subTest(changed=changed), self.assertRaisesRegex(design_gate.Conflict, "同一请求编号"):
                gate.delete_sandbox(self.pid, key, delete, **changed)
        with self.assertRaisesRegex(design_gate.Conflict, "沙盒稿已变化或已删除"):
            gate.delete_sandbox(self.pid, key, uid(), **guards)
        self.assertEqual(gate.stage_sandbox(self.pid, update, edit), second)
        self.assertEqual(gate.list_sandboxes(self.pid), [])
        with self.assertRaises(design_gate.Conflict):
            gate.stage_sandbox(self.pid, update, uid())

    def test_minimal_sketch_and_interrupted_edit_are_atomic(self):
        minimal = dict(domain="layout", subject="BG", title="初稿", summary="讨论")
        first = self.gate.stage_sandbox(self.pid, minimal, uid())
        key = first["id"]
        detail = self.gate.sandbox_detail(self.pid, key)
        self.assertEqual((detail["sourceJob"], detail["sourceRev"], detail["sourceHash"]), ("", 0, ""))
        self.assertEqual((detail["parameters"], detail["changes"], detail["checks"]), ([], [], []))
        self.assertIsNone(self.gate.sketch_envelope(self.pid, key)["geometry"])
        edit, request = dict(minimal, id=key, title="改稿"), uid()
        with patch.object(design_gate, "_answer", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.gate.stage_sandbox(self.pid, edit, request)
        self.assertEqual(self.gate.sandbox_detail(self.pid, key), detail)
        self.assertEqual(self.gate.stage_sandbox(self.pid, edit, request)["rev"], 2)

    def test_invalid_requests_do_not_write_and_official_ids_are_rejected(self):
        invalid = [None, [], dict(subject="BG", title="x", summary="x")]
        invalid.extend(proposal(**fields) for fields in (
            dict(domain=[]), dict(domain="other"), dict(basisSha="bad"), dict(subject="../bad"),
            dict(id="D-" + uid()), dict(geometry={"x": float("nan")}), dict(sourceJob="W-2"),
            dict(state="approved"), dict(parameters={"W": True}),
            dict(rev=1), dict(sha="b" * 64), dict(rev=1, sha="c" * 64), dict(rev=None), dict(sha=None),
        ))
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.gate.stage_sandbox(self.pid, data, uid())
        with self.assertRaises(ValueError):
            self.gate.stage_sandbox(self.pid, proposal(), "invalid")
        with self.assertRaises(ValueError):
            self.gate.list_sandboxes("invalid")
        for operation in (self.gate.sandbox_detail, self.gate.delete_sandbox):
            with self.assertRaises(ValueError):
                operation(self.pid, "D-" + uid())
        key = "S-" + uid()
        for guards, message in ((dict(rev=True), "修订号"), (dict(sha="bad"), "SHA-256")):
            with self.subTest(guards=guards):
                with self.assertRaisesRegex(ValueError, message):
                    self.stage(id=key, **guards)
                with self.assertRaisesRegex(ValueError, message):
                    self.gate.delete_sandbox(self.pid, key, **guards)
        self.assertFalse(self.gate.db.exists())

    def test_legacy_read_only_database_without_sandbox_table(self):
        item = approve(self.gate, self.author, "旧版")
        with self.gate._open(write=True) as db:
            db.execute("DROP TABLE sandbox_sketches")
        self.assertEqual(self.gate.list_sandboxes(self.pid), [])
        with self.assertRaises(design_gate.Conflict):
            self.gate.sandbox_detail(self.pid, "S-" + uid())
        with self.gate.wave_references(self.pid) as refs:
            self.assertEqual(refs, set())
        with self.gate._open() as db:
            self.assertFalse(design_gate._has_sandboxes(db))
        self.stage()
        self.assertEqual(self.gate.detail(self.pid, item["id"]), item)

    def test_wave_cache_tracks_edits_and_deletes_and_cleanup_rechecks_blobs(self):
        def wave(digit):
            return dict(schema="aw.core.wave.v1", digest=digit * 64)

        def refs(*digits):
            return {k for d in digits for k in (d * 64, design_gate._sha(design_gate._dump(wave(d))))}

        regular = proposal(domain="circuit", geometry=dict(wave=wave("a")))
        self.gate.stage(self.pid, regular, uid())
        with self.gate.wave_references(self.pid) as seen:
            self.assertEqual(seen, refs("a"))
        key = self.stage(geometry=dict(wave=wave("b")))["id"]
        with self.gate.wave_references(self.pid) as seen:
            self.assertEqual(seen, refs("a", "b"))
        with patch.object(design_gate, "_render_sandbox", side_effect=AssertionError("preview cache miss")):
            with self.gate.wave_references(self.pid) as seen:
                self.assertEqual(seen, refs("a", "b"))
        self.stage(id=key, geometry=dict(wave=wave("c")))
        for reserve in (False, True):
            with self.gate.wave_references(self.pid, reserve=reserve) as seen:
                self.assertEqual(seen, refs("a", "c"))
        with self.gate._open(write=True) as db:
            db.execute("UPDATE sandbox_sketches SET geometry=? WHERE id=?", (b"null", key))
        with self.assertRaises(design_gate.Conflict), self.gate.wave_references(self.pid, reserve=True):
            self.fail("tampered geometry must stop cleanup")
        self.gate.delete_sandbox(self.pid, key)
        with self.gate.wave_references(self.pid) as seen:
            self.assertEqual(seen, refs("a"))

    def test_envelope_is_an_allowlist_without_job_or_local_review_fields(self):
        job = dict(sourceJob="W-5531", sourceRev=3, sourceHash="f" * 64)
        item = self.stage(**job, note="仅限本机", basisSha="b" * 64, baseHash="a" * 64)
        local = self.gate.sandbox_detail(self.pid, item["id"])
        self.assertEqual({k: local[k] for k in job}, job)
        sketch = self.gate.sketch_envelope(self.pid, item["id"])
        self.assertEqual(sketch, dict(proposal(id=item["id"]), baseHash="a" * 64))
        self.assertNotIn(job["sourceJob"], json.dumps(sketch))
        self.assertNotIn("仅限本机", json.dumps(sketch))
        self.assertEqual(core_demand.validate_sketch(sketch, "layout"), sketch)
        with self.gate._open() as db:
            row = db.execute("SELECT * FROM sandbox_sketches").fetchone()
            self.assertIsInstance(row["geometry"], bytes)
            expected = ["aw.design.sandbox.v1", self.pid, item["id"], 1, json.loads(row["material"]),
                        design_gate._sha(row["geometry"])]
            self.assertEqual(item["sha"], design_gate._sha(design_gate._dump(expected)))
            receipt = json.loads(db.execute("SELECT response FROM requests").fetchone()[0])
            self.assertNotIn("geometry", receipt)


class Demand(LocalProject):
    def setUp(self):
        super().setUp()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        core_collab._schema(self.db)
        self.roster = {m["memberId"]: m for m in (self.author, self.peer)}

    def prepare(self, **fields):
        values = dict(title="确认线宽", body="请核对余量", toDomain="layout")
        return core_demand.prepare(self.db, self.pid, dict(values, **fields), self.author)

    def apply_open(self, payload, *, gate=None, project=None):
        project = project or self.pid
        event = dict(kind="demand.opened", payload=payload, at="2026-12-27T00:00:00+00:00")
        core_demand.apply(self.db, project, self.roster, gate or self.gate, self.author, event)
        return core_demand.get(self.db, project, payload["id"])

    def test_legacy_and_partial_payloads_replay_but_required_fields_stay_required(self):
        for omitted in ((), ("sourceMaterial",), ("proposalSketch",), ("sourceMaterial", "proposalSketch")):
            payload = self.prepare()
            self.assertIsNone(payload["sourceMaterial"])
            self.assertIsNone(payload["proposalSketch"])
            for name in omitted:
                del payload[name]
            if len(omitted) == 2:
                self.assertEqual(len(payload), 10)
            ticket = self.apply_open(payload)
            self.assertEqual(ticket["state"], "open")
            self.assertIsNone(ticket["sourceMaterial"])
            self.assertIsNone(ticket["proposalSketch"])
        payload = self.prepare()
        for name in core_demand.FIELDS_V12 | {"id", "code"}:
            with self.subTest(missing=name), self.assertRaises(ValueError):
                self.apply_open({k: v for k, v in payload.items() if k != name})
        with self.assertRaises(ValueError):
            self.apply_open(dict(payload, state="verified"))
        with self.assertRaises(ValueError):
            self.prepare(sourceJob="W-1")

    def test_shared_source_and_target_replay_on_peer_without_local_sketch(self):
        source = approve(self.gate, self.author, "BG_SCHEM")
        target = self.receive()
        draft = self.stage(sourceJob="W-99", sourceRev=2, sourceHash="a" * 64)
        sketch = self.gate.sketch_envelope(self.pid, draft["id"])
        payload = self.prepare(sourceMaterial=pin(source), targetMaterial=pin(target), proposalSketch=sketch)
        ticket = self.apply_open(payload)
        self.assertEqual(ticket["sourceMaterial"], pin(source))
        self.assertEqual(ticket["targetMaterial"], pin(target))
        self.assertEqual(ticket["proposalSketch"], sketch)
        self.gate.delete_sandbox(self.pid, draft["id"])
        wire = self.gate.publication(self.pid, source["id"], source["rev"], source["sha"])
        peer_pid = self.peer["projectId"]
        self.remote.receive(peer_pid, wire, self.author)
        replica = self.apply_open(payload, gate=self.remote, project=peer_pid)
        self.assertEqual(replica, dict(ticket, projectId=peer_pid))
        self.assertEqual(self.remote.list_sandboxes(peer_pid), [])
        self.assertNotIn("W-99", core_store._dump(replica))

    def test_verify_and_reopen_bind_delivery_but_legacy_events_replay(self):
        first = self.receive()

        def change(member, op, *, live=True, **fields):
            payload = dict(id=key, op=op, note="核对线宽", **fields)
            event = dict(kind="demand.changed", payload=payload, eventId="E-" + uid(), at=core_store._now())
            core_demand.apply(self.db, self.pid, self.roster, self.gate, member, event, live=live)
            return core_demand.get(self.db, self.pid, key)

        key = self.apply_open(self.prepare())["id"]
        change(self.peer, "accept")
        change(self.peer, "deliver", resolvedMaterial=pin(first))
        self.assertEqual(change(self.author, "reopen", live=False)["state"], "accepted")
        second = self.receive(first["sha"])
        delivered = change(self.peer, "deliver", resolvedMaterial=pin(second))
        reviewed = {k: second[k] for k in ("id", "rev", "sha")}
        for op in ("verify", "reopen"):
            with self.subTest(op=op):
                for invalid in ({}, {"verifiedMaterial": None}, {"verifiedMaterial": dict(reviewed, rev=True)}):
                    with self.assertRaises(ValueError):
                        change(self.author, op, **invalid)
                for live in (True, False):
                    for stale in (dict(id=first["id"]), dict(rev=second["rev"] + 1), dict(sha=first["sha"])):
                        with self.assertRaisesRegex(core_store.Conflict, "交付图纸已更新"):
                            change(self.author, op, live=live, verifiedMaterial=dict(reviewed, **stale))
                self.assertEqual(core_demand.get(self.db, self.pid, key), delivered)
        self.assertEqual(change(self.author, "verify", live=False)["state"], "verified")

    def test_source_requires_exact_published_pin_in_sender_domain(self):
        shared = pin(approve(self.gate, self.author, "已交接"))
        private = pin(approve(self.gate, self.author, "未交接", shared=False))
        target = pin(self.receive())
        draft = self.gate.stage(self.pid, proposal(domain="circuit", subject="候选"), uid())
        pending = pin(self.gate.detail(self.pid, draft["id"]))
        invalid = [
            {}, private, target, pending, dict(shared, id=self.stage()["id"]), dict(shared, sha="a" * 64),
            dict(shared, subject="错误"), dict(shared, rev=True), dict(shared, major=2),
            dict(shared, sourceJob="W-33"),
        ]
        for value in invalid:
            with self.subTest(pin=value), self.assertRaises(ValueError):
                self.apply_open(self.prepare(sourceMaterial=value))
        self.assertEqual(self.db.execute("SELECT count(*) FROM collab_demands").fetchone()[0], 0)
        ticket = self.apply_open(self.prepare(sourceMaterial=shared))
        self.assertEqual(ticket["sourceMaterial"], shared)
        self.assertIsNone(ticket["targetMaterial"])

    def test_source_must_be_current_and_owned_by_sender_at_open_and_replay(self):
        log = core_collab._PublishedMaterials()

        def publish(base=""):
            item = approve(self.gate, self.author, "BG_SCHEM", base=base)
            wire = self.gate.publication(self.pid, item["id"], item["rev"], item["sha"])
            log.publish(dict(memberId=self.author["memberId"], payload=wire))
            return pin(item)

        first = publish()
        early = self.apply_open(self.prepare(sourceMaterial=first), gate=log)
        latest = publish(first["sha"])
        for gate in (self.gate, log):
            with self.subTest(gate=type(gate).__name__):
                with self.assertRaisesRegex(core_store.Conflict, "当前负责人"):
                    self.apply_open(self.prepare(sourceMaterial=first), gate=gate)
                ticket = self.apply_open(self.prepare(sourceMaterial=latest), gate=gate)
                self.assertEqual(ticket["sourceMaterial"], latest)
        self.assertEqual(core_demand.get(self.db, self.pid, early["id"])["sourceMaterial"], first)

        # A successor holds the same domain, but did not publish its current drawing.
        del self.roster[self.author["memberId"]]
        self.author = dict(self.author, memberId="M-" + uid())
        self.roster[self.author["memberId"]] = self.author
        for gate in (self.gate, log):
            with self.subTest(gate=type(gate).__name__), self.assertRaisesRegex(core_store.Conflict, "当前负责人"):
                self.apply_open(self.prepare(sourceMaterial=latest), gate=gate)

    def test_sketch_is_canonicalized_without_changing_the_event(self):
        sketch = proposal(
            id="S-" + uid(), title="  方案 ", subject=" BG ", summary=" 核对 ",
            parameters=[dict(name=" W ", value=" 2 ", unit=" μm ")],
            changes=[dict(name=" 宽度 ", before=" 1 ", after=2, unit=" μm ", why=" 余量 ")],
        )
        original = deepcopy(sketch)
        saved = self.apply_open(self.prepare(proposalSketch=sketch))["proposalSketch"]
        self.assertEqual(sketch, original)
        self.assertEqual((saved["title"], saved["subject"], saved["summary"]), ("方案", "BG", "核对"))
        self.assertEqual(saved["parameters"], [dict(name="W", value="2", unit="μm")])
        self.assertEqual(saved["changes"], [dict(name="宽度", before="1", after=2, unit="μm", why="余量")])
        self.assertEqual(saved["geometry"], sketch["geometry"])
        self.assertIsNot(core_demand.validate_sketch(sketch, "layout")["geometry"], sketch["geometry"])
        with self.assertRaises(ValueError):
            self.apply_open(self.prepare(proposalSketch=sketch, anchors=[dict(mode="layout", label="M1")]))

    def test_optional_checks_and_baseline_normalize_to_portable_fields_only(self):
        plain = proposal(id="S-" + uid(), geometry=None)
        empty = dict(plain, checks=[], baseHash="", basisSha="")
        self.assertEqual(core_demand.validate_sketch(empty, "layout"), plain)
        self.assertEqual(set(plain), set(design_gate.SKETCH_FIELDS))
        check = dict(name=" 后仿 ", status="passed", detail=" 峰值 1.22 V ")
        draft = dict(plain, checks=[check], basisSha="b" * 64)
        original = deepcopy(draft)
        saved = core_demand.validate_sketch(draft, ("circuit", "layout"))
        expected = dict(plain, checks=[dict(check, name="后仿", detail="峰值 1.22 V")], baseHash="b" * 64)
        self.assertEqual(saved, expected)
        self.assertEqual(draft, original)
        opened = self.apply_open(self.prepare(proposalSketch=dict(draft, baseHash="a" * 64)))
        self.assertEqual(opened["proposalSketch"], dict(expected, baseHash="a" * 64))
        with self.assertRaises(ValueError):
            core_demand.validate_sketch(plain, "layout-extra")

    def test_reply_sketch_replays_for_both_domains_and_survives_plain_comments(self):
        key = self.apply_open(self.prepare())["id"]

        def change(member, op, **fields):
            payload = dict(id=key, op=op, note="补充说明", **fields)
            event = dict(kind="demand.changed", payload=payload, eventId="E-" + uid(), at=core_store._now())
            original = deepcopy(event)
            core_demand.apply(self.db, self.pid, self.roster, self.gate, member, event)
            self.assertEqual(event, original)
            ticket = core_demand.get(self.db, self.pid, key)
            entry = next(c for c in ticket["comments"] if c["eventId"] == event["eventId"])
            expected = dict(op=op, memberId=member["memberId"], name=member["name"], note=payload["note"],
                            at=event["at"], eventId=event["eventId"])
            if "proposalSketch" in fields:
                saved = ticket["proposalSketch"]
                expected.update(sketchTitle=saved["title"], sketchDomain=saved["domain"])
            self.assertEqual(entry, expected)
            return ticket

        change(self.peer, "clarify")
        layout = proposal(id="S-" + uid(), title=" 补充尺寸 ")
        reopened = change(self.author, "supplement", proposalSketch=layout)
        self.assertEqual(reopened["state"], "open")
        self.assertEqual(reopened["proposalSketch"], dict(layout, title="补充尺寸"))
        self.assertEqual(reopened["sketchAuthor"], dict(name=self.author["name"], domain="circuit"))
        tuning = proposal(id="S-" + uid(), domain="circuit", title="后仿微调", basisSha="b" * 64)
        reply = change(self.peer, "comment", proposalSketch=tuning)
        self.assertEqual(reply["proposalSketch"]["baseHash"], tuning["basisSha"])
        self.assertEqual(reply["sketchAuthor"], dict(name=self.peer["name"], domain="layout"))
        plain = change(self.author, "comment")
        self.assertEqual(plain["proposalSketch"], reply["proposalSketch"])
        self.assertEqual(plain["sketchAuthor"], reply["sketchAuthor"])

    def test_invalid_reply_attachments_never_replace_current_sketch(self):
        sketch = proposal(id="S-" + uid())
        original = self.apply_open(self.prepare(proposalSketch=sketch))
        for op, value in (
            ("accept", sketch), ("clarify", sketch), ("decline", sketch), ("comment", None),
            ("comment", dict(sketch, domain="verification")), ("comment", dict(sketch, checks=[{}])),
            ("comment", dict(sketch, note="仅限本地")),
        ):
            payload = dict(id=original["id"], op=op, note="核对", proposalSketch=value)
            event = dict(kind="demand.changed", payload=payload, eventId="E-" + uid(), at=core_store._now())
            with self.subTest(op=op, sketch=value), self.assertRaises(ValueError):
                core_demand.apply(self.db, self.pid, self.roster, self.gate, self.peer, event, live=True)
            self.assertEqual(core_demand.get(self.db, self.pid, original["id"]), original)

    def test_sketch_rejects_wrong_domain_local_pins_and_unsafe_material(self):
        good = proposal(id="S-" + uid())
        invalid = [[], "S-" + uid(), {k: v for k, v in good.items() if k != "geometry"}]
        invalid.extend(dict(good, **fields) for fields in (
            dict(id="D-" + uid()), dict(id="S-" + "A" * 32), dict(id=3), dict(domain="circuit"),
            dict(domain=[]), dict(sourceJob="W-1"), dict(sourceRev=2), dict(sourceHash="f" * 64),
            dict(sha="f" * 64), dict(subject="..／bad"), dict(summary="\x00"), dict(title="x" * 161),
            dict(checks=[dict(name="后仿", status="unknown", detail="")]), dict(checks=None),
            dict(baseHash="bad"), dict(basisSha="bad"), dict(baseHash="f" * 64, basisSha="bad"),
            dict(geometry={"x": 2**54}), dict(geometry=["x"]),
            dict(parameters={"W": float("inf")}), dict(parameters=[dict(name="W", value="\u202e")]),
            dict(changes=[dict(good["changes"][0], after=True)]), dict(changes=[dict(name="W")]),
        ))
        for sketch in invalid:
            with self.subTest(sketch=sketch), self.assertRaises(ValueError):
                self.apply_open(self.prepare(proposalSketch=sketch))
        self.assertEqual(self.db.execute("SELECT count(*) FROM collab_demands").fetchone()[0], 0)

    def test_exact_4_mib_utf8_limit_on_outgoing_and_incoming_sketches(self):
        limit = 4 * 1024 * 1024
        labels = ["图" * 21000] * 66 + [""]
        sketch = proposal(id="S-" + uid(), geometry=dict(labels=labels))
        labels[-1] = "x" * (limit - len(core_store._dump(sketch).encode("utf-8")))
        item = self.stage(geometry=sketch["geometry"])
        sketch["id"] = item["id"]
        self.assertEqual(len(core_store._dump(sketch).encode("utf-8")), limit)
        self.assertEqual(self.gate.sketch_envelope(self.pid, item["id"]), sketch)
        self.assertEqual(core_demand.validate_sketch(sketch, "layout"), sketch)
        with self.assertRaisesRegex(ValueError, "4 MiB"):
            core_demand.validate_sketch(dict(sketch, checks=[dict(name="后仿", status="passed", detail="")]), "layout")
        with self.assertRaisesRegex(ValueError, "4 MiB"):
            core_demand.validate_sketch(dict(sketch, title=sketch["title"] + " "), "layout")
        labels[-1] += "x"
        self.gate.stage_sandbox(self.pid, sketch, uid())
        with self.assertRaisesRegex(ValueError, "4 MiB"):
            self.gate.sketch_envelope(self.pid, item["id"])
        with self.assertRaisesRegex(ValueError, "4 MiB"):
            self.apply_open(self.prepare(proposalSketch=sketch))

    def test_summary_strips_geometry_only_from_its_copy(self):
        for geometry in (None, {}, {"rect": [1, 2, 3, 4]}):
            sketch = proposal(id="S-" + uid(), geometry=geometry)
            demand = dict(proposalSketch=sketch, comments=[])
            summary = core_demand.strip_sketch_geometry(demand)
            self.assertIsNot(summary, demand)
            self.assertIs(summary["comments"], demand["comments"])
            self.assertIsNot(summary["proposalSketch"], sketch)
            self.assertEqual(summary["proposalSketch"]["hasGeometry"], geometry is not None)
            self.assertNotIn("geometry", summary["proposalSketch"])
            self.assertIs(sketch["geometry"], geometry)
            self.assertNotIn("hasGeometry", sketch)
        for demand in ({}, dict(proposalSketch=None)):
            self.assertEqual(core_demand.strip_sketch_geometry(demand), demand)
            self.assertIsNot(core_demand.strip_sketch_geometry(demand), demand)


if __name__ == "__main__":
    unittest.main()
