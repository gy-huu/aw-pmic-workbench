"""Synthetic, in-memory checks for the local materials ZIP. No files extracted."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from knowledge import build_archive
import jobs
import runner

PRIVATE = "omit-private-marker"
LIMIT = 16 * 1024 * 1024


def event(kind, version, body, **more):
    return dict(
        kind=kind,
        version=version,
        text=body,
        by=PRIVATE,
        proof=PRIVATE,
        engine=PRIVATE,
        at="2026-01-02T15:16:17+08:00",
        **more,
    )


def task(k, **overrides):
    data = dict(
        id=k,
        group="W-001",
        project="isolated-project",
        worker="layout",
        title=PRIVATE,
        goal=PRIVATE,
        accept=PRIVATE,
        mission=PRIVATE,
        reference=PRIVATE,
        token=PRIVATE,
        credentials=PRIVATE,
        runkey=PRIVATE,
        attachment=PRIVATE,
        login=PRIVATE,
        live=PRIVATE,
        state="done",
        rev=7,
        packet=dict(
            schema="aw.department.task.v1",
            id=13,
            rev=2,
            topic=4,
            round=1,
            sourceSeq=31,
            title=PRIVATE,
            domain=PRIVATE,
            workerName=PRIVATE,
        ),
        history=[
            event("assign", 0, PRIVATE),
            event("result", 1, "稿一  \r\n单位 µA\n"),
        ],
    )
    data.update(overrides)
    return data


def unpack(rows, k="W-001", rev=7):
    data, name = build_archive(rows, k, rev)
    with ZipFile(BytesIO(data)) as z:
        assert z.testzip() is None
        members = {n: z.read(n) for n in z.namelist()}
    return name, members, json.loads(members["index.json"])


class LocalArchive(unittest.TestCase):
    def setUp(self):
        base = task("W-001")
        child = task(
            "W-002",
            deps=["W-001"],
            rev=14,
            state="approved",
            source="W-001",
            source_version=1,
        )
        child["history"] = [
            event("assign", 0, PRIVATE, source_versions={"W-001": 1}),
            event("result", 1, "第一稿\n"),
            event("question", 1, "提问 A\n"),
            event("answer", 1, "答复 A\n"),
            event("feedback", 1, "缺少反例", from_id="W-001"),
            event("assign", 1, PRIVATE),
            event("result", 2, "次版\r\n增补反例  \n"),
            event("approve", 2, "按本版继续复核"),
        ]
        self.rows = {child["id"]: child, base["id"]: base}

    def test_summary_acceptance_keeps_other_open_review_and_packet_locator(self):
        review = self.rows["W-001"]
        review["open_findings"] = True
        review["packet"]["sha"] = "f1" * 32
        self.rows["W-002"]["packet"]["sha"] = PRIVATE
        _, members, index = unpack(self.rows, "W-002", 14)
        self.assertEqual(index["attention"], ["W-001"])
        self.assertEqual(index["tasks"][0]["evidence"]["packetSHA"], "f1" * 32)
        self.assertNotIn("packetSHA", index["tasks"][1]["evidence"])
        self.assertNotIn(PRIVATE.encode(), b"".join(members.values()))
        self.assertIn("需复核的工作卡　W-001", members["README.txt"].decode())
        self.assertEqual(index["tasks"][1]["acceptanceVersion"], 2)

    def test_order_version_bytes_feedback_and_hash_manifest(self):
        old = deepcopy(self.rows)
        name, members, data = unpack(self.rows)
        self.assertEqual(name, "AW-W-001-r7.zip")
        self.assertTrue(name.isascii())
        self.assertTrue(data["localOnly"])
        self.assertFalse(data["engineeringApproval"])
        self.assertEqual(data["schema"], "aw.staff.archive.v1")
        self.assertEqual([t["id"] for t in data["tasks"]], ["W-001", "W-002"])
        x, y = data["tasks"]
        self.assertEqual(x["validity"], "delivered")
        self.assertEqual(y["validity"], "accepted")
        self.assertEqual(y["usableVersion"], 2)
        self.assertEqual(y["acceptanceVersion"], 2)
        self.assertEqual(y["deps"], ["W-001"])
        self.assertEqual(y["sourceVersion"], 1)
        self.assertEqual(y["events"][0]["inputs"], {"W-001": 1})
        self.assertEqual(y["events"][4]["from"], "W-001")
        self.assertIn("不可外传", members["README.txt"].decode())
        self.assertEqual(
            members["tasks/W-001/v0001.txt"], "稿一  \r\n单位 µA\n".encode()
        )
        self.assertEqual(
            members["tasks/W-002/v0002.txt"], "次版\r\n增补反例  \n".encode()
        )
        self.assertEqual([r["version"] for r in y["versions"]], [1, 2])
        self.assertEqual([r["seq"] for r in y["versions"]], [2, 7])
        checksums = {}
        for line in members["SHA256SUMS.txt"].decode("ascii").splitlines():
            h, f = line.split("  ", 1)
            checksums[f] = h
            self.assertEqual(h, sha256(members[f]).hexdigest())
        self.assertEqual(set(members) - {"SHA256SUMS.txt"}, set(checksums))
        self.assertEqual(
            data["textBytes"],
            sum(len(v) for n, v in members.items() if n.startswith("tasks/")),
        )
        for card in data["tasks"]:
            for record in card["events"] + card["versions"]:
                if "file" in record:
                    self.assertEqual(record["sha256"], checksums[record["file"]])
                    self.assertEqual(record["bytes"], len(members[record["file"]]))
        self.assertEqual(
            [
                members[e["file"]].decode()
                for e in y["events"]
                if e["kind"] in ("feedback", "question", "answer", "approve")
            ],
            ["提问 A\n", "答复 A\n", "缺少反例", "按本版继续复核"],
        )
        self.assertEqual(self.rows, old)
        self.assertEqual(
            build_archive(self.rows, "W-001", 7), build_archive(old, "W-001", 7)
        )

    def test_cross_project_and_group_excluded_even_if_busy(self):
        self.rows["W-003"] = task(
            "W-003",
            project="other",
            state="running",
            history=[event("result", 1, "foreign-output")],
        )
        self.rows["W-004"] = task(
            "W-004",
            group="W-004",
            state="queued",
            history=[event("result", 1, "unrelated-output")],
        )
        t = self.rows["W-002"]
        t.update(deps=["W-001", "W-003", "W-004"], source="W-003")
        t["history"][0]["source_versions"]["W-004"] = 9
        t["history"][4]["from_id"] = "W-003"
        _, members, data = unpack(self.rows, "W-002", 14)
        self.assertEqual([x["id"] for x in data["tasks"]], ["W-001", "W-002"])
        raw = b"\n".join(members.values())
        for label in ("W-003", "W-004", "foreign-output", "unrelated-output"):
            self.assertNotIn(label.encode(), raw)
        self.assertTrue(data["tasks"][1]["externalLinksOmitted"])

    def test_no_group_is_solo_not_a_shared_bucket(self):
        for group in ("", None, "  "):
            for t in self.rows.values():
                t["group"] = group
            self.rows["W-002"]["state"] = "queued"
            _, _, index = unpack(self.rows)
            self.assertEqual([t["id"] for t in index["tasks"]], ["W-001"])

    def test_no_export_of_internal_metadata_or_assignment(self):
        t = self.rows["W-001"]
        t["history"] += [
            event(k, 1, PRIVATE)
            for k in ("retry", "error", "stop", "supersede", "invalidate")
        ]
        t["history"][0]["at"] = PRIVATE
        _, members, data = unpack(self.rows)
        self.assertNotIn(PRIVATE.encode(), b"".join(members.values()))
        self.assertEqual(
            data["tasks"][0]["evidence"],
            dict(id=13, rev=2, topic=4, round=1, sourceSeq=31),
        )
        for name in members:
            self.assertTrue(name.isascii())
            self.assertNotIn("..", name)

    def test_interactive_and_tool_steps_preserve_event_order_without_runtime_details(self):
        kinds = ["choice_question", "choice_answer", "resume", "agent_tool"]
        self.rows["W-001"]["history"][1:1] = [
            event(kind, 0, PRIVATE, customText=PRIVATE) for kind in kinds
        ]
        _, files, data = unpack(self.rows, "W-002", 14)
        record = data["tasks"][0]
        self.assertEqual([e["kind"] for e in record["events"]], ["assign", *kinds, "result"])
        self.assertEqual(record["usableVersion"], 1)
        self.assertNotIn(PRIVATE.encode(), b"".join(files.values()))

    def test_stale_superseded_and_unconfirmed_not_marked_usable(self):
        cases = [
            ({"staleSource": "W-003"}, "stale"),
            ({"supersededBy": "W-004"}, "superseded"),
            ({"open_findings": True}, "unresolved"),
            ({"state": "failed"}, "incomplete"),
            ({"state": "stopped"}, "incomplete"),
            ({"state": "blocked"}, "incomplete"),
            ({"state": "review"}, "review"),
            ({"state": "approved"}, "unconfirmed"),
            ({"state": "failed", "history": []}, "missing"),
        ]
        for update, expect in cases:
            with self.subTest(expect=expect):
                _, _, index = unpack({"W-001": task("W-001", **update)})
                record = index["tasks"][0]
                self.assertEqual(record["validity"], expect)
                self.assertIsNone(record["usableVersion"])

    def test_group_busy_rejected(self):
        for state in ("running", "queued", "waiting"):
            self.rows["W-002"]["state"] = state
            with self.assertRaisesRegex(ValueError, "工作组仍在"):
                build_archive(self.rows, "W-001", 7)

    def test_invalid_or_stale_keys_refused(self):
        for k, r in (
            ("W-001", 6),
            ("W-001", 7.0),
            ("W-001", True),
            ("W-001", "7"),
            ("W-002", 7),
            ("../W-001", 7),
            ("W-404", 7),
            ([], 7),
        ):
            with self.subTest(k=k, r=r), self.assertRaises(ValueError):
                build_archive(self.rows, k, r)
        for malformed in (
            {"id": "../W-002"},
            {"history": "bad"},
            {"rev": None},
            {"state": "garbage"},
        ):
            x = deepcopy(self.rows)
            x["W-002"].update(malformed)
            with self.assertRaises(ValueError):
                build_archive(x, "W-001", 7)

    def test_malformed_history_refused_without_echoing_original(self):
        for record in (
            event("result", 1, PRIVATE),
            event("result", 3, PRIVATE),
            event("feedback", 1, {}),
            event("result", 2, "  "),
            event("question", 1, "\ud800"),
            event("../../bad", 1, PRIVATE),
            None,
        ):
            x = deepcopy(self.rows)
            x["W-001"]["history"].append(record)
            with self.assertRaises(ValueError) as failure:
                build_archive(x, "W-001", 7)
            self.assertNotIn(PRIVATE, str(failure.exception))

    def test_16_mib_is_utf8_aggregate_across_group_and_notes(self):
        x = {
            "W-001": task("W-001", history=[event("result", 1, "x" * (LIMIT - 3))]),
            "W-002": task("W-002", history=[event("result", 1, "日")]),
        }
        _, _, data = unpack(x)
        self.assertEqual(data["textBytes"], LIMIT)
        x["W-002"]["history"].append(event("feedback", 1, "x"))
        with self.assertRaisesRegex(ValueError, "16 MiB"):
            build_archive(x, "W-001", 7)
        x["W-002"]["history"] = [event("result", 1, "中文")]
        with self.assertRaisesRegex(ValueError, "16 MiB"):
            build_archive(x, "W-001", 7)


class CalculationArchive(unittest.TestCase):
    def test_only_per_version_counts_and_frozen_root_digest(self):
        original = "授权交付正文\n~~~aw-calc\n[]\n~~~\n"
        checks = [
            dict(
                status=status,
                label=PRIVATE,
                expression=PRIVATE,
                claimed=PRIVATE,
                computed=PRIVATE,
                unit=PRIVATE,
                message=PRIVATE,
                tolerance=PRIVATE,
            )
            for status in ("pass", "mismatch", "invalid", "pass")
        ]
        item = task(
            "W-001",
            state="approved",
            sourceDigest=sha256(PRIVATE.encode()).hexdigest(),
            frozenExcerpt=PRIVATE,
            evidenceLabel=PRIVATE,
            evidenceVersion=PRIVATE,
            history=[
                event("result", 1, original, checks=checks),
                event("approve", 1, "已接收供复核"),
            ],
        )
        child = task("W-002", sourceDigest="a" * 64)
        rows = {"W-001": item, "W-002": child}
        _, files, index = unpack(rows)
        current = index["tasks"][0]
        self.assertEqual(files["tasks/W-001/v0001.txt"], original.encode())
        self.assertEqual(current["sourceDigest"], item["sourceDigest"])
        self.assertNotIn("sourceDigest", index["tasks"][1])
        self.assertEqual(
            current["versions"][0]["checks"], {"pass": 2, "mismatch": 1, "invalid": 1}
        )
        self.assertTrue(current["numericReview"])
        self.assertEqual(current["validity"], "numeric_review")
        self.assertIsNone(current["usableVersion"])
        self.assertEqual(current["acceptanceVersion"], 1)
        self.assertEqual(index["attention"], ["W-001"])
        self.assertNotIn(PRIVATE.encode(), b"".join(files.values()))
        self.assertIn("无法计算 1", files["README.txt"].decode())
        item["history"].append(event("result", 2, "已修订", checks=[checks[0]]))
        item["state"] = "done"
        item["sourceDigest"] = PRIVATE
        _, files, fixed = unpack(rows)
        next_card = fixed["tasks"][0]
        self.assertFalse(next_card["numericReview"])
        self.assertEqual(next_card["usableVersion"], 2)
        self.assertEqual(next_card["versions"][0]["checks"]["mismatch"], 1)
        self.assertEqual(next_card["versions"][1]["checks"]["pass"], 1)
        self.assertNotIn("sourceDigest", next_card)
        self.assertEqual(fixed["attention"], [])
        self.assertNotIn(PRIVATE.encode(), b"".join(files.values()))

    def test_unknown_check_status_cannot_turn_into_a_pass(self):
        t = task(
            "W-001",
            history=[
                event("result", 1, "合成结论", checks=[None, {}, dict(status=PRIVATE)])
            ],
        )
        _, files, data = unpack({t["id"]: t})
        self.assertEqual(data["tasks"][0]["versions"][0]["checks"]["invalid"], 3)
        self.assertEqual(data["attention"], ["W-001"])
        self.assertNotIn(PRIVATE.encode(), b"".join(files.values()))
        t["history"][0]["checks"] = PRIVATE
        with self.assertRaisesRegex(ValueError, "复算记录"):
            unpack({t["id"]: t})

    def test_retirement_events_alone_prevent_accidental_reuse(self):
        for kind, reason in [
            ("supersede", "superseded"),
            ("invalidate", "stale"),
            ("revoke", "revoked"),
        ]:
            t = task("W-001")
            t["history"].append(event(kind, 1, PRIVATE))
            _, files, index = unpack({"W-001": t})
            record = index["tasks"][0]
            self.assertEqual(record["validity"], reason)
            self.assertIsNone(record["usableVersion"])
            self.assertNotIn(PRIVATE.encode(), b"".join(files.values()))


class DepartmentArchive(unittest.TestCase):
    """Use the real in-process scheduler, packet validator and archive boundary with synthetic outputs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="archive-roles-")
        self.addCleanup(tmp.cleanup)
        blocked = patch.object(
            runner, "run", side_effect=AssertionError("real execution forbidden")
        )
        blocked.start()
        self.addCleanup(blocked.stop)
        self.fixes = []
        self.calls = []
        self.desk = jobs.Desk(Path(tmp.name), execute=self.fake, enabled=True)
        self.addCleanup(self.desk.close)

    def fake(self, prompt, step, stop, schema):
        data = json.loads(prompt.split("工作包 JSON\n", 1)[1])
        phase = data["phase"]
        self.calls.append(phase)
        if phase == "plan":
            result = dict(
                rationale=PRIVATE,
                jobs=[
                    dict(worker=k, title=PRIVATE, goal=PRIVATE, accept=PRIVATE)
                    for k in ("rd_floorplan", "rd_interconnect")
                ],
            )
        elif phase == "work":
            result = "补充执行稿" if data.get("最新要求") else "执行稿"
        elif phase == "check":
            count = self.fixes.pop(0) if self.fixes else 0
            result = dict(
                report="实测复核结论",
                fixes=[
                    dict(task=k, reason="缺口待修订")
                    for k in list(data["输入工作成果"])[:count]
                ],
            )
        else:
            result = dict(
                deliverable="公开汇总稿",
                needs_decision=False,
                decision="",
                next_step="核验本轮成果",
            )
        return dict(
            text=result
            if type(result) is str
            else json.dumps(result, ensure_ascii=False),
            engine=PRIVATE,
            proof=PRIVATE,
        )

    def drain(self):
        until = time.monotonic() + 7
        while time.monotonic() < until:
            self.desk.tick()
            with self.desk.lock:
                if (
                    not self.desk.active
                    and not self.desk._pending
                    and self.desk.select() is None
                ):
                    return
            time.sleep(0.005)
        self.fail("临时调度器未稳定")

    def launch(self, revision=1):
        packet = dict(
            schema="aw.department.task.v1",
            domain="a" * 32,
            id=24,
            rev=revision,
            dept="版图",
            worker="layout",
            workerRev=revision + 2,
            workerName=PRIVATE,
            role=PRIVATE,
            brief=PRIVATE,
            title=PRIVATE,
            goal=PRIVATE,
            accept=PRIVATE,
            boundary=PRIVATE,
            topic=2,
            round=1,
            sourceSeq=3,
            version=PRIVATE,
            stamp=PRIVATE,
            collaborators=[
                dict(id="rd_floorplan", rev=2),
                dict(id="rd_interconnect", rev=revision + 5),
            ],
        )
        raw = json.dumps(
            packet, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
        packet["sha"] = sha256(raw).hexdigest()
        key = self.desk.action(
            dict(
                action="import",
                packet=packet,
                project=PRIVATE,
                confirmed=True,
                collaborate=True,
                scope=["layout", "rd_floorplan", "rd_interconnect"],
            )
        )[0]
        self.drain()
        return key

    def cards(self, key):
        return {t["phase"]: t for t in self.desk.members(self.desk.rows[key])}

    def archive(self, key):
        cards = self.desk.members(self.desk.rows[key])
        root = self.desk.rows[key]
        selected = ",".join(sorted(t["id"] + ":" + str(t["rev"]) for t in cards))
        data, _ = self.desk.archive(key, root["rev"], selected)
        with ZipFile(BytesIO(data)) as z:
            self.assertIsNone(z.testzip())
            files = {n: z.read(n) for n in z.namelist()}
        exported = b"".join(files.values())
        self.assertNotIn(PRIVATE.encode(), exported)
        self.assertNotIn(b"a" * 32, exported)
        self.assertNotIn("本机负责人确认多岗授权".encode(), exported)
        index = json.loads(files["index.json"])
        self.assertFalse(index["engineeringApproval"])
        return files, index, {r["phase"]: r for r in index["tasks"]}

    def test_real_pause_consent_unresolved_draft_and_reverified_correction(self):
        self.fixes = [1, 1, 0]
        key = self.launch()
        first = self.cards(key)
        gate = first["check"]
        self.assertTrue(gate["summaryPaused"])
        self.assertEqual(first["summary"]["state"], "waiting")
        with self.assertRaisesRegex(ValueError, "等待"):
            self.archive(key)
        self.desk.action(
            dict(
                action="continueSummary", id=gate["id"], rev=gate["rev"], confirmed=True
            )
        )
        self.drain()
        files, index, phases = self.archive(key)
        group = index["collaboration"]
        self.assertTrue(group["scopeMatched"])
        self.assertEqual(group["availability"], "unresolved")
        self.assertIsNone(group["usableSummaryVersion"])
        self.assertEqual(group["continuedForVersion"], 2)
        self.assertEqual(
            group["roles"],
            [
                {"id": "layout", "rev": 3},
                {"id": "rd_floorplan", "rev": 2},
                {"id": "rd_interconnect", "rev": 6},
            ],
        )
        events = phases["check"]["events"]
        self.assertTrue(any(e.get("summaryPaused") for e in events))
        self.assertEqual(events[-1]["kind"], "continueSummary")
        self.assertEqual(events[-1]["inputs"], phases["check"]["reviewedVersions"])
        self.assertEqual(events[-1]["summaryId"], phases["summary"]["id"])
        self.assertIn(phases["check"]["id"], index["attention"])
        self.assertIn(phases["summary"]["id"], index["attention"])
        auth = next(e for e in phases["plan"]["events"] if e["kind"] == "authorize")
        self.assertEqual(auth["roleCount"], 3)
        self.assertEqual(auth["callLimit"], 8)
        self.assertNotIn("file", auth)
        version = phases["plan"]["versions"][0]
        self.assertTrue(version["textOmitted"])
        self.assertNotIn("file", version)
        self.assertEqual(version["sha256"], jobs.digest(jobs.body(self.desk.rows[key])))
        self.assertIsNone(phases["plan"]["usableVersion"])
        self.assertIn("实测复核结论".encode(), b"".join(files.values()))
        self.assertIn("公开汇总稿".encode(), b"".join(files.values()))
        self.assertIn("汇总暂停", files["README.txt"].decode())
        target = self.desk.rows[next(iter(gate["pendingFixes"]))]
        self.desk.action(
            dict(action="return", id=target["id"], rev=target["rev"], note="修订并重验")
        )
        self.drain()
        files2, clean, phases2 = self.archive(key)
        self.assertEqual(clean["collaboration"]["availability"], "delivered")
        self.assertEqual(clean["collaboration"]["usableSummaryVersion"], 2)
        self.assertIsNone(clean["collaboration"]["continuedForVersion"])
        self.assertEqual(clean["attention"], [])
        self.assertIn("修订并重验".encode(), b"".join(files2.values()))
        self.assertEqual(phases2["check"]["reviewedVersions"][target["id"]], 3)
        self.assertTrue(
            any(e["kind"] == "continueSummary" for e in phases2["check"]["events"])
        )

    def test_revision_retirement_and_mismatched_authority_never_mark_summary_usable(
        self,
    ):
        key = self.launch()
        final = self.cards(key)["summary"]
        before = deepcopy(self.desk.rows)
        files, first, phases = self.archive(key)
        self.assertEqual(first["collaboration"]["usableSummaryVersion"], 1)
        self.assertEqual(phases["summary"]["workerRev"], 3)
        self.assertEqual(self.desk.rows, before)
        for mutation in (
            "role",
            "inputs",
            "external",
            "authorization",
            "private",
            "calculation",
            "revoke",
        ):
            with self.subTest(mutation=mutation):
                copy = deepcopy(before)
                root = copy[key]
                if mutation == "role":
                    root["packet"]["collaborators"][0]["rev"] += 1
                elif mutation == "inputs":
                    copy[final["id"]]["reviewedVersions"] = {}
                elif mutation == "external":
                    copy[final["id"]]["reviewedVersions"][PRIVATE] = 1
                elif mutation == "authorization":
                    next(e for e in root["history"] if e["kind"] == "authorize")[
                        "scope"
                    ] = [PRIVATE]
                elif mutation == "private":
                    root["packet"]["worker"] = PRIVATE
                elif mutation == "calculation":
                    jobs.current(copy["W-002"])["checks"] = [
                        dict(status="mismatch", message=PRIVATE)
                    ]
                else:
                    root["history"].append(event("revoke", 1, PRIVATE))
                _, saved, idx = unpack(copy, key, root["rev"])
                self.assertIsNone(idx["collaboration"]["usableSummaryVersion"])
                self.assertIsNone(
                    next(r for r in idx["tasks"] if r["id"] == final["id"])[
                        "usableVersion"
                    ]
                )
                self.assertNotIn(PRIVATE.encode(), b"".join(saved.values()))
        new = self.launch(2)
        _, retired, _ = self.archive(key)
        self.assertEqual(retired["collaboration"]["availability"], "superseded")
        self.assertTrue(all(r["usableVersion"] is None for r in retired["tasks"]))
        self.assertNotIn(new, json.dumps(retired))
        _, active, _ = self.archive(new)
        self.assertEqual(active["collaboration"]["availability"], "delivered")
        self.assertEqual(active["collaboration"]["roles"][-1]["rev"], 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
