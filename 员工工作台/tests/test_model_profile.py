"""OPT-06 contract: synthetic local configuration and a Python-only CLI stand-in."""

from functools import partial
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


BASE = Path(__file__).resolve().parents[1]
PROMPT = "离线合成输入"
ORIGINAL = "gpt-6.3-astra"
DEFAULT_LABEL = "GPT-6.3 Astra · Fast"
MEDIUM = ["-c", 'model_reasoning_effort="medium"']
PRIORITY = ["-c", 'service_tier="priority"']
HTTP_ONLY = [
    "-c", 'model_provider="openai_http"',
    "-c", 'model_providers.openai_http.name="OpenAI HTTP only"',
    "-c", 'model_providers.openai_http.wire_api="responses"',
    "-c", 'model_providers.openai_http.supports_websockets=false',
    "-c", 'model_providers.openai_http.requires_openai_auth=true',
]
CHILD = r"""
import json, sys
from pathlib import Path
if sys.stdin.buffer.read().decode("utf-8") != "离线合成输入":
    sys.exit(3)
if sys.argv[1] == "refuse":
    print(json.dumps({"type":"turn.failed", "error":"model_not_found offline_detail"}))
    sys.exit(1)
Path("result.txt").write_text("合成结果", encoding="utf-8")
print(json.dumps({"type":"turn.completed"}))
"""


