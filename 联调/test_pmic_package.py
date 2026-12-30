"""Offline PMIC release checks. Only temporary data and ephemeral loopback sockets."""

import ast
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
from hashlib import sha256
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import posixpath
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
with patch.object(sys, "path", [str(ROOT / "员工工作台"), *sys.path]):
    import core_peer
    import server

PACK = runpy.run_path(str(HERE / "生成PMIC包.py"))
CORE = runpy.run_path(str(HERE / "生成核心包.py"))
TRIAL = runpy.run_path(str(HERE / "生成试用包.py"))
FILES, PREFIX = PACK["FILES"], PACK["PREFIX"]
CMD = "打开PMIC辅助工作台.cmd"
MANUAL = "工程师使用指南.html"
SKILL = "ai-skills/pmic-workbench/SKILL.md"
GEOMETRY = "EDA导出工具/模板/原理图与版图标准模板.geometry.json"
WAVEFORM = "EDA导出工具/模板/仿真波形标准模板.csv"
TOOLS = {
    "template_geometry.json": (GEOMETRY, "application/json"),
    "template_waveform.csv": (WAVEFORM, "text/csv"),
    "virtuoso_export.il": ("EDA导出工具/virtuoso_export.il", "text/plain"),
    "virtuoso_to_aw.py": ("EDA导出工具/virtuoso_to_aw.py", "text/plain"),
    "spectre_to_aw_csv.py": ("EDA导出工具/spectre_to_aw_csv.py", "text/plain"),
}
GUIDE = (b'<!doctype html><html><head><title>Guide</title></head>'
         b'<body><script>\r\nconst a = 1;\r\n</script></body></html>')
SERVICE = (b'import core_service\n'
           b'markers = "PMIC_ONLY", b"aw.pmic.v1", 18746, "AW-PMIC-Workbench", "appHash"\n'
           b'raise RuntimeError("do not execute source files")\n')
PMIC_HEALTH = dict(service="staff-desk-v1", build="2.1", engineering="v1", access="owner-v1",
                   core="aw.core.v1", coreOnly=True, release="1.0-pmic", edition="pmic",
                   productName="AW PMIC辅助工作台")


def fixture(name):
    if name in (CMD, "launch.py", "员工工作台/core.html", "员工工作台/entry.html"):
        return (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
    if name == "员工工作台/server.py":
        return SERVICE
    if name == MANUAL:
        return GUIDE
    if name == SKILL:
        return b"---\nname: pmic-workbench\ndescription: fixture\n---\n# Guide\n"
    if name == GEOMETRY:
        return b'{"schema":"aw.design.geometry.v1"}'
    if name == WAVEFORM:
        return b"time_s,vout\n0,0\n"
    if name.startswith("中心设计/"):
        center = Path(name).parent.name
        key = CORE["CENTERS"][center]
        worker = dict(id=key + "_worker", name="测试岗", role="测试", brief="检查", instructions="验证")
        dept = dict(id=key + "_dept", name="测试部", owners=["负责人"], workers=[worker])
        return json.dumps(dict(schema="staff.v1", id=key, name=center, owners=["负责人"],
                               departments=[dept])).encode()
    if name.endswith(".py"):
        return b'import sys\nraise RuntimeError("no execution during packaging")\n'
    return ("Synthetic " + name + "\n").encode()


def redirect_directory(path, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=True)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="pmic-test-"))).resolve()
        self.src = self.root / "合成 独立副本!"
        self.office = self.src / "员工工作台"
        self.out = self.root / "pmic.zip"
        for name in FILES:
            path = self.src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(fixture(name))

    def build(self, output=None):
        with redirect_stdout(io.StringIO()):
            return PACK["build"](self.src, output or self.out)


