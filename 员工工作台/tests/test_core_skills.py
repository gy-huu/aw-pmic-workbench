"""Offline integration of the global skill library and the existing worker queue."""

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_agent
import core_jobs
import core_service
import core_skills
import core_store
import jobs
import runner
import server
import test_core_jobs as queue


def document(name="buck-review", roles="[research, design]", body="核对环路带宽。"):
    return f'---\nname: "{name}"\ndescription: \'Review: design\'\nroles: {roles}\n---\n{body}'


def package(entries):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        for name, body in entries:
            archive.writestr(name, body)
    return data.getvalue()


class GlobalSkills(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls = []
        self.desk = jobs.Desk(self.root / "desk", execute=self.fake, enabled=True)
        self.addCleanup(self.desk.close)
        self.svc = core_service.CoreService(self.desk, pmic_only=True)
        self.addCleanup(self.svc.close)
        self.library = self.svc.skills
        self.pid = self.call("project", name="验证项目", goal="检查电流与带宽")["id"]
        self.spec = dict(projectId=self.pid, flow="technical", task="技术预研", deliveryTarget="analysis")

    def call(self, action, **fields):
        fields.setdefault("requestId", uuid4().hex)
        return self.svc.operate(dict(action=action, **fields))

    def read(self, query):
        http = SimpleNamespace(path="/api/core?read=" + query, server=SimpleNamespace(core=lambda: self.svc),
                               reply=lambda status, answer, **kw: (status, answer))
        return server.Http.core_api(http)

    def upload(self, content, **fields):
        name = "SKILL.md" if isinstance(content, str) else "bundle.zip"
        payload = content.encode() if isinstance(content, str) else content
        return self.call("importSkill", fileName=name, contentBase64=b64encode(payload).decode(), **fields)["skill"]

    def dispatch(self, spec):
        preview = self.svc.preview(spec)
        self.assertFalse(preview["blockers"])
        return self.call("dispatch", spec=spec, digest=preview["digest"], confirmed=True)

    def drain(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.desk.tick()
            with self.desk.lock:
                if not self.desk.active and not self.desk._pending and self.desk.select() is None:
                    return
            time.sleep(0.004)
        self.fail("isolated queue did not settle")

    def fake(self, prompt, step, stop, schema):
        packet = json.loads(prompt.split("工作包 JSON\n", 1)[1])
        self.calls.append((packet, schema))
        if packet["phase"] == "check":
            return queue.response(dict(report="核对完成", fixes=[]))
        turns = packet["本轮步骤"]["history"]
        if len(turns) < 2:
            return queue.response(dict(action="use_skill", skill_name="buck-review",
                                       skill_ref="references/bounds.txt" if turns else ""))
        return queue.response("报告中注明校验条件。")

    def test_global_crud_replay_cursor_and_project_closure(self):
        initial = self.svc.state(self.pid)
        self.assertEqual(initial["skills"], [])
        req = uuid4().hex
        a = self.upload(document(), requestId=req)
        self.assertEqual(self.upload(document(), requestId=req), a)
        self.assertEqual(set(a), {"id", "name", "description", "enabled", "roles", "rev", "chars",
                                  "refFiles", "updatedAt", "origin"})
        self.assertTrue(a["enabled"])
        self.assertEqual((a["origin"], a["rev"], a["roles"]), ("upload", 1, ["research", "design"]))
        current = self.svc.state(self.pid, initial["cursor"])
        self.assertEqual(current["skills"], [a])
        self.assertIsNone(self.svc.state(self.pid, current["cursor"]))
        sid = a["id"]
        root = self.svc.store.root / "skills"
        self.assertTrue((root / "registry.json").is_file())
        self.assertEqual((root / sid / "SKILL.md").read_text(encoding="utf-8"), document())
        code, result = self.read("skill&id=" + sid)
        self.assertEqual(code, 200)
        self.assertEqual(result["skill"], dict(a, markdown=document(), body="核对环路带宽。", references=[]))
        self.assertEqual(self.read("skill&id=../registry.json")[0], 400)
        b = self.upload(document("BUCK_review", '"research, layout"'))
        self.assertEqual((b["id"], b["rev"], b["roles"]), (sid, 2, ["research", "layout"]))
        c = self.call("saveSkill", id=sid, name="Loop", description="小信号", body="校验单位", roles=[])["skill"]
        self.assertEqual((c["origin"], c["rev"], c["roles"]), ("manual", 3, []))
        d = self.call("toggleSkill", id=sid, enabled=False)["skill"]
        self.assertFalse(d["enabled"])
        self.call("archiveAndDeleteProject", projectId=self.pid, confirmName="验证项目")
        reopened = core_skills.SkillLibrary(root, self.svc._protect_material)
        self.assertEqual(reopened.summaries(), [d])
        self.assertEqual(reopened.get(sid)["body"], "校验单位")
        self.assertEqual(self.call("deleteSkill", id=sid), dict(ok=True, id=sid))
        self.assertFalse((root / sid).exists())
        self.assertFalse(self.svc.state()["skills"])

    def test_markdown_roles_quoting_and_field_limits(self):
        for raw in ("'research, design'", '[research, "design"]', "\n  - research\n  - 'design'"):
            a = self.upload(document(roles=raw, body="测" * 48000))
            self.assertEqual((a["roles"], a["chars"]), (["research", "design"], 48000))
        plain = "---\r\nname: plain\r\ndescription: >-\r\n  phase\r\n  margin\r\n---\r\n正文"
        b = self.call("saveSkill", markdown=plain)["skill"]
        self.assertEqual((b["description"], b["roles"]), ("phase margin", []))
        for bad in ("no header", document(roles="invalid"), document(name="a" * 65),
                    document(body="x" * 48001), document().replace("Review: design", "x" * 601),
                    document().replace("roles:", "extra: " + "x" * 50000 + "\nroles:")):
            with self.assertRaises(ValueError):
                self.upload(bad)

    def test_duplicate_slug_needs_current_revision_for_manual_save(self):
        original = self.upload(document())
        edits = dict(name="BUCK_review", description="环路", body="核对单位")
        for extra in ({}, dict(expectedRev=None), dict(expectedRev=2), dict(expectedRev=True)):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "该名称已由其他技能使用。"):
                self.call("saveSkill", **edits, **extra)
        self.assertEqual(self.library.summaries(), [original])
        edited = self.call("saveSkill", **edits, expectedRev=1)["skill"]
        with self.assertRaises(core_store.Conflict):
            self.upload(document(), expectedRev=1)
        self.assertEqual(self.library.summaries(), [edited])
        imported = self.upload(document(), expectedRev=2)
        self.assertEqual((imported["id"], imported["rev"]), (original["id"], 3))

    def test_disabled_skill_stays_disabled_until_explicitly_enabled(self):
        original = self.upload(document(), enabled=False)
        sid = original["id"]
        edited = self.call("saveSkill", id=sid, body="检查极点", expectedRev=1)["skill"]
        uploaded = self.upload(document("BUCK_review"), expectedRev=2)
        folder = self.root / ".codex/skills/buck-review"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(document(body="核对电流"), encoding="utf-8")
        with patch.object(Path, "home", return_value=self.root), patch.object(Path, "cwd", return_value=self.root):
            key = self.library.discover()[0]["key"]
            synced = self.call("importLocalSkill", key=key, expectedRev=3)["skill"]
            for rev, skill in enumerate((edited, uploaded, synced), start=2):
                self.assertEqual((skill["id"], skill["rev"], skill["enabled"]), (sid, rev, False))
            with self.assertRaises(ValueError):
                self.library.load(sid, 4)
            enabled = self.call("importLocalSkill", key=key, enabled=True, expectedRev=4)["skill"]
            self.assertTrue(enabled["enabled"])
            self.assertEqual(self.library.load(sid, 5), "核对电流")

    def test_third_party_credentials_block_save_upload_and_local_discovery(self):
        message = "技能包含疑似密钥或访问凭据，请先脱敏。"
        samples = ("sk-" + "A" * 16, "ｇｈ\u200bp_example", "AKIA" + "Z" * 16,
                   "-----BEGIN RSA PRIVATE KEY-----", "Bearer example", 'token = "demo-1234567890ab"')
        for i, sample in enumerate(samples):
            with self.subTest(sample=sample), self.assertRaisesRegex(ValueError, message):
                self.call("saveSkill", name=f"buck-review-{i}", description="检查极点", body=sample)
        for path, value in (("references/ghp_example.md", "正常"),
                            ("references/a.json", '{"secret":"abc0123456789xyz"}')):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                self.upload(package([("SKILL.md", document()), (path, value)]))
        folder = self.root / ".codex/skills/buck-review"
        (folder / "references").mkdir(parents=True)
        (folder / "SKILL.md").write_text(document(), encoding="utf-8")
        (folder / "references/a.md").write_text("Bearer example", encoding="utf-8")
        with patch.object(Path, "home", return_value=self.root), patch.object(Path, "cwd", return_value=self.root):
            key, *_ = next(core_skills._local())
            self.assertEqual(self.library.discover(), [])
            with self.assertRaisesRegex(ValueError, message):
                self.call("importLocalSkill", key=key)
        self.assertFalse(self.library.root.exists())

    def test_zip_paths_modes_and_sizes_rejected_before_any_write(self):
        root = ("SKILL.md", document())
        link = ZipInfo("references/symlink.txt")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        exe = ZipInfo("references/executable.txt")
        exe.external_attr = (stat.S_IFREG | 0o755) << 16
        for path in ("../a.txt", "/tmp/b", "c:/x", r"references\..\x.txt", "references/tool.exe",
                     "references/../x.txt", "references/file.txt:ads", "tool/SKILL.md", link, exe):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.upload(package([root, (path, "x")]))
        for blob in (b"not a zip", b"0" * (2 * 1024 * 1024 + 1), package([("a/b/SKILL.md", document())]),
                     package([root, ("references/a.md", "a" * 64001)]),
                     package([root] + [(f"references/{i}.txt", "a") for i in range(17)])):
            with self.assertRaises(ValueError):
                self.upload(blob)
        self.assertFalse(self.library.root.exists())

    def test_zip_read_uses_remaining_bytes_despite_underreported_sizes(self):
        content = package([("SKILL.md", document()), ("references/r.txt", "x")])
        first = document().encode()
        reads = []

        class Entry(BytesIO):
            def read(self, size=-1):
                reads.append(size)
                return super().read(size)

        with (patch.object(core_skills, "MAX_BYTES", 1024),
              patch.object(ZipFile, "open", side_effect=[Entry(first), Entry(b"x" * 1024)]),
              self.assertRaisesRegex(ValueError, "技能包只允许")):
            self.upload(content)
        self.assertEqual(reads, [1025, 1025 - len(first)])
        self.assertFalse(self.library.root.exists())

    def test_guard_checks_decoded_body_and_references_and_atomic_rollback(self):
        secret = "test-guard-marker"
        content = package([("SKILL.md", document()), ("references/a.md", secret)])
        with patch.object(self.svc.collab, "contains_key", side_effect=lambda x: secret in str(x)):
            with self.assertRaises(ValueError):
                self.upload(content)
        def protect(value, **kwargs):
            if secret in str(value):
                raise ValueError("redact")
        with patch.object(self.svc.router, "protect", side_effect=protect), self.assertRaises(ValueError):
            self.upload(document(body=secret))
        self.assertEqual(self.library.stamp, 0)
        a = self.upload(document())
        with patch.object(Path, "replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.upload(document(body="新材料"))
        self.assertEqual(self.library.summaries(), [a])
        self.assertEqual(self.library.load(a["id"], a["rev"]), "核对环路带宽。")

    def test_backup_survives_failed_registry_write_and_blocked_restore(self):
        original = self.upload(package([("SKILL.md", document()), ("references/a.md", "旧参考")]))
        sid = original["id"]
        rename = Path.rename

        def block_restore(source, target):
            if source.name.startswith(".backup-"):
                raise PermissionError("busy")
            return rename(source, target)

        with (patch.object(Path, "replace", side_effect=OSError("interrupted")),
              patch.object(Path, "rename", block_restore),
              patch.object(core_skills.time, "sleep") as sleep,
              self.assertRaisesRegex(PermissionError, "busy")):
            self.upload(document(body="新材料"))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.02, 0.06, 0.15])
        backup, = self.library.root.glob(f".backup-{sid}-*")
        self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"), document())
        self.assertEqual((backup / "references/a.md").read_text(encoding="utf-8"), "旧参考")
        self.assertEqual(self.library.summaries(), [original])
        self.assertEqual(self.library.stamp, 1)

    def test_transient_registry_lock_retries_before_removing_backup(self):
        original = self.upload(document())
        sid = original["id"]
        replace = Path.replace
        attempts = []

        def transient_lock(source, target):
            backup, = self.library.root.glob(f".backup-{sid}-*")
            self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"), document())
            attempts.append(target)
            if len(attempts) < 4:
                raise PermissionError("busy")
            return replace(source, target)

        with patch.object(Path, "replace", transient_lock), patch.object(core_skills.time, "sleep"):
            self.call("deleteSkill", id=sid)
        self.assertEqual(attempts, [self.library.registry] * 4)
        self.assertFalse(list(self.library.root.glob(".backup-*")))
        self.assertFalse(self.library.summaries())

    def test_local_discovery_never_accepts_a_path_or_changed_content(self):
        home, workspace = self.root / "home", self.root / "work"
        roots = [home / f".{c}/skills" for c in ("codex", "claude", "gemini", "agents")]
        roots.append(workspace / ".agents/skills")
        for n, root in enumerate(roots):
            folder = root / "skill"
            (folder / "references").mkdir(parents=True)
            (folder / "SKILL.md").write_text(document(name=f"s{n}"), encoding="utf-8")
            (folder / "references/a.json").write_text("{}", encoding="utf-8")
        for name in ("pmic-workbench", "junction", ".backup-hidden", ".stage-hidden"):
            folder = roots[0] / name
            folder.mkdir()
            (folder / "SKILL.md").write_text(document(), encoding="utf-8")
        original = runner._is_disallowed_reparse
        with (patch.object(Path, "home", return_value=home), patch.object(Path, "cwd", return_value=workspace),
              patch.object(runner, "_is_disallowed_reparse", side_effect=lambda p, i: p.name == "junction" or original(p, i))):
            code, data = self.read("localSkills")
            self.assertEqual(code, 200)
            items = data["items"]
            self.assertEqual([i["name"] for i in items], ["s0", "s1", "s2", "s3", "s4"])
            self.assertNotIn(str(home), str(items))
            self.assertEqual(items[0]["refCount"], 1)
            a = self.call("importLocalSkill", key=items[0]["key"])["skill"]
            self.assertEqual(a["origin"], "local")
            self.assertEqual(self.library.discover()[0]["installedId"], a["id"])
            self.assertEqual(self.library.load(a["id"], 1, "references/a.json"), "{}")
            with self.assertRaises(core_store.Conflict):
                self.call("importLocalSkill", key=items[0]["key"], expectedRev=2)
            imported = self.call("importLocalSkill", key=items[0]["key"], expectedRev=1)["skill"]
            self.assertEqual((imported["id"], imported["rev"]), (a["id"], 2))
            (roots[0] / "skill/SKILL.md").write_text(document(body="变更"), encoding="utf-8")
            for invalid in (items[0]["key"], str(folder)):
                with self.assertRaises(ValueError):
                    self.call("importLocalSkill", key=invalid)

    def test_preview_policies_digest_and_preload_budget(self):
        a = self.upload(document(body="甲" * 10000))
        b = self.upload(document("second", "[]", body="乙" * 4000))
        self.upload(document("disabled", "[]"), enabled=False)
        spec = dict(self.spec, preloadSkills=[a["id"], b["id"]])
        preview = self.svc.preview(spec)
        first, check = preview["steps"]
        self.assertEqual(first["availableSkills"], ["buck-review", "second"])
        self.assertEqual(first["preloadedSkills"], first["availableSkills"])
        self.assertEqual(check["availableSkills"], ["second"])
        self.assertEqual(check["preloadedSkills"], ["second"])
        excluded = self.svc.preview(dict(spec, excludeSkills=[b["id"]]))
        self.assertEqual(excluded["steps"][1]["availableSkills"], [])
        self.assertEqual(excluded["steps"][0]["preloadedSkills"], ["buck-review"])
        distill = self.svc.preview(dict(spec, flow="distill", deliveryTarget="cards"))
        self.assertFalse(distill["steps"][0]["availableSkills"])
        for invalid in (dict(preloadSkills="bad"), dict(preloadSkills=[None]), dict(excludeSkills=[".."]),
                        dict(preloadSkills=["S-" + uuid4().hex for _ in range(9)]),
                        dict(excludeSkills=["S-" + uuid4().hex for _ in range(65)])):
            with self.assertRaises(ValueError):
                self.svc.preview(dict(spec, **invalid))
        self.upload(document(body="丙" * 10000))
        with self.assertRaises(core_store.Conflict):
            self.call("dispatch", spec=spec, confirmed=True, digest=preview["digest"])
        result = self.dispatch(spec)
        task = self.desk.rows[result["ids"][0]]
        self.assertEqual([len(p["body"]) for p in task["corePreloads"]], [10000, 2000])
        self.assertEqual(task["coreSeal"], core_jobs.seal(task))
        self.assertNotEqual(task["coreSeal"], core_jobs.seal(dict(task, coreSkills=[])))

    def test_use_skill_queue_and_frozen_reference_audit(self):
        ref = "references/bounds.txt"
        a = self.upload(package([("buck/SKILL.md", document(body="正文" * 9000)), ("buck/" + ref, "参考" * 9000)]))
        detail = self.read("skill&id=" + a["id"])[1]["skill"]
        self.assertEqual(detail["references"], [dict(path=ref, chars=18000)])
        result = self.dispatch(dict(self.spec, preloadSkills=[a["id"]]))
        self.drain()
        row, check = [self.desk.rows[k] for k in result["ids"]]
        self.assertEqual(check["state"], "done")
        self.assertEqual(set(row["coreSkills"][0]), {"id", "name", "description", "refFiles", "rev"})
        packet, schema = self.calls[2]
        self.assertEqual(packet["可用全局技能"], row["coreSkills"])
        self.assertEqual(packet["预载全局技能"][0]["body"], "正文" * 6000)
        self.assertTrue({"skill_name", "skill_ref"} <= set(schema["required"]))
        self.assertEqual([t["result"] for t in packet["本轮步骤"]["history"]], ["正文" * 8000, "参考" * 8000])
        for i, path in enumerate(("", ref)):
            step = row["agentSteps"][i]
            self.assertEqual((step["step"], step["action"], step["skill"], step["skillRev"], step["skillRef"],
                              step["chars"]), (i + 1, "use_skill", a["name"], 1, path, 16000))
        self.assertNotIn("参考参考", str(self.desk.detail(row["id"])))
        self.assertNotIn("skill_name", self.calls[-1][1]["properties"])
        self.assertNotIn("可用全局技能", self.calls[-1][0])

    def test_no_skill_legacy_schema_and_exhausted_tools(self):
        initial = core_agent.initial()
        old = ["deliver", "search_knowledge", "ask_engineer"]
        self.assertEqual(core_agent.actions(initial, "normal", []), old)
        self.assertNotIn("skill_ref", core_agent.schema(old)["properties"])
        for state in (dict(initial, steps=core_agent.MAX_AGENT_STEPS - 1),
                      dict(initial, tools=core_agent.MAX_TOOL_STEPS)):
            self.assertNotIn("use_skill", core_agent.actions(state, "normal", [], skills=True))
        a = self.upload(document())
        result = self.dispatch(self.spec)
        self.call("toggleSkill", id=a["id"], enabled=False)
        self.drain()
        self.assertEqual(self.desk.rows[result["ids"][0]]["state"], "failed")
        self.assertEqual(len(self.calls), 1)

    def test_dynamic_lookup_cannot_opt_in_personal_cards_and_detects_replacements(self):
        personal = self.call("capture", projectId=self.pid, library="personal", state="active", body="本人记录")
        source = self.call("capture", projectId=self.pid, state="active", body="晶体管偏置")
        def lookup(prompt, step, stop, schema):
            packet = json.loads(prompt.split("工作包 JSON\n", 1)[1])
            if packet["phase"] == "check":
                return queue.response(dict(report="已核对。", fixes=[]))
            turns = packet["本轮步骤"]["history"]
            if not turns:
                return queue.response(dict(action="search_knowledge", card_codes=[personal["code"], source["code"]]))
            self.calls.append(turns[-1]["result"]["cards"])
            return queue.response("核对晶体管偏置。")
        self.desk.execute = lookup
        run = self.dispatch(self.spec)
        self.drain()
        self.assertEqual([c["code"] for c in self.calls[0]], [source["code"]])
        task = self.desk.rows[run["ids"][0]]
        self.assertEqual(task["coreDynamicRefs"], [dict(id=source["id"], rev=1)])
        self.assertIn(source["id"], task["coreRefDigests"])
        view = self.svc.view(self.pid)
        self.assertFalse(self.svc._runs(view)[0]["stale"])
        next(c for c in view["cards"] if c["id"] == source["id"])["body"] = "同一版号的另一条记录"
        self.assertTrue(self.svc._runs(view)[0]["stale"])

    def test_simplify_goal_only_uses_active_current_pmic_specs(self):
        def capture(kind, body, **fields):
            return self.call("capture", projectId=self.pid, kind=kind, state="active", body=body, **fields)
        basis = capture("note", "条件")
        capture("rule", "经验")
        capture("rule", "规格", tags=["规格基线"])
        capture("target", "过期", refs=[dict(id=basis["id"], rev=1)])
        self.call("revise", projectId=self.pid, id=basis["id"], rev=1, reason="更新", body="新版")
        self.call("batchCaptureDrafts", projectId=self.pid, cards=[dict(kind="target", body="待核")])
        with (patch.object(self.svc, "_advisory_profile", return_value=None),
              patch.object(core_service, "_offline_simplify_goal", return_value="核对电压") as simplify):
            self.svc.operate(dict(action="simplifyGoal", projectId=self.pid))
        self.assertEqual([card["body"] for card in simplify.call_args.args[1]], ["规格"])

    def test_health_matches_shutdown_gate(self):
        local = SimpleNamespace(core_only=True, pmic_only=True, desk=self.desk, started=time.monotonic(),
                                access=SimpleNamespace(generation=1))
        http = SimpleNamespace(server=local, trusted=lambda: True, path="/health", reply=lambda status, obj: obj)
        health = server.Http.do_GET(http)
        self.assertFalse(health["busy"])
        root = os.path.normcase(os.path.abspath(str(server.ROOT.parent)))
        self.assertEqual(health["appHash"], sha256(root.encode("utf-8")).hexdigest()[:16])
        for key, value in (("active", {"A": True}), ("_pending", {"B": True}),
                           ("rows", {"C": dict(state="running")}), ("rows", {"D": dict(state="queued")})):
            with patch.object(self.desk, key, value):
                self.assertTrue(server.Http.do_GET(http)["busy"])


