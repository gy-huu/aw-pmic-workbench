"""Offline Windows integration tests. No HTTP, live tray, browser or shell registration."""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile
import zlib


ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "桌面启动器" / "build_icon.py"
BUILDER = ROOT / "联调" / "生成PMIC桌面软件.py"
PRODUCT = "AW-PMIC-Workbench-1.0"
LAUNCHER = "PMIC辅助工作台.exe"
SKILLS = "安装AI技能.exe"
UNINSTALLER = "卸载PMIC辅助工作台.exe"
GUI = (LAUNCHER, SKILLS, UNINSTALLER, "runtime/pythonw.exe")
PYTHON_FLAGS = ("-I", "-B", "-X", "utf8")
INSTALL = ("--silent-install", "--no-shortcuts", "--no-registry", "--no-autostart", "--no-launch")
UNINSTALL = ("--silent-uninstall", "--no-shortcuts", "--no-registry")
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
POWERSHELL = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"


# Compile the production installer with a process-local Registry type. Redirecting
# LOCALAPPDATA alone does not isolate HKCU, and these tests must never register
# a real login command. The fixture also provides a deterministic late failure.
REGISTRY_FIXTURE = r"""
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using Microsoft.Win32;

internal sealed class Registry : IDisposable
{
    public static readonly Registry CurrentUser = new Registry();
    readonly Dictionary<string, Registry> children = new Dictionary<string, Registry>();
    readonly Dictionary<string, Tuple<object, RegistryValueKind>> values =
        new Dictionary<string, Tuple<object, RegistryValueKind>>();
    static bool failWrite;
    public void Dispose() {}
    public Registry OpenSubKey(string path, bool writable = false)
    {
        return children.ContainsKey(path) ? children[path] : null;
    }
    public Registry CreateSubKey(string path)
    {
        return children[path] = OpenSubKey(path) ?? new Registry();
    }
    public void DeleteSubKey(string path, bool strict) { children.Remove(path); }
    public string[] GetValueNames() { return values.Keys.ToArray(); }
    public RegistryValueKind GetValueKind(string name) { return values[name].Item2; }
    public object GetValue(string name, object fallback = null, RegistryValueOptions options = RegistryValueOptions.None)
    {
        return values.ContainsKey(name) ? values[name].Item1 : fallback;
    }
    public void DeleteValue(string name, bool strict) { values.Remove(name); }
    public void SetValue(string name, object value, RegistryValueKind kind = RegistryValueKind.String)
    {
        if (failWrite && name == "EstimatedSize")
        {
            failWrite = false;
            throw new IOException("injected registration failure");
        }
        values[name] = Tuple.Create(value, kind);
    }

    static int Install(params string[] extra)
    {
        var args = new[] { "--silent-install", "--no-shortcuts", "--no-launch" }.Concat(extra).ToArray();
        return (int)typeof(PmicSetup).GetMethod("Main", BindingFlags.Static | BindingFlags.NonPublic)
            .Invoke(null, new object[] { args });
    }

    static int Main(string[] args)
    {
        string target = args[0];
        // Even a regression in the default directory must stay inside the sandbox.
        typeof(PmicPackage).GetField("Local").SetValue(null, Path.GetDirectoryName(target));
        if (args.Length == 3 && args[1] == "pending")
        {
            string file = Path.Combine(target, args[2]);
            Directory.CreateDirectory(target);
            File.WriteAllText(file, "old uninstaller");
            var cleanup = new System.Threading.Thread(() => {
                System.Threading.Thread.Sleep(400);
                File.Delete(file);
            });
            cleanup.Start();
            int result = Install("--dir", target);
            cleanup.Join();
            return result;
        }
        if (Install("--dir", target) != 0) return 10;
        var run = CurrentUser.OpenSubKey(PmicPackage.RunKey);
        var info = CurrentUser.OpenSubKey(PmicPackage.UninstallKey);
        if (run.GetValue(PmicPackage.Id) == null) return 11; // fresh install default
        run.DeleteValue(PmicPackage.Id, false); // engineer disabled startup in the tray
        if (args.Length == 2 && args[1] == "repair")
        {
            string launcher = Path.Combine(target, PmicPackage.Launcher);
            File.Delete(launcher);
            var autoStart = typeof(PmicSetup).GetMethod("AutoStart", BindingFlags.Static | BindingFlags.NonPublic);
            if ((bool)autoStart.Invoke(null, new object[] { new[] { "--no-registry" }, target, false })) return 20;
            if (Install() != 0 || !File.Exists(launcher) || run.GetValue(PmicPackage.Id) != null) return 18;
            // The marker and manifest must suffice even without uninstall registration.
            CurrentUser.DeleteSubKey(PmicPackage.UninstallKey, false);
            File.Delete(launcher);
            if (Install("--dir", target) != 0 || !File.Exists(launcher) || run.GetValue(PmicPackage.Id) != null) return 19;
            Console.WriteLine("repair OK");
            return 0;
        }
        if (Install() != 0 || run.GetValue(PmicPackage.Id) != null) return 12;
        if (!target.Equals(info.GetValue("InstallLocation"))) return 13;

        string server = Path.Combine(target, "员工工作台", "server.py");
        string manifest = Path.Combine(target, PmicPackage.Manifest);
        string oldHash = PmicPackage.Hash(server);
        File.WriteAllText(server, "previous version");
        File.WriteAllText(manifest, File.ReadAllText(manifest).Replace(oldHash, PmicPackage.Hash(server)));
        info.SetValue("DisplayVersion", "previous");
        info.DeleteValue("Publisher", false);
        failWrite = true;
        if (Install("--autostart") == 0 || failWrite) return 14;
        if (run.GetValue(PmicPackage.Id) != null || !Equals(info.GetValue("DisplayVersion"), "previous")
            || info.GetValue("Publisher") != null || File.ReadAllText(server) != "previous version") return 15;
        if (Install("--autostart") != 0 || run.GetValue(PmicPackage.Id) == null) return 16;
        if (Install("--no-autostart") != 0 || run.GetValue(PmicPackage.Id) != null) return 17;
        Console.WriteLine("upgrade OK");
        return 0;
    }
}
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def synthetic_pdf():
    """A one-page PDF with an independent xref and a known line of text."""
    content = b"BT /F1 12 Tf 32 100 Td (AW PMIC 1.0) Tj ET\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    table = bytearray(b"xref\n0 6\n0000000000 65535 f \n")
    for i, body in enumerate(objects, 1):
        table.extend(b"%010d 00000 n \n" % len(data))
        data.extend(b"%d 0 obj\n" % i + body + b"\nendobj\n")
    return bytes(data + table + b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n%d\n%%%%EOF\n" % len(data))


class IconTest(unittest.TestCase):
    def test_png_frames(self):
        make = runpy.run_path(str(ICON))["build_ico_bytes"]
        ico = make()
        self.assertEqual(ico, make())
        self.assertEqual(struct.unpack_from("<HHH", ico), (0, 1, 4))
        offset = 6 + 16 * 4
        for i, size in enumerate((16, 32, 48, 256)):
            entry = struct.unpack_from("<BBBBHHII", ico, 6 + 16 * i)
            self.assertEqual(entry[:6], (size % 256, size % 256, 0, 0, 1, 32))
            self.assertEqual(entry[-1], offset)
            frame = ico[offset:offset + entry[-2]]
            offset += entry[-2]
            self.assertEqual(frame[:8], b"\x89PNG\r\n\x1a\n")
            cursor = 8
            chunks = {}
            while cursor < len(frame):
                length, kind = struct.unpack_from(">I4s", frame, cursor)
                body = frame[cursor + 8:cursor + 8 + length]
                cursor += 12 + length
                self.assertEqual(struct.unpack_from(">I", frame, cursor - 4)[0], zlib.crc32(kind + body))
                chunks[kind] = body
            self.assertEqual(struct.unpack(">IIBBBBB", chunks[b"IHDR"]), (size, size, 8, 6, 0, 0, 0))
            self.assertEqual(chunks[b"IEND"], b"")
            pixels = zlib.decompress(chunks[b"IDAT"])
            self.assertEqual(len(pixels), size * (1 + size * 4))
            self.assertEqual(pixels[4], 0)
            self.assertIn(bytes.fromhex("CAFFEDFF"), pixels)
        self.assertEqual(offset, len(ico))


class SkillMetadataTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows directory locks")
    def test_skill_retry_and_failed_publish_leave_no_staging(self):
        api = runpy.run_path(str(ROOT / "安装AI技能.py"))
        payload = {name: path.read_bytes() for name, path in api["FILES"].items()}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / api["NAME"]
            rename, rmdir = Path.rename, Path.rmdir
            attempts = []

            def transient(path, destination):
                if path.name == "new":
                    attempts.append(path)
                    if len(attempts) <= 4:
                        raise PermissionError("temporary lock")
                return rename(path, destination)

            with patch.object(Path, "rename", transient), patch("time.sleep") as sleep:
                api["apply"](target, "install", payload)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.05, 0.1, 0.2, 0.4])
            self.assertEqual(api["inspect"](target), "installed")
            (target / "SKILL.md").write_bytes(b"old")

            def deny_publish(path, destination):
                if path.name == "new":
                    raise PermissionError("persistent lock")
                return rename(path, destination)

            blocked = []

            def cleanup(path):
                if path.name.startswith(".aw-skill-") and not blocked:
                    blocked.append(path)
                    raise PermissionError("cleanup lock")
                return rmdir(path)

            with patch.object(Path, "rename", deny_publish), patch.object(Path, "rmdir", cleanup), \
                    patch("time.sleep"), self.assertRaisesRegex(PermissionError, "persistent lock"):
                api["apply"](target, "install", payload)
            self.assertTrue(blocked)
            self.assertEqual((target / "SKILL.md").read_bytes(), b"old")
            self.assertEqual(list(root.iterdir()), [target])

    def test_cloud_tags_only_and_no_links(self):
        metadata = runpy.run_path(str(ROOT / "安装AI技能.py"))["metadata"]
        path = Mock()
        path.is_symlink.return_value = path.is_junction.return_value = False
        info = path.lstat.return_value
        info.st_mode = stat.S_IFDIR
        info.st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
        for variant in range(16):
            info.st_reparse_tag = 0x9000001A | (variant << 12)
            self.assertIs(metadata(path), info)
        for tag in (0, 0xA000000C, 0xA0000003, 0x8000001B, 0x80000018, 0x80000013, 0x9001001A):
            info.st_reparse_tag = tag
            with self.subTest(tag=hex(tag)), self.assertRaises(ValueError):
                metadata(path)
        info.st_reparse_tag = 0x9000001A
        for predicate in (path.is_symlink, path.is_junction):
            predicate.return_value = True
            with self.assertRaises(ValueError):
                metadata(path)
            predicate.return_value = False
        info.st_mode = stat.S_IFLNK
        with self.assertRaises(ValueError):
            metadata(path)


@unittest.skipUnless(sys.platform == "win32", "requires Windows x64 and .NET Framework")
class DesktopTest(unittest.TestCase):
    @classmethod
    def invoke(cls, *args, data=b"", failure=False, environment=None, cwd=None):
        process = subprocess.run(args, cwd=cwd or cls.temp, env=environment or cls.environment, input=data,
                                 capture_output=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
        stdout = process.stdout.decode("utf-8", "replace")
        stderr = process.stderr.decode("utf-8", "replace")
        if (process.returncode != 0) != failure:
            raise AssertionError(f"{args[0]} returned {process.returncode}\n{stdout}\n{stderr}")
        return stderr.strip() if failure else stdout.strip()

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="aw-pmic-ci-")
        cls.addClassCleanup(tmp.cleanup)
        cls.temp = Path(tmp.name)
        cls.environment = os.environ.copy()
        cls.environment.pop("AW_PMIC_SKILL_DIAGNOSE", None)
        for var in ("USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
            folder = cls.temp / var
            folder.mkdir()
            cls.environment[var] = str(folder)
        cls.out = cls.temp / "发行 件"
        cls.app = cls.temp / "测试 安装"
        cls.portable = cls.out / f"{PRODUCT}-Portable-ci.zip"
        cls.setup = cls.out / f"{PRODUCT}-Setup-ci.exe"
        cls.invoke(sys.executable, *PYTHON_FLAGS, BUILDER, "--source", ROOT,
                   "--out-dir", cls.out, "--tag", "ci")
        cls.invoke(cls.setup, *INSTALL, "--dir", cls.app)

    def test_release_and_gui_subsystems(self):
        expected = set()
        for output in (self.portable, self.setup):
            checksum = self.out / f"SHA256-{output.stem}.txt"
            expected.update([output, checksum])
            self.assertEqual(checksum.read_bytes(), f"{digest(output.read_bytes())}  {output.name}\n".encode())
        self.assertEqual(expected, set(self.out.iterdir()))
        for file in (self.setup, *(self.app / name for name in GUI)):
            with self.subTest(file=file.name):
                data = file.read_bytes()
                self.assertEqual(data[:2], b"MZ")
                pe = struct.unpack_from("<I", data, 60)[0]
                self.assertEqual(data[pe:pe + 4], b"PE\0\0")
                self.assertEqual(struct.unpack_from("<H", data, pe + 4)[0], 0x8664)
                self.assertEqual(struct.unpack_from("<H", data, pe + 24 + 68)[0], 2)
        self.assertEqual((self.app / "pmic_app.ico").read_bytes(), runpy.run_path(str(ICON))["build_ico_bytes"]())

    def test_gui_dialogs_high_dpi_bounds_do_not_overlap_or_clip(self):
        script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$setup = [Reflection.Assembly]::LoadFrom($env:PMIC_TEST_SETUP)
$package = $setup.GetType('PmicPackage', $true)
[void]$package::SetProcessDPIAware()
Add-Type -AssemblyName System.Windows.Forms
[Windows.Forms.Application]::EnableVisualStyles()

function Test-DialogBounds($assembly, $name, [object[]]$arguments) {
    $form = [Activator]::CreateInstance($assembly.GetType($name, $true),
        [Reflection.BindingFlags]'Instance, NonPublic', $null, $arguments, $null)
    try {
        $null = $form.Handle
        if ($form.AutoScaleMode -ne 'Dpi') { throw "$name must use DPI scaling" }
        $dpi = $form.CurrentAutoScaleDimensions.Width
        if ($dpi -eq 96) {
            $form.Scale([Drawing.SizeF]::new(1.5, 1.5))
            $dpi = 144
        }
        $form.PerformLayout()
        # Keep Shown from starting skill detection. All top-level children are intended
        # to be visible, but their Visible property is false while the form is hidden.
        for ($i = 0; $i -lt $form.Controls.Count; $i++) {
            $a = $form.Controls[$i]
            if (!$form.ClientRectangle.Contains($a.Bounds)) {
                throw "$name at $dpi DPI clips $a $($a.Bounds) in $($form.ClientRectangle)"
            }
            for ($j = 0; $j -lt $i; $j++) {
                $b = $form.Controls[$j]
                if ($a.Bounds.IntersectsWith($b.Bounds)) {
                    throw "$name at $dpi DPI overlaps $a $($a.Bounds) and $b $($b.Bounds)"
                }
            }
        }
        if ($name -ne 'AiSkillInstallerGui') {
            $banner = $form.Controls | Where-Object { $_ -is [Windows.Forms.Panel] }
            $logo = $banner.Controls | Where-Object { $_ -is [Windows.Forms.PictureBox] }
            if ($logo.Image.Width -ne 256 -or $logo.Image.Height -ne 256) {
                throw "$name expected a 256px banner bitmap, got $($logo.Image.Size)"
            }
        }
        if ($name -eq 'PmicSetup') {
            $install = $form.AcceptButton
            if ($install -isnot [Windows.Forms.Button] -or $install.Text -ne '立即安装' -or
                $install.Width -lt 146 -or $install.Height -lt 36 -or
                ($dpi -eq 144 -and ($install.Width -ne 219 -or $install.Height -ne 54))) {
                throw "Unexpected install button at $dpi DPI: $install $($install.Bounds)"
            }
        }
        # Exercise OnLoad without showing a window or triggering Shown's client detection.
        $area = [Windows.Forms.Screen]::FromControl($form).WorkingArea
        $load = $form.GetType().GetMethod('OnLoad', [Reflection.BindingFlags]'Instance, NonPublic')
        $form.Height = [Math]::Min($area.Height, $form.Height)
        $form.Width = [Math]::Min($area.Width, $form.Width)
        $form.Left = $area.Left - 20
        $form.Top = $area.Top - 20
        $normal = $form.ClientSize
        $load.Invoke($form, @([EventArgs]::Empty))
        if ($form.AutoScroll -or $form.ClientSize -ne $normal) { throw "$name resized a fitting dialog" }
        if (!$area.Contains($form.Bounds)) { throw "$name left controls outside the working area" }
        $expected = [Math]::Min($area.Width, $form.Width + [Windows.Forms.SystemInformation]::VerticalScrollBarWidth)
        $form.Height = $area.Height + 50
        $load.Invoke($form, @([EventArgs]::Empty))
        if (!$form.AutoScroll -or $form.Height -ne $area.Height -or $form.Top -ne $area.Top -or
            $form.Width -ne $expected -or !$area.Contains($form.Bounds)) {
            throw "$name did not clamp an oversized dialog to the working area"
        }
        $form.AutoScroll = $false
        $form.Height = $area.Height - 50
        $form.Width = $area.Width + 50
        $load.Invoke($form, @([EventArgs]::Empty))
        if (!$form.AutoScroll -or $form.Width -ne $area.Width -or !$area.Contains($form.Bounds)) {
            throw "$name did not clamp a wide dialog to the working area"
        }
    } finally {
        $form.Dispose()
    }
}

$uninstaller = [Reflection.Assembly]::LoadFrom($env:PMIC_TEST_UNINSTALLER)
$skills = [Reflection.Assembly]::LoadFrom($env:PMIC_TEST_SKILLS)
Test-DialogBounds $setup 'PmicSetup' @($env:PMIC_TEST_PATH, $true, $true, $true, $true)
Test-DialogBounds $uninstaller 'PmicUninstaller' @($env:PMIC_TEST_PATH, $true, $true)
Test-DialogBounds $skills 'AiSkillInstallerGui' @()
'bounds OK'
"""
        env = dict(self.environment, PMIC_TEST_SETUP=str(self.setup), PMIC_TEST_PATH=str(self.app),
                   PMIC_TEST_UNINSTALLER=str(self.app / UNINSTALLER), PMIC_TEST_SKILLS=str(self.app / SKILLS))
        self.assertEqual(self.invoke(POWERSHELL, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                                     "-Command", script, environment=env), "bounds OK")

    def test_gui_install_uninstall_flags_reach_click_handlers(self):
        # Exercise both Main methods and real click handlers without a message loop.
        # Replace the worker and write boundaries only in these temporary copies.
        folder = self.temp / "dialog flags"
        folder.mkdir()
        setup, uninstall = folder / "PmicSetup.cs", folder / "PmicUninstaller.cs"
        for path, stubs in (
            (setup, {"Install": 'Console.WriteLine("install {0} {1} {2} {3} {4}", '
                                'registry, desktop, menu, autostart, launch);'}),
            (uninstall, {"RunAction": "action();",
                         "Remove": 'Console.WriteLine("remove {0} {1} {2}", registry, shortcuts, removeData);'}),
        ):
            source = (ROOT / "桌面启动器" / path.name).read_text(encoding="utf-8")
            for method, body in stubs.items():
                pattern = r"(?ms)(^    (?:static|protected) void " + method + r"\([^)]+\)\s*\{).*?^    \}"
                source, count = re.subn(pattern, r"\1 " + body + " }", source)
                self.assertEqual(count, 1, method)
            path.write_text(source, encoding="utf-8")
        fixture = folder / "GuiFixture.cs"
        fixture.write_text(REGISTRY_FIXTURE + r"""
static class Application
{
    public static void EnableVisualStyles() { }
    public static void Run(System.Windows.Forms.Form form)
    {
        using (form)
        {
            var controls = form.Controls.Cast<System.Windows.Forms.Control>();
            if (form is PmicSetup)
            {
                var startup = controls.OfType<System.Windows.Forms.CheckBox>().Single(c => c.Text.Contains("Windows"));
                Console.WriteLine("startup enabled " + startup.Enabled);
            }
            var button = controls.Single(c => c.Text == "立即安装" || c.Text == "确认卸载");
            button.GetType().GetMethod("OnClick", BindingFlags.Instance | BindingFlags.NonPublic)
                  .Invoke(button, new object[] { EventArgs.Empty });
        }
    }
}
static class MessageBox
{
    public static System.Windows.Forms.DialogResult Show(params object[] args)
    {
        throw new Exception(String.Join(" ", args));
    }
}
""", encoding="utf-8")
        for main in ("PmicSetup", "PmicUninstaller"):
            runner = folder / (main + ".exe")
            self.invoke(CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", "/utf8output",
                        f"/main:{main}", f"/out:{runner}", "/r:System.IO.Compression.dll",
                        "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", setup, uninstall, fixture)
            for registry, shortcuts, launch in ((False, False, False), (True, False, True),
                                                (False, True, True), (True, True, False)):
                with self.subTest(main=main, registry=registry, shortcuts=shortcuts, launch=launch):
                    args = ["--dir", folder / "target"]
                    if not registry:
                        args.append("--no-registry")
                    if not shortcuts:
                        args.append("--no-shortcuts")
                    if main == "PmicSetup":
                        if not launch:
                            args.append("--no-launch")
                        expected = [f"startup enabled {registry}",
                                    f"install {registry} {shortcuts} {shortcuts} {registry} {launch}"]
                    else:
                        expected = [f"remove {registry} {shortcuts} False"]
                    self.assertEqual(self.invoke(runner, *args).splitlines(), expected)

    def test_manifest_and_installed_files(self):
        prefix = PRODUCT + "/"
        with ZipFile(self.portable) as package:
            names = package.namelist()
            self.assertTrue(all(name.startswith(prefix) for name in names))
            self.assertEqual(len(names), len({n.casefold() for n in names}))
            files = [n[len(prefix):] for n in names]
            self.assertEqual(sorted(files), files)
            self.assertEqual(set(files), {f.relative_to(self.app).as_posix()
                                          for f in self.app.rglob("*") if f.is_file()})
            pmic = runpy.run_path(str(ROOT / "联调" / "生成PMIC包.py"))
            wanted = set(pmic["FILES"]) - {"打开PMIC辅助工作台.cmd", "安装AI技能.cmd"}
            self.assertEqual(set(f for f in files if not f.startswith("runtime/")),
                             wanted | set(GUI[:3]) | {"PMIC_ONLY", "pmic_app.ico", "SHA256SUMS.txt"})
            self.assertEqual(package.read(prefix + "PMIC_ONLY"), b"aw.pmic.v1")
            manifest = []
            for name in files:
                data = package.read(prefix + name)
                self.assertEqual(data, (self.app / name).read_bytes(), name)
                if name != "SHA256SUMS.txt":
                    manifest.append(f"{digest(data)}  {name}\n")
            self.assertEqual("".join(manifest).encode(), (self.app / "SHA256SUMS.txt").read_bytes())
            with ZipFile(io.BytesIO(package.read(prefix + "runtime/python312.zip"))) as lib:
                self.assertIsNone(lib.testzip())
                files += lib.namelist()
            excluded = (".cmd", ".bat", ".pyc", "_test.pyd", ".pdb", ".cat")
            self.assertFalse([n for n in files if n.lower().endswith(excluded)])

    def test_diagnose_offline(self):
        self.assertEqual(self.invoke(self.app / LAUNCHER, "--diagnose"), "AW PMIC Desktop ready V1.0")
        self.assertIn("ready", self.invoke(self.app / SKILLS, "--diagnose"))
        diagnostic = self.invoke(self.app / "runtime/pythonw.exe", *PYTHON_FLAGS,
                                 self.app / "launch.py", "pmic", "--diagnose")
        self.assertIn("AW PMIC ready", diagnostic)

    def test_skill_diagnose_verifies_manifest_before_starting_python(self):
        target = self.temp / "skill integrity"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        gui = target / SKILLS
        for name in ("PMIC_ONLY", "安装AI技能.py", "ai-skills/pmic-workbench/SKILL.md",
                     "ai-skills/pmic-workbench/references/data_contracts.md", "EDA导出工具/virtuoso_export.il",
                     "EDA导出工具/模板/仿真波形标准模板.csv", "runtime/pythonw.exe", "runtime/python312._pth"):
            with self.subTest(name=name):
                path = target / name
                original = path.read_bytes()
                try:
                    path.write_bytes(original + b"\n# modified")
                    error = self.invoke(gui, "--diagnose", failure=True)
                    self.assertIn("修复安装", error)
                    self.assertIn(name, error)
                finally:
                    path.write_bytes(original)

        for name in ("SHA256SUMS.txt", "PMIC_ONLY", "runtime/pythonw.exe"):
            with self.subTest(missing=name):
                path = target / name
                parked = path.rename(path.with_suffix(".missing"))
                try:
                    self.assertIn("修复安装", self.invoke(gui, "--diagnose", failure=True))
                finally:
                    parked.rename(path)

        manifest = target / "SHA256SUMS.txt"
        original = manifest.read_bytes()
        marker = target / "PMIC_ONLY"
        valid = marker.read_bytes()
        try:
            marker.write_bytes(valid + b"\n")
            manifest.write_bytes(original.replace(digest(valid).encode(), digest(marker.read_bytes()).encode()))
            self.assertIn("PMIC_ONLY", self.invoke(gui, "--diagnose", failure=True))
        finally:
            marker.write_bytes(valid)
            manifest.write_bytes(original)
        for name in ("安装AI技能.py", "ai-skills/pmic-workbench/SKILL.md", "EDA导出工具/virtuoso_to_aw.py",
                     "runtime/pythonw.exe"):
            with self.subTest(omitted=name):
                row = next(line for line in original.splitlines(keepends=True) if line[66:].strip() == name.encode())
                manifest.write_bytes(original.replace(row, b""))
                self.assertIn(name, self.invoke(gui, "--diagnose", failure=True))
        for extra in (b"bad line\n", b"0" * 64 + b"  ../other\n", b"0" * 64 + b"  pmic_only\n"):
            with self.subTest(extra=extra):
                manifest.write_bytes(original + extra)
                self.assertIn("修复安装", self.invoke(gui, "--diagnose", failure=True))
        manifest.write_bytes(original)
        self.assertIn("ready", self.invoke(gui, "--diagnose"))

    def test_skill_source_checkout_uses_isolated_fallback_python(self):
        # Redirect the Windows known folder into this fixture. No machine Python
        # installation or user client directories are touched by the GUI.
        source = self.temp / "skill source"
        source.mkdir()
        fixture = source / "KnownFolder.cs"
        fixture.write_text(r"""
static class Environment
{
    public enum SpecialFolder { LocalApplicationData }
    public static string GetFolderPath(SpecialFolder folder) { return System.AppDomain.CurrentDomain.BaseDirectory; }
    public static string SystemDirectory = System.Environment.SystemDirectory;
    public static string NewLine = System.Environment.NewLine;
}
""", encoding="utf-8")
        gui = source / SKILLS
        self.invoke(CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", "/utf8output",
                    f"/out:{gui}", "/r:System.Web.Extensions.dll", "/r:System.Windows.Forms.dll",
                    "/r:System.Drawing.dll", ROOT / "桌面启动器/AiSkillInstallerGui.cs", fixture)
        shutil.copytree(self.app / "runtime", source / "Programs/Python/Python312")
        (source / "安装AI技能.py").write_text("""
import json, sys
assert sys.orig_argv[1:5] == ["-I", "-B", "-X", "utf8"]
assert sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.utf8_mode
assert sys.argv[1:] == ["--detect", "--json"]
print(json.dumps({"ok": True, "targets": [{}] * 4}))
""", encoding="utf-8")
        self.assertIn("ready", self.invoke(gui, "--diagnose"))
        (source / "SHA256SUMS.txt").write_bytes(b"")
        self.assertIn("PMIC_ONLY", self.invoke(gui, "--diagnose", failure=True))

    def test_diagnose_rejects_incomplete_bundled_runtime(self):
        target = self.temp / "broken runtime"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        runtime = target / "runtime/pythonw.exe"
        runtime.unlink()
        for content in (None, b"not an executable", (target / LAUNCHER).read_bytes()):
            if content is not None:
                runtime.write_bytes(content)
            message = self.invoke(target / LAUNCHER, "--diagnose", failure=True)
            self.assertIn("runtime\\pythonw.exe", message)
            self.assertIn("修复", message)

    def test_diagnose_requires_manifest_and_matching_runtime(self):
        target = self.temp / "runtime integrity"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        for name in ("SHA256SUMS.txt", "runtime/python312.dll", "runtime/python312._pth", "runtime/python312.zip",
                     "runtime/python.exe", "runtime/DLLs/_sqlite3.pyd"):
            with self.subTest(member=name):
                path = target / name
                original = path.read_bytes()
                if name == "SHA256SUMS.txt":
                    path.unlink()
                else:
                    path.write_bytes(original + b"modified")
                try:
                    self.assertIn("修复", self.invoke(target / LAUNCHER, "--diagnose", failure=True))
                finally:
                    path.write_bytes(original)
        self.assertIn("ready", self.invoke(target / LAUNCHER, "--diagnose"))

    def test_diagnose_checks_every_staff_asset_and_sqlite(self):
        target = self.temp / "complete inventory"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        entries = runpy.run_path(str(target / "launch.py"))["CORE_ENTRIES"]
        self.assertEqual(len(set(entries)), 42)
        for path in [*(target / "员工工作台" / name for name in entries), target / "runtime/DLLs/_sqlite3.pyd"]:
            with self.subTest(name=path.name):
                removed = path.rename(path.with_suffix(".missing"))
                try:
                    message = self.invoke(target / LAUNCHER, "--diagnose", failure=True)
                    self.assertIn(path.name, message)
                finally:
                    removed.rename(path)
        self.assertIn("ready", self.invoke(target / LAUNCHER, "--diagnose"))
        manifest = target / "SHA256SUMS.txt"
        manifest.write_bytes(manifest.read_bytes().replace(b"runtime/DLLs/_sqlite3.pyd", b"runtime/_sqlite3.pyd"))
        sqlite = target / "runtime/_sqlite3.pyd"
        self.assertIn(sqlite.name, self.invoke(target / LAUNCHER, "--diagnose", failure=True))
        (target / "runtime/DLLs/_sqlite3.pyd").rename(sqlite)
        self.assertIn("ready", self.invoke(target / LAUNCHER, "--diagnose"))

    def test_skill_install_from_app_targets_only_user_clients(self):
        home = self.temp / "empty profile"
        home.mkdir()
        env = dict(self.environment, USERPROFILE=str(home), HOME=str(home))
        command = (self.app / "runtime/python.exe", *PYTHON_FLAGS, self.app / "安装AI技能.py")
        receipt = json.loads(self.invoke(*command, "--install", "--json", cwd=self.app, environment=env))
        self.assertTrue(receipt["ok"])
        self.assertEqual([(t["tool"], t["status"]) for t in receipt["targets"]], [("Codex", "installed")])
        self.assertTrue((home / ".codex/skills/pmic-workbench/SKILL.md").is_file())
        self.assertFalse((self.app / ".agents").exists())
        detected = json.loads(self.invoke(*command, "--detect", "--json", cwd=self.app, environment=env))
        self.assertEqual([t["tool"] for t in detected["targets"]], ["Codex", "Claude", "Gemini"])
        for action in ("--install", "--uninstall"):
            message = self.invoke(*command, action, "--workspace", self.app, cwd=self.app,
                                  environment=env, failure=True)
            self.assertIn("重叠", message)
        self.assertFalse((self.app / ".agents").exists())

    def test_skill_gui_refreshes_after_failed_install_and_changes_scope(self):
        home = self.temp / "client conflicts"
        project = self.temp / "project conflict"
        for directory in (project / ".agents", home / ".claude"):
            target = directory / "skills/pmic-workbench"
            target.mkdir(parents=True)
            (target / "keep.txt").write_text("foreign", encoding="utf-8")
        (home / ".codex").mkdir()
        # Invoke the real GUI + bundled Python against isolated directories, replacing
        # only the modal prompt so neither command requires a visible window.
        fixture = self.temp / "ConflictFixture.cs"
        fixture.write_text(r"""
using System;
using System.Linq;
using System.Reflection;
using System.Windows.Forms;
static class MessageBox
{
    static int warnings;
    public static DialogResult Show(params object[] args) { warnings++; return DialogResult.No; }
    [STAThread]
    static int Main(string[] args)
    {
        var type = typeof(AiSkillInstallerGui);
        type.GetField("Root", BindingFlags.Static | BindingFlags.NonPublic).SetValue(null, args[0]);
        const BindingFlags flags = BindingFlags.Instance | BindingFlags.NonPublic;
        using (var form = (Form)Activator.CreateInstance(type, true))
        {
            var handle = form.Handle;
            var table = form.Controls.OfType<ListView>().Single();
            foreach (string project in new[] { args[1], null })
            {
                type.GetMethod("RefreshStatus", flags).Invoke(form, new object[] { "--install", project });
                var deadline = DateTime.UtcNow.AddSeconds(20);
                while ((bool)type.GetField("busy", flags).GetValue(form))
                {
                    if (DateTime.UtcNow > deadline) return 1;
                    Application.DoEvents();
                    System.Threading.Thread.Sleep(10);
                }
                if (!Equals(project, type.GetField("workspace", flags).GetValue(form))) return 2;
                if (table.Items.Count != (project == null ? 3 : 1)) return 3;
                var conflict = table.Items[project == null ? 1 : 0];
                if (!conflict.SubItems[1].Text.Contains("存在冲突") || !conflict.ToolTipText.Contains("keep.txt"))
                    return 4;
            }
        }
        return warnings == 2 ? 0 : 5;
    }
}
""", encoding="utf-8")
        runner = self.temp / "ConflictFixture.exe"
        self.invoke(CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", "/utf8output",
                    "/main:MessageBox", f"/out:{runner}", "/r:System.Web.Extensions.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    ROOT / "桌面启动器/AiSkillInstallerGui.cs", fixture)
        self.invoke(runner, self.app, project, environment=dict(self.environment, USERPROFILE=str(home), HOME=str(home)))
        self.assertFalse((home / ".codex/skills").exists())

    def test_runtime_and_pdf(self):
        code = """
import io, sys, sqlite3, ssl, ctypes, zlib, lzma, xml.etree.ElementTree, tomllib, urllib.request, http.server
from pathlib import Path
import pypdf, server
root = Path(sys.executable).resolve().parent
assert sys.flags.isolated and Path(sys.prefix) == root
assert Path(pypdf.__file__).resolve().is_relative_to(root / 'Lib/site-packages/pypdf')
assert Path(server.__file__).resolve() == root.parent / '员工工作台/server.py' and server.PMIC_ONLY
doc = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()), strict=True)
assert len(doc.pages) == 1
print(doc.pages[0].extract_text())
"""
        self.assertEqual(self.invoke(self.app / "runtime/pythonw.exe", *PYTHON_FLAGS, "-c", code,
                                     data=synthetic_pdf()), "AW PMIC 1.0")

    def test_launcher_matches_server_hash_through_junction_and_short_path(self):
        import _winapi
        import ctypes

        # Invoke the two shipped implementations through each alias. Importing the
        # module reads the package marker and does not start the server.
        script = r"""
$ErrorActionPreference = 'Stop'
$launcher = [Reflection.Assembly]::LoadFrom($env:PMIC_TEST_EXE).GetType('PmicLauncher', $true)
$hash = $launcher.GetMethod('ComputeAppHash', [Reflection.BindingFlags]'NonPublic, Static')
$hash.Invoke($null, @($env:PMIC_TEST_ALIAS))
"""
        code = """
from pathlib import Path
import sys
alias, target = map(Path, sys.argv[1:3])
if len(sys.argv) == 3:
    sys.path.insert(0, str(alias / "员工工作台"))
import server
if len(sys.argv) == 3:
    assert Path(server.__file__).parent.parent == alias
else:
    # Existing short name on a volume that no longer generates new ones.
    # Model the script location read-only, leaving Program Files untouched.
    server.ROOT = (alias / "员工工作台" / "server.py").resolve().parent
assert server.ROOT.parent == target
print(server._app_hash())
"""

        def check(alias, target):
            self.assertNotEqual(alias, target)
            env = dict(self.environment, PMIC_TEST_EXE=str(self.app / LAUNCHER), PMIC_TEST_ALIAS=str(alias) + "\\")
            actual = self.invoke(POWERSHELL, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                                 "-Command", script, environment=env)
            mode = () if target == self.app else ("existing",)
            expected = self.invoke(self.app / "runtime/python.exe", *PYTHON_FLAGS, "-c", code, alias, target, *mode)
            self.assertEqual(actual, expected)

        with self.subTest(alias="junction"):
            junction = self.temp / "PMIC junction"
            _winapi.CreateJunction(str(self.app), str(junction))
            try:
                check(junction, self.app)
            finally:
                junction.rmdir()
        with self.subTest(alias="8.3"):
            short = ctypes.create_unicode_buffer(32768)
            for target in (self.app, Path(os.environ["ProgramFiles"])):
                size = ctypes.windll.kernel32.GetShortPathNameW(str(target), short, len(short))
                self.assertTrue(0 < size < len(short))
                alias = Path(short.value)
                if alias.name != target.name:
                    check(alias, target)
                    break
            else:
                self.skipTest("no 8.3 names available on this system")

    def test_launcher_directory_hash_and_busy_policy_offline(self):
        # Shadow network, named objects and dialogs. Exercise the real CLI argument
        # parser and signal order without reaching a tray, socket or message loop.
        fixture = self.temp / "HealthFixture.cs"
        fixture.write_text(r"""
using System;
using System.IO;
using System.Net;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;

class Mutex : IDisposable
{
    public static readonly string State = Environment.GetEnvironmentVariable("AW_TEST_TRAY") ?? "port owner dir";
    readonly string kind;
    bool held;
    public Mutex(bool owned, string name)
    {
        string hash = PmicLauncher.ComputeAppHash(PmicLauncher.Root);
        string suffix = PmicLauncher.Port == PmicLauncher.DefaultPort ? "" : "-" + PmicLauncher.Port;
        const string prefix = @"Local\AW-PMIC-Workbench-";
        if (name == prefix + "Tray-v1" + suffix) kind = "port";
        else if (name == prefix + "Owner-v1" + suffix + "-" + hash) kind = "owner";
        else if (name == prefix + "DirTray-v1-" + hash) kind = "dir";
        else throw new Exception("unexpected mutex " + name);
    }
    public bool WaitOne(int timeout)
    {
        if (held) throw new Exception("probe not released");
        held = timeout == 0 ? !State.Contains(kind) : !State.Contains("decline");
        return held;
    }
    public void ReleaseMutex() { if (!held) throw new Exception("not held"); held = false; }
    public void Dispose() { if (held) throw new Exception("leaked mutex"); }
}
class EventWaitHandle : IDisposable
{
    readonly string name;
    public EventWaitHandle(bool initial, EventResetMode mode, string name) { this.name = name; }
    public void Set() { Console.WriteLine(name); }
    public void Reset() {}
    public bool WaitOne(int timeout)
    {
        return Mutex.State.Contains("decline") &&
            name == @"Local\AW-PMIC-Workbench-DirDeclined-v1-" + PmicLauncher.ComputeAppHash(PmicLauncher.Root);
    }
    public void Dispose() {}
}
class HttpWebResponse : WebResponse
{
    public HttpStatusCode StatusCode
    {
        get { return Mutex.State.Contains("503") ? HttpStatusCode.ServiceUnavailable : HttpStatusCode.OK; }
    }
    public override long ContentLength { get { return -1; } }
    public override Stream GetResponseStream() { return Console.OpenStandardInput(); }
}
class HttpWebRequest
{
    public static int Unavailable;
    public object Proxy;
    public bool AllowAutoRedirect, KeepAlive;
    public int Timeout, ReadWriteTimeout, MaximumResponseHeadersLength;
    public void Abort() {}
    public WebResponse GetResponse()
    {
        if (Timeout != 600 || ReadWriteTimeout != 600 || AllowAutoRedirect || Proxy != null)
            throw new Exception("unexpected health request");
        if (Mutex.State.Contains("refused"))
            throw new WebException("refused", WebExceptionStatus.ConnectFailure);
        if (Mutex.State.Contains("503"))
            throw new WebException("busy", null, WebExceptionStatus.ProtocolError, new HttpWebResponse());
        if (Mutex.State.Contains("timeout") || Unavailable-- > 0)
            throw new WebException("starting", WebExceptionStatus.Timeout);
        return new HttpWebResponse();
    }
}
static class WebRequest
{
    public static HttpWebRequest Create(string url)
    {
        if (url != "http://127.0.0.1:" + PmicLauncher.Port + "/health" || Mutex.State.Contains("nohttp"))
            throw new Exception("unexpected URL");
        return new HttpWebRequest();
    }
}
static class MessageBox
{
    static DialogResult reply;
    public static DialogResult Show(string text, string title, MessageBoxButtons buttons,
                                    MessageBoxIcon icon, MessageBoxDefaultButton button = MessageBoxDefaultButton.Button1)
    {
        if (buttons == MessageBoxButtons.YesNo && button != MessageBoxDefaultButton.Button2)
            throw new Exception("unsafe default");
        Console.WriteLine(text);
        return reply;
    }
    static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        PmicLauncher.Port = 0;
        if (args.Length > 0 && (args[0] == "starting" || args[0] == "recovering"))
        {
            HttpWebRequest.Unavailable = args[0] == "starting" ? 2 : int.MaxValue;
            args = new string[] { "--browser" };
        }
        if (args.Length > 0 && args[0] == "normalize")
        {
            for (int i = 1; i < args.Length; ++i) Console.WriteLine(PmicLauncher.NormalizeFinalPath(args[i]));
            return 0;
        }
        if (args.Length > 0 && args[0] == "hash")
        {
            for (int i = 1; i < args.Length; ++i) Console.WriteLine(PmicLauncher.ComputeAppHash(args[i]));
            return 0;
        }
        if (args.Length > 0 && args[0] == "prompt")
        {
            reply = args[1] == "yes" ? DialogResult.Yes : DialogResult.No;
            Console.WriteLine(PmicLauncher.ConfirmStop(Tray.ReadHealth(quick: true)));
            return 0;
        }
        return (int)typeof(PmicLauncher).GetMethod("Main", BindingFlags.Static | BindingFlags.NonPublic)
            .Invoke(null, new object[] { args });
    }
}
""", encoding="utf-8")
        runner = self.temp / "HealthFixture.exe"
        self.invoke(CSC, "/nologo", "/target:exe", "/platform:x64", "/codepage:65001",
                    "/utf8output", "/main:MessageBox", f"/out:{runner}", "/r:System.Web.Extensions.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    ROOT / "桌面启动器/PmicLauncher.cs", fixture)
        # Test UNC normalization without trying to open an external share.
        self.assertEqual(self.invoke(runner, "normalize", r"\\?\UNC\example\share\Dir\Sub",
                                     r"\\?\C:\Work\PMIC").splitlines(),
                         [r"\\example\share\Dir\Sub", r"C:\Work\PMIC"])
        paths = [self.temp.anchor, str(self.temp) + "///", str(self.temp / "设计 文件" / "ÅBC Σİ𐐀") + "\\",
                 str(self.temp / "Folder" / ".." / "应用")]
        def app_hash(path):
            return digest(os.path.normcase(os.path.abspath(path)).encode("utf-8"))[:16]

        self.assertEqual(self.invoke(runner, "hash", *paths).splitlines(), list(map(app_hash, paths)))
        legacy = dict(service="staff-desk-v1", core="aw.core.v1", coreOnly=True,
                      edition="pmic", release="1.0-pmic")
        busy = dict(legacy, busy=True, appHash=app_hash(self.temp))
        foreign = dict(busy, appHash=app_hash(self.app))

        def cli(args, health, code, state="port owner dir"):
            result = subprocess.run([runner, *args], cwd=self.temp, env=dict(self.environment, AW_TEST_TRAY=state), capture_output=True,
                                    input=json.dumps(health).encode(), timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, code, result.stderr)
            return result.stdout.decode("utf-8").strip(), result.stderr.decode("utf-8").strip()

        out, error = cli(["--quit"], busy, 4)
        self.assertFalse(out)
        self.assertIn("--quit --force", error)
        for health in (legacy, dict(busy, busy=False)):
            self.assertIn("Workbench-Quit-", cli(["--quit"], health, 0)[0])
        for args in (["--quit", "--force"], ["--force-quit"]):
            self.assertIn("Workbench-ForceQuit-", cli(args, busy, 0)[0])
        self.assertIn("Workbench-OpenUI-", cli([], busy, 0)[0])
        self.assertIn("Workbench-Browser-", cli(["starting"], busy, 0)[0])
        start = time.monotonic()
        self.assertIn("Workbench-Browser-", cli(["recovering"], busy, 0)[0])
        self.assertGreaterEqual(time.monotonic() - start, 4.9)
        for args in ([], ["--browser"], ["starting"], ["--quit"], ["--quit", "--force"]):
            out, error = cli(args, foreign, 1)
            self.assertIn("另一目录", out + error)
            self.assertIn("托盘", out + error)
            self.assertNotIn("Workbench-", out)
        for invalid in (dict(busy, busy="false"), dict(busy, appHash="bad")):
            self.assertFalse(cli(["--quit"], invalid, 1)[0])
        for mode, signal in ((["--quit"], "Quit"), (["--quit", "--force"], "ForceQuit")):
            with self.subTest(args=mode):
                for failure in ("refused", "timeout", "503"):
                    out, error = cli(mode, None, 1, "port " + failure)
                    self.assertFalse(out)
                    self.assertIn("另一目录", error)
                    out, _ = cli(mode, None, 0, "port owner dir " + failure)
                    self.assertEqual(out, rf"Local\AW-PMIC-Workbench-{signal}-v1-0")
                for state in ("dir nohttp", "port dir nohttp"):
                    out, _ = cli(mode, foreign, 0, state)
                    self.assertEqual(out, rf"Local\AW-PMIC-Workbench-Dir{signal}-v1-{app_hash(self.temp)}")
                self.assertFalse(cli(mode, None, 0, "nohttp")[0])
                # All named handles and HTTP are shadowed, including this explicit port.
                self.assertFalse(cli([*mode, "--port=49152"], None, 0, "dir nohttp")[0])
                out, error = cli([*mode, "--port", "49152"], None, 1, "port dir timeout")
                self.assertFalse(out)
                self.assertIn("另一目录", error)
        self.assertIn("DirQuit-v1-", cli(["--quit"], None, 4, "dir decline nohttp")[0])
        self.assertEqual(cli(["prompt", "no"], legacy, 0)[0], "True")
        for reply, stop in (("no", "False"), ("yes", "True")):
            result = cli(["prompt", reply], busy, 0)[0]
            self.assertIn("是否仍要强制继续？", result)
            self.assertEqual(result.splitlines()[-1], stop)

    def test_reopen_health_timeout_preserves_owned_child(self):
        # The native health requests are synthetic. The real Python service
        # loop uses port 0 and an in-memory desk, with no browser or live tray.
        folder = self.temp / "reopen timeout"
        office = folder / "员工工作台"
        office.mkdir(parents=True)
        (office / "server.py").write_text("""
from pathlib import Path
import sys, threading, time, server
from types import SimpleNamespace

class RacingServer(server.Local):
    def begin_shutdown(self):
        if not Path("refused").exists():
            with self.advisory():  # A new job after the tray read idle.
                try:
                    super().begin_shutdown()
                except ValueError:
                    Path("refused").touch()
                    raise
        else:
            super().begin_shutdown()

with RacingServer(0, pmic_only=True, allow_loopback=True) as srv:
    srv.desk = SimpleNamespace(lock=threading.RLock(), active={}, _pending={}, rows={})
    srv.attach_tray(sys.argv[3])
    Path("ready").touch()
    srv.serve_forever(poll_interval=.02)
    assert srv.desk.shutdown
    time.sleep(2.75)  # Simulate a clean flush beyond the old 2.5 s deadline.
    Path("closed").touch()
""", encoding="utf-8")
        fixture = folder / "BusyFixture.cs"
        fixture.write_text(r"""
using System;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.Serialization;
using System.Text;
using System.Threading;

class HttpWebResponse : WebResponse
{
    public HttpStatusCode StatusCode { get { return HttpStatusCode.OK; } }
    public override long ContentLength { get { return -1; } }
    public override Stream GetResponseStream()
    {
        string data = @"{""service"":""staff-desk-v1"",""core"":""aw.core.v1"",""coreOnly"":true,
                         ""release"":""1.0-pmic"",""edition"":""pmic"",""busy"":" + WebRequest.State + "}";
        return new MemoryStream(Encoding.UTF8.GetBytes(data));
    }
}
class HttpWebRequest
{
    public object Proxy;
    public bool AllowAutoRedirect, KeepAlive;
    public int Timeout, ReadWriteTimeout, MaximumResponseHeadersLength;
    public void Abort() {}
    public WebResponse GetResponse() { return new HttpWebResponse(); }
}
static class WebRequest
{
    public static string State;
    internal static HttpWebRequest Create(string url)
    {
        if (State == null) throw new TimeoutException("synthetic health timeout");
        return new HttpWebRequest();
    }
}

static class MessageBox
{
    static readonly ManualResetEvent received = new ManualResetEvent(false);
    static string error;
    public static System.Windows.Forms.DialogResult Show(string message, params object[] unused)
    {
        error = message;
        received.Set();
        return System.Windows.Forms.DialogResult.No;
    }
    static int Main(string[] args)
    {
        PmicLauncher.Python = args[0];
        var tray = (Tray)FormatterServices.GetUninitializedObject(typeof(Tray));
        const BindingFlags flags = BindingFlags.Instance | BindingFlags.NonPublic;
        typeof(Tray).GetField("gate", flags).SetValue(tray, new object());
        var owned = typeof(Tray).GetField("owned", flags);
        using (var child = new OwnedServer())
        {
            PmicLauncher.Port = 0;
            owned.SetValue(tray, child);
            Func<bool> canQuit = () => (bool)typeof(Tray).GetMethod("TryStopIdle", flags).Invoke(tray, null);
            Func<string,bool> marker = name => File.Exists(Path.Combine(PmicLauncher.Office, name));
            if (!SpinWait.SpinUntil(() => marker("ready"), 5000)) return 3;
            if (canQuit() || child.Exited) return 4;
            typeof(Tray).GetMethod("Request", flags).Invoke(tray, new object[] { "", false });
            if (!received.WaitOne(5000) || !error.Contains("现有后台任务仍在继续运行")) return 1;
            if (!ReferenceEquals(child, owned.GetValue(tray)) || child.Exited) return 2;
            WebRequest.State = "true";
            if (canQuit() || child.Exited || marker("refused")) return 5;
            WebRequest.State = "false";
            if (canQuit() || child.Exited || !marker("refused")) return 6;
            if (!canQuit() || !child.Exited || !marker("closed")) return 7;
        }
        return 0;
    }
}
""", encoding="utf-8")
        runner = folder / "BusyFixture.exe"
        self.invoke(CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001",
                    "/utf8output", "/main:MessageBox", f"/out:{runner}", "/r:System.Web.Extensions.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    ROOT / "桌面启动器/PmicLauncher.cs", fixture)
        self.invoke(runner, self.app / "runtime/pythonw.exe")

    def test_job_reaps_owned_pythonw(self):
        # Exercise the compiled Win32 job code without constructing the tray or
        # running the HTTP server. Only the synthetic child's own PID is read.
        folder = self.temp / "job 子进程"
        folder.mkdir()
        (folder / "fixture.py").write_text("""import os,sys,time
from pathlib import Path
assert sys.argv[1:3] == ["--pmic", "--tray-stop"] and len(sys.argv[3]) == 32 and len(sys.argv) == 4
assert sys.flags.utf8_mode and sys.dont_write_bytecode and sys.flags.isolated
Path("child.tmp").write_text(str(os.getpid()), encoding="ascii")
Path("child.tmp").rename("child.pid")
time.sleep(15)
""", encoding="utf-8")
        script = r"""
$ErrorActionPreference = 'Stop'
$assembly = [Reflection.Assembly]::LoadFrom($env:PMIC_TEST_EXE)
$settings = $assembly.GetType('PmicLauncher')
$binding = [Reflection.BindingFlags]'NonPublic, Static'
$settings.GetField('Office', $binding).SetValue($null, $env:PMIC_TEST_PATH)
$settings.GetField('Server', $binding).SetValue($null, (Join-Path $env:PMIC_TEST_PATH 'fixture.py'))
$settings.GetField('Python', $binding).SetValue($null, $env:PMIC_TEST_PYTHON)
$job = [Activator]::CreateInstance($assembly.GetType('OwnedServer'), $true)
try {
    $marker = Join-Path $env:PMIC_TEST_PATH 'child.pid'
    for ($i = 0; $i -lt 100 -and !(Test-Path -LiteralPath $marker); $i++) {
        Start-Sleep -Milliseconds 50
    }
    $child = [Diagnostics.Process]::GetProcessById([int][IO.File]::ReadAllText($marker))
    if ($child.MainModule.FileName -ne $env:PMIC_TEST_PYTHON -or $child.HasExited) { throw 'fixture failed' }
} finally {
    $job.Dispose()
}
if (!$child.WaitForExit(0)) { throw 'Dispose returned before the owned child exited' }
'job OK'
"""
        env = dict(self.environment, PMIC_TEST_EXE=str(self.app / LAUNCHER),
                   PMIC_TEST_PATH=str(folder), PMIC_TEST_PYTHON=str(self.app / "runtime/pythonw.exe"))
        self.assertEqual(self.invoke(POWERSHELL, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                                     "-Command", script, environment=env), "job OK")

    def test_reject_invalid_or_unrelated_folder(self):
        existing = self.temp / "unrelated"
        existing.mkdir()
        note = existing / "个人文件.txt"
        note.write_bytes(b"keep")
        for target in (existing, existing / ".." / "invalid", "relative", "C:relative"):
            self.assertTrue(self.invoke(self.setup, *INSTALL, "--dir", target, failure=True))
        self.assertEqual(list(existing.iterdir()), [note])
        self.assertEqual(note.read_bytes(), b"keep")
        self.assertFalse((self.temp / "invalid").exists())
        self.assertFalse(list(self.temp.glob(".aw-*")))

    def test_reject_junction_in_target_path(self):
        import _winapi
        parent = self.temp / "ordinary folder"
        parent.mkdir()
        junction = self.temp / "redirected folder"
        _winapi.CreateJunction(str(parent), str(junction))
        try:
            message = self.invoke(self.setup, *INSTALL, "--dir", junction / "app", failure=True)
            self.assertIn("重解析点", message)
            self.assertEqual(list(parent.iterdir()), [])
        finally:
            junction.rmdir()

    def test_repair_missing_and_modified_members_preserves_user_file(self):
        target = self.temp / "repair"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        manifest = (self.app / "SHA256SUMS.txt").read_bytes()
        (target / "runtime/python312.dll").unlink()
        (target / "员工工作台/server.py").write_bytes(b"damaged")
        note = target / "个人文件.txt"
        note.write_bytes(b"keep")
        self.invoke(self.setup, *INSTALL, "--dir", target)
        self.assertEqual((target / "SHA256SUMS.txt").read_bytes(), manifest)
        for line in manifest.decode("utf-8").splitlines():
            sha, name = line.split("  ", 1)
            self.assertEqual(digest((target / name).read_bytes()), sha, name)
        self.assertEqual(note.read_bytes(), b"keep")
        self.assertFalse(list(self.temp.glob(".aw-*")))

    def test_upgrade_and_silent_uninstall(self):
        data = self.temp / "LOCALAPPDATA" / "AW-PMIC-Workbench"
        data.mkdir()
        (data / "keep").write_bytes(b"personal")
        target = self.temp / "升级 ' & 移除"
        target.mkdir()
        self.invoke(self.setup, *INSTALL, "--dir", target)
        note = target / "个人文件.txt"
        note.write_bytes(b"keep")
        self.invoke(self.setup, *INSTALL, "--dir", target)
        self.assertEqual(note.read_bytes(), b"keep")
        self.assertEqual((target / "SHA256SUMS.txt").read_bytes(), (self.app / "SHA256SUMS.txt").read_bytes())
        self.invoke(target / UNINSTALLER, *UNINSTALL, "--dir", target)
        deadline = time.monotonic() + 15
        while (target / UNINSTALLER).exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(list(target.iterdir()), [note])
        self.assertEqual(note.read_bytes(), b"keep")
        self.assertEqual((data / "keep").read_bytes(), b"personal")
        self.assertFalse(list(self.temp.glob(".aw-*")))

    def fixture_setup(self, tampered=False):
        native = ROOT / "桌面启动器"
        fixture = self.temp / "RegistryFixture.cs"
        fixture.write_text(REGISTRY_FIXTURE, encoding="utf-8")
        setup = self.temp / "FixtureSetup.exe"
        payload = self.temp / "fixture.zip"
        with ZipFile(payload, "w") as package:
            lines = []
            for name in ("PMIC_ONLY", LAUNCHER, UNINSTALLER, "员工工作台/server.py"):
                content = (self.app / name).read_bytes()
                package.writestr(name, b"damaged" if tampered and name.endswith("/server.py") else content)
                lines.append(f"{digest(content)}  {name}\n")
            package.writestr("SHA256SUMS.txt", "".join(lines))
        self.invoke(CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", "/utf8output",
                    "/warn:4", "/warnaserror+", "/main:PmicSetup" if tampered else "/main:Registry", f"/out:{setup}",
                    f"/resource:{payload},AW.PmicPayload.zip", "/r:System.IO.Compression.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    native / "PmicUninstaller.cs", native / "PmicSetup.cs", fixture)
        return setup

    def test_repair_rejects_modified_embedded_payload_before_changes(self):
        target = self.temp / "strict payload"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        server = target / "员工工作台/server.py"
        original = server.read_bytes()
        message = self.invoke(self.fixture_setup(tampered=True), *INSTALL, "--dir", target, failure=True)
        self.assertIn("文件摘要校验失败", message)
        self.assertEqual(server.read_bytes(), original)
        self.assertFalse(list(self.temp.glob(".aw-*")))

    def test_repair_missing_launcher_preserves_disabled_autostart(self):
        self.assertEqual(self.invoke(self.fixture_setup(), self.temp / "lost launcher", "repair"), "repair OK")

    def test_silent_upgrade_preserves_disabled_autostart_and_rolls_back_registration(self):
        setup = self.fixture_setup()
        self.assertEqual(self.invoke(setup, self.temp / "custom location"), "upgrade OK")
        self.assertFalse(list(self.temp.glob(".aw-*")))

    def assert_clean_uninstall(self, target):
        self.invoke(target / UNINSTALLER, *UNINSTALL)
        deadline = time.monotonic() + 15
        while target.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.temp.glob(".aw-*")))

    def test_clean_uninstall(self):
        target = self.temp / "clean"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        self.assert_clean_uninstall(target)

    def test_immediate_reinstall_after_uninstaller_process_exits(self):
        target = self.temp / "immediate reinstall"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        # Capture only the uninstaller's exit, without waiting for inherited
        # stdout/stderr handles in its detached cleanup process.
        result = subprocess.run([target / UNINSTALLER, *UNINSTALL], cwd=target, env=self.environment,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0)
        self.assertFalse(target.exists())
        self.invoke(self.setup, *INSTALL, "--dir", target)
        deadline = time.monotonic() + 15
        while list(self.temp.glob(".aw-pmic-uninstall-*.exe")) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(list(self.temp.glob(".aw-pmic-uninstall-*.exe")))
        self.assertEqual((target / UNINSTALLER).read_bytes(), (self.app / UNINSTALLER).read_bytes())

    def test_setup_waits_for_lone_pending_uninstaller(self):
        setup = self.fixture_setup()
        for i, name in enumerate((UNINSTALLER, ".aw-pmic-uninstall-123abc.exe")):
            with self.subTest(name=name):
                target = self.temp / f"pending-{i}"
                self.invoke(setup, target, "pending", name)
                self.assertEqual((target / UNINSTALLER).read_bytes(), (self.app / UNINSTALLER).read_bytes())

    def test_clean_uninstall_with_modified_members(self):
        target = self.temp / "damaged"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        (target / "员工工作台/server.py").write_bytes(b"modified")
        (target / LAUNCHER).write_bytes(b"broken executable")
        self.assert_clean_uninstall(target)

    def test_cleanup_in_constrained_language(self):
        # Read the shipped command before restricting this PowerShell 5.1 process.
        # Invoke-Expression parses the command under the new language mode.
        script = r"""
$ErrorActionPreference = 'Stop'
$type = [Reflection.Assembly]::LoadFrom($env:PMIC_TEST_EXE).GetType('PmicUninstaller')
$command = $type.GetField('CleanupCommand', 'NonPublic, Static').GetRawConstantValue()
$ExecutionContext.SessionState.LanguageMode = 'ConstrainedLanguage'
Invoke-Expression ('$ExecutionContext.SessionState.LanguageMode; ' + $command)
"""
        for keep in (None, "用户笔记.txt", "SHA256SUMS.txt"):
            with self.subTest(keep=keep):
                target = self.temp / f"清理 [test] & ' {keep}"
                target.mkdir()
                exe = target / UNINSTALLER
                exe.write_bytes(b"uninstaller")
                if keep:
                    (target / keep).write_bytes(b"keep")
                env = dict(self.environment, PMIC_TEST_EXE=str(self.app / UNINSTALLER),
                           AW_PMIC_PID="2147483647", AW_PMIC_ROOT=str(target), AW_PMIC_REMOVE=str(exe))
                mode = self.invoke(POWERSHELL, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                                   "-Command", script, environment=env)
                self.assertEqual(mode, "ConstrainedLanguage")
                self.assertEqual(exe.exists(), keep == "SHA256SUMS.txt")
                if keep:
                    self.assertEqual((target / keep).read_bytes(), b"keep")
                else:
                    self.assertFalse(target.exists())

    def cleanup_runner(self):
        fixture = self.temp / "CleanupFixture.cs"
        fixture.write_text(r"""
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;

class CleanupFixture
{
    static int Main(string[] args)
    {
        var info = new ProcessStartInfo(Path.Combine(args[0], "missing-powershell.exe")) {
            CreateNoWindow = true, UseShellExecute = false, WorkingDirectory = Environment.SystemDirectory
        };
        info.EnvironmentVariables["AW_PMIC_ROOT"] = args[0];
        info.EnvironmentVariables["AW_PMIC_REMOVE"] = Path.Combine(args[0], PmicPackage.Uninstaller);
        var start = typeof(PmicUninstaller).GetMethod("StartCleanup", BindingFlags.Static | BindingFlags.NonPublic);
        using (var held = args.Length == 2 ? File.OpenRead(info.EnvironmentVariables["AW_PMIC_REMOVE"]) : null)
        using (var child = (Process)start.Invoke(null, new object[] { info }))
        {
            if (!info.Arguments.Contains("ping.exe -n 2 127.0.0.1") || info.Arguments.Contains("timeout.exe")) return 2;
            if (held != null)
            {
                // With redirected stdin, retries must last long enough for the uninstaller to exit.
                if (child.WaitForExit(400)) return 3;
                held.Close();
            }
            return child.WaitForExit(10000) ? child.ExitCode : 1;
        }
    }
}
""", encoding="utf-8")
        runner = self.temp / "CleanupFixture.exe"
        self.invoke(CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001",
                    "/utf8output", "/main:CleanupFixture", f"/out:{runner}",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    ROOT / "桌面启动器/PmicUninstaller.cs", fixture)
        return runner

    def test_cleanup_falls_back_when_powershell_cannot_start(self):
        runner = self.cleanup_runner()
        target = self.temp / "清理 & (test) ! %i"
        target.mkdir()
        exe, note, manifest = target / UNINSTALLER, target / "用户笔记.txt", target / "SHA256SUMS.txt"
        exe.write_bytes(b"uninstaller")
        note.write_bytes(b"keep")
        manifest.write_bytes(b"new install")
        self.invoke(runner, target)
        self.assertEqual(exe.read_bytes(), b"uninstaller")
        manifest.unlink()
        self.invoke(runner, target)
        self.assertEqual(list(target.iterdir()), [note])
        self.assertEqual(note.read_bytes(), b"keep")
        note.unlink()
        exe.write_bytes(b"uninstaller")
        self.invoke(runner, target)
        self.assertFalse(target.exists())

    def test_headless_cleanup_ping_waits_for_locked_uninstaller(self):
        target = self.temp / "delayed cleanup"
        target.mkdir()
        (target / UNINSTALLER).write_bytes(b"uninstaller")
        self.invoke(self.cleanup_runner(), target, "hold-open")
        self.assertFalse(target.exists())

    def test_uninstall_readonly_and_transient_lock(self):
        target = self.temp / "readonly"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        for name in ("员工工作台/server.py", "SHA256SUMS.txt", UNINSTALLER):
            (target / name).chmod(stat.S_IREAD)
            self.assertTrue((target / name).stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        # A Windows reader without FILE_SHARE_DELETE briefly prevents renaming.
        with (target / "PMIC_ONLY").open("rb") as locked:
            unlock = threading.Timer(1, locked.close)
            unlock.start()
            try:
                self.assert_clean_uninstall(target)
            finally:
                unlock.cancel()
                unlock.join()

    def test_uninstall_retry_missing_manifest_member(self):
        target = self.temp / "partial"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        (target / "ai-skills/pmic-workbench/references/data_contracts.md").unlink()
        self.assert_clean_uninstall(target)

    def test_uninstall_persistent_lock_restores_staged_files(self):
        target = self.temp / "locked"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        server = target / "员工工作台/server.py"
        server.chmod(stat.S_IREAD)
        manifest = (target / "SHA256SUMS.txt").read_bytes()
        # The marker moves after the other files, exercising rollback of the whole payload.
        with (target / "PMIC_ONLY").open("rb"):
            start = time.monotonic()
            self.invoke(target / UNINSTALLER, *UNINSTALL, failure=True)
            self.assertGreaterEqual(time.monotonic() - start, 4.9)
        self.assertTrue(server.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        self.assertEqual((target / "SHA256SUMS.txt").read_bytes(), manifest)
        self.assertFalse(list(self.temp.glob(".aw-*")))
        self.assert_clean_uninstall(target)

    def test_uninstaller_checks_each_database_before_removing_data(self):
        # Call only the file check. Never probe the live port or the user's data directory.
        sandbox = self.temp / "test databases"
        (sandbox / "core").mkdir(parents=True)
        script = r"""
$ErrorActionPreference = 'Stop'
$type = [Reflection.Assembly]::LoadFrom($env:PMIC_TEST_EXE).GetType('PmicUninstaller', $true)
$check = $type.GetMethod('EnsureDatabaseFilesIdle', [Reflection.BindingFlags]'NonPublic, Static')
$params = @($env:PMIC_TEST_DATA, 'database busy')
foreach ($name in 'core/core.sqlite3', 'core/design.sqlite3', 'team.sqlite3') {
    $path = Join-Path $env:PMIC_TEST_DATA $name
    $lock = [IO.File]::Create($path)
    try {
        $check.Invoke($null, $params)
        throw "locked database ignored: $name"
    } catch {
        if ($_.Exception.Message -notlike '*database busy*') { throw }
    } finally {
        $lock.Dispose()
    }
    $check.Invoke($null, $params)
}
'database locks OK'
"""
        env = dict(self.environment, PMIC_TEST_EXE=str(self.app / UNINSTALLER), PMIC_TEST_DATA=str(sandbox))
        self.assertEqual(self.invoke(POWERSHELL, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                                     "-Command", script, environment=env), "database locks OK")

    def test_busy_upgrade_and_uninstall_do_not_modify_files_without_force(self):
        # Use a distinct executable name so this fake tray cannot collide with
        # an installed copy. All coordination uses files outside the target.
        folder = self.temp / "synthetic tray"
        folder.mkdir()
        native = ROOT / "桌面启动器"
        launcher = folder / f"FakeTray-{os.getpid()}.exe"
        source = folder / "PmicUninstaller.cs"
        # Simulate MainModule access denial for this tray only. The actual Win32
        # limited-information query must still find its image and protect the install.
        uninstaller = (native / source.name).read_text(encoding="utf-8").replace(
            f'Launcher = "{LAUNCHER}"', f'Launcher = "{launcher.name}"')
        source.write_text(uninstaller.replace("process.MainModule", "ModuleProbe.Read(process)") + r"""
static class ModuleProbe
{
    internal static ProcessModule Read(Process process)
    {
        if (process.ProcessName == Path.GetFileNameWithoutExtension(PmicPackage.Launcher))
            throw new System.ComponentModel.Win32Exception(5);
        return process.MainModule;
    }
}
""", encoding="utf-8")
        fixture = folder / "FakeTray.cs"
        fixture.write_text(r"""
using System;
using System.IO;
using System.Threading;
class FakeTray
{
    static int Main(string[] args)
    {
        string marker = Environment.GetEnvironmentVariable("FAKE_TRAY_MARKER");
        string command = String.Join(" ", args);
        if (command == "--quit") return 4;
        if (command == "--quit --force") { File.Delete(marker); return 0; }
        if (command != "") return 2;
        File.WriteAllText(marker, "running");
        for (int i = 0; i < 3000 && File.Exists(marker); i++) Thread.Sleep(20);
        return File.Exists(marker) ? 1 : 0;
    }
}
""", encoding="utf-8")
        compile_args = (CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", "/utf8output",
                        "/r:System.IO.Compression.dll", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll")
        self.invoke(*compile_args, f"/out:{launcher}", fixture)
        self.invoke(*compile_args, f"/out:{folder / UNINSTALLER}", source)
        prompt = folder / "Prompt.cs"
        prompt.write_text(r"""
using System;
using System.Windows.Forms;
static class MessageBox
{
    public static DialogResult Reply;
    public static DialogResult Show(params object[] args)
    {
        if (args.Length != 6 || !Equals(args[3], MessageBoxButtons.YesNo) ||
            !Equals(args[5], MessageBoxDefaultButton.Button2)) throw new Exception("unsafe prompt");
        Console.WriteLine("asked");
        return Reply;
    }
}
class Prompt : PmicDialog
{
    Prompt() : base("test", "test", 300) {}
    [STAThread]
    static int Main(string[] args)
    {
        MessageBox.Reply = args[1] == "yes" ? DialogResult.Yes : DialogResult.No;
        using (var form = new Prompt())
        {
            try { PmicPackage.Inventory(args[0], stopRunning: true, confirmBusy: form.ConfirmBusyQuit); }
            catch (OperationCanceledException) { return MessageBox.Reply == DialogResult.No ? 0 : 2; }
            return MessageBox.Reply == DialogResult.Yes ? 0 : 3;
        }
    }
}
""", encoding="utf-8")
        interactive = folder / "Prompt.exe"
        self.invoke(*compile_args, f"/out:{interactive}", "/main:Prompt", source, prompt)
        payload = folder / "test.zip"
        with ZipFile(payload, "w") as archive:
            manifest = []
            for file in (launcher, folder / UNINSTALLER, self.app / "PMIC_ONLY", self.app / "员工工作台/server.py"):
                name = "员工工作台/server.py" if file.name == "server.py" else file.name
                data = file.read_bytes()
                archive.writestr(name, data)
                manifest.append(f"{digest(data)}  {name}\n")
            archive.writestr("new/item.txt", b"package")
            manifest.append(f"{digest(b'package')}  new/item.txt\n")
            archive.writestr("SHA256SUMS.txt", "".join(manifest))
        setup = folder / "Setup.exe"
        self.invoke(*compile_args, f"/out:{setup}", "/main:PmicSetup", f"/resource:{payload},AW.PmicPayload.zip",
                    source, native / "PmicSetup.cs")

        target = folder / "app"
        install = [setup, *INSTALL, "--dir", target]
        self.invoke(*install)
        marker = folder / "running"
        env = dict(self.environment, FAKE_TRAY_MARKER=str(marker))

        def snapshot():
            return {file: (file.stat().st_mtime_ns, digest(file.read_bytes()))
                    for file in target.rglob("*") if file.is_file()}

        other_marker = folder / "portable-running"
        portable_env = dict(self.environment, FAKE_TRAY_MARKER=str(other_marker))
        for command in ([interactive], install, [target / UNINSTALLER, *UNINSTALL]):
            with self.subTest(command=command[0]), subprocess.Popen(
                    [target / launcher.name], cwd=folder, env=env, creationflags=subprocess.CREATE_NO_WINDOW) as child, \
                    subprocess.Popen([launcher], cwd=folder, env=portable_env,
                                     creationflags=subprocess.CREATE_NO_WINDOW) as portable:
                try:
                    deadline = time.monotonic() + 5
                    while not (marker.exists() and other_marker.exists()) and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(marker.exists())
                    self.assertTrue(other_marker.exists())
                    if command == install:
                        # The old release did not own this new member. Even an
                        # explicitly forced upgrade must reject it before --quit.
                        listing = target / "SHA256SUMS.txt"
                        original = listing.read_bytes()
                        listing.write_bytes(original.replace(manifest[-1].encode(), b""))
                        added = target / "new/item.txt"
                        added.write_bytes(b"personal")
                        for collision in (added, added.parent):
                            if collision == added.parent:
                                added.unlink()
                                added.parent.rmdir()
                                collision.write_bytes(b"personal")
                            before = snapshot()
                            message = self.invoke(*install, "--force", failure=True, environment=env)
                            self.assertIn("请先移出", message)
                            self.assertEqual(snapshot(), before)
                            self.assertTrue(marker.exists())
                            self.assertIsNone(child.poll())
                        added.parent.unlink()
                        added.parent.mkdir()
                        added.write_bytes(b"package")
                        listing.write_bytes(original)
                    before = snapshot()
                    if command[0] == interactive:
                        self.assertEqual(self.invoke(interactive, target, "no", environment=env), "asked")
                        self.assertIsNone(child.poll())
                        self.assertEqual(snapshot(), before)
                        self.assertEqual(self.invoke(interactive, target, "yes", environment=env), "asked")
                        self.assertEqual(child.wait(5), 0)
                        continue
                    for mode in (command[1], "--silent"):
                        result = subprocess.run([command[0], mode, *command[2:]], cwd=folder, env=env,
                                                capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
                        self.assertEqual(result.returncode, 4, result.stderr)
                        self.assertIn("检测到后台仍有运行中的 AI 作业，已中止静默升级以保护在途成果。",
                                      result.stderr.decode("utf-8"))
                        self.assertIsNone(child.poll())
                        self.assertEqual(snapshot(), before)
                        self.assertFalse(list(folder.glob(".aw-*")))
                    self.invoke(*command, "--force", environment=env)
                    self.assertEqual(child.wait(5), 0)
                    self.assertFalse(marker.exists())
                finally:
                    if child.poll() is None:
                        child.terminate()
                    if portable.poll() is None:
                        portable.terminate()
                    self.assertTrue(other_marker.exists())
                    other_marker.unlink()
        deadline = time.monotonic() + 15
        while target.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(target.exists())

    def test_uninstall_aborts_before_changes_for_running_target_process(self):
        target = self.temp / "busy"
        self.invoke(self.setup, *INSTALL, "--dir", target)
        manifest = (target / "SHA256SUMS.txt").read_bytes()
        with subprocess.Popen([target / "runtime/pythonw.exe", *PYTHON_FLAGS, "-c", "import time; time.sleep(45)"],
                              cwd=self.temp, env=self.environment, creationflags=subprocess.CREATE_NO_WINDOW) as child:
            try:
                start = time.monotonic()
                message = self.invoke(target / UNINSTALLER, *UNINSTALL, failure=True)
                self.assertIn("10 秒", message)
                self.assertGreaterEqual(time.monotonic() - start, 9.5)
                self.assertIsNone(child.poll())
                self.assertEqual((target / "SHA256SUMS.txt").read_bytes(), manifest)
                for line in manifest.decode("utf-8").splitlines():
                    sha, name = line.split("  ", 1)
                    self.assertEqual(digest((target / name).read_bytes()), sha, name)
            finally:
                child.terminate()
        self.assert_clean_uninstall(target)


if __name__ == "__main__":
    unittest.main(verbosity=2)
