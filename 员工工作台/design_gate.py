"""Local design material review. SQLite is authoritative. No EDA, filesystem export or network."""

from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import unicodedata
import uuid

from core_store import sqlite_busy, sqlite_file_stat


class Conflict(ValueError):
    """The local review has moved on. Refresh and review the latest material."""


class StorageError(ValueError):
    """A local disk failure must not turn into a permanent peer rejection."""


class SubjectConflict(Conflict):
    """A private name already exists on this particular replica."""


_WAL_SETUP = threading.Lock()
_SHARED_SOURCES = threading.local()
_LIMIT = 8 * 1024 * 1024
_LOCAL_SOURCE_LIMITS = {
    "libCellView": 240, "designPath": 512, "geometryFile": 240, "wavePath": 512,
    "simCondition": 240, "waveFile": 240, "verifyHint": 500,
}
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_FIELDS = {
    "id",
    "rev",
    "title",
    "subject",
    "baseHash",
    "summary",
    "parameters",
    "changes",
    "checks",
    "geometry",
    "sourceJob",
    "sourceRev",
    "sourceHash",
    "replaceSourceHash",
    "note",
}
_ID = 0x41574431
DOMAINS = {"circuit": "电路设计", "layout": "版图设计", "architecture": "系统与架构", "verification": "验证与测试"}
SKETCH_FIELDS = ("id", "domain", "subject", "title", "summary", "parameters", "changes", "geometry")
_SEATS = """CREATE TABLE IF NOT EXISTS design_seats(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, subject TEXT NOT NULL, domain TEXT NOT NULL,
    owner_id TEXT NOT NULL, owner_name TEXT NOT NULL, origin TEXT NOT NULL, shared INTEGER NOT NULL,
    major INTEGER NOT NULL)"""
_SANDBOXES = """CREATE TABLE IF NOT EXISTS sandbox_sketches(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, subject TEXT NOT NULL, domain TEXT NOT NULL,
    rev INTEGER NOT NULL CHECK(rev>0), sha TEXT NOT NULL, basis_sha TEXT NOT NULL,
    material TEXT NOT NULL, geometry_sha TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
    geometry BLOB NOT NULL)"""
_SANDBOX_COLUMNS = "id,project,subject,domain,rev,sha,basis_sha,material,geometry_sha,created,updated"
_LOCAL_SOURCES = """CREATE TABLE IF NOT EXISTS local_sources(
    project TEXT NOT NULL, id TEXT NOT NULL, rev INTEGER NOT NULL, payload TEXT NOT NULL,
    updated TEXT NOT NULL, PRIMARY KEY(project, id, rev))"""
_COLUMNS = "id,project,subject,rev,sha,base_hash,material,geometry_sha,created,updated,state"
_BODY = """id TEXT PRIMARY KEY, project TEXT NOT NULL, subject TEXT NOT NULL,
           rev INTEGER NOT NULL CHECK(rev>0), sha TEXT NOT NULL UNIQUE, base_hash TEXT NOT NULL,
           material TEXT NOT NULL, geometry_sha TEXT NOT NULL, created TEXT NOT NULL,
           updated TEXT NOT NULL, state TEXT NOT NULL, geometry TEXT NOT NULL"""
_DDL = (
    f"""CREATE TABLE candidates({_BODY}, UNIQUE(project,subject),
            CHECK(state IN ('proposed','returned')))""",
    f"""CREATE TABLE accepted({_BODY}, UNIQUE(project,subject,base_hash), CHECK(state='approved'))""",
    """CREATE INDEX accepted_subject ON accepted(project,subject)""",
    """CREATE TABLE feedback(
          project TEXT NOT NULL, id TEXT NOT NULL, rev INTEGER NOT NULL, sha TEXT NOT NULL,
          decision TEXT NOT NULL CHECK(decision IN ('approve','return')), note TEXT NOT NULL,
          summary TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(project,id,rev))""",
    """CREATE TABLE requests(request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, response TEXT NOT NULL)""",
    """CREATE TABLE gate_owner(owner TEXT PRIMARY KEY)""",
)


def _protect_table(db, table, operation):
    db.execute(f"""CREATE TRIGGER {table}_{operation} BEFORE {operation} ON {table}
                   BEGIN SELECT RAISE(ABORT,'append only'); END""")


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def _fresh(ok, message):
    if not ok:
        raise Conflict(message)


