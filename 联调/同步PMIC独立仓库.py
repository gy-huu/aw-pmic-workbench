"""从静止的本地源码树导出独立 PMIC 仓库，或通过 GitHub CLI 同步指定分支。

py -B -X utf8 联调/同步PMIC独立仓库.py --source . --export-only --dest ../pmic
py -B -X utf8 联调/同步PMIC独立仓库.py --source . --sync --dry-run --json
同步会以完整清单替换分支内容，清单外文件将从该分支移除。
"""

import argparse
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time


def helper(filename):
    # Only the reviewed tools beside this script are trusted, never --source.
    path = Path(__file__).resolve().with_name(filename)
    info = path.lstat()
    if not (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve() == path
        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"打包工具必须是同目录普通文件 {filename}")
    spec = spec_from_file_location("aw_pmic_" + path.stem, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pmic = helper("生成PMIC包.py")
release = pmic.release
base = release.base

DEFAULT_REPO = "gy-huu/aw-pmic-workbench"
DEFAULT_BRANCH = "main"
RELEASE_PREFIX = "v1.0-"
DESCRIPTION = "AW PMIC辅助工作台 V1.0 · 面向电源管理芯片（Buck/Boost/LDO/多轨 PMIC）研发的原生 Windows x64 桌面辅助工作台"
LAUNCHER_FILES = (
    "桌面启动器/AiSkillInstallerGui.cs", "桌面启动器/PmicLauncher.cs", "桌面启动器/PmicSetup.cs",
    "桌面启动器/PmicUninstaller.cs", "桌面启动器/build_icon.py",
)
BUILDER_FILES = (
    "联调/release_common.py", "联调/生成PMIC包.py", "联调/生成PMIC桌面软件.py",
    "联调/生成核心包.py", "联调/生成试用包.py",
)
EXPECTED_FILES = frozenset((
    *pmic.FILES, "PMIC_ONLY", *LAUNCHER_FILES, *BUILDER_FILES, ".gitattributes", ".gitignore", "README.md",
))
FORBIDDEN_DIRS = ("部门协作", "工程接口", "研究", "审核", "桌面入口", "engine")
FORBIDDEN_SUFFIXES = (
    ".sqlite", ".sqlite3", ".db", ".wal", ".dpapi", ".pfx", ".pem", ".key", ".exe", ".dll", ".zip", ".pdb",
)
LEAK = re.compile(
    rb"sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    rb"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    rb"|(?i:c:\\users\\|/users/|qianhua|gyu38236)"
)


def git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


def tree_manifest_digest(entries: dict[str, bytes]) -> str:
    # Use exactly the UTF-8 SHA256SUMS format of release_common.add_manifest.
    manifest = "".join(f"{base.sha(entries[name])}  {name}\n" for name in sorted(entries))
    return base.sha(manifest.encode("utf-8"))


def render_standalone_gitattributes() -> bytes:
    return b"""* text=auto eol=lf
*.cmd text eol=crlf
*.bat text eol=crlf
*.cs text eol=crlf
*.ico binary
"""


def render_standalone_gitignore() -> bytes:
    return b"""*.sqlite*
*.db
*.db-*
*.wal
*.dpapi
*.key
*.pem
*.pfx
*.env*
*.exe
*.zip
*.dll
*.pdb
*.pyc
*.pyo
__pycache__/
runtime/
*.psf
*.raw
*.gds*
*.oa
*.scs
*.cdl
*.sp
*.vams
*.lic
*.log
*.bak
.vscode/
node_modules/
"""


def render_standalone_readme() -> bytes:
    return r"""# AW PMIC辅助工作台 V1.0

面向电源管理芯片（Buck / Boost / LDO / 多轨 PMIC）全流程研发的原生 Windows x64 桌面辅助工作台。

## 获取与安装（GitHub Releases）

从 [GitHub Releases](https://github.com/gy-huu/aw-pmic-workbench/releases/latest) 下载最新版。
`<tag>` 是构建标签。请将下载文件的 SHA-256 与同版 `SHA256-*.txt` 核对。

| 发行件 | 使用方法 |
| --- | --- |
| `AW-PMIC-Workbench-1.0-Setup-<tag>.exe` | 双击单文件原生安装器，完成后从桌面打开工作台。 |
| `AW-PMIC-Workbench-1.0-Portable-<tag>.zip` | 免安装便携包。完整解压后双击 `PMIC辅助工作台.exe`。 |

两版均内置独立 Python 3.12 和 `pypdf`，启动时不弹出命令行黑框。默认仅监听本机 `127.0.0.1:18746`。
升级时 100% 保留 `%LOCALAPPDATA%\AW-PMIC-Workbench` 下的用户 SQLite 数据。升级前请从托盘彻底退出后台服务。

## 6+1 芯片研发生命周期工作区

| 工作区 | 工程师在这里做什么 |
| --- | --- |
| 主控台 | 查看芯片模块覆盖情况、待办和变更影响，回查每轮交付。 |
| 目标与规格 | 从规格书提炼目标，核对工况、定量指标和待拍板问题。 |
| 项目架构 | 对照应用原理图和芯片内部框图，划分模块边界并保留架构版次。 |
| 图纸与验证 | 对照图纸基线、仿真波形与验证记录，标记仍需复核的工况。 |
| AI 作业 | 预览派工材料，追问、退回或复核交付，回查步骤轨迹。 |
| 知识库 | 分开管理项目经验、本人知识与历史结项存档。 |
| 按需团队协同 | 个人项目默认隐藏。邀请同事后，在内网分配职责并审核团队知识提案。 |

## 工程边界与本地安全隔离

- `localSource` 原始工程路径仅留本机，不外发。Virtuoso/Spectre 只读转换工具链将结果导出到新文件，保留原始设计、网表和仿真数据。
- `M001` 等本人跨项目知识只在本机离线查重。派工预览前逐条勾选「手动随包带入」，仅授权本轮所选 AI 模型使用。
- `K001` 等项目模块经验先存待核草稿。工程师核实来源、版次和适用工况，经冲突核验后再显式启用。
- 全局模型技能库支持原生 `SKILL.md`，按岗位授权调用。AI 交付须由工程师复核和签核。

## 从源码运行与离线构建桌面安装包

在仓库根目录双击 `打开PMIC辅助工作台.cmd`，或运行以下命令。

```powershell
py -B -X utf8 launch.py pmic
```

离线构建需要 Windows x64、64 位 Python 3.12、基础环境中的 `pypdf` 和 .NET Framework 64 位 C# 编译器。
构建会在相邻的 `dist` 目录生成安装器、便携包和两份 SHA-256 校验文件。

```powershell
py -B -X utf8 联调/生成PMIC桌面软件.py --source . --out-dir ../dist
```

安装外部客户端 AI 技能时，请在安装版或便携版根目录双击 `安装AI技能.exe`，或运行 `runtime\python.exe 安装AI技能.py --install`。

## 核心文档导航

- [离线工程师使用指南](工程师使用指南.html)
- [Markdown 版使用指南](docs/PMIC工程师使用指南.md)
- [AI 接入与协作指南](AI接入与协作指南.md)
- [Virtuoso/Spectre 只读导出工具](EDA导出工具/README.md)
- [pmic-workbench AI 技能说明](ai-skills/pmic-workbench/SKILL.md)
- [模型运行配置说明](docs/模型运行配置.md)
""".encode("utf-8")


def audit_clean_tree(entries: dict[str, bytes]) -> None:
    if len(entries) != 80 or set(entries) != EXPECTED_FILES:
        raise ValueError("独立仓库必须与指定的 80 个文件完全一致")
    if len({name.casefold() for name in entries}) != len(entries):
        raise ValueError("文件路径大小写冲突")
    for name, data in entries.items():
        lower = name.casefold()
        if lower.partition("/")[0] in FORBIDDEN_DIRS or lower.endswith(FORBIDDEN_SUFFIXES):
            raise ValueError(f"禁止发布该路径 {name}")
        if not isinstance(data, bytes) or not data:
            raise ValueError(f"文件内容为空或格式异常 {name}")
        if name == "员工工作台/core_store.py":
            # This single literal is the application's path redaction rule.
            # Match the full line once, never a host path or another occurrence.
            rule = b'    roots = ("/home/", "/users/", "/root/", "/tmp/", "/mnt/", "/var/", "/etc/", "/opt/")'
            data = data.replace(b"\r\n", b"\n").replace(b"\n" + rule + b"\n", b"\n", 1)
        if LEAK.search(data):
            raise ValueError(f"疑似含有密钥或个人主机信息 {name}")


def build_clean_entries(source: Path) -> dict[str, bytes]:
    source = base.local(Path(source))
    entries = {name: base.read_source(source, name) for name in pmic.FILES}
    pmic.audit(entries)
    entries["PMIC_ONLY"] = pmic.MARKER
    for name in (*LAUNCHER_FILES, *BUILDER_FILES):
        entries[name] = base.read_source(source, name)
    entries[".gitattributes"] = render_standalone_gitattributes()
    entries[".gitignore"] = render_standalone_gitignore()
    entries["README.md"] = render_standalone_readme()
    audit_clean_tree(entries)
    return {name: entries[name] for name in sorted(entries)}


def _directory(path, *, create=False):
    path = base.local(Path(path))
    for folder in (*reversed(path.parents), path):
        if create and not os.path.lexists(folder):
            folder.mkdir()
        base.checked(folder)
    return base.local(path.resolve(strict=True))


def _walk_destination(folder):
    """Inspect the whole tree before deleting anything. Never descend through links."""
    for path in folder.iterdir():
        info = path.lstat()
        if path.name.casefold() == ".git":
            raise ValueError("拒绝清理包含 .git 的仓库")
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"拒绝清理重定向路径 {path}")
        if stat.S_ISDIR(info.st_mode):
            yield from _walk_destination(path)
        elif not stat.S_ISREG(info.st_mode):
            raise ValueError(f"拒绝清理链接或特殊文件 {path}")
        yield path, info


