"""核心包、PMIC 脚本包及桌面版共用的离线审计与发布流程。"""

import ast
from contextlib import contextmanager
from html.parser import HTMLParser
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import stat
import sys
import tempfile
from urllib.parse import urlsplit
from zipfile import ZipFile


def require(ok, message):
    if not ok:
        raise ValueError(message)


def helper(filename):
    # Only the reviewed tools beside this script are trusted, never --source.
    path = Path(__file__).resolve().with_name(filename)
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve() == path
        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
        f"打包工具必须是同目录普通文件 {filename}",
    )
    spec = spec_from_file_location("aw_pmic_" + path.stem, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


base = helper("生成试用包.py")


# The shared server also serves the full edition. Its /api/parse and
# /api/engineering handlers are unreachable behind the core_only route gate.
FULL_EDITION_IMPORTS = {
    ("parse_document",): ("work", "intake"),
    ("Local", "_engineering"): ("eda_bridge",),
    ("Http", "engineering"): ("eda_bridge",),
}


def audit_python(name, source, backend, staff, mode):
    compile(source, name, "exec", dont_inherit=True)
    if name.startswith(staff) or name == "launch.py":
        tree = ast.parse(source, filename=name)
        modules = sys.stdlib_module_names | {Path(f).stem for f in backend}
    else:
        # Standalone exporters and the skill installer also run on Python 3.9.
        tree = ast.parse(source, filename=name, feature_version=(3, 9))
        modules = sys.stdlib_module_names - {"tomllib"}
    loaders = {"__import__", "import_module"}
    loaders.update(alias.asname for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                   for alias in n.names if alias.name in loaders and alias.asname)

    def check(node, scope=()):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope += (node.name,)
        if isinstance(node, ast.Import):
            names = tuple(alias.name for alias in node.names)
            if (name == staff + "server.py" and names == FULL_EDITION_IMPORTS.get(scope)
                    and all(alias.asname is None for alias in node.names)):
                return
        elif isinstance(node, ast.ImportFrom):
            require(not node.level, f"{name} 不允许相对导入")
            names = (node.module or "",)
        else:
            if isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name) and node.func.id in loaders
                or isinstance(node.func, ast.Attribute) and node.func.attr in loaders
            ):
                require(node.args and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)
                        and node.args[0].value.partition(".")[0] in modules,
                        f"{name} 的动态导入不在允许的模块清单中")
            for child in ast.iter_child_nodes(node):
                check(child, scope)
            return
        for dependency in names:
            require(dependency.partition(".")[0] in modules, f"{name} 引用了清单外模块 {dependency}")

    check(tree)
    if name == "launch.py":
        require(any(isinstance(n, ast.Constant) and n.value == mode
                    for test in ast.walk(tree) if isinstance(test, ast.Compare)
                    for n in ast.walk(test)), f"launch.py 缺少 {mode} 分支")


class PageAssets(HTMLParser):
    def __init__(self, frontend):
        super().__init__()
        self.frontend = frontend
        self.names = set()

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "script":
            value, extension = fields.get("src"), ".js"
        elif tag == "link" and "stylesheet" in (fields.get("rel") or "").lower().split():
            value, extension = fields.get("href"), ".css"
        else:
            return
        if not value:
            return
        url = urlsplit(value)
        name = url.path.removeprefix("/")
        require(
            not url.scheme and not url.netloc and name in self.frontend and name.endswith(extension),
            "核心页面依赖包外脚本或样式，请核对静态资源。",
        )
        self.names.add(name)


def audit_runtime(entries, staff, backend, frontend, command, mode):
    for name, source in entries.items():
        if name.endswith(".py"):
            audit_python(name, source, backend, staff, mode)
    cmd = entries[command].lower()
    diagnostic = cmd.partition(b"\n:diagnose")[2].replace(b"'", b" ").split()
    require(
        all(s in cmd for s in (b"py.exe", b"python.exe", b"sys.version_info",
                               f"launch.py {mode}".encode("ascii"), b"--diagnose"))
        and all(name.encode("ascii") in diagnostic for name in (*backend, *frontend)),
        f"{command} 缺少 Python 探测、模块诊断或 {mode} 入口",
    )
    for filename, expected in (
        ("entry.html", {"access.js", "teamdesk.css"}),
        ("core.html", set(frontend) - {"core.html", "entry.html", "teamdesk.css"}),
    ):
        parser = PageAssets(frontend)
        parser.feed(entries[staff + filename].decode("utf-8-sig"))
        parser.close()
        require(expected <= parser.names, f"{filename} 缺少必要的本机脚本或样式")


