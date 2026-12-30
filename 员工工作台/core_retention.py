"""A private Windows scratch area. No globbing, directory walks or path-based deletion.

Only the creator of an unsealed unit can release explicitly marked regenerable files.
Sealed waveform summaries have a separate, confirmed reclamation protocol. Only a
durable creation identity and a locked review snapshot can authorize that operation.
"""

from contextlib import ExitStack, contextmanager
import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import uuid

if os.name == "nt":
    import ctypes as ct
    from ctypes import wintypes as wt
    import msvcrt


_SCHEMA = "aw.core.retention.v1"
_INDEX = ".aw-scratch-ledger"
_LOCK = threading.RLock()
_MAX_LOG = 64 * 1024 * 1024
_MAX_FILE = 64 * 1024 * 1024
_MAX_UNIT = 256 * 1024 * 1024
_MAX_COUNT = 96
_LOCAL_DRIVES = (2, 3, 6)  # GetDriveTypeW: removable, fixed, RAM disk
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", re.I)
_PROJECT = re.compile(r"P-[0-9a-f]{32}")
_UUID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_WAVE_KEY = re.compile(r"波形归纳 [0-9a-f]{32} ([0-9a-f]{64})")
_DENIED = "专用目录或文件身份无法核实，未授权清退。"
_RETAIN = "未能核实本轮文件的独占状态、所有者、链接或内容。保留本轮材料。"


class _Unsafe(ValueError):
    pass


class _LedgerError(OSError):
    """The rollback could not be synced. Do not append another record on this stream."""


class _MissingTarget(FileNotFoundError):
    """A release target was already absent when opening its handle."""


class PlanChanged(ValueError):
    pass


def _need(ok, reason=_DENIED):
    if not ok:
        raise _Unsafe(reason)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _text(value, n, optional=False):
    return (
        type(value) is str
        and len(value) <= n
        and (optional or value.strip())
        and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", value)
    )


def _project(value):
    _need(type(value) is str and _PROJECT.fullmatch(value), "项目编号无效。")


def _valid_name(name):
    return (
        type(name) is str
        and _NAME.fullmatch(name)
        and ".." not in name
        and not name.endswith(".")
        and not _RESERVED.fullmatch(name)
    )


def _evidence(data):
    if (
        type(data) is not dict
        or not set(data) <= {"summary", "metrics"}
        or not _text(data.get("summary"), 1600)
    ):
        return "", []
    rows = data.get("metrics", [])
    if type(rows) is not list or len(rows) > 64:
        return "", []
    for r in rows:
        if (
            type(r) is not dict
            or not set(r) <= {"label", "value", "unit"}
            or not _text(r.get("label"), 100)
            or not _text(r.get("unit", ""), 40, True)
        ):
            return "", []
        v = r.get("value")
        if not (
            _text(v, 180) or (type(v) is int and abs(v) < 2**53) or (type(v) is float and math.isfinite(v))
        ):
            return "", []
    return data["summary"], copy.deepcopy(rows)