def export_tree(source: Path, dest: Path, *, clean_dest: bool = False) -> dict:
    source = _directory(source)
    dest = base.local(Path(dest))
    for folder in (*reversed(dest.parents), dest):
        if os.path.lexists(folder):
            base.checked(folder)
    dest = dest.resolve()
    if (dest == dest.parent or dest.is_relative_to(source) or source.is_relative_to(dest)
            or any(p.casefold() == ".git" for p in dest.parts)):
        raise ValueError("目标目录不能是卷根目录、与源目录重叠或位于 .git 内")
    if dest.exists() and any(dest.iterdir()):
        if os.path.lexists(dest / ".git"):
            raise ValueError("拒绝清理包含 .git 的仓库")
        if not clean_dest:
            raise FileExistsError("目标目录非空，需显式传入 --clean-dest")

    entries = build_clean_entries(source)
    dest = _directory(dest, create=True)
    if clean_dest:
        for path, info in list(_walk_destination(dest)):
            base.directories(path.parent)
            if not os.path.samestat(info, path.lstat()):
                raise ValueError(f"清理前目标发生变化 {path}")
            if stat.S_ISDIR(info.st_mode):
                path.rmdir()
            else:
                path.unlink()
    for name, data in entries.items():
        path = dest / name
        _directory(path.parent, create=True)
        with path.open("xb") as stream:
            stream.write(data)
    actual = {p.relative_to(dest).as_posix() for p, info in _walk_destination(dest)
              if stat.S_ISREG(info.st_mode)}
    if actual != set(entries):
        raise ValueError("导出目录回读清单不符")
    for name, data in entries.items():
        path = dest / name
        base.checked(path, directory=False)
        if base.sha(path.read_bytes()) != base.sha(data):
            raise ValueError(f"导出文件回读 SHA-256 不符 {name}")
    return {"fileCount": len(entries), "dest": str(dest), "treeDigest": tree_manifest_digest(entries)}