class WorkerRegression(unittest.TestCase):
    def setUp(self):
        self.case = queue.CoreQueue()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_first_check_reworks_while_upstream_questions_wait(self):
        c = self.case
        first, design, _, gate, last = c.d.submit_core(dict(queue.spec(), deliveryTarget="architecture"))
        c.fix = [[design]]
        c.hold = {gate}
        c.until(lambda: (c.d.tick(), gate in {x[0] for x in c.calls})[1])
        c.act(first, "ask", note="检查初始条件")
        c.act(design, "ask", note="检查设计依据")
        self.assertEqual(c.d.rows[design]["state"], "waiting")
        c.release.set()
        c.until(lambda: not c.d.active)
        c.drain()
        self.assertEqual(c.d.rows[gate]["cycles"], 1)
        self.assertEqual(jobs.current(c.d.rows[design])["version"], 2)
        self.assertEqual(c.d.rows[last]["state"], "done")
        self.assertNotIn("summaryAuthorization", c.d.rows[gate])

    def test_analysis_check_verifies_calculation(self):
        c = self.case
        def run(prompt, step, stop, schema):
            row = json.loads(prompt.split("工作包 JSON\n")[1])
            if row["phase"] != "check":
                return c.fake(prompt, step, stop, schema)
            report = '~~~aw-calc\n[{"label":"z","claimed":"2","expression":"1","unit":"1","tolerance":"0"}]\n~~~'
            return queue.response(dict(report=report, fixes=[]))
        c.d.execute = run
        spec = queue.spec("technical", roles=["research", "tech_challenge"])
        _, gate = c.d.submit_core(dict(spec, deliveryTarget="analysis"))
        c.drain()
        self.assertEqual(c.d.rows[gate]["state"], "review")
        self.assertTrue(c.d.rows[gate]["mathPending"])
        self.assertEqual(jobs.current(c.d.rows[gate])["checks"][0]["status"], "mismatch")
