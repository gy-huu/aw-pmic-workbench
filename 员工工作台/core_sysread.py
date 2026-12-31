"""Read-only local engineering files. The model receives aliases, never absolute paths."""

from collections import Counter
from hashlib import sha256
import io
import itertools
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import time
import unicodedata

import runner

MAX_BATCH = 24_000
MAX_TOTAL = 64_000
MAX_FILES = 8
MAX_LIST = 300
MAX_SEARCH = 500
MAX_HITS = 40
MAX_FILE_BYTES = 16 * 1024 * 1024
_SCAN_BYTES = 256 * 1024 * 1024
_SCAN_ENTRIES = 20_000
_DRIVE_REMOTE = 4
_EXTENSIONS = frozenset(
    (
        ".md .txt .json .csv .tsv .yaml .yml .toml .ini .cfg .py .js .mjs .cjs .ts .html .css .xml .svg "
        ".c .h .cpp .hpp .v .vh .sv .svh .vhd .vhdl .va .vams .scs .sp .spi .spice .cir .net .cdl .il "
        ".ocn .tcl .sdc .upf .cpf .lef .def .lib .rpt .log .sh .bat .cmd .ps1"
    ).split()
)
_BLOCKED = {
    ".ssh",
    ".gnupg",
    ".aws",
    ".codex",
    ".gemini",
    ".git",
    "node_modules",
    ".venv",
    "appdata",
    "windows",
    "programdata",
    "system volume information",
    "$recycle.bin",
    ".azure",
    ".kube",
    ".config",
    ".docker",
    ".npm",
    ".gcloud",
    ".netrc",
    "aw-design-core",
    "aw-pmic-workbench",
    "aw-workers",
}
_NAME = re.compile(
    r"(?i)^\.env|secret|credential|password|(?:^|[-_.])(?:token|auth|cookies?|id_rsa|id_ed25519)(?:[-_.]|$)"
    r"|\.sqlite|\.(?:pem|key|p12|pfx|dpapi)(?:\.|$)|^program files|^progra~\d|^model_routing\.json$"
    r"|\.source\.json$"
)
_CREDENTIAL = re.compile(
    r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?<![a-z0-9])(?:github_pat_|gh[pousr]_|xox[baprs]-)[A-Z0-9_-]+"
    r"|(?<![a-z0-9_-])sk-(?:proj-)?[A-Za-z0-9_-]{12,}"
    r"|AW12@[0-9.]+:\d+/R-[a-f0-9]{32}/[a-f0-9]{32}"
    r"|AIza[A-Za-z0-9_-]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16}|\bbearer\s+[A-Za-z0-9._~+/-]+"
    r"|(?:(?:api|secret|private)[-_ ]?key|(?:api|access|refresh|auth|id|session|client|private|bearer|secret)[-_ ]?token"
    r"|(?:client|api|app|jwt|webhook)[-_ ]?secret|authorization|password|passwd"
    r"""|密钥|口令|密码|访问令牌)["']?\s*[:：=]\s*["']?\S+"""
    r"|\b[a-z][a-z0-9+.-]{0,31}://[^/\s:@]{1,256}:[^/\s@]{1,1024}@|/entry#[DM]\.|awdesk_[0-9]+\s*="
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}"
)
_QUOTED = re.compile(r"""(?i)\b(?:token|secret)["']?\s*[:=]\s*(["'])([^\s"']{16,})\1""")
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_DENIED = "只允许本轮授权目录中的普通工程文本。已拒绝越界、重定向、凭据、二进制或不可读文件。"
_INVALID = "目录不可用。请选择本机工程子目录，避开用户根、系统、应用数据、敏感目录和链接。"


class _ScanLimit(Exception):
    """The next opened file would exceed the shared search budget."""


def _check_active(stop, deadline):
    if stop is not None and stop.is_set():
        raise RuntimeError("任务已停止。")
    if deadline is not None and time.monotonic() >= deadline:
        raise RuntimeError("工程文件扫描达到执行时限。")


def _require(ok, message=_DENIED):
    if not ok:
        raise ValueError(message)


def normalized_for_scan(text):
    """Only for disclosure checks. Keep source text and byte receipts unchanged."""
    return unicodedata.normalize("NFKC", _ZERO_WIDTH.sub("", text))


def _part(name):
    return bool(
        name
        and name not in (".", "..")
        and len(name) <= 255
        and not name.endswith((" ", "."))
        and not re.search(r'[\x00-\x1f<>:"/\\|?*]', name)
        and name.casefold() not in _BLOCKED
        and not _NAME.search(name)
        and not _BAD.search(name)
        and not _CREDENTIAL.search(normalized_for_scan(name))
        and not PureWindowsPath(name).is_reserved()
    )