def resolve_gh_cli(explicit=None) -> Path:
    bundled = Path.home() / ".gemini/config/plugins/github/skills/github/scripts/gh.cmd"
    for candidate in (explicit, os.environ.get("GH_CLI"), bundled):
        if candidate and Path(candidate).is_file():
            return Path(candidate).resolve()
    installed = shutil.which("gh")
    if installed and Path(installed).is_file():
        return Path(installed).resolve()
    raise FileNotFoundError("未找到 GitHub CLI，请传入 --gh 或设置 GH_CLI")


def _redact(text):
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        token = os.environ.get(key)
        if token:
            text = text.replace(token, "***")
    return re.sub(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_-]+", "***", text, flags=re.I)


def _safe_ascii(text):
    return text.isascii() and text.isprintable()


_BATCH_META = re.compile(r'[&|<>^%!"()]')


def runner(gh_bin: Path, args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess:
    # Batch wrappers may parse %* twice. Keep user content in UTF-8 JSON files.
    batch = gh_bin.suffix.lower() in (".cmd", ".bat")
    if any(not _safe_ascii(arg) for arg in args):
        raise ValueError("gh 命令参数必须是可打印 ASCII")
    if batch and any(_BATCH_META.search(arg) for arg in args):
        raise ValueError("gh 批处理参数含有不安全字符")
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
    return subprocess.run([str(gh_bin), *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, encoding="utf-8", errors="replace", timeout=300)


def _staging_directory():
    return tempfile.TemporaryDirectory(prefix="aw-pmic-gh-")


def _validate_tag(tag):
    if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tag):
        raise ValueError("tag 应为 1 至 64 个安全的文件名字符")
    return tag


def _stage_artifact(src, dest):
    # Desktop packages exceed the source reader's 8 MB limit. Stream and hash
    # exactly the bytes staged for upload, while enforcing a separate 200 MiB cap.
    info = src.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not 0 < info.st_size <= 200 * 1024 * 1024):
        raise ValueError(f"发行件必须为非空且不超过 200 MiB 的普通文件 {src.name}")
    digest = hashlib.sha256()
    with src.open("rb") as stream, dest.open("xb") as out:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError(f"读取时发行件发生变化 {src.name}")
        while chunk := stream.read(1024 * 1024):
            if out.tell() + len(chunk) > info.st_size:
                raise ValueError(f"发行件长度发生变化 {src.name}")
            digest.update(chunk)
            out.write(chunk)
        if out.tell() != info.st_size:
            raise ValueError(f"发行件长度发生变化 {src.name}")
    return digest.hexdigest()


