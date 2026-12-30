"""Offline checks for AW Core. All package inputs and any executed entrypoint are fixtures."""

from contextlib import redirect_stdout
from hashlib import sha256
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
PACK = runpy.run_path(str(HERE / "生成核心包.py"))
FILES, PREFIX = PACK["FILES"], PACK["PREFIX"]
LAUNCH = b"""
import sys
from pathlib import Path
assert sys.argv[1:] == ["core"]
root = Path(__file__).resolve().parent
assert (root / "CORE_ONLY").read_bytes() == b'aw.core.v1'
print("synthetic core entry")
"""
SERVER = b"""
import core_service
MARKER = "CORE_ONLY", b"aw.core.v1", "/api/session", "core.html"
raise RuntimeError("The packager must not execute server code")
"""
MAIN = (
    b'<script src="/access.js"></script><script src="/core_collab.js"></script><script src="/core.js"></script><link rel="stylesheet" href="/core.css">'
    b'<script src="/design_view.js"></script><link rel="stylesheet" href="/design_view.css">'
    b'<script src="/core_review.js"></script><link rel="stylesheet" href="/core_review.css">'
    b'<script src="/core_knowledge.js"></script><link rel="stylesheet" href="/core_knowledge.css">'
)
ENTRY = (
    b'<link href="/teamdesk.css" rel="stylesheet"><script src="/access.js"></script>'
)


def fixture(name):
    if name == "打开核心工作台.cmd":
        return (HERE.parent / name).read_bytes().replace(b"\r\n", b"\n")
    if name == "launch.py":
        return LAUNCH
    if name == "员工工作台/server.py":
        return SERVER
    if name == "员工工作台/core.html":
        return MAIN
    if name == "员工工作台/entry.html":
        return ENTRY
    if name.endswith(".json"):
        center = Path(name).parent.name
        key = PACK["CENTERS"][center]
        worker = dict(id=key + "_worker", name="测试岗", role="测试", brief="检查",
                      instructions="核实与记录")
        department = dict(id=key + "_dept", name="测试部", owners=["部门负责人"], workers=[worker])
        return json.dumps(
            dict(
                schema="staff.v1",
                id=key, name=center, owners=["中心负责人"],
                departments=[department],
            )
        ).encode()
    if name.endswith(".py"):
        return b'raise RuntimeError("synthetic module must not execute")\n'
    return ("Synthetic " + name + "\n").encode()