if os.name == "nt":

    class _Info(ct.Structure):
        _fields_ = [
            ("attrs", wt.DWORD),
            ("created", wt.FILETIME),
            ("read", wt.FILETIME),
            ("written", wt.FILETIME),
            ("volume", wt.DWORD),
            ("size_hi", wt.DWORD),
            ("size_lo", wt.DWORD),
            ("links", wt.DWORD),
            ("index_hi", wt.DWORD),
            ("index_lo", wt.DWORD),
        ]

    def _win(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.argtypes = list(args)
        fn.restype = result
        return fn

    _k = ct.WinDLL("kernel32", use_last_error=True)
    _a = ct.WinDLL("advapi32", use_last_error=True)
    _open = _win(
        _k,
        "CreateFileW",
        wt.HANDLE,
        wt.LPCWSTR,
        wt.DWORD,
        wt.DWORD,
        wt.LPVOID,
        wt.DWORD,
        wt.DWORD,
        wt.HANDLE,
    )
    _close = _win(_k, "CloseHandle", wt.BOOL, wt.HANDLE)
    _info = _win(_k, "GetFileInformationByHandle", wt.BOOL, wt.HANDLE, ct.POINTER(_Info))
    _setinfo = _win(_k, "SetFileInformationByHandle", wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
    _drive = _win(_k, "GetDriveTypeW", wt.UINT, wt.LPCWSTR)
    _free = _win(_k, "LocalFree", wt.LPVOID, wt.LPVOID)
    _current = _win(_k, "GetCurrentProcess", wt.HANDLE)
    _token = _win(_a, "OpenProcessToken", wt.BOOL, wt.HANDLE, wt.DWORD, ct.POINTER(wt.HANDLE))
    _who = _win(
        _a, "GetTokenInformation", wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD, ct.POINTER(wt.DWORD)
    )
    _security = _win(
        _a,
        "GetSecurityInfo",
        wt.DWORD,
        wt.HANDLE,
        ct.c_int,
        wt.DWORD,
        ct.POINTER(wt.LPVOID),
        wt.LPVOID,
        wt.LPVOID,
        wt.LPVOID,
        ct.POINTER(wt.LPVOID),
    )
    _same = _win(_a, "EqualSid", wt.BOOL, wt.LPVOID, wt.LPVOID)


def _owned(handle):
    """Compare actual object owner SID and current process token user, not access rights."""
    owner, descriptor = wt.LPVOID(), wt.LPVOID()
    result = _security(handle, 1, 1, ct.byref(owner), None, None, None, ct.byref(descriptor))
    if result:
        return False
    try:
        token = wt.HANDLE()
        if not owner or not _token(_current(), 8, ct.byref(token)):
            return False
        try:
            n = wt.DWORD()
            _who(token, 1, None, 0, ct.byref(n))
            _need(0 < n.value <= 65536)
            data = ct.create_string_buffer(n.value)
            _need(_who(token, 1, data, n.value, ct.byref(n)))
            return bool(_same(owner, ct.c_void_p.from_buffer(data).value))
        finally:
            _close(token)
    finally:
        _free(descriptor)


def _inspect(handle, *, directory=False, owned=True):
    meta = _Info()
    _need(_info(handle, ct.byref(meta)))
    _need(not meta.attrs & 0x400 and bool(meta.attrs & 0x10) == directory)
    _need(directory or meta.links == 1)
    _need(not owned or _owned(handle))
    ident = (
        meta.volume,
        meta.index_hi,
        meta.index_lo,
        meta.created.dwHighDateTime,
        meta.created.dwLowDateTime,
    )
    _need(ident[1] or ident[2])
    return (
        ident,
        (meta.size_hi << 32) + meta.size_lo,
        (meta.written.dwHighDateTime, meta.written.dwLowDateTime),
    )


def _handle(path, access, *, directory=False, create=False):
    # OPEN_REPARSE_POINT, with BACKUP_SEMANTICS for directories only.
    flags = 0x00200000 | (0x02000000 if directory else 0)
    result = _open(str(path), access, 3 if directory else 0, None, 1 if create else 3, flags, None)
    if not result or result == ct.c_void_p(-1).value:
        # CreateFileW returns INVALID_HANDLE_VALUE for both missing and unsafe
        # targets. Only FILE_NOT_FOUND / PATH_NOT_FOUND on DELETE are skippable.
        if access & 0x10000 and ct.get_last_error() in (2, 3):
            raise _MissingTarget(_DENIED)
        raise _Unsafe(_DENIED)
    return result


@contextmanager
def _directory(path, *, owned=True):
    # Deny rename/deletion throughout traversal. Check every component before
    # opening its child, and never follow a redirect into another workspace.
    handle = _handle(path, 0x80 | (0x20000 if owned else 0), directory=True)
    try:
        yield _inspect(handle, directory=True, owned=owned)[0]
    finally:
        _close(handle)


@contextmanager
def _file(path, *, create=False, write=False, release=False):
    _need(not release or not (create or write))
    mode = os.O_RDWR if create or write else os.O_RDONLY
    flags = 0x80000000 | (0x40000000 if create or write else 0) | (0x10000 if release else 0)
    handle = _handle(path, flags, create=create)
    try:
        ident, size, stamp = _inspect(handle)
        fd = msvcrt.open_osfhandle(handle, mode | os.O_BINARY)
    except BaseException:
        _close(handle)
        raise
    with os.fdopen(fd, "r+b" if create or write else "rb", buffering=0) as stream:
        yield stream, handle, ident, size, stamp


def _mark(handle, remove):
    # FileDispositionInfo applies to this exact open file, never to a name lookup.
    flag = ct.c_ubyte(int(remove))
    _need(_setinfo(handle, 4, ct.byref(flag), ct.sizeof(flag)), "无法确认缓存已释放。")


def _read_hash(stream, size):
    _need(0 <= size <= _MAX_FILE)
    h = hashlib.sha256()
    left = size
    while left:
        raw = stream.read(min(1 << 20, left))
        _need(raw)
        left -= len(raw)
        h.update(raw)
    _need(not stream.read(1))
    return h.hexdigest()


def _flush(stream, raw):
    _need(stream.write(raw) == len(raw))
    stream.flush()
    os.fsync(stream.fileno())


def _line(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode(
        "utf8"
    )


def _append(stream, event):
    raw = _line(event)
    start = stream.seek(0, os.SEEK_END)
    _need(start + len(raw) <= _MAX_LOG, "缓存记录达到容量上限，请更换新的专用目录。")
    try:
        _flush(stream, raw)
        stream.seek(start)
        _need(stream.read(len(raw)) == raw, "未能校验写入记录，已停止清退。")
    except (OSError, ValueError):
        # The exclusive handle covers all projects. Preserve the verified prefix
        # even if only a few bytes of this line reached the volume.
        try:
            stream.seek(start)
            stream.truncate(start)
            stream.flush()
            os.fsync(stream.fileno())
        except (OSError, ValueError):
            raise _LedgerError("缓存账本回滚未能同步，请核对存储空间和记录。") from None
        raise


def _commit_release(stream, targets, final):
    """The caller holds exclusive, verified handles and has flushed a retained checkpoint."""
    marked = []
    confirmed = 0
    try:
        for handle in targets:
            marked.append(handle)
            _mark(handle, True)
            confirmed += 1
        _append(stream, final)
    except BaseException:
        failed = False
        for index in reversed(range(len(marked))):
            try:
                _mark(marked[index], False)
            except (OSError, ValueError):
                # A denied SetFileInformation may also deny the defensive
                # clear. Only a successfully set disposition needs undoing.
                if index < confirmed:
                    failed = True
        if failed:
            raise RuntimeError("缓存释放状态需人工确认，请核对本轮记录。") from None
        raise


def _records(stream, size, header):
    _need(0 < size <= _MAX_LOG)
    raw = stream.read(size)
    _need(len(raw) == size and raw.endswith(b"\n"))
    try:
        lines = raw.split(b"\n")
        _need(json.loads(lines[0]) == header)
        latest = {}
        for line in lines[1:-1]:
            row = json.loads(line)
            _need(type(row) is dict and _UUID.fullmatch(row["id"]))
            _project(row["projectId"])
            _need(
                row["state"] in ("active", "retained", "sealed", "cleaned")
                and all(type(row[n]) is int and row[n] >= 0 for n in ("releasedCount", "releasedBytes"))
            )
            prior = latest.get(row["id"])
            if prior is None:
                _need(row["state"] == "active")
            else:
                _need(prior["state"] != "cleaned")
                _need(all(prior[k] == row[k] for k in ("projectId", "key", "created")))
            if row.get("cleanupPending") is True:
                # A retry can only inherit the original sealed file identity.
                _need(prior and _wave_receipt(prior) and row == dict(
                    prior, state="retained", cleanupPending=True, reason=row["reason"], updated=row["updated"]
                ))
            latest[row["id"]] = row
        return latest
    except (KeyError, TypeError, RecursionError, ValueError):
        raise _Unsafe(_DENIED) from None


def _public(row):
    private = ("waveIdentity", "cleanedBy", "cleanupSnapshot", "cleanupSkipped", "cleanupPending")
    return {k: v for k, v in row.items() if k not in private}


def _wave_receipt(row):
    """Only the exact upload protocol may issue a reclaimable receipt. Legacy receipts lack IDs."""
    match = _WAVE_KEY.fullmatch(row.get("key", ""))
    kept = row.get("kept")
    proof = row.get("waveIdentity")
    if not (
        (row["state"] == "sealed" or (row["state"] == "retained" and row.get("cleanupPending") is True))
        and row.get("outcome") == "succeeded"
        and match
        and row.get("files") == 2
        and row["releasedCount"] == 1
        and type(kept) is list
        and len(kept) == 1
        and type(kept[0]) is dict
        and kept[0].get("name") == "waveform.json"
        and type(kept[0].get("sha256")) is str
        and _SHA.fullmatch(kept[0]["sha256"])
        and type(kept[0].get("size")) is int
        and 0 < kept[0]["size"] <= _MAX_FILE
        and row.get("bytes") == row["releasedBytes"] + kept[0]["size"]
        and type(proof) is dict
        and proof.get("digest") == match[1]
        and _evidence(dict(summary=row.get("summary"), metrics=row.get("metrics")))[0]
    ):
        return None
    for name, length in (("unit", 5), ("file", 5), ("stamp", 2)):
        values = proof.get(name)
        if not (
            type(values) is list
            and len(values) == length
            and all(type(v) is int and 0 <= v < 2**32 for v in values)
        ):
            return None
    return kept[0]


def _plan(project, units, referenced):
    _need(
        isinstance(referenced, (set, frozenset))
        and all(type(v) is str and _SHA.fullmatch(v) for v in referenced)
    )
    targets = []
    for row in units:
        kept = _wave_receipt(row)
        if kept and not {kept["sha256"], row["waveIdentity"]["digest"]} & referenced:
            targets.append(row)
    snapshot = hashlib.sha256(_line([project, targets])).hexdigest()
    return targets, snapshot


class Scratch:
    """Explicitly managed, disposable scratch units on a local Windows volume.

    root must be a new, separate directory under a pre-existing private parent.
    Files are always created exclusively. Only cache-*.tmp or files explicitly
    marked regenerable=True may be released; an omitted ordinary file stays.
    """

    def __init__(self, root):
        _need(os.name == "nt", "本机缓存清退仅支持 Windows 本地卷。")
        path = Path(root)
        _need(
            path.is_absolute()
            and re.fullmatch(r"[a-zA-Z]:", path.drive)
            and path.parent != path
            and _drive(path.anchor) in _LOCAL_DRIVES
        )
        _need(
            all(
                part not in (".", "..")
                and not part.endswith((" ", "."))
                and ":" not in part
                and not _RESERVED.fullmatch(part)
                for part in path.parts[1:]
            )
        )
        self.root = path
        self._active = {}

    @contextmanager
    def _ledger(self, *, write=False, initialize=False, missing_ok=False):
        with _LOCK, ExitStack() as stack:
            # A removable drive letter may have been reassigned to a network share.
            _need(_drive(self.root.anchor) in _LOCAL_DRIVES)
            # No enumeration, discovery of old work, or use of paths from the ledger.
            for parent in reversed(self.root.parents):
                if not write or missing_ok:
                    try:
                        parent.lstat()
                    except FileNotFoundError:
                        yield None, {}, None
                        return
                stack.enter_context(_directory(parent, owned=parent == self.root.parent))
            try:
                self.root.lstat()
                new = False
            except FileNotFoundError:
                if not initialize:
                    _need(not write or missing_ok)
                    yield None, {}, None
                    return
                self.root.mkdir(mode=0o700)
                new = True
            directory = stack.enter_context(_directory(self.root))
            stream, _, ident, size, _ = stack.enter_context(
                _file(self.root / _INDEX, create=new, write=write)
            )
            header = dict(schema=_SCHEMA, root=list(directory), index=list(ident))
            if new:
                _append(stream, header)
                rows = {}
            else:
                rows = _records(stream, size, header)
            yield stream, rows, (directory, ident)

    def begin(self, project_id, key):
        _project(project_id)
        _need(_text(key, 160) and not re.search(r"[\r\n\t]", key), "请提供简短的验证名称。")
        with self._ledger(write=True, initialize=True) as (stream, rows, identity):
            uid = uuid.uuid4().hex
            _need(uid not in rows)
            path = self.root / uid
            path.mkdir(mode=0o700)
            with _directory(path) as directory:
                now = _now()
                row = dict(
                    id=uid,
                    projectId=project_id,
                    key=key,
                    state="active",
                    outcome="",
                    summary="",
                    metrics=[],
                    files=0,
                    bytes=0,
                    kept=[],
                    releasedCount=0,
                    releasedBytes=0,
                    reason="本轮尚未结束，不清退。",
                    created=now,
                    updated=now,
                )
                _append(stream, row)
                self._active[uid] = dict(row=row, root=identity, unit=directory, files={}, fault=False)
            return uid

    def _lease(self, uid, rows, identity):
        _need(type(uid) is str and _UUID.fullmatch(uid), "工作单元编号无效。")
        lease = self._active.get(uid)
        _need(
            lease and lease["root"] == identity and rows.get(uid) == lease["row"],
            "仅创建本轮的原实例可在封存前操作一次。",
        )
        return lease

    @contextmanager
    def _unit(self, uid, lease):
        path = self.root / uid
        with _directory(path) as directory:
            _need(lease["unit"] == directory)
            yield path

    def write(self, unit_id, name, data, *, regenerable=False):
        _need(_valid_name(name), "请使用扁平、无路径的文件名。")
        _need(
            type(data) is bytes and len(data) <= _MAX_FILE and type(regenerable) is bool,
            "仅支持不超过 64 MiB 的字节内容。",
        )
        with self._ledger(write=True) as (stream, rows, identity):
            lease = self._lease(unit_id, rows, identity)
            row = lease["row"]
            _need(not lease["fault"], _RETAIN)
            _need(
                row["files"] < _MAX_COUNT and row["bytes"] + len(data) <= _MAX_UNIT,
                "本轮文件数量或体积已达上限。",
            )
            _need(name.casefold() not in lease["files"], "本轮已有同名文件，不能覆盖。")
            volatile = regenerable or bool(re.fullmatch(r"cache-[A-Za-z0-9_-][A-Za-z0-9_.-]*\.tmp", name))
            proof = dict(name=name, sha256=hashlib.sha256(data).hexdigest(), size=len(data))
            try:
                with self._unit(unit_id, lease) as folder:
                    target = folder / name
                    with _file(target, create=True) as (out, _, created, _, _):
                        _flush(out, data)
                    # The last-write timestamp is only final after the creation handle is closed.
                    with _file(target) as (read, _, ident, size, stamp):
                        _need(
                            created == ident
                            and size == len(data)
                            and _read_hash(read, size) == proof["sha256"]
                        )
                    next_row = dict(row, files=row["files"] + 1, bytes=row["bytes"] + size, updated=_now())
                    _append(stream, next_row)
                    lease["files"][name.casefold()] = (proof, ident, stamp, volatile)
                    lease["row"] = next_row
                    return dict(proof)
            except (OSError, ValueError):
                lease["fault"] = True
                raise _Unsafe(_RETAIN) from None

    @staticmethod
    def _keepers(keep, lease):
        if type(keep) is not list or not keep or len(keep) > _MAX_COUNT:
            return {}
        result = {}
        for item in keep:
            if (
                type(item) is not dict
                or set(item) not in ({"name", "sha256"}, {"name", "sha256", "size"})
                or not _valid_name(item["name"])
            ):
                return {}
            key = item["name"].casefold()
            record = lease["files"].get(key)
            if not record or key in result:
                return {}
            proof = record[0]
            if (
                not proof["size"]
                or item["name"] != proof["name"]
                or item["sha256"] != proof["sha256"]
                or ("size" in item and (type(item["size"]) is not int or item["size"] != proof["size"]))
            ):
                return {}
            result[key] = dict(proof)
        return result

    def seal(self, unit_id, *, outcome, evidence, keep):
        """Only a successful, evidenced, terminal result permits release.

        keep is a nonempty list of file receipts from write(). The successful
        checkpoint must be durable before any identifier-bound delete request.
        In-flight states remain active. Other outcomes are permanently retained.
        """
        with self._ledger(write=True) as (stream, rows, identity):
            lease = self._lease(unit_id, rows, identity)
            if type(outcome) is str and outcome in ("active", "running", "queued", "waiting"):
                return copy.deepcopy(lease["row"])
            if not _text(outcome, 48):
                outcome = "unknown"
            summary, metrics = _evidence(evidence)
            kept = self._keepers(keep, lease)
            row = dict(
                lease["row"],
                outcome=outcome,
                summary=summary,
                metrics=metrics,
                state="retained",
                updated=_now(),
            )
            if lease["fault"]:
                row["reason"] = _RETAIN
            elif not summary or not kept:
                row["reason"] = "缺少有效验证摘要或关键文件指纹，整轮保留。"
            else:
                try:
                    row = self._finish(stream, unit_id, lease, row, kept)
                except _LedgerError:
                    raise
                except (OSError, ValueError):
                    row["reason"] = _RETAIN
                else:
                    self._active.pop(unit_id)
                    return copy.deepcopy(_public(row))
            _append(stream, row)
            self._active.pop(unit_id)
            return copy.deepcopy(row)

    def abort(self, unit_id):
        """Record a terminal failure if sealing itself failed. Never touch a unit's files."""
        with self._ledger(write=True) as (stream, rows, identity):
            lease = self._lease(unit_id, rows, identity)
            row = dict(lease["row"], state="retained", outcome="failed", updated=_now(),
                       reason="封存未完成，保留本轮材料。")
            _append(stream, row)
            self._active.pop(unit_id)

    def _finish(self, stream, uid, lease, row, kept):
        targets = []
        released = 0
        with self._unit(uid, lease) as folder, ExitStack() as files:
            handles = []
            for key, (proof, ident, stamp, volatile) in lease["files"].items():
                release = volatile and key not in kept and row["outcome"] == "succeeded"
                reader, handle, file_id, size, when = files.enter_context(
                    _file(folder / proof["name"], release=release)
                )
                _need(file_id == ident and size == proof["size"] and stamp == when)
                _need(_read_hash(reader, size) == proof["sha256"])
                handles.append((handle, ident, size, stamp))
                if release:
                    targets.append(handle)
                    released += size
            # Keep the verified pointers even if the later release is cancelled.
            row["kept"] = list(kept.values())
            if row["outcome"] != "succeeded":
                row["reason"] = "结果尚未确认成功，整轮保留。"
                _append(stream, row)
                return row
            checkpoint = dict(row, reason="证据已核验并留档，缓存释放尚未确认。")
            _append(stream, checkpoint)
            # Recheck the actual opened objects, never remove by name. Every handle
            # remains exclusive through the entire, bounded per-unit operation.
            for handle, ident, size, stamp in handles:
                _need(_inspect(handle) == (ident, size, stamp))
            final = dict(
                row,
                state="sealed",
                releasedCount=len(targets),
                releasedBytes=released,
                updated=_now(),
                reason="已保留关键证据，仅清退本轮标记为可再生的缓存。"
                if targets
                else "已保留关键证据，本轮无可清退缓存。",
            )
            match = _WAVE_KEY.fullmatch(row["key"])
            if (
                match
                and set(lease["files"]) == {"waveform.json", "cache-trace.tmp"}
                and set(kept) == {"waveform.json"}
                and len(targets) == 1
                and lease["files"]["cache-trace.tmp"][0]["sha256"] == match[1]
            ):
                _, ident, stamp, _ = lease["files"]["waveform.json"]
                final["waveIdentity"] = dict(
                    unit=list(lease["unit"]), file=list(ident), stamp=list(stamp), digest=match[1]
                )
            try:
                _commit_release(stream, targets, final)
            except _LedgerError:
                raise
            except (OSError, ValueError):
                # The marks were cancelled. The durable checkpoint already says
                # exactly what happened; avoid another write on a full volume.
                return checkpoint
            return final

    def _release_wave(self, stream, row, request, snapshot, remaining):
        """Use only a ledger UUID and a fixed filename. Never enumerate a unit, even on failure."""
        folder = self.root / row["id"]
        proof, kept = row["waveIdentity"], row["kept"][0]
        directory = _handle(folder, 0x80 | 0x20000 | 0x10000, directory=True)
        try:
            _need(_inspect(directory, directory=True)[0] == tuple(proof["unit"]))
            with _file(folder / "waveform.json", release=True) as (reader, handle, ident, size, stamp):
                _need(ident == tuple(proof["file"]) and stamp == tuple(proof["stamp"]))
                _need(size == kept["size"] and _read_hash(reader, size) == kept["sha256"])
                reader.seek(0)
                wave = json.loads(reader.read(size))
                _need(
                    type(wave) is dict
                    and wave.get("schema") == "aw.core.wave.v1"
                    and wave.get("digest") == proof["digest"]
                )
                checkpoint = dict(
                    row,
                    state="retained",
                    # Only these verified wave receipts can enter a fresh plan
                    # after rollback. Every retry must recheck references and IDs.
                    cleanupPending=True,
                    updated=_now(),
                    reason="孤立摘要清理尚未确认，请核对本轮记录。",
                )
                _append(stream, checkpoint)
                _need(_inspect(directory, directory=True)[0] == tuple(proof["unit"]))
                _need(_inspect(handle) == (ident, size, stamp))
                final = dict(
                    row,
                    state="cleaned",
                    updated=_now(),
                    kept=[],
                    cleanedBy=request,
                    cleanupSnapshot=snapshot,
                    cleanupSkipped=remaining,
                    releasedCount=row["releasedCount"] + 1,
                    releasedBytes=row["releasedBytes"] + size,
                    reason="已核对项目与全部审阅引用，已清退未引用的波形摘要。",
                )
                final.pop("cleanupPending", None)
                _commit_release(stream, [handle], final)
            # Windows only permits this disposition on an empty directory. If another
            # object exists, leave it and the directory untouched. Never recurse.
            try:
                _need(_inspect(directory, directory=True)[0] == tuple(proof["unit"]))
                _mark(directory, True)
            except (OSError, ValueError):
                pass
            return size
        finally:
            _close(directory)

    def cleanup_orphans(self, project_id, *, referenced, snapshot, request):
        """Caller holds the review database reservation until every released handle closes."""
        _project(project_id)
        _need(type(snapshot) is str and _SHA.fullmatch(snapshot))
        _need(type(request) is str and _UUID.fullmatch(request))
        with self._ledger(write=True) as (stream, rows, _identity):
            units = [r for r in rows.values() if r["projectId"] == project_id]
            prior = [r for r in units if r.get("cleanedBy") == request]
            if prior:
                _need(all(r.get("cleanupSnapshot") == snapshot for r in prior))
                # The ledger preserves plan order. The last committed receipt also
                # covers an interruption before the next file could be inspected.
                skipped = prior[-1].get("cleanupSkipped", 0)
                _need(type(skipped) is int and skipped >= 0)
                return dict(ok=True, replayed=True, cleaned=len(prior), releasedBytes=0, skipped=skipped)
            targets, token = _plan(project_id, units, referenced)
            if not targets or token != snapshot:
                raise PlanChanged("缓存清单或审阅引用已变化，请刷新并重新确认。")
            return self._release_targets(stream, targets, request, snapshot)

    def _release_targets(self, stream, targets, request, snapshot):
        cleaned = released = 0
        for row in targets:
            try:
                released += self._release_wave(stream, row, request, snapshot, len(targets) - cleaned - 1)
                cleaned += 1
            except _LedgerError:
                raise
            except _MissingTarget:
                # Do not credit an external removal or touch the directory.
                continue
            except (OSError, ValueError, RecursionError):
                # Stop this project's plan on an identity failure.
                break
        return dict(ok=True, cleaned=cleaned, releasedBytes=released, skipped=len(targets) - cleaned)

    def purge_archived_projects(self, project_ids):
        """Only for projects whose reviews have been deleted. Plan and release under one ledger lock."""
        grouped = {}
        for pid in project_ids:
            _project(pid)
            grouped[pid] = []
        results = {}
        if not grouped:
            return results
        with self._ledger(write=True, missing_ok=True) as (stream, rows, _identity):
            for row in rows.values():
                if row["projectId"] in grouped:
                    grouped[row["projectId"]].append(row)
            for pid, units in grouped.items():
                if units:
                    targets, snapshot = _plan(pid, units, set())
                    results[pid] = self._release_targets(stream, targets, uuid.uuid4().hex, snapshot)
        return results

    def status(self, project_id, *, referenced=None):
        """Read a single project's receipts. Never create a directory, scan a unit or change its state."""
        _project(project_id)
        with self._ledger() as (_, rows, _identity):
            units = [r for r in rows.values() if r["projectId"] == project_id]
        plan = {}
        if referenced is not None:
            targets, token = _plan(project_id, units, referenced)
            plan = dict(
                orphanCount=len(targets),
                orphanBytes=sum(row["kept"][0]["size"] for row in targets),
                cleanupSnapshot=token if targets else "",
                unverifiedCount=sum(r["state"] == "sealed" and not _wave_receipt(r) for r in units),
            )
        units.reverse()
        counts = {
            key: sum(unit["state"] == key for unit in units)
            for key in ("active", "retained", "sealed", "cleaned")
        }
        return dict(
            schema=_SCHEMA,
            projectId=project_id,
            units=[_public(r) for r in units],
            **counts,
            **plan,
            releasedCount=sum(unit["releasedCount"] for unit in units),
            releasedBytes=sum(unit["releasedBytes"] for unit in units),
        )