def collect_release_artifacts(artifacts_dir: Path, tag: str, stage_dir: Path) -> list[dict]:
    _validate_tag(tag)
    artifacts_dir = _directory(artifacts_dir)
    stage_dir = base.local(Path(stage_dir))
    _directory(stage_dir, create=True)
    packages, checksums = [], []
    product = pmic.PREFIX.rstrip("/")
    for kind, suffix in (("Setup", ".exe"), ("Portable", ".zip")):
        stem = f"{product}-{kind}-{tag}"
        name = stem + suffix
        target = stage_dir / name
        digest = _stage_artifact(artifacts_dir / name, target)
        checksum = f"SHA256-{stem}.txt"
        if os.path.lexists(artifacts_dir / checksum):
            original = base.read_source(artifacts_dir, checksum)
            match = re.match(rb"([0-9a-fA-F]{64})(?![0-9a-fA-F])", original)
            if not match or match[1].decode("ascii").lower() != digest:
                raise ValueError(f"发行件 SHA-256 校验不符 {name}")
        data = f"{digest}  {name}\n".encode("ascii")
        with (stage_dir / checksum).open("xb") as stream:
            stream.write(data)
        packages.append(dict(name=name, path=target, sha256=digest, size=target.stat().st_size))
        checksums.append(dict(name=checksum, path=stage_dir / checksum, sha256=base.sha(data), size=len(data)))
    return packages + checksums


_NOT_FOUND = r"\b404\b|\bnot found\b"
_EMPTY_REPO = _NOT_FOUND + r"|\b409\b|git repository is empty"
_MISSING_REF = _NOT_FOUND + r"|\b422\b"
_TRANSIENT_ERROR = re.compile(
    r"\bHTTP 50[234]\b|backend error:\s*eof|\beof\b|tls handshake timeout|connection reset|timed? out|temporary failure",
    re.I,
)
_RETRY_DELAYS = (0.6, 1.2, 2.4, 4.0)


def _text(output):
    return output.decode("utf-8", "replace") if isinstance(output, bytes) else output or ""


