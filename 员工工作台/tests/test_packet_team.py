"""Offline department collaboration and review holds. Isolated SQLite and a fake model."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jobs
import team

LAYOUT = ["layout", "rd_floorplan", "rd_interconnect"]
DESIGN = ["design", "rd_interface", "rd_budget"]
CUSTOM = "staff_" + "b" * 20
BOUNDARY = "仅限隔离的本部核对，不得扩散"


def signed(data):
    body = {k: v for k, v in data.items() if k != "sha"}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return dict(body, sha=hashlib.sha256(raw).hexdigest())


def task(roster=LAYOUT, revision=1, **changes):
    p = dict(
        schema="aw.department.task.v1",
        domain="1" * 32,
        id=11,
        rev=revision,
        dept="版图" if roster == LAYOUT else "电路",
        worker=roster[0],
        workerRev=4,
        workerName="本部主岗",
        role="核对",
        brief="核对范围",
        title="合成任务",
        goal="核对接口",
        accept="列出依据",
        boundary=BOUNDARY,
        topic=18,
        round=1,
        sourceSeq=7,
        version="V1",
        stamp="test",
        collaborators=[dict(rev=i, id=k) for i, k in enumerate(roster[1:], 2)],
    )
    return signed(dict(p, **changes))


def command(roster=LAYOUT, revision=1, **changes):
    return dict(
        dict(
            action="import",
            project="隔离",
            packet=task(roster, revision),
            confirmed=True,
            collaborate=True,
            scope=roster[:],
            requestId=uuid4().hex,
        ),
        **changes,
    )


class DepartmentTeam(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="aw-packet-team-")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.calls = []
        self.fixes = []
        self.force_workers = None
        self.decision = False
        self.held_phase = None
        self.entered = threading.Event()
        self.release = threading.Event()
        self.addCleanup(self.cleanup)
        self.d = jobs.Desk(self.path, execute=self.fixture, enabled=True)

    def cleanup(self):
        self.release.set()
        self.d.close()
        self.until(lambda: not self.d.active)

    def restart(self):
        self.assertFalse(self.d.active)
        self.d.close()
        self.d = jobs.Desk(self.path, execute=self.fixture, enabled=True)

    def until(self, predicate):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            if predicate():
                return
            time.sleep(0.005)
        self.fail("synthetic fixture did not settle")

    def drain(self):
        def finished():
            self.d.tick()
            with self.d.lock:
                return not self.d.active and not self.d._pending and self.d.select() is None

        self.until(finished)

    def fixture(self, prompt, step, stop, schema):
        info = json.loads(prompt.split("工作包 JSON\n", 1)[1])
        phase = info["phase"]
        self.calls.append((phase, info, schema))
        if phase == self.held_phase:
            self.entered.set()
            if not self.release.wait(5):
                raise RuntimeError("fixture gate timed out")
        if schema is None:
            response = "模拟修订稿" if info.get("最新要求") else "模拟交付"
        elif phase == "plan":
            allowed = schema["properties"]["jobs"]["items"]["properties"]["worker"]["enum"]
            response = dict(
                rationale="按负责项分拆",
                jobs=[
                    dict(worker=k, title=k, goal="核对 " + k, accept="列出核对依据")
                    for k in (self.force_workers or allowed)
                ],
            )
        elif phase == "check":
            n = self.fixes.pop(0) if self.fixes else 0
            corrections = [
                dict(task=k, reason="待修订的明确缺陷 " + k) for k in list(info["输入工作成果"])[:n]
            ]
            response = dict(report="复核意见", fixes=corrections)
        else:
            response = dict(
                deliverable="可读交付",
                needs_decision=self.decision,
                decision="需要选择" if self.decision else "",
                next_step="核查条件",
            )
        return dict(
            text=response if type(response) is str else json.dumps(response, ensure_ascii=False),
            engine="offline",
            proof="synthetic",
        )

    def phases(self, root):
        return {t["phase"]: self.d.detail(t["id"]) for t in self.d.members(self.d.rows[root])}

    def operate(self, card, op, **kwargs):
        return self.d.action(dict(id=card["id"], rev=card["rev"], action=op, requestId=uuid4().hex, **kwargs))

    def export(self, card):
        return self.d.result_packet(card["id"], card["rev"])

    def attached(self, source, worker="layout", goal="后续核对"):
        return self.d.action(
            dict(
                action="create",
                workers=[worker],
                goal=goal,
                project="隔离",
                source=source["id"],
                sourceRev=source["rev"],
                requestId=uuid4().hex,
            )
        )[0]

    def test_default_single_seat_and_original_v1_hash_remain_compatible(self):
        for i, custom in enumerate((False, True, False), 1):
            p = task(revision=i)
            if i < 3:
                p.pop("collaborators")
            if custom:
                p["worker"] = CUSTOM
            old = signed(p)
            key = self.d.action(dict(action="import", packet=old, confirmed=True))[0]
            self.drain()
            card = self.d.detail(key)
            self.assertEqual((card["phase"], card["worker"]), ("manual", "layout"))
            self.assertEqual(self.export(card)["sha"], old["sha"])
        self.assertEqual([kind for kind, _, _ in self.calls], ["manual"] * 3)

    def test_reject_changed_packet_missing_authority_custom_and_cross_department(self):
        old = task()
        old.pop("collaborators")
        changed = task()
        changed["collaborators"][1]["rev"] += 1
        cases = [
            command(packet=signed(old)),
            command(confirmed=False),
            command(scope=[]),
            command(collaborate="true"),
            command(scope=LAYOUT[1:]),
            command(scope=[*LAYOUT, "design"]),
            command(scope=["layout"] * 3),
            command(scope=[*LAYOUT[:2], "design"]),
            command(packet=task(worker=CUSTOM)),
            command(packet=changed),
            command(packet=task(unsupported=1)),
        ]
        for item in (
            dict(id="design", rev=1),
            dict(id="review", rev=1),
            dict(id=CUSTOM, rev=1),
            dict(id="layout", rev=1),
            dict(id="rd_floorplan", rev=1),
            dict(id="rd_interconnect", rev=True),
            dict(id="rd_interconnect", rev=0),
            dict(id="rd_interconnect"),
            dict(id="rd_interconnect", rev=2, other=True),
        ):
            cases.append(command(packet=task(collaborators=[dict(id="rd_floorplan", rev=2), item])))
        for roster in (None, [], [dict(id="rd_floorplan", rev=2)], "all"):
            cases.append(command(packet=task(collaborators=roster)))
        for case in cases:
            with self.assertRaises(ValueError):
                self.d.action(case)
        with patch.dict(team.ROLES["rd_interconnect"], {"active": False}):
            with self.assertRaises(ValueError):
                self.d.action(command())
        self.assertFalse(self.d.rows)
        self.assertFalse(self.calls)

    def test_layout_and_circuit_roles_are_wholly_local_and_result_pins_input_version(self):
        for i, roster in enumerate((LAYOUT, DESIGN), 1):
            cmd = command(roster, revision=i)
            original = deepcopy(cmd["packet"])
            key = self.d.action(cmd)[0]
            cmd["packet"]["collaborators"][0]["rev"] += 1
            cmd["scope"].clear()
            self.drain()
            members = self.d.members(self.d.rows[key])
            phases = self.phases(key)
            self.assertEqual(len(members), 5)
            self.assertEqual([t["worker"] for t in members], [roster[0], *roster[1:], roster[0], roster[0]])
            self.assertEqual(sum("packet" in t for t in members), 1)
            self.assertTrue(all(t["collaborate"] and t["collaborationScope"] == roster for t in members))
            self.assertEqual(phases["plan"]["packet"], original)
            record = next(e for e in phases["plan"]["history"] if e["kind"] == "authorize")
            self.assertEqual(
                (record["scope"], record["packetSHA"], record["callLimit"]), (roster, original["sha"], 8)
            )
            self.assertTrue(all(BOUNDARY in info["原始委派"] for _, info, _ in self.calls[-5:]))
            final = phases["summary"]
            self.assertEqual(final["state"], "done")
            self.assertEqual(final["packet"], original)
            self.assertEqual(len(final["reviewedVersions"]), 3)
            for card in members[:-1]:
                with self.assertRaises(ValueError):
                    self.export(card)
            receipt = self.export(final)
            self.assertEqual(
                set(receipt), {"schema", "id", "rev", "sha", "job", "jobVersion", "result", "resultSHA"}
            )
            self.assertEqual(
                (receipt["schema"], receipt["id"], receipt["rev"], receipt["sha"]),
                ("aw.department.result.v1", 11, i, original["sha"]),
            )
            self.assertEqual((receipt["job"], receipt["jobVersion"]), (final["id"], 1))
            self.assertEqual(receipt["resultSHA"], hashlib.sha256(receipt["result"].encode()).hexdigest())
            self.restart()
            self.assertEqual(self.export(final), receipt)
        self.assertEqual(len(self.calls), 10)

    def test_planner_outside_approved_roster_cannot_create_children(self):
        self.force_workers = ["design", "rd_floorplan"]
        key = self.d.action(command())[0]
        self.drain()
        self.assertEqual(self.d.detail(key)["state"], "failed")
        self.assertEqual(len(self.d.rows), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            self.calls[0][2]["properties"]["jobs"]["items"]["properties"]["worker"]["enum"], LAYOUT[1:]
        )
        self.force_workers = None
        self.operate(self.d.detail(key), "retry")
        with patch.dict(team.ROLES["rd_floorplan"], {"active": False}):
            self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.d.detail(key)["state"], "failed")

    def test_parallel_import_replay_and_same_packet_cannot_duplicate(self):
        cmd = command()
        with ThreadPoolExecutor(max_workers=6) as pool:
            ids = list(pool.map(self.d.action, [cmd] * 12))
        self.assertEqual(len({r[0] for r in ids}), 1)
        with self.assertRaises(ValueError):
            self.d.action(command())
        with self.assertRaises(ValueError):
            self.d.action(dict(cmd, scope=[], collaborate=False))
        self.drain()
        with self.assertRaises(ValueError):
            self.d.action(dict(action="import", packet=cmd["packet"], confirmed=True))
        self.restart()
        self.assertEqual(self.d.action(cmd), ids[0])
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(len(self.d.rows), 5)

    def test_automatic_correction_has_limit_and_clean_review_summarizes(self):
        self.fixes = [2, 0]
        key = self.d.action(command())[0]
        self.drain()
        phases = self.phases(key)
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(phases["check"]["cycles"], 1)
        self.assertFalse(phases["check"]["open_findings"])
        self.assertFalse(phases["check"]["summaryPaused"])
        self.assertEqual(phases["summary"]["state"], "done")
        self.assertEqual(set(phases["check"]["reviewedVersions"].values()), {2})
        self.assertEqual(self.export(phases["summary"])["rev"], 1)

    def test_paused_recheck_never_runs_before_explicit_consent_and_retains_risk(self):
        self.fixes = [2, 1]
        key = self.d.action(command())[0]
        self.drain()
        phase = self.phases(key)
        gate = phase["check"]
        summary = phase["summary"]
        self.assertTrue(gate["summaryPaused"])
        self.assertEqual(len(self.calls), 7)
        self.assertEqual(summary["attempts"], 0)
        self.assertEqual(len(gate["pendingFixes"]), 1)
        self.restart()
        self.drain()
        self.assertEqual(self.phases(key)["check"], gate)
        for action in ("approve", "return", "retry", "continueSummary"):
            with self.assertRaises(ValueError):
                self.operate(gate, action, note="不能替代确认")
        for who in (dict(gate, rev=gate["rev"] - 1), phase["work"], summary):
            with self.assertRaises(ValueError):
                self.operate(who, "continueSummary", confirmed=True)
        self.assertEqual(len(self.calls), 7)
        self.operate(gate, "continueSummary", confirmed=True)
        self.drain()
        self.assertEqual(len(self.calls), 8)
        latest = self.phases(key)
        self.assertFalse(latest["check"]["summaryPaused"])
        self.assertEqual(latest["check"]["history"][-1]["kind"], "continueSummary")
        draft = latest["summary"]
        self.assertEqual(draft["state"], "review")
        self.assertTrue(draft["open_findings"])
        self.assertIn("待修订的明确缺陷", jobs.body(draft))
        self.assertIn("不能作为工程签核", jobs.body(draft))
        with self.assertRaises(ValueError):
            self.export(draft)
        with self.assertRaises(ValueError):
            self.operate(draft, "approve")
        with self.assertRaises(ValueError):
            self.operate(latest["check"], "continueSummary", confirmed=True)
        self.assertEqual(len(self.calls), 8)
        work = self.d.detail(next(iter(draft["pendingFixes"])))
        self.operate(work, "return", note="请按原始要求修订")
        self.drain()
        final = self.phases(key)["summary"]
        self.assertFalse(final["open_findings"])
        self.assertEqual(self.export(final)["jobVersion"], 2)
        self.assertEqual(len(self.calls), 11)

    def test_return_instead_of_continuation_invalidates_consent_and_rechecks_work(self):
        self.fixes = [1, 1, 0]
        key = self.d.action(command())[0]
        self.drain()
        old = self.phases(key)["check"]
        work = self.d.detail(next(iter(old["pendingFixes"])))
        self.operate(work, "return", note="重新修订原交付")
        gate = self.phases(key)["check"]
        self.assertFalse(gate["summaryPaused"])
        with self.assertRaises(ValueError):
            self.operate(old, "continueSummary", confirmed=True)
        self.drain()
        new = self.phases(key)
        self.assertFalse(new["check"]["open_findings"])
        self.assertEqual(new["check"]["reviewedVersions"][work["id"]], 3)
        self.assertEqual(self.export(new["summary"])["jobVersion"], 1)
        self.assertEqual(sum(p == "summary" for p, _, _ in self.calls), 1)

    def test_only_clean_and_current_reviewed_summary_can_return(self):
        self.decision = True
        key = self.d.action(command())[0]
        self.drain()
        card = self.phases(key)["summary"]
        self.assertEqual(card["state"], "review")
        with self.assertRaises(ValueError):
            self.export(card)
        self.operate(card, "approve")
        updated = self.d.detail(card["id"])
        with self.assertRaises(ValueError):
            self.export(card)
        self.assertEqual(self.export(updated)["jobVersion"], 1)
        # Simulate an inconsistent projection without changing the saved ledger.
        with patch.dict(self.d.rows[card["id"]], {"reviewedVersions": {}}):
            with self.assertRaises(ValueError):
                self.export(updated)

    def test_new_packet_retires_whole_group_and_all_copies_atomically(self):
        key = self.d.action(command())[0]
        self.drain()
        cards = self.phases(key)
        final = cards["summary"]
        child = self.attached(final)
        self.drain()
        second = self.attached(self.d.detail(child), worker="rd_interconnect", goal="二次复查")
        self.drain()
        for source in (final, self.d.detail(child)):
            with self.assertRaises(ValueError):
                self.attached(source, "design")
            with self.assertRaises(ValueError):
                self.d.action(
                    dict(
                        action="delegate",
                        source=source["id"],
                        sourceRev=source["rev"],
                        project="隔离",
                        goal="不可转授",
                    )
                )
        cmd = command(revision=2)
        before = self.d.view()
        with closing(sqlite3.connect(self.d.db)) as db:
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.d.action(cmd)
            db.rollback()
        self.assertEqual(before, self.d.view())
        new = self.d.action(cmd)[0]
        for retired in self.d.members(self.d.rows[key]):
            self.assertEqual(retired["supersededBy"], new)
            self.assertFalse(jobs.accepted(retired))
            with self.assertRaises(ValueError):
                self.operate(retired, "return", note="旧卡禁止再发")
        for k in (child, second):
            self.assertEqual(self.d.detail(k)["staleSource"], final["id"])
        with self.assertRaises(ValueError):
            self.export(self.d.detail(final["id"]))
        self.drain()
        self.assertEqual(self.export(self.phases(new)["summary"])["rev"], 2)

    def test_busy_children_prevent_replacement_until_their_calls_end(self):
        self.held_phase = "work"
        key = self.d.action(command())[0]
        self.until(lambda: (self.d.tick(), self.entered.is_set())[1])
        try:
            self.assertEqual(self.d.detail(key)["state"], "done")
            with self.assertRaises(ValueError):
                self.d.action(command(revision=2))
        finally:
            self.release.set()
        self.drain()
        self.assertEqual(self.export(self.phases(key)["summary"])["rev"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
