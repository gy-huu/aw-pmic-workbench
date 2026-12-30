"""Offline PMIC assistant, Cadence discovery and local cut-in regressions."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core_service import CoreService
import core_sysread
import jobs


WORKSPACE = "~/proj/buck/cds.lib"
BUCK = dict(workspacePath=WORKSPACE, lib="pmic_buck", cell="buck_drv")
STATUS = "当前项目进度和待办状态是什么？"
QUESTION = "请分析当前驱动级死区偏小怎么优化参数？"
ANSWER = "扫描驱动延迟，核对上下管栅极交叠与 SW 负压。"


@contextmanager
def isolated_cadence_paths(root):
    # Windows TEMP is commonly under AppData. Model the app data directories as
    # siblings of the sample project, keeping real file and protected-root checks.
    with patch.dict(os.environ, LOCALAPPDATA=str(root / "local"), APPDATA=str(root / "roaming")):
        if "appdata" in {part.casefold() for part in root.parts}:
            with patch.object(core_sysread, "_BLOCKED", core_sysread._BLOCKED - {"appdata"}):
                yield
        else:
            yield


class AssistantCase(unittest.TestCase):
    pmic_only = True

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="aw-pmic-assist-")
        self.addCleanup(temp.cleanup)
        self.temp_dir = Path(temp.name)
        self.execute = Mock(return_value=dict(
            text=json.dumps(dict(text=ANSWER, suggestedPreset="circuit", cardTitle="驱动级死区"), ensure_ascii=False),
            proof="isolated", engine="synthetic"))
        self.desk = jobs.Desk(self.temp_dir / "desk", execute=self.execute, enabled=True)
        self.addCleanup(self.desk.close)
        self.service = CoreService(self.desk, pmic_only=self.pmic_only)
        self.addCleanup(self.service.close)

    def change(self, action, **fields):
        return self.service.operate(dict(action=action, requestId=uuid4().hex, **fields))

    def project(self, name, goal="复核降压芯片驱动时序"):
        return self.change("project", name=name, goal=goal)["id"]

    def ask(self, pid, message, **fields):
        result = self.change("askAssistant", projectId=pid, message=message, **fields)
        self.assertTrue(result["ok"])
        self.assertEqual(result["history"][-1], result["reply"])
        return result["reply"]


class CadenceEnvAndScanTests(AssistantCase):
    def setUp(self):
        super().setUp()
        self.enterContext(isolated_cadence_paths(self.temp_dir))

    def test_ssh_alias_must_be_one_host_without_options(self):
        for host in ("-oProxyCommand=calc", "host name", "host;id", "bad/host"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                self.change("saveCadenceEnv", mode="ssh", sshHost=host)

    def test_local_environment_rejects_private_roots_and_missing_paths(self):
        allowed = self.temp_dir / "project"
        allowed.mkdir()
        self.change("saveCadenceEnv", mode="local", localRoot=str(allowed))
        for root in (self.service.store.root, self.desk.root):
            private = root / "private"
            private.mkdir(parents=True)
            with self.subTest(path=private), self.assertRaises(ValueError):
                self.change("saveCadenceEnv", mode="local", localRoot=str(private))
            with self.subTest(scan=private), self.assertRaises(ValueError):
                self.change("scanCadenceProject", workspacePath=str(private))
        with self.assertRaises(ValueError):
            self.change("saveCadenceEnv", mode="local", localRoot=str(self.temp_dir / "missing"))
        with self.assertRaises(ValueError):
            self.change("scanCadenceProject", workspacePath=str(allowed / "missing.cds.lib"))

    def test_ssh_probe_persists_tool_availability(self):
        tools = dict(python3=True, virtuoso=True, dbAccess=True, spectre=False)
        probe = dict(ok=True, tools=tools, summary="合成 SSH 检查")
        with patch.object(self.service.pmic_assist, "probe_runner", return_value=probe) as runner:
            saved = self.change("saveCadenceEnv", mode="ssh", sshHost="pmic-fixture")
            self.assertTrue(saved["cadenceEnv"]["configured"])
            runner.assert_not_called()
            result = self.change("testCadenceEnv")
            runner.assert_called_once()
        self.assertTrue(result["ok"])
        self.assertEqual(result["tools"], tools)
        env = self.service.state()["cadenceEnv"]
        self.assertTrue(env["configured"])
        self.assertEqual(env["sshHost"], "pmic-fixture")
        self.assertEqual(env["lastCheck"]["tools"], tools)

    def test_local_scan_resolves_cds_lib_views_and_netlists(self):
        root = self.temp_dir / "cadence"
        cell = root / "libs" / "pmic_buck" / "buck_drv"
        for view, name in (("schematic", "sch.oa"), ("layout", "layout.oa")):
            (cell / view).mkdir(parents=True)
            (cell / view / name).touch()
        cds = root / "cds.lib"
        cds.write_text("DEFINE analogLib /tools/dfII/etc/cdslib/artist/analogLib\n"
                       "DEFINE pmic_buck ./libs/pmic_buck\n"
                       "INCLUDE ./extra.cds.lib\n", encoding="utf-8")
        (root / "extra.cds.lib").write_text("DEFINE pmic_extra ./libs/extra\n", encoding="utf-8")
        (root / "libs" / "extra" / "ref" / "symbol").mkdir(parents=True)
        (root / "top_sim.scs").write_text("simulator lang=spectre\n", encoding="utf-8")
        self.change("saveCadenceEnv", mode="local", localRoot=str(root))
        result = self.change("scanCadenceProject", workspacePath=str(root))
        self.assertTrue(result["ok"])
        self.assertEqual(Path(result["cdsLibPath"]), cds)
        self.assertEqual(result["systemLibCount"], 1)
        libraries = {lib["name"]: lib["cells"] for lib in result["libraries"]}
        self.assertEqual(set(libraries), {"pmic_buck", "pmic_extra"})
        driver, = libraries["pmic_buck"]
        self.assertEqual(driver["name"], "buck_drv")
        self.assertCountEqual(driver["views"], ["schematic", "layout"])
        self.assertEqual(result["netlists"], ["top_sim.scs"])
        self.execute.assert_not_called()


class QuickCutInPresetTests(AssistantCase):
    def test_circuit_cut_in_builds_goal_without_paths_and_deduplicates_name(self):
        request = dict(BUCK, name="", goal="", preset="circuit", note="优化死区与SW负压")
        first = self.change("quickCutInProject", **request)
        self.assertTrue(first["ok"])
        project = self.service.state(first["projectId"])["project"]
        self.assertEqual(project["id"], first["projectId"])
        self.assertTrue(project["name"].strip())
        spec = first["presetSpec"]
        for text in (project["goal"], spec["task"]):
            self.assertIn("pmic_buck/buck_drv", text)
            self.assertNotIn(WORKSPACE, text)
        self.assertEqual(spec["deliveryTarget"], "analysis")
        self.assertEqual(spec["workers"], ["design"])

        second = self.change("quickCutInProject", **request)
        self.assertTrue(second["ok"])
        self.assertNotEqual(first["projectId"], second["projectId"])
        projects = self.service.state(second["projectId"])["projects"]
        self.assertEqual({p["id"] for p in projects}, {first["projectId"], second["projectId"]})
        self.assertTrue(second["project"]["name"].strip())
        self.assertNotEqual(project["name"], second["project"]["name"])
        self.execute.assert_not_called()

    def test_layout_cut_in_selects_layout_analysis(self):
        result = self.change("quickCutInProject", preset="layout", **BUCK)
        self.assertTrue(result["ok"])
        self.assertEqual(result["presetSpec"]["workers"], ["layout"])
        self.assertEqual(result["presetSpec"]["deliveryTarget"], "analysis")

    def test_archive_removes_binding_and_history_for_bound_project(self):
        pid = self.project("P1")
        self.change("bindProjectCadence", projectId=pid, preset="layout", **BUCK)
        self.ask(pid, STATUS)
        state = self.service.state(pid)
        binding = state["projectCadence"]
        self.assertEqual((binding["lib"], binding["cell"], binding["preset"]),
                         ("pmic_buck", "buck_drv", "layout"))
        self.assertTrue(state["assistantHistory"])
        preview = self.change("previewProjectArchive", projectId=pid)
        assist = self.service.pmic_assist
        self.change("archiveAndDeleteProject", projectId=pid, confirmName="P1",
                    previewDigest=preview["previewDigest"])
        self.assertFalse(self.service.store.has_project(pid))
        self.assertIsNone(assist.get_binding(pid))
        self.assertEqual(assist.history(pid), [])


class FloatingAssistantTests(AssistantCase):
    def rule(self, pid):
        return self.change("capture", projectId=pid, kind="rule", state="active", title="驱动互锁",
                           body="高低侧驱动不得同时导通。", tags=["规格基线"])

    def test_cross_project_run_summary_excludes_source_goal(self):
        goal = "P1_PRIVATE_RAW_GOAL 仅限甲项目的完整驱动参数和测试条件"
        p1, p2 = self.project("P1", goal), self.project("P2")
        spec = dict(projectId=p1, task="核对驱动死区", flow="design", workers=["design"], deliveryTarget="analysis")
        preview = self.service.preview(spec)
        self.assertFalse(preview["blockers"])
        job = self.change("dispatch", spec=spec, digest=preview["digest"], confirmed=True)
        run, = self.service.state(p1)["runs"]
        state = self.service.state(p2)
        self.assertEqual(state["project"]["id"], p2)
        summary, = [row for row in state["crossProjectRuns"] if row["runId"] == job["id"]]
        self.assertEqual((summary["projectId"], summary["projectName"]), (p1, "P1"))
        self.assertTrue(summary["milestoneTitle"])
        self.assertEqual(summary["milestoneTitle"], run["milestoneTitle"])
        # Cross-project progress can group queued work under the running label.
        self.assertIn(summary["state"], ("queued", "running"))
        self.assertNotIn("goal", summary)
        self.assertNotIn("P1_PRIVATE_RAW_GOAL", json.dumps(state, ensure_ascii=False))

    def test_status_and_active_rules_are_local_even_with_bound_model(self):
        pid = self.project("P1")
        rule = self.rule(pid)
        status = self.ask(pid, STATUS)
        self.assertEqual(status["source"], "local")
        specs = self.ask(pid, "现行硬边界规格有哪些？")
        self.assertEqual(specs["source"], "local")
        self.assertIn(rule["id"], [ref["id"] for ref in specs["refs"]])
        self.execute.assert_not_called()

    def test_engineering_prompt_includes_personal_card_only_when_selected(self):
        pid = self.project("P1")
        self.change("bindProjectCadence", projectId=pid, preset="circuit", **BUCK)
        self.assertEqual(self.service.state(pid)["projectCadence"]["workspacePath"], WORKSPACE)
        marker = "PERSONAL_SECRET_LDO_COMP"
        personal = self.change("capture", projectId=pid, library="personal", kind="lesson", state="active",
                               title="驱动级死区优化", body=marker)
        rule = self.rule(pid)
        self.assertEqual((personal["code"], rule["code"]), ("M001", "K001"))

        first = self.ask(pid, QUESTION)
        self.execute.assert_called_once()
        prompt = self.execute.call_args.args[0]
        self.assertIn(QUESTION, prompt)
        self.assertIn(rule["code"], prompt)
        self.assertNotIn(marker, prompt)
        self.assertNotIn(WORKSPACE, prompt)
        self.assertEqual(first["source"], "ai")

        second = self.ask(pid, QUESTION, includeCardIds=[personal["id"]])
        self.assertEqual(self.execute.call_count, 2)
        prompt = self.execute.call_args.args[0]
        self.assertIn(marker, prompt)
        self.assertNotIn(WORKSPACE, prompt)
        self.assertEqual(second["source"], "ai")
        self.assertEqual(second["text"], ANSWER)
        history = self.service.state(pid)["assistantHistory"]
        self.assertEqual(history[-1], second)
        self.assertIn(first, history[:-1])

    def test_clear_assistant_is_scoped_to_one_project(self):
        p1, p2 = self.project("P1"), self.project("P2")
        self.ask(p1, STATUS)
        self.ask(p2, "现行硬边界规格有哪些？")
        before = self.service.state(p2)["assistantHistory"]
        self.assertTrue(before)
        self.assertTrue(self.service.state(p1)["assistantHistory"])
        self.assertEqual(self.change("clearAssistant", projectId=p1)["history"], [])
        self.assertEqual(self.service.state(p1)["assistantHistory"], [])
        self.assertEqual(self.service.state(p2)["assistantHistory"], before)


class CoreEditionIsolationTests(AssistantCase):
    pmic_only = False

    def test_core_has_no_pmic_state_or_actions(self):
        pid = self.project("Core 1.3")
        state = self.service.state(pid)
        for field in ("cadenceEnv", "projectCadence", "crossProjectRuns", "assistantHistory"):
            self.assertNotIn(field, state)
        for action, fields in (
            ("quickCutInProject", dict(BUCK, preset="layout")),
            ("askAssistant", dict(projectId=pid, message=STATUS)),
            ("saveCadenceEnv", dict(mode="ssh", sshHost="pmic-fixture")),
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.change(action, **fields)
        self.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