class _GitHub:
    """Keep GitHub argv ASCII-only. All request bodies stay in the private stage."""

    def __init__(self, gh_bin, stage, custom_runner):
        self.gh_bin = gh_bin
        self.stage = stage
        self.run = runner if custom_runner is None else custom_runner
        self.parallel = custom_runner is None

    def command(self, args, *, cwd=None, missing=None):
        for delay in (*_RETRY_DELAYS, None):
            try:
                result = self.run(self.gh_bin, args, cwd=cwd)
            except (OSError, subprocess.SubprocessError) as exc:
                if delay is None or not isinstance(exc, subprocess.TimeoutExpired):
                    raise RuntimeError(_redact(str(exc))) from None
            else:
                out = _text(result.stdout)
                if not result.returncode:
                    return out
                error = _redact(f"{_text(result.stderr)}\n{out}".strip())
                if missing and re.search(missing, error, re.I):
                    return None
                if delay is None or not _TRANSIENT_ERROR.search(error):
                    raise RuntimeError(f"gh 退出码 {result.returncode}，{error[:1000]}")
            time.sleep(delay)

    def api(self, endpoint, *, method="GET", body=None, filename="request", missing=None):
        args = ["api", endpoint]
        if body is not None:
            path = self.stage / f"{filename}.json"
            path.write_bytes(json.dumps(body, ensure_ascii=False).encode("utf-8"))
            args = ["api", "-X", method, endpoint, "--input", path.name]
        output = self.command(args, cwd=self.stage, missing=missing)
        if output is None:
            return None
        data = json.loads(output)
        if not isinstance(data, dict):
            raise ValueError("GitHub API 返回的数据格式异常")
        return data


def _ensure_repo(gh, repo, allow_public):
    endpoint = f"repos/{repo}"
    info = gh.api(endpoint, missing=_NOT_FOUND)
    if info is None:
        owner, name = repo.split("/")
        login = gh.api("user")["login"]
        create = "user/repos" if owner.lower() == login.lower() else f"orgs/{owner}/repos"
        gh.api(create, method="POST", filename="create", body={
            "name": name, "private": not bool(allow_public), "description": DESCRIPTION, "auto_init": True,
        })
        info = gh.api(endpoint)
    if not info.get("private") and not allow_public:
        raise ValueError(f"仓库 {repo} 为公开状态，默认拒绝推送；如确需公开请显式传入 --allow-public")
    return info


def _remote_state(gh, repo, branch):
    root = f"repos/{repo}"
    ref = gh.api(f"{root}/git/ref/heads/{branch}", missing=_EMPTY_REPO)
    if ref is None:
        gh.api(f"{root}/contents/PMIC_ONLY", method="PUT", filename="boot", body={
            "message": "chore: initialize repository", "branch": branch,
            "content": b64encode(pmic.MARKER).decode("ascii"),
        })
        return True, None, {}

    parent = ref["object"]["sha"]
    commit = gh.api(f"{root}/git/commits/{parent}")
    tree = gh.api(f"{root}/git/trees/{commit['tree']['sha']}?recursive=1")
    # A partial tree is never evidence of a disposable initial commit.
    if tree.get("truncated"):
        return False, parent, {}
    blobs = [item for item in tree["tree"] if item.get("type") == "blob"]
    if not commit.get("parents") and {item["path"] for item in blobs} <= {"README.md", "PMIC_ONLY"}:
        return True, parent, {}
    return False, parent, {item["path"]: (item["mode"], item["sha"]) for item in blobs}


