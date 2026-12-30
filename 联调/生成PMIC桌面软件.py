"""离线生成 Windows x64 免安装包、单文件安装程序及其 SHA-256。

py -B -X utf8 联调/生成PMIC桌面软件.py --source . --out-dir ../release [--tag <sha>]
从脚本所在的已审查工具树加载审计器和原生程序源码，不运行 --source 中的代码。
"""

import argparse
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from zipfile import BadZipFile, ZipFile, ZipInfo, ZIP_DEFLATED


ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "桌面启动器"
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
PROGRAMS = {
    "PMIC辅助工作台.exe": "PmicLauncher.cs",
    "安装AI技能.exe": "AiSkillInstallerGui.cs",
    "卸载PMIC辅助工作台.exe": "PmicUninstaller.cs",
}
OMIT = {"打开PMIC辅助工作台.cmd", "安装AI技能.cmd"}
BATCH = {".cmd", ".bat"}
SKIP_RUNTIME_SUFFIXES = (".pyc", ".pyo", "_test.pyd", ".pdb", ".cat", *BATCH)
SKIP_LIB = {
    "site-packages", "test", "tkinter", "idlelib", "turtledemo", "ensurepip",
    "venv", "lib2to3", "pydoc_data", "__pycache__",
}


def load_tool(path):
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise ValueError(f"请核对打包工具 {path}")
    spec = spec_from_file_location(path.stem, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pmic = load_tool(ROOT / "联调" / "生成PMIC包.py")
release = pmic.release
base = release.base
PRODUCT = pmic.PREFIX.rstrip("/")


def audited_files(source):
    # The original audit also validates the two non-shipping command wrappers.
    # Supply those from the tooling tree so a source export can omit both.
    entries = {n: base.read_source(ROOT if n in OMIT else source, n) for n in pmic.FILES}
    pmic.audit(entries)
    for name in OMIT:
        del entries[name]
    entries["PMIC_ONLY"] = pmic.MARKER
    return entries


def verify_gui(path):
    with path.open("rb") as stream:
        dos = stream.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            raise ValueError(f"不是 Windows 可执行文件 {path.name}")
        stream.seek(struct.unpack_from("<I", dos, 60)[0])
        pe = stream.read(94)
    if (len(pe) != 94 or pe[:6] != b"PE\0\0\x64\x86" or pe[24:26] != b"\x0b\x02"
            or struct.unpack_from("<H", pe, 24 + 68)[0] != 2):
        raise ValueError(f"需要 x64 Windows GUI 子系统 {path.name}")


def run_hidden(command, cwd):
    result = subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=120)
    out = result.stdout.decode("utf-8", "replace").strip()
    if result.returncode:
        raise ValueError(f"{Path(command[0]).name} 退出码 {result.returncode}\n{out}")
    return out


def compile_gui(stage, filename, source, payload=None):
    output = stage / filename
    args = [CSC, "/target:winexe", "/platform:x64", "/optimize+", "/nologo",
            "/codepage:65001", "/utf8output", f"/win32icon:{stage / 'pmic_app.ico'}",
            f"/out:{output}", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
            "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
            "/r:System.Web.Extensions.dll"]
    if payload:
        # Shared path/manifest validation, shortcuts, and dialog styling.
        args.extend(["/main:PmicSetup", f"/resource:{payload.name},AW.PmicPayload.zip",
                     NATIVE / "PmicUninstaller.cs"])
    run_hidden([*args, NATIVE / source], stage)
    verify_gui(output)
    return output


def runtime_files(root, excluded):
    for folder, dirs, names in root.walk():
        dirs[:] = sorted(d for d in dirs if d not in excluded)
        for name in sorted(names):
            file = folder / name
            if file.is_file() and not name.lower().endswith(SKIP_RUNTIME_SUFFIXES):
                yield file


SMOKE = r"""
import sys, sqlite3, ssl, ctypes, zlib, lzma, xml.etree.ElementTree, tomllib
import urllib.request, http.server, pypdf
from pathlib import Path
root = Path(sys.executable).resolve().parent
assert sys.flags.isolated and Path(sys.prefix).resolve() == root
for module in tuple(sys.modules.values()):
    origin = getattr(module, "__file__", None)
    if origin and not Path(origin).resolve().is_relative_to(root):
        raise RuntimeError(f"导入了外部 Python 模块 {origin}")
print("runtime OK", sys.version.split()[0], "pypdf", pypdf.__version__)
"""