def relative(value):
    _require(type(value) is str and 0 < len(value) <= 1024)
    parts = value.replace("\\", "/").split("/")
    _require(all(_part(p) for p in parts) and Path(parts[-1]).suffix.lower() in _EXTENSIONS)
    return "/".join(parts)


def _drive_type(path):
    if os.name != "nt":
        return None
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(path.anchor)


def _allowed_link_count(path, info):
    # Some SMB servers report zero links for an ordinary file.
    return info.st_nlink == 1 or (info.st_nlink == 0 and _drive_type(path) == _DRIVE_REMOTE)


def _checked(path, *, file=False):
    """Walk from the volume for each use, including when a parent changed after preview."""
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        kind = stat.S_ISREG if file and path == item else stat.S_ISDIR
        _require(kind(info.st_mode) and not runner._is_disallowed_reparse(item, info))
    try:
        resolved = path.resolve(strict=True)
        if resolved != path:
            # A mapped drive may resolve to UNC. Only the drive prefix may change.
            _require(_drive_type(path) == _DRIVE_REMOTE)
            _require(resolved == Path(path.anchor).resolve(strict=True) / path.relative_to(path.anchor))
    except RuntimeError:  # Python 3.12 reports symlink loops as RuntimeError.
        raise ValueError(_DENIED) from None
    return info


def _root(value, protected):
    _require(type(value) is str and 0 < len(value) <= 2048 and value == value.strip())
    _require(not value.startswith(("\\\\", "//")) and ".." not in re.split(r"[\\/]", value))
    path = Path(value)
    _require(path.is_absolute() and path.parent != path and all(_part(p) for p in path.parts[1:]))
    if os.name == "nt":
        _require(re.fullmatch(r"[a-zA-Z]:", path.drive))
        _require(_drive_type(path) in (2, 3, _DRIVE_REMOTE, 6))
        _require(
            not (len(path.parts) <= 3 and path.parts[1].casefold() in ("users", "documents and settings"))
        )
    home = Path.home()
    _require(path != home and path not in home.parents)
    forbidden = [Path(p) for p in protected]
    forbidden.extend(
        Path(os.environ[v])
        for v in (
            "SystemRoot",
            "WINDIR",
            "ProgramFiles",
            "ProgramFiles(x86)",
            "ProgramW6432",
            "ProgramData",
            "LOCALAPPDATA",
            "APPDATA",
        )
        if os.environ.get(v)
    )
    if os.name != "nt":
        forbidden.extend(
            Path(p) for p in ("/etc", "/proc", "/sys", "/dev", "/bin", "/usr", "/var", "/boot")
        )
    for denied in forbidden:
        _require(not path.is_relative_to(denied) and not denied.is_relative_to(path))
    info = _checked(path)
    return path, f"{info.st_dev}:{info.st_ino}"


def _file(root, name, *, limits=None, stop=None, deadline=None):
    _check_active(stop, deadline)
    path = root / relative(name)
    info = _checked(path, file=True)
    _require(
        path.is_relative_to(root) and _allowed_link_count(path, info) and info.st_size <= MAX_FILE_BYTES
    )
    with path.open("rb", buffering=0) as stream:
        # Match the opened handle to the checked object before reading any bytes.
        before = os.fstat(stream.fileno())
        _require(os.path.samestat(before, info) and _allowed_link_count(path, before))
        _require(os.path.samestat(before, _checked(path, file=True)))
        _check_active(stop, deadline)
        _require(before.st_size <= MAX_FILE_BYTES)
        if limits is not None:
            # Directory entries can be stale. Charge the handle before reading,
            # even when the content will later be rejected by the filters.
            if before.st_size > limits["bytes"]:
                raise _ScanLimit
            limits["bytes"] -= before.st_size
        data = bytearray()
        while len(data) < before.st_size:
            _check_active(stop, deadline)
            chunk = stream.read(min(256 * 1024, before.st_size - len(data)))
            _require(chunk)
            data.extend(chunk)
        after = os.fstat(stream.fileno())
        _require(
            len(data) == before.st_size == after.st_size <= MAX_FILE_BYTES
            and after.st_mtime_ns == before.st_mtime_ns
            and _allowed_link_count(path, after)
        )
    _check_active(stop, deadline)
    _require(b"\0" not in data)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    _check_active(stop, deadline)
    scan = normalized_for_scan(text)
    _require(not _BAD.search(text) and not _CREDENTIAL.search(scan))
    if path.suffix.lower() == ".json":
        # Reject the whole file before slicing or searching so audit lines and
        # byte hashes still refer to the original, even with escaped JSON keys.
        tags = re.sub(r"\\u00([0-7][0-9a-fA-F])", lambda m: chr(int(m[1], 16)), text)
        _require(not ("aw.design.geometry.v1" in tags and ('"sourceMeta"' in tags or '"localSource"' in tags)))
    _check_active(stop, deadline)
    # Bare token/secret are common program variables. Only reject long quoted
    # values with a varied alphabet, in addition to the explicit keys above.
    _require(not any(len(set(m[2])) >= 8 for m in _QUOTED.finditer(scan)))
    return text, len(data), sha256(data).hexdigest()[:12]