def _sync_tree(gh, repo, branch, tag, entries, message):
    root = f"repos/{repo}/git"
    initial, parent, remote = _remote_state(gh, repo, branch)
    desired = {name: ("100644", git_blob_sha1(data)) for name, data in entries.items()}
    changed = sorted(name for name in desired.keys() | remote.keys() if desired.get(name) != remote.get(name))
    if not initial and not changed:
        return parent, False, changed, 0

    uploads = [name for name, (_, sha) in sorted(desired.items())
               if initial or remote.get(name, (None, None))[1] != sha]

    def upload(item):
        index, name = item
        blob = gh.api(f"{root}/blobs", method="POST", filename=f"blob-{index}", body={
            "content": b64encode(entries[name]).decode("ascii"), "encoding": "base64",
        })
        if blob.get("sha") != desired[name][1]:
            raise ValueError(f"GitHub blob SHA-1 回读不符 {name}")

    if gh.parallel:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(upload, enumerate(uploads)))
    else:
        for item in enumerate(uploads):
            upload(item)

    # Omit base_tree deliberately: removed and unknown files must not survive.
    tree = gh.api(f"{root}/trees", method="POST", filename="tree", body={
        "tree": [{"path": name, "mode": mode, "type": "blob", "sha": sha}
                 for name, (mode, sha) in sorted(desired.items())],
    })
    commit = gh.api(f"{root}/commits", method="POST", filename="commit", body={
        "message": message or f"chore(pmic): sync AW PMIC Workbench V1.0 (@{tag})",
        "tree": tree["sha"], "parents": [] if initial else [parent],
    })
    sha = commit["sha"]
    updated = gh.api(f"{root}/refs/heads/{branch}", method="PATCH", filename="ref",
                     body={"sha": sha, "force": bool(initial)}, missing=_MISSING_REF)
    if updated is None:
        gh.api(f"{root}/refs", method="POST", filename="create_ref",
               body={"ref": f"refs/heads/{branch}", "sha": sha})
    return sha, True, changed, len(uploads)


def _release_notes(tag, branch, commit_sha, assets):
    rows = [
        f"源码版本 `@{tag}` · 分支 `{branch}` · 提交 `{commit_sha}`",
        "", "| Windows x64 发行件 | SHA-256 |", "| --- | --- |",
    ]
    for asset in assets:
        if asset["name"].endswith((".exe", ".zip")):
            rows.append(f"| `{asset['name']}` | `{asset['sha256']}` |")
    rows.extend(["", r"升级前请先退出托盘服务。升级时 100% 保留 `%LOCALAPPDATA%\AW-PMIC-Workbench` 下的用户 SQLite 数据库。", ""])
    return "\n".join(rows)


def _asset_matches(remote, asset):
    return (remote.get("size") == asset["size"]
            and (not remote.get("digest") or remote["digest"] == f"sha256:{asset['sha256']}"))


def _sync_release(gh, repo, release_tag, tag, branch, commit_sha, assets):
    root = f"repos/{repo}/releases"
    endpoint = f"{root}/tags/{release_tag}"
    rel = gh.api(endpoint, missing=_NOT_FOUND)
    body = {"name": f"AW PMIC辅助工作台 V1.0 ({tag})", "body": _release_notes(tag, branch, commit_sha, assets)}
    if rel is None:
        body.update(tag_name=release_tag, target_commitish=commit_sha, draft=False, prerelease=False)
        rel = gh.api(root, method="POST", filename="rel", body=body)
    else:
        rel.update(gh.api(f"{root}/{rel['id']}", method="PATCH", filename="rel", body=body))
    existing = {item["name"]: item for item in rel.get("assets", [])}
    for asset in assets:
        name = asset["name"]
        if not _asset_matches(existing.get(name, {}), asset):
            gh.command(["release", "upload", release_tag, name, "-R", repo, "--clobber"], cwd=gh.stage)
    confirmed = gh.api(endpoint)
    published = {item["name"]: item for item in confirmed.get("assets", [])}
    if missing := {a["name"] for a in assets} - published.keys():
        raise ValueError("GitHub Release 缺少发行件 " + ", ".join(sorted(missing)))
    for asset in assets:
        item = published[asset["name"]]
        if "size" in item and not _asset_matches(item, asset):
            raise ValueError(f"GitHub Release 发行件校验不符 {asset['name']}")
    return confirmed["html_url"]