class PmicPackage(Fixture):
    def test_exact_inventory_reproducible_zip_and_manifest(self):
        expected = (set(CORE["FILES"]) - {"打开核心工作台.cmd"}) | {
            CMD, MANUAL, SKILL, "AGENTS.md", "AI接入与协作指南.md", "安装AI技能.cmd", "安装AI技能.py",
            "ai-skills/pmic-workbench/references/data_contracts.md", "EDA导出工具/README.md",
            "docs/PMIC工程师使用指南.md", *(name for name, _ in TOOLS.values()),
        }
        self.assertEqual(FILES, tuple(sorted(expected)))
        self.assertEqual(len(FILES), 66)
        self.assertEqual(FILES.count("员工工作台/core_skills.py"), 1)
        self.assertEqual(PREFIX, "AW-PMIC-Workbench-1.0/")
        for name in ("CORE_ONLY", "PMIC_ONLY", "SHA256SUMS.txt", "员工工作台/core.sqlite3", "EDA导出工具/secret.py"):
            (self.src / name).write_bytes(b"private")
        digest = self.build()
        os.utime(self.src / "launch.py", (1000000000, 1000000000))
        other = self.root / "again.zip"
        self.assertEqual(self.build(other), digest)
        self.assertEqual(self.out.read_bytes(), other.read_bytes())
        self.assertEqual(sha256(self.out.read_bytes()).hexdigest(), digest)
        with ZipFile(self.out) as archive:
            names = sorted([*FILES, "PMIC_ONLY"])
            self.assertEqual(archive.namelist(), [PREFIX + n for n in sorted(names + ["SHA256SUMS.txt"])])
            self.assertIsNone(archive.testzip())
            manifest = []
            for name in names:
                data = archive.read(PREFIX + name)
                original = b"aw.pmic.v1" if name == "PMIC_ONLY" else fixture(name)
                if name.endswith(".cmd"):
                    original = original.replace(b"\n", b"\r\n")
                self.assertEqual(data, original, name)
                manifest.append(f"{sha256(data).hexdigest()}  {name}\n")
            self.assertEqual(archive.read(PREFIX + "SHA256SUMS.txt"), "".join(manifest).encode())

    def test_each_required_file_blocks_publication_if_missing(self):
        for name in FILES:
            with self.subTest(name=name):
                path = self.src / name
                path.unlink()
                with self.assertRaises((ValueError, OSError)):
                    self.build()
                self.assertFalse(self.out.exists())
                path.write_bytes(fixture(name))

    def test_links_existing_output_and_failed_readback_are_rejected(self):
        alias = self.root / "other.py"
        os.link(self.src / "安装AI技能.py", alias)
        with self.assertRaises(ValueError):
            self.build()
        alias.unlink()
        redirect = self.root / "redirect"
        redirect_directory(redirect, self.src)
        with self.assertRaises(ValueError):
            PACK["build"](redirect, self.out)
        with self.assertRaises(ValueError):
            self.build(redirect / "out.zip")
        with (patch.dict(PACK["build"].__globals__, verify_extract=Mock(side_effect=OSError)),
              self.assertRaises(OSError)):
            self.build()
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob("aw-pmic-pack-*")))
        self.out.write_bytes(b"previous release")
        with self.assertRaises(FileExistsError):
            self.build()
        self.assertEqual(self.out.read_bytes(), b"previous release")

    def test_actual_runtime_and_synthetic_distribution_assets_pass_audit(self):
        entries = {name: (ROOT / name).read_bytes() if name in CORE["FILES"] else fixture(name)
                   for name in FILES}
        PACK["audit"](entries)

    def test_shared_publisher_rolls_back_without_overwriting_competing_output(self):
        names = ("portable.zip", "setup.exe", "portable.sha256", "setup.sha256")
        with self.assertRaises(FileExistsError):
            with PACK["release"].stage_release(self.root, names, "test-release-") as stage:
                for name in names:
                    (stage / name).write_bytes(b"pending")
                (self.root / names[2]).write_bytes(b"other release")
        self.assertFalse(stage.exists())
        self.assertEqual((self.root / names[2]).read_bytes(), b"other release")
        self.assertEqual(set(self.root.iterdir()), {self.src, self.root / names[2]})

    def test_shared_zip_rejects_wrong_manifest_and_case_collisions(self):
        release = PACK["release"]
        with self.assertRaises(ValueError):
            release.add_manifest({"Core.py": b"one", "core.py": b"two"})
        with self.assertRaisesRegex(ValueError, "SHA256SUMS"):
            with release.stage_release(self.root, [self.out.name], "test-release-") as stage:
                entries = {"core.py": b"unverified", "SHA256SUMS.txt": b"bad"}
                archive = stage / self.out.name
                release.write_zip(archive, entries, PREFIX)
                release.verify_extract(archive, stage, entries, PREFIX)
        self.assertFalse(self.out.exists())
        self.assertFalse(stage.exists())

    def test_nested_imports_in_server_and_launcher_checked_in_both_editions(self):
        server_name = "员工工作台/server.py"
        source = SERVICE + b"""
core = ("CORE_ONLY", "aw.core.v1", "/api/session", "core.html")
def parse_document():
    import work, intake
class Local:
    def _engineering(self):
        import eda_bridge
class Http:
    def engineering(self):
        import eda_bridge
    def core_api(self):
        from core_service import CoreService
"""
        for package in (CORE, PACK):
            entries = {name: fixture(name) for name in package["FILES"]}
            if package is CORE:
                cmd = "打开核心工作台.cmd"
                entries[cmd] = (ROOT / cmd).read_bytes()
            entries[server_name] = source
            package["audit"](entries)
            for name, extra in (
                (server_name, b"        import eda_bridge"),
                (server_name, b"        import work, intake"),
                (server_name, b"        if self:\n            from outside import dep"),
                (server_name, b"        from . import core_store"),
                (server_name, b"        __import__('outside')"),
                (server_name, b"    def engineering(self):\n        import eda_bridge as other"),
                (server_name, b"    def engineering(self):\n        import eda_bridge, outside"),
                ("launch.py", b"def launch():\n    import outside"),
                ("launch.py", b"def launch():\n    from outside import dep"),
                ("launch.py", b"from importlib import import_module as load\nload('outside')"),
            ):
                with (self.subTest(package=package["PREFIX"], name=name, extra=extra),
                      self.assertRaisesRegex(ValueError, re.escape(name))):
                    package["audit"]({**entries, name: entries[name] + b"\n" + extra + b"\n"})

    def build_real_release(self, package):
        prefix = package["PREFIX"]
        output = self.root / (prefix.rstrip("/") + ".zip")
        with redirect_stdout(io.StringIO()):
            package["build"](ROOT, output)
        with ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
            files = {p.removeprefix(prefix) for p in archive.namelist()}
            self.assertEqual(len(files), len(archive.namelist()))
            manifest = []
            for name in sorted(files - {"SHA256SUMS.txt"}):
                data = archive.read(prefix + name)
                manifest.append(f"{sha256(data).hexdigest()}  {name}\n")
                if name.endswith(".md"):
                    for href in re.findall(r"\]\(([^)]+)\)", data.decode("utf-8-sig")):
                        url = urlsplit(href)
                        if url.scheme or url.netloc or not url.path:
                            continue
                        target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(url.path)))
                        self.assertIn(target, files, f"{prefix}{name} -> {href}")
            self.assertEqual(archive.read(prefix + "SHA256SUMS.txt"), "".join(manifest).encode())
        return output

    def test_real_core_and_pmic_release_manifests_and_markdown_links(self):
        for package in (CORE, PACK):
            with self.subTest(package=package["PREFIX"]):
                self.build_real_release(package)

    def test_trial_package_only_allows_cloud_placeholder_reparse_tags(self):
        path = Mock()
        info = path.lstat.return_value = SimpleNamespace(
            st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_nlink=1, st_size=64,
        )
        for directory in (False, True):
            info.st_mode = stat.S_IFDIR if directory else stat.S_IFREG
            for index in range(16):
                info.st_reparse_tag = 0x9000001A | (index << 12)
                with self.subTest(directory=directory, cloud=index):
                    self.assertIs(TRIAL["checked"](path, directory), info)
            for tag in (0, 0xA0000003, 0xA000000C, 0x9001001A):
                info.st_reparse_tag = tag
                with self.subTest(directory=directory, tag=tag), self.assertRaises(ValueError):
                    TRIAL["checked"](path, directory)
        info.st_mode = stat.S_IFLNK
        info.st_reparse_tag = 0x9000001A
        with self.assertRaisesRegex(ValueError, "拒绝链接"):
            TRIAL["checked"](path, directory=False)

    @unittest.skipUnless((ROOT / "README.workbench.md").is_file(), "standalone PMIC repo omits V0.9 trial files")
    def test_trial_package_contains_all_local_imports_and_served_assets(self):
        with ZipFile(self.build_real_release(TRIAL)) as archive:
            prefix = TRIAL["PREFIX"]
            files = {p.removeprefix(prefix) for p in archive.namelist()}
            staff = {p.removeprefix("员工工作台/") for p in files if p.startswith("员工工作台/")}
            self.assertTrue(set(CORE["RUNTIME"]) <= staff)
            self.assertFalse({name for name, mime in server.ASSETS.values()} - staff)
            self.assertIn("部门协作/local_bridge.js", files)
            for name in staff:
                if not name.endswith(".py"):
                    continue
                for node in ast.walk(ast.parse(archive.read(prefix + "员工工作台/" + name))):
                    if isinstance(node, ast.Import):
                        imports = [item.name for item in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        imports = [node.module]
                    else:
                        continue
                    for module in imports:
                        dependency = module.split(".")[0]
                        if dependency not in sys.stdlib_module_names:
                            py = dependency + ".py"
                            self.assertTrue(py in staff or "部门协作/" + py in files, (name, py))
        self.assertEqual(len(TRIAL["NAMES"]), 64)  # historical desktop helper

    def test_guide_accepts_only_complete_plain_inline_scripts(self):
        for snippet in ("<script src='relative.js'></script>", "<script defer></script>",
                        "<script>unclosed", "<script/>", "<svg><script/></svg>"):
            with self.subTest(snippet=snippet), self.assertRaises(ValueError):
                parser = PACK["GuidePage"]()
                parser.feed("<html><body>" + snippet + "</body></html>")
                parser.close()

    def test_python_syntax_dependencies_and_asset_validation(self):
        entries = {name: fixture(name) for name in FILES}
        for name in FILES:
            if name.endswith(".py"):
                with self.subTest(syntax=name), self.assertRaises(SyntaxError):
                    PACK["audit"]({**entries, name: entries[name] + b"\nreturn 3\n"})
        cases = [
            ("launch.py", b'print("core")'),
            ("launch.py", fixture("launch.py").replace(b"appHash", b"oldField")),
            (CMD, fixture(CMD).replace(b"launch.py pmic", b"launch.py core")),
            (CMD, fixture(CMD).replace(b" jobs.py ", b" ")),
            ("员工工作台/core_service.py", b"def bad():\n    import outside_release\n"),
            ("员工工作台/server.py", SERVICE + b"def bad():\n    import eda_bridge\n"),
            ("员工工作台/server.py", SERVICE + b"import requests\n"),
            ("员工工作台/jobs.py", b"from . import secret\n"),
            ("中心设计/研发中心/组织.json", b'{}'),
            (MANUAL, b"<html><body><section>broken</body></html>"),
            (MANUAL, GUIDE.replace(b"<script>", b'<script src="https://example.invalid/x.js">')),
            (MANUAL, GUIDE.replace(b"</head>", b'<LINK HREF="HTTP://example.invalid/x.css"></head>')),
            (MANUAL, GUIDE.replace(b"<script>", b'<script src="&#47;&#47;example.invalid/x.js">')),
            (SKILL, b"# No frontmatter\nname: pmic-workbench\n"),
            (SKILL, b"---\nname: other\n---\nname: pmic-workbench\n"),
            (GEOMETRY, b'{"schema":"aw.design.geometry.v2"}'),
            (GEOMETRY, b'{"schema":"aw.design.geometry.v1", "value":NaN}'),
            (GEOMETRY, b"{"),
            (WAVEFORM, b"\xff"),
            (WAVEFORM, b" \n"),
        ]
        for token in (b"PMIC_ONLY", b"aw.pmic.v1", b"18746", b"AW-PMIC-Workbench", b"appHash"):
            cases.append(("员工工作台/server.py", SERVICE.replace(token, b"0")))
        for name in ("安装AI技能.py", "EDA导出工具/virtuoso_to_aw.py", "EDA导出工具/spectre_to_aw_csv.py"):
            cases.extend(((name, b"import json, requests"), (name, b"def bad():\n    from jobs import Desk")))
            cases.append((name, b"from importlib import import_module as load\nload('third_party')"))
        for name, data in cases:
            with self.subTest(name=name, data=data[:100]), self.assertRaises(ValueError):
                PACK["audit"]({**entries, name: data})


class Launch(Fixture):
    def setUp(self):
        super().setUp()
        self.launch = runpy.run_path(str(self.src / "launch.py"))
        self.main = self.launch["main"]
        self.probe = Mock(return_value={})
        self.enterContext(patch.dict(self.main.__globals__, _health=self.probe))
        self.start = self.enterContext(patch("subprocess.run"))
        self.start.return_value.returncode = 0
        self.enterContext(patch("webbrowser.open", side_effect=AssertionError("unexpected browser")))

    def invoke(self, *args):
        with patch.object(sys, "argv", ["launch.py", *args]), redirect_stdout(io.StringIO()) as out:
            code = self.main()
        return code, out.getvalue()

    def test_cli_diagnose_and_every_missing_runtime_entry(self):
        runtime = CORE["RUNTIME"]
        self.assertEqual(len(runtime), 42)
        self.assertEqual(runtime[runtime.index("core_agent.py") + 1], "core_skills.py")
        self.assertEqual(self.launch["CORE_ENTRIES"], runtime)
        for command in (CMD, "打开核心工作台.cmd"):
            self.assertIn(b"files='" + " ".join(runtime).encode() + b"'.split()", (ROOT / command).read_bytes())
        self.assertEqual(self.invoke("pmic", "--diagnose"),
                         (0, f"Python {sys.version.split()[0]} AW PMIC ready · V1.0\n"))
        (self.src / "PMIC_ONLY").write_bytes(b"aw.pmic.v1")
        self.assertEqual(self.invoke("--diagnose"), self.invoke("pmic", "--diagnose"))
        for name in runtime:
            with self.subTest(module=name):
                path = self.office / name
                path.unlink()
                code, text = self.invoke("pmic", "--diagnose")
                self.assertEqual(code, 2)
                self.assertIn(name, text)
                path.write_bytes(fixture("员工工作台/" + name))
        self.probe.assert_not_called()
        self.start.assert_not_called()

    def test_launcher_reuses_only_matching_service_and_preserves_markers(self):
        (self.src / "PMIC_ONLY").write_bytes(b"aw.pmic.v1")
        self.assertEqual(self.invoke("core")[0], 2)
        self.assertEqual(self.invoke("team")[0], 2)
        self.probe.assert_not_called()
        self.probe.return_value = PMIC_HEALTH
        self.assertEqual(self.invoke("--no-browser")[0], 0)
        self.probe.assert_called_once_with("http://127.0.0.1:18746/")
        for field, value in (("edition", "core"), ("coreOnly", 1), ("release", "1.3-core"),
                             ("core", "old"), ("service", "other")):
            with self.subTest(field=field):
                self.probe.return_value = {**PMIC_HEALTH, field: value}
                self.assertEqual(self.invoke("pmic", "--no-browser")[0], 1)
        self.start.assert_not_called()
        self.probe.return_value = {}
        self.assertEqual(self.invoke("pmic")[0], 0)
        self.start.assert_called_once_with(
            [sys.executable, "-B", "-X", "utf8", "server.py", "--pmic", "--open"], cwd=self.office
        )
        (self.src / "PMIC_ONLY").unlink()
        (self.src / "CORE_ONLY").write_bytes(b"aw.core.v1")
        self.assertEqual(self.invoke("pmic")[0], 2)

    def test_launcher_verifies_directory_before_opening_or_issuing_an_entry(self):
        root = os.path.normcase(os.path.abspath(str(self.src)))
        own = sha256(root.encode("utf-8")).hexdigest()[:16]
        other = sha256((root + "-other").encode("utf-8")).hexdigest()[:16]
        entry = Mock(return_value="synthetic-entry")
        with patch.dict(self.main.__globals__, _desktop_url=entry):
            for mode, health in (("pmic", PMIC_HEALTH),
                                 ("core", dict(PMIC_HEALTH, edition="core", release="1.3-core")),
                                 ("open", dict(PMIC_HEALTH, edition=None, release="0.9", coreOnly=False))):
                with self.subTest(mode=mode):
                    for reported in (other, "invalid", 123):
                        self.probe.return_value = dict(health, appHash=reported)
                        code, message = self.invoke(mode)
                        self.assertEqual(code, 1)
                        self.assertIn("另一目录", message)
                        self.assertEqual(self.invoke(mode, "--no-browser")[0], 1)
                        self.assertEqual(self.invoke(mode, "--print-entry"), (1, ""))
                    entry.assert_not_called()
                    for reported in (own, own.upper(), ""):
                        self.probe.return_value = dict(health, appHash=reported)
                        self.assertEqual(self.invoke(mode, "--no-browser")[0], 0)
                        self.assertEqual(self.invoke(mode, "--print-entry"), (0, "synthetic-entry\n"))
                    entry.reset_mock()
        self.start.assert_not_called()


class InstalledCommand(Fixture):
    @unittest.skipUnless(os.name == "nt", "Windows CMD")
    def test_extracted_diagnosis_in_isolation(self):
        self.build()
        with ZipFile(self.out) as archive:
            archive.extractall(self.root)
        installed = self.root / PREFIX
        cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
        env = os.environ.copy()
        for key in ("HOME", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "TEMP", "TMP"):
            env[key] = str(self.root)
        env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), str(cmd.parent)))

        def diagnose(*args):
            return subprocess.run(args, cwd=installed, env=env, capture_output=True, timeout=15,
                                  stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)

        result = diagnose(sys.executable, "-I", "-B", "-X", "utf8", "launch.py", "pmic", "--diagnose")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("AW PMIC ready · V1.0".encode(), result.stdout)
        (installed / "launch.py").write_bytes(b'raise RuntimeError("CMD diagnosis executed launch.py")\n')
        result = diagnose(cmd, "/d", "/c", CMD, "--diagnose")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"AW PMIC ready V1.0", result.stdout)
        (installed / "员工工作台/core_knowledge.css").unlink()
        result = diagnose(cmd, "/d", "/c", CMD, "--diagnose")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"core_knowledge.css", result.stdout)