def _tree(root, limits, *, stop=None, deadline=None):
    """Yield safe candidate paths and sizes only. No file body is opened here."""
    pending = [root]
    while pending and not limits["limited"]:
        _check_active(stop, deadline)
        directory = pending.pop()
        try:
            _checked(directory)
            with os.scandir(directory) as children:
                entries = []
                for item in itertools.islice(children, limits["entries"] + 1):
                    _check_active(stop, deadline)
                    entries.append(item)
            clipped = len(entries) > limits["entries"]
            if clipped:
                entries.pop()
            limits["entries"] -= len(entries)
        except (OSError, ValueError):
            if directory == root:
                raise
            continue
        for item in sorted(entries, key=lambda e: e.name.casefold()):
            _check_active(stop, deadline)
            if not _part(item.name):
                continue
            path = directory / item.name
            try:
                info = path.lstat()
                if runner._is_disallowed_reparse(path, info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif (
                    stat.S_ISREG(info.st_mode)
                    and _allowed_link_count(path, info)
                    and info.st_size <= MAX_FILE_BYTES
                ):
                    name = relative(path.relative_to(root).as_posix())
                    if limits["files"] < 1:
                        limits["limited"] = True
                        return
                    limits["files"] -= 1
                    yield name, info.st_size
            except (OSError, ValueError):
                continue
        if clipped:
            limits["limited"] = True


def _limits(files, *, search=False):
    return dict(files=files, bytes=_SCAN_BYTES if search else None, entries=_SCAN_ENTRIES, limited=False)


def authorize(paths, *, protected=(), stop=None, deadline=None):
    """Bind aliases to the normalized location and directory identity, never a caller-supplied alias."""
    _require(type(paths) is list and 1 <= len(paths) <= 4, "每轮可授权 1～4 个本机工程目录。")
    roots = []
    try:
        for value in paths:
            _check_active(stop, deadline)
            path, identity = _root(value, protected)
            _require(all(identity != old["identity"] for old in roots))
            limits = _limits(_SCAN_ENTRIES)
            count = sum(1 for _ in _tree(path, limits, stop=stop, deadline=deadline))
            _check_active(stop, deadline)
            _require(_root(value, protected)[1] == identity)
            roots.append(
                dict(
                    alias=f"R{len(roots) + 1}",
                    path=str(path),
                    identity=identity,
                    count=count,
                    limited=limits["limited"],
                )
            )
    except (OSError, ValueError):
        raise ValueError(_INVALID) from None
    return roots


def validate_grants(roots):
    _require(type(roots) is list and 1 <= len(roots) <= 4)
    for i, r in enumerate(roots, 1):
        _require(
            type(r) is dict
            and set(r) == {"alias", "path", "identity", "count", "limited"}
            and r["alias"] == f"R{i}"
            and type(r["path"]) is str
            and Path(r["path"]).is_absolute()
            and type(r["identity"]) is str
            and re.fullmatch(r"[0-9]+:[0-9]+", r["identity"])
            and type(r["count"]) is int
            and 0 <= r["count"] <= _SCAN_ENTRIES
            and type(r["limited"]) is bool
        )


def _audit(op, root="", path="", *, start=0, end=0, size=0, digest="", status="ok"):
    return dict(
        op=op, root=root, path=path, startLine=start, endLine=end, bytes=size, sha256=digest, status=status
    )


def denied(op):
    return _audit(op, status="denied")


def audit_records(rows):
    """Rebuild the exact public receipt, excluding absolute roots and any unrecognized metadata."""
    _require(type(rows) is list)
    result = []
    for item in rows:
        _require(type(item) is dict)
        listed = item.get("status") == "listed"
        keys = _audit("").keys() | ({"count"} if listed else set())
        _require(
            item.keys() == keys
            and item["op"] in ("list", "search", "read")
            and item["status"] in ("ok", "partial", "empty", "denied", "limit", "listed")
            and type(item["root"]) is str
            and re.fullmatch(r"R[1-4]|", item["root"])
            and all(
                type(item[k]) is int and 0 <= item[k] <= MAX_FILE_BYTES + 1
                for k in ("startLine", "endLine", "bytes")
            )
            and item["startLine"] <= item["endLine"]
            and type(item["sha256"]) is str
        )
        if item["status"] in ("ok", "partial"):
            # Older work cards can have per-file list receipts with real hashes.
            _require(
                item["root"]
                and relative(item["path"]) == item["path"]
                and re.fullmatch(r"[a-f0-9]{12}", item["sha256"])
            )
        else:
            _require(item["path"] == item["sha256"] == "" and item["bytes"] == item["endLine"] == 0)
            if listed:
                _require(
                    item["op"] == "list"
                    and item["root"]
                    and type(item["count"]) is int
                    and 1 <= item["count"] <= MAX_LIST
                )
        result.append(dict(item))
    return result


def _lines(text):
    return io.StringIO(text, newline=None)


def _checked_lines(lines, stop, deadline):
    # Check skipped lines as well when a requested range starts late in a file.
    for i, line in enumerate(lines):
        if i % 128 == 0:
            _check_active(stop, deadline)
        yield line


def _search_snippet(line, terms, stop, deadline):
    folded = line.casefold()
    matches = [(pos, pos + len(q)) for q in terms if (pos := folded.find(q)) >= 0]
    if not matches:
        return None
    first, end = min(matches, key=lambda hit: (hit[0], -hit[1]))
    if len(folded) != len(line):
        # Case folding can expand one source character (e.g. ß -> ss).
        # Walk only up to the match, without allocating a per-line index.
        folded_first, folded_end = first, end
        offset = 0
        for i, char in enumerate(line):
            if i % 16384 == 0:
                _check_active(stop, deadline)
            following = offset + len(char.casefold())
            if offset <= folded_first < following:
                first = i
            if following >= folded_end:
                end = i + 1
                break
            offset = following
    padding = min(80, max(0, 300 - (end - first)))
    start = max(0, first - padding)
    return line[start : start + 300].strip()


def _segment(lines, first, last, available, stop=None, deadline=None):
    lines.seek(0)
    body = []
    end = 0
    partial = False
    selected = itertools.islice(_checked_lines(lines, stop, deadline), first - 1, last or None)
    for number, line in enumerate(selected, first):
        if available <= 0:
            partial = True
            break
        end = number
        body.append(line[:available])
        available -= len(line)
        if available < 0:
            partial = True
            break
    return "".join(body), end, partial


def _file_version(path):
    info = _checked(path, file=True)
    _require(_allowed_link_count(path, info) and info.st_size <= MAX_FILE_BYTES)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read_targets(files, root, by_alias):
    for target in files:
        _require(type(target) is dict and set(target) <= {"root", "path", "start_line", "end_line"})
        alias = target.get("root") or root
        _require(type(alias) is str and alias in by_alias and (not root or alias == root))
        first, last = target.get("start_line", 1), target.get("end_line", 0)
        _require(
            type(first) is int
            and type(last) is int
            and 1 <= first <= MAX_FILE_BYTES
            and (last == 0 or first <= last <= MAX_FILE_BYTES)
        )
        try:
            name = relative(target.get("path"))
        except ValueError:
            name = None  # A denied segment still gets its own receipt, in request order.
        yield alias, name, first, last, Path(by_alias[alias]["path"]) / name if name else None


def read_system_files(
    grants, op, *, root="", queries=None, files=None, used=0, protected=(), stop=None, deadline=None
):
    """Return bounded untrusted text and a separate host-generated ledger for one tool step."""
    _check_active(stop, deadline)
    validate_grants(grants)
    _require(
        op in ("list", "search", "read")
        and type(root) is str
        and type(used) is int
        and 0 <= used <= MAX_TOTAL
    )
    by_alias = {r["alias"]: r for r in grants}
    _require(not root or root in by_alias)
    remaining = min(MAX_BATCH, MAX_TOTAL - used)
    output, audit = [], []
    limited = False

    def locate(alias):
        _require(type(alias) is str and alias in by_alias)
        grant = by_alias[alias]
        directory, identity = _root(grant["path"], protected)
        _require(identity == grant["identity"])
        return directory

    def append(value):
        nonlocal remaining, limited
        if len(value) > remaining:
            limited = True
            return False
        output.append(value)
        remaining -= len(value)
        return True

    if not remaining:
        return dict(text="", audit=[_audit(op, root, status="limit")], limited=True)
    if op == "read":
        _require(not queries and type(files) is list and 1 <= len(files) <= MAX_FILES)
        targets = list(_read_targets(files, root, by_alias))
        pending = Counter(full for *_, full in targets)
        cache = {}
        for alias, path, first, last, full in targets:
            _check_active(stop, deadline)
            try:
                _require(path)
                directory = locate(alias)
                pending[full] -= 1
                # Cache only until the last requested range, never across tool calls.
                # Rewalk the path and verify file identity even for an overlapping root alias.
                cached = cache.pop(full, None)
                version = _file_version(full) if cached or pending[full] else None
                if cached and cached[0] == version:
                    _, lines, size, digest = cached
                else:
                    text, size, digest = _file(directory, path, stop=stop, deadline=deadline)
                    if pending[full]:
                        _require(_file_version(full) == version)
                    lines = _lines(text)
                if pending[full]:
                    cache[full] = (version, lines, size, digest)
                locate(alias)
                header = f"\n{alias}/{path} · 第 {first} 行起\n"
                part, end, partial = _segment(lines, first, last, remaining - len(header), stop, deadline)
                if not end:
                    if partial:
                        limited = True
                        audit.append(_audit(op, alias, status="limit"))
                        break
                    _require(False)
                append(header + part)
                audit.append(
                    _audit(
                        op,
                        alias,
                        path,
                        start=first,
                        end=end,
                        size=size,
                        digest=digest,
                        status="partial" if partial else "ok",
                    )
                )
                if partial:
                    limited = True
                    break
            except (OSError, ValueError):
                audit.append(_audit(op, alias, status="denied"))
                append(f"\n{alias} 已拒绝读取该片段。\n")
    else:
        _require(not files)
        if op == "search":
            _require(
                type(queries) is list
                and 1 <= len(queries) <= 3
                and all(
                    type(q) is str and 0 < len(q) <= 120 and q.strip() and not _BAD.search(q)
                    for q in queries
                )
            )
        else:
            _require(not queries)
        terms = [q.strip().casefold() for q in queries or []]
        limits = _limits(MAX_SEARCH if op == "search" else MAX_LIST, search=op == "search")
        hits = 0
        for alias in [root] if root else by_alias:
            _check_active(stop, deadline)
            if not limits["files"] or not remaining:
                # Do not report an unvisited root as empty after a shared limit.
                limited = True
                break
            before = len(audit)
            listed = scanned = 0
            try:
                directory = locate(alias)
                for name, size in _tree(directory, limits, stop=stop, deadline=deadline):
                    if op == "list":
                        if not append(f"{alias}/{name} · {size} B\n"):
                            break
                        listed += 1
                        continue
                    try:
                        text, size, digest = _file(
                            directory, name, limits=limits, stop=stop, deadline=deadline
                        )
                    except _ScanLimit:
                        limited = True
                        break
                    except (OSError, ValueError):
                        continue
                    scanned += 1
                    first = last = 0
                    for number, line in enumerate(_checked_lines(_lines(text), stop, deadline), 1):
                        snippet = _search_snippet(line, terms, stop, deadline)
                        if snippet is None:
                            continue
                        if not append(f"{alias}/{name}:{number}: {snippet}\n"):
                            break
                        first, last = first or number, number
                        hits += 1
                        if hits == MAX_HITS:
                            limited = True
                            break
                    if first:
                        audit.append(
                            _audit(op, alias, name, start=first, end=last, size=size, digest=digest)
                        )
                    if limited:
                        break
                locate(alias)
            except (ValueError, OSError):
                # On root replacement no output is sent, so do not claim hits.
                return dict(text="", audit=[_audit(op, alias, status="denied")], limited=limited)
            if listed:
                audit.append(dict(_audit(op, alias, status="listed"), count=listed))
            elif len(audit) == before:
                no_scan = limited or (limits["limited"] and not scanned)
                audit.append(_audit(op, alias, status="limit" if no_scan else "empty"))
            limited = limited or limits["limited"]
            if limited:
                break
    _check_active(stop, deadline)
    return dict(text="".join(output), audit=audit, limited=limited)