def _dump(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def _sha(text):
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode("utf-8")).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _owner():
    """Bind an account-local store to the OS token, independently of browser-supplied fields."""
    if os.name != "nt":
        return _sha("uid:" + str(os.geteuid()))
    import ctypes as ct
    from ctypes import wintypes as wt

    api = ct.WinDLL("advapi32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    token, size = wt.HANDLE(), wt.DWORD()
    kernel.GetCurrentProcess.restype = wt.HANDLE
    api.OpenProcessToken.argtypes = (wt.HANDLE, wt.DWORD, ct.POINTER(wt.HANDLE))
    api.GetTokenInformation.argtypes = (
        wt.HANDLE,
        wt.DWORD,
        ct.c_void_p,
        wt.DWORD,
        ct.POINTER(wt.DWORD),
    )
    api.GetLengthSid.argtypes = (ct.c_void_p,)
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    _need(
        api.OpenProcessToken(kernel.GetCurrentProcess(), 8, ct.byref(token)),
        "无法核实本机账号。",
    )
    try:
        api.GetTokenInformation(token, 1, None, 0, ct.byref(size))
        _need(0 < size.value <= 65536, "本机身份信息无效。")
        buf = ct.create_string_buffer(size.value)
        _need(
            api.GetTokenInformation(token, 1, buf, size, ct.byref(size)),
            "无法读取本机身份。",
        )
        sid = ct.c_void_p.from_buffer(buf).value
        length = api.GetLengthSid(sid)
        _need(0 < length <= 68, "本机身份长度异常。")
        return hashlib.sha256(ct.string_at(sid, length)).hexdigest()
    finally:
        kernel.CloseHandle(token)


def _uuid(value):
    _need(type(value) is str and len(value) in (32, 36), "需要请求 UUID。")
    try:
        key = uuid.UUID(value)
    except ValueError:
        raise ValueError("请求 UUID 格式错误。") from None
    _need(value.lower() in (key.hex, str(key)), "请求 UUID 格式错误。")
    return key.hex


def _id(value, prefix):
    _need(
        type(value) is str and re.fullmatch(prefix + r"-[0-9a-f]{32}", value),
        "项目或审批编号无效。",
    )
    return value


def _rev(value):
    _need(type(value) is int and 0 < value < 2**53, "修订号必须是正整数。")
    return value


def _hash(value):
    _need(
        type(value) is str and re.fullmatch("[0-9a-f]{64}", value),
        "请核对 SHA-256 指纹。",
    )
    return value


def _text(value, size, field, optional=False):
    _need(
        type(value) is str
        and len(value) <= size
        and not _BAD.search(value)
        and (optional or value.strip()),
        f"{field}不能为空或超过 {size} 字，请核对内容。",
    )
    return value.strip()


def _scalar(value):
    if type(value) in (float, int):
        _need(-1e100 <= value <= 1e100, "变更值须为有限数值。")
        return value
    return _text(value, 1000, "变更值", True)


def _parameters(values):
    """Accept the name/value map and parameter rows displayed by the review pane."""
    _need(type(values) in (list, dict) and len(values) <= 128, "设计参数限 128 项。")
    if type(values) is dict:
        result = {_text(k, 160, "参数名称"): _scalar(v) for k, v in values.items()}
        _need(len(result) == len(values), "参数名称不能重复。")
        return result
    rows = []
    for row in values:
        _need(
            type(row) is dict
            and set(row) <= {"name", "label", "value", "before", "after", "unit", "why", "detail"}
            and ("name" in row or "label" in row)
            and ("value" in row or "after" in row),
            "请核对设计参数行字段。",
        )
        entry = {}
        for key, value in row.items():
            if key in ("name", "label"):
                entry[key] = _text(value, 160, "参数名称")
            elif key in ("unit", "why", "detail"):
                entry[key] = _text(value, 64 if key == "unit" else 1200, "参数说明", True)
            else:
                entry[key] = _scalar(value)
        rows.append(entry)
    return rows


def _has_control(value):
    return any(unicodedata.category(ch) in ("Cc", "Zl", "Zp") for ch in value)


def _valid_source_field(key, value):
    return (key in _LOCAL_SOURCE_LIMITS and type(value) is str
            and len(value) <= _LOCAL_SOURCE_LIMITS[key] + 64
            and not _BAD.search(value) and len(value.strip()) <= _LOCAL_SOURCE_LIMITS[key]
            and not _has_control(value))


def _normalize_local_source(raw, *, stored=False):
    _need(type(raw) is dict, "请提交本机原始文件位置对象。")
    result = {}
    for key, value in raw.items():
        if not _valid_source_field(key, value):
            # Older gates allowed tabs, newlines and C1 controls. Do not let
            # one such field block reads and corrections for the whole project.
            if stored and type(value) is str and _has_control(value):
                continue
            raise ValueError("本机原始文件位置含未知字段、无效文本或超长内容。")
        if value.strip():
            result[key] = value.strip()
    return result


def _extract_geometry_source_meta(geometry):
    """Ignore unrelated exporter metadata and keep the signed geometry pristine."""
    if type(geometry) is not dict or not ("sourceMeta" in geometry or "localSource" in geometry):
        return geometry, {}
    clean, defaults = geometry.copy(), {}
    for name in ("sourceMeta", "localSource"):
        meta = clean.pop(name, None)
        if type(meta) is dict:
            defaults.update({k: v.strip() for k, v in meta.items() if _valid_source_field(k, v) and v.strip()})
    return clean, defaults


def _stage_proposal(proposal):
    """Keep exporter defaults separate from the user's full replacement."""
    proposal = proposal.copy()
    if "expectedLocalSource" in proposal:
        _need("id" in proposal, "核对本机原始文件位置须指定原稿编号。")
        proposal["expectedLocalSource"] = _normalize_local_source(proposal["expectedLocalSource"])
    geometry, defaults = _extract_geometry_source_meta(proposal.get("geometry"))
    if geometry is not None:
        proposal["geometry"] = geometry
    if "localSource" not in proposal:
        return proposal, None, defaults
    raw = proposal.pop("localSource")
    explicit = _normalize_local_source(raw)
    # {} clears the whole form. An explicit blank also overrides its exporter default.
    if raw:
        explicit.update({k: v for k, v in defaults.items() if k not in raw})
    return proposal, explicit, {}


def _local_proposal(proposal):
    """Preserve the distinction through the service's sandbox pre-validation."""
    proposal, source, defaults = _stage_proposal(proposal)
    if source is not None:
        proposal["localSource"] = source
    elif defaults:
        proposal["geometry"]["sourceMeta"] = defaults
    return proposal


def _source_request(source, defaults, may_inherit, expected):
    # Keep legacy fingerprints stable. A snapshot affects replay, never the material seal.
    fields = {}
    if source is not None or defaults:
        fields["localSource"] = defaults if source is None else source
    if source and may_inherit:
        fields["replaceLocalSource"] = True
    if expected is not None:
        fields["expectedLocalSource"] = expected
    return fields


def _require_public_geometry(data):
    # Only the geometry root supports extracting local metadata. Nested fields
    # must never travel as layout/wave extensions, including in older records.
    if type(data) is dict:
        _need(not {"sourceMeta", "localSource", "expectedLocalSource"}.intersection(data),
              "交接几何不能包含本机原始文件位置。")
        data = data.values()
    elif type(data) is not list:
        return
    for child in data:
        if type(child) in (dict, list):
            _require_public_geometry(child)


def _check_geometry_params(params):
    _need(
        type(params) is dict and all(
            type(value) in (str, int) or (type(value) is float and math.isfinite(value))
            for value in params.values()
        ),
        "实例参数须为字典，参数值只接受文字或有限数值。",
    )


def _geometry(data):
    """Bound plain JSON and preserve coordinates verbatim. Never resolve names as paths."""
    _need(data is None or type(data) is dict, "几何须为 JSON 对象或空值。")
    count = 0
    text_bytes = 0

    def walk(value, depth=0, is_params=False):
        nonlocal count, text_bytes
        count += 1
        _need(depth <= 24 and count <= 600000, "几何嵌套过深或元素过多。")
        if is_params:
            _check_geometry_params(value)
        if type(value) is dict:
            for k, v in value.items():
                _text(k, 256, "几何字段")
                text_bytes += len(k.encode("utf-8"))
                _need(text_bytes <= _LIMIT, "几何超过 8 MiB，请缩小范围。")
                walk(v, depth + 1, not is_params and k == "params")
        elif type(value) is list:
            for child in value:
                walk(child, depth + 1)
        elif type(value) is str:
            _text(value, 65536, "几何说明", True)
            text_bytes += len(value.encode("utf-8"))
            _need(text_bytes <= _LIMIT, "几何超过 8 MiB，请缩小范围。")
        elif type(value) is float:
            _need(math.isfinite(value), "几何数值必须有限。")
        elif type(value) is int:
            _need(abs(value) < 2**53, "几何整数超出可精确表示的范围。")
        else:
            _need(value is None or type(value) is bool, "几何仅支持普通 JSON 数据。")

    walk(data)
    _require_public_geometry(data)
    encoded = _dump(data)
    _need(len(encoded.encode("utf-8")) <= _LIMIT, "几何超过 8 MiB，请缩小范围。")
    return encoded


def _check_confirmation(proposal):
    """Bind explicit re-verification to the request, never to reusable material."""
    confirmation = {}
    if "checksReverified" in proposal:
        _need(type(proposal["checksReverified"]) is bool, "请明确是否已重新核验。")
        confirmation["checksReverified"] = proposal.pop("checksReverified")
    if "checksVerifiedFor" in proposal:
        confirmation["checksVerifiedFor"] = _hash(proposal.pop("checksVerifiedFor"))
    return confirmation


def _reset_inherited_checks(previous, data, old_geo_sha, geo_sha, confirmation):
    if confirmation.get("checksReverified"):
        return
    # A geometry-only proof says nothing about separately declared design edits.
    declared_changed = (previous.get("parameters", []) != data.get("parameters", [])
                        or previous["changes"] != data["changes"])
    if not declared_changed and (geo_sha == old_geo_sha or confirmation.get("checksVerifiedFor") == geo_sha):
        return
    passed = {(c["name"], c["detail"]) for c in previous["checks"] if c["status"] == "passed"}
    for check in data["checks"]:
        if check["status"] == "passed" and (check["name"], check["detail"]) in passed:
            check["status"] = "unverified"


def _check_base_revision(db, project, base, data, geo_sha, confirmation):
    if base and any(c["status"] == "passed" for c in data["checks"]):
        parent = db.execute(
            f"SELECT {_COLUMNS} FROM accepted WHERE project=? AND sha=?", (project, base)
        ).fetchone()
        if parent:
            _reset_inherited_checks(_render(parent, base, []), data, parent["geometry_sha"], geo_sha, confirmation)


def _material(d):
    _need(type(d) is dict and set(d) <= _FIELDS, "设计提案字段无效。")
    if "replaceSourceHash" in d:
        _need("id" in d and d.get("sourceJob"), "替换来源必须指定旧候选和完整的新来源。")
        _hash(d["replaceSourceHash"])
    subject = _text(d.get("subject"), 80, "设计对象")
    normalized = unicodedata.normalize("NFKC", subject).casefold()
    _need(
        not re.search(r"[/\\:\r\n\t]", normalized) and ".." not in normalized and normalized != ".",
        "设计对象只用简短逻辑名，不能填写路径。",
    )
    data = dict(
        subject=subject,
        title=_text(d.get("title"), 160, "标题"),
        summary=_text(d.get("summary"), 6000, "变更摘要"),
        note=_text(d.get("note", ""), 4000, "补充说明", True),
        baseHash=d.get("baseHash", ""),
        sourceJob=d.get("sourceJob", ""),
        sourceRev=d.get("sourceRev", 0),
        sourceHash=d.get("sourceHash", ""),
        changes=[],
        checks=[],
    )
    # Old approvals did not include this field in their sealed material.
    if "parameters" in d:
        data["parameters"] = _parameters(d["parameters"])
    if data["baseHash"] != "":
        _hash(data["baseHash"])
    if data["sourceJob"] != "":
        _need(
            type(data["sourceJob"]) is str and re.fullmatch(r"W-[0-9]{1,16}", data["sourceJob"]),
            "来源任务号无效。",
        )
        _rev(data["sourceRev"])
        _hash(data["sourceHash"])
    else:
        _need(
            type(data["sourceRev"]) is int and data["sourceRev"] == 0 and data["sourceHash"] == "",
            "请同时提供来源任务、修订号和内容指纹。",
        )
    for group in ("changes", "checks"):
        rows = d.get(group, [])
        _need(type(rows) is list and len(rows) <= 128, "变更和核验各限 128 行。")
        for row in rows:
            _need(type(row) is dict, "请逐行提交变更和核验。")
            name = _text(row.get("name"), 160, "项目名称")
            if group == "changes":
                _need(
                    set(row) == {"name", "before", "after", "unit", "why"},
                    "请核对变更行字段。",
                )
                entry = dict(
                    name=name,
                    before=_scalar(row["before"]),
                    after=_scalar(row["after"]),
                    unit=_text(row["unit"], 64, "单位", True),
                    why=_text(row["why"], 1200, "原因", True),
                )
            else:
                _need(
                    set(row) == {"name", "status", "detail"}
                    and row["status"] in ("passed", "failed", "unverified"),
                    "核验行或状态不符合约定。",
                )
                entry = dict(
                    name=name,
                    status=row["status"],
                    detail=_text(row["detail"], 2000, "核验说明", True),
                )
            data[group].append(entry)
    _need(("id" in d) == ("rev" in d), "重提须带原候选编号及修订号。")
    if "id" in d:
        _id(d["id"], "D")
        _rev(d["rev"])
    return normalized, data, _geometry(d.get("geometry"))


def _seal(project, key, rev, material, geometry_sha):
    if "sourceDigest" in material:
        # Bind the local source chain without sending job IDs or rejected drafts to a peer.
        material = {k: v for k, v in material.items() if k not in (*_SOURCE, "sourceHistory")}
    return _sha(_dump(["aw.design.review.v1", project, key, rev, material, geometry_sha]))


def _sandbox_seal(project, key, rev, data, geo_sha):
    return _sha(_dump(["aw.design.sandbox.v1", project, key, rev, data, geo_sha]))


def _check_sketch_size(sketch):
    _require_public_geometry(sketch.get("geometry"))
    _need(
        len(_dump(sketch).encode("utf-8")) <= 4 * 1024 * 1024,
        "随单示意稿体积超过 4 MiB，请精简图形或拆分需求。",
    )


_SOURCE = ("sourceJob", "sourceRev", "sourceHash")


def _source_digest(material):
    return _sha(_dump([material[k] for k in _SOURCE] + [material.get("sourceHistory", [])]))


def _has_seats(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='design_seats' AND type='table'").fetchone()


def _metadata(db, project):
    if not _has_seats(db):
        return {}
    return {row["id"]: row for row in db.execute("SELECT * FROM design_seats WHERE project=?", (project,))}


def _has_sandboxes(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sandbox_sketches'"
    ).fetchone() is not None


def _local_sources(db, project, key=None, rev=None):
    # A read-only opening of an older gate must never create or migrate tables.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_sources'").fetchone():
        return {}
    query = "SELECT id,rev,payload FROM local_sources WHERE project=?"
    args = (project,)
    if key is not None:
        query += " AND id=?"
        args = (project, key)
    if rev is not None:
        query += " AND rev=?"
        args += (rev,)
    return {(row["id"], row["rev"]): _normalize_local_source(json.loads(row["payload"]), stored=True)
            for row in db.execute(query, args)}


def _local_source(db, project, key, rev):
    return _local_sources(db, project, key, rev).get((key, rev), {})


def _write_local_source(db, project, key, rev, source, now):
    if source:
        db.execute("INSERT OR REPLACE INTO local_sources VALUES(?,?,?,?,?)",
                   (project, key, rev, _dump(source), now))
    else:
        db.execute("DELETE FROM local_sources WHERE project=? AND id=? AND rev=?", (project, key, rev))


def _revision_local_source(db, project, old, geometry, geo_sha, source, defaults, expected):
    """Check mutable annotations under the same write lock as the revision pin."""
    if source is not None and expected is None:
        return source
    current = _local_source(db, project, old["id"], old["rev"])
    if expected is not None:
        _fresh(current == expected, "本地源文件标注已在其他窗口更新，请刷新核对后再提交。")
    if source is not None:
        return source
    if old["geometry_sha"] == geo_sha:
        return current
    if geo_sha == _sha("null"):
        return {}
    # Adding a first attachment can fill in existing annotations. Replacing or
    # removing an attachment must not attach the old file paths to new evidence.
    if old["geometry_sha"] == _sha("null"):
        return {**current, **defaults}
    # A CSV changes the combined seal without replacing the drawing. Preserve
    # its latest local locators, never the previous waveform's paths or corner.
    if any(key in geometry for key in ("schematic", "layout", "shapes")):
        _fresh(_sha(old["geometry"]) == old["geometry_sha"], "几何摘要不匹配，请先核对原件。")
        previous = json.loads(old["geometry"])
        previous.pop("wave", None)
        if previous == {k: v for k, v in geometry.items() if k != "wave"}:
            drawing = {k: current[k] for k in ("libCellView", "designPath", "geometryFile") if k in current}
            return {**defaults, **drawing}
    return defaults


def _stage_local_source(db, project, key, rev, base, source, defaults, now):
    """Resolve first-draft defaults and move the annotation to the new live revision."""
    if source is None:
        source = {}
        if base:
            # Pre-collaboration approvals have no seat and are local by default.
            prior = db.execute(
                """SELECT l.payload FROM accepted a JOIN local_sources l USING(project,id,rev)
                   LEFT JOIN design_seats s USING(project,id)
                   WHERE a.project=? AND a.sha=? AND coalesce(s.origin,'local')='local'""", (project, base)
            ).fetchone()
            if prior:
                previous = _normalize_local_source(json.loads(prior["payload"]), stored=True)
                source = {k: previous[k] for k in ("libCellView", "designPath") if k in previous}
        source.update(defaults)
    if rev > 1:
        # A candidate or sandbox is replaced in place. Approved majors have distinct IDs.
        db.execute("DELETE FROM local_sources WHERE project=? AND id=? AND rev<?", (project, key, rev))
    if source:
        _write_local_source(db, project, key, rev, source, now)
    return source


def _decorate(item, seat, major):
    item.update(domain=seat["domain"] if seat else "", ownerId=seat["owner_id"] if seat else "",
                ownerName=seat["owner_name"] if seat else "", origin=seat["origin"] if seat else "local",
                shared=bool(seat and seat["shared"]), major=(seat and seat["major"]) or major)
    if item["origin"] == "peer":
        item.pop("localSource", None)
    return item


def _assign(db, project, key, subject, domain, member, origin="local", shared=False, major=0):
    db.execute("INSERT OR REPLACE INTO design_seats VALUES(?,?,?,?,?,?,?,?,?)",
               (key, project, subject, domain, member.get("memberId", ""), member.get("name", ""),
                origin, int(shared), major))


def _authority(db, project, subject, requested, member):
    _need(isinstance(requested, str) and (not requested or requested in DOMAINS), "请选择有效的职责域。")
    record = db.execute(
        "SELECT * FROM design_seats WHERE project=? AND subject=? ORDER BY rowid DESC LIMIT 1",
        (project, subject),
    ).fetchone()
    locked = record["domain"] if record else ""
    domains = member["domains"] if member is not None else list(DOMAINS)
    domain = locked or requested or (domains[0] if member and domains else "")
    if ((record and record["origin"] == "peer") or (requested and domain != requested)
            or (member is not None and domain not in domains)
            or (record and record["owner_id"] and record["owner_id"] != (member or {}).get("memberId"))):
        owner = (record and record["owner_name"]) or (member or {}).get("owners", {}).get(domain, "该域负责人")
        raise Conflict(f"该设计由 {DOMAINS.get(domain, '其他职责域')}·{owner} 负责，你不能直接修改对方设计，"
                       "请在审阅页点选对象发起协同需求单。")
    return domain


def _inherit(previous, current, proof, at):
    """The service verifies the chosen job. This transaction pins the prior source and edit."""
    if proof is not None:
        _fresh(proof in (previous["sha"], previous["sourceHash"]), "原审阅材料或来源指纹已变化，请刷新。")
    history = list(previous.get("sourceHistory", []))
    old = {k: previous[k] for k in _SOURCE}
    if old["sourceJob"]:
        if not current["sourceJob"]:
            current.update(old)
        elif current["sourceJob"] != old["sourceJob"]:
            _fresh(proof is not None, "改用其他工作卡须确认原材料或来源指纹。")
        if any(old[k] != current[k] for k in _SOURCE):
            history.append(dict(old, rev=previous["rev"], sha=previous["sha"], at=at))
            _fresh(
                all(
                    prior["sourceJob"] != current["sourceJob"] or prior["sourceRev"] < current["sourceRev"]
                    for prior in history
                ),
                "请勿将已替代版本重新作为审阅来源。",
            )
    elif current["sourceJob"]:
        _fresh(proof == previous["sha"], "原候选没有绑定工作卡，请明确核对原材料指纹。")
    if history:
        current["sourceHistory"] = history


def _baseline(db, project, subject):
    row = db.execute(
        "SELECT sha FROM accepted WHERE project=? AND subject=? ORDER BY rowid DESC LIMIT 1",
        (project, subject),
    ).fetchone()
    return row["sha"] if row else ""


def _render(row, current, feedback, *, detail=False, local_source=None):
    data = json.loads(row["material"])
    publisher = data.pop("_publisherProject", "") if type(data) is dict else ""
    _fresh(
        type(data) is dict
        and type(data.get("subject")) is str
        and unicodedata.normalize("NFKC", data["subject"]).casefold() == row["subject"]
        and data.get("baseHash") == row["base_hash"]
        and row["sha"] == _seal(publisher or row["project"], row["id"], row["rev"], data, row["geometry_sha"])
        and (publisher or "sourceDigest" not in data or data["sourceDigest"] == _source_digest(data)),
        "材料摘要不匹配，请先核对本机记录。",
    )
    if publisher:
        data.update(sourceJob="", sourceRev=0, sourceHash="")
        data.pop("sourceHistory", None)
    else:
        data["localSource"] = local_source or {}
    data.pop("sourceDigest", None)
    data.pop("domainPin", None)
    if detail:
        _fresh(
            _sha(row["geometry"]) == row["geometry_sha"],
            "几何摘要不匹配，请先核对原件。",
        )
        data["geometry"] = json.loads(row["geometry"])
    states = {line["status"] for line in data["checks"]}
    verification = "failed" if "failed" in states else ("passed" if states == {"passed"} else "unverified")
    return dict(
        **data,
        id=row["id"],
        projectId=row["project"],
        rev=row["rev"],
        sha=row["sha"],
        state=row["state"],
        at=row["created"],
        updatedAt=row["updated"],
        feedback=feedback,
        hasGeometry=row["geometry_sha"] != _sha("null"),
        geometryHash=row["geometry_sha"],
        currentHash=current,
        isCurrent=row["state"] == "approved" and row["sha"] == current,
        verification=verification,
        materialOnly=True,
        engineeringApproved=False,
        notice={
            "failed": "仍有检查未通过。",
            "unverified": "仍有项目未验证。",
            "passed": "检查状态来自所提交的记录。",
        }[verification]
        + "仅接收本机材料，不代表工程签核或写入实际设计。",
    )


def _render_sandbox(row, *, detail=False, local_source=None):
    data = json.loads(row["material"])
    _fresh(
        type(data) is dict
        and type(data.get("subject")) is str
        and unicodedata.normalize("NFKC", data["subject"]).casefold() == row["subject"]
        and row["sha"] == _sandbox_seal(row["project"], row["id"], row["rev"], data, row["geometry_sha"]),
        "沙盒稿摘要不匹配，请先核对本机记录。",
    )
    item = dict(
        id=row["id"],
        projectId=row["project"],
        subject=data["subject"],
        subjectKey=row["subject"],
        domain=row["domain"],
        rev=row["rev"],
        major=0,
        sha=row["sha"],
        baseHash=data["baseHash"],
        basisSha=row["basis_sha"],
        title=data["title"],
        summary=data["summary"],
        changes=data["changes"],
        parameters=data["parameters"],
        checks=data["checks"],
        note=data["note"],
        sourceJob=data.get("sourceJob", ""),
        sourceRev=data.get("sourceRev", 0),
        sourceHash=data.get("sourceHash", ""),
        hasGeometry=row["geometry_sha"] != _sha(b"null"),
        createdAt=row["created"],
        updatedAt=row["updated"],
        state="sandbox",
        origin="sandbox",
        localSource=local_source or {},
        sandbox=True,
        shared=False,
        isCurrent=False,
        feedback=[],
    )
    if detail:
        _fresh(_sha(row["geometry"]) == row["geometry_sha"], "几何摘要不匹配，请先核对原件。")
        item.update(geometry=json.loads(row["geometry"]), geometryHash=row["geometry_sha"])
    return item


def _wave_digests(geometry):
    if geometry is None:
        return ()
    _need(type(geometry) is dict, "无法核实材料附件，请先核对审阅记录。")
    if "wave" not in geometry:
        return ()
    wave = geometry["wave"]
    _need(
        type(wave) is dict and wave.get("schema") == "aw.core.wave.v1",
        "无法核实波形摘要，已停止清理。",
    )
    return _hash(wave.get("digest")), _sha(_dump(wave))


def _feedback(db, project, key=None):
    query = "SELECT id,rev,sha,decision,note,summary,at FROM feedback WHERE project=?"
    args = (project,)
    if key is not None:
        query += " AND id=?"
        args = (project, key)
    rows = {}
    for event in db.execute(query + " ORDER BY rowid", args):
        rows.setdefault(event["id"], []).append(dict(event))
    return rows


def _request(db, key, fingerprint, project):
    old = db.execute("SELECT digest,response FROM requests WHERE request_id=?", (key,)).fetchone()
    if old:
        _fresh(fingerprint == old["digest"], "同一请求编号的内容已改变，请重新核对。")
        result = json.loads(old["response"])
        if "localSource" in result:
            result["localSource"] = _local_source(db, project, result["id"], result["rev"])
        return result


def _record_response(db, request, digest, result):
    # Mutable paths belong only in local_sources, never in append-only receipts.
    receipt = dict(result, localSource={}) if "localSource" in result else result
    db.execute("INSERT INTO requests VALUES(?,?,?)", (request, digest, _dump(receipt)))
    return result


def _redact_legacy_receipts(db):
    # Schema upgrade, including the trigger change, is atomic with the first write.
    db.execute("DROP TRIGGER IF EXISTS requests_UPDATE")
    db.execute("""UPDATE requests SET response=json_set(response,'$.localSource',json('{}'))
                  WHERE json_type(response,'$.localSource') IS NOT NULL""")
    _protect_table(db, "requests", "UPDATE")
    # Only live revisions can retain paths, including after a project was deleted.
    db.execute("""DELETE FROM local_sources WHERE NOT EXISTS (
                  SELECT 1 FROM candidates m WHERE m.project=local_sources.project
                      AND m.id=local_sources.id AND m.rev=local_sources.rev
                  UNION ALL SELECT 1 FROM accepted m WHERE m.project=local_sources.project
                      AND m.id=local_sources.id AND m.rev=local_sources.rev
                  UNION ALL SELECT 1 FROM sandbox_sketches m WHERE m.project=local_sources.project
                      AND m.id=local_sources.id AND m.rev=local_sources.rev)""")
    db.execute("PRAGMA user_version=2")


def _answer(db, request, digest, item):
    # Sandbox summaries have no geometry or feedback history. Keep approvals compact.
    fields = (
        "id",
        "projectId",
        "subject",
        "title",
        "rev",
        "sha",
        "baseHash",
        "state",
        "updatedAt",
        "verification",
        "materialOnly",
        "engineeringApproved",
        "hasGeometry",
        "notice",
    )
    result = dict(ok=True, **(item if item.get("sandbox") else {k: item[k] for k in fields}))
    return _record_response(db, request, digest, result)


class ReviewGate:
    """One private SQLite authority per account. Subject names are data, never path components."""

    def __init__(self, root: Path):
        self.root = Path(os.path.abspath(root))
        _need(
            self.root.parent != self.root and not self.root.drive.startswith("\\\\"),
            "请使用私有本机目录。",
        )
        self.db = self.root / "design.sqlite3"
        self._account = _owner()
        self._wave_preview = OrderedDict()
        self._wave_lock = threading.Lock()
        self.identity = lambda project: None
        self.wal = False

    @contextmanager
    def _open(self, write=False):
        try:
            for path in (*reversed(self.root.parents), self.root):
                try:
                    st = path.lstat()
                except FileNotFoundError:
                    if not write:
                        yield None
                        return
                    path.mkdir(mode=0o700, exist_ok=True)
                    st = path.lstat()
                _need(
                    stat.S_ISDIR(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 0x400,
                    "材料目录不能使用链接或重定向。",
                )
            if hasattr(os, "geteuid"):
                _need(
                    st.st_uid == os.geteuid() and not st.st_mode & 0o022,
                    "请使用本账号独立可写的材料目录。",
                )
            for suffix in ("", "-journal", "-wal", "-shm"):
                path = self.db.with_name(self.db.name + suffix)
                try:
                    info = sqlite_file_stat(path, suffix)
                except FileNotFoundError:
                    continue
                _need(
                    stat.S_ISREG(info.st_mode)
                    and info.st_nlink == 1
                    and not getattr(info, "st_file_attributes", 0) & 0x400
                    and (not hasattr(os, "geteuid") or info.st_uid == os.geteuid()),
                    "材料库或日志文件归属、类型异常。",
                )
            if not self.db.exists() and not write:
                yield None
                return
            mode = "rwc" if write else "ro"
            with (
                closing(sqlite3.connect(self.db.as_uri() + "?mode=" + mode, uri=True, timeout=5)) as db,
                db,
            ):
                db.row_factory = sqlite3.Row
                if self.wal and write:
                    with _WAL_SETUP:
                        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                            if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                                _need(db.execute("PRAGMA application_id").fetchone()[0] == _ID
                                      and db.execute("PRAGMA user_version").fetchone()[0] in (1, 2)
                                      and db.execute("SELECT 1 FROM gate_owner WHERE owner=?",
                                                     (self._account,)).fetchone(), "材料库身份不符。")
                            _need(db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal",
                                  "无法启用材料库 WAL。")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                app = db.execute("PRAGMA application_id").fetchone()[0]
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if (
                    not app
                    and not version
                    and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                ):
                    if not write:
                        yield None
                        return
                    for stmt in _DDL:
                        db.execute(stmt)
                    for table in ("accepted", "feedback", "requests", "gate_owner"):
                        for op in ("UPDATE", "DELETE"):
                            _protect_table(db, table, op)
                    db.execute("INSERT INTO gate_owner VALUES(?)", (self._account,))
                    db.execute(f"PRAGMA application_id={_ID}")
                    db.execute("PRAGMA user_version=2")
                else:
                    _need(app == _ID and version in (1, 2), "材料库版本不匹配，请核对备份。")
                    _need(
                        db.execute("SELECT 1 FROM gate_owner WHERE owner=?", (self._account,)).fetchone(),
                        "此材料目录属于其他本机账号。",
                    )
                if write:
                    db.execute(_SEATS)
                    db.execute(_SANDBOXES)
                    db.execute(_LOCAL_SOURCES)
                    if version == 1:
                        _redact_legacy_receipts(db)
                yield db
        except (OSError, sqlite3.Error, json.JSONDecodeError) as exc:
            if isinstance(exc, sqlite3.Error) and sqlite_busy(exc):
                raise StorageError("材料库正在写入，请稍后重试原请求。") from None
            if isinstance(exc, sqlite3.IntegrityError):
                raise Conflict("本机审批已更新，请刷新并核对当前版本。") from None
            raise StorageError("材料库暂不可用，请核对当前账号、文件及存储空间。") from None

    def delete_project(self, project_id):
        project = _id(project_id, "P")
        # SQLite rolls the DDL back with the deletes if any part fails.
        with self._open(write=True) as db:
            for table in ("accepted", "feedback"):
                db.execute(f"DROP TRIGGER IF EXISTS {table}_DELETE")
            for table in ("candidates", "accepted", "feedback", "design_seats", "sandbox_sketches", "local_sources"):
                db.execute(f"DELETE FROM {table} WHERE project=?", (project,))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='design_sandboxes'").fetchone():
                db.execute("DELETE FROM design_sandboxes WHERE project=?", (project,))
            for table in ("accepted", "feedback"):
                _protect_table(db, table, "DELETE")
        with self._wave_lock:
            self._wave_preview.pop(project, None)

    def accepted_pins(self):
        """Collect only immutable pins. Release the read transaction before any file I/O."""
        with self._open() as db:
            if db is None:
                return []
            return [dict(row) for row in db.execute(
                "SELECT project AS projectId,id,rev,sha,state FROM accepted"
            )]

    def _receipt(self, rid, digest, project):
        """Check before live source/seat validation. Writers check again under BEGIN IMMEDIATE."""
        with self._open() as db:
            return _request(db, rid, digest, project) if db is not None else None

    @contextmanager
    def shared_sources(self, project_id):
        project = _id(project_id, "P")
        cache = {}
        previous = getattr(_SHARED_SOURCES, "active", None)
        _SHARED_SOURCES.active = (self, project, cache)
        try:
            yield
        finally:
            _SHARED_SOURCES.active = previous

    def _active_cache(self, project):
        shared = getattr(_SHARED_SOURCES, "active", None)
        return shared[2] if shared and shared[0] is self and shared[1] == project else None

    def _project_sources(self, db, project, *, latest=None):
        cached = self._active_cache(project)
        if cached is not None:
            if latest is not None:
                cached["latest"] = latest
            if "rows" not in cached:
                cached["rows"] = _local_sources(db, project)
            return cached["rows"]
        return _local_sources(db, project)

    def view(self, project_id):
        project = _id(project_id, "P")
        with self._open() as db:
            if db is None:
                return []
            first = list(
                db.execute(
                    f"SELECT {_COLUMNS} FROM candidates WHERE project=? ORDER BY updated DESC",
                    (project,),
                )
            )
            accepted = list(
                db.execute(
                    f"SELECT {_COLUMNS} FROM accepted WHERE project=? ORDER BY rowid DESC",
                    (project,),
                )
            )
            seats = _metadata(db, project)
            accepted.sort(key=lambda r: seats[r["id"]]["major"] if r["id"] in seats else 0, reverse=True)
            latest = {}
            for row in accepted:
                latest.setdefault(row["subject"], row["sha"])
            totals, number = {}, {}
            for row in reversed(accepted):
                subject = row["subject"]
                totals[subject] = totals.get(subject, 0) + 1
                number[row["id"]] = totals[subject]
            comments = _feedback(db, project)
            sources = self._project_sources(db, project, latest=latest)
            return [
                _decorate(
                    _render(row, latest.get(row["subject"], ""), comments.get(row["id"], []),
                            local_source=sources.get((row["id"], row["rev"]))),
                    seats.get(row["id"]), number.get(row["id"], totals.get(row["subject"], 0) + 1),
                )
                for row in first + accepted
            ]

    def save_sandbox(self, project_id, sketch, request_id):
        return self.stage_sandbox(project_id, sketch, request_id)

    def stage_sandbox(self, project_id, proposal, request_id):
        """Keep speculative work out of the subject locks and the approval ledger."""
        project, rid = _id(project_id, "P"), _uuid(request_id)
        _need(type(proposal) is dict, "请提交本机沙盒稿。")
        proposal, source, defaults = _stage_proposal(proposal)
        expected = proposal.pop("expectedLocalSource", None)
        domain = proposal.pop("domain", "")
        _need(type(domain) is str and domain in DOMAINS, "请选择沙盒推演的职责域。")
        basis_sha = proposal.pop("basisSha", "")
        if basis_sha != "":
            _hash(basis_sha)
        key = _id(proposal.pop("id"), "S") if "id" in proposal else None
        _need(key or not {"rev", "sha"}.intersection(proposal), "指定沙盒修订号或指纹须同时提供原稿编号。")
        expected_rev = _rev(proposal.pop("rev")) if "rev" in proposal else None
        expected_sha = _hash(proposal.pop("sha")) if "sha" in proposal else None
        proposal.setdefault("parameters", [])
        confirmation = _check_confirmation(proposal)
        subject, data, geometry = _material(proposal)
        geo_sha = _sha(geometry)
        request = ["stage_sandbox", project, key, domain, basis_sha, data, geo_sha]
        if confirmation:
            request.append(confirmation)
        if expected_rev is not None or expected_sha is not None:
            request.extend((expected_rev, expected_sha))
        base = data["baseHash"] or basis_sha
        source_request = _source_request(source, defaults, key or base, expected)
        if source_request:
            request.append(source_request)
        digest = _sha(_dump(request))
        if key and expected_rev is None and expected_sha is None:
            # Legacy collaboration clients omitted pins on their first edit only.
            # Treat it as rev=1 inside the transaction, never as a blind overwrite.
            replay = self._receipt(rid, digest, project)
            if replay:
                return replay
            _fresh(self.identity(project), "更新沙盒稿请提供原修订号或指纹。")
            expected_rev = 1
        with self._open(write=True) as db:
            replay = _request(db, rid, digest, project)
            if replay:
                return replay
            now = _now()
            if key:
                old = db.execute(
                    f"SELECT {_SANDBOX_COLUMNS},geometry FROM sandbox_sketches WHERE id=? AND project=?",
                    (key, project),
                ).fetchone()
                _fresh(old, "当前项目没有这份本机沙盒稿。")
                _fresh(
                    (expected_rev is None or old["rev"] == expected_rev)
                    and (expected_sha is None or old["sha"] == expected_sha),
                    "沙盒稿已在其他窗口更新，请刷新后核对最新版本。",
                )
                source = _revision_local_source(
                    db, project, old, proposal.get("geometry"), geo_sha, source, defaults, expected
                )
                _reset_inherited_checks(_render_sandbox(old), data, old["geometry_sha"], geo_sha, confirmation)
                rev, created = _rev(old["rev"] + 1), old["created"]
            else:
                _check_base_revision(db, project, base, data, geo_sha, confirmation)
                key, rev, created = "S-" + uuid.uuid4().hex, 1, now
            sha = _sandbox_seal(project, key, rev, data, geo_sha)
            db.execute(
                f"INSERT OR REPLACE INTO sandbox_sketches({_SANDBOX_COLUMNS},geometry) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, project, subject, domain, rev, sha, basis_sha, _dump(data), geo_sha,
                 created, now, geometry.encode("utf-8")),
            )
            row = db.execute(
                f"SELECT {_SANDBOX_COLUMNS} FROM sandbox_sketches WHERE id=?", (key,)
            ).fetchone()
            local = _stage_local_source(db, project, key, rev, base, source, defaults, now)
            return _answer(db, rid, digest, _render_sandbox(row, local_source=local))

    def list_sandboxes(self, project_id):
        project = _id(project_id, "P")
        with self._open() as db:
            if not _has_sandboxes(db):
                return []
            return self._sandbox_rows(db, project, self._project_sources(db, project))

    @staticmethod
    def _sandbox_rows(db, project, sources=None):
        if not _has_sandboxes(db):
            return []
        if sources is None:
            sources = _local_sources(db, project)
        return [
            _render_sandbox(row, local_source=sources.get((row["id"], row["rev"])))
            for row in db.execute(
                f"SELECT {_SANDBOX_COLUMNS} FROM sandbox_sketches WHERE project=? ORDER BY updated DESC",
                (project,),
            )
        ]

    def sandbox_detail(self, project_id, sandbox_id):
        project, key = _id(project_id, "P"), _id(sandbox_id, "S")
        with self._open() as db:
            _fresh(_has_sandboxes(db), "当前项目没有这份本机沙盒稿。")
            row = db.execute(
                "SELECT * FROM sandbox_sketches WHERE project=? AND id=?", (project, key)
            ).fetchone()
            _fresh(row, "当前项目没有这份本机沙盒稿。")
            cached = self._active_cache(project)
            local = (cached["rows"].get((key, row["rev"]))
                     if cached and "rows" in cached else _local_source(db, project, key, row["rev"]))
            return _render_sandbox(row, detail=True, local_source=local)

    def delete_sandbox(self, project_id, sandbox_id, request_id=None, *, rev=None, sha=None):
        project, key = _id(project_id, "P"), _id(sandbox_id, "S")
        if rev is not None:
            _rev(rev)
        if sha is not None:
            _hash(sha)
        rid = _uuid(request_id) if request_id is not None else None
        digest = _sha(_dump(["delete_sandbox", project, key, rev, sha]))
        with self._open(write=True) as db:
            if rid:
                replay = _request(db, rid, digest, project)
                if replay:
                    return replay
            if rev is not None or sha is not None:
                old = db.execute(
                    "SELECT rev,sha FROM sandbox_sketches WHERE project=? AND id=?", (project, key)
                ).fetchone()
                _fresh(
                    old and (rev is None or old["rev"] == rev) and (sha is None or old["sha"] == sha),
                    "沙盒稿已变化或已删除，请刷新后重试。",
                )
            db.execute("DELETE FROM sandbox_sketches WHERE project=? AND id=?", (project, key))
            db.execute("DELETE FROM local_sources WHERE project=? AND id=?", (project, key))
            result = dict(ok=True, id=key)
            return _record_response(db, rid, digest, result) if rid else result

    def sketch_envelope(self, project_id, sandbox_id):
        local = self.sandbox_detail(project_id, sandbox_id)
        sketch = {key: local[key] for key in SKETCH_FIELDS}
        if local.get("checks"):
            sketch["checks"] = local["checks"]
        base_sha = local.get("baseHash") or local.get("basisSha")
        if base_sha:
            sketch["baseHash"] = base_sha
        _check_sketch_size(sketch)
        return sketch

    @contextmanager
    def wave_references(self, project_id, *, reserve=False):
        """Include local sketches and hold BEGIN IMMEDIATE through confirmed cleanup."""
        project = _id(project_id, "P")
        with self._open(write=reserve) as db:
            if db is None:
                yield frozenset()
                return
            tables = ["candidates", "accepted"]
            if _has_sandboxes(db):
                tables.append("sandbox_sketches")
            # Polling a large project must not decode all drawings every few seconds.
            # The material SHA binds its geometry SHA. This shortcut is preview-only.
            if not reserve:
                keys = frozenset(
                    row["sha"]
                    for table in tables
                    for row in db.execute(f"SELECT sha FROM {table} WHERE project=?", (project,))
                )
                with self._wave_lock:
                    cached = self._wave_preview.get(project)
                    if cached and cached[0] == keys:
                        self._wave_preview.move_to_end(project)
                    else:
                        cached = None
                if cached:
                    yield cached[1]
                    return
            references = set()
            for table in tables:
                for row in db.execute(f"SELECT * FROM {table} WHERE project=?", (project,)):
                    if table == "sandbox_sketches":
                        item = _render_sandbox(row, detail=True)
                    else:
                        item = _render(row, "", [], detail=True)
                    references.update(_wave_digests(item["geometry"]))
            result = frozenset(references)
            if not reserve:
                with self._wave_lock:
                    self._wave_preview[project] = keys, result
                    self._wave_preview.move_to_end(project)
                    if len(self._wave_preview) > 16:
                        self._wave_preview.popitem(last=False)
            yield result

    def detail(self, project_id, id, rev=None):
        project, key = _id(project_id, "P"), _id(id, "D")
        if rev is not None:
            _rev(rev)
        with self._open() as db:
            _fresh(db is not None, "当前项目没有这份材料。")
            row = db.execute(
                """SELECT *, NULL AS ordinal FROM candidates WHERE project=? AND id=?
                   UNION ALL SELECT *, rowid AS ordinal FROM accepted WHERE project=? AND id=?""",
                (project, key, project, key),
            ).fetchone()
            _fresh(row, "当前项目没有这份材料。")
            _fresh(rev is None or row["rev"] == rev, "候选内容已更新，旧稿仅保留审批反馈。")
            prior = db.execute(
                """SELECT count(*) FROM accepted WHERE project=? AND subject=?
                               AND (? IS NULL OR rowid < ?)""",
                (project, row["subject"], row["ordinal"], row["ordinal"]),
            ).fetchone()[0]
            seat = db.execute(
                "SELECT * FROM design_seats WHERE project=? AND id=?", (project, key)
            ).fetchone() if _has_seats(db) else None
            cached = self._active_cache(project)
            current = (cached["latest"].get(row["subject"], "")
                       if cached and "latest" in cached else _baseline(db, project, row["subject"]))
            if seat and seat["origin"] == "peer":
                current = db.execute(
                    """SELECT a.sha FROM accepted a JOIN design_seats s USING(id,project,subject)
                       WHERE project=? AND subject=? ORDER BY s.major DESC LIMIT 1""",
                    (project, row["subject"]),
                ).fetchone()[0]
            source = (cached["rows"].get((key, row["rev"]))
                      if cached and "rows" in cached else _local_source(db, project, key, row["rev"]))
            return _decorate(
                _render(
                    row,
                    current,
                    _feedback(db, project, key).get(key, []),
                    detail=True,
                    local_source=source,
                ),
                seat, prior + 1,
            )

    def update_local_source(self, project_id, item_id, rev, local_source, request_id, expected_local_source=None):
        project, key = _id(project_id, "P"), _id(item_id, "[DS]")
        rid, rev = _uuid(request_id), _rev(rev)
        source = _normalize_local_source(local_source)
        request = ["updateLocalSource", project, key, rev, source]
        expected = None if expected_local_source is None else _normalize_local_source(expected_local_source)
        if expected is not None:
            request.append({"expectedLocalSource": expected})
        digest = _sha(_dump(request))
        with self._open(write=True) as db:
            replay = _request(db, rid, digest, project)
            if replay:
                return replay
            if key.startswith("S-"):
                row = db.execute("SELECT rev FROM sandbox_sketches WHERE project=? AND id=?",
                                 (project, key)).fetchone()
            else:
                row = db.execute(
                    """SELECT rev,material FROM candidates WHERE project=? AND id=?
                       UNION ALL SELECT rev,material FROM accepted WHERE project=? AND id=?""",
                    (project, key, project, key),
                ).fetchone()
                seat = db.execute("SELECT origin FROM design_seats WHERE project=? AND id=?",
                                  (project, key)).fetchone()
                peer = (seat and seat["origin"] == "peer") or (row and "_publisherProject" in json.loads(row["material"]))
                _fresh(not peer, "同事的交接版为只读，不能修改本机原始文件位置。")
            _fresh(row and row["rev"] == rev, "当前项目没有这份材料或修订号已变化，请刷新后重新核对。")
            if expected is not None:
                _fresh(_local_source(db, project, key, rev) == expected, "本机原始文件位置已在其他窗口更新，请刷新后核对。")
            _write_local_source(db, project, key, rev, source, _now())
            return _record_response(db, rid, digest, dict(ok=True, id=key, rev=rev, localSource=source))

    def bind_existing(self, project, member):
        """Claim unassigned V1.0/1.1 objects once. Never transfer existing provenance."""
        if not self.db.is_file() or not member["domains"]:
            return
        with self._open(write=True) as db:
            for row in db.execute(
                """SELECT id,subject FROM accepted WHERE project=?
                   UNION ALL SELECT id,subject FROM candidates WHERE project=?""", (project, project)
            ).fetchall():
                old = db.execute(
                    "SELECT * FROM design_seats WHERE project=? AND id=?", (project, row["id"])
                ).fetchone()
                if not old or (not old["owner_id"] and old["origin"] == "local"):
                    domain = (old and old["domain"]) or member["domains"][0]
                    _assign(db, project, row["id"], row["subject"], domain, member)

    def publication(self, project, key, rev, sha, *, record=None):
        """An approved, allowlisted envelope. Never include decisions, local jobs or UI state."""
        _id(key, "D")
        member = self.identity(project)
        _fresh(member, "请先开启内网协同。")
        item = record or self.detail(project, key, rev)
        _fresh((project, key, rev, sha) == (item["projectId"], item["id"], item["rev"], item["sha"]),
               "图纸摘要已变化。")
        with self._open() as db:
            subject = unicodedata.normalize("NFKC", item["subject"]).casefold()
            domain = _authority(db, project, subject, item["domain"], member)
            _fresh(item["ownerId"] == member["memberId"] and item["origin"] == "local", "只能交接自己的图纸。")
            table = "accepted" if item["state"] == "approved" else "candidates"
            row = db.execute(f"SELECT material FROM {table} WHERE project=? AND id=? AND rev=? AND sha=?",
                             (project, key, rev, sha)).fetchone()
            _fresh(row, "图纸已更新。")
            data = json.loads(row["material"])
            if "sourceDigest" in data:
                for field in (*_SOURCE, "sourceHistory"):
                    data.pop(field, None)
            elif any(data.get(k) for k in _SOURCE) or data.get("sourceHistory"):
                # Legacy approvals sealed the raw job fields, so removing them would invalidate the SHA.
                raise Conflict("旧版任务关联图纸含本机工作号，请基于该版修订批准新里程碑后再交接。")
            _require_public_geometry(item["geometry"])
            return dict(id=key, rev=rev, sha=sha, major=item["major"], projectId=project,
                        domain=domain, state="approved", shared=True, material=data,
                        geometry=item["geometry"], geometryHash=item["geometryHash"])

    def mark_published(self, project, key, rev, sha):
        """Recheck the immutable approval in the marking transaction, without decoding geometry again."""
        member = self.identity(project)
        with self._open(write=True) as db:
            row = db.execute("""SELECT subject,domain,owner_id,origin FROM accepted
                                JOIN design_seats USING(project,id,subject)
                                WHERE project=? AND id=? AND rev=? AND sha=?""", (project, key, rev, sha)).fetchone()
            _fresh(row and member and row["origin"] == "local" and row["owner_id"] == member["memberId"],
                   "只能交接自己已批准的里程碑。")
            _authority(db, project, row["subject"], row["domain"], member)
            db.execute("UPDATE design_seats SET shared=1 WHERE project=? AND id=? AND shared=0", (project, key))

    def receive(self, project, payload, member):
        """Verify the complete approval pin before inserting an immutable, read-only milestone."""
        _id(project, "P")
        _need(type(payload) is dict and set(payload) == {
            "id", "rev", "sha", "major", "projectId", "domain", "state", "shared",
            "material", "geometry", "geometryHash",
        }, "交接材料字段不完整。")
        domain = payload["domain"]
        _fresh(domain in member["domains"] and payload["shared"] is True and payload["state"] == "approved",
               "只有该职责域的负责人能交接已批准的图纸。")
        key, rev, major = _id(payload["id"], "D"), _rev(payload["rev"]), _rev(payload["major"])
        publisher = _id(payload["projectId"], "P")
        _fresh(publisher == member["projectId"], "交接图纸来源项目不符。")
        data = payload["material"]
        _need(type(data) is dict, "交接内容无效。")
        public = data.copy()
        if "domainPin" in public:
            _fresh(public.pop("domainPin") == [domain, member["memberId"]], "图纸归属不符。")
        committed = "sourceDigest" in public
        if committed:
            _hash(public.pop("sourceDigest"))
            _need(not set(public).intersection(_SOURCE), "不能传输本机任务字段。")
        history = public.pop("sourceHistory", None)
        if history is not None:
            # Legacy signed records can contain only immutable source pins, never text or drafts.
            _need(not committed and type(history) is list and len(history) <= 2048, "历史来源格式无效。")
            for pin in history:
                _need(type(pin) is dict and set(pin) == {*_SOURCE, "rev", "sha", "at"}
                      and re.fullmatch(r"W-[0-9]{1,16}", pin["sourceJob"]), "历史来源无效。")
                _hash(pin["sourceHash"])
                _hash(pin["sha"])
                _rev(pin["sourceRev"])
                _rev(pin["rev"])
                datetime.fromisoformat(_text(pin["at"], 40, "时间"))
        subject, normalized, geometry = _material(dict(public, geometry=payload["geometry"]))
        if committed:
            for field in _SOURCE:
                normalized.pop(field)
        _need(_dump(public) == _dump(normalized) and not any(c["status"] == "failed" for c in data["checks"]),
              "交接材料未通过字段或核验检查。")
        digest = _sha(geometry)
        sha = _seal(publisher, key, rev, data, digest)
        _fresh(sha == _hash(payload["sha"]) and digest == _hash(payload["geometryHash"]), "交接图纸或几何摘要不符。")
        base = data["baseHash"]
        _fresh((major == 1) == (not base), "交接基线与主版本不符。")
        with self._open(write=True) as db:
            if db.execute("SELECT 1 FROM candidates WHERE id=? OR (project=? AND subject=?)",
                          (key, project, subject)).fetchone():
                raise SubjectConflict("该对象已有本机候选，不能跨域覆盖。")
            for row in db.execute(
                """SELECT a.id,a.sha,a.base_hash,s.major,s.domain,s.origin,s.owner_id FROM accepted a
                   LEFT JOIN design_seats s USING(id,project,subject) WHERE a.project=? AND a.subject=?""",
                (project, subject),
            ):
                if (row["origin"] != "peer" or row["domain"] != domain or row["owner_id"] != member["memberId"]):
                    raise SubjectConflict("同名设计已锁定其他职责域或负责人，不能覆盖。")
                if row["id"] == key:
                    _fresh(row["sha"] == sha and row["major"] == major, "交接材料编号已存在。")
                    return  # Crash recovery after design commit, before event acknowledgement.
                _fresh(row["major"] != major
                       and ((row["major"] == major - 1) == (row["sha"] == base))
                       and ((row["major"] == major + 1) == (row["base_hash"] == sha)), "图纸版本或基线链不一致。")
            at = _now()
            db.execute("INSERT INTO accepted VALUES(?,?,?,?,?,?,?,?,?,?,'approved',?)",
                       (key, project, subject, rev, sha, base, _dump(dict(data, _publisherProject=publisher)),
                        digest, at, at, geometry))
            _assign(db, project, key, subject, domain, member, "peer", True, major)

    def stage(self, project_id, proposal, request_id, *, validate=None):
        project, rid = _id(project_id, "P"), _uuid(request_id)
        _need(type(proposal) is dict, "请提交审阅材料。")
        proposal, source, defaults = _stage_proposal(proposal)
        expected = proposal.pop("expectedLocalSource", None)
        requested = proposal.pop("domain", "")
        _need(type(requested) is str and (not requested or requested in DOMAINS), "请选择有效的职责域。")
        confirmation = _check_confirmation(proposal)
        subject, data, geometry = _material(proposal)
        target = proposal.get("id")
        geo_sha = _sha(geometry)
        digest = _sha(_dump(["stage", project, target, proposal.get("rev"), data, geo_sha]))
        if confirmation:
            digest = _sha(_dump([digest, confirmation]))
        if "replaceSourceHash" in proposal:
            digest = _sha(_dump([digest, proposal["replaceSourceHash"]]))
        if requested:
            digest = _sha(_dump([digest, requested]))
        source_request = _source_request(source, defaults, target or data["baseHash"], expected)
        if source_request:
            digest = _sha(_dump([digest, source_request]))
        replay = self._receipt(rid, digest, project)
        if replay:
            return replay
        if validate is not None:
            validate()
        member = self.identity(project)
        with self._open(write=True) as db:
            replay = _request(db, rid, digest, project)
            if replay:
                return replay
            domain = _authority(db, project, subject, requested, member)
            if target:
                known = db.execute(
                    "SELECT subject FROM design_seats WHERE project=? AND id=?", (project, target)
                ).fetchone()
                _fresh(not known or known["subject"] == subject, "不能更改材料的归属对象。")
            current = _baseline(db, project, subject)
            _fresh(
                data["baseHash"] == current,
                "已接收基线已变化，请核对最新摘要后再提交。",
            )
            old = db.execute(
                f"SELECT {_COLUMNS},geometry FROM candidates WHERE project=? AND subject=?",
                (project, subject),
            ).fetchone()
            _fresh(
                (not target and not old) or (old and target == old["id"] and proposal["rev"] == old["rev"]),
                "仅能修订当前候选，请刷新后核对编号和版本。",
            )
            key, rev, now = (
                target or "D-" + uuid.uuid4().hex,
                _rev(old["rev"] + 1) if old else 1,
                _now(),
            )
            if old is not None:
                source = _revision_local_source(
                    db, project, old, proposal.get("geometry"), geo_sha, source, defaults, expected
                )
                previous = _render(old, current, [])
                _reset_inherited_checks(previous, data, old["geometry_sha"], geo_sha, confirmation)
                _inherit(previous, data, proposal.get("replaceSourceHash"), now)
            else:
                _check_base_revision(db, project, current, data, geo_sha, confirmation)
            if data.get("sourceJob"):
                data["sourceDigest"] = _source_digest(data)
            if member:
                data["domainPin"] = [domain, member["memberId"]]
            _assign(db, project, key, subject, domain, member or {})
            seal = _seal(project, key, rev, data, geo_sha)
            db.execute(
                """INSERT INTO candidates(id,project,subject,rev,sha,base_hash,material,geometry_sha,
                          created,updated,state,geometry) VALUES(?,?,?,?,?,?,?,?,?,?,'proposed',?)
                          ON CONFLICT(project,subject) DO UPDATE SET rev=excluded.rev,sha=excluded.sha,
                          material=excluded.material,geometry_sha=excluded.geometry_sha,updated=excluded.updated,
                          state=excluded.state,geometry=excluded.geometry""",
                (
                    key,
                    project,
                    subject,
                    rev,
                    seal,
                    current,
                    _dump(data),
                    geo_sha,
                    now,
                    now,
                    geometry,
                ),
            )
            row = db.execute(f"SELECT {_COLUMNS} FROM candidates WHERE id=?", (key,)).fetchone()
            local = _stage_local_source(db, project, key, rev, current, source, defaults, now)
            return _answer(db, rid, digest, _render(row, current, [], local_source=local))

    def decide(self, project_id, id, rev, sha, decision, note, request_id, *,
               source_ok=True, shared=False, validate=None):
        project, key = _id(project_id, "P"), _id(id, "D")
        _need(type(shared) is bool and (not shared or decision == "approve"), "仅协同批准时可交接。")
        _rev(rev)
        _hash(sha)
        _need(decision in ("approve", "return"), "请明确接收或退回材料。")
        note = _text(note, 4000, "审批反馈")
        rid = _uuid(request_id)
        digest = _sha(_dump(["decide", project, key, rev, sha, decision, note]))
        if shared:
            digest = _sha(_dump([digest, "shared"]))
        replay = self._receipt(rid, digest, project)
        if replay:
            return replay
        if validate is not None:
            validate()
        member = self.identity(project)
        _need(not shared or member, "仅协同批准时可交接。")
        _fresh(source_ok is True, "来源任务已变更或失效，请重新提报当前材料。")
        with self._open(write=True) as db:
            replay = _request(db, rid, digest, project)
            if replay:
                return replay
            seat = db.execute("SELECT subject FROM design_seats WHERE project=? AND id=?", (project, key)).fetchone()
            if seat:
                _authority(db, project, seat["subject"], "", member)
            row = db.execute("SELECT * FROM candidates WHERE project=? AND id=?", (project, key)).fetchone()
            _fresh(
                row and row["state"] == "proposed" and row["rev"] == rev and row["sha"] == sha,
                "审批对象已变化或已处理，请刷新后重新核对。",
            )
            current = _baseline(db, project, row["subject"])
            domain = _authority(db, project, row["subject"], "", member)
            _assign(db, project, key, row["subject"], domain, member or {}, shared=shared)
            _fresh(row["base_hash"] == current, "当前基线已变化，不能按旧版本审批。")
            item = _render(row, current, [], detail=True)
            stamp = _now()
            db.execute(
                "INSERT INTO feedback VALUES(?,?,?,?,?,?,?,?)",
                (project, key, rev, sha, decision, note, item["summary"], stamp),
            )
            if decision == "approve":
                db.execute(
                    """INSERT INTO accepted SELECT id,project,subject,rev,sha,base_hash,material,
                              geometry_sha,created,?,'approved',geometry FROM candidates
                              WHERE project=? AND id=? AND rev=? AND sha=?""",
                    (stamp, project, key, rev, sha),
                )
                db.execute("DELETE FROM candidates WHERE project=? AND id=?", (project, key))
                item["state"] = "approved"
            else:
                db.execute(
                    "UPDATE candidates SET state='returned',updated=? WHERE id=?",
                    (stamp, key),
                )
                item["state"] = "returned"
            item["updatedAt"] = stamp
            return _answer(db, rid, digest, item)