class Isolation(unittest.TestCase):
    def test_server_marker_requires_exact_bytes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        staff = root / "员工工作台"
        staff.mkdir()
        script = staff / "server.py"
        script.write_bytes((ROOT / "员工工作台/server.py").read_bytes())
        for marker in (b"aw.pmic.v1", b"aw.pmic.v1\n", b"aw.core.v1", b""):
            with self.subTest(marker=marker):
                (root / "PMIC_ONLY").write_bytes(marker)
                api = runpy.run_path(str(script))
                expected = marker == b"aw.pmic.v1"
                self.assertIs(api["PMIC_ONLY"], expected)
                with api["Local"](0) as srv:
                    self.assertIs(srv.pmic_only, expected)
                    self.assertIs(srv.core_only, expected)

    def test_peer_rejects_all_desktop_ports_without_opening_sockets(self):
        for port in (18743, 18745, 18746, 8743):
            with self.subTest(port=port), self.assertRaises(ValueError):
                core_peer.endpoint("127.0.0.1", port, allow_loopback=True)

    def test_run_chooses_port_and_data_root_without_binding(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "AW-Workers"
        for flags, marker, port, directory in (
            ([], False, 18743, "AW-Workers"),
            (["--core"], False, 18745, "AW-Design-Core"),
            (["--pmic"], False, 18746, "AW-PMIC-Workbench"),
            ([], True, 18746, "AW-PMIC-Workbench"),
            (["--core"], True, 18746, "AW-PMIC-Workbench"),
        ):
            with (self.subTest(flags=flags, marker=marker), patch.object(sys, "argv", ["server.py", *flags]),
                  patch.multiple(server, HOME=home, CORE_ONLY=False, PMIC_ONLY=marker),
                  patch.object(server, "Local") as local, patch.object(server.jobs, "Desk") as desk,
                  patch.object(threading, "Thread"), redirect_stdout(io.StringIO())):
                desk.return_value.active = desk.return_value._core_groups = {}
                server.run()
                local.assert_called_once_with(port, core_only=port != 18743, pmic_only=port == 18746)
                desk.assert_called_once_with(home.parent / directory, resume_report="",
                                             enabled=None if port == 18743 else True)

    def test_status_rejects_wrong_release_or_edition_without_network(self):
        with (patch("urllib.request.build_opener") as opener, patch.object(server, "Local") as local,
              patch.multiple(server, CORE_ONLY=False, PMIC_ONLY=False)):
            for mode, delta, ok in (
                ("--pmic", {}, True), ("--pmic", {"edition": "core"}, False),
                ("--pmic", {"release": "1.3-core"}, False), ("--pmic", {"coreOnly": 1}, False),
                ("--core", {}, False), ("--core", {"release": "1.3-core"}, False),
                ("--core", {"release": "1.3-core", "edition": "core"}, True),
            ):
                with (self.subTest(mode=mode, delta=delta), patch.object(sys, "argv", ["server.py", mode, "--status"]),
                      redirect_stdout(io.StringIO()) as out):
                    reply = json.dumps({**PMIC_HEALTH, **delta}).encode()
                    opener.return_value.open.return_value.__enter__.return_value = io.BytesIO(reply)
                    server.run()
                    self.assertEqual(out.getvalue().strip(), "已启动" if ok else "未启动")
            local.assert_not_called()

    def test_server_bind_race_never_opens_a_different_installation(self):
        other = dict(PMIC_HEALTH, appHash="0123456789abcdef")
        with (patch.object(sys, "argv", ["server.py", "--pmic", "--open"]),
              patch.object(server, "Local", side_effect=OSError("already bound")),
              patch.object(server, "_health", return_value=other),
              patch.object(server.desk_access, "desktop_url") as entry,
              patch("webbrowser.open") as browser):
            with self.assertRaisesRegex(SystemExit, "另一目录"):
                server.run()
            entry.assert_not_called()
            browser.assert_not_called()

    def test_server_and_launcher_bound_health_and_refuse_redirects(self):
        for probe in (server._health, runpy.run_path(str(ROOT / "launch.py"))["_health"]):
            with self.subTest(probe=probe), patch("urllib.request.build_opener") as opener:
                response = opener.return_value.open.return_value.__enter__
                data = json.dumps(PMIC_HEALTH).encode().ljust(32 * 1024)
                response.return_value = io.BytesIO(data)
                self.assertEqual(probe("http://127.0.0.1:0/"), PMIC_HEALTH)
                proxy, handler = opener.call_args.args
                self.assertEqual(proxy.proxies, {})
                self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "/elsewhere"))
                response.return_value = io.BytesIO(data + b"   ")
                self.assertEqual(probe("http://127.0.0.1:0/"), {})
                self.assertEqual(response.return_value.tell(), len(data) + 1)
                response.return_value = io.BytesIO(data)
                clock = Mock()
                clock.monotonic.side_effect = [0, 0, 2, 2, 2, 2]
                with patch.dict(probe.__globals__, time=clock):
                    self.assertEqual(probe("http://127.0.0.1:0/"), {})