def add_manifest(entries):
    names = sorted(entries)
    require(len(set(map(str.casefold, [*names, base.MANIFEST]))) == len(names) + 1,
            "清单存在重复文件名")
    entries[base.MANIFEST] = "".join(
        f"{base.sha(entries[name])}  {name}\n" for name in names
    ).encode("utf-8")


def write_zip(path, entries, prefix):
    # The trial writer sorts, fixes timestamps/permissions, fsyncs and checks
    # every member's CRC and bytes. Keep its mutable PREFIX private to this ZIP.
    writer = helper("生成试用包.py")
    writer.PREFIX = prefix
    with path.open("x+b") as stream:
        digest = writer.write_verified(stream, entries)
    require(base.sha(path.read_bytes()) == digest, f"ZIP 摘要回读不一致 {path.name}")
    return digest


def verify_extract(archive, folder, entries, prefix):
    names = sorted(entries)
    restored = folder / prefix
    with ZipFile(archive) as package:
        require(package.namelist() == [prefix + n for n in names] and package.testzip() is None,
                "包文件名、顶层目录或 CRC 异常")
        for name in names:
            target = restored / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as dest:
                dest.write(package.read(prefix + name))
    hashes = []
    for name in names:
        data = (restored / name).read_bytes()
        require(data == entries[name], f"解压回读不一致 {name}")
        if name != base.MANIFEST:
            hashes.append(f"{base.sha(data)}  {name}\n")
    require("".join(hashes).encode("utf-8") == entries[base.MANIFEST],
            "解压后摘要与 SHA256SUMS 不符")


@contextmanager
def stage_release(folder, outputs, prefix, *, create=False):
    """Build beside the destination. Never replace a concurrently created file."""
    folder = base.local(Path(folder))
    if create:
        for parent in reversed(folder.parents):
            if os.path.lexists(parent):
                base.checked(parent)
        folder.mkdir(parents=True, exist_ok=True)
    base.directories(folder)
    for name in outputs:
        require(Path(name).name == name and name not in ("", ".", ".."), "无效发行文件名")
        if os.path.lexists(folder / name):
            raise FileExistsError(f"拒绝覆盖已有发行件 {name}")

    with tempfile.TemporaryDirectory(prefix=prefix, dir=folder) as tmp:
        stage = Path(tmp)
        yield stage
        base.directories(folder)
        pending = [(stage / n, folder / n, (stage / n).lstat()) for n in outputs]
        published = []
        try:
            for source, dest, info in pending:
                if os.name == "nt":
                    source.rename(dest)
                else:
                    os.link(source, dest)
                published.append((dest, info))
        except BaseException:
            # A desktop release has four files. Roll back only our own writes.
            for dest, info in reversed(published):
                try:
                    if os.path.samestat(info, dest.lstat()):
                        dest.unlink()
                except FileNotFoundError:
                    pass
            raise


def build_package(source, output, files, audit, prefix, marker_name, marker, verify):
    source, output = base.local(Path(source)), base.local(Path(output))
    require(output.suffix.lower() == ".zip", "请指定全新的 .zip 文件")
    with stage_release(output.parent, [output.name], f"aw-{marker_name.split('_')[0].lower()}-pack-") as stage:
        entries = {name: base.read_source(source, name) for name in files}
        audit(entries)
        entries[marker_name] = marker
        add_manifest(entries)
        archive = stage / output.name
        digest = write_zip(archive, entries, prefix)
        verify(archive, stage, entries, prefix)
    print(f"{prefix} · {len(entries)} 项含标识与清单 · 目录、CRC、解压及字节校验通过")
    print(f"{output.name}  SHA-256  {digest}")
    return digest