def sync_github(source: Path, *, repo=DEFAULT_REPO, branch=DEFAULT_BRANCH, tag=None, artifacts_dir=None,
                no_release=False, allow_public=False, gh_path=None, dry_run=False, message=None,
                runner=None) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("repo 应为 owner/name")
    if (not re.fullmatch(r"[A-Za-z0-9_./-]+", branch) or ".." in branch
            or branch.startswith("/") or branch.endswith("/")):
        raise ValueError("无效的分支名称")
    source = _directory(source)
    if tag is None:
        git = subprocess.run(["git", "-C", str(source), "rev-parse", "--short", "HEAD"],
                             capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        if git.returncode:
            raise ValueError("无法读取 Git 版本，请显式传入 --tag")
        tag = git.stdout.strip()
    _validate_tag(tag)
    entries = build_clean_entries(source)
    release_tag = f"{RELEASE_PREFIX}{tag}" if artifacts_dir is not None and not no_release else None
    summary = dict(dryRun=dry_run, repo=repo, branch=branch, tag=tag, fileCount=len(entries),
                   treeDigest=tree_manifest_digest(entries), releaseTag=release_tag, assets=[])
    if dry_run and not release_tag:
        return summary
    with _staging_directory() as folder:
        stage = Path(folder)
        assets = collect_release_artifacts(Path(artifacts_dir), tag, stage) if release_tag else []
        summary["assets"] = [{k: a[k] for k in ("name", "sha256", "size")} for a in assets]
        if dry_run:
            return summary

        gh = _GitHub(resolve_gh_cli(gh_path), stage, runner)
        info = _ensure_repo(gh, repo, allow_public)
        sha, changed, files, count = _sync_tree(gh, repo, branch, tag, entries, message)
        release_url = _sync_release(gh, repo, release_tag, tag, branch, sha, assets) if release_tag else None
        summary.update(url=info.get("html_url") or f"https://github.com/{repo}", isPrivate=bool(info.get("private")),
                       commitSha=sha, treeChanged=changed, changedFiles=files, uploadedBlobs=count,
                       releaseUrl=release_url)
        return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=Path("."), help="可信的本地源码根目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export-only", action="store_true", help="仅将审计后的文件写入本地目录")
    mode.add_argument("--sync", action="store_true", help="同步完整独立仓库树")
    parser.add_argument("--dest", type=Path, help="独立导出目录")
    parser.add_argument("--clean-dest", action="store_true", help="允许先清空导出目录，拒绝含 .git 的目录")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    parser.add_argument("--tag", help="源码构建标签，默认读取 Git 短提交号")
    parser.add_argument("--artifacts-dir", type=Path, help="同步此目录内同标签的安装器和便携包")
    parser.add_argument("--no-release", action="store_true", help="不发布发行件")
    parser.add_argument("--allow-public", action="store_true", help="允许推送到公开仓库，新建仓库时设为公开")
    parser.add_argument("--gh", type=Path, help="GitHub CLI 路径")
    parser.add_argument("--message", help="自定义提交说明")
    parser.add_argument("--dry-run", action="store_true", help="仅做本地同步预检，不调用 GitHub CLI")
    parser.add_argument("--json", action="store_true", help="输出 JSON 摘要")
    args = parser.parse_args()
    if args.export_only:
        if args.dest is None or args.dry_run:
            parser.error("--export-only 需要 --dest，不能与 --dry-run 同用")
    elif not (args.sync or args.dry_run) or args.dest is not None or args.clean_dest:
        parser.error("请选择 --export-only --dest 目录、--sync 或 --dry-run")
    try:
        if args.export_only:
            result = export_tree(args.source, args.dest, clean_dest=args.clean_dest)
        else:
            result = sync_github(
                args.source, repo=args.repo, branch=args.branch, tag=args.tag, artifacts_dir=args.artifacts_dir,
                no_release=args.no_release, allow_public=args.allow_public, gh_path=args.gh,
                dry_run=args.dry_run, message=args.message,
            )
    except (OSError, ValueError, SyntaxError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        parser.error(_redact(str(exc)))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        target = result.get("dest") or f"{result['repo']} @ {result['branch']}"
        print(f"{target} · {result['fileCount']} 个文件 · SHA-256 {result['treeDigest']}")
        if result.get("dryRun"):
            print("本地预检通过，未调用 GitHub CLI")
        if "commitSha" in result:
            print(f"{result['url']} · {result['commitSha']} · 上传 {result['uploadedBlobs']} 个 blob")
        if result.get("releaseUrl"):
            print(result["releaseUrl"])


if __name__ == "__main__":
    main()