class StaticHTTP(Fixture):
    @contextmanager
    def serving(self, **edition):
        with (patch.multiple(server, ROOT=self.office, HOME=self.root / "unused", CORE_ONLY=False),
              server.Local(0, **edition) as srv):
            self.assertEqual(srv.server_address[0], "127.0.0.1")
            self.assertNotIn(srv.server_port, (8743, 18743, 18745, 18746))
            # server.run() normally attaches the desk before serving requests.
            srv.desk = SimpleNamespace(lock=threading.RLock(), active={}, _pending={}, rows={})
            thread = threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                yield srv
            finally:
                srv.shutdown()
                thread.join(3)
                self.assertFalse(thread.is_alive())

    def get(self, srv, route, status=200, **headers):
        conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        try:
            conn.request("GET", route, headers={"Sec-Fetch-Site": "same-origin", **headers})
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, status, route)
            self.assertNotIn("X-AW-Token", response.headers)
            return data, response.headers
        finally:
            conn.close()

    def post(self, srv, route, action):
        session = srv.access.redeem(srv.access.issue())
        headers = {"Sec-Fetch-Site": "same-origin", "Origin": srv.origin,
                   "X-AW-Token": srv.token, "Content-Type": "application/json", **session}
        conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=8)
        try:
            conn.request("POST", route, json.dumps({"action": action}), headers)
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def wait_for_advisories(self, srv, count):
        # A client can finish reading the response just before the handler's
        # finally block releases its registration.
        deadline = time.monotonic() + 2
        while True:
            with srv._gate:
                active = srv._advisory_busy
            if active == count or time.monotonic() >= deadline:
                self.assertEqual(active, count)
                return
            time.sleep(.01)

    def test_advisories_block_shutdown_until_last_response_including_errors(self):
        actions = ("ingestDocument", "simplifyGoal", "distillArchitectureCards", "planTask", "analyzeKnowledge")
        entered = {action: threading.Event() for action in actions}
        release = {action: threading.Event() for action in actions}

        def operate(body):
            action = body["action"]
            entered[action].set()
            if not release[action].wait(6):
                raise TimeoutError
            if action == "ingestDocument":
                raise ValueError("synthetic extraction failure")
            return {"ok": True}

        with (self.serving(pmic_only=True) as srv,
              patch.object(sys, "path", [str(ROOT / "员工工作台"), *sys.path]),
              patch.object(srv, "core", return_value=SimpleNamespace(operate=operate)),
              ThreadPoolExecutor(max_workers=len(actions)) as pool):
            requests = {key: pool.submit(self.post, srv, "/api/core", key) for key in actions}
            try:
                for key in actions:
                    self.assertTrue(entered[key].wait(4), key)
                for left, key in enumerate(actions):
                    self.wait_for_advisories(srv, len(actions) - left)
                    self.assertIs(json.loads(self.get(srv, "/health")[0])["busy"], True)
                    self.assertEqual(self.post(srv, "/api/action", "shutdown"), 400)
                    self.assertFalse(srv._closing)
                    release[key].set()
                    self.assertEqual(requests[key].result(4), 400 if key == "ingestDocument" else 200)
            finally:
                for event in release.values():
                    event.set()
            self.wait_for_advisories(srv, 0)
            self.assertIs(json.loads(self.get(srv, "/health")[0])["busy"], False)
            srv.begin_shutdown()
            self.assertEqual(self.post(srv, "/api/core", "planTask"), 409)
            self.assertEqual(srv._advisory_busy, 0)

    def test_parser_and_each_held_attachment_slot_block_shutdown(self):
        with self.serving() as srv:
            with server.ATTACH:
                self.assertIs(json.loads(self.get(srv, "/health")[0])["busy"], True)
                with self.assertRaises(ValueError):
                    srv.begin_shutdown()
                with server.ATTACH:
                    self.assertEqual(self.post(srv, "/api/parse", "parse"), 400)
                self.assertTrue(srv.work_busy())
            self.wait_for_advisories(srv, 0)
            self.assertFalse(srv.work_busy())

            def parse(body):
                self.assertEqual(srv._advisory_busy, 1)
                self.assertIs(json.loads(self.get(srv, "/health")[0])["busy"], True)
                with self.assertRaises(ValueError):
                    srv.begin_shutdown()
                raise ValueError("synthetic parser failure")

            with patch.object(server, "parse_document", side_effect=parse) as parser:
                self.assertEqual(self.post(srv, "/api/parse", "parse"), 400)
                self.wait_for_advisories(srv, 0)
                self.assertIs(json.loads(self.get(srv, "/health")[0])["busy"], False)
                srv.begin_shutdown()
                self.assertEqual(self.post(srv, "/api/parse", "parse"), 409)
                parser.assert_called_once()

    def test_pmic_health_and_html_only_branding_leaves_core_intact(self):
        with self.serving(pmic_only=True) as srv:
            self.assertTrue(srv.pmic_only and srv.core_only)
            health = json.loads(self.get(srv, "/health")[0])
            self.assertEqual(health.pop("generation"), srv.access.generation)
            self.assertGreaterEqual(health.pop("uptime_s"), 0)
            # The native launcher also supports previous servers without these fields.
            if hasattr(server, "_desk_busy") or "appHash" in health or "busy" in health:
                root = os.path.normcase(os.path.abspath(self.office.parent))
                self.assertEqual(health.pop("appHash"), sha256(root.encode("utf-8")).hexdigest()[:16])
                self.assertIs(health.pop("busy"), False)
                for bucket, value in (("active", True), ("_pending", True),
                                      ("rows", {"state": "queued"}), ("rows", {"state": "running"})):
                    with self.subTest(bucket=bucket, value=value):
                        records = getattr(srv.desk, bucket)
                        with srv.desk.lock:
                            records["fake"] = value
                        self.assertIs(json.loads(self.get(srv, "/health")[0])["busy"], True)
                        with srv.desk.lock:
                            records.clear()
                self.assertIs(json.loads(self.get(srv, "/health")[0])["busy"], False)
            self.assertEqual(health, PMIC_HEALTH)
            self.assertIs(health["coreOnly"], True)
            for route in ("/", "/core", "/index.html"):
                html, headers = self.get(srv, route)
                self.assertIn("AW · PMIC辅助工作台 V1.0".encode(), html)
                self.assertIn("AW PMIC辅助工作台".encode(), html)
                self.assertIn(b'PMIC / 1.0', html)
                self.assertIn(b'<body class="aw-core" data-edition="pmic">', html)
                self.assertNotIn("sha256-", headers["Content-Security-Policy"])
            entry = self.get(srv, "/entry")[0].decode()
            self.assertIn("AW PMIC辅助工作台 V1.0", entry)
            self.assertIn("请双击桌面「PMIC辅助工作台」图标或从右下角系统托盘打开工作台。", entry)
            self.assertNotIn(".cmd", entry)
            self.get(srv, "/api/core", 401)
            self.get(srv, "/engineering", 404)
        with self.serving(core_only=True) as srv:
            health = json.loads(self.get(srv, "/health")[0])
            self.assertEqual((health["release"], health["edition"]), ("1.3-core", "core"))
            self.assertIs(health["coreOnly"], True)
            for route, name in (("/core", "core.html"), ("/entry", "entry.html")):
                self.assertEqual(self.get(srv, route)[0], fixture("员工工作台/" + name))
        with self.serving() as srv:
            health = json.loads(self.get(srv, "/health")[0])
            self.assertEqual(health["release"], "0.9")
            self.assertIs(health["coreOnly"], False)
            self.get(srv, "/eda-tools/template_geometry.json", 404)

    def test_manual_priority_csp_and_fallback(self):
        backup = self.src / "docs" / MANUAL
        backup.write_bytes(b"<html><body>backup</body></html>")
        with self.serving(pmic_only=True) as srv:
            data, headers = self.get(srv, "/manual")
            self.assertEqual(data, GUIDE)
            self.assertEqual(headers.get_content_type(), "text/html")
            digest = b64encode(sha256(b"\nconst a = 1;\n").digest()).decode()
            self.assertIn(f"script-src 'self' 'sha256-{digest}'", headers["Content-Security-Policy"])
            self.get(srv, "/manual", 403, **{"Sec-Fetch-Site": "cross-site"})
            os.link(self.src / MANUAL, self.root / "hardlink")
            self.assertEqual(self.get(srv, "/manual")[0], backup.read_bytes())
            (self.src / MANUAL).unlink()
            backup.unlink()
            data, headers = self.get(srv, "/manual")
            self.assertEqual(data, fixture("docs/PMIC工程师使用指南.md"))
            self.assertEqual(headers.get_content_type(), "text/plain")
            (self.src / "docs/PMIC工程师使用指南.md").unlink()
            data, headers = self.get(srv, "/manual")
            self.assertEqual(data, fixture("docs/核心工作台.md"))
            self.assertEqual(headers.get_content_type(), "text/plain")
            (self.src / "docs/核心工作台.md").unlink()
            self.get(srv, "/manual", 404)

    def test_manual_multiple_hashes_and_core_never_falls_back_to_pmic(self):
        doc = GUIDE.replace(b"</body>", b"<ScRiPt>\rx&y\r</script><!--<script>hidden</script>--></body>")
        (self.src / MANUAL).write_bytes(doc)
        parser = PACK["GuidePage"]()
        parser.feed(doc.decode())
        parser.close()
        with self.serving(pmic_only=True) as srv:
            csp = self.get(srv, "/manual")[1]["Content-Security-Policy"]
            self.assertEqual(csp.count("'sha256-"), 2)
            for text in (b"\nconst a = 1;\n", b"\nx&y\n"):
                self.assertIn("'sha256-" + b64encode(sha256(text).digest()).decode() + "'", csp)
            self.assertEqual(server._manual_script_hash(b"<script src='x'>fake</script><script>unclosed"), "")
        with self.serving(core_only=True) as srv:
            data, headers = self.get(srv, "/manual")
            self.assertEqual(data, fixture("docs/核心工作台.md"))
            self.assertNotIn("sha256-", headers["Content-Security-Policy"])
            (self.src / "docs/核心工作台.md").unlink()
            self.get(srv, "/manual", 404)

    def test_both_editions_serve_exact_downloads_without_api_headers(self):
        for edition in (dict(core_only=True), dict(pmic_only=True)):
            with self.subTest(edition=edition), self.serving(**edition) as srv:
                manual = GUIDE if srv.pmic_only else fixture("docs/核心工作台.md")
                self.assertEqual(self.get(srv, "/manual")[0], manual)
                for name, (path, mime) in TOOLS.items():
                    route = "/eda-tools/" + name
                    data, headers = self.get(srv, route, **{"Sec-Fetch-Mode": "navigate"})
                    self.assertEqual(data, fixture(path))
                    self.assertEqual(headers.get_content_type(), mime)
                    self.assertEqual(headers["Content-Disposition"], f'attachment; filename="{name}"')
                    self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                    self.get(srv, route, 403, Origin="https://example.invalid")
                for path in ("../launch.py", "%2e%2e/launch.py", "README.md", "VIRTUOSO_EXPORT.IL", "unknown"):
                    self.get(srv, "/eda-tools/" + path, 404)

    def test_download_missing_link_oversize_and_redirected_parent(self):
        path = self.src / WAVEFORM
        route = "/eda-tools/template_waveform.csv"
        with self.serving(pmic_only=True) as srv:
            path.unlink()
            self.get(srv, route, 404)
            path.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
            self.get(srv, route, 404)
            path.write_bytes(b"private")
            alias = self.root / "link"
            os.link(path, alias)
            self.get(srv, route, 404)
            alias.unlink()
            other = self.root / "outside"
            path.parent.rename(other)
            redirect_directory(path.parent, other)
            self.get(srv, route, 404)


if __name__ == "__main__":
    unittest.main()
