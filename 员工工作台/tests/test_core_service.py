"""CoreService and real local Desk transactions, using only disposable data and a synthetic executor.

Run from 员工工作台 with py -B -X utf8 tests/test_core_service.py.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_service
from core_store import Conflict
import jobs
import runner
import server


GOAL = "仅处理本项目的隔离意见及证据。"
TASK = "核对 VREF_I 的关断条件"
PRIVATE = "仅限项目乙的数据_SYNTHETIC_B"
DELIVERY = "合成结论：项目内保留假设和适用边界。"
OPINION = "建议先确认 VREF_I 是否受热关断影响，不能仅凭空载波形推断满载。"
RULE = "工作边界仅限合成回归，不能宣称工程签核。"


def pin(card):
    return {k: card[k] for k in ("id", "rev")}


def drawing_key(material):
    return f"{material['id']}|{material['rev']}|{material['sha']}|{material['state']}"


def agent_response(**command):
    return dict(text=json.dumps(command, ensure_ascii=False), engine="synthetic", proof="isolated")


def command(spec, preview, **changes):
    return dict(
        dict(
            action="dispatch",
            spec=deepcopy(spec),
            digest=preview["digest"],
            confirmed=True,
            requestId=str(uuid4()),
        ),
        **changes,
    )


class PrivateMaterial(unittest.TestCase):
    def test_engineering_slashes_and_active_low_pins_are_not_file_paths(self):
        for text in ("1.5A /2.5A", "0.08Ω /0.04Ω", "3.3V\n/1.8V", "精度 ±1.0% /1.5%",
                     "FSW /2.2MHz", "BST\n/BOOT\nPin", "(/RUN 低有效)", "/SYS /DATA /SYSTEM /EXPORT"):
            with self.subTest(text=text):
                self.assertFalse(core_service.core_export._private_material(text))
        for text in ("/etc/passwd", "/home/user/a.scs", "/data/sim/run1", "/boot/vmlinuz",
                     "/opt/pdk/model.lib", "/sys/bus", "/run/user", "/system/apps", "/export/output",
                     "/custom/deck.scs", "/custom/.env", "/lib64", "位置：%2Fboot%2Fgrub"):
            with self.subTest(text=text):
                self.assertTrue(core_service.core_export._private_material(text))


class ServiceFlow(unittest.TestCase):
    def setUp(self):
        s = ExitStack()
        self.addCleanup(s.close)
        self.root = Path(s.enter_context(tempfile.TemporaryDirectory(prefix="aw-core-service-test-")))
        self.model = s.enter_context(
            patch.object(runner, "run", side_effect=AssertionError("external execution"))
        )
        self.available = s.enter_context(
            patch.object(runner, "available", side_effect=AssertionError("CLI check"))
        )
        self.label = s.enter_context(patch.object(runner, "model_label", return_value="offline-fixture"))
        s.enter_context(
            patch.object(
                runner,
                "model_status",
                lambda enabled, warning="": dict(model="offline-fixture", enabled=enabled, warning=warning),
            )
        )
        self.calls = []
        self.delivery = DELIVERY
        self.approval = False
        self.pause = False
        self.raise_model = False
        self.entered = threading.Event()
        self.release = threading.Event()
        self.start()
        s.callback(self.cleanup)
        self.pid = self.project("项目甲", GOAL)

    def start(self):
        self.d = jobs.Desk(self.root / "desk", execute=self.fake, enabled=True, limit=2)
        self.service = core_service.CoreService(self.d, self.root / "knowledge")

    def restart(self, *, recover=True):
        self.assertFalse(self.d.active)
        self.d.close()
        self.start()
        if recover:
            self.service.recover()

    def cleanup(self):
        self.release.set()
        self.d.close()
        self.wait()
        self.model.assert_not_called()
        self.available.assert_not_called()

    def fake(self, prompt, on_event, _stop, schema):
        _, raw = prompt.split("工作包 JSON\n", 1)
        data = json.loads(raw)
        self.calls.append(data)
        if self.pause:
            self.entered.set()
            if not self.release.wait(timeout=6):
                raise RuntimeError("fixture gate timeout")
        if self.raise_model:
            raise RuntimeError("internal fixture error")
        phase = data["phase"]
        if phase == "work":
            result = "合成工作结果 " + data["id"]
        elif phase == "check":
            result = dict(report="已核对本轮引用，仍需工程验证。", fixes=[])
        elif schema is None:
            result = "补充答复，不修改原文。"
        else:
            result = dict(
                deliverable=self.delivery
                + (" 修订稿。" if data.get("最新要求") else "")
                + "\n前提：只核对本轮材料。\n反例：空载不能代表满载。",
                needs_decision=self.approval,
                decision="请确认复验方向" if self.approval else "",
                next_step="补齐试验依据。",
            )
        return dict(
            text=result if type(result) is str else json.dumps(result, ensure_ascii=False),
            proof="isolated",
            engine="synthetic",
        )

    def wait(self):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            with self.d.lock:
                if not self.d.active:
                    return
            time.sleep(0.003)
        self.fail_settle()

    def fail_settle(self):
        raise AssertionError("temporary desk did not settle")

    def drain(self):
        for _ in range(24):
            self.d.tick()
            self.wait()
            with self.d.lock:
                if not self.d._pending and not self.d.select():
                    return
        self.fail_settle()

    def project(self, name, goal):
        return self.service.operate(dict(action="project", requestId=uuid4().hex, name=name, goal=goal))[
            "id"
        ]

    def change(self, action, **extras):
        return self.service.operate(
            dict(dict(action=action, requestId=uuid4().hex, projectId=self.pid), **extras)
        )

    def capture(self, body=OPINION, **extra):
        return self.change(
            "capture",
            **dict(
                dict(body=body, title="合成意见", source="隔离意见 #1", scope="室温空载", tags=["VREF_I"]),
                **extra,
            ),
        )

    def heads(self):
        return self.service.view(self.pid)["cards"]

    def head(self, key):
        return next(c for c in self.heads() if c["id"] == key)

    def drafts(self):
        return [c for c in self.heads() if c["origin"] == "worker" and c["state"] == "draft"]

    def spec(self, flow="technical", **kw):
        return dict(
            dict(projectId=self.pid, flow=flow, task=TASK, accept="标明假设与反例", budget=2800), **kw
        )

    def preview(self, spec):
        return self.service.operate(dict(action="preview", spec=spec))

    def dispatch(self, spec):
        preview = self.preview(spec)
        self.assertFalse(preview["blockers"], preview["blockers"])
        return self.service.operate(command(spec, preview))

    def step(self, ident, op, **kw):
        return self.change(
            "work",
            **dict(
                dict(id=ident, rev=self.d.detail(ident)["rev"], op=op, confirmed=True, note="隔离复核意见"),
                **kw,
            ),
        )

    def test_skill_edits_check_expected_revision_after_request_replay(self):
        operate = self.service.operate
        first = operate(dict(action="saveSkill", name="Loop Review", description="环路复核",
                             body="核对增益", expectedRev=None))["skill"]
        sid = first["id"]
        for rev, edits in enumerate((dict(action="saveSkill", body="核对相位裕度"),
                                     dict(action="toggleSkill", enabled=False),
                                     dict(action="deleteSkill")), 1):
            request = dict(edits, id=sid, expectedRev=rev, requestId=uuid4().hex)
            stamp = self.service.skills.stamp
            for invalid in (rev - 1, rev + 1, True, float(rev), str(rev)):
                with self.subTest(action=edits["action"], expectedRev=invalid):
                    with self.assertRaisesRegex(Conflict, "技能已变更或删除"):
                        operate(dict(request, expectedRev=invalid))
            self.assertEqual(self.service.skills.stamp, stamp)
            result = operate(request)
            self.assertEqual(operate(request), result)
            self.assertEqual(self.service.skills.stamp, stamp + 1)
            if "skill" in result:
                self.assertEqual(result["skill"]["rev"], rev + 1)
        self.assertEqual(self.service.skills.summaries(), [])
        with self.assertRaises(Conflict):
            operate(dict(request, requestId=uuid4().hex))

    def test_skill_save_by_matching_name_checks_target_revision(self):
        operate = self.service.operate
        create = dict(action="saveSkill", name="Loop Review", description="环路复核", body="核对增益")
        with self.assertRaises(Conflict):
            operate(dict(create, expectedRev=1))
        first = operate(create)["skill"]
        edit = dict(create, name="loop-review", body="核对单位", expectedRev=1)
        revised = operate(edit)["skill"]
        self.assertEqual((revised["id"], revised["rev"]), (first["id"], 2))
        with self.assertRaises(Conflict):
            operate(edit)
        with self.assertRaises(Conflict):
            operate(dict(edit, id="S-" + uuid4().hex, expectedRev=2))

    def test_ingest_document_preserves_local_checks_locations_and_drafts(self):
        text = "VREF 1.25 V，工况 TBD"
        parsed = dict(fileName="规格.docx", ext="docx", sha256="a" * 64, pageCount=1,
                      truncated=False, text=text, blocks=[dict(loc="P1", kind="paragraph", text=text)],
                      warnings=[], byteLength=4)
        card = dict(kind="target", title="VREF", body=text, source="规格.docx [P1]", scope="",
                    tags=["VREF"], state="draft", needsCheck=True, checkReason="工况未定")
        baseline = dict(
            fileName=parsed["fileName"], ext="docx", sha256=parsed["sha256"], pageCount=1,
            truncated=False, suggestedProjectName="基准源", goalDraft="[P1] " + text,
            taskDraft="核对 [P1]", acceptDraft="待明确 [P1]", suggestedFlow="technical", suggestedTags=[],
            metrics=[dict(name="VREF", target="1.25 V", condition="TBD", loc="P1",
                          needsCheck=True, checkReason="工况未定")],
            deliverables=[], constraints=[], checkNotes=["[P1] 工况未定", "请复核原件"], candidateCards=[card],
        )
        request = dict(action="ingestDocument", fileName=parsed["fileName"], contentBase64="YWJjZA==",
                       mode="project_spec", existingGoal=GOAL)
        self.d.enabled = False
        capture = core_service.core_capture
        with (
            patch.object(capture, "parse_spec_document", create=True, return_value=parsed) as parse,
            patch.object(capture, "organize_spec_document", create=True, return_value=deepcopy(baseline)) as organize,
            patch.object(self.d, "execute") as model,
        ):
            result = self.service.operate(request)
            parse.assert_called_once_with(request["fileName"], request["contentBase64"])
            organize.assert_called_once_with(parsed, mode="project_spec", existing_goal=GOAL)
            model.assert_not_called()
            self.assertEqual((result["ok"], result["source"], result["engine"]), (True, "template", "本机保守核对规则"))
            self.assertEqual({k: result[k] for k in baseline}, baseline)
            self.d.enabled = True
            organize.return_value["candidateCards"][0]["state"] = "active"
            model.return_value = agent_response(priorityLocs=["P1"])
            enhanced = self.service.operate(request)
            self.assertEqual(enhanced["source"], "ai")
            self.assertIn(baseline["goalDraft"], enhanced["goalDraft"])
            for key in ("metrics", "candidateCards", "checkNotes"):
                self.assertEqual(enhanced[key], baseline[key])
            for reply in (
                agent_response(priorityLocs=["P999"]),
                agent_response(goalDraft="[P999] VREF 12 V", taskDraft="取消核对", acceptDraft="已验证"),
                agent_response(checkNotes=[], candidateCards=[dict(card, state="active")]),
                TimeoutError(),
            ):
                model.side_effect = [reply]
                self.assertEqual(self.service.operate(dict(request, projectId=self.pid)), result)
            self.assertFalse(self.heads())

    def test_ingest_rejects_secrets_in_decoded_blocks_before_model(self):
        secret = "synthetic-secret"
        invite = "AW12@127.0.0.1:1/R-" + "a" * 32 + "/" + "b" * 32
        capture = core_service.core_capture
        with (
            patch.object(capture, "parse_spec_document", create=True) as parse,
            patch.object(capture, "organize_spec_document", create=True) as organize,
            patch.object(self.service.router, "_vault_key", return_value=secret),
            patch.object(self.d, "execute") as model,
        ):
            for value in (secret, invite):
                parse.return_value = dict(text=value, blocks=[dict(kind="paragraph", loc="P1", text=value)])
                with self.assertRaises(ValueError):
                    self.change("ingestDocument", fileName="规格.docx", contentBase64="YWJjZA==")
            self.assertEqual(parse.call_count, 2)
            organize.assert_not_called()
            model.assert_not_called()

    def test_ingest_checks_existing_goal_and_each_synthesized_draft_before_model(self):
        capture = core_service.core_capture
        secret = "api_key=AW_SYNTHETIC_12345678"
        request = dict(action="ingestDocument", projectId=self.pid, fileName="规格.docx", contentBase64="YWJjZA==")
        with (
            patch.object(capture, "parse_spec_document", return_value={"blocks": [{"loc": "P1"}]}),
            patch.object(capture, "organize_spec_document") as organize,
            patch.object(self.d, "execute") as model,
        ):
            with self.assertRaisesRegex(ValueError, "脱敏"):
                self.service.operate(dict(request, existingGoal=secret))
            organize.assert_not_called()
            for key in ("goalDraft", "taskDraft", "acceptDraft"):
                organize.return_value = {key: "[P1] " + secret}
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "脱敏"):
                    self.service.operate(request)
            model.assert_not_called()

    def test_batch_capture_validates_all_rows_and_replays_only_project_drafts(self):
        first = dict(kind="target", title="指标", body="VREF 1.25 V", source="[P1]", tags=["VREF"],
                     state="active", library="personal", shared=True, needsCheck=True, checkReason="工况未定")
        second = dict(kind="question", title="待查", body="工况？", source="[P2]")
        request = dict(action="batchCaptureDrafts", projectId=self.pid, requestId=uuid4().hex, cards=[first, second])
        for bad in (dict(projectId=""), dict(requestId="bad"), dict(cards=[]), dict(cards=[first] * 25),
                    dict(cards=[first, dict(second, body=" ")])):
            with self.subTest(change=bad), self.assertRaises(ValueError):
                self.service.operate(dict(request, **bad))
        self.assertFalse(self.heads())
        result = self.service.operate(request)
        self.assertTrue(result["ok"])
        self.assertEqual(self.service.operate(request), result)
        with self.assertRaises(ValueError):
            self.service.operate(dict(request, cards=[second]))
        self.assertEqual(len(self.heads()), 2)
        self.assertEqual([c["code"] for c in result["created"]], ["K001", "K002"])
        for receipt, expected in zip(result["created"], request["cards"]):
            card = self.head(receipt["id"])
            self.assertEqual(receipt, {k: card[k] for k in ("id", "code", "rev", "title")})
            self.assertEqual((card["library"], card["state"], card["source"]), ("project", "draft", expected["source"]))
            self.assertFalse(card.get("shared"))

    def test_archive_blocks_outstanding_jobs_and_rechecks_under_lock(self):
        self.assertFalse(self.change("previewProjectArchive")["blockers"])
        with patch.object(self.d, "active_project_jobs", side_effect=[[], ["W-123"]]):
            with self.assertRaisesRegex(Conflict, "W-123"):
                self.change("archiveAndDeleteProject", confirmName="项目甲")
        self.dispatch(self.spec())
        tid = next(iter(self.d.rows))
        self.assertIn(tid, self.d.active_project_jobs(self.pid))
        preview = self.change("previewProjectArchive")
        self.assertIn(tid, str(preview["blockers"]))
        with self.assertRaises(ValueError):
            self.change("archiveAndDeleteProject", confirmName="项目甲")
        with self.assertRaises(ValueError):
            self.d.purge_project_jobs(self.pid)
        self.drain()
        for state in ("running", "queued", "waiting", "asking"):
            with patch.dict(self.d.rows[tid], state=state):
                self.assertIn(tid, self.d.active_project_jobs(self.pid))
        for jobs_in_flight in (self.d.active, self.d._pending):
            with patch.dict(jobs_in_flight, {tid: object()}):
                self.assertIn(tid, self.d.active_project_jobs(self.pid))
        self.assertFalse(self.d.active_project_jobs(self.pid))
        self.assertEqual(self.service.state(self.pid)["archiveStats"]["archiveCount"], 0)

    def test_archive_blocks_concurrent_writes_only_for_detached_project(self):
        other = self.project("项目乙", PRIVATE)
        spec = self.spec()
        dispatch = command(spec, self.preview(spec))
        tid = self.service.operate(dispatch)["ids"][-1]
        self.drain()
        entered, release = threading.Event(), threading.Event()

        def detach(pid):
            self.assertEqual(pid, self.pid)
            entered.set()
            self.assertTrue(release.wait(6))
            raise OSError("模拟房间停止失败")

        with (
            patch.object(self.service.collab, "detach_deleted_project", side_effect=detach),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            closing = pool.submit(self.change, "archiveAndDeleteProject", confirmName="项目甲")
            try:
                self.assertTrue(entered.wait(6))
                for action in ("capture", "goal", "batchCaptureDrafts", "restoreArchivedCard",
                               "stage", "decide", "wave", "stageSandbox", "collabHost",
                               "work", "collect", "previewProjectArchive", "archiveAndDeleteProject"):
                    with self.subTest(action=action), self.assertRaisesRegex(Conflict, "正在执行结项归档"):
                        self.change(action)
                for fn, args in (
                    (self.service.preview, (spec,)), (self.service.dispatch, (dispatch,)),
                    (self.service.guard, (self.d.rows[tid],)), (self.service.deep_search, (self.d.rows[tid], [], [])),
                    (self.service.record_decision, (self.pid, {}, "return", OPINION)),
                    (self.service.on_delivery, (tid,)),
                ):
                    with self.subTest(method=fn.__name__), self.assertRaisesRegex(Conflict, "正在执行结项归档"):
                        fn(*args)
                self.assertTrue(self.capture(projectId=other)["ok"])
            finally:
                release.set()
            with self.assertRaisesRegex(OSError, "模拟房间停止失败"):
                closing.result(timeout=6)
        self.assertNotIn(self.pid, self.service._closing_projects)
        self.assertTrue(self.capture()["ok"])

    def test_archive_recovers_durable_review_notes_before_preview_and_direct_close(self):
        def decide(subject, decision, note):
            item = self.change("stage", proposal=dict(subject=subject, title="基准电路", summary="偏置"))
            self.service.reviews.gate.decide(self.pid, item["id"], item["rev"], item["sha"],
                                             decision, note, uuid4().hex)

        decide("VREF", "return", "复核低温启动")
        self.assertFalse(self.drafts())
        preview = self.change("previewProjectArchive")
        self.assertEqual(preview["cards"][0]["excerpt"], "复核低温启动")
        self.assertEqual(self.change("previewProjectArchive")["previewDigest"], preview["previewDigest"])
        self.assertEqual(len(self.drafts()), 1)
        decide("VBIAS", "approve", "本版偏置已核对")
        with patch.object(self.service.store, "candidate", side_effect=ValueError("模拟补录失败")):
            for action in ("previewProjectArchive", "archiveAndDeleteProject"):
                with self.assertRaisesRegex(ValueError, "模拟补录失败"):
                    self.change(action, confirmName="项目甲")
        with patch.object(self.service.store, "candidate", return_value={"ok": True}):
            with self.assertRaisesRegex(Conflict, "尚未生成知识草稿"):
                self.change("archiveAndDeleteProject", confirmName="项目甲")
        self.assertTrue(self.service.store.has_project(self.pid))
        receipt = self.change("archiveAndDeleteProject", confirmName="项目甲")
        cards = self.service.get_archive(receipt["archiveId"])["cards"]
        self.assertCountEqual([c["body"] for c in cards], ["复核低温启动", "本版偏置已核对"])
        self.assertTrue(all(c["kind"] == "decision" and c["state"] == "draft" for c in cards))

    def test_close_during_approved_drawing_publication_keeps_feedback_exactly_once(self):
        reviews = self.service.reviews
        item = self.change("stage", proposal=dict(subject="偏置", title="基准", summary="本版"))
        entered, release = threading.Event(), threading.Event()
        publish = reviews._publish

        def delayed_publish(saved):
            entered.set()
            self.assertTrue(release.wait(6))
            return publish(saved)

        with patch.object(reviews, "_publish", side_effect=delayed_publish), ThreadPoolExecutor(1) as pool:
            approval = pool.submit(self.change, "decide", **pin(item), sha=item["sha"],
                                   decision="approve", confirmed=True, ackUnknown=True, note=OPINION)
            try:
                self.assertTrue(entered.wait(6))
                self.assertFalse(self.drafts())
                receipt = self.change("archiveAndDeleteProject", confirmName="项目甲")
            finally:
                release.set()
            self.assertTrue(approval.result(timeout=6)["ok"])
        card, = self.service.get_archive(receipt["archiveId"])["cards"]
        self.assertEqual((card["body"], card["state"]), (OPINION, "draft"))
        self.assertFalse((reviews.root / "projects" / self.pid).exists())

    def test_archive_digest_rechecked_after_detach_and_room_restored_before_unfreezing(self):
        preview = self.change("previewProjectArchive")
        close = dict(action="archiveAndDeleteProject", projectId=self.pid, confirmName="项目甲",
                     requestId=uuid4().hex, previewDigest=preview["previewDigest"])

        def update_outside_service(pid):
            # Simulate another writer changing only the drawing count while the listener exits.
            self.service.reviews.gate.stage(pid, dict(subject="VREF", title="偏置", summary="核实"), uuid4().hex)
            return True

        def resume(pid, paused):
            self.assertTrue(paused)
            with self.assertRaisesRegex(Conflict, "正在执行结项归档"):
                self.capture(projectId=pid)

        with (
            patch.object(self.service.collab, "detach_deleted_project", side_effect=update_outside_service),
            patch.object(self.service.collab, "resume_project", side_effect=resume) as restore,
            self.assertRaisesRegex(Conflict, "重新打开结项预览"),
        ):
            self.service.operate(close)
        restore.assert_called_once_with(self.pid, True)
        self.assertTrue(self.service.store.has_project(self.pid))
        current = self.change("previewProjectArchive")
        self.assertNotEqual(preview["previewDigest"], current["previewDigest"])
        close["previewDigest"] = current["previewDigest"]
        receipt = self.service.operate(close)
        self.assertEqual(self.service.operate(close), receipt)
        self.assertNotIn(self.pid, self.service._closing_projects)

    def test_archive_checks_real_room_members_before_detaching_and_removing_room(self):
        collab = self.service.collab
        api = core_service.core_collab
        host, peer = "M-" + uuid4().hex, "M-" + uuid4().hex
        seats = {host: api._member(host, "负责人", ["circuit"], self.pid, True),
                 peer: api._member(peer, "同事", ["layout"], self.pid)}
        with self.service.store._open(write=True) as db:
            api._schema(db)
            api._insert_room(db, self.pid, "R-" + uuid4().hex, host, host, "127.0.0.1", 0, seats)
            room = api._room(db, self.pid)
        # Use the real roster, outbox and runtime without opening a listener.
        rt = collab.rooms[self.pid] = api._Runtime(room)
        with self.service.store._open(write=True) as db:
            db.execute("INSERT INTO collab_outbox VALUES(?,?,?,?,?)", (self.pid, uuid4().hex, "{}", "pending", 0))
        self.assertIn("同步", str(collab.project_delete_blockers(self.pid)))
        for member, message in ((peer, "退出团队"), (host, "仍有其他在席成员")):
            with self.service.store._open(write=True) as db:
                db.execute("UPDATE collab_rooms SET member=? WHERE project=?", (member, self.pid))
            rt.is_host = member == host
            self.assertIn(message, str(self.change("previewProjectArchive")["blockers"]))
            with self.assertRaises(ValueError):
                self.change("archiveAndDeleteProject", confirmName="项目甲")
            self.assertFalse(rt.stop.is_set())
        with self.service.store._open(write=True) as db:
            db.execute("UPDATE collab_rooms SET roster=? WHERE project=?", (json.dumps({host: seats[host]}), self.pid))
        with self.assertRaisesRegex(ValueError, "确认项目名称"):
            self.change("archiveAndDeleteProject", confirmName="项目乙")
        self.assertFalse(rt.stop.is_set())
        self.assertFalse(self.change("previewProjectArchive")["blockers"])
        collab.keys.put(room["room"], peer, b"x" * 32)
        self.assertEqual(self.change("archiveAndDeleteProject", confirmName="项目甲")["nextProjectId"], "")
        self.assertFalse(collab.keys.known(room["room"], peer))
        self.assertTrue(rt.stop.is_set() and rt._finished)
        self.assertNotIn(self.pid, collab.rooms)
        with self.service.store._open() as db:
            for table in ("collab_goals", "collab_outbox", "collab_rooms"):
                self.assertFalse(db.execute(f"SELECT 1 FROM {table} WHERE project=?", (self.pid,)).fetchone())

    def test_archive_survives_temporary_key_cleanup_failure_and_retries_on_replay(self):
        request = dict(action="archiveAndDeleteProject", projectId=self.pid, confirmName="项目甲",
                       requestId=uuid4().hex)
        with patch.object(self.service.collab, "prune_orphan_keys", side_effect=[OSError("busy"), None]) as prune:
            with self.assertLogs(core_service.LOG, level="WARNING"):
                receipt = self.service.operate(request)
            self.assertFalse(self.service.store.has_project(self.pid))
            self.assertEqual(self.service.operate(request)["archiveId"], receipt["archiveId"])
            self.assertEqual(prune.call_count, 2)

    def test_archive_preserves_live_work_staleness_and_never_promotes_it(self):
        proposal = dict(subject="VREF", title="候选方案", summary="原偏置")
        material = self.change("stage", proposal=proposal)
        self.dispatch(self.spec(basis=drawing_key(material)))
        self.drain()
        old = self.change("activate", **pin(self.drafts()[0]), reason="原版本已核实")
        self.change("stage", proposal=dict(proposal, **pin(material), summary="新版偏置"))
        self.assertTrue(self.head(old["id"])["stale"])
        preview = self.change("previewProjectArchive")
        self.assertEqual((preview["runCount"], preview["drawingCount"]), (1, 1))
        self.assertEqual(len(preview["categories"]), 6)
        self.assertTrue(preview["summaryDraft"])
        receipt = self.change("archiveAndDeleteProject", confirmName="项目甲", promotePersonalIds=[old["id"]],
                              categoryOverrides={old["id"]: "rules"})
        self.assertEqual(receipt["promotedCount"], 0)
        for snapshot in (preview, self.service.get_archive(receipt["archiveId"])):
            card = next(c for c in snapshot["cards"] if c["id"] == old["id"])
            self.assertTrue(card["stale"])
            self.assertEqual(card["tier"], "needs_recheck")
            self.assertFalse(card["canPromotePersonal"])

    def test_archive_purges_only_project_reviews_scratch_and_jobs_across_restart(self):
        other = self.project("项目乙", PRIVATE)
        personal = self.capture("只供本人保留", library="personal", state="active")
        self.assertEqual(personal["code"], "M001")
        reviews = self.service.reviews
        gate = reviews.gate

        def prepare(pid):
            proposal = dict(subject="VREF", title="系统检查", summary="核对工作范围")
            item = self.change("stage", projectId=pid, proposal=proposal)
            approved = self.change("decide", projectId=pid, **pin(item), sha=item["sha"],
                                   decision="approve", confirmed=True, ackUnknown=True, note="确认")
            self.change("stage", projectId=pid, proposal=dict(proposal, subject="偏置"))
            gate.stage_sandbox(pid, dict(proposal, domain="circuit"), uuid4().hex)
            upload = self.change("wave", projectId=pid, text="time [us],vout [V]\n0,1\n1,2\n")
            wave = reviews.root / "scratch" / upload["receipt"]["id"] / "waveform.json"
            page = reviews.root / approved["artifact"]
            self.assertTrue(page.is_file() and wave.is_file())
            run = self.dispatch(self.spec(projectId=pid))
            self.drain()
            return page, wave, run

        page, wave, run = prepare(self.pid)
        other_page, other_wave, other_run = prepare(other)
        stage, other_stage = uuid4().hex[:24], uuid4().hex[:24]
        self.d._stage(stage, run["ids"][0], {})
        self.d._stage(other_stage, other_run["ids"][0], {})
        remaining = self.service.view(other)
        self.service.failures[self.pid] = {run["ids"][-1]: "临时提示"}
        before, cursor = self.d.version, self.d.feed()[0]
        request = dict(action="archiveAndDeleteProject", projectId=self.pid, confirmName="项目甲",
                       requestId=uuid4().hex)
        receipt = self.service.operate(request)
        self.assertEqual(receipt["nextProjectId"], other)
        self.assertEqual(self.service.operate(request), receipt)
        self.assertNotIn(self.pid, self.service.failures)
        self.assertFalse(page.parent.parent.exists())
        self.assertFalse(wave.exists())
        self.assertTrue(other_page.is_file() and other_wave.is_file())
        self.assertFalse((self.d.pending_dir / (stage + ".json")).exists())
        self.assertTrue((self.d.pending_dir / (other_stage + ".json")).is_file())
        self.assertGreater(self.d.version, before)
        self.assertFalse(self.d.core_runs(self.pid))
        feed = json.loads(self.d.feed(cursor)[1])
        self.assertTrue(feed["full"])
        self.assertEqual({t["id"] for t in feed["tasks"]}, set(other_run["ids"]))
        with gate._open(write=True) as db:
            for table in ("candidates", "accepted", "feedback", "design_seats", "sandbox_sketches"):
                self.assertEqual({r[0] for r in db.execute(f"SELECT project FROM {table}")}, {other}, table)
            for table in ("accepted", "feedback"):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append only"):
                    db.execute(f"DELETE FROM {table}")
        self.restart()
        self.assertEqual(set(self.d.rows), set(other_run["ids"]))
        self.assertEqual(self.service.operate(request), receipt)
        self.assertEqual(self.service.view(other)["cards"], remaining["cards"])
        self.assertEqual([p["id"] for p in self.service.state()["projects"]], [other])
        self.assertEqual(self.service.state()["archiveStats"]["archiveCount"], 1)

    def test_archive_retry_completes_interrupted_cleanup_once(self):
        self.dispatch(self.spec())
        self.drain()
        request = dict(action="archiveAndDeleteProject", projectId=self.pid, confirmName="项目甲",
                       requestId=uuid4().hex)
        with patch.object(self.service.reviews, "delete_project", side_effect=ValueError("临时占用")):
            with self.assertRaisesRegex(ValueError, "临时占用"):
                self.service.operate(request)
        self.assertTrue(self.d.core_runs(self.pid))
        archive, = self.service.list_archives()["archives"]
        self.assertEqual(self.service.operate(request)["archiveId"], archive["archiveId"])
        self.assertFalse(self.d.core_runs(self.pid))
        self.assertEqual(self.service.state()["archiveStats"]["archiveCount"], 1)
        with self.service.store._open(write=True) as db:
            self.service.store.receive_goal(db, self.pid, "项目甲", "重新加入", "团队重新同步")
        with patch.object(self.service.reviews, "delete_project") as purge:
            self.assertEqual(self.service.operate(request)["archiveId"], archive["archiveId"])
            purge.assert_not_called()
        self.assertEqual(self.service.view(self.pid)["project"]["goal"], "重新加入")

    def test_recover_completes_partial_archive_without_republishing_or_purging_active_projects(self):
        other = self.project("项目乙", PRIVATE)
        proposal = dict(subject="VREF", title="偏置", summary="验证条件")
        item = self.change("stage", proposal=proposal)
        kept = self.change("stage", proposal=proposal, projectId=other)
        approved = self.change("decide", **pin(item), sha=item["sha"], decision="approve",
                               confirmed=True, ackUnknown=True, note="记录条件")
        page = self.service.reviews.root / approved["artifact"]
        self.dispatch(self.spec())
        other_run = self.dispatch(self.spec(projectId=other))
        self.drain()
        with patch.object(self.service.reviews, "delete_project", side_effect=OSError("中断")):
            with self.assertRaisesRegex(OSError, "中断"):
                self.change("archiveAndDeleteProject", confirmName="项目甲")
        page.unlink()
        self.restart(recover=False)
        self.assertFalse(page.exists())
        self.assertTrue(self.service.reviews.gate.view(self.pid))
        self.assertTrue(self.d.core_runs(self.pid))
        # Simulate a stale list from the store to exercise the service's second active-project check.
        with (
            patch.object(self.service.store, "archived_project_ids", create=True, return_value={self.pid, other}),
            patch.object(self.service.collab, "prune_orphan_keys") as prune,
        ):
            self.service.recover()
            self.service.recover()
            self.assertEqual(prune.call_count, 2)
        self.assertFalse(page.exists())
        self.assertFalse(self.service.reviews.gate.view(self.pid))
        self.assertEqual(set(self.d.rows), set(other_run["ids"]))
        self.assertEqual(self.service.reviews.gate.view(other)[0]["id"], kept["id"])
        self.assertEqual(self.service.store.archive_summary()["archiveCount"], 1)

    def test_cleanup_continues_after_locked_published_file_and_stage(self):
        item = self.change("stage", proposal=dict(subject="偏置", title="基准", summary="调整"))
        approved = self.change("decide", **pin(item), sha=item["sha"], decision="approve",
                               confirmed=True, ackUnknown=True, note="保留")
        page = self.service.reviews.root / approved["artifact"]
        material = page.with_name("material.json")
        tid = self.dispatch(self.spec())["ids"][0]
        self.drain()
        stages = []
        for key in ("a" * 24, "b" * 24):
            self.d._stage(key, tid, {})
            stages.append(self.d.pending_dir / (key + ".json"))
        self.assertTrue(all(p.is_file() for p in (page, material, *stages)))
        unlink = Path.unlink

        def busy(path, *args, **kwargs):
            if path in (page, stages[0]):
                raise PermissionError("文件正被占用")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", busy), self.assertLogs(level="WARNING"):
            self.change("archiveAndDeleteProject", confirmName="项目甲")
        self.assertTrue(page.exists() and stages[0].exists())
        self.assertFalse(material.exists() or stages[1].exists())
        self.assertFalse(self.d.core_runs(self.pid))

    def test_archive_reads_export_lock_restore_guard_and_poll_cursor(self):
        other = self.project("项目乙", PRIVATE)
        secret = "synthetic-secret"
        item = self.capture(secret, state="active", kind="rule")
        state = self.service.state(other)
        self.assertIsNone(self.service.state(other, state["cursor"]))
        with patch.object(self.service.store, "archive_summary", return_value=dict(
            state["archiveStats"], archivedCardCount=9
        )):
            self.assertIsNotNone(self.service.state(other, state["cursor"]))
        result = self.change("archiveAndDeleteProject", confirmName="项目甲")
        aid = result["archiveId"]
        exports = threading.Lock()
        request = SimpleNamespace(server=SimpleNamespace(core=lambda: self.service, exports=exports),
                                  reply=lambda *args: args)

        def get(query):
            request.path = "/api/core?read=" + query
            return server.Http.core_api(request)

        status, listing = get("archives&q=synthetic&category=rules&tier=verified")
        self.assertEqual(status, 200)
        self.assertEqual([a["archiveId"] for a in listing["archives"]], [aid])
        self.assertFalse(get("archives&category=targets")[1]["archives"])
        self.assertTrue(get("archive&id=" + aid)[1]["diskVerified"])
        with exports:
            self.assertEqual(get("archiveExport&id=" + aid)[0], 429)
        status, blob, mime, name = get("archiveExport&id=" + aid)
        self.assertEqual((status, mime, name.endswith(".zip"), exports.locked()), (200, "application/zip", True, False))
        with ZipFile(BytesIO(blob)) as z:
            self.assertEqual(json.loads(z.read("archive_manifest.json"))["archiveId"], aid)
        restore = dict(action="restoreArchivedCard", archiveId=aid, cardId=item["id"], library="project",
                       projectId=other, requestId=uuid4().hex)
        with patch.object(self.service.router, "_vault_key", return_value=secret):
            with self.assertRaises(ValueError):
                self.service.operate(restore)
        self.assertFalse(self.service.view(other)["cards"])
        restored = self.service.operate(restore)
        self.assertEqual(self.service.operate(restore), restored)
        card, = self.service.view(other)["cards"]
        self.assertEqual((card["id"], card["state"], card["refs"]), (restored["id"], "draft", []))
        self.assertIn(aid[:10], card["source"])

    def test_batch_audit_and_adoption_require_pmic_mode(self):
        draft = self.capture("输入电容靠近电源引脚。")
        with self.assertRaisesRegex(ValueError, "仅 PMIC"):
            self.service.operate(dict(action="batchAnalyzeKnowledge", projectId=self.pid,
                                      pmicModule="memory", cardIds=[draft["id"]]))
        with self.assertRaisesRegex(ValueError, "仅 PMIC"):
            self.change("batchAdoptCards", pmicModule="memory", items=[pin(draft)])
        self.assertEqual(self.head(draft["id"])["state"], "draft")

    def test_batch_memory_audit_isolates_libraries_and_never_routes_personal_cards(self):
        self.service.pmic_only = True
        current = self.capture("VREF 稳态 1.20 V", state="active")
        self.capture("VREF 稳态 1.15 V", state="active", kind="target")
        project = self.capture("VREF 稳态 1.25 V")
        personal = self.capture("VREF 稳态 1.25 V", library="personal")
        other = self.capture("VREF 稳态 1.30 V", library="personal")
        request = dict(action="batchAnalyzeKnowledge", projectId=self.pid, pmicModule="memory")
        before = self.service.view(self.pid)
        with patch.object(self.service, "_advisory_profile", return_value=None):
            result = self.service.operate(dict(request, cardIds=[project["id"]]))
        self.assertEqual([c["id"] for c in result["items"][0]["conflicts"]], [current["id"]])
        with patch.object(self.service, "_advisory_profile") as profile, \
                patch.object(self.service, "_advisory_json") as advisory, \
                patch.object(self.service.router, "run") as route, patch.object(self.d, "execute") as execute:
            result = self.service.operate(dict(request, library="personal", cardIds=[personal["id"], other["id"]]))
            for mock in (profile, advisory, route, execute):
                mock.assert_not_called()
        self.assertEqual((result["source"], result["engine"]), ("template", "本机工程规则"))
        first, second = result["items"]
        self.assertEqual((first["verdict"], second["verdict"]), ("clean", "conflict"))
        self.assertEqual(second["conflicts"][0]["id"], personal["id"])
        self.assertNotIn(first["suggestedKind"], ("target", "question"))
        self.assertEqual(self.service.view(self.pid), before)

    def test_batch_adopt_preserves_spec_partition_and_replays_after_restart(self):
        self.service.pmic_only = True
        boundary = self.capture("禁止短接采样端。", kind="rule", tags=["规格基线", "采样"])
        target = self.capture("VREF 稳态 1.25 V", kind="target", tags=["基准"])
        items = [dict(pin(c), applySuggested=True, suggestedKind=kind, suggestedTags=["复核", "复核"])
                 for c, kind in ((target, "target"), (boundary, "rule"))]
        request = dict(action="batchAdoptCards", projectId=self.pid, pmicModule="specs",
                       requestId=str(uuid4()), items=items, reason="按原文核实边界和指标")
        result = self.service.operate(request)
        expected = [dict(id=c["id"], code=c["code"], rev=2, kind=kind, state="active", library="project")
                    for c, kind in ((target, "target"), (boundary, "rule"))]
        self.assertEqual(result, dict(ok=True, projectId=self.pid, adoptedCount=2, adopted=expected))
        for card, tag in ((target, "基准"), (boundary, "采样")):
            head = self.head(card["id"])
            self.assertEqual(head["tags"], ["规格基线", tag, "复核"])
            self.assertTrue(core_service._is_pmic_spec_card(head))
            self.assertEqual(head["reason"], request["reason"])
        self.restart()
        self.service.pmic_only = True
        self.assertEqual(self.service.operate(request), result)
        with self.assertRaises(Conflict):
            self.service.operate(dict(request, reason="不同的请求内容"))
        self.assertEqual([card["rev"] for card in self.heads()], [2, 2])

    def test_batch_memory_advice_to_adoption_uses_one_project_only_packet(self):
        self.service.pmic_only = True
        self.capture("本人私有记录", library="personal", state="active")
        draft = self.capture("使能端增加去抖。", source="图纸第十页")
        reply = dict(id=draft["id"], suggestedKind="target", suggestedTags=["文档导入", "EN", "EN"],
                     summary="使能端设计准则", needsDetail=False, question="")
        with patch.object(self.d, "execute", return_value=agent_response(items=[reply])) as model:
            audit = self.service.operate(dict(action="batchAnalyzeKnowledge", projectId=self.pid,
                                              pmicModule="memory", cardIds=[draft["id"]]))
            self.assertEqual(audit["source"], "ai")
            row, = audit["items"]
            self.assertTrue(row["adoptable"])
            self.assertEqual((row["suggestedKind"], row["suggestedTags"]), ("rule", ["EN"]))
            entry = dict(pin(row), applySuggested=True, suggestedKind=row["suggestedKind"],
                         suggestedTags=row["suggestedTags"])
            result = self.change("batchAdoptCards", pmicModule="memory", items=[entry])
            model.assert_called_once()
            prompt = model.call_args.args[0]
            self.assertIn("使能端增加去抖", prompt)
            self.assertNotIn("本人私有记录", prompt)
        self.assertEqual(result["adopted"][0]["kind"], "rule")
        self.assertEqual(self.head(draft["id"])["tags"], ["VREF_I", "EN"])

    def test_batch_adopt_memory_restricts_suggestions_and_strips_spec_markers(self):
        self.service.pmic_only = True
        for library in ("project", "personal"):
            with self.subTest(library=library):
                draft = self.capture("上电前检查采样端。", library=library)
                item = dict(pin(draft), applySuggested=True, suggestedKind="rule",
                            suggestedTags=["规格基线", "文档导入", "上电", "VREF_I"])
                for kind in ("target", "question"):
                    with self.assertRaises(ValueError):
                        self.change("batchAdoptCards", pmicModule="memory", library=library,
                                    items=[dict(item, suggestedKind=kind)])
                self.change("batchAdoptCards", pmicModule="memory", library=library, items=[item])
                head = self.head(draft["id"])
                self.assertEqual((head["kind"], head["tags"], head["state"]), ("rule", ["VREF_I", "上电"], "active"))
                self.assertFalse(core_service._is_pmic_spec_card(head))

    def test_batch_adopt_rolls_back_revisions_and_receipts_on_late_failure(self):
        self.service.pmic_only = True
        active = self.capture("VREF 稳态 1.20 V", state="active")
        first = self.capture("过冲 ≤ 50 V")
        against_active = self.capture("VREF 稳态 1.25 V")
        against_first = self.capture("过冲 52.4 V")
        uncertain = self.capture("启动门限是否需要迟滞？")
        revised = self.change("revise", **pin(uncertain), title="启动迟滞", reason="补充标题")
        before = self.service.view(self.pid)
        with self.service.store._open() as db:
            receipts = db.execute("SELECT count(*) FROM requests").fetchone()[0]
        for last, error, message in (
            (pin(against_active), ValueError, active["code"]),
            (pin(against_first), ValueError, first["code"]),
            (pin(uncertain), Conflict, "已有更新"),
            (pin(revised), ValueError, ".+"),
        ):
            with self.subTest(last=last):
                with self.assertRaisesRegex(error, message):
                    self.change("batchAdoptCards", pmicModule="memory", items=[pin(first), last])
                self.assertEqual(self.service.view(self.pid), before)
                with self.service.store._open() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM requests").fetchone()[0], receipts)

    def test_batch_adopt_rejects_invalid_items_or_partitions(self):
        self.service.pmic_only = True
        draft = self.capture("输入电容靠近电源引脚。")
        question = self.capture("模式选择", kind="question")
        item = pin(draft)
        request = dict(action="batchAdoptCards", projectId=self.pid, pmicModule="memory",
                       items=[item], requestId=uuid4().hex)
        before = self.service.view(self.pid)
        for bad in (dict(items=[]), dict(items=[item] * 2), dict(items=[None]), dict(items=[dict(item, rev=True)]),
                    dict(items=[dict(item, applySuggested=1)]), dict(items=[dict(item, body="改写")]),
                    dict(confirmConflict=True), dict(library="personal"), dict(pmicModule="specs"),
                    dict(pmicModule="specs", items=[pin(question)]),
                    dict(pmicModule="specs", items=[pin(question)], library="personal")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.service.operate(dict(request, **bad))
        self.assertEqual(self.service.view(self.pid), before)

    def test_batch_stale_refs_and_worker_source_are_rechecked_at_adoption(self):
        self.service.pmic_only = True
        source = self.capture("原始依据", state="active")
        child = self.capture("依赖原始依据", refs=[pin(source)], state="active")
        self.change("revise", **pin(source), body="新版依据", reason="工况变化")
        missing, worker = [
            self.service.store.candidate(dict(requestId=uuid4().hex, projectId=self.pid, body="输出端并联电容。",
                                              source=locator, sourceKey="job|" + uuid4().hex))
            for locator in ("", "手册第 9 页")
        ]
        self.assertTrue(all(self.head(c["id"])["stale"] for c in (child, missing, worker)))
        with patch.object(self.service, "_advisory_profile", return_value=None):
            result = self.service.operate(dict(action="batchAnalyzeKnowledge", projectId=self.pid, pmicModule="memory",
                                               cardIds=[child["id"], missing["id"], worker["id"]]))
        self.assertEqual([r["verdict"] for r in result["items"]], ["needs_detail", "needs_detail", "clean"])
        for blocked, error in ((child, Conflict), (missing, ValueError)):
            with self.assertRaises(error):
                self.change("batchAdoptCards", pmicModule="memory", items=[pin(worker), pin(blocked)])
            self.assertTrue(self.head(worker["id"])["stale"])
        self.change("batchAdoptCards", pmicModule="memory", items=[pin(worker)])
        head = self.head(worker["id"])
        self.assertEqual((head["state"], head["stale"], head["revalidatedRev"]), ("active", False, 2))

    def test_batch_adopt_checks_team_seat_after_retry_receipt_without_listener(self):
        self.service.pmic_only = True
        draft = self.capture("按室温空载复核。")
        request = dict(action="batchAdoptCards", projectId=self.pid, pmicModule="memory",
                       items=[pin(draft)], requestId=uuid4().hex)
        collab = core_service.core_collab
        host, member = "M-" + uuid4().hex, "M-" + uuid4().hex
        roster = {host: collab._member(host, "负责人", ["architecture"], self.pid, host=True),
                  member: collab._member(member, "电路设计", ["circuit"], self.pid)}
        with self.service.store._open(write=True) as db:
            collab._schema(db)
            collab._insert_room(db, self.pid, "R-" + uuid4().hex, member, host, "", 0, roster)
        with patch.dict(self.service.collab.rooms, {self.pid: object()}):
            with self.assertRaisesRegex(ValueError, "负责人或架构"):
                self.service.operate(request)
            self.assertEqual(self.head(draft["id"])["state"], "draft")
            with self.service.store._open(write=True) as db:
                db.execute("UPDATE collab_rooms SET member=? WHERE project=?", ("M-" + uuid4().hex, self.pid))
            with self.assertRaises(Conflict):
                self.service.operate(request)
            with self.service.store._open(write=True) as db:
                db.execute("UPDATE collab_rooms SET member=host WHERE project=?", (self.pid,))
            receipt = self.service.operate(request)
            with self.service.store._open(write=True) as db:
                db.execute("UPDATE collab_rooms SET member=? WHERE project=?", (member, self.pid))
            self.assertEqual(self.service.operate(request), receipt)
            self.assertEqual(self.head(draft["id"])["rev"], 2)

    def test_knowledge_audit_template_verdicts_and_explicit_target(self):
        self.d.enabled = False
        old = self.capture("VREF 稳态 1.20 V", kind="target", state="active", scope="高温")
        request = dict(action="analyzeKnowledge", projectId=self.pid, body="VREF 稳态 1.25 V")
        before = self.service.view(self.pid)
        with patch.object(self.d, "execute") as model:
            conflict = self.service.operate(request)
            self.assertEqual((conflict["source"], conflict["verdict"]), ("template", "conflict"))
            self.assertEqual(conflict["conflicts"][0]["code"], old["code"])
            self.assertTrue(conflict["questions"])
            for change, verdict in (
                (dict(scope="低温"), "clean"),
                (dict(targetId=old["id"]), "clean"),
                (dict(body="VREF 应该是多少？"), "needs_detail"),
                (dict(body="VREF 稳态 1.20 V"), "merge"),
            ):
                with self.subTest(change=change):
                    result = self.service.operate(dict(request, **change))
                    self.assertEqual(result["verdict"], verdict)
                    if verdict == "merge":
                        self.assertEqual(result["combined"]["targetId"], old["id"])
            result = self.service.operate(dict(action="analyzeKnowledge", projectId=self.pid,
                                               candidate=dict(body="个人备忘，明天整理波形", library="personal")))
            self.assertEqual(result["suggestedLibrary"], "personal")
            model.assert_not_called()
        self.assertEqual(self.service.view(self.pid), before)
        self.assertFalse(self.d.rows)

    def test_knowledge_audit_model_gets_only_current_project_cards(self):
        active = self.capture("过冲 ≤ 50 V", state="active")
        parent = self.capture("原始依据", state="active")
        self.capture("EXPIRED_CONTENT", state="active", refs=[pin(parent)])
        self.change("revise", **pin(parent), body="新版依据", reason="重验")
        self.capture("HIDDEN_DRAFT")
        self.capture(PRIVATE, state="active", projectId=self.project("项目乙", PRIVATE))
        self.capture("MY_LOCAL_NOTE", library="personal", state="active")
        candidate = dict(body="过冲 52.4 V")
        before = self.service.view(self.pid)
        baseline = core_service.core_intake.analyze_knowledge(candidate, before["cards"])
        answer = dict(baseline, suggestedTitle="启动过冲实测值与指标的差异")
        request = dict(action="analyzeKnowledge", projectId=self.pid, candidate=candidate)
        with patch.object(self.d, "execute", return_value=agent_response(**answer)) as model:
            result = self.service.operate(request)
        self.assertEqual(result, dict(ok=True, source="ai", engine="synthetic", **answer))
        prompt, _, stop, schema = model.call_args.args
        self.assertIsInstance(stop, threading.Event)
        self.assertIs(schema, core_service.KNOWLEDGE_AUDIT_SCHEMA)
        self.assertEqual(set(schema["required"]), set(answer))
        for text in (candidate["body"], active["code"], "新版依据"):
            self.assertIn(text, prompt)
        for text in ("EXPIRED_CONTENT", "HIDDEN_DRAFT", PRIVATE, "MY_LOCAL_NOTE"):
            self.assertNotIn(text, prompt)
        self.assertEqual(self.service.view(self.pid), before)

    def test_knowledge_audit_rejects_legacy_unknown_or_sensitive_model_answers(self):
        self.capture("过冲 ≤ 50 V", state="active")
        candidate = dict(body="过冲 52.4 V")
        baseline = core_service.core_intake.analyze_knowledge(candidate, self.heads())
        request = dict(action="analyzeKnowledge", projectId=self.pid, **candidate)
        conflict = baseline["conflicts"][0]
        secret = "synthetic-secret"
        replies = [
            RuntimeError(PRIVATE), agent_response(deliverable=PRIVATE),
            agent_response(**dict(baseline, conflicts=[dict(conflict, code="K999")])),
            agent_response(**dict(baseline, conflicts=[dict(conflict, id="K-" + uuid4().hex)])),
            agent_response(**dict(baseline, verdict="clean", conflicts=[], questions=[])),
            agent_response(**dict(baseline, questions=["请核对 K999 的应用条件。"])),
            agent_response(**dict(baseline, suggestedTitle="使用 K999 的工况说明")),
            agent_response(**dict(baseline, suggestedTitle="过冲\u202e值")),
            agent_response(**dict(baseline, suggestedTags=secret)),
            agent_response(**dict(baseline, libraryReason=secret)),
            agent_response(**dict(baseline, libraryReason="AW12@127.0.0.1:1/R-" + "a"*32 + "/" + "b"*32)),
        ]
        with patch.object(self.d, "execute", side_effect=replies) as model, patch.object(
            self.service.router, "_vault_key", return_value=secret
        ):
            for _ in replies:
                result = self.service.operate(request)
                self.assertEqual(result["source"], "template")
                self.assertEqual({k: result[k] for k in baseline}, baseline)
                self.assertNotIn(secret, json.dumps(result))
            self.assertEqual(model.call_count, len(replies))

    def test_audit_distinguishes_supplied_devices_and_identifiers_from_unknown_card_codes(self):
        candidate = dict(body="检查 M100 的栅压与 QK555 的连接", title="M101 偏置",
                         tags=["K102"], scope="M103 支路", source="M104 记录")
        baseline = core_service.core_intake.analyze_knowledge(candidate, [])
        request = dict(action="analyzeKnowledge", projectId=self.pid, candidate=candidate)
        for title, expected in (("核对 M100、M101、K102、M103 和 M104", "ai"),
                                ("SM123A / PK999 / M456_2 / _K777 / K1234X", "ai"),
                                ("补充K555的工况", "template"), ("参照 M1000", "template")):
            response = agent_response(**dict(baseline, suggestedTitle=title))
            with self.subTest(title=title), patch.object(self.d, "execute", return_value=response):
                self.assertEqual(self.service.operate(request)["source"], expected)

    def test_audit_keeps_all_local_conflicts_when_excerpts_overflow_the_prompt(self):
        saved = [self.capture(f"UVLO = {n} V\n" + "实测" * 600, state="active") for n in range(1, 15)]
        candidate = dict(body="UVLO = 0.5 V")
        pool = self.heads()
        baseline = core_service.core_intake.analyze_knowledge(candidate, pool)
        _, sent = core_service._audit_prompt(candidate, pool, baseline)
        self.assertTrue(0 < len(sent) < len(baseline["conflicts"]) <= 32)
        with patch.object(self.service, "_advisory_json") as advise:
            result = self.service.operate(dict(action="analyzeKnowledge", projectId=self.pid, **candidate))
            advise.assert_not_called()
        self.assertEqual((result["source"], result["verdict"]), ("template", "conflict"))
        self.assertEqual({c["id"] for c in result["conflicts"]}, {c["id"] for c in saved})

    def test_knowledge_audit_validates_merge_pin_and_routing(self):
        self.capture("VREF 稳态 1.20 V", state="active")
        candidate = dict(body="VREF 稳态 1.20 V")
        baseline = core_service.core_intake.analyze_knowledge(candidate, self.heads())
        request = dict(action="analyzeKnowledge", projectId=self.pid, **candidate)
        router = self.service.router
        models = router.snapshot(synthetic=True)
        models["routing"]["workers"]["architect"] = dict(provider="gemini", model="gemini-3.5-flash-lite")
        models["gemini"]["configured"] = False
        with (
            patch.object(self.d, "custom_executor", False),
            patch.object(router, "snapshot", return_value=models),
            patch.object(router, "run", return_value=agent_response(**baseline)) as run,
        ):
            self.assertEqual(self.service.operate(request)["source"], "template")
            run.assert_not_called()
            models["gemini"]["configured"] = True
            self.assertEqual(self.service.operate(request)["source"], "ai")
            self.assertEqual(run.call_args.args[0]["model"], "gemini-3.5-flash-lite")
            self.assertEqual(run.call_args.kwargs["timeout"], 95)
            run.return_value = agent_response(**dict(baseline, verdict="clean", combined=None))
            self.assertEqual(self.service.operate(request)["source"], "template")
            for bad in (dict(targetCode="K999"), dict(targetRev=2), dict(targetRev=True), dict(targetId="bad")):
                combined = dict(baseline["combined"], **bad)
                run.return_value = agent_response(**dict(baseline, combined=combined))
                self.assertEqual(self.service.operate(request)["source"], "template")

    def test_knowledge_audit_does_not_merge_truncated_model_context(self):
        candidate = dict(body="测试记录" * 400 + "最后一项限制")
        self.capture(**candidate, state="active")
        baseline = core_service.core_intake.analyze_knowledge(candidate, self.heads())
        truncated = dict(baseline["combined"], body=candidate["body"][:1200])
        with patch.object(self.d, "execute", return_value=agent_response(**dict(baseline, combined=truncated))):
            result = self.service.operate(dict(action="analyzeKnowledge", projectId=self.pid, **candidate))
        self.assertEqual(result["source"], "template")
        self.assertEqual(result["combined"]["body"], candidate["body"])

    def test_knowledge_audit_rejects_invalid_input_before_model(self):
        foreign = self.capture(PRIVATE, projectId=self.project("项目乙", PRIVATE))
        request = dict(action="analyzeKnowledge", projectId=self.pid, body="验证指标")
        with patch.object(self.d, "execute") as model:
            for bad in (dict(projectId=""), dict(projectId="P-" + "0" * 32), dict(body="  "), dict(body="a"*32001),
                        dict(title=123), dict(scope=[]), dict(library="public"), dict(tags=[None]),
                        dict(targetId=foreign["id"]), dict(targetId="K001"), dict(candidate={}), dict(unknown=True)):
                with self.subTest(field=list(bad)), self.assertRaises(ValueError):
                    self.service.operate(dict(request, **bad))
            model.assert_not_called()

    def test_project_conflict_guard_is_explicit_and_checks_the_effective_revision(self):
        old = self.capture("过冲 ≤ 50 V", state="active")
        draft = self.capture("过冲 52.4 V")
        current = self.capture("纹波 10 mV", state="active")
        for action, fields in (
            ("capture", dict(body="过冲 52.4 V")),
            ("activate", dict(pin(draft), reason="生效")),
            ("revise", dict(pin(current), body="过冲 52.4 V", reason="修订")),
        ):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "K001.*补充"):
                self.change(action, **fields, checkProjectConflict=True)
        self.assertEqual(self.head(draft["id"])["state"], "draft")
        revised = self.change("revise", **pin(old), reason="重新实测", body="过冲 ≤ 51 V", checkProjectConflict=True)
        self.assertEqual(revised["rev"], 2)
        self.capture("过冲 52.4 V", scope="仅限低温满载测试", checkProjectConflict=True)
        self.capture("过冲 52.4 V", library="personal", checkProjectConflict=True)
        self.capture("过冲 52.4 V", confirmConflict=True)
        with self.assertRaisesRegex(ValueError, "K001.*补充"):
            self.capture("过冲 52.4 V", checkProjectConflict=True, confirmConflict=True)
        for bad in (dict(checkProjectConflict=1), dict(confirmConflict="yes")):
            with self.assertRaises(ValueError):
                self.capture(**bad)

    def test_shared_peer_edit_requires_collaboration_approval_and_records_author(self):
        payload = dict(id="K-" + uuid4().hex, code="K007", rev=1, state="active", title="项目规范",
                       kind="rule", body="交付前核对条件", scope="", source="", tags=[], refs=[], pinned=False,
                       reason="核对", domain="circuit", at="2026-12-22T00:00:00+00:00")
        author = dict(memberId="M-" + uuid4().hex, name="原作者")
        with self.service.store._open(write=True) as db:
            self.service.store.receive_card(db, self.pid, payload, author)
        with self.assertRaisesRegex(Conflict, "只读"):
            self.change("revise", **pin(payload), body="未经授权", reason="核对")
        with patch.object(self.service.collab, "can_edit_shared_card", create=True, return_value=True) as approve, \
                patch.object(self.service.collab, "identity", return_value=dict(name="架构负责人")):
            updated = self.change("revise", **pin(payload), body="负责人复核", reason="核对")
            self.assertEqual(approve.call_args.args[0], self.pid)
            self.assertEqual(approve.call_args.args[1]["id"], payload["id"])
            self.change("retire", **pin(updated), reason="不再适用")
        _, modified, retired = self.service.store.history(self.pid, payload["id"])
        for card in (modified, retired):
            self.assertEqual((card["authorName"], card["remoteAuthor"]), ("架构负责人", "架构负责人"))
        self.assertEqual(retired["state"], "retired")

    def test_approved_handoff_preserves_local_task_provenance_and_withholds_draft(self):
        store = self.service.store
        draft = store.candidate(dict(requestId=uuid4().hex, projectId=self.pid, body=PRIVATE, sourceKey="W-034/v1"))
        live = store.change(dict(action="revise", requestId=uuid4().hex, projectId=self.pid, **pin(draft),
                                 body="人工核实结论", title="已确认", state="active", reason="复核交付"))
        member = dict(memberId="M-" + uuid4().hex, name="负责人")
        with store._open(write=True) as db:
            core_service.core_collab._schema(db)
            db.execute("INSERT INTO collab_cards VALUES(?,?,?,?,?)",
                       (self.pid, live["id"], "M-" + uuid4().hex, "circuit", live["rev"]))
            for rev in (3, 4):
                payload = dict(id=live["id"], code="K022", rev=rev, state="active", title="团队确认",
                               kind="rule", body=f"核对结论 {rev}", scope="", source="", tags=[], refs=[],
                               pinned=False, reason="合入", domain="architecture", at="2026-12-28T00:00:00+08:00")
                store.receive_card(db, self.pid, payload, member, allow_approver=True)
        # Exercise the actual publication annotations without starting a room listener.
        with patch.dict(self.service.collab.rooms, {self.pid: object()}):
            view, history = store.export_snapshot(self.pid, store.view(self.pid)["version"])
        self.assertTrue(all(c["sourceKey"] == "W-034/v1" for c in history[live["id"]]))
        blob, _ = core_service.core_export.build_export(view, [], history)
        with ZipFile(BytesIO(blob)) as bundle:
            self.assertNotIn(PRIVATE, "".join(bundle.read(name).decode() for name in bundle.namelist()))
            past = json.loads(bundle.read("knowledge.json"))["history"][live["id"]]
        self.assertEqual([c["rev"] for c in past], [1, 2, 3, 4])
        self.assertTrue(past[0]["bodyOmitted"])
        self.assertEqual((past[-1]["sharedFromRev"], past[-1]["remoteAuthor"]), (2, "负责人"))

    def test_plan_task_sanitizes_model_output_and_only_uses_current_project_evidence(self):
        ref = self.capture("原条件", title="基准关断限值", kind="target", state="active")
        stale = self.capture("STALE_BODY", state="active", refs=[pin(ref)])
        self.change("revise", **pin(ref), reason="更新限值", body="VREF_I 低于 10 mV")
        note = self.capture()
        self.capture(PRIVATE, projectId=self.project("乙", PRIVATE), state="active", pinned=True)
        before = self.service.view(self.pid)
        request = dict(action="planTask", projectId=self.pid, idea=TASK,
                       current=dict(task="沿用高温测试窗"), tweak="增加低温工况")
        response = agent_response(
            flow="design", researcher="feasibility",
            workers=["layout", "layout", "knowledge", "unknown", "design", "rd_budget", "rd_interface"],
            task="核对关断" * 1000, accept="记录电压" * 400, tags=["VREF_I"],
            includeCodes=[ref["code"], note["code"], stale["code"], ref["code"], "K999"],
            rationale="先核对关断限值",
        )
        with patch.object(self.d, "execute", return_value=response) as model:
            result = self.service.operate(request)
        model.assert_called_once()
        prompt, _, stop, schema = model.call_args.args
        self.assertIsInstance(stop, threading.Event)
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), set(json.loads(response["text"])))
        for text in ("项目甲", GOAL, ref["code"], "基准关断限值", TASK, "沿用高温测试窗", request["tweak"]):
            self.assertIn(text, prompt)
        self.assertNotIn("STALE_BODY", prompt)
        self.assertNotIn(PRIVATE, prompt)
        self.assertTrue(result["ok"])
        self.assertEqual((result["source"], result["engine"]), ("ai", "synthetic"))
        self.assertEqual(result["rationale"], "先核对关断限值")
        plan = result["plan"]
        self.assertEqual((plan["flow"], plan["researcher"]), ("design", "feasibility"))
        self.assertEqual(plan["workers"], ["layout", "design", "rd_budget"])
        self.assertEqual(plan["include"], [ref["id"]])
        self.assertEqual(plan["tags"], ["VREF_I"])
        self.assertTrue(plan["task"].startswith("核对关断"))
        self.assertLessEqual(len(plan["task"]), 3800)
        self.assertLessEqual(len(plan["accept"]), 1400)
        self.assertEqual(self.service.view(self.pid), before)
        self.assertFalse(self.d.rows)

    def test_plan_task_caps_ordered_card_excerpts_and_omits_unselected_notes_and_grants(self):
        self.capture("UNSELECTED_OPINION")
        for kind in ["note"] * 12 + ["lesson", "decision", "target", "rule"]:
            self.capture("资料" * 160, kind=kind, state="active")
        pinned = self.capture("项目边界", state="active", pinned=True)
        request = dict(action="planTask", projectId=self.pid, idea=TASK,
                       current=dict(systemRoots=["PRIVATE_DIRECTORY"]))
        with patch.object(self.d, "execute", return_value=agent_response(report="旧协议")) as model:
            self.service.operate(request)
        prompt = model.call_args.args[0]
        payload = json.loads(prompt.split("规划输入 JSON\n", 1)[1])
        cards = payload["cards"]
        self.assertLessEqual(len(json.dumps(cards, ensure_ascii=False, separators=(",", ":"))), 3600)
        self.assertEqual(cards[0]["id"], pinned["id"])
        self.assertEqual([c["kind"] for c in cards[1:5]], ["rule", "target", "decision", "lesson"])
        self.assertEqual(payload["pendingHumanNotes"], 1)
        self.assertNotIn("UNSELECTED_OPINION", prompt)
        self.assertNotIn("PRIVATE_DIRECTORY", prompt)

    def test_model_planning_reads_only_explicitly_selected_personal_cards(self):
        selected = self.capture("LOCAL_SELECTION", library="personal", state="active")
        self.capture(PRIVATE, library="personal", state="active", pinned=True)
        request = dict(action="planTask", projectId=self.pid, idea="核对启动指标")
        response = agent_response(flow="technical", researcher="research", workers=[], task=TASK, accept="记录",
                                  tags=[], includeCodes=["M001", "M002"], rationale="预研")
        with patch.object(self.d, "execute", return_value=response) as model:
            for change, explicit in (({}, False), (dict(idea="CM001_1"), False), (dict(idea="核对 M001"), True),
                                     (dict(current=dict(include=[selected["id"]])), True)):
                result = self.service.operate(dict(request, **change))
                prompt = model.call_args.args[0]
                self.assertEqual("LOCAL_SELECTION" in prompt, explicit)
                self.assertNotIn(PRIVATE, prompt)
                self.assertEqual(result["plan"]["include"], [selected["id"]] if explicit else [])

    def test_plan_task_exclusion_wins_over_include_current_and_model_or_template_selection(self):
        hidden = self.capture("EXCLUDED_VREF", title="排除项_VREF_I", state="active", pinned=True)
        personal = self.capture("EXCLUDED_PRIVATE", library="personal", state="active")
        kept = self.capture("INCLUDED_PRIVATE", library="personal", state="active")
        pending = self.capture("UNVERIFIED")
        excluded = [hidden["id"], personal["id"]]
        request = dict(action="planTask", projectId=self.pid, idea=TASK, exclude=excluded,
                       include=[*excluded, kept["id"], pending["id"]], current=dict(include=excluded))
        response = agent_response(flow="technical", researcher="research", workers=[], task=TASK, accept="记录",
                                  tags=[], includeCodes=[hidden["code"], personal["code"]], rationale="核实")
        with patch.object(self.d, "execute", return_value=response) as model:
            result = self.service.operate(request)
            self.assertEqual(result["source"], "ai")
            self.assertEqual(result["plan"]["include"], [kept["id"]])
            prompt = model.call_args.args[0]
            self.assertIn("INCLUDED_PRIVATE", prompt)
            for value in (*excluded, hidden["code"], personal["code"], "EXCLUDED_VREF", "EXCLUDED_PRIVATE"):
                self.assertNotIn(value, prompt)
            self.d.enabled = False
            local = self.service.operate(request)
            self.assertEqual(local["source"], "template")
            self.assertEqual(local["plan"]["include"], [kept["id"]])
            self.assertNotIn("排除项_VREF_I", local["plan"]["task"])
            model.assert_called_once()

    def test_background_tool_rejects_pairing_code_before_checkpoint_or_next_prompt(self):
        folder = self.root / "engineering"
        folder.mkdir()
        invite = "AW12@127.0.0.1:1/R-" + "a" * 32 + "/" + "b" * 32
        (folder / "top.scs").write_text("* " + invite, encoding="utf-8")
        defaults = {"array": [], "string": "", "boolean": False}
        schema = core_service.core_agent.schema(["read_system_files"])
        response = {k: defaults[v["type"]] for k, v in schema["properties"].items()}
        response.update(action="read_system_files", op="read",
                        files=[dict(root="R1", path="top.scs", start_line=1, end_line=0)])
        tid = self.dispatch(self.spec(systemRoots=[str(folder)]))["ids"][0]
        # The file reader now denies the fixture before the checkpoint guard sees it.
        # Verify both layers independently, including a tool returning unfiltered text.
        reader = core_service.core_sysread
        denied = reader.read_system_files(self.d.rows[tid]["systemRoots"], "read", files=response["files"])
        self.assertEqual([row["status"] for row in denied["audit"]], ["denied"])
        self.assertNotIn(invite, str(denied))
        with (
            patch.object(reader, "read_system_files", return_value=dict(text=invite, limited=False, audit=[])),
            patch.object(self.d, "execute", return_value=agent_response(**response)) as model,
            patch.object(self.d, "core_protect", wraps=self.service._protect_material) as protect,
        ):
            self.drain()
        model.assert_called_once()
        self.assertEqual(protect.call_args_list[0].args[0], model.call_args.args[0])
        self.assertIn(invite, str(protect.call_args_list))
        self.assertNotIn(invite, str(model.call_args_list))
        self.assertNotIn(invite, str(self.d.rows))
        self.assertEqual(self.d.rows[tid]["state"], "failed")

    def test_agent_accepts_personal_short_codes_and_rejects_stale_results(self):
        old = self.capture("本机引用", library="personal", state="active")
        second = self.capture("依赖项", library="personal", state="active", refs=[pin(old)])
        current = self.change("revise", **pin(old), body="更新本机引用", reason="核对")
        agent = core_service.core_agent
        request = dict(action="search_knowledge", card_codes=["M001", "M002"])
        task = dict(mode="normal", phase="work")
        command = agent.parse(json.dumps(request), task, agent.schema(["search_knowledge"]), synthetic=True)
        result, refs = agent.search_knowledge(self.service.view(self.pid), [], command["card_codes"], set())
        self.assertEqual(refs, [pin(current)])
        self.assertEqual([c["code"] for c in result["cards"]], ["M001"])
        self.assertTrue(self.head(second["id"])["stale"])

    def test_plan_task_checks_architect_provider_and_suppresses_model_secrets(self):
        router = self.service.router
        models = router.snapshot(synthetic=True)
        models["routing"]["workers"]["architect"] = dict(provider="gemini", model="gemini-3.5-flash-lite")
        models["gemini"]["configured"] = False
        request = dict(action="planTask", projectId=self.pid, idea="预研关断条件")
        answer = dict(flow="technical", researcher="research", workers=["layout"], task=TASK,
                      accept="记录阈值", tags=[], includeCodes=[], rationale="预研")
        secret = "synthetic-secret"
        with (
            patch.object(self.d, "custom_executor", False),
            patch.object(router, "snapshot", return_value=models),
            patch.object(router, "run", return_value=agent_response(**answer)) as run,
        ):
            self.assertEqual(self.service.operate(request)["source"], "template")
            run.assert_not_called()
            models["gemini"]["configured"] = True
            result = self.service.operate(request)
            self.assertEqual(result["source"], "ai")
            self.assertEqual(result["plan"]["workers"], [])
            self.assertEqual(run.call_args.args[0]["model"], "gemini-3.5-flash-lite")
            self.assertEqual(run.call_args.kwargs["timeout"], 95)
            run.return_value = agent_response(**dict(answer, task=secret))
            with patch.object(router, "_vault_key", return_value=secret):
                rejected = self.service.operate(request)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(rejected["source"], "template")
            self.assertTrue(rejected["warning"])
            self.assertNotIn(secret, json.dumps(rejected))

    def test_plan_task_offline_uses_sandbox_and_refines_the_draft(self):
        self.d.enabled = False
        ref = self.capture("核对 VREF_I 的纹波", title="VREF_I 纹波", state="active")
        sandbox = self.service.reviews.gate.stage_sandbox(
            self.pid, dict(domain="circuit", subject="电源", title="偏置微调", summary="调整补偿",
                           parameters={"Ccomp": "2pF"}, note=PRIVATE,
                           checks=[dict(name="慢角启动", status="failed", detail="待复核")]), uuid4().hex,
        )
        request = dict(action="planTask", projectId=self.pid, idea="改进 VREF_I 版图，降低后仿纹波",
                       basis=drawing_key(sandbox))
        with patch.object(self.d, "execute") as model:
            result = self.service.operate(request)
            self.assertEqual(result["source"], "template")
            plan = result["plan"]
            self.assertEqual(plan["flow"], "design")
            self.assertEqual(plan["basis"], request["basis"])
            self.assertIn("layout", plan["workers"])
            self.assertIn("rd_budget", plan["workers"])
            self.assertIn(ref["id"], plan["include"])
            self.assertTrue(plan["tags"])
            for fragment in ("【问题与核心意图】", "【关联项目目标与参考基线】", "【重点排查与设计细化项】",
                             "【预期交付要求】", GOAL, "Ccomp", "2pF", "慢角启动"):
                self.assertIn(fragment, plan["task"])
            self.assertNotIn(PRIVATE, plan["task"])
            self.assertTrue(plan["accept"])
            tweak = "补充跨模块接口检查"
            current = dict(plan, task="保留自定义负载扫描")
            revised = self.service.operate(dict(request, current=current, tweak=tweak))["plan"]
            self.assertIn(tweak, revised["task"])
            self.assertIn(current["task"], revised["task"])
            self.assertIn("rd_interface", revised["workers"])
            research = self.service.operate(dict(request, current=revised, tweak="只做预研"))["plan"]
            self.assertEqual((research["flow"], research["workers"]), ("technical", []))
            self.assertIn(tweak, research["task"])
            final = self.service.operate(dict(request, current=research, tweak="转入设计实现"))["plan"]
            self.assertEqual(final["flow"], "design")
            self.assertEqual(final["task"].count("【问题与核心意图】"), 1)
            self.assertFalse(self.preview(dict(final, projectId=self.pid))["blockers"])
            model.assert_not_called()
        self.assertFalse(self.d.rows)

    def test_plan_task_failed_or_non_planning_turn_falls_back_without_leaking_errors(self):
        self.capture()
        with patch.object(self.d, "execute", side_effect=[RuntimeError(PRIVATE), agent_response(report=PRIVATE)]):
            for idea, flow in (("仅预研，对比路线", "technical"), ("归纳会议纪要并整理意见", "distill")):
                result = self.service.operate(dict(action="planTask", projectId=self.pid, idea=idea))
                self.assertEqual(result["source"], "template")
                self.assertTrue(result["warning"])
                self.assertNotIn(PRIVATE, json.dumps(result, ensure_ascii=False))
                self.assertEqual(result["plan"]["flow"], flow)
                self.assertEqual(result["plan"]["workers"], [])
        self.assertFalse(self.d.rows)

    def test_plan_task_rejects_invalid_inputs_before_calling_model(self):
        request = dict(action="planTask", projectId=self.pid, idea=TASK)
        with patch.object(self.d, "execute") as model, patch.object(
            self.service.router, "_vault_key", return_value="synthetic-secret"
        ):
            for change in (dict(projectId="P-bad"), dict(idea="  "), dict(idea="a" * 4001),
                           dict(tweak="a" * 2001), dict(basis="invalid"), dict(requestId=uuid4().hex),
                           dict(exclude="K001"), dict(include=[{}]), dict(exclude=["K-" + uuid4().hex] * 65),
                           dict(current=dict(task="synthetic-secret"))):
                with self.subTest(field=list(change)), self.assertRaises(ValueError):
                    self.service.operate(dict(request, **change))
            model.assert_not_called()

    def test_preview_and_suggestions_screen_generated_response_material(self):
        invite = "AW12@127.0.0.1:1/R-" + "a" * 32 + "/" + "b" * 32
        with patch.dict(core_service.GOALS, research=invite):
            with self.assertRaisesRegex(ValueError, "协同凭据"):
                self.preview(self.spec())
        secret = "synthetic-material-key"
        with (patch.object(self.service.router, "_vault_key", return_value=secret),
              patch.object(core_service.core_intake, "suggest", return_value=dict(title=secret)),
              self.assertRaisesRegex(ValueError, "模型密钥")):
            self.change("suggest", body=OPINION)
        self.assertFalse(self.d.rows)

    def test_unreadable_vault_only_returns_a_blocked_local_preview(self):
        spec = self.spec()
        preview = self.service.preview(spec)
        self.service.router.vault_file.write_bytes(b"bad vault")
        diagnostic = self.service.preview(spec)
        self.assertFalse(diagnostic["enabled"] or diagnostic["steps"])
        self.assertTrue(diagnostic["blockers"])
        self.assertNotIn(TASK, str(diagnostic))
        self.assertNotIn("digest", diagnostic)
        with self.assertRaises(core_service.model_router.VaultUnavailable):
            self.service.dispatch(command(spec, preview))
        self.assertFalse(self.d.rows)

    def test_feedback_suggestions_are_read_only_and_drafts_require_explicit_selection(self):
        initial = self.service.state(self.pid)
        suggested = self.service.operate(dict(action="suggest", projectId=self.pid, body=OPINION))
        self.assertIn("kind", suggested)
        self.assertIn("title", suggested)
        self.assertEqual(self.service.state(self.pid)["version"], initial["version"])
        self.assertFalse(self.heads())
        note = self.capture()
        self.assertEqual(self.head(note["id"])["state"], "draft")
        first = self.preview(self.spec())
        self.assertTrue(all(OPINION not in s["text"] for s in first["steps"]))
        self.assertIn("初始工作包未选入项目知识", "".join(first["warnings"]))
        self.assertTrue(self.preview(self.spec(include=[note["id"]]))["blockers"])
        self.assertTrue(self.preview(self.spec("distill"))["blockers"])
        chosen = self.preview(self.spec("distill", notes=[note["id"]]))
        self.assertEqual((chosen["count"], chosen["maximum"]), (1, 1))
        self.assertIn(OPINION, chosen["steps"][0]["text"])
        self.assertIn("未核", chosen["steps"][0]["text"])
        self.assertFalse(self.calls)
        self.assertFalse(self.d.rows)

    def test_distill_limits_material_to_selection_and_required_support(self):
        rule = self.capture(RULE, kind="rule", state="active")
        upstream = self.capture("原始记录", state="active")
        counter = self.capture("反例资料", state="active", kind="counterexample", refs=[pin(upstream)])
        note = self.capture(refs=[pin(upstream)])
        unrelated = self.capture(
            "独立话题_UNSELECTED", title="VREF_I 归档", kind="evidence", state="active"
        )
        packet = self.preview(self.spec("distill", notes=[note["id"]]))
        one = packet["steps"][0]
        self.assertFalse(packet["blockers"])
        self.assertEqual(
            {c["id"] for c in one["selected"]}, {c["id"] for c in (rule, upstream, counter, note)}
        )
        self.assertIn(unrelated["id"], [c["id"] for c in one["omitted"]])
        self.assertNotIn("独立话题_UNSELECTED", one["text"])

    def test_role_preview_traces_mandatory_and_counterexample_without_foreign_data(self):
        rule = self.capture(RULE, kind="rule", state="active")
        target = self.capture("电路参考条件", kind="evidence", state="active")
        counter = self.capture(
            "高温时结论不成立", kind="counterexample", refs=[pin(target)], state="active"
        )
        ignored = self.capture("不带入本轮", state="active")
        foreign = self.project("乙", PRIVATE)
        self.capture(PRIVATE, projectId=foreign, state="active", pinned=True)
        spec = self.spec("design", include=[target["id"]], exclude=[ignored["id"]])
        overview = self.preview(spec)
        self.assertFalse(overview["blockers"])
        self.assertEqual(
            [r["worker"] for r in overview["steps"]],
            ["research", "design", "layout", "tech_challenge", "knowledge"],
        )
        self.assertEqual((overview["count"], overview["maximum"]), (5, 9))
        for step in overview["steps"]:
            self.assertEqual(step["used"], len(step["text"]))
            self.assertEqual(step["digest"], sha256(step["text"].encode()).hexdigest())
            self.assertEqual(
                {c["id"] for c in step["selected"]}, {r["id"] for r in (rule, target, counter)}
            )
            self.assertTrue(all(c["why"] for c in step["selected"]))
            self.assertTrue(all(c["reason"] for c in step["omitted"]))
            self.assertIn("高温时结论不成立", step["text"])
        self.assertNotIn(PRIVATE, json.dumps(overview, ensure_ascii=False))
        self.assertFalse(self.calls)
        self.assertTrue(self.preview(dict(spec, exclude=[counter["id"]]))["blockers"])

    def test_requests_need_confirmation_current_preview_and_enabled_execution(self):
        base = self.capture("技术依据一", state="active")
        spec = self.spec(include=[base["id"]])
        req = command(spec, self.preview(spec))
        for bad in (
            dict(req, confirmed=False),
            dict(req, confirmed=1),
            dict(req, requestId="missing"),
            dict(req, digest="0" * 64),
            dict(req, spec=dict(spec, task="另一个任务")),
            dict(req, spec=dict(spec, accept="更换验收条件")),
        ):
            with self.assertRaises(ValueError):
                self.service.operate(bad)
        self.label.return_value = "different-offline-fixture"
        with self.assertRaises(Conflict):
            self.service.operate(req)
        self.label.return_value = "offline-fixture"
        self.d.enabled = False
        with self.assertRaises(ValueError):
            self.service.operate(req)
        self.d.enabled = True
        self.change("revise", **pin(base), reason="记录更正", body="技术依据二")
        with self.assertRaises(Conflict):
            self.service.operate(req)
        self.assertFalse(self.calls)
        self.assertFalse(self.d.rows)

    def test_budget_and_missing_goal_prevent_dispatch(self):
        self.capture("规则" * 450, kind="rule", state="active")
        spec = self.spec(budget=800)
        preview = self.preview(spec)
        self.assertTrue(preview["blockers"])
        self.assertTrue(all(not s["text"] for s in preview["steps"]))
        with self.assertRaises(ValueError):
            self.service.operate(command(spec, preview))
        empty = self.project("缺目标", "")
        missing = self.preview(self.spec(projectId=empty))
        self.assertTrue(missing["blockers"])
        self.assertEqual(missing["requiredBudget"], 0)
        self.assertNotIn("初始工作包未选入项目知识", "".join(missing["warnings"]))
        self.assertFalse(self.d.rows)

    def test_design_budget_uses_largest_role_and_dispatches_the_full_context(self):
        self.pid = self.project("长目标", "目" * 11000)
        for title in ("设计边界", "验证规则"):
            self.capture(title * 150, title=title, kind="rule", state="active")
        roles = ["feasibility", "architect", "rd_budget", "rd_interface", "tech_challenge", "knowledge"]
        spec = self.spec("design", researcher=roles[0], workers=roles[1:-2], budget=3200)
        blocked = self.preview(spec)
        self.assertEqual([s["worker"] for s in blocked["steps"]], roles)
        self.assertNotIn("初始工作包未选入项目知识", "".join(blocked["warnings"]))

        expanded = dict(spec, budget=16000)
        ready = self.preview(expanded)
        self.assertEqual(ready["blockers"], [])
        self.assertEqual(ready["requiredBudget"], 0)
        self.assertTrue(all(len(s["selected"]) == 2 for s in ready["steps"]))
        peak = max(s["used"] for s in ready["steps"])
        self.assertGreater(peak, 12000)
        self.assertEqual(blocked["requiredBudget"], peak)
        self.assertEqual(blocked["blockers"], [
            f"项目目标、任务及必选内容共需至少 {peak} 字，当前每岗预算为 3200 字。"
            f"请将预算提高至至少 {peak} 字，或拆分任务、精简原卡或减少手选项。必要规则和反例未截断。"
        ])
        run = self.service.operate(command(expanded, ready))
        self.assertEqual(len(run["ids"]), len(roles))
        self.drain()
        self.assertEqual(self.service.detail(self.pid, run["id"])["done"], len(roles))

    def test_over_limit_preview_preserves_other_blockers_in_order_and_in_digest(self):
        self.capture("测" * 32000, kind="rule", state="active")
        spec = self.spec(budget=32000, include=["K-" + "f" * 32])
        with (
            patch.dict(core_service.team.ROLES["tech_challenge"], enabled=False),
            patch.object(core_service.core_jobs, "fingerprint", wraps=core_service.core_jobs.fingerprint) as hash_call,
        ):
            preview = self.preview(spec)
        peak = preview["requiredBudget"]
        self.assertGreater(peak, 32000)
        missing, overflow, disabled = preview["blockers"]
        self.assertIn("手动选择包含缺失", missing)
        self.assertEqual(overflow, (
            f"项目目标、任务及必选内容共需至少 {peak} 字，预算为 32000 字。"
            "已超过 32000 字上限，请拆分任务、精简原卡或减少手选项。必要规则和反例未截断。"
        ))
        self.assertIn("已停用或不存在", disabled)
        hashed = next(call.args[0] for call in hash_call.call_args_list
                      if isinstance(call.args[0], dict) and call.args[0].get("schema") == "aw.core.preview.v1")
        self.assertEqual(hashed["blockers"], preview["blockers"])
        self.assertEqual(core_service.core_jobs.fingerprint(hashed), preview["digest"])

    def test_confirmed_design_runs_versioned_steps_once_and_captures_only_final_delivery(self):
        rule = self.capture(RULE, kind="rule", state="active")
        opinion = self.capture()
        spec = self.spec("design", notes=[opinion["id"]])
        preview = self.preview(spec)
        req = command(spec, preview)
        run = self.service.operate(req)
        self.assertFalse(run["replayed"])
        self.assertFalse(self.calls)
        self.assertEqual(len(run["ids"]), 5)
        self.assertEqual(self.d.detail(run["ids"][0])["state"], "queued")
        self.drain()
        detail = self.service.detail(self.pid, run["id"])
        self.assertEqual(detail["done"], 5)
        self.assertFalse(detail["stale"])
        self.assertEqual(len(self.calls), 5)
        sent = {m["id"]: m for m in self.calls}
        for step, card in zip(preview["steps"], detail["steps"], strict=True):
            observed = sent[card["id"]]
            self.assertEqual(observed["指定参考"], step["text"])
            self.assertEqual(card["context"], step["text"])
            self.assertEqual(observed["冻结摘要"], step["digest"])
            self.assertEqual({c["id"] for c in observed["知识引用"]}, {rule["id"], opinion["id"]})
            self.assertEqual(observed["输入版本"], {key: 1 for key in card["deps"]})
            self.assertEqual(set(observed["输入工作成果"]), set(card["deps"]))
        self.assertEqual(len(self.drafts()), 1)
        draft = self.drafts()[0]
        self.assertEqual(draft["refs"], [pin(rule)])
        final = run["ids"][-1]
        digest = jobs.digest(jobs.body(self.d.detail(final)))
        self.assertTrue(draft["sourceKey"].startswith(f"job|{final}|1|{digest}|"))
        self.assertIn(digest, draft["source"])
        with self.assertRaises(ValueError):
            self.change("collect", job=run["ids"][0], version=1, confirmed=True)
        with self.assertRaises(ValueError):
            self.change("collect", job=final, version=2, confirmed=True)
        with self.assertRaises(ValueError):
            self.change("collect", job=final, version=1, confirmed=False)
        self.assertEqual(self.change("collect", job=final, version=1, confirmed=True)["id"], draft["id"])
        self.assertEqual(len(self.drafts()), 1)
        snapshot = self.service.state(self.pid)
        self.assertEqual(snapshot["schema"], "aw.core.v1")
        self.assertIsNone(self.service.state(self.pid, snapshot["cursor"]))
        self.assertNotIn("coreContext", json.dumps(snapshot))
        self.assertNotIn("sourceKey", json.dumps(snapshot))
        self.assertIn(final, {row["sourceJob"] for row in snapshot["cards"]})
        self.assertEqual(self.service.operate(req)["ids"], run["ids"])
        self.restart()
        self.drain()
        self.assertTrue(self.service.operate(req)["replayed"])
        self.assertEqual(len(self.drafts()), 1)
        self.assertEqual(len(self.calls), 5)

    def test_result_history_has_only_bounded_check_summaries_and_matches_review(self):
        run = self.dispatch(self.spec())
        self.drain()
        task = self.d.rows[run["ids"][-1]]
        last = jobs.current(task)
        row = dict(
            label="电流",
            status="pass",
            message="绝对差 0",
            unit="mA",
            proof=PRIVATE,
            expression=PRIVATE,
            computed=PRIVATE,
            engine=PRIVATE,
        )
        last["checks"] = [
            row,
            dict(row, status="mismatch"),
            dict(row, status="invalid"),
            dict(row, label=PRIVATE * 20),
            dict(row, status=PRIVATE),
            dict(row, message=PRIVATE + "\n"),
            dict(row, unit=[]),
            None,
        ]
        task["history"].append(dict(kind="feedback", text="核对单位", checks=[row]))
        events = self.service.detail(self.pid, run["id"])["steps"][-1]["history"]
        self.assertNotIn("checks", events[-1])
        checks = events[-2]["checks"]
        self.assertEqual(checks[0], dict(label="电流", status="pass", message="绝对差 0", unit="mA"))
        self.assertEqual([c["status"] for c in checks], ["pass", "mismatch"] + ["invalid"] * 6)
        self.assertNotIn(PRIVATE, json.dumps(events, ensure_ascii=False))
        checks[0]["label"] = "篡改副本"
        material = self.service.reviews._job(self.pid, task["id"])
        self.assertEqual(
            material["checks"][0], dict(name="电流", status="passed", detail="绝对差 0 · mA")
        )
        self.assertTrue(all(c["status"] == "failed" for c in material["checks"][1:-1]))
        self.assertEqual(material["checks"][-1]["status"], "unverified")
        self.assertNotIn(PRIVATE, json.dumps(material, ensure_ascii=False))

    def test_failed_core_arithmetic_prevents_approval_and_omission_does_not_clear_failure(self):
        note = self.capture()
        run = self.dispatch(self.spec("distill", notes=[note["id"]]))
        failed = (
            "仅验证算术\n~~~aw-calc\n"
            '[{"label":"合计","expression":"2+3","claimed":"6","unit":"mA","tolerance":"0"}]\n~~~'
        )
        with patch.object(self, "delivery", failed):
            self.drain()
        key = run["ids"][0]
        self.assertTrue(self.d.rows[key]["mathPending"])
        self.assertEqual(jobs.current(self.d.rows[key])["checks"][0]["status"], "mismatch")
        with self.assertRaises(ValueError):
            self.step(key, "approve")
        self.step(key, "return")
        self.drain()
        self.assertTrue(self.d.rows[key]["mathPending"])
        self.assertFalse(self.drafts())

    def test_concurrent_confirmations_one_receipt_and_wrong_replay_rejected(self):
        self.capture(state="active")
        spec = self.spec()
        req = command(spec, self.preview(spec))
        with ThreadPoolExecutor(max_workers=6) as pool:
            answers = list(pool.map(self.service.operate, [req] * 12))
        self.assertEqual(sum(not item["replayed"] for item in answers), 1)
        self.assertEqual(len({tuple(r["ids"]) for r in answers}), 1)
        self.assertEqual(len(self.d.rows), 3)
        for changed in (
            dict(req, spec=dict(spec, task="变更目标")),
            dict(req, digest="0" * 64),
            dict(req, requestId=uuid4().hex),
        ):
            with self.assertRaises(Conflict):
                self.service.operate(changed)
        self.drain()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(self.drafts()), 1)

    def test_host_search_rejects_an_unrecorded_exclusion_policy(self):
        extra = self.capture("本轮排除资料", state="active")
        run = self.dispatch(self.spec(exclude=[extra["id"]]))
        key = run["ids"][0]
        row = self.d.rows[key]
        self.assertEqual(row["coreExcluded"], [extra["id"]])
        self.d.change(lambda: self.d._start(row, "b" * 24))
        result, refs = self.service.deep_search(row.copy(), [], [extra["code"]])
        self.assertFalse(result["cards"] or refs)
        request = row.copy()
        row.pop("coreExcluded")
        with self.assertRaises(Conflict), patch.object(
            core_service.core_agent, "search_knowledge", side_effect=AssertionError("unauthorized lookup")
        ):
            self.service.deep_search(request, [], [extra["code"]])

    def test_store_retry_precedes_live_upstream_validation_even_after_restart(self):
        source = self.capture("原始条件", state="active")
        request = dict(action="capture", requestId=uuid4().hex, projectId=self.pid,
                       body="引用旧条件", state="active", refs=[pin(source)])
        answer = self.service.operate(request)
        revision = dict(action="revise", requestId=uuid4().hex, projectId=self.pid, **pin(answer),
                        body="同一依据的新结论", reason="补充出处", refs=[pin(source)])
        revised = self.service.operate(revision)
        self.change("revise", **pin(source), reason="复验", body="新条件")
        self.restart()
        self.assertTrue(self.head(answer["id"])["stale"])
        version = self.service.view(self.pid)["version"]
        self.assertEqual(self.service.operate(request), answer)
        self.assertEqual(self.service.operate(revision), revised)
        with self.assertRaisesRegex(Conflict, "同一请求编号"):
            self.service.operate(dict(request, body="不能复用请求编号"))
        with self.assertRaisesRegex(Conflict, "选中的依据"):
            self.service.operate(dict(request, requestId=uuid4().hex))
        self.assertEqual(self.service.view(self.pid)["version"], version)

    def test_knowledge_draft_activation_and_upstream_revision_invalidate_derived_cards(self):
        source = self.capture("合成资料A", state="active", kind="evidence")
        run = self.dispatch(self.spec(include=[source["id"]]))
        self.drain()
        draft = self.drafts()[0]
        self.assertTrue(self.preview(self.spec(include=[draft["id"]]))["blockers"])
        self.assertTrue(self.preview(self.spec(notes=[draft["id"]]))["blockers"])
        with self.assertRaises(ValueError):
            self.change("activate", **pin(draft), reason="")
        active = self.change("activate", **pin(draft), reason="工程师核对本次适用条件")
        self.assertEqual(active["rev"], 2)
        self.assertEqual(self.head(active["id"])["state"], "active")
        self.assertFalse(self.preview(self.spec(include=[active["id"]]))["blockers"])
        downstream = self.capture("后续引用", refs=[pin(active)], state="active")
        self.change("revise", **pin(source), reason="测试上游变更", body="修订后的合成资料")
        self.assertTrue(self.head(active["id"])["stale"])
        self.assertTrue(self.head(downstream["id"])["stale"])
        self.assertTrue(self.preview(self.spec(include=[active["id"]]))["blockers"])
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        history = self.service.history(self.pid, source["id"])
        self.assertEqual([item["rev"] for item in history["history"]], [1, 2])
        self.assertEqual({x["id"] for x in history["impact"]}, {active["id"], downstream["id"]})
        self.assertEqual([x["id"] for x in history["affected"]], [run["id"]])
        with self.assertRaises(ValueError):
            self.change("collect", job=run["ids"][-1], version=1, confirmed=True)
        self.restart()
        self.assertTrue(self.head(active["id"])["stale"])
        self.assertEqual(len(self.calls), 3)

    def test_only_worker_card_revalidates_after_goal_change_with_external_source_and_replays(self):
        run = self.dispatch(self.spec())
        self.drain()
        (draft,) = self.heads()
        self.assertEqual((draft["code"], draft["origin"], draft["refs"]), ("K001", "worker", []))
        self.assertTrue(draft["source"])
        active = self.change("activate", **pin(draft), reason="初次核实")
        self.change("goal", rev=1, goal="新目标与新工况", reason="调整设计要求")
        self.assertTrue(self.head(active["id"])["stale"])
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        before = self.service.view(self.pid)["version"]
        source = "Datasheet Rev B 第 17 页，核对新负载条件"
        args = dict(
            **pin(active), refs=[], source=source, reason="重新核对外部资料", requestId=uuid4().hex
        )
        for invalid in (
            {"source": ""},
            {"source": "　\t"},
            {"reason": ""},
            {"reason": "　\n "},
            {"reason": None},
            {"refs": None},
            {"refs": [pin(active)]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.change("revise", **(args | invalid))
        with self.assertRaises(ValueError):
            self.change("revise", **pin(active), reason="引用必须显式确认", source=source)
        self.assertEqual(self.service.view(self.pid)["version"], before)
        answer = self.change("revise", **args)
        self.assertEqual((answer["id"], answer["code"], answer["rev"]), (draft["id"], "K001", 3))
        self.assertEqual(self.change("revise", **args), answer)
        with self.assertRaises(Conflict):
            self.change("revise", **(args | {"source": "同一请求不得更改出处"}))
        self.restart()
        self.assertEqual(self.change("revise", **args), answer)
        (head,) = self.heads()
        self.assertEqual((head["state"], head["stale"], head["revalidatedRev"]), ("active", False, 3))
        self.assertEqual(
            (head["refs"], head["source"], head["sourceKey"]), ([], source, draft["sourceKey"])
        )
        self.assertFalse(self.preview(self.spec(include=[head["id"]]))["blockers"])
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        self.assertEqual(self.service.view(self.pid)["version"], before + 1)
        blob, _ = self.service.export(self.pid, before + 1)
        self.assertEqual(self.service.export(self.pid, before + 1)[0], blob)
        with ZipFile(BytesIO(blob)) as z:
            series = json.loads(z.read("knowledge.json"))["history"][draft["id"]]
            self.assertEqual([r["rev"] for r in series], [1, 2, 3])
            self.assertEqual((series[-1]["source"], series[-1]["refs"]), (source, []))
            self.assertTrue(series[-1]["usable"] and series[-1]["sourceLink"]["historical"])
            self.assertNotIn(draft["sourceKey"], z.read("knowledge.json").decode())
        self.assertEqual(len(self.calls), 3)

    def test_revalidate_accepted_worker_keeps_receipt_and_pins_new_baseline_after_restart(self):
        source = self.capture(state="active")
        self.dispatch(self.spec(include=[source["id"]]))
        self.drain()
        draft = self.drafts()[0]
        active = self.change("revise", **pin(draft), state="active", pinned=True, reason="核实")
        downstream = self.capture("下游", state="active", refs=[pin(active)])
        newer = self.change("revise", **pin(source), body="新版依据", reason="负载变化")
        self.assertTrue(self.preview(self.spec())["blockers"])
        foreign = self.capture(projectId=self.project("项目乙", PRIVATE), state="active")
        for invalid in (
            {},
            {"refs": [], "source": ""},
            {"refs": None},
            {"refs": [pin(source)]},
            {"refs": [pin(foreign)]},
            {"refs": [pin(downstream)]},
            {"refs": [pin(newer)], "reason": " "},
            {"refs": [pin(newer)], "revalidatedRev": 3},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.change("revise", **(dict(**pin(active), reason="重验") | invalid))
        args = dict(**pin(active), refs=[pin(newer)], reason="重验新版", requestId=uuid4().hex)
        revised = self.change("revise", **args)
        self.assertEqual(self.change("revise", **args), revised)
        self.assertEqual((revised["code"], revised["rev"]), (draft["code"], 3))
        self.restart()
        cards = self.service.history(self.pid, active["id"])["history"]
        self.assertEqual([c["stale"] for c in cards], [True, True, False])
        self.assertEqual(cards[-1]["sourceKey"], draft["sourceKey"])
        self.assertEqual(cards[-1]["revalidatedRev"], 3)
        self.assertEqual(cards[-1]["refs"], [pin(newer)])
        self.assertEqual(len(self.heads()), 3)
        self.assertTrue(self.head(downstream["id"])["stale"])
        self.assertFalse(self.preview(self.spec())["blockers"])
        blob, _ = self.service.export(self.pid, self.service.view(self.pid)["version"])
        with ZipFile(BytesIO(blob)) as z:
            archived = json.loads(z.read("knowledge.json"))["history"][draft["id"]]
            self.assertTrue(archived[-1]["sourceLink"]["historical"])
            self.assertTrue(archived[-1]["usable"])
            self.assertTrue(archived[0]["stale"])
            self.assertNotIn(draft["sourceKey"], z.read("knowledge.json").decode())
        self.change("revise", **pin(newer), body="再次换版", reason="二次")
        self.assertTrue(self.head(active["id"])["stale"])

    def test_revalidate_stale_distill_draft_removes_only_old_job_dependency(self):
        note = self.capture()
        self.dispatch(self.spec("distill", notes=[note["id"]]))
        self.drain()
        draft = self.drafts()[0]
        self.change("revise", **pin(note), reason="更新", body="更新的随手记")
        self.assertTrue(self.head(draft["id"])["stale"])
        with self.assertRaises(Conflict):
            self.change("activate", **pin(draft), reason="跳过重验")
        evidence = self.capture("经核对的新依据", state="active")
        new = self.change("revise", **pin(draft), refs=[pin(evidence)], reason="独立重验")
        self.assertFalse(self.head(new["id"])["stale"])
        self.assertEqual(self.head(new["id"])["state"], "draft")
        self.assertEqual(self.service.history(self.pid, note["id"])["impact"], [])
        self.assertTrue(self.preview(self.spec(notes=[new["id"]]))["blockers"])
        self.change("activate", **pin(new), reason="工程师核实")
        self.assertFalse(self.head(new["id"])["stale"])

    def test_revalidate_review_decision_keeps_material_link_and_retirement_final(self):
        ref = self.capture(state="active")
        record = dict(id="D-" + "a" * 32, rev=1, sha="b" * 64, title="材料", subject="电路")
        decision = self.service.record_decision(self.pid, record, "approve", "留版")
        active = self.change("revise", **pin(decision), state="active", reason="生效", refs=[pin(ref)])
        updated = self.change("revise", **pin(ref), body="新条件", reason="更新")
        self.assertTrue(self.head(active["id"])["stale"])
        new = self.change("revise", **pin(active), refs=[pin(updated)], reason="复核决定")
        self.assertFalse(self.head(active["id"])["stale"])
        self.assertEqual(self.service.state(self.pid)["cards"][0]["reviewId"], record["id"])
        self.assertEqual(self.service.record_decision(self.pid, record, "approve", "留版"), decision)
        retired = self.change("retire", **pin(new), reason="仅追溯")
        with self.assertRaises(Conflict):
            self.change("revise", **pin(retired), refs=[pin(updated)], reason="重验")

    def test_active_change_during_job_never_adopts_old_receipt(self):
        item = self.capture("初始依据", state="active")
        run = self.dispatch(self.spec(include=[item["id"]]))
        self.pause = True
        self.d.tick()
        try:
            self.assertTrue(self.entered.wait(2))
            self.change("revise", **pin(item), reason="负责人修改输入", body="新版依据")
        finally:
            self.release.set()
        self.drain()
        result = self.service.detail(self.pid, run["id"])
        self.assertTrue(result["stale"])
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.drafts())
        self.assertFalse(any(jobs.current(self.d.detail(k)) for k in run["ids"]))

    def test_new_mandatory_rule_before_first_call_preserves_inactive_history(self):
        run = self.dispatch(self.spec())
        self.capture(RULE, kind="rule", state="active")
        self.drain()
        self.assertFalse(self.calls)
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        self.assertFalse(self.drafts())

    def test_missing_draft_is_recovered_from_receipt_only(self):
        def unavailable(*args, **kwargs):
            raise ValueError("synthetic intake failure")

        self.service.normalizer = unavailable
        run = self.dispatch(self.spec())
        self.drain()
        self.assertFalse(self.drafts())
        self.assertEqual(self.d.detail(run["ids"][-1])["state"], "done")
        self.assertIn(run["ids"][-1], self.service.state(self.pid)["failures"])
        self.assertIn(run["ids"][-1], self.service.state()["failures"])
        for _ in range(2):
            self.restart()
            self.drain()
            self.assertEqual(len(self.drafts()), 1)
            self.assertEqual(len(self.calls), 3)

    def test_recover_invokes_archive_repair_without_any_work_cards(self):
        with patch.object(self.service.reviews, "recover_archives", create=True) as repair:
            self.service.recover()
            repair.assert_called_once_with()

    def stage_delivery(self, note):
        tid, = self.dispatch(self.spec("distill", notes=[note["id"]]))["ids"]
        key = uuid4().hex[:24]
        self.d.change(lambda: self.d._start(self.d.rows[tid], key))
        response = agent_response(deliverable=DELIVERY, needs_decision=False, decision="", next_step="复查")
        self.d._stage(key, tid, dict(response=response))
        return tid, self.d.pending_dir / (key + ".json")

    def test_busy_guard_keeps_original_staged_receipt_until_verified_without_resending(self):
        tid, path = self.stage_delivery(self.capture())
        raw = path.read_bytes()
        self.restart()
        pending = self.d._pending[tid]
        with patch.object(jobs, "time") as clock:
            clock.monotonic.return_value = 10
            with patch.object(self.d, "core_guard", None):
                self.d.tick()
            self.assertIs(self.d._pending[tid], pending)
            self.assertEqual(path.read_bytes(), raw)
            clock.monotonic.return_value = 11
            with patch.object(self.service.store, "view", side_effect=core_service.core_store.StorageError) as read:
                self.d.tick()
                self.d.tick()
                read.assert_called_once()
                self.assertIn("自动重试", self.d.warning)
                self.assertIs(self.d._pending[tid], pending)
                self.assertEqual(path.read_bytes(), raw)
                self.assertFalse(self.d.rows[tid].get("staleSource"))
                self.assertEqual(self.d.rows[tid]["state"], "running")
            clock.monotonic.return_value = 17
            self.d.tick()
        self.assertEqual(self.d.rows[tid]["state"], "done")
        self.assertFalse(self.d.warning or self.d._pending or path.exists())
        self.assertEqual(len(self.drafts()), 1)
        self.assertFalse(self.calls)

    def test_drawing_storage_error_is_not_a_changed_basis(self):
        proposal = dict(subject="VREF", title="参考设计", summary="核对偏置", baseHash="")
        item = self.change("stage", proposal=proposal)
        tid = self.dispatch(self.spec(basis=drawing_key(item)))["ids"][0]
        with (
            patch.object(self.service.reviews.gate, "detail", side_effect=core_service.design_gate.StorageError),
            self.assertRaises(core_service.core_jobs.GuardUnavailable),
        ):
            self.d._core_conflict(self.d.rows[tid])
        self.assertFalse(self.d._core_conflict(self.d.rows[tid]))

    def test_dispatcher_retries_only_the_guard_after_live_delivery(self):
        tid, = self.dispatch(self.spec("distill", notes=[self.capture()["id"]]))["ids"]
        delivered = threading.Event()
        self.d.core_delivery = lambda key: delivered.set() if key == tid else None
        with patch.object(
            self.d, "core_guard", side_effect=["", core_service.core_jobs.GuardUnavailable(), ""]
        ) as guard:
            thread = threading.Thread(target=self.d.serve)
            thread.start()
            try:
                self.assertTrue(delivered.wait(4))
            finally:
                self.d.close()
                thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(guard.call_count, 3)
        self.assertEqual((len(self.calls), self.d.rows[tid]["state"]), (1, "done"))
        self.assertFalse(self.d._pending or list(self.d.pending_dir.iterdir()))

    def test_unreadable_vault_cannot_release_or_invalidate_a_durable_receipt(self):
        tid, path = self.stage_delivery(self.capture())
        self.restart()
        vault = self.service.router.vault_file
        vault.write_bytes(b"bad vault")
        self.d.tick()
        self.assertTrue(path.is_file())
        self.assertIn(tid, self.d._pending)
        self.assertFalse(self.d.rows[tid].get("staleSource"))
        self.service.router.clear_key("gemini")
        self.restart()
        self.d.tick()
        self.assertEqual(self.d.rows[tid]["state"], "done")
        self.assertFalse(self.calls or path.exists())

    def test_missing_search_results_are_not_resealed_and_replayed(self):
        tid = self.dispatch(self.spec())["ids"][0]
        command = dict(action="search_knowledge", queries=["test"], card_codes=[])
        with patch.object(self.d, "_flush"):
            with patch.object(self.d, "execute", return_value=agent_response(**command)):
                self.d.tick()
                self.wait()
        key, output = self.d._pending[tid]
        del output["agentState"]["turns"][-1]["result"]
        self.d._stage(key, tid, output)
        self.restart()
        self.drain()
        self.assertEqual(self.d.rows[tid]["state"], "failed")
        self.assertNotIn("agentState", self.d.rows[tid])
        self.assertFalse(self.calls or self.d._pending)

    def test_bad_checkpoint_and_missing_fields_fail_only_affected_cards(self):
        first, bad = self.stage_delivery(self.capture("甲"))
        second, good = self.stage_delivery(self.capture("乙"))
        receipt = json.loads(bad.read_bytes())
        receipt["output"] = dict(agentState={}, refs=[{}])
        bad.write_text(json.dumps(receipt), encoding="utf-8")
        self.restart()
        self.assertEqual(self.d.rows[first]["state"], "failed")
        self.assertFalse(bad.exists())
        self.assertFalse(self.d.rows[first].get("staleSource"))
        self.d.tick()
        self.assertEqual(self.d.rows[second]["state"], "done")
        self.assertFalse(good.exists() or self.d._pending or self.calls)
        third, path = self.stage_delivery(self.capture("丙"))
        self.restart()
        self.d._pending[third][1]["agentStep"] = {}
        self.d.tick()
        self.assertEqual(self.d.rows[third]["state"], "failed")
        self.assertFalse(path.exists() or self.d._pending or self.calls)

    def test_crash_during_answered_turn_stops_and_retries_from_exact_answer(self):
        tid = self.dispatch(self.spec())["ids"][0]
        question = agent_response(
            action="ask_engineer", question="按哪组工况核验？", why="边界不同", multi_select=False,
            options=[dict(id="A", label="低温", tradeoff="启动"), dict(id="B", label="高温", tradeoff="泄漏")],
        )
        with patch.object(self.d, "execute", return_value=question):
            self.drain()
        card = self.d.rows[tid]
        self.change("answerChoice", **pin(card), selectedOptionIds=["B"], customText="额外复查")
        before = deepcopy(card["agentState"])
        self.d.change(lambda: self.d._start(card, "a" * 24))
        self.restart()
        row = self.d.rows[tid]
        self.assertEqual((row["state"], row["agentState"], row["agentSeal"]),
                         ("stopped", before, card["agentSeal"]))
        self.assertFalse(row.get("pendingChoice"))
        self.drain()
        self.assertFalse(self.calls)
        self.step(tid, "retry")
        self.drain()
        resumed = self.calls[0]["本轮步骤"]
        self.assertEqual((resumed["step"], resumed["history"]), (2, before["turns"]))
        self.assertEqual(resumed["history"][-1]["selectedOptionIds"], ["B"])
        self.assertEqual((row["attempts"], row["state"]), (1, "done"))

    def test_review_correction_discards_dependent_followup_before_changing_mode(self):
        root, design, review, final = self.dispatch(self.spec("design", workers=["design"]))["ids"]
        for _ in range(2):
            self.d.tick()
            self.wait()
        key = "b" * 24
        self.d.change(lambda: self.d._start(self.d.rows[review], key))
        self.step(design, "ask")
        search = agent_response(action="search_knowledge", queries=["补充条件"])
        with patch.object(self.d, "execute", return_value=search):
            self.d.tick()
            self.wait()
        card = self.d.rows[design]
        self.assertEqual(card["mode"], "ask")
        self.assertIn("agentState", card)
        output = agent_response(report="复验", fixes=[dict(task=root, reason="修正依据")])
        with self.d.lock:
            self.d._pending[review] = (key, {"response": output})
            self.d._flush(review)
        self.assertEqual((card["state"], card["mode"]), ("waiting", "normal"))
        self.assertFalse({"agentState", "pendingChoice", "agentSeal"} & card.keys())
        self.assertTrue(any(e.get("discard_question") for e in card["history"]))
        self.assertFalse(self.d._core_conflict(card))
        self.drain()
        self.assertEqual(self.d.rows[final]["state"], "done")

    def test_failure_change_only_refreshes_state_cursor(self):
        run = self.dispatch(self.spec())
        self.drain()
        who = run["ids"][-1]
        original = self.service.state(self.pid)
        with patch.object(self.service, "normalizer", side_effect=ValueError("synthetic")):
            self.service.on_delivery(who)
        changed = self.service.state(self.pid, original["cursor"])
        self.assertIsNotNone(changed)
        self.assertIn(who, changed["failures"])
        self.service.on_delivery(who)
        resolved = self.service.state(self.pid, changed["cursor"])
        self.assertIsNotNone(resolved)
        self.assertFalse(resolved["failures"])
        self.assertEqual(original["version"], resolved["version"])
        self.assertEqual(len(self.drafts()), 1)

    def test_unprocessed_confirmed_run_is_not_sent_automatically_after_reopening(self):
        run = self.dispatch(self.spec())
        self.restart()
        self.drain()
        self.assertFalse(self.calls)
        key = run["ids"][0]
        self.assertEqual(self.d.detail(key)["state"], "stopped")
        with self.assertRaises(ValueError):
            self.step(key, "retry", confirmed=False)
        self.step(key, "retry")
        self.drain()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(self.drafts()), 1)

    def test_distill_stays_a_draft_until_approved_and_tracks_human_input(self):
        note = self.capture()
        run = self.dispatch(self.spec("distill", notes=[note["id"]]))
        self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["phase"], "manual")
        draft = self.drafts()[0]
        self.assertEqual(draft["refs"], [])
        impacted = self.service.history(self.pid, note["id"])["impact"]
        self.assertEqual([r["path"] for r in impacted], [[note["id"], draft["id"]]])
        self.change("revise", **pin(note), body="工程师修改原意见", reason="更新条件")
        self.assertTrue(self.head(draft["id"])["stale"])
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
        self.assertEqual(self.service.history(self.pid, note["id"])["impact"], impacted)
        with self.assertRaises(ValueError):
            self.change("activate", **pin(draft), reason="不得激活旧稿")

    def test_accepting_a_decision_request_is_not_an_engineering_decision(self):
        self.approval = True
        run = self.dispatch(self.spec())
        self.drain()
        final = run["ids"][-1]
        self.assertEqual(self.d.detail(final)["state"], "review")
        self.assertFalse(self.drafts())
        for middle in run["ids"][:-1]:
            with self.assertRaises(ValueError):
                self.step(middle, "approve")
        with self.assertRaises(ValueError):
            self.step(final, "approve", confirmed=False)
        self.step(final, "approve", note="仅接收材料，待另行确认方向")
        self.assertEqual(self.d.detail(final)["state"], "approved")
        self.assertFalse(self.heads())
        self.assertIn("决定", self.service.state(self.pid)["failures"][final])
        with self.assertRaises(ValueError):
            self.change("collect", job=final, version=1, confirmed=True)
        self.restart()
        self.assertFalse(self.heads())
        self.assertIn("决定", self.service.state(self.pid)["failures"][final])
        self.assertEqual(len(self.calls), 3)
        decision = self.capture(
            "已选定先核对输入边界", kind="decision", state="active", reason="工程师明确选定"
        )
        self.assertEqual(self.head(decision["id"])["origin"], "human")

    def test_explicit_return_of_decision_request_creates_a_revised_draft_only(self):
        self.approval = True
        run = self.dispatch(self.spec())
        self.drain()
        self.approval = False
        final = run["ids"][-1]
        self.step(final, "return", note="工程师选择先复查输入边界，按此修订")
        self.drain()
        self.assertEqual(len(self.drafts()), 1)
        self.assertEqual(self.d.detail(final)["state"], "done")
        self.assertIn(f"job|{final}|2|", self.drafts()[0]["sourceKey"])
        self.assertEqual(len(self.calls), 4)

    def test_aborted_followup_rechecks_delivery_and_drawing_against_original_digest(self):
        source = self.capture("原版条件", state="active")
        run = self.dispatch(self.spec(include=[source["id"]]))
        self.drain()
        draft, = self.drafts()
        step = self.service.detail(self.pid, run["id"])["steps"][-1]
        drawing = self.change("stage", proposal=dict(
            subject="VREF", title="候选方案", summary="复核偏置", sourceJob=step["id"],
            sourceRev=step["resultVersion"], sourceHash=step["resultHash"]))
        self.capture("后续固定依据", state="active", pinned=True)
        self.step(step["id"], "ask")
        changed = self.service.store.view(self.pid)
        next(c for c in changed["cards"] if c["id"] == source["id"])["body"] = "同版异文"
        with patch.object(self.service.store, "view", return_value=changed):
            self.drain()
            self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])
            self.assertFalse(self.service.reviews.detail(self.pid, drawing["id"])["sourceCurrent"])
        self.assertEqual(len(self.calls), 3)
        self.step(step["id"], "approve")
        self.assertFalse(self.head(draft["id"])["stale"])
        self.assertTrue(self.service.reviews.detail(self.pid, drawing["id"])["sourceCurrent"])

    def test_followup_does_not_temporarily_invalidate_original_card_or_export(self):
        run = self.dispatch(self.spec())
        self.drain()
        final = run["ids"][-1]
        draft = self.drafts()[0]
        active = self.change("activate", **pin(draft), reason="核对后启用")
        child = self.capture("引用原交付", state="active", refs=[pin(active)])
        self.step(final, "ask")
        self.assertEqual(self.d.rows[final]["state"], "queued")
        self.assertFalse(self.head(child["id"])["stale"])
        self.pause = True
        self.d.tick()
        try:
            self.assertTrue(self.entered.wait(4))
            self.assertEqual(self.d.rows[final]["state"], "running")
            snapshot = self.service.view(self.pid)
            self.assertFalse(any(c["stale"] for c in snapshot["cards"]))
            blob, _ = self.service.export(self.pid, snapshot["version"])
            with ZipFile(BytesIO(blob)) as z:
                index = json.loads(z.read("index.json"))
            self.assertFalse(any(c["stale"] for c in index["cards"]))
        finally:
            self.release.set()
        self.drain()
        self.assertEqual(jobs.current(self.d.rows[final])["version"], 1)
        self.step(final, "return")
        self.assertTrue(self.head(child["id"])["stale"])

    def test_supplementary_search_retry_and_receipts_are_isolated_from_delivery(self):
        run = self.dispatch(self.spec())
        self.drain()
        final = run["ids"][-1]
        draft = self.drafts()[0]
        extra = self.capture("仅供补充答复的条件", state="active")
        search = agent_response(action="search_knowledge", card_codes=[extra["code"]])
        with patch.object(self.d, "execute", side_effect=[search, TimeoutError()]):
            self.step(final, "ask")
            self.drain()
        row = self.d.rows[final]
        self.assertEqual((row["state"], row["mode"]), ("failed", "ask"))
        self.assertEqual(core_service.core_jobs.question_refs(row), [pin(extra)])
        self.assertFalse(row.get("coreDynamicRefs"))
        self.assertFalse(self.head(draft["id"])["stale"])
        self.restart()
        self.step(final, "retry")
        self.drain()
        row = self.d.rows[final]
        self.assertEqual(row["history"][-1]["kind"], "answer")
        self.assertEqual(sum(e["kind"] == "retry" for e in row["history"]), 1)
        public = self.service.detail(self.pid, run["id"])["steps"][-1]
        self.assertEqual(sum(e["kind"] == "retry" for e in public["history"]), 1)
        self.assertFalse(core_service.core_jobs.question_refs(row))
        self.assertIn(extra["code"] + "@r1", str(row["agentSteps"]))
        self.assertEqual(self.change("collect", job=final, version=1, confirmed=True)["id"], draft["id"])
        self.restart()
        self.assertEqual(self.change("collect", job=final, version=1, confirmed=True)["id"], draft["id"])
        self.change("retire", **pin(extra), reason="附加材料已作废")
        self.assertFalse(self.service.detail(self.pid, run["id"])["stale"])
        self.assertFalse(self.head(draft["id"])["stale"])
        self.assertEqual(self.service.history(self.pid, extra["id"])["affected"], [])

    def test_expired_supplementary_input_stops_only_the_question_before_resuming(self):
        run = self.dispatch(self.spec())
        self.drain()
        final = run["ids"][-1]
        draft = self.drafts()[0]
        extra = self.capture("临时补充的材料", state="active")
        search = agent_response(action="search_knowledge", card_codes=[extra["code"]])
        with patch.object(self.d, "execute", return_value=search) as model:
            self.step(final, "ask")
            self.d.tick()
            self.wait()
            self.assertEqual(core_service.core_jobs.question_refs(self.d.rows[final]), [pin(extra)])
            self.change("retire", **pin(extra), reason="本次追问已失去依据")
            self.drain()
            self.assertEqual(model.call_count, 1)
        self.assertEqual(self.d.rows[final]["state"], "done")
        self.assertNotIn("agentState", self.d.rows[final])
        self.assertFalse(self.head(draft["id"])["stale"])
        self.assertFalse(self.service.detail(self.pid, run["id"])["stale"])

    def test_revising_delivery_keeps_prior_draft_for_trace_but_marks_it_outdated(self):
        run = self.dispatch(self.spec())
        self.drain()
        old = self.drafts()[0]
        final = run["ids"][-1]
        with self.assertRaises(ValueError):
            self.step(final, "return", rev=1)
        self.step(final, "return", note="请重新确定边界")
        self.drain()
        self.assertEqual(len(self.calls), 4)
        drafts = self.drafts()
        self.assertEqual(len(drafts), 2)
        latest = next(c for c in drafts if c["id"] != old["id"])
        self.assertTrue(self.head(old["id"])["stale"])
        self.assertFalse(latest["stale"])
        self.assertIn(f"job|{final}|2|", latest["sourceKey"])
        self.assertIn("修订稿", jobs.body(self.d.detail(final)))

    def test_superseded_drawing_stales_completed_run_derived_cards_and_recollection(self):
        proposal = dict(subject="VREF", title="候选方案", summary="复核偏置")
        material = self.change("stage", proposal=proposal)
        run = self.dispatch(self.spec(basis=drawing_key(material)))
        self.drain()
        active = self.change("activate", **pin(self.drafts()[0]), reason="按原版核对")
        child = self.capture("传递依赖", state="active", refs=[pin(active)])
        self.assertFalse(self.head(child["id"])["stale"])
        self.change("stage", proposal=dict(proposal, **pin(material), summary="已改变偏置"))
        gate = self.service.reviews.gate
        with patch.object(gate, "view", wraps=gate.view) as listing, patch.object(
            gate, "detail", side_effect=AssertionError("must not load per-step geometry")
        ):
            state = self.service.state(self.pid)
        listing.assert_called_once_with(self.pid)
        self.assertTrue(state["runs"][0]["stale"])
        self.assertTrue(all(row["stale"] for row in state["runs"][0]["steps"]))
        self.assertTrue(self.head(active["id"])["stale"])
        self.assertTrue(self.head(child["id"])["stale"])
        with self.assertRaises(Conflict):
            self.change("collect", job=run["ids"][-1], version=1, confirmed=True)
        blob, _ = self.service.export(self.pid, state["version"])
        with ZipFile(BytesIO(blob)) as z:
            self.assertEqual(json.loads(z.read("index.json"))["counts"]["staleRuns"], 1)

    def test_candidate_iterated_by_one_pinned_run_does_not_preserve_other_runs(self):
        proposal = dict(subject="VREF", title="候选方案", summary="原偏置")
        material = self.change("stage", proposal=proposal)
        basis = drawing_key(material)
        own = self.dispatch(self.spec(basis=basis))
        self.drain()
        unrelated = self.dispatch(self.spec(basis=basis, task="独立复查偏置"))
        self.drain()
        step = self.service.detail(self.pid, own["id"])["steps"][0]
        source = dict(sourceJob=step["id"], sourceRev=step["resultVersion"], sourceHash=step["resultHash"])
        revised = self.change("stage", proposal=dict(
            proposal, **pin(material), summary="根据本轮修订", replaceSourceHash=material["sha"], **source
        ))
        for state in ("proposed", "approved"):
            if state == "approved":
                self.change("decide", **pin(revised), sha=revised["sha"], decision="approve",
                            confirmed=True, ackUnknown=True, note="核对此版")
            with self.subTest(state=state):
                status = {r["id"]: r["stale"] for r in self.service.state(self.pid)["runs"]}
                self.assertEqual(status, {own["id"]: False, unrelated["id"]: True})
                cards = {
                    c["sourceKey"].split("|")[1]: c["stale"]
                    for c in self.drafts() if c["sourceKey"].startswith("job|")
                }
                self.assertEqual(cards, {own["ids"][-1]: False, unrelated["ids"][-1]: True})
        with patch.dict(jobs.current(self.d.rows[step["id"]]), text="来源摘要不再匹配"):
            self.assertTrue(self.service.detail(self.pid, own["id"])["stale"])

    def test_later_approval_preserves_existing_milestone_for_completed_work(self):
        def approve(base=""):
            proposal = dict(subject="VREF", title="里程碑", summary="复核偏置", baseHash=base)
            item = self.change("stage", proposal=proposal)
            return self.change("decide", **pin(item), sha=item["sha"], decision="approve",
                               confirmed=True, ackUnknown=True, note="核准本版")

        original = approve()
        run = self.dispatch(self.spec(basis=drawing_key(original)))
        self.drain()
        draft = next(c for c in self.drafts() if c["sourceKey"].startswith("job|"))
        approve(original["sha"])
        gate = self.service.reviews.gate
        with patch.object(gate, "detail", wraps=gate.detail) as detail:
            self.assertFalse(self.service.state(self.pid)["runs"][0]["stale"])
        detail.assert_called_once_with(self.pid, original["id"], original["rev"])
        self.assertFalse(self.service.detail(self.pid, run["id"])["stale"])
        self.assertFalse(self.head(draft["id"])["stale"])
        with self.assertRaises(Conflict):
            self.preview(self.spec(basis=drawing_key(original)))

    def test_paused_demand_rechecks_ticket_and_responsible_domain_before_answer(self):
        key = "DMD-" + uuid4().hex
        ticket = dict(id=key, state="accepted", toDomain="circuit")
        member = "M-" + uuid4().hex
        roster = {member: dict(memberId=member, domains=["circuit", "layout"])}
        with self.service.store._open(write=True) as db:
            core_service.core_collab._schema(db)
            db.execute("INSERT INTO collab_rooms VALUES(?,?,?,?,?,?,?,?,?)",
                       (self.pid, "R-" + uuid4().hex, member, member, "127.0.0.1", 0, json.dumps(roster), 1, 1))
            db.execute("INSERT INTO collab_demands VALUES(?,?,?,?,?,?)",
                       (self.pid, key, member, "layout", "D001", json.dumps(ticket)))
        question = agent_response(
            action="ask_engineer", question="采用哪组工况？", why="复验条件不同",
            options=[dict(id="A", label="低温", tradeoff="验证启动"),
                     dict(id="B", label="高温", tradeoff="验证泄漏")], multi_select=False,
        )
        with patch.dict(self.service.collab.rooms, {self.pid: object()}), patch.object(
            self.d, "execute", return_value=question
        ) as model:
            work = self.dispatch(self.spec(demandId=key))
            self.drain()
            task = self.d.rows[work["ids"][0]]
            self.assertEqual(task["state"], "asking")
            self.assertFalse(self.d._core_conflict(task))
            with self.service.store._open(write=True) as db:
                db.execute("UPDATE collab_demands SET data=?", (json.dumps(dict(ticket, state="clarify")),))
            self.assertTrue(self.d._core_conflict(task))
            with self.service.store._open(write=True) as db:
                db.execute("UPDATE collab_demands SET id=?", ("DMD-" + uuid4().hex,))
            self.assertTrue(self.d._core_conflict(task))
            with self.service.store._open(write=True) as db:
                db.execute("UPDATE collab_demands SET id=?", (key,))
                db.execute("UPDATE collab_demands SET data=?", (json.dumps(ticket),))
                roster[member]["domains"] = ["layout"]
                db.execute("UPDATE collab_rooms SET roster=?", (json.dumps(roster),))
            with self.assertRaises(ValueError):
                self.change("answerChoice", **pin(task), selectedOptionIds=["A"])
            self.drain()
            self.assertTrue(task["staleSource"])
            self.assertNotIn("pendingChoice", task)
            self.assertEqual(model.call_count, 1)

    def test_project_isolation_export_manifest_and_immutable_version_selection(self):
        other = self.project("另一合成项目", PRIVATE)
        foreign = self.capture(PRIVATE, projectId=other, state="active")
        own = self.capture("隔离依据", state="active")
        run = self.dispatch(self.spec(include=[own["id"]]))
        self.drain()
        final = run["ids"][-1]
        self.assertFalse(self.service.state(other)["runs"])
        self.assertNotIn(PRIVATE, json.dumps(self.service.state(self.pid), ensure_ascii=False))
        self.assertTrue(self.preview(self.spec(include=[foreign["id"]]))["blockers"])
        for op in (
            lambda: self.service.history(other, own["id"]),
            lambda: self.service.detail(other, run["id"]),
            lambda: self.step(final, "approve", projectId=other),
            lambda: self.change("collect", projectId=other, job=final, version=1, confirmed=True),
        ):
            with self.assertRaises(ValueError):
                op()
        version = self.service.view(self.pid)["version"]
        blob, name = self.service.export(self.pid, version)
        self.assertEqual(name, f"knowledge-{self.pid}-v{version}.zip")
        with ZipFile(BytesIO(blob)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(
                set(z.namelist()),
                {"index.json", "knowledge.json", "从这里继续.md", "版本与复验.md", "SHA256SUMS.txt"},
            )
            for row in z.read("SHA256SUMS.txt").decode().splitlines():
                expected, path = row.split("  ", 1)
                self.assertEqual(sha256(z.read(path)).hexdigest(), expected)
            self.assertNotIn(PRIVATE, "".join(z.read(f).decode() for f in z.namelist()))
            index = json.loads(z.read("index.json"))
            archive = json.loads(z.read("knowledge.json"))
            self.assertFalse(index["engineeringApproval"])
            self.assertEqual(index["counts"]["runs"], 1)
            self.assertEqual(archive["history"][own["id"]][0]["body"], "隔离依据")
        self.change("goal", rev=1, goal="修改后的项目目标", reason="项目负责人确认")
        with self.assertRaises(Conflict):
            self.service.export(self.pid, version)
        self.assertTrue(self.service.detail(self.pid, run["id"])["stale"])

    def test_export_trims_only_positive_out_of_range_local_pins(self):
        ref = self.capture("运行中查阅的依据", state="active", tags=[])
        foreign = self.capture("其他项目依据", projectId=self.project("乙", PRIVATE), state="active")
        run = self.dispatch(self.spec(exclude=[ref["id"]]))
        task = self.d.rows[run["ids"][0]]
        version = self.service.view(self.pid)["version"]
        missing = dict(pin(ref), rev=3)
        with patch.dict(task, coreDynamicRefs=[missing]):
            blob, _ = self.service.export(self.pid, version)
            with ZipFile(BytesIO(blob)) as archive:
                exported, = json.loads(archive.read("index.json"))["runs"]
            step = exported["steps"][0]
            self.assertTrue(exported["stale"] and step["needsReview"])
            self.assertEqual(step["coreDynamicRefs"], [])
            self.assertEqual(task["coreDynamicRefs"], [missing])
        for invalid in (pin(foreign), *(dict(pin(ref), rev=rev) for rev in (0, -1, True, "3"))):
            with self.subTest(invalid=invalid), patch.dict(task, coreRefs=[invalid]):
                with self.assertRaisesRegex(ValueError, "修订号|缺失修订或其他项目"):
                    self.service.export(self.pid, version)

    def test_cross_project_personal_codes_and_export_omit_notes_used_only_by_a_job(self):
        other = self.project("项目乙", "独立项目")
        private = self.capture(PRIVATE, projectId=other, library="personal", state="active",
                               title="独立备忘", tags=[])
        included = self.capture("公开引用的本人测量", library="personal", state="active")
        project = self.capture("项目依据", state="active", refs=[pin(included)])
        self.assertEqual(private["code"], "M001")
        run = self.dispatch(self.spec(include=[private["id"], project["id"]]))
        self.assertTrue(any(pin(private) in self.d.rows[key]["coreRefs"] for key in run["ids"]))
        before = self.service.view(self.pid)
        blob, _ = self.service.export(self.pid, before["version"])
        with ZipFile(BytesIO(blob)) as z:
            index = json.loads(z.read("index.json"))
            archive = json.loads(z.read("knowledge.json"))
            raw = "".join(z.read(f).decode() for f in z.namelist())
            for token in (private["id"], private["code"], PRIVATE):
                self.assertNotIn(token, raw)
        self.assertEqual(set(archive["history"]), {included["id"], project["id"]})
        self.assertTrue(index["runs"][0]["stale"])
        self.assertTrue(any(step["needsReview"] for step in index["runs"][0]["steps"]))
        self.assertTrue(any(pin(private) in self.d.rows[key]["coreRefs"] for key in run["ids"]))
        self.assertEqual(self.service.view(self.pid), before)
        self.d.enabled = False
        plan = self.service.operate(dict(action="planTask", projectId=self.pid, idea="核对 M001"))
        self.assertEqual(plan["plan"]["include"][0], private["id"])

    def test_export_ignores_another_projects_changes_but_poll_cursor_updates(self):
        other = self.project("另一个项目", PRIVATE)
        self.capture("独立项目记录", state="active")
        before = self.service.state(self.pid)
        original = core_service.core_export.build_export
        expected = self.service.export(self.pid, before["version"])

        def modified(*args):
            self.change("goal", projectId=other, rev=1, goal="无关项目变更")
            return original(*args)

        with patch.object(core_service.core_export, "build_export", side_effect=modified):
            self.assertEqual(self.service.export(self.pid, before["version"]), expected)
        self.assertIsNotNone(self.service.state(self.pid, before["cursor"]))

    def test_export_refuses_concurrent_revision_during_packaging(self):
        self.capture("已选择的当前材料", state="active")
        version = self.service.view(self.pid)["version"]
        original = core_service.core_export.build_export

        def modified(*args):
            archive = original(*args)
            self.capture("打包过程中提交的新材料")
            return archive

        with patch.object(core_service.core_export, "build_export", side_effect=modified):
            with self.assertRaises(Conflict):
                self.service.export(self.pid, version)


if __name__ == "__main__":
    unittest.main(verbosity=2)