def local_module(name):
    spec = importlib.util.spec_from_file_location("_profile_" + name, BASE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ModelProfileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="offline-profile-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.config = self.root / "AW-Workers" / "config.json"
        self.env = {"LOCALAPPDATA": str(self.root)}
        self.runner = local_module("runner")
        self.runner.os = SimpleNamespace(environ=self.env)
        self.runner.tempfile = SimpleNamespace(
            TemporaryDirectory=partial(tempfile.TemporaryDirectory, dir=self.root)
        )
        self.runner.TIMEOUT = 5
        self.runner._exe = Mock(return_value="offline-only")
        self.children = []
        self.refuse = False
        self.popen = Mock(side_effect=self.launch_python)
        self.runner.subprocess = SimpleNamespace(**vars(subprocess))
        self.runner.subprocess.Popen = self.popen
        self.addCleanup(self.clean_children)
        # Bind only private test modules. No model probe, network or real user profile.
        with patch.dict(sys.modules, {"runner": self.runner}):
            sys.path.insert(0, str(BASE))
            try:
                self.snapshots = local_module("snapshots")
                sys.modules["snapshots"] = self.snapshots
                self.jobs = local_module("jobs")
            finally:
                sys.path.pop(0)

    def launch_python(self, argv, **kw):
        self.assertEqual(argv[:2], ["offline-only", "exec"])
        self.assertNotIn(PROMPT, " ".join(argv))
        self.assertNotIn("shell", kw)
        cwd = Path(kw["cwd"]).resolve()
        self.assertEqual(cwd.parent, self.root)
        self.assertEqual(Path(argv[argv.index("--output-last-message") + 1]), cwd / "result.txt")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        env.update(TMP=str(cwd), TEMP=str(cwd), TMPDIR=str(cwd))
        # Do not pass ANY requested executable, model name or option to the child.
        case = "refuse" if self.refuse else "accept"
        child = subprocess.Popen(
            [sys.executable, "-I", "-B", "-u", "-X", "utf8", "-c", CHILD, case],
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.children.append(child)
        return child

    def clean_children(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            child.stdin.close()
            child.stdout.close()

    def write_config(self, value):
        self.config.parent.mkdir(exist_ok=True)
        raw = value if isinstance(value, bytes) else json.dumps(value).encode("utf-8")
        self.config.write_bytes(raw)

    def run_turn(self):
        return self.runner.run(PROMPT, lambda _msg: None, threading.Event())

    def check_turn(self, options, label, engine=None):
        self.assertTrue(self.runner.available())
        self.assertEqual(self.runner.model_label(), label)
        out = self.run_turn()
        self.assertEqual(out["text"], "合成结果")
        self.assertEqual(out["engine"], engine or "Codex · " + label)
        self.popen.assert_called_once()
        argv = self.popen.call_args.args[0]
        self.assertEqual(
            argv[2:],
            [
                "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
                "--sandbox", "read-only",
                "--disable", "apps", "--disable", "plugins", "--disable", "shell_tool",
                "--disable", "memories", "--disable", "multi_agent", "--disable", "unified_exec",
                "-c", 'web_search="disabled"', "--disable", "view_image", "--disable", "image_generation",
                "--disable", "goals", "--disable", "multi_agent_v2", "--disable", "sleep_tool", *options,
                "--json", "--color", "never", "--output-last-message", argv[-2], "-",
            ],
        )
        self.assertEqual(self.children[-1].returncode, 0)
        self.assertFalse(Path(argv[-2]).parent.exists())
        self.check_feed(label, True, "")

    def check_feed(self, label, enabled, diagnostic):
        feed = self.snapshots.Feed()
        cursor = ""
        for version, message in ((1, ""), (2, "独立调度提示。")):
            feed.publish([], version, True, message)
            cursor, raw = feed.read(cursor)
            data = json.loads(raw)
            self.assertEqual(data["full"], version == 1)
            self.assertEqual(data["model"], label)
            self.assertIs(data["enabled"], enabled)
            self.assertIn(diagnostic, data["warning"])
            self.assertIn(message, data["warning"])
            self.assertNotIn(str(self.root), data["warning"])
            self.assertNotIn("offline_detail", raw.decode("utf-8"))
            self.assertEqual(feed.read(cursor), (cursor, b""))
            status = self.runner.model_status(True, message)
            self.assertEqual(status, {k: data[k] for k in ("model", "enabled", "warning")})

    def test_existing_defaults_and_old_receipt(self):
        self.check_turn(["-m", ORIGINAL, *MEDIUM, *PRIORITY], DEFAULT_LABEL,
                        "Codex · GPT-6.3 Astra")
        self.assertFalse(self.config.parent.exists())
        self.assertFalse(self.runner.model_status(False)["enabled"])

    def test_http_only_transport_forwards_only_fixed_overrides(self):
        self.env["CODEX_HOME"] = str(self.root)
        (self.root / "config.toml").write_text(
            'model_provider = "private_alias"\n'
            '[model_providers.private_alias]\n'
            'name = "private_name"\n'
            'wire_api = "responses"\n'
            'supports_websockets = false\n'
            '[mcp_servers.private_tool]\n'
            'url = "https://private.invalid/"\n',
            encoding="utf-8-sig",
        )
        self.assertEqual(self.runner._http_only_transport_args(), HTTP_ONLY)
        self.check_turn(["-m", ORIGINAL, *MEDIUM, *PRIORITY, *HTTP_ONLY], DEFAULT_LABEL,
                        "Codex · GPT-6.3 Astra")
        argv = " ".join(self.popen.call_args.args[0])
        self.assertNotIn("private_", argv)
        self.assertNotIn("https://private.invalid/", argv)

    def test_http_only_transport_home_precedence_and_size_limit(self):
        path = self.root / ".codex" / "config.toml"
        path.parent.mkdir()
        raw = b'model_provider="p"\n[model_providers.p]\nsupports_websockets=false\n'
        path.write_bytes(raw.ljust(256 * 1024))
        args = self.runner._http_only_transport_args
        self.assertEqual(args({"HOME": str(self.root)}), HTTP_ONLY)
        self.assertEqual(args({"USERPROFILE": str(self.root), "CODEX_HOME": ""}), HTTP_ONLY)
        self.assertEqual(args({"USERPROFILE": str(self.root), "CODEX_HOME": str(self.root)}), [])
        path.write_bytes(raw.ljust(256 * 1024 + 1))
        self.assertEqual(args({"HOME": str(self.root)}), [])

    def test_http_only_transport_ignores_missing_invalid_or_custom_providers(self):
        self.env["CODEX_HOME"] = str(self.root)
        args = self.runner._http_only_transport_args
        self.assertEqual(args(), [])
        header = b'model_provider="p"\n[model_providers.p]\n'
        disabled = header + b'supports_websockets=false\n'
        for raw in (
            b"", b"\xff", b"[bad", b'model_provider="p"\nmodel_providers=1',
            b'model_provider="p"\n[model_providers.other]\nsupports_websockets=false',
            header, header + b'supports_websockets=true', header + b'supports_websockets=0',
            disabled + b'wire_api="chat"', disabled + b'base_url="https://private.invalid/"',
        ):
            with self.subTest(raw=raw):
                (self.root / "config.toml").write_bytes(raw)
                self.assertEqual(args(), [])
        self.check_turn(["-m", ORIGINAL, *MEDIUM, *PRIORITY], DEFAULT_LABEL,
                        "Codex · GPT-6.3 Astra")

    def test_http_only_transport_skips_nonlocal_paths_before_access(self):
        with patch.object(Path, "lstat") as inspect:
            for root in (r"\\host\share", "//host/share", "relative"):
                self.assertEqual(self.runner._http_only_transport_args({"CODEX_HOME": root}), [])
        inspect.assert_not_called()

    def test_path_wins_and_each_reasoning_level_is_an_independent_override(self):
        fresh = local_module("runner")
        bin_dir = self.root / "path-bin"
        bin_dir.mkdir(parents=True)
        exe = bin_dir / ("codex.exe" if os.name == "nt" else "codex")
        exe.write_bytes(b"offline only")
        exe.chmod(0o700)
        cwd_dir = self.root / "clean-cwd"
        cwd_dir.mkdir(parents=True)
        with patch.dict(os.environ, {"PATH": os.pathsep.join([".", r"\\host\share\bin", str(bin_dir)])}), patch(
            "os.getcwd", return_value=str(cwd_dir)
        ), patch.object(fresh, "_windows_exe", side_effect=AssertionError):
            self.assertEqual(Path(fresh._exe()), exe)
        if os.name == "nt":
            (cwd_dir / exe.name).write_bytes(b"untrusted")
            with patch.dict(os.environ, {"PATH": "."}), patch(
                "os.getcwd", return_value=str(cwd_dir)
            ), patch.object(fresh, "_windows_exe", return_value="bundled") as fallback:
                self.assertEqual(fresh._exe(), "bundled")
                fallback.assert_called_once()
        for effort in ("low", "medium", "high", "xhigh"):
            self.assertEqual(fresh.ModelProfile("default", "priority").arguments(effort),
                             ["-c", f'model_reasoning_effort="{effort}"', *PRIORITY])
        with self.assertRaises(RuntimeError):
            fresh.ModelProfile("offline", "priority").arguments("invalid")

    def test_newest_valid_windows_installation_skips_redirects(self):
        fresh = local_module("runner")
        roots = dict(LOCALAPPDATA=str(self.root), ProgramFiles=str(self.root / "Programs"))
        base = self.root / "OpenAI/Codex/bin"
        old = base / "v2/codex.exe"
        package = self.root / "Programs/WindowsApps/OpenAI.Codex_v1/app/resources/codex.exe"
        outside = self.root / "outside/codex.exe"
        for i, path in enumerate((old, package, outside), 1):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"offline only")
            path.chmod(0o700)
            os.utime(path, (i * 1000, i * 1000))
        (base / "bad/codex.exe").mkdir(parents=True)
        link = base / "redirect"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside.parent), str(link))
        else:
            link.symlink_to(outside.parent, target_is_directory=True)
        self.assertEqual(fresh._windows_exe(roots), str(package))
        with patch.object(Path, "glob", side_effect=PermissionError), patch.object(
            fresh, "_package_names", return_value=["OpenAI.Codex_v1"]
        ):
            self.assertEqual(fresh._windows_exe(roots), str(package))
        package.unlink()
        self.assertEqual(fresh._windows_exe(roots), str(old))
        old.unlink()
        self.assertIsNone(fresh._windows_exe(roots))

    def test_file_and_bom(self):
        raw = b'\xef\xbb\xbf{"model":"offline.v2-beta_1","tier":"default"}'
        self.write_config(raw)
        self.check_turn(["-m", "offline.v2-beta_1", *MEDIUM], "offline.v2-beta_1 · CLI 默认档位")
        self.assertEqual(self.config.read_bytes(), raw)

    def test_environment_wins_per_field(self):
        self.write_config({"model": "file-choice", "tier": "default"})
        self.env["AW_CODEX_MODEL"] = "env-choice"
        self.check_turn(["-m", "env-choice", *MEDIUM], "env-choice · CLI 默认档位")

    def test_service_tier_spelling_and_ambiguous_tier(self):
        self.write_config({"service_tier": "default"})
        self.assertEqual(self.runner.load_model_profile(self.env).arguments(), ["-m", ORIGINAL, *MEDIUM])
        self.write_config({"service_tier": "default", "tier": "fast"})
        self.assertFalse(self.runner.available())
        self.assertIn("config.json", self.runner.model_status(True)["warning"])
        self.popen.assert_not_called()

    def test_tier_override_does_not_change_model(self):
        self.write_config({"model": "file-choice", "tier": "default"})
        self.env["AW_CODEX_TIER"] = "fast"
        self.check_turn(["-m", "file-choice", *MEDIUM, *PRIORITY],
                        "file-choice · Fast")

    def test_both_explicit_cli_defaults_omit_both_flags(self):
        self.write_config({"model": "file-choice", "tier": "fast"})
        self.env.update(AW_CODEX_MODEL="default", AW_CODEX_TIER="default")
        self.check_turn(MEDIUM, "CLI 默认模型 · CLI 默认档位")

    def test_explicit_cli_model_preserves_fixed_tier(self):
        self.env["AW_CODEX_MODEL"] = "default"
        self.check_turn([*MEDIUM, *PRIORITY], "CLI 默认模型 · Fast")

    def test_explicit_cli_tier_preserves_fixed_model(self):
        self.env["AW_CODEX_TIER"] = "default"
        self.check_turn(["-m", ORIGINAL, *MEDIUM], "GPT-6.3 Astra · CLI 默认档位")

    def test_running_service_has_one_pinned_profile(self):
        self.write_config({"model": "original-choice"})
        self.assertEqual(self.runner.model_label(), "original-choice · Fast")
        self.write_config({"model": "next-choice"})
        self.check_turn(["-m", "original-choice", *MEDIUM, *PRIORITY],
                        "original-choice · Fast")
        self.assertEqual(self.runner.load_model_profile(self.env).model, "next-choice")

    def test_bad_file_is_rejected_without_fallback(self):
        for raw in (b"", b"\xff", b"{", b"[]", b"null", b'{"tier":"fast","tier":"default"}',
                    b'{"extra":"offline_detail"}', b" " * 16385, b'{"model":null}',
                    b'{"model":42}', b'{"tier":false}', b'{"tier":"unknown"}'):
            with self.subTest(raw=raw[:32]):
                self.write_config(raw)
                profile = self.runner.load_model_profile(self.env)
                self.assertIn("配置无效", profile.error)
                self.assertNotIn("offline_detail", profile.error)
                with self.assertRaises(RuntimeError):
                    profile.arguments()
        self.popen.assert_not_called()

    def test_bad_environment_does_not_use_the_file_or_echo_values(self):
        self.write_config({"model": "valid-file", "tier": "fast"})
        for value in ("", " ", "-option", "two words", "name/path", "name:port", "line\n",
                      "a" * 81, "标识", "sk-offline_detail"):
            with self.subTest(name=value):
                profile = self.runner.load_model_profile(dict(self.env, AW_CODEX_MODEL=value))
                self.assertIn("AW_CODEX_MODEL", profile.error)
                self.assertNotIn("offline_detail", profile.error)
                with self.assertRaises(RuntimeError):
                    profile.arguments()
        self.env["AW_CODEX_TIER"] = "offline_detail"
        self.assertFalse(self.runner.available())
        self.check_feed("模型配置无效", False, "AW_CODEX_TIER")
        with self.assertRaisesRegex(RuntimeError, "AW_CODEX_TIER") as error:
            self.run_turn()
        self.assertNotIn("offline_detail", str(error.exception))
        self.runner._exe.assert_not_called()
        self.popen.assert_not_called()

    def test_inaccessible_config_stops_before_any_launch(self):
        self.config.mkdir(parents=True)
        self.assertFalse(self.runner.available())
        with self.assertRaisesRegex(RuntimeError, "config.json"):
            self.run_turn()
        self.check_feed("模型配置无效", False, "config.json")
        self.popen.assert_not_called()

    def test_unreadable_config_has_no_path_or_raw_error_in_warning(self):
        self.write_config({})
        with patch.object(Path, "open", side_effect=PermissionError("offline_detail")):
            self.assertFalse(self.runner.available())
        self.check_feed("模型配置无效", False, "读取权限")
        self.popen.assert_not_called()

    def test_relative_config_root_is_not_used_as_working_directory(self):
        with patch.object(Path, "lstat") as inspect:
            profile = self.runner.load_model_profile({"LOCALAPPDATA": "relative"})
        self.assertTrue(profile.error)
        inspect.assert_not_called()
        self.popen.assert_not_called()

    def test_no_local_root_can_still_select_cli_defaults(self):
        profile = self.runner.load_model_profile({"AW_CODEX_MODEL": "default",
                                                 "AW_CODEX_TIER": "default"})
        self.assertEqual(profile.arguments(), MEDIUM)
        self.assertEqual(self.runner.load_model_profile({}).label, DEFAULT_LABEL)

    def test_invalid_config_still_allows_history_and_disables_new_dispatch(self):
        self.write_config(b'{"model":"offline_detail')
        desk_root = self.root / "fixture-db"
        desk = self.jobs.Desk(desk_root)

        def seed():
            task = desk.create("runtime", "合成摘要", "纯本地用例", "检查历史", "隔离项目")
            desk.log(task, "result", "旧记录仍可查阅", state="done", engine="fixture")
            return task["id"]

        key = desk.change(seed)
        desk.close()
        desk = self.jobs.Desk(desk_root)
        self.addCleanup(desk.close)
        self.assertFalse(desk.enabled)
        self.assertEqual(self.jobs.current(desk.detail(key))["text"], "旧记录仍可查阅")
        self.assertEqual(desk.view()["tasks"][0]["id"], key)
        data = json.loads(desk.feed()[1])
        self.assertEqual(data["tasks"][0]["state"], "done")
        self.assertFalse(data["enabled"])
        self.assertIn("配置无效", data["warning"])
        self.assertNotIn("offline_detail", str(data))
        with self.assertRaises(ValueError):
            desk.action(dict(action="create", goal="新请求", workers=["runtime"]))
        self.runner._exe.assert_not_called()
        self.popen.assert_not_called()

    def test_cli_rejection_is_one_attempt_no_implicit_fallback(self):
        self.env["AW_CODEX_MODEL"] = "offline-unsupported"
        self.refuse = True
        with self.assertRaisesRegex(RuntimeError, "模型或选项不可用") as error:
            self.run_turn()
        self.popen.assert_called_once()
        self.assertNotIn("offline_detail", str(error.exception))
        argv = self.popen.call_args.args[0]
        self.assertIn("offline-unsupported", argv)
        self.assertNotIn(ORIGINAL, argv)
        self.assertIn('service_tier="priority"', argv)
        self.assertEqual(self.runner.model_label(), "offline-unsupported · Fast")


if __name__ == "__main__":
    unittest.main(verbosity=2)