def build_runtime(runtime):
    prefix = Path(sys.base_prefix)
    lib = prefix / "Lib"
    runtime.mkdir()
    for name in ("pythonw.exe", "python.exe", "python3.dll", "python312.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copyfile(prefix / name, runtime / name)
    verify_gui(runtime / "pythonw.exe")
    (runtime / "DLLs").mkdir()
    for file in (prefix / "DLLs").iterdir():
        name = file.name.lower()
        if (file.is_file() and not name.startswith(("tcl", "tk", "_tkinter", "_test", "idle"))
                and not name.endswith(SKIP_RUNTIME_SUFFIXES)):
            shutil.copyfile(file, runtime / "DLLs" / file.name)
    with ZipFile(runtime / "python312.zip", "x") as archive:
        for file in runtime_files(lib, SKIP_LIB):
            if file.suffix == ".py":
                archive.writestr(ZipInfo(file.relative_to(lib).as_posix()), file.read_bytes(),
                                 compress_type=ZIP_DEFLATED)

    pdf = lib / "site-packages" / "pypdf"
    if not (pdf / "__init__.py").is_file():
        raise ValueError("自包含安装包需要在 Python 3.12 基础环境安装 pypdf")
    for file in runtime_files(pdf, {"__pycache__"}):
        if file.suffix in (".py", ".typed"):
            dest = runtime / file.relative_to(prefix)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, dest)
    for license_file in pdf.parent.glob("pypdf-*.dist-info/**/LICENSE*"):
        if license_file.is_file() and not license_file.name.lower().endswith(SKIP_RUNTIME_SUFFIXES):
            dest = runtime / license_file.relative_to(prefix)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(license_file, dest)

    # ._pth bypasses machine Python registry entries, PYTHONPATH, user site and
    # arbitrary .pth hooks. The server needs its sibling modules on sys.path.
    (runtime / "python312._pth").write_text(
        "python312.zip\nDLLs\n.\nLib\\site-packages\n..\\员工工作台\n", encoding="utf-8")
    report = run_hidden([runtime / "pythonw.exe", "-I", "-B", "-X", "utf8", "-c", SMOKE], runtime)
    if not report.startswith("runtime OK "):
        raise ValueError(f"内置 Python 未通过导入检查 {report}")
    print(report)


def _default_tag(source, entries):
    if (Path(source) / ".git").exists():
        try:
            git = subprocess.run(["git", "-C", str(source), "rev-parse", "--short", "HEAD"],
                                 capture_output=True, encoding="utf-8", errors="replace", timeout=30)
            if not git.returncode and re.fullmatch(r"[0-9a-f]{4,64}", git.stdout.strip()):
                return git.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    # Preserve reproducible tags for exported sources or unavailable Git.
    digest = hashlib.sha256()
    for data in entries.values():
        digest.update(hashlib.sha256(data).digest())
    for filename in (*PROGRAMS.values(), "PmicSetup.cs", "build_icon.py"):
        digest.update((NATIVE / filename).read_bytes())
    return digest.hexdigest()[:12]


def build(source, out_dir, tag=None):
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        raise ValueError("请在 Windows 下使用 64 位 Python 3.12")
    if not CSC.is_file():
        raise FileNotFoundError(CSC)
    entries = audited_files(base.local(source))
    if tag is None:
        tag = _default_tag(source, entries)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tag):
        raise ValueError("tag 应为 1 至 64 个安全的文件名字符")
    portable = f"{PRODUCT}-Portable-{tag}"
    setup = f"{PRODUCT}-Setup-{tag}"
    outputs = [portable + ".zip", setup + ".exe", f"SHA256-{portable}.txt", f"SHA256-{setup}.txt"]
    out_dir = base.local(out_dir)
    with release.stage_release(out_dir, outputs, "aw-pmic-desktop-", create=True) as stage:
        runtime = stage / "runtime"
        build_runtime(runtime)
        for path in runtime.rglob("*"):
            if path.is_file():
                entries[path.relative_to(stage).as_posix()] = path.read_bytes()
        icon = load_tool(NATIVE / "build_icon.py").build_ico_bytes()
        (stage / "pmic_app.ico").write_bytes(icon)
        entries["pmic_app.ico"] = icon
        for name, source_file in PROGRAMS.items():
            entries[name] = compile_gui(stage, name, source_file).read_bytes()
        if any(Path(n).suffix.lower() in BATCH for n in entries):
            raise ValueError("发行件含批处理脚本")
        release.add_manifest(entries)
        payload = stage / "payload.zip"
        release.write_zip(payload, entries, "")
        portable_hash = release.write_zip(stage / outputs[0], entries, pmic.PREFIX)
        installer = compile_gui(stage, outputs[1], "PmicSetup.cs", payload)
        setup_hash = base.sha(installer.read_bytes())
        for name, checksum, value in zip(outputs[:2], outputs[2:], (portable_hash, setup_hash)):
            (stage / checksum).write_bytes(f"{value}  {name}\n".encode("utf-8"))
    print(f"{len(entries)} 项 · x64 GUI / CRC / SHA-256 已核验")
    for name in outputs[2:]:
        print((out_dir / name).read_text(encoding="utf-8").strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--tag")
    args = parser.parse_args()
    try:
        build(args.source, args.out_dir, args.tag)
    except (OSError, SyntaxError, ValueError, BadZipFile, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