class LaunchHealth(unittest.TestCase):
    def setUp(self):
        self.launch = runpy.run_path(str(HERE.parent / "launch.py"))
        self.probe = self.launch["_health"]
        self.url = "http://127.0.0.1:18743/"
        self.opener = self.enterContext(patch("urllib.request.build_opener")).return_value
        self.response = self.opener.open.return_value.__enter__

    def test_exact_limit_and_oversize_json(self):
        limit = 32 * 1024
        data = b'{"service":"staff-desk-v1"}'.ljust(limit)
        self.response.return_value = io.BytesIO(data)
        self.assertEqual(self.probe(self.url), json.loads(data))
        self.assertEqual(self.opener.open.call_args.args, (self.url + "health",))
        self.response.return_value = io.BytesIO(data + b" " * limit)
        self.assertEqual(self.probe(self.url), {})
        self.assertEqual(self.response.return_value.tell(), limit + 1)

    def test_malformed_partial_or_deep_response_is_offline(self):
        body = b'{"service":"staff-desk-v1","build":"2.1","access":"owner-v1","coreOnly":false,"release":"0.9"}'

        def response(size):
            wire = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % size + body)
            reply = http.client.HTTPResponse(SimpleNamespace(makefile=lambda *args: wire))
            reply.begin()
            return reply

        with (patch.object(sys, "argv", ["launch.py", "open", "--no-browser"]),
              patch("subprocess.run", side_effect=AssertionError("unexpected server launch")),
              patch("threading.excepthook") as uncaught,
              redirect_stdout(io.StringIO())):
            self.response.return_value = response(len(body))
            self.assertEqual(self.launch["main"](), 0)
            for data in (response(len(body) + 1), io.BytesIO(b"[" * 2000 + b"]" * 2000), io.BytesIO(b"[]")):
                self.response.return_value = data
                self.assertEqual(self.launch["main"](), 1)
            self.opener.open.side_effect = http.client.BadStatusLine("broken")
            self.assertEqual(self.launch["main"](), 1)
            uncaught.assert_not_called()

    def test_only_legacy_desk_may_omit_edition_metadata(self):
        for mode in ("desk", "open", "core"):
            for fields in ({}, {"build": "2.1", "access": "owner-v1"},
                           {"coreOnly": True}, {"edition": "pmic"}):
                with (self.subTest(mode=mode, fields=fields),
                      patch.object(sys, "argv", ["launch.py", mode, "--no-browser"]),
                      patch("subprocess.run", side_effect=AssertionError("unexpected launch")),
                      redirect_stdout(io.StringIO())):
                    self.response.return_value = io.BytesIO(json.dumps(
                        dict(service="staff-desk-v1", **fields)
                    ).encode())
                    self.assertEqual(self.launch["main"](), 0 if not fields and mode != "core" else 1)

    def test_deadline_includes_wait_for_headers(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def stalled(*args, **kwargs):
            started.set()
            release.wait(3)
            finished.set()
            raise TimeoutError

        self.opener.open.side_effect = stalled
        with patch.dict(self.probe.__globals__, HEALTH_TIMEOUT=0.2):
            try:
                self.assertEqual(self.probe(self.url), {})
                self.assertTrue(started.is_set())
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                self.assertTrue(finished.wait(2))

    def test_slow_trickle_stops_at_monotonic_deadline(self):
        clock = SimpleNamespace(now=0)

        class SlowBody(io.BytesIO):
            def read(self, size):
                clock.now += 0.4
                return super().read(1)

        self.response.return_value = SlowBody(b'{"service":"staff-desk-v1"}')
        with patch.dict(self.probe.__globals__, time=SimpleNamespace(monotonic=lambda: clock.now)):
            self.assertEqual(self.probe(self.url), {})
        self.assertEqual(self.response.return_value.tell(), 3)


class DesktopCapture(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows desktop launcher")
    def test_timeout_reaps_only_a_live_child_and_preserves_timeout(self):
        # Shadow Process so this can exercise Capture without starting Python or a service.
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fixture = root / "CaptureFixture.cs"
        fixture.write_text(r"""
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;

sealed class Process : IDisposable
{
    static int scenario;
    static string trace;
    public static Process Start(ProcessStartInfo info) { return new Process(); }
    public StringReader StandardOutput = new StringReader("");
    public StringReader StandardError = new StringReader("");
    public int ExitCode { get { return 0; } }
    public bool HasExited { get { return scenario == 1; } }
    public bool WaitForExit(int ms) { trace += "wait" + ms; return false; }
    public void Kill()
    {
        trace += "kill";
        if (scenario == 2) throw new InvalidOperationException();
        if (scenario == 3) throw new System.ComponentModel.Win32Exception();
    }
    public void Dispose() { trace += "dispose"; }
    static int Main()
    {
        var capture = typeof(Launcher).GetMethod("Capture", BindingFlags.Static | BindingFlags.NonPublic);
        string[] expected = { "killwait500", "", "kill", "kill" };
        for (scenario = 0; scenario < expected.Length; ++scenario)
        {
            trace = "";
            try { capture.Invoke(null, new object[] { new ProcessStartInfo(), 42, 0 }); return 1; }
            catch (TargetInvocationException e)
            {
                if (!(e.InnerException is TimeoutException)) throw;
            }
            if (trace != "wait42" + expected[scenario] + "dispose") return 10 + scenario;
        }
        return 0;
    }
}
""", encoding="utf-8")
        csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        runner = root / "CaptureFixture.exe"
        options = dict(cwd=root, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        subprocess.run([csc, "/nologo", "/codepage:65001", "/main:Process", f"/out:{runner}",
                        "/r:System.Drawing.dll", "/r:System.Web.Extensions.dll",
                        "/r:System.Windows.Forms.dll", HERE.parent / "桌面入口/Launcher.cs", fixture],
                       **options)
        subprocess.run([runner], **options)


class CorePackage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="core-release-check-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = self.root / "干净 独立副本"
        self.out = self.root / "preview.zip"
        for name in FILES:
            target = self.src / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(fixture(name))

    def build(self, path=None):
        with redirect_stdout(io.StringIO()):
            return PACK["build"](self.src, path or self.out)

    def test_inventory_and_reproducibility(self):
        for name in (
            "CORE_ONLY",
            "SHA256SUMS.txt",
            "AW-Desk.exe",
            "员工工作台/config.json",
            "员工工作台/eda_runs.py",
            "员工工作台/core_secret.py",
            "部门协作/app.py",
            "员工工作台/core.sqlite3",
            "员工工作台/design.sqlite3",
            "员工工作台/design.sqlite3-wal",
            "员工工作台/core_review.sqlite3",
            "员工工作台/review-fixture.json",
            "员工工作台/design_private.py",
            "员工工作台/session.key",
            "日志.txt",
            "原始资料.pdf",
            "联调/生成试用包.py",
            "工作区.zip",
        ):
            p = self.src / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'raise RuntimeError("DO_NOT_COPY")\n')
        digest = self.build()
        os.utime(self.src / "launch.py", (1000000000, 1000000000))
        other = self.root / "other.zip"
        self.assertEqual(self.build(other), digest)
        self.assertEqual(self.out.read_bytes(), other.read_bytes())
        self.assertEqual(sha256(self.out.read_bytes()).hexdigest(), digest)
        self.assertEqual(PREFIX, "AW-Core-1.3-Preview/")
        expected = sorted([*FILES, "CORE_ONLY"])
        self.assertEqual(len(expected), 53)
        with ZipFile(self.out) as archive:
            self.assertEqual(len(archive.namelist()), 54)
            self.assertEqual(
                archive.namelist(),
                [PREFIX + n for n in sorted(expected + ["SHA256SUMS.txt"])],
            )
            self.assertIsNone(archive.testzip())
            checks = []
            for name in expected:
                payload = archive.read(PREFIX + name)
                original = b"aw.core.v1" if name == "CORE_ONLY" else fixture(name)
                if name.endswith(".cmd"):
                    original = original.replace(b"\n", b"\r\n")
                self.assertEqual(payload, original, name)
                self.assertNotIn(b"DO_NOT_COPY", payload)
                checks.append(sha256(payload).hexdigest() + "  " + name + "\n")
            self.assertEqual(
                archive.read(PREFIX + "SHA256SUMS.txt"), "".join(checks).encode()
            )

    def test_review_and_approval_included_once_without_full_workbench(self):
        self.build()
        with ZipFile(self.out) as archive:
            names = archive.namelist()
            for filename in (
                "design_gate.py",
                "design_view.js",
                "design_view.css",
                "core_review.py",
                "core_review.js",
                "core_review.css",
                "core_knowledge.js",
                "core_knowledge.css",
                "core_retention.py",
                "core_wave.py",
                "core_delta.py",
                "core_basis.py",
                "core_jobs.py",
                "model_router.py",
                "core_sysread.py",
                "core_agent.py", "core_peer.py", "core_collab.py", "core_collab.js", "core_demand.py",
            ):
                self.assertEqual(names.count(PREFIX + "员工工作台/" + filename), 1)
            for folder in ("部门协作/", "工程接口/", "联调/", "员工工作台/tests/"):
                self.assertFalse(
                    any(path.startswith(PREFIX + folder) for path in names)
                )
            self.assertFalse(
                any(name.endswith((".sqlite3", ".exe", ".log")) for name in names)
            )

    def test_each_missing_path_blocks_publication(self):
        for name in FILES:
            with self.subTest(name=name):
                target = self.src / name
                target.unlink()
                with self.assertRaises((ValueError, OSError)):
                    self.build()
                self.assertFalse(self.out.exists())
                target.write_bytes(fixture(name))

    def test_diagnose_covers_new_modules_without_network_or_starting_the_app(self):
        launch = runpy.run_path(str(HERE.parent / "launch.py"))
        expected = PACK["RUNTIME"]
        self.assertEqual(len(expected), 42)
        self.assertEqual(launch["CORE_ENTRIES"], expected)
        diagnosis = fixture("打开核心工作台.cmd").partition(b"\n:diagnose")[2]
        self.assertIn(b"files='" + " ".join(expected).encode("ascii") + b"'.split()", diagnosis)
        entry = launch["main"]
        with (patch.dict(entry.__globals__, OFFICE=self.src / "员工工作台"),
              patch.object(sys, "argv", ["launch.py", "core", "--diagnose"]),
              patch("urllib.request.build_opener", side_effect=AssertionError("no service access")),
              patch("subprocess.run", side_effect=AssertionError("no server launch")),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(entry(), 0)
            self.assertIn("AW Core ready · V1.3", output.getvalue())
            for name in expected:
                with self.subTest(name=name):
                    item = self.src / "员工工作台" / name
                    item.unlink()
                    offset = output.tell()
                    self.assertEqual(entry(), 2)
                    self.assertIn(name, output.getvalue()[offset:])
                    item.write_bytes(fixture("员工工作台/" + name))

    def test_review_and_knowledge_dependencies_must_be_linked_even_when_packaged(self):
        for name in (
            b"core_review.js", b"core_review.css", b"design_view.js", b"design_view.css",
            b"core_knowledge.js", b"core_knowledge.css",
        ):
            with self.subTest(name=name):
                page = MAIN.replace(name, b"core.js" if name.endswith(b".js") else b"core.css")
                (self.src / "员工工作台/core.html").write_bytes(page)
                with self.assertRaisesRegex(ValueError, "core.html"):
                    self.build()
                self.assertFalse(self.out.exists())

    def test_bad_entrypoint_or_missing_local_dependencies(self):
        for name, value in (
            ("launch.py", b'print("desk")'),
            ("打开核心工作台.cmd", b"@echo off\n"),
            ("打开核心工作台.cmd", fixture("打开核心工作台.cmd").replace(b"design_gate.py", b"")),
            ("打开核心工作台.cmd", fixture("打开核心工作台.cmd").replace(b"core_knowledge.js", b"")),
            ("打开核心工作台.cmd", fixture("打开核心工作台.cmd").replace(b"core_knowledge.css", b"")),
            ("打开核心工作台.cmd", fixture("打开核心工作台.cmd").replace(b" jobs.py ", b" ")),
            ("员工工作台/server.py", SERVER.replace(b"CORE_ONLY", b"full")),
            ("员工工作台/core.html", MAIN.replace(b"/access.js", b"/app.js")),
            ("员工工作台/core.html", MAIN + b'<script src="/core_review.css"></script>'),
            (
                "员工工作台/core.html",
                MAIN + b'<script src="https://example.invalid/core.js"></script>',
            ),
            ("员工工作台/core.html", MAIN + b'<script src="../other.js"></script>'),
            ("员工工作台/entry.html", ENTRY.replace(b"/teamdesk.css", b"/shared.css")),
            ("员工工作台/server.py", SERVER + b"import eda_bridge\n"),
            ("员工工作台/jobs.py", b"import core_jobs, not_in_archive\n"),
            ("员工工作台/core_review.py", b"import department_staff\n"),
            (
                "员工工作台/core_service.py",
                b"def read():\n    import unshipped_module\n",
            ),
            ("员工工作台/core_jobs.py", b"def broken("),
            ("中心设计/AI中心/组织.json", b"{}"),
        ):
            with self.subTest(name=name):
                (self.src / name).write_bytes(value)
                with self.assertRaises((ValueError, SyntaxError)):
                    self.build()
                self.assertFalse(self.out.exists())
                (self.src / name).write_bytes(fixture(name))

    def test_all_python_sources_must_compile_without_execution(self):
        entries = {name: fixture(name) for name in FILES}
        for name in FILES:
            if name.endswith(".py"):
                with self.subTest(name=name):
                    with self.assertRaises(SyntaxError) as failed:
                        PACK["audit"]({**entries, name: entries[name] + b"\nreturn 42\n"})
                    self.assertEqual(failed.exception.filename, name)

    def test_organization_requires_complete_departments_and_unique_workers(self):
        entries = {name: fixture(name) for name in FILES}
        name = "中心设计/AI中心/组织.json"
        for level, field, value in (
            ("center", "owners", []), ("center", "departments", [None]),
            ("department", "id", None), ("department", "name", " "),
            ("department", "owners", [""]), ("department", "workers", []),
            ("department", "workers", [{}]), ("department", "workers", "invalid"),
            ("worker", "id", []), ("worker", "id", "review"),
            ("worker", "id", "product_worker"),  # Another center.
            ("worker", "name", " "), ("worker", "role", 1),
            ("worker", "brief", None), ("worker", "instructions", ""),
        ):
            with self.subTest(level=level, field=field, value=value):
                doc = json.loads(entries[name])
                department = doc["departments"][0]
                item = {"center": doc, "department": department, "worker": department["workers"][0]}[level]
                item[field] = value
                with self.assertRaisesRegex(ValueError, "AI中心"):
                    PACK["audit"]({**entries, name: json.dumps(doc).encode()})

    def test_fresh_output_and_rollback(self):
        with self.assertRaises(ValueError):
            self.build(self.root / "wrong.txt")
        self.out.write_bytes(b"previous release")
        with self.assertRaises(FileExistsError):
            self.build()
        self.assertEqual(self.out.read_bytes(), b"previous release")
        pending = self.root / "pending.zip"
        scope = PACK["build"].__globals__

        def interrupted(*args):
            raise OSError("fixture extraction error")

        with patch.dict(scope, verify_extract=interrupted), self.assertRaises(OSError):
            self.build(pending)
        self.assertFalse(pending.exists())
        self.assertEqual(list(self.root.glob("aw-core-pack-*")), [])

    def test_hardlink_and_redirected_ancestor_refused(self):
        foreign = self.root / "other.py"
        os.link(self.src / "launch.py", foreign)
        with self.assertRaises(ValueError):
            self.build()
        foreign.unlink()
        redirect = self.root / "redirect"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(self.src), str(redirect))
        else:
            redirect.symlink_to(self.src, target_is_directory=True)
        with self.assertRaises(ValueError):
            PACK["build"](redirect, self.out)
        with self.assertRaises(ValueError):
            self.build(redirect / "other.zip")
        self.assertFalse(self.out.exists())

    def test_extracted_entry_is_independent_of_source_and_current_directory(self):
        self.build()
        target = self.root / "核心 轻量 ! 验收"
        with ZipFile(self.out) as archive:
            for name in [*FILES, "CORE_ONLY", "SHA256SUMS.txt"]:
                path = target / PREFIX / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(archive.read(PREFIX + name))
        (self.src / "launch.py").write_text(
            'raise RuntimeError("source fallback")', encoding="utf8"
        )
        installed = target / PREFIX
        options = dict(
            capture_output=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", installed / "launch.py", "core"],
            cwd=self.root,
            **options,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"synthetic core entry", result.stdout)
        if os.name != "nt":
            return
        cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
        env = os.environ.copy()
        for k in ("HOME", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "TEMP", "TMP"):
            env[k] = str(self.root)
        env["PATH"] = os.pathsep.join(
            (str(Path(sys.executable).parent), str(cmd.parent))
        )
        for action in ("--diagnose", "--no-pause"):
            outcome = subprocess.run(
                [cmd, "/d", "/c", "打开核心工作台.cmd", action],
                cwd=installed,
                env=env,
                **options,
            )
            self.assertEqual(
                outcome.returncode, 0, (action, outcome.stdout, outcome.stderr)
            )
            if action == "--diagnose":
                self.assertIn(b"AW Core ready V1.3", outcome.stdout)
                self.assertNotIn(b"synthetic core entry", outcome.stdout)
            else:
                self.assertIn(b"synthetic core entry", outcome.stdout)
        for name in ("design_gate.py", "design_view.js", "core_knowledge.js", "core_knowledge.css"):
            with self.subTest(missing=name):
                target = installed / "员工工作台" / name
                target.unlink()
                outcome = subprocess.run(
                    [cmd, "/d", "/c", "打开核心工作台.cmd", "--diagnose"],
                    cwd=installed, env=env, **options,
                )
                self.assertEqual(outcome.returncode, 2, (outcome.stdout, outcome.stderr))
                self.assertIn(name.encode("ascii"), outcome.stdout)
                self.assertNotIn(b"synthetic core entry", outcome.stdout)
                target.write_bytes(fixture("员工工作台/" + name))


if __name__ == "__main__":
    unittest.main()
