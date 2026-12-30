"""Synthetic receipts and disposable directories. No service, actual TEST copy or engineering program."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_review as review
from core_service import CoreService
from core_store import CoreStore
import design_gate as gate


def rid():
    return uuid4().hex


def material(**fields):
    data = dict(
        subject="SYNTHETIC",
        title="测试材料",
        baseHash="",
        summary="sample-A",
        geometry=dict(
            schema="aw.design.geometry.v1",
            layout=dict(bbox=[0, 0, 3, 4], shapes=[dict(type="rect", bbox=[0, 0, 1, 1])]),
        ),
        changes=[dict(name="间距", before=1, after=2, unit="μm", why="用于临时复验")],
        checks=[dict(name="复算", status="unverified", detail="仅收材料")],
        note="测试",
        sourceJob="",
        sourceRev=0,
        sourceHash="",
    )
    return {**data, **fields}


class Material(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(
            stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-material-test-"))
        ).resolve()
        stack.enter_context(patch.object(gate, "_owner", return_value="test-owner"))
        stack.enter_context(patch.object(review.core_retention, "Scratch", return_value=object()))
        store = CoreStore(self.root)
        desk = SimpleNamespace(rows={}, lock=threading.RLock())  # Intentionally no desk.root.
        self.core = SimpleNamespace(
            store=store,
            desk=desk,
            view=store.view,
            _runs=lambda _: [
                dict(id=t["coreRun"], state=t["state"], stale=False) for t in desk.rows.values()
            ],
        )
        self.core.record_decision = lambda *args: CoreService.record_decision(self.core, *args)
        self.service = review.Reviews(self.core)
        self.pid = store.change(
            dict(action="project", requestId=rid(), name="合成材料审核", goal="只测审批")
        )["id"]

    def job(self, name, revision=1, **extra):
        text = f"{name}-receipt-{revision}"
        item = dict(
            id=name,
            coreRun="R-" + rid(),
            coreProject=self.pid,
            state="done",
            title="合成工作",
            project="合成材料审核",
            history=[dict(kind="result", version=revision, text=text)],
        )
        self.core.desk.rows[name] = {**item, **extra}
        return dict(sourceJob=name, sourceRev=revision, sourceHash=review.sha(text.encode()))

    def stage(self, **updates):
        return self.service.change(
            dict(
                action="stage",
                projectId=self.pid,
                requestId=rid(),
                proposal=material(**updates),
            )
        )

    def data(self, item):
        return self.service.detail(self.pid, item["id"])

    def decision(self, item, action="approve", **changes):
        fields = dict(
            action="decide",
            projectId=self.pid,
            id=item["id"],
            rev=item["rev"],
            sha=item["sha"],
            decision=action,
            note="人工合成反馈",
            confirmed=True,
            ackUnknown=True,
            requestId=rid(),
        )
        return {**fields, **changes}

    def folder(self, item):
        return self.root / "projects" / self.pid / item["id"]

    def publish(self):
        item = self.stage()
        request = self.decision(item)
        result = self.service.change(request)
        self.assertNotIn("warning", result)
        return item, request, self.folder(item)

    def test_sharing_error_after_commit_still_archives_and_records_one_decision(self):
        member = dict(memberId="M-" + rid(), name="同事", domains=["layout"])
        self.service.gate.identity = lambda _: member
        self.core.collab = SimpleNamespace(
            check_material=Mock(return_value={"prepared": True}),
            share_approved=Mock(side_effect=OSError("交接中断")),
        )
        item = self.stage()
        request = self.decision(item, shared=True)
        with self.assertRaisesRegex(OSError, "交接中断"):
            self.service.change(request)
        saved = self.data(item)
        self.assertTrue(saved["shared"] and saved["isCurrent"])
        folder = self.folder(item)
        self.assertEqual(json.loads((folder / "material.json").read_bytes())["sha"], item["sha"])
        self.assertIn(item["sha"].encode(), (folder / "index.html").read_bytes())
        self.assertEqual(len(self.core.store.view(self.pid)["cards"]), 1)
        self.core.collab.share_approved.side_effect = None
        self.assertIn("artifact", self.service.change(request))
        self.assertEqual(len(self.data(item)["feedback"]), 1)
        self.assertEqual(len(self.core.store.view(self.pid)["cards"]), 1)

    def test_private_archive_replay_after_binding_and_publication_preserves_the_pair(self):
        item, request, folder = self.publish()
        local = self.service.gate.detail(self.pid, item["id"])
        member = dict(memberId="M-" + rid(), name="同事", domains=["layout"])
        self.service.gate.identity = lambda _: member
        self.service.gate.bind_existing(self.pid, member)
        bound = self.service.gate.detail(self.pid, item["id"])
        self.service.gate.mark_published(self.pid, item["id"], item["rev"], item["sha"])
        self.assertTrue(self.data(item)["shared"])
        for old in (None, local, bound):
            if old:
                (folder / "material.json").write_bytes(review.canonical(old))
                (folder / "index.html").write_bytes(review.as_html(old))
            pair = {path: path.read_bytes() for path in folder.iterdir()}
            self.assertIn("artifact", self.service.change(request))
            self.assertEqual({path: path.read_bytes() for path in folder.iterdir()}, pair)
        shared = self.service.gate.detail(self.pid, item["id"])
        (folder / "material.json").write_bytes(review.canonical(shared))
        (folder / "index.html").write_bytes(review.as_html(shared))
        # A rejected collaboration event can restore the private seat.
        with self.service.gate._open(write=True) as db:
            db.execute("UPDATE design_seats SET shared=0 WHERE id=?", (item["id"],))
        self.assertIn("artifact", self.service.change(request))
        path = folder / "material.json"
        path.write_bytes(path.read_bytes().replace(b"sample-A", b"sample-B"))
        self.assertIn("material.json", self.service.change(request)["warning"])

    def test_sandbox_and_attached_sketch_keep_their_native_offline_state(self):
        for state in ("sandbox", "sketch"):
            data = dict(state=state, title="合成示意", ownerName="测试", domain="layout")
            page = review.as_html(data).decode()
            self.assertIn(f'"state":"{state}"', page)
            self.assertNotIn("state:'reference'", page)
            self.assertIn("JSON.parse(document.getElementById('aw-material').textContent),{offline:true}", page)

    def test_export_scans_history_and_hashes_the_last_delivery_once(self):
        source = self.job("W-007")
        task = self.core.desk.rows[source["sourceJob"]]
        task["history"].append(dict(kind="note", text="other"))
        with (
            patch.object(review, "_wire_job", wraps=review._wire_job) as latest,
            patch.object(review, "sha", wraps=review.sha) as digest,
        ):
            data, _ = self.service.export(self.pid, task["id"])
        latest.assert_called_once_with(task)
        digest.assert_called_once_with(task["history"][0]["text"].encode())
        self.assertIn(source["sourceHash"].encode(), data)
        task["history"].pop(0)
        self.assertFalse(self.service._valid(self.pid, source))
        with self.assertRaisesRegex(ValueError, "还没有可审阅的交付"):
            self.service.export(self.pid, task["id"])

    def test_geometry_rejects_nested_labels_and_ambiguous_wave_channels(self):
        geometry = material()["geometry"]
        layout = geometry["layout"]
        pin = dict(name="P", net="N")
        layout["instances"] = [dict(name="M", bbox=[0, 0, 1, 1], pins=[pin])]
        layout["terminals"] = [dict(name="P", net="N")]
        wave = geometry["wave"] = review.core_wave.summarize("time,out [V]\n0,0\n1,1\n")
        channel = wave["series"][0]
        self.assertIs(review.geometry_check(geometry), geometry)
        for row, field in ((geometry, "unit"), (layout, "unit"), (layout["shapes"][0], "net"),
                           (layout["terminals"][0], "net"), (pin, "net"), (channel, "unit")):
            with (
                self.subTest(field=field),
                patch.dict(row, {field: ["private"]}),
                self.assertRaises(ValueError),
            ):
                review.geometry_check(geometry)
        for field in ("min", "max", "atMin", "atMax", "final"):
            with (
                self.subTest(field=field),
                patch.dict(channel, {field: bool(channel[field])}),
                self.assertRaises(ValueError),
            ):
                review.geometry_check(geometry)
        for name in ("", "  ", "out", " ＯＵＴ "):
            wave["series"] = [channel, dict(channel, name=name)]
            with self.subTest(name=name), self.assertRaises(ValueError):
                review.geometry_check(geometry)

    def test_major_is_per_subject_and_separate_from_revisions(self):
        first = self.stage()
        self.assertEqual(self.data(first)["major"], 1)
        self.service.change(self.decision(first, "return"))
        same = self.stage(id=first["id"], rev=1, summary="修订稿")
        self.assertEqual((self.data(same)["major"], same["rev"]), (1, 2))
        self.assertEqual(self.data(same)["feedback"][0]["sha"], first["sha"])
        self.assertFalse(self.folder(first).exists())
        self.service.change(self.decision(same))
        newer = self.stage(subject="synthetic", baseHash=same["sha"], summary="换主版")
        other = self.stage(subject="SYNTHETIC-B")
        self.assertEqual(self.data(other)["major"], 1)
        self.assertEqual(self.data(newer)["major"], 2)
        self.assertEqual(self.data(newer)["comparison"]["baseSha"], same["sha"])
        self.assertEqual(self.data(newer)["sha"], newer["sha"])
        result = self.service.change(self.decision(newer))
        self.assertNotIn("warning", result)
        stored = json.loads((self.folder(newer) / "material.json").read_bytes())
        self.assertEqual(stored["comparison"]["baseMajor"], 1)
        self.assertEqual(stored["sha"], newer["sha"])
        gate2 = gate.ReviewGate(self.root)
        numbers = {row["id"]: row["major"] for row in gate2.view(self.pid)}
        self.assertEqual(numbers, {same["id"]: 1, newer["id"]: 2, other["id"]: 1})
        self.assertEqual(gate2.detail(self.pid, same["id"])["major"], 1)
        self.assertFalse(self.data(same)["isCurrent"])

    def test_duplicate_approval_only_one_material_and_one_knowledge_draft(self):
        item = self.stage()
        body = self.decision(item)
        with ThreadPoolExecutor(5) as pool:
            replies = list(pool.map(lambda _: self.service.change(dict(body)), range(5)))
        self.assertEqual(len({r["artifact"] for r in replies}), 1)
        self.assertTrue(all(not r.get("warning") and not r.get("noteWarning") for r in replies))
        self.assertEqual(len(self.service.gate.view(self.pid)), 1)
        self.assertEqual(len(self.data(item)["feedback"]), 1)
        self.assertEqual(len(self.core.store.view(self.pid)["cards"]), 1)
        self.assertEqual(
            {p.name for p in self.folder(item).iterdir()},
            {"material.json", "index.html"},
        )
        with self.assertRaises(gate.Conflict):
            self.service.change({**body, "requestId": rid()})

    def test_recheck_nonce_and_missing_page(self):
        item, request, folder = self.publish()
        raw = (folder / "material.json").read_bytes()
        path = folder / "index.html"
        first = path.read_bytes()
        self.assertNotEqual(first, review.as_html(self.service.gate.detail(self.pid, item["id"])))
        self.assertNotIn("warning", self.service.change(request))
        self.assertEqual(first, path.read_bytes())
        path.unlink()
        self.assertNotIn("warning", self.service.change(request))
        self.assertNotEqual(path.read_bytes(), first)
        self.assertEqual((folder / "material.json").read_bytes(), raw)

    def test_legacy_receipt_without_major_is_verified_not_rewritten(self):
        item, request, folder = self.publish()
        prior = self.service.gate.detail(self.pid, item["id"])
        prior.pop("major")
        legacy = {
            "material.json": review.canonical(prior),
            "index.html": review.as_html(prior),
        }
        for name, payload in legacy.items():
            (folder / name).write_bytes(payload)
        result = self.service.change(request)
        self.assertNotIn("warning", result)
        for name, payload in legacy.items():
            self.assertEqual((folder / name).read_bytes(), payload)

    def test_changed_body_with_original_sha_warns(self):
        item, request, folder = self.publish()
        path = folder / "material.json"
        original = path.read_bytes()
        corrupted = original.replace(b"sample-A", b"sample-B")
        self.assertNotEqual(corrupted, original)
        self.assertEqual(json.loads(corrupted)["sha"], item["sha"])
        path.write_bytes(corrupted)
        result = self.service.change(request)
        self.assertIn("material.json", result["warning"])
        self.assertNotIn("artifact", result)
        self.assertEqual(corrupted, path.read_bytes())
        self.assertEqual(self.data(item)["summary"], "sample-A")

    def test_corrupt_page_prevents_writing_a_missing_companion(self):
        _, request, folder = self.publish()
        path = folder / "index.html"
        json_path = folder / "material.json"
        json_path.unlink()
        original = path.read_bytes()
        for malformed in (
            original.replace(b"sample-A", b"sample-B"),
            original.replace(b'nonce="', b'nonce="0', 1),
            original.replace(b"CoreReview.renderRecord", b"CoreReview.renderRecorX"),
            b"unrelated private file",
        ):
            self.assertNotEqual(original, malformed)
            path.write_bytes(malformed)
            result = self.service.change(request)
            self.assertIn("index.html", result["warning"])
            self.assertNotIn("artifact", result)
            self.assertFalse(json_path.exists())
            self.assertEqual(path.read_bytes(), malformed)

    def test_rejects_hardlinked_file_and_does_not_overwrite_it(self):
        item = self.stage()
        folder = self.folder(item)
        folder.mkdir(parents=True)
        target = self.root / "user-file"
        target.write_bytes(b"private")
        os.link(target, folder / "index.html")
        reply = self.service.change(self.decision(item))
        self.assertIn("warning", reply)
        self.assertEqual(target.read_bytes(), b"private")
        self.assertFalse((folder / "material.json").exists())

    def test_replaying_old_approval_does_not_resurrect_it(self):
        item, request, folder = self.publish()
        newer = self.stage(baseHash=item["sha"], summary="new")
        self.service.change(self.decision(newer))
        page = folder / "index.html"
        page.unlink()
        old = self.service.change(request)
        self.assertIn("历史", old["warning"])
        self.assertFalse(page.exists())
        self.assertNotIn("artifact", old)
        self.assertTrue(self.data(newer)["isCurrent"])
        self.assertFalse(self.data(item)["isCurrent"])

    def test_input_chain_requires_every_job_and_rejects_cycles(self):
        first = self.stage(**self.job("W-001"))
        basis = f"{first['id']}|{first['rev']}|{first['sha']}|proposed"
        second = self.stage(subject="next", **self.job("W-002", coreBasis=basis))
        self.assertTrue(self.data(second)["sourceCurrent"])
        upstream = self.core.desk.rows["W-001"]
        cycle = f"{second['id']}|{second['rev']}|{second['sha']}|proposed"
        for changes in (dict(staleSource=True), dict(coreBasis=cycle), dict(coreBasis="invalid")):
            with self.subTest(changes=changes), patch.dict(upstream, changes):
                self.assertFalse(self.data(second)["sourceCurrent"])
                with self.assertRaisesRegex(ValueError, "依据已失效"):
                    self.service.change(self.decision(second))
        self.assertFalse(self.folder(second).exists())

    def test_source_is_inherited_and_stale_source_cannot_disappear(self):
        source = self.job("W-001")
        item = self.stage(**source)
        self.service.change(self.decision(item, "return"))
        changed = self.stage(id=item["id"], rev=1)
        self.assertEqual(self.data(changed)["sourceHash"], source["sourceHash"])
        self.core.desk.rows["W-001"]["staleSource"] = True
        with self.assertRaises(gate.Conflict):
            self.stage(id=item["id"], rev=2)
        with self.assertRaises(ValueError):
            self.service.change(self.decision(changed))
        self.assertFalse(self.folder(changed).exists())

    def test_replace_source_requires_confirmed_prior_and_live_new_job(self):
        source = self.job("W-001")
        item = self.stage(**source)
        self.service.change(self.decision(item, "return"))
        self.core.desk.rows["W-001"]["staleSource"] = True
        target = self.job("W-002")
        for transition in (
            target,
            dict(target, replaceSourceHash="f" * 64),
            dict(target, replaceSourceHash=source["sourceHash"], sourceHash="a" * 64),
        ):
            with self.assertRaises(gate.Conflict):
                self.stage(id=item["id"], rev=1, **transition)
        self.core.desk.rows["W-002"]["coreProject"] = "P-" + rid()
        with self.assertRaises(gate.Conflict):
            self.stage(id=item["id"], rev=1, replaceSourceHash=item["sha"], **target)
        self.core.desk.rows["W-002"]["coreProject"] = self.pid
        new = self.stage(id=item["id"], rev=1, replaceSourceHash=source["sourceHash"], **target)
        self.assertEqual(self.data(new)["sourceJob"], "W-002")
        (origin,) = self.data(new)["sourceHistory"]
        self.assertEqual((origin["sourceJob"], origin["sha"]), ("W-001", item["sha"]))
        self.core.desk.rows["W-001"]["staleSource"] = False
        with self.assertRaises(gate.Conflict):
            self.stage(id=item["id"], rev=2, replaceSourceHash=new["sha"], **source)
        self.service.change(self.decision(new))
        self.assertEqual(self.data(new)["sourceHistory"], [origin])

    def test_export_must_match_revision_and_digest_including_readonly_test(self):
        old = self.stage()
        item = self.stage(id=old["id"], rev=1, summary="new")
        for pin in (
            {"sha": item["sha"]},
            {"rev": "2"},
            {"rev": "1", "sha": old["sha"]},
            {"rev": "2", "sha": old["sha"]},
            {"rev": 2, "sha": item["sha"]},
        ):
            with self.assertRaises(gate.Conflict):
                self.service.export(self.pid, item["id"], **pin)
        for pin in ({}, {"rev": "2", "sha": item["sha"]}):
            html, name = self.service.export(self.pid, item["id"], **pin)
            self.assertIn(b"aw-material", html)
            self.assertTrue(name.endswith("-r2.html"))
        fake = dict(id="TEST", rev=1, sha="1" * 64, title="合成只读", state="reference")
        with patch.object(review, "trial", return_value=fake):
            self.service.export("", "TEST", sha=fake["sha"], rev="1")
            with self.assertRaises(gate.Conflict):
                self.service.export("", "TEST", sha="2" * 64, rev="1")
        with self.assertRaises(ValueError):
            self.service.change(self.decision(fake))
        self.assertFalse((self.root / "projects").exists())

    def test_comparison_refuses_wrong_baseline_and_marks_unverified(self):
        first, _, _ = self.publish()
        second = self.stage(baseHash=first["sha"])
        with patch.object(self.service.gate, "view", return_value=[]):
            result = self.data(second)
        self.assertIsNone(result["comparison"])
        self.assertIn("未核实", result["comparisonWarning"])
        self.assertEqual(result["sha"], second["sha"])

    def test_real_comparison_history_and_repeated_archive(self):
        original, _, _ = self.publish()
        shape = material()["geometry"]
        shape["layout"]["bbox"] = [0, 0, 4, 6]
        candidate = self.stage(
            baseHash=original["sha"],
            geometry=shape,
            changes=[dict(name="间距", before=2, after=4, unit="μm", why="合成变更")],
        )
        report = self.data(candidate)["comparison"]
        self.assertEqual(
            (report["baseMajor"], report["baseId"], report["baseSha"]),
            (1, original["id"], original["sha"]),
        )
        self.assertGreater(report["changed"], 0)
        self.assertTrue(report["rows"])
        action = self.decision(candidate)
        result = self.service.change(action)
        self.assertNotIn("warning", result)
        folder = self.folder(candidate)
        snapshot = (folder / "material.json").read_bytes()
        before = (folder / "index.html").read_bytes()
        self.assertEqual(json.loads(snapshot)["comparison"], report)
        self.assertIn(original["sha"].encode(), before)
        self.assertNotIn("warning", self.service.change(action))
        self.assertEqual((folder / "material.json").read_bytes(), snapshot)
        self.assertEqual((folder / "index.html").read_bytes(), before)
        self.assertEqual(self.service.gate.detail(self.pid, candidate["id"])["sha"], candidate["sha"])
        self.assertNotIn("comparison", self.service.gate.detail(self.pid, candidate["id"]))


if __name__ == "__main__":
    unittest.main()
