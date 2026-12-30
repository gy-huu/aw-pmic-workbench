#!/usr/bin/env python3
"""Install only the bundled pmic-workbench skill. Python 3.9+, no network access."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time

NAME = "pmic-workbench"
HERE = Path(os.path.realpath(__file__)).parent
SKILL = HERE / "ai-skills" / NAME
TOOLS = HERE / "EDA导出工具"
FILES = {
    "SKILL.md": SKILL / "SKILL.md",
    "references/data_contracts.md": SKILL / "references/data_contracts.md",
    **{"scripts/" + name: TOOLS / name for name in (
        "virtuoso_export.il", "virtuoso_to_aw.py", "spectre_to_aw_csv.py")},
    **{"templates/" + name: TOOLS / "模板" / name for name in (
        "原理图与版图标准模板.geometry.json", "仿真波形标准模板.csv")},
}
MARKER = ".aw-pmic-workbench"
SIGNATURE = b"aw.pmic-workbench.skill.v1\n"
SUBDIRS = ("references", "scripts", "templates")


def absolute(value):
    if not str(value).strip():
        raise ValueError("目标路径不能为空")
    path = Path(value).expanduser()
    # Do not normalize away a link before the component checks.
    if ".." in path.parts or (os.name == "nt" and path.anchor and not path.is_absolute()):
        raise ValueError(f"请使用普通本机路径，避免 ..、设备名或网络路径：{path}")
    # A relative target inherits the working directory's drive and components.
    path = path.absolute()
    if os.name == "nt" and (path.drive.startswith("\\") or any(
            ":" in s or s.endswith((" ", ".")) or Path(s).is_reserved()
            for s in path.parts if s != path.anchor)):
        raise ValueError(f"请使用普通本机路径，避免 ..、设备名或网络路径：{path}")
    # Reject junctions/symlinks in the supplied spelling before resolving
    # SUBST and short-name aliases for the package overlap check.
    directory(path)
    resolved = Path(os.path.realpath(path))
    if os.name == "nt" and resolved.drive.startswith("\\"):
        raise ValueError(f"请使用普通本机路径，避免 ..、设备名或网络路径：{resolved}")
    return resolved


def metadata(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (path.is_symlink() or stat.S_ISLNK(info.st_mode)
            or (hasattr(path, "is_junction") and path.is_junction())):
        raise ValueError(f"拒绝符号链接或重解析点：{path}")
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        # Only IO_REPARSE_TAG_CLOUD through CLOUD_F are valid OneDrive placeholders.
        tag = getattr(info, "st_reparse_tag", 0)
        if (tag & 0xFFFF0FFF) != 0x9000001A:
            raise ValueError(f"拒绝符号链接或重解析点：{path}")
    return info


def directory(path, create=False):
    """Inspect each component in order, including ancestors of missing leaves."""
    for part in (*reversed(path.parents), path):
        info = metadata(part)
        if info is None and create:
            part.mkdir(mode=0o700)
            info = metadata(part)
        if info is None:
            return False
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"需要普通目录：{part}")
    return True


def regular(path):
    directory(path.parent)
    info = metadata(path)
    if info is not None and stat.S_ISDIR(info.st_mode):
        raise ValueError(f"保留非本技能子目录：{path}")
    if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError(f"拒绝硬链接或特殊文件：{path}")
    return info


def read(path):
    info = regular(path)
    if info is None:
        raise ValueError(f"缺少必要文件：{path}")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError(f"文件已变动：{path}")
        return stream.read()


def bytecode_cache(path, *, remove=False):
    """Allow only ordinary .pyc files directly under scripts/__pycache__."""
    if not directory(path):
        return
    entries = list(path.iterdir())
    for entry in entries:
        regular(entry)
        if entry.suffix != ".pyc":
            raise ValueError(f"保留非本技能文件：{entry}")
    if remove:
        for entry in entries:
            if regular(entry):
                entry.unlink()
        path.rmdir()


def inspect(target):
    if not directory(target):
        return "absent"
    # No recursive deletion. Never adopt a foreign directory just by its name.
    entries = list(target.iterdir())
    if not entries:
        return "empty"
    for entry in entries:
        if entry.name in SUBDIRS:
            directory(entry)
            for child in entry.iterdir():
                if entry.name == "scripts" and child.name == "__pycache__":
                    bytecode_cache(child)
                    continue
                regular(child)
                if child.relative_to(target).as_posix() not in FILES:
                    raise ValueError(f"保留非本技能文件：{child}")
        else:
            regular(entry)
            if entry.name not in ("SKILL.md", MARKER):
                raise ValueError(f"保留非本技能文件：{entry}")
    if not regular(target / MARKER) or read(target / MARKER) != SIGNATURE:
        raise ValueError(f"缺少本安装器标记，保留原目录：{target}")
    if not all(regular(target / key) for key in FILES):
        return "incomplete"
    for key, source in FILES.items():
        if sha256(read(target / key)).digest() != sha256(read(source)).digest():
            return "outdated"
    return "installed"


def destinations(args, action):
    if args.target is not None:
        return [("custom", absolute(args.target))]
    if args.workspace is not None:
        return [("workspace", absolute(args.workspace) / ".agents" / "skills")]
    home = absolute(Path.home())
    tools = [("Codex", home / ".codex"), ("Claude", home / ".claude"),
             ("Gemini", home / ".gemini" / "antigravity")]
    cwd = absolute(Path.cwd())
    include_workspace = cwd != HERE or (action == "detect" and os.environ.get("AW_PMIC_SKILL_DIAGNOSE") == "1")
    workspace = ("workspace", cwd / ".agents" / "skills")
    if action != "install":
        return [(name, base / "skills") for name, base in tools] + ([workspace] if include_workspace else [])
    found = [(name, base / "skills") for name, base in tools if directory(base)]
    if not found:
        found = [("Codex", home / ".codex" / "skills")]
    marker = workspace[1] / NAME / MARKER
    if include_workspace and directory(marker.parent) and regular(marker) and read(marker) == SIGNATURE:
        found.append(workspace)
    return found


def _retry_permission(operation, *args):
    """Windows scanners can briefly hold newly written files and directories."""
    if os.name == "nt":
        for delay in (0.05, 0.1, 0.2, 0.4):
            try:
                return operation(*args)
            except PermissionError:
                time.sleep(delay)
    return operation(*args)


def write(path, data):
    directory(path.parent, create=True)
    if regular(path) and read(path) == data:
        return
    staging = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".aw-", delete=False) as tmp:
            staging = Path(tmp.name)
            tmp.write(data)
        regular(path)
        regular(staging)
        staging.replace(path)
    finally:
        if staging and regular(staging):
            _retry_permission(staging.unlink)


def remove_managed(target):
    if read(target / MARKER) != SIGNATURE:
        raise ValueError(f"标记已变动：{target}")
    bytecode_cache(target / "scripts" / "__pycache__", remove=True)
    for name in FILES:
        path = target / name
        if regular(path):
            path.unlink()
    for name in SUBDIRS:
        if directory(target / name):
            (target / name).rmdir()
    if read(target / MARKER) != SIGNATURE:
        raise ValueError(f"标记已变动：{target}")
    (target / MARKER).unlink()
    target.rmdir()


def _cleanup_staging(transaction, staged, backup):
    # A failed first write may have created just the directory. A failed
    # rollback may have left the only copy of the old skill in backup.
    if directory(staged):
        if regular(staged / MARKER):
            remove_managed(staged)
        else:
            staged.rmdir()
    if not directory(backup):
        transaction.rmdir()


def apply(target, action, payload):
    status = inspect(target)
    if action == "uninstall":
        if status in ("installed", "outdated", "incomplete"):
            remove_managed(target)
        return
    if action != "install" or status == "installed":
        return
    directory(target.parent, create=True)
    # Stage the whole skill on the same volume. Never recursively delete the
    # transaction directory: a failed rollback must preserve the old version.
    transaction = Path(tempfile.mkdtemp(dir=target.parent, prefix=".aw-skill-"))
    staged, backup = transaction / "new", transaction / "old"
    try:
        write(staged / MARKER, SIGNATURE)
        for key in FILES:
            write(staged / key, payload[key])
        if inspect(staged) != "installed":
            raise ValueError(f"临时目录校验失败：{staged}")
        if inspect(target) != status:
            raise ValueError(f"目标状态已变化：{target}")
        if status != "absent":
            _retry_permission(target.rename, backup)
        try:
            _retry_permission(staged.rename, target)
            if inspect(target) != "installed":
                raise ValueError(f"安装回读失败：{target}")
        except BaseException:
            if not directory(staged):
                _retry_permission(target.rename, staged)
            if status != "absent":
                _retry_permission(backup.rename, target)
            raise
        if status == "empty":
            backup.rmdir()
        elif status != "absent":
            try:
                inspect(backup)
                remove_managed(backup)
            except (OSError, ValueError) as exc:
                raise ValueError(f"新版已安装，旧版清理失败，请检查：{backup}") from exc
    finally:
        _retry_permission(_cleanup_staging, transaction, staged, backup)


def main():
    parser = argparse.ArgumentParser(description="AW PMIC辅助工作台 V1.0 · 离线 AI 技能安装器",
                                     allow_abbrev=False)
    group = parser.add_mutually_exclusive_group()
    for action in ("detect", "install", "uninstall"):
        group.add_argument("--" + action, dest="action", action="store_const", const=action)
    location = parser.add_mutually_exclusive_group()
    location.add_argument("--workspace", metavar="DIR", help="安装到项目内的 .agents/skills")
    location.add_argument("--target", metavar="SKILLS_ROOT", help="指定技能根目录")
    parser.add_argument("--dry-run", action="store_true", help="仅校验并显示计划")
    parser.add_argument("--json", action="store_true", help="打印 JSON 回执")
    parser.add_argument("--no-pause", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    action = args.action or ("install" if args.dry_run else "detect")
    result = dict(ok=False, action=action, dryRun=args.dry_run, targets=[])
    try:
        regular(Path(__file__).absolute())
        roots = destinations(args, action)
        payload = {name: read(path) for name, path in FILES.items()} if action == "install" else {}
        for tool, root in roots:
            target = root / NAME
            if action != "detect" and (target == SKILL or SKILL in target.parents
                                       or target in HERE.parents or HERE in target.parents or target == HERE):
                raise ValueError(f"目标与发行包源目录重叠：{target}")
            record = dict(tool=tool, path=str(target), rootExists=False, toolExists=False)
            try:
                record["toolExists"] = directory(root.parent)
                record["rootExists"] = directory(root)
                if action != "detect":
                    for ancestor in (root, *root.parents):
                        if metadata(ancestor / "SKILL.md") or metadata(ancestor / MARKER):
                            raise ValueError(f"不能把技能根目录设在另一个技能内部：{ancestor}")
                record["status"] = inspect(target)
            except ValueError as exc:
                if action != "detect":
                    raise
                record.update(status="conflict", detail=str(exc))
            result["targets"].append(record)
        if not args.dry_run and action != "detect":
            for record in result["targets"]:
                target = Path(record["path"])
                if inspect(target) != record["status"]:
                    raise ValueError(f"目标状态已变化：{target}")
                apply(target, action, payload)
                record["status"] = inspect(target)
        result["ok"] = True
    except (OSError, ValueError, RuntimeError) as exc:
        result["error"] = str(exc)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("pmic-workbench", action, "· 仅预演" if args.dry_run else "")
        for record in result["targets"]:
            label = "outdated（可升级）" if record["status"] == "outdated" else record["status"]
            print(record["tool"], label, record["path"])
            if "detail" in record:
                print("  ", record["detail"])
        if not result["ok"]:
            print(result["error"], file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
