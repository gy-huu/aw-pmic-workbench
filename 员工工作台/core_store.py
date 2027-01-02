"""Project knowledge ledger. No service callbacks, model execution or long-lived connections."""

from collections import defaultdict, deque
from contextlib import ExitStack, closing, contextmanager, nullcontext, suppress
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time
import unicodedata
import uuid
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


class Conflict(ValueError):
    """A request conflicts with the current project, card, or retry identity."""


class StorageError(Conflict):
    """The change can be retried; it was not refused by a business rule."""


def sqlite_busy(exc):
    # Extended SQLite status codes retain their primary code in the low byte.
    return (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def sqlite_file_stat(path, suffix):
    """Retry only incomplete Windows directory entries during sidecar deletion."""
    for delay in (0, 0.005, 0.015):
        if delay:
            time.sleep(delay)
        info = path.lstat()
        if not (
            os.name == "nt" and suffix in ("-wal", "-shm", "-journal")
            and info.st_nlink == info.st_ino == 0 and stat.S_ISREG(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & 0x400
        ):
            return info
    # Both stores translate I/O failures into their own retryable StorageError.
    raise OSError("SQLite 日志文件正在关闭，请稍后重试。")


PERSONAL_PROJECT_ID = "P-" + "0" * 32
SPEC_CHECK_REASON = "规格指标待核，请核对原文和测试工况。"
DIRECT_CARD_SAVEPOINT = True
ARCHIVE_STORAGE_LABEL = "本机 core/knowledge_archive 独立存档库"
ARCHITECTURE_FILE = "00_项目架构与典型应用拓扑.md"
ARCHIVE_CATEGORIES = (
    ("rules", "设计规范与边界约束"),
    ("targets", "设计指标与交付规格"),
    ("decisions", "架构与关键技术决定"),
    ("lessons", "经验归纳与反例教训"),
    ("evidence", "实测与仿真验证证据"),
    ("pending", "未决问题与待核备查"),
)
ARCHIVE_TIERS = {
    "verified": "已核实现行", "needs_recheck": "上游换版需重验",
    "unverified_draft": "未核草稿·仅备查", "retired_trace": "已撤回留痕",
}
_ARCHIVE_KINDS = {
    "rule": "rules", "target": "targets", "decision": "decisions", "lesson": "lessons",
    "counterexample": "lessons", "evidence": "evidence", "question": "pending",
}
_ARCHIVE_DDL = (
    """CREATE TABLE IF NOT EXISTS knowledge_archives(
        archive_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, project_name TEXT NOT NULL,
        goal TEXT NOT NULL, goal_rev INTEGER NOT NULL, archived_at TEXT NOT NULL,
        summary TEXT NOT NULL, verify_notes TEXT NOT NULL, stats TEXT NOT NULL,
        folder_name TEXT NOT NULL, manifest_sha TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS archived_cards(
        archive_id TEXT NOT NULL REFERENCES knowledge_archives(archive_id),
        card_id TEXT NOT NULL, code TEXT NOT NULL, rev INTEGER NOT NULL, category TEXT NOT NULL,
        tier TEXT NOT NULL, state TEXT NOT NULL, stale INTEGER NOT NULL, kind TEXT NOT NULL,
        title TEXT NOT NULL, body TEXT NOT NULL, scope TEXT NOT NULL, source TEXT NOT NULL,
        tags TEXT NOT NULL, refs TEXT NOT NULL, history TEXT NOT NULL, verify_note TEXT NOT NULL,
        PRIMARY KEY(archive_id,card_id))""",
    """CREATE TABLE IF NOT EXISTS archived_architectures(
        archive_id TEXT NOT NULL REFERENCES knowledge_archives(archive_id),
        rev INTEGER NOT NULL, title TEXT NOT NULL, markdown TEXT NOT NULL, clean_markdown TEXT NOT NULL,
        topology TEXT NOT NULL, status TEXT NOT NULL, open_risks TEXT NOT NULL,
        run_id TEXT NOT NULL, job_id TEXT NOT NULL, job_version INTEGER NOT NULL, goal_rev INTEGER NOT NULL,
        refs TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(archive_id,rev))""",
)
_ARCH_DDL = (
    """CREATE TABLE IF NOT EXISTS project_architectures(
        project_id TEXT NOT NULL REFERENCES projects(id), rev INTEGER NOT NULL CHECK(rev>0),
        title TEXT NOT NULL, markdown TEXT NOT NULL, topology TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('verified','needs_verify','needs_decision','manual')),
        open_risks TEXT NOT NULL, source_key TEXT NOT NULL, run_id TEXT NOT NULL, job_id TEXT NOT NULL,
        job_version INTEGER NOT NULL, goal_rev INTEGER NOT NULL, refs TEXT NOT NULL,
        reason TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(project_id,rev))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS project_architectures_source
       ON project_architectures(project_id,source_key) WHERE source_key!=''""",
)
_MOD_ARCH_DDL = (
    """CREATE TABLE IF NOT EXISTS project_module_architectures(
        project_id TEXT NOT NULL REFERENCES projects(id), module_key TEXT NOT NULL,
        rev INTEGER NOT NULL CHECK(rev>0), module_id TEXT NOT NULL, module_name TEXT NOT NULL,
        sys_arch_rev INTEGER NOT NULL CHECK(sys_arch_rev>=0), title TEXT NOT NULL,
        markdown TEXT NOT NULL, topology TEXT NOT NULL, charter TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('verified','needs_verify','needs_decision','manual')),
        open_risks TEXT NOT NULL, source_key TEXT NOT NULL, run_id TEXT NOT NULL, job_id TEXT NOT NULL,
        job_version INTEGER NOT NULL, goal_rev INTEGER NOT NULL, refs TEXT NOT NULL,
        reason TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(project_id,module_key,rev))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS project_module_architectures_source
       ON project_module_architectures(project_id,module_key,source_key) WHERE source_key!=''""",
    """CREATE TABLE IF NOT EXISTS project_architecture_demotions(
        project_id TEXT NOT NULL REFERENCES projects(id), rev INTEGER NOT NULL CHECK(rev>0),
        module_key TEXT NOT NULL, module_rev INTEGER NOT NULL CHECK(module_rev>0),
        reason TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(project_id,rev))""",
)
_TOPOLOGY_FENCE = re.compile(r"```aw-topology\b(.*?)```", re.IGNORECASE | re.DOTALL)
EXPORT_MAX_CARDS = 4096
EXPORT_MAX_REVISIONS = 8192
EXPORT_MAX_BYTES = 16 * 1024 * 1024
_KINDS = {
    "note",
    "rule",
    "target",
    "decision",
    "evidence",
    "lesson",
    "counterexample",
    "question",
}
_CONTENT = {
    "kind",
    "title",
    "body",
    "scope",
    "source",
    "tags",
    "refs",
    "pinned",
    "state",
}
_KEYS = {
    "project": {"name", "goal"},
    "goal": {"projectId", "rev", "goal", "reason"},
    "capture": {"projectId", "reason"} | _CONTENT,
    "revise": {"projectId", "id", "rev", "reason"} | _CONTENT,
    "activate": {"projectId", "id", "rev", "reason"},
    "retire": {"projectId", "id", "rev", "reason"},
}
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_APP_ID = 0x41574331
_WAL_SETUP = threading.Lock()
_DDL = (
    """CREATE TABLE projects(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
        goal TEXT NOT NULL, rev INTEGER NOT NULL, version INTEGER NOT NULL)""",
    """CREATE TABLE project_goals(
        project_id TEXT NOT NULL REFERENCES projects(id), rev INTEGER NOT NULL,
        goal TEXT NOT NULL, at TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(project_id,rev))""",
    """CREATE TABLE card_revisions(
        project_id TEXT NOT NULL REFERENCES projects(id), id TEXT NOT NULL,
        rev INTEGER NOT NULL CHECK(rev>0), state TEXT NOT NULL CHECK(state IN ('draft','active','retired')),
        refs TEXT NOT NULL, details TEXT NOT NULL, PRIMARY KEY(project_id,id,rev))""",
    """CREATE TABLE card_heads(
        project_id TEXT NOT NULL, id TEXT NOT NULL, rev INTEGER NOT NULL, PRIMARY KEY(project_id,id),
        FOREIGN KEY(project_id,id,rev) REFERENCES card_revisions(project_id,id,rev))""",
    """CREATE TABLE requests(
        request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, answer TEXT NOT NULL)""",
    """CREATE TABLE candidate_sources(
        source_key TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), answer TEXT NOT NULL)""",
)


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def _match(ok, message):
    if not ok:
        raise Conflict(message)


def _text(value, limit, field, *, required=False, keep=False):
    _need(
        type(value) is str and len(value) <= limit and not _BAD.search(value),
        f"{field}应为不超过 {limit} 字的有效文本。",
    )
    _need(not required or value.strip(), f"请填写{field}。")
    return value if keep else value.strip()


def validate_revalidation(fields, previous_source=""):
    """A patch can inherit a locator only when source is omitted. A blank value clears it."""
    _need(type(fields.get("refs")) is list, "重验修订须明确提交引用列表，可为空列表。")
    _text(fields.get("reason", ""), 1000, "修订原因", required=True)
    source = _text(fields.get("source", previous_source), 2000, "来源")
    _need(fields["refs"] or source, "重验修订须勾选现行依据卡，或写明核实后的外部依据与定位。")


def _identifier(value, prefix):
    _need(
        type(value) is str and value != PERSONAL_PROJECT_ID and re.fullmatch(prefix + r"-[a-f0-9]{32}", value),
        {"P": "项目编号无效。", "A": "知识存档编号无效。"}.get(prefix, "知识卡编号无效。"),
    )
    return value


def _revision(value):
    _need(type(value) is int and 0 < value < 2**53, "版本号必须是正整数。")
    return value


def _request_id(value):
    _need(type(value) is str and len(value) in (32, 36), "请提供有效的请求 UUID。")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise ValueError("请提供有效的请求 UUID。") from None
    _need(value.lower() in (str(parsed), parsed.hex), "请求 UUID 格式错误。")
    return parsed.hex


def _dump(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def _tags(values):
    _need(type(values) is list and len(values) <= 24, "标签应为列表，最多 24 个。")
    return list(dict.fromkeys(_text(v, 40, "标签", required=True) for v in values))


def _nda_tags(tags, baseline_markers=()):
    if "NDA:仅本机" in tags:
        return tags
    tags = list(tags)
    if len(tags) == 24:
        # Reserve the marker without displacing the PDK or changing the module.
        drop = next((i for i in reversed(range(len(tags)))
                     if not tags[i].upper().startswith(("PDK:", "模块:", "模块："))
                     and tags[i] not in baseline_markers and tags[i] not in ("参考设计清单", "器件选型表")), -1)
        tags.pop(drop)
    return [*tags, "NDA:仅本机"]


def _refs(values, *, limit=64, allow_digest=False):
    _need(type(values) is list and len(values) <= limit, f"引用应为列表，最多 {limit} 项。")
    refs, seen = [], set()
    for value in values:
        _need(
            type(value) is dict and (set(value) == {"id", "rev"} or
                                     (allow_digest and set(value) == {"id", "rev", "digest"})),
            "每条引用须指定卡片编号和版本。",
        )
        key = _identifier(value["id"], "K")
        _need(key not in seen, "一张知识卡只能引用一个版本。")
        seen.add(key)
        ref = dict(id=key, rev=_revision(value["rev"]))
        if "digest" in value:
            _need(type(value["digest"]) is str and re.fullmatch(r"[0-9a-f]{64}", value["digest"]),
                  "架构引用的内容摘要无效。")
            ref["digest"] = value["digest"]
        refs.append(ref)
    return refs


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _visibility_markers(*groups):
    """The only provenance that can travel with an independent copy."""
    return sorted({t for group in groups for t in group or ()
                   if isinstance(t, str) and (t == "NDA:仅本机" or t[:4].casefold() == "pdk:")})


def _explicit_ref_ids(ids, refs=None):
    _need(type(ids) is list and len(ids) <= 64, "请核对手动引用的卡片编号。")
    ids = [_identifier(key, "K") for key in ids]
    _need(len(ids) == len(set(ids)), "手动引用不能重复。")
    if refs is not None:
        _need(set(ids) <= {r["id"] for r in refs}, "手动引用须对应本次保留的工作卡依据。")
    return sorted(ids)


def _conversion_pin(source, project):
    """Normalize the request identity without consulting a mutable live card."""
    if isinstance(source, str):
        return dict(id=_identifier(source, "K"), projectId=project)
    _need(type(source) is dict and source.keys() <= {"id", "rev", "library", "projectId"}, "原卡标识无效。")
    pin = dict(id=_identifier(source.get("id"), "K"), rev=_revision(source.get("rev")),
               projectId=source.get("projectId", project))
    if pin["projectId"] != PERSONAL_PROJECT_ID:
        _identifier(pin["projectId"], "P")
    if "library" in source:
        _need(source["library"] in ("personal", "project"), "原卡知识库无效。")
        pin["library"] = source["library"]
    return pin


def _conversion_card(pin, cards):
    card = next((c for c in cards if c["id"] == pin["id"]), None)
    _match(card and card["state"] != "retired" and pin.get("rev", card["rev"]) == card["rev"]
           and pin.get("library", card["library"]) == card["library"]
           and (pin["projectId"] == card["projectId"]
                or (card["library"] == "personal" and pin["projectId"] == PERSONAL_PROJECT_ID)),
           "原卡已变化，请重新打开最新版再转化。")
    return card


def _prepare(data, worker, *, pmic_only=False):
    _need(type(data) is dict, "请提交一项知识库操作。")
    data = data.copy()
    if worker:
        data.setdefault("action", "capture")
        _need(data["action"] == "capture", "任务回执只能生成待核卡。")
        data["state"] = "draft"
        data.pop("origin", None)
    action = data.get("action")
    _need(type(action) is str and action in _KEYS, "知识库操作无效。")
    allowed = _KEYS[action] | {"action", "requestId"}
    if not worker and action in ("capture", "activate", "revise"):
        allowed.update(("shared", "autoShareRefs"))
        _need(type(data.get("shared", False)) is bool, "请选择是否共享知识卡。")
        _need(type(data.get("autoShareRefs", False)) is bool, "自动共享引用标记必须是布尔值。")
        if action in ("capture", "revise"):
            allowed.add("library")
            if pmic_only:
                allowed.update(("convertFrom", "explicitRefIds"))
            _need(data.get("library", "project") in ("project", "personal"), "请选择项目知识或本人知识。")
        if action == "capture":
            # A copied AI draft can keep its label, but only the receipt adapter may bind a sourceKey.
            allowed.add("origin")
            origin = data.get("origin", "human")
            _need(origin in ("human", "worker"), "知识卡来源无效。")
            _need(origin != "worker" or data.get("state") == "draft", "未核 AI 草稿须先核实后再启用。")
    if worker:
        allowed.add("sourceKey")
        data["sourceKey"] = _text(data.get("sourceKey"), 512, "回执来源标识", required=True)
    _need(set(data) <= allowed, "操作包含未授权或不支持的字段。")
    request = _request_id(data.pop("requestId", None))
    if action != "project":
        _identifier(data.get("projectId"), "P")
    if action in ("revise", "activate", "retire"):
        _identifier(data.get("id"), "K")
        data["reason"] = _text(data.get("reason", ""), 1000, "修订原因", required=True)
    if action in ("goal", "revise", "activate", "retire"):
        _revision(data.get("rev"))
    if action == "project":
        data["name"] = _text(data.get("name", ""), 80, "项目名", required=True)
        _need("\n" not in data["name"] and "\r" not in data["name"], "项目名不能换行。")
    if action in ("project", "goal"):
        data["goal"] = _text(data.get("goal", ""), 12000, "项目目标", required=action == "goal")
    if action in ("goal", "capture"):
        data["reason"] = _text(data.get("reason", ""), 1000, "记录原因")
    if action in ("capture", "revise"):
        if action == "capture" or "body" in data:
            data["body"] = _text(data.get("body", ""), 32000, "正文", required=True, keep=True)
        for key, maximum, label in (
            ("title", 160, "标题"),
            ("scope", 2000, "适用范围"),
            ("source", 2000, "来源"),
        ):
            if key in data:
                data[key] = _text(data[key], maximum, label)
        if "kind" in data:
            _need(type(data["kind"]) is str and data["kind"] in _KINDS, "知识类型无效。")
        if "state" in data:
            _need(
                data["state"] in ("active", "draft"),
                "只能保存为待核或现行，撤回请使用撤回操作。",
            )
        if "pinned" in data:
            _need(type(data["pinned"]) is bool, "置顶标记必须是布尔值。")
        if "tags" in data:
            data["tags"] = _tags(data["tags"])
        if "refs" in data:
            data["refs"] = _refs(data["refs"])
        if "convertFrom" in data:
            data["convertFrom"] = _conversion_pin(data["convertFrom"], data["projectId"])
        if "explicitRefIds" in data:
            data["explicitRefIds"] = _explicit_ref_ids(data["explicitRefIds"], data.get("refs"))
    digest = hashlib.sha256(_dump(data).encode("utf-8")).hexdigest()
    return data, request, digest


def _protect(db, table, ops=("UPDATE", "DELETE")):
    for op in ops:
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{op} BEFORE {op} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'append only'); END""")


def _ensure_archives(db):
    for statement in _ARCHIVE_DDL:
        db.execute(statement)
    for table in ("knowledge_archives", "archived_cards", "archived_architectures"):
        _protect(db, table)


def _architectures_exist(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_architectures'"
    ).fetchone()


def _ensure_architectures(db):
    for statement in _ARCH_DDL:
        db.execute(statement)
    _protect(db, "project_architectures")


def _ensure_module_architectures(db):
    for statement in _MOD_ARCH_DDL:
        db.execute(statement)
    for table in ("project_module_architectures", "project_architecture_demotions"):
        _protect(db, table)


def _arch_filter(db, include_demoted):
    if include_demoted or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_architecture_demotions'"
    ).fetchone():
        return ""
    return """ AND NOT EXISTS (SELECT 1 FROM project_architecture_demotions d
               WHERE d.project_id=project_architectures.project_id AND d.rev=project_architectures.rev)"""


def _module_versions(db, pid, key=None, *, include_refs=False):
    if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_module_architectures'"
    ).fetchone():
        return []
    # Public lists carry one head per module, without loading full documents.
    where = "AND module_key=?" if key else """AND rev=(SELECT max(h.rev) FROM project_module_architectures h
                WHERE h.project_id=m.project_id AND h.module_key=m.module_key)"""
    internal = "" if not include_refs else """,refs,
            (SELECT d.rev FROM project_architecture_demotions d WHERE d.project_id=m.project_id
             AND d.module_key=m.module_key AND d.module_rev=m.rev) AS _demoted"""
    rows = db.execute(f"""SELECT module_key AS moduleKey, rev, module_id AS moduleId, module_name AS moduleName,
            sys_arch_rev AS sysArchRev, title, status, run_id AS runId, job_id AS jobId, job_version AS jobVersion,
            goal_rev AS goalRev, length(markdown) AS chars, coalesce(json_array_length(topology,'$.blocks'),0) AS blockCount,
            json_array_length(open_risks) AS riskCount, charter, reason, at,
            (instr(lower(markdown),'verilog-a') OR instr(lower(markdown),'veriloga')) AS hasVerilogA,
            (SELECT count(*) FROM project_module_architectures h WHERE h.project_id=m.project_id
                AND h.module_key=m.module_key) AS revisionCount {internal}
            FROM project_module_architectures m WHERE project_id=? {where}
            ORDER BY {'rev DESC' if key else 'at DESC, rowid DESC'}""", (pid, key) if key else (pid,))
    versions = [dict(r) for r in rows]
    for v in versions:
        v["charter"] = json.loads(v["charter"])
        v["hasVerilogA"] = bool(v["hasVerilogA"])
        if include_refs:
            v["refs"] = json.loads(v["refs"])
    return versions


def _module_document(db, pid, key, rev):
    row = db.execute("SELECT * FROM project_module_architectures WHERE project_id=? AND module_key=? AND rev=?",
                     (pid, key, rev)).fetchone()
    _match(row, "模块架构版本不存在，请刷新后核对。")
    return dict(_architecture_data(row, db=db, pid=pid), moduleKey=key, moduleId=row["module_id"],
                moduleName=row["module_name"], sysArchRev=row["sys_arch_rev"], charter=json.loads(row["charter"]))


def _architecture_versions(db, pid, *, include_refs=False, include_latest=False, include_blocks=False,
                           include_demoted=False):
    if not _architectures_exist(db):
        return []
    pins = "" if not include_refs else """,refs,
                  CASE WHEN json_type(topology,'$.drawingBasis')='object'
                       THEN json_extract(topology,'$.drawingBasis') END AS drawingBasis"""
    if include_blocks:
        # Only verified revisions can receive attributable engineering evidence.
        pins += """,CASE WHEN status='verified' AND json_type(topology,'$.blocks')='array'
                        THEN json_extract(topology,'$.blocks') END AS _blocks"""
    versions = [dict(row) for row in db.execute(
        f"""SELECT rev,title,status,run_id AS runId,job_id AS jobId,job_version AS jobVersion,
                  goal_rev AS goalRev,length(markdown) AS chars,
                  coalesce(json_array_length(topology,'$.blocks'),0) AS blockCount,
                  json_array_length(open_risks) AS riskCount,reason,at{pins}
           FROM project_architectures WHERE project_id=? {_arch_filter(db, include_demoted)} ORDER BY rev DESC""", (pid,)
    )]
    for item in versions:
        if include_blocks:
            item["_blocks"] = json.loads(item["_blocks"] or "[]")
        if include_refs:
            item["refs"] = json.loads(item["refs"])
            if basis := item.pop("drawingBasis"):
                item["drawingBasis"] = json.loads(basis)
    if include_latest and versions:
        # The cockpit needs one graph, never the Markdown or the full revision history.
        latest = versions[0]
        row = db.execute(
            "SELECT topology, open_risks FROM project_architectures WHERE project_id=? AND rev=?",
            (pid, latest["rev"]),
        ).fetchone()
        latest["_latest_topology"] = json.loads(row["topology"])
        latest["_latest_topology"].pop("drawingBasis", None)
        latest["_latest_risks"] = json.loads(row["open_risks"])
    return versions


def _architecture(db, pid, rev):
    _match(_architectures_exist(db), "项目架构版本不存在，请刷新后核对。")
    row = db.execute(
        "SELECT * FROM project_architectures WHERE project_id=? AND rev=?", (pid, rev)
    ).fetchone()
    _match(row, "项目架构版本不存在，请刷新后核对。")
    return _architecture_data(row, db=db, pid=pid)


def _architecture_data(row, db=None, pid=None):
    # Read the sealed text verbatim even if the live topology parser changes later.
    clean = (row["clean_markdown"] if "clean_markdown" in row.keys()
             else _TOPOLOGY_FENCE.sub("", row["markdown"]).strip())
    refs = json.loads(row["refs"])
    status, risks = row["status"], json.loads(row["open_risks"])
    # An archived copy has already been checked before the live project was removed.
    if db is not None:
        frozen = [ref for ref in refs if "digest" in ref]
        actual = _architecture_digests(db, pid, frozen)
        if any(actual.get(ref["id"]) != ref["digest"] for ref in frozen):
            if status == "verified":
                status = "needs_verify"
            warning = "部分原始引用依据在协同对账中已被同版替换或缺失，请按现行知识重新核实架构。"
            if warning not in risks:
                risks.insert(0, warning)
    topology = json.loads(row["topology"])
    # SQLite keeps the local drawing pin in the topology column. The public
    # graph has a closed schema and must not carry a local project locator.
    architecture = dict(rev=row["rev"], title=row["title"], markdown=row["markdown"],
                        cleanMarkdown=clean, topology=topology, status=status,
                        openRisks=risks, runId=row["run_id"], jobId=row["job_id"],
                        jobVersion=row["job_version"], goalRev=row["goal_rev"],
                        refs=[dict(id=r["id"], rev=r["rev"]) for r in refs],
                        reason=row["reason"], at=row["at"])
    if "drawingBasis" in topology:
        architecture["drawingBasis"] = topology.pop("drawingBasis")
    return architecture


def _architecture_history(db, pid, *, include_demoted=False):
    if not _architectures_exist(db):
        return []
    return [_architecture_data(row, db=db, pid=pid) for row in db.execute(
        f"SELECT * FROM project_architectures WHERE project_id=? {_arch_filter(db, include_demoted)} ORDER BY rev DESC", (pid,)
    )]


def _initialize(db):
    for statement in _DDL:
        db.execute(statement)
    for table in ("project_goals", "card_revisions", "requests", "candidate_sources"):
        _protect(db, table)
    _ensure_archives(db)
    _ensure_architectures(db)
    _ensure_module_architectures(db)
    db.execute(f"PRAGMA application_id={_APP_ID}")
    db.execute("PRAGMA user_version=1")


def _card(row, project=None):
    details = json.loads(row["details"])
    details.setdefault("library", "project")
    return dict(
        projectId=project or row["project_id"],
        id=row["id"],
        rev=row["rev"],
        state=row["state"],
        refs=json.loads(row["refs"]),
        **details,
    )


def card_digest(card):
    """A host may replace a provisional local revision without changing its number."""
    content = {field: card.get(field) for field in _CONTENT}
    return hashlib.sha256(_dump(content).encode()).hexdigest()


def _pinned_card_rows(db, pid, refs, *, full_histories=None):
    # Visit pins first so SQLite uses the full (project_id, id, rev) index.
    if full_histories is not None:
        # A historical source may itself have dropped an older dependency.
        # UNION visits each revision once, including in malformed cyclic imports.
        return db.execute(
            """WITH RECURSIVE pins(id,rev) AS (
                   SELECT json_extract(value,'$.id'),json_extract(value,'$.rev') FROM json_each(:pins)
                   UNION
                   SELECT r.id,r.rev FROM json_each(:histories) w CROSS JOIN card_revisions r
                   WHERE r.project_id IN (:pid,:personal) AND r.id=w.value
                   UNION
                   SELECT json_extract(a.value,'$.id'),json_extract(a.value,'$.rev')
                   FROM pins p CROSS JOIN card_revisions r CROSS JOIN json_each(r.refs) a
                   WHERE r.project_id IN (:pid,:personal) AND r.id=p.id AND r.rev=p.rev
                   UNION
                   SELECT json_extract(a.value,'$.id'),json_extract(a.value,'$.rev')
                   FROM pins p CROSS JOIN card_revisions r CROSS JOIN json_each(r.details,'$.compactedFrom') a
                   WHERE r.project_id IN (:pid,:personal) AND r.id=p.id AND r.rev=p.rev
                   UNION
                   SELECT s.id,s.rev FROM pins p CROSS JOIN card_revisions r
                     CROSS JOIN json_each(r.details,'$.compactedIds') a CROSS JOIN card_revisions s
                   WHERE r.project_id=:pid AND r.id=p.id AND r.rev=p.rev
                     AND s.project_id=:pid AND s.id=a.value
               ) SELECT r.* FROM pins p CROSS JOIN card_revisions r
                 WHERE r.project_id IN (:pid,:personal) AND r.id=p.id AND r.rev=p.rev""",
            dict(pins=_dump(refs), histories=_dump(full_histories), pid=pid, personal=PERSONAL_PROJECT_ID),
        )
    return db.execute(
        """SELECT r.* FROM json_each(?) p CROSS JOIN card_revisions r
           ON r.project_id IN (?,?) AND r.id=json_extract(p.value,'$.id')
           AND r.rev=json_extract(p.value,'$.rev')""", (_dump(refs), pid, PERSONAL_PROJECT_ID)
    )


def _continuous_refs(refs, revisions, latest):
    """Reconstruct pre-autoRefs ledgers conservatively, including gaps and manual re-additions."""
    common = {(r["id"], r["rev"]) for r in refs}
    count = 0
    for row in revisions:
        if not row or not common:
            return []
        common.intersection_update((r["id"], r["rev"]) for r in row["refs"])
        count += 1
    return [r for r in refs if (r["id"], r["rev"]) in common] if count == latest else []


def _inherit_card_provenance(old, details, refs, *, auto_refs=None):
    """Keep local-only identifiers through a team edit without putting them on the wire."""
    for field in ("compactedFrom", "compactedIds", "mergedIntoId"):
        if field in old:
            details[field] = old[field]
    if "provenanceTags" in old or "provenanceTags" in details:
        markers = _visibility_markers(old.get("provenanceTags"), details.get("provenanceTags"))
        if markers:
            details["provenanceTags"] = markers
    if "autoRefs" in old:
        details["autoRefs"] = [r for r in refs if r in old["autoRefs"] and (auto_refs is None or r in auto_refs)]


_CARD_CODE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])(K[0-9]{3,12})(?![A-Za-z0-9_])")


def _worker_history(heads, history, lookup=None):
    ref_lookup = heads if lookup is None else lookup
    for key, card in heads.items():
        if (card.get("origin") == "worker" or "autoRefs" in card) and "autoRefs" not in card:
            first = card.get("sharedFromRev", 1) if card.get("peerReadOnly") else 1
            revisions = [history.get((key, rev)) for rev in range(first, card["rev"] + 1)]
            auto = _continuous_refs(card["refs"], revisions, card["rev"] - first + 1)
            if auto and not card.get("peerReadOnly"):
                cited = set(_CARD_CODE_TOKEN_RE.findall("\n".join(
                    str((rev_card or {}).get(f, ""))
                    for rev_card in revisions
                    for f in ("title", "scope", "body")
                )))
                if cited:
                    auto = [r for r in auto if (ref_lookup.get(r["id"]) or {}).get("code", "") not in cited]
            card["autoRefs"] = auto


def _mark_shared_checklists(db, pid, heads):
    # Local publication lives in collab_cards. Archive and write-time checks
    # also need this fact before the collaboration layer decorates a live view.
    if (any(c["state"] == "retired" and "mergedIntoId" not in c
            and _MERGED_CHECKLIST_RE.fullmatch((c.get("reason") or "").strip()) for c in heads.values())
            and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_cards'").fetchone()):
        for row in db.execute("SELECT id FROM collab_cards WHERE project=?", (pid,)):
            if row[0] in heads:
                heads[row[0]]["shared"] = True


def _dependency_history(db, pid, heads, extra=()):
    """Resolve all pins, including original worker receipts, in one indexed query."""
    requested = set(extra)
    pairs = requested.copy()
    full_histories = set()
    for key, card in heads.items():
        pairs.update((r["id"], r["rev"]) for r in (*card["refs"], *card.get("compactedFrom", ())))
        # The public checklist knows only the source IDs. Include every local
        # source revision, especially the last active revision before retirement.
        full_histories.update(card.get("compactedIds", ()))
        if card.get("origin") == "worker" or "autoRefs" in card:
            pairs.add((key, 1))
            if card.get("sharedFromRev", 1) > 1:
                pairs.add((key, card["sharedFromRev"]))
            if "autoRefs" not in card and card["rev"] > 1 and card["refs"]:
                full_histories.add(key)
    # Snapshot heads are already in memory. Re-read explicit batch requests,
    # since collaboration can replace even the same numbered revision.
    history, pins = {}, []
    for key, rev in pairs:
        if (key, rev) not in requested and key in heads and heads[key]["rev"] == rev:
            history[key, rev] = heads[key]
        else:
            pins.append(dict(id=key, rev=rev))
    if pins or full_histories:
        for row in _pinned_card_rows(db, pid, pins, full_histories=sorted(full_histories)):
            history[row["id"], row["rev"]] = _card(row, pid)
    _mark_shared_checklists(db, pid, heads)
    _worker_history(heads, history)
    return history


def _architecture_digests(db, pid, refs):
    # Each pin names exactly one revision per id, which need not be the current head.
    if not refs:
        return {}
    return {row["id"]: card_digest(_card(row)) for row in _pinned_card_rows(db, pid, refs)}


def _architecture_pins(db, pid, refs):
    # Only internal version comparisons use digests. Public pins stay {id, rev}.
    # A peer may already have replaced the local row since the work was dispatched.
    pins = {ref["id"]: ref for ref in refs if "digest" not in ref}
    for key, digest in _architecture_digests(db, pid, list(pins.values())).items():
        pins[key]["digest"] = digest
    return _dump(refs)


def _versions(db, project):
    # The internal row starts at 1 without a project goal. Only card writes
    # advance the personal part of every public snapshot's version.
    row = db and db.execute(
        """SELECT p.version,coalesce(m.version-1,0) FROM projects p
           LEFT JOIN projects m ON m.id=? WHERE p.id=?""",
        (PERSONAL_PROJECT_ID, project),
    ).fetchone()
    _match(row, "项目不存在，请刷新后重新选择。")
    return row


def _code(project, number):
    return f"M{number:03d}" if project == PERSONAL_PROJECT_ID else f"K{number:03d}"


def _heads(db, project, full=False, *, include_kind=False):
    # A personal write sees only the personal graph. Leave bodies in SQLite
    # for write-time checks and count each library's labels independently.
    columns = "r.*" if full else "r.project_id,r.id,r.rev,r.state,r.refs"
    if include_kind and not full:
        columns += ",json_extract(r.details,'$.kind') AS kind"
    # Head rows are inserted once, never deleted or replaced. Their per-project
    # creation order therefore gives the same label without fetching the body.
    order = "r.rowid DESC" if full and not include_kind else "h.rowid"
    result, counts = {}, defaultdict(int)
    cursor = db.execute(
        f"""SELECT {columns} FROM card_heads h JOIN card_revisions r
            USING(project_id,id,rev) WHERE h.project_id IN (?,?) ORDER BY {order}""",
        (project, PERSONAL_PROJECT_ID),
    )
    for row in cursor:
        if full:
            result[row["id"]] = _card(row, project)
        else:
            owner = row["project_id"]
            counts[owner] += 1
            result[row["id"]] = dict(row, code=_code(owner, counts[owner]), refs=json.loads(row["refs"]))
    return result


def _export_selection(db, project):
    # A pin authorizes its history through that revision, never a later
    # personal edit. UNION visits each revision (and its refs) at most once.
    required = db.execute(
        """WITH RECURSIVE required(project_id,id,rev) AS (
               SELECT project_id,id,rev FROM card_revisions WHERE project_id=:project
               UNION
               SELECT p.project_id,p.id,p.rev FROM required k
               JOIN card_revisions r USING(project_id,id,rev)
               CROSS JOIN json_each(r.refs) ref CROSS JOIN card_revisions p
               WHERE p.project_id=:personal AND p.id=json_extract(ref.value,'$.id')
                     AND p.rev=json_extract(ref.value,'$.rev')
               UNION
               SELECT project_id,id,rev-1 FROM required WHERE project_id=:personal AND rev>1
               LIMIT :limit
           ) SELECT project_id,id,max(rev),count(*) FROM required GROUP BY project_id,id""",
        dict(project=project, personal=PERSONAL_PROJECT_ID, limit=EXPORT_MAX_REVISIONS + 1),
    ).fetchall()
    _need(len(required) <= EXPORT_MAX_CARDS, "卡片数量超过 4096 张，请分项目整理。")
    _need(sum(row[3] for row in required) <= EXPORT_MAX_REVISIONS, "卡片修订超过 8192 条，请分项目整理。")
    return dict(project=project, personal=PERSONAL_PROJECT_ID,
                included=_dump({key: rev for owner, key, rev, _ in required if owner == PERSONAL_PROJECT_ID}))


_EXPORT_ROWS = """(
    SELECT project_id,id,rev AS head_rev,rowid AS head_order,0 AS clipped
    FROM card_heads WHERE project_id=:project
    UNION ALL
    SELECT h.project_id,h.id,p.value,h.rowid,p.value<h.rev
    FROM json_each(:included) p CROSS JOIN card_heads h
    WHERE h.project_id=:personal AND h.id=p.key
) k CROSS JOIN card_revisions r ON r.project_id=k.project_id AND r.id=k.id AND r.rev<=k.head_rev"""


def _check_export_size(db, selection):
    # Bound the raw snapshot before fetching bodies or decoding JSON. SQLite
    # length(TEXT) counts characters and stops at NUL, so count BLOB bytes.
    revisions, goals, size = db.execute(
        f"""WITH revisions AS (
               SELECT count(*) AS n, sum(length(CAST(details AS BLOB)) + length(CAST(refs AS BLOB))) AS size
               FROM {_EXPORT_ROWS}
           ), goals AS (
               SELECT count(*) AS n, sum(length(CAST(goal AS BLOB)) + length(CAST(reason AS BLOB))) AS size
               FROM project_goals WHERE project_id=:project
           )
           SELECT revisions.n, goals.n, coalesce(revisions.size,0) + coalesce(goals.size,0)
           FROM revisions, goals""",
        selection,
    ).fetchone()
    if _architectures_exist(db):
        count, extra = db.execute(
            """SELECT count(*), coalesce(sum(length(CAST(markdown AS BLOB)) + length(CAST(topology AS BLOB))
               + length(CAST(title AS BLOB)) + length(CAST(reason AS BLOB))
               + length(CAST(open_risks AS BLOB)) + length(CAST(refs AS BLOB))),0)
               FROM project_architectures WHERE project_id=:project""", selection
        ).fetchone()
        _need(count <= EXPORT_MAX_REVISIONS, "架构历史超过 8192 条，请分项目整理。")
        size += extra
    _need(max(revisions, goals) <= EXPORT_MAX_REVISIONS, "卡片修订或目标历史超过 8192 条，请分项目整理。")
    _need(size <= EXPORT_MAX_BYTES, "知识历史超过 16 MiB，请分项目整理。")


def _all_revisions(db, selection, *, pmic_only=False, worker_refs=None, history_out=None):
    """Read this project's heads and all older versions with one indexed join.

    Keep the same head order as view() and the same per-card order as history().
    The order of first publication matters when several stale paths meet.
    """
    heads, head_order, past, clipped = {}, {}, defaultdict(list), []
    for row in db.execute(
        f"""SELECT r.*,k.head_rev,k.head_order,k.clipped FROM {_EXPORT_ROWS} ORDER BY r.rowid DESC""",
        selection,
    ):
        card = _card(row, selection["project"])
        key = card["id"]
        if card["rev"] == row["head_rev"]:
            heads[key] = card
            head_order[key] = row["head_order"]
            if row["clipped"]:
                clipped.append(key)
        else:
            past[key].append(card)
    _need(past.keys() <= heads.keys(), "知识修订缺少当前版本，请核对备份。")
    ordered = {k: heads[k] for k in sorted(heads, key=head_order.get)}
    by_code = checklist_index(ordered.values()) if pmic_only else None
    if pmic_only:
        if history_out is None:
            history_out = {}
        history_out.update(((key, card["rev"]), card) for key, card in heads.items())
        history_out.update(((key, card["rev"]), card) for key, rows in past.items() for card in rows)
        _mark_shared_checklists(db, selection["project"], ordered)
        reasons, cause = _project_dependencies(ordered, history_out, worker_refs, clipped)
    else:
        reasons, cause = _staleness(ordered, clipped)
    history = {
        key: [
            _display(old, ordered, reasons, cause, by_code)
            for old in sorted(past.get(key, ()), key=lambda c: c["rev"])
        ]
        for key in heads
    }
    return heads, history, clipped


def _fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _project_name_key(name):
    # NUL is forbidden in all user-supplied names. The display name
    # "__personal__" remains available even with the internal row present.
    key = _fold(name)
    return "\x00" + key if key == "__personal__" else key


def _ensure_personal(db):
    # A pre-existing database may already have a real project of this name.
    db.execute("UPDATE projects SET name_key=? WHERE name_key='__personal__' AND id!=?",
               (_project_name_key("__personal__"), PERSONAL_PROJECT_ID))
    db.execute("INSERT OR IGNORE INTO projects VALUES(?, '__personal__', '__personal__', '', 1, 1)",
               (PERSONAL_PROJECT_ID,))


def _label(heads, key):
    code = heads.get(key, {}).get("code")
    return f"{code}（{key}）" if code else key


_MERGED_CHECKLIST_RE = re.compile(r"^已合并归入模块检查单\s+(K[0-9]{3,12})\s*$")


def checklist_index(cards):
    index = {}
    for c in cards:
        if c.get("library", "project") == "project" and "模块检查单" in (c.get("tags") or ()):
            pid = c.get("projectId", c.get("project_id"))
            index[pid, c["code"]] = c
            if c.get("id"):
                index[pid, c["id"]] = c
    return index


def checklist_chain(target, by_code):
    """Follow only reciprocal, same-project compaction records. Never rewrite a pin."""
    if not target or target.get("state") != "retired" or target.get("library", "project") != "project":
        return ()
    pid = target.get("projectId", target.get("project_id"))
    if not pid or not by_code:
        return ()
    cur, seen, chain = target, set(), []
    while cur.get("state") == "retired":
        match = _MERGED_CHECKLIST_RE.fullmatch((cur.get("reason") or "").strip())
        code = cur.get("code")
        identity = cur.get("id") or code
        if not match or not code or identity in seen:
            return ()
        seen.add(identity)
        # Assigning a peer's next local K-number must never redirect a
        # retirement to a different card, even when both bodies cite that number.
        link = cur.get("mergedIntoId")
        nxt = by_code.get((pid, link or match[1]))
        if (not nxt or nxt.get("projectId", nxt.get("project_id")) != pid
                or nxt.get("library", "project") != "project" or not nxt.get("code")
                or (nxt.get("id") or nxt["code"]) in seen or "模块检查单" not in (nxt.get("tags") or ())):
            return ()
        if "mergedIntoId" in cur or "compactedIds" in nxt:
            if (not link or link != nxt.get("id") or not cur.get("id")
                    or not isinstance(nxt.get("compactedIds"), (list, tuple))
                    or cur["id"] not in nxt["compactedIds"]):
                return ()
        else:
            # Only legacy, local records can rely on reciprocal display codes.
            if (any(c.get("shared") or c.get("remoteCode") or c.get("peerReadOnly") for c in (cur, nxt))
                    or nxt["code"] != match[1]
                    or not re.search(rf"(?<![A-Za-z0-9_]){re.escape(code)}(?![A-Za-z0-9_])", nxt.get("body") or "")):
                return ()
        chain.append(nxt)
        cur = nxt
    return tuple(chain) if cur.get("state") in ("active", "draft") else ()


def checklist_successor(target, by_code):
    chain = checklist_chain(target, by_code)
    return chain[-1] if chain else None


def pinned_successor_chain(ref, card, by_code):
    # The only intervening revision allowed on the pinned card is its retirement.
    if (by_code and card and card["state"] == "retired" and ref.get("id") == card.get("id")
            and type(ref.get("rev")) is int and ref["rev"] > 0
            and card["rev"] == ref["rev"] + 1):
        return checklist_chain(card, by_code)
    return ()


def pinned_successor(ref, card, by_code):
    chain = pinned_successor_chain(ref, card, by_code)
    return chain[-1] if chain else None


def _mismatch(ref, heads, successor=None):
    key = _label(heads, ref["id"])
    target = heads.get(ref["id"])
    if not target:
        return f"上游 {key} 不在当前项目。"
    if target["state"] == "retired":
        if successor:
            return "" if successor["state"] == "active" else f"上游 {key} 所归入的 {successor['code']} 尚未生效。"
        return f"上游 {key} 已撤回，请更换依据。"
    if target["rev"] != ref["rev"]:
        return f"上游 {key} 已从第 {ref['rev']} 版更新到第 {target['rev']} 版，请重新核对。"
    if target["state"] != "active":
        return f"上游 {key} 尚未生效。"
    return ""


def _dependencies(card, heads, worker_refs, history, protected=None):
    # Older worker receipts stored every input. Keep the original refs for
    # history and digest checks, projecting only the applicable edges here.
    if worker_refs and (card.get("origin") == "worker" or "autoRefs" in card):
        refs = worker_refs(card["refs"], card, heads, history)
        if protected and card["id"] in protected:
            return [r for r in card["refs"] if r["id"] in protected[card["id"]] or r in refs]
        return refs
    return card["refs"]


def _intrinsic_private(card):
    return (card.get("localOnly") or "NDA:仅本机" in card.get("tags", ())
            or "NDA:仅本机" in card.get("provenanceTags", ()))


_CYCLE = "引用会形成循环，请移除直接或间接指向本卡的依据。"


def _validate_refs(db, project, key, refs, heads=None, *, pmic_only=False, worker_refs=None, card=None,
                   history=None, worker_receipt=False):
    if not refs:
        return
    if not pmic_only:
        worker_refs = None
    if heads is None:
        heads = _heads(db, project, full=pmic_only)
    by_code = checklist_index(heads.values()) if pmic_only else None
    protected = {}
    if pmic_only:
        inherited = heads.get(key, {}).get("refs", ())
        for ref in refs:
            if ref not in inherited:
                # A trusted job receipt inherits the immutable dispatch pins
                # even when collection happens after compaction.
                successor = pinned_successor(ref, heads.get(ref["id"]), by_code) if worker_receipt else None
                issue = _mismatch(ref, heads, successor)
                _match(not issue, issue)
                _match(not (successor or heads[ref["id"]]).get("stale"), "选中的依据已经变化。请重新核对。")
        if history is None:
            history = _dependency_history(db, project, heads)
        if worker_refs and any(c.get("origin") == "worker" or "autoRefs" in c for c in heads.values()):
            _mark_private_provenance(heads, history, by_code, _intrinsic_private, protected=protected)
        if worker_refs and card and (card["origin"] == "worker" or "autoRefs" in card) and key in heads:
            proposed = dict(card, id=key, rev=heads[key]["rev"] + 1, refs=refs)
            relevant = _dependencies(proposed, heads, worker_refs, history, protected)
            refs = [r for r in refs if r not in inherited or r in relevant]
    # Exit markers distinguish a shared ancestor from a cycle in an inherited
    # checklist's own prerequisites. Keep deep chains off the Python stack.
    stack, visited, visiting = list(refs), set(), {key}
    while stack:
        ref = stack.pop()
        if isinstance(ref, str):
            visiting.remove(ref)
            visited.add(ref)
            continue
        parent = ref["id"]
        _match(parent != key, _CYCLE)
        if project == PERSONAL_PROJECT_ID:
            # A transaction-local snapshot may include both libraries.
            target = heads.get(parent, {})
            _match(target.get("library") == "personal" or target.get("project_id") == PERSONAL_PROJECT_ID,
                   "本人知识只能引用其他本人知识条目，不能依赖单一项目卡片。")
        successor = pinned_successor(ref, heads.get(parent), by_code)
        issue = _mismatch(ref, heads, successor)
        _match(not issue, issue)
        if successor:
            parent = successor["id"]
        _match(parent != key and (not pmic_only or parent not in visiting), _CYCLE)
        if parent not in visited:
            if pmic_only:
                visiting.add(parent)
                stack.append(parent)
            else:
                visited.add(parent)
            stack.extend(_dependencies(heads[parent], heads, worker_refs, history, protected))


def _staleness(heads, clipped=(), *, by_code=None, worker_refs=None, history=None, effective=None, protected=None):
    """One pass over edges. Keep the immediate parent and a bounded root cause for deep chains."""
    children, reasons, cause = defaultdict(list), defaultdict(list), {}
    # Historical personal pins stay stale even though the live head is private.
    for key in clipped:
        cause[key] = "本人知识已有新版，此版仅供追溯。"
        reasons[key].append(cause[key])
    incoming = dict.fromkeys(heads, 0) if by_code is not None else None
    for key, card in heads.items():
        resolved = {}
        applicable = _dependencies(card, heads, worker_refs, history, protected)
        if effective is not None and (card.get("origin") == "worker" or "autoRefs" in card):
            card["decoupledRefs"] = [r.copy() for r in card["refs"] if r not in applicable]
        for ref in applicable:
            successor = pinned_successor(ref, heads.get(ref["id"]), by_code)
            issue = _mismatch(ref, heads, successor)
            if issue:
                reasons[key].append(issue)
                cause.setdefault(key, issue)
            else:
                children[successor["id"] if successor else ref["id"]].append(key)
                if incoming is not None:
                    incoming[key] += 1
            if effective is not None:
                pin = dict(id=successor["id"], rev=successor["rev"]) if successor and not issue else ref.copy()
                resolved[pin["id"]] = pin
        if effective is not None:
            effective[key] = list(resolved.values())
    if incoming is not None:
        # Kahn's residual vertices are precisely the cycles and their dependents.
        # A retirement can introduce a self-loop or a longer cycle after validation.
        ready = deque(k for k, count in incoming.items() if not count)
        while ready:
            for child in children[ready.popleft()]:
                incoming[child] -= 1
                if not incoming[child]:
                    ready.append(child)
        for key, count in incoming.items():
            if count:
                reasons[key].append(_CYCLE)
                cause[key] = _CYCLE
    pending = deque(cause)
    while pending:
        parent = pending.popleft()
        for child in children[parent]:
            if cause.get(child) == _CYCLE:
                continue
            reasons[child].append(f"上游 {_label(heads, parent)} 的依据已失效。{cause[parent]}")
            if child not in cause:
                cause[child] = cause[parent]
                pending.append(child)
    return reasons, cause


def _mark_private_provenance(heads, history, by_code, is_private, extra_refs=None, *, protected=None):
    """Follow privacy independently of the live dependency graph, at revision granularity."""
    history = history or {}
    extra_refs = extra_refs or {}
    current = {key: (key, card.get("rev")) for key, card in heads.items()}
    records = dict(history)
    records.update((current[key], card) for key, card in heads.items())
    revisions = defaultdict(list)
    for node in records:
        revisions[node[0]].append(node)
    children, derived = defaultdict(set), defaultdict(set)
    private, tags, inherited = set(), {}, defaultdict(set)
    for node, card in records.items():
        key = node[0]
        # Carry visibility markers only. Historical bodies, job content and
        # arbitrary labels must not become part of a derived card's view.
        tags[node] = set(_visibility_markers(card.get("tags"), card.get("provenanceTags")))
        if is_private(card):
            private.add(node)
            if card.get("provenanceTags") and is_private(dict(card, tags=card["provenanceTags"], localOnly=False)):
                derived[node].add(key)
        initial_refs = [
            ref for rev_num in {1, card.get("sharedFromRev", 1)}
            for ref in (history.get((key, rev_num)) or {}).get("refs", ())
        ] if (card.get("origin") == "worker" or "autoRefs" in card) else ()
        for source in card.get("compactedIds", ()):
            for version in revisions[source]:
                children[version].add((node, source))
        for ref in (*card.get("refs", ()), *card.get("compactedFrom", ()),
                    *initial_refs, *extra_refs.get(key, ())):
            parent = ref["id"]
            children[parent, ref["rev"]].add((node, parent))
            if parent in current:
                children[current[parent]].add((node, parent))
            for hop in checklist_chain(heads.get(parent), by_code):
                if hop["id"] == key:
                    break
                if hop["id"] in current:
                    children[current[hop["id"]]].add((node, parent))
    # One queue handles both current policy and the PDK markers that a later
    # filter_model_cards call may have to reevaluate with a stricter policy.
    queued = private | {node for node in records if tags[node]}
    pending = deque(queued)
    while pending:
        parent = pending.popleft()
        queued.remove(parent)
        for child, source in children[parent]:
            changed = False
            if parent in private:
                derived[child].add(source)
                if child not in private:
                    private.add(child)
                    changed = True
            if tags[parent]:
                inherited[child].update(tags[parent])
                if not tags[parent].issubset(tags[child]):
                    tags[child].update(tags[parent])
                    changed = True
            if changed and child not in queued:
                pending.append(child)
                queued.add(child)
    for node in private:
        records[node]["localOnly"] = True
    for node, markers in inherited.items():
        records[node]["provenanceTags"] = sorted(markers.union(records[node].get("provenanceTags", ())))
    derived = {node[0]: sources for node, sources in derived.items() if current.get(node[0]) == node}
    if protected is not None:
        protected.update(derived)
    else:
        # A service-level PDK restriction can become known after the store
        # projected the graph. Restore omitted confidential worker pins.
        for key, sources in derived.items():
            card = heads[key]
            if ("autoRefs" not in card and card.get("origin") != "worker") or "effectiveRefs" not in card:
                continue
            card["decoupledRefs"] = [r for r in card.get("decoupledRefs", ()) if r["id"] not in sources]
            refs = {r["id"]: r for r in card["effectiveRefs"]}
            for ref in card["refs"]:
                if ref["id"] in sources:
                    final = pinned_successor(ref, heads.get(ref["id"]), by_code)
                    pin = dict(id=final["id"], rev=final["rev"]) if final and final["state"] == "active" else ref.copy()
                    refs[pin["id"]] = pin
            card["effectiveRefs"] = list(refs.values())
    return set(derived)


def _project_dependencies(heads, history, worker_refs, clipped=()):
    """Add PMIC view metadata without changing any ledger field or digest."""
    _worker_history(heads, history)
    by_code = checklist_index(heads.values())
    effective, protected = {}, {}
    _mark_private_provenance(heads, history, by_code, _intrinsic_private, protected=protected)
    reasons, cause = _staleness(heads, clipped, by_code=by_code, worker_refs=worker_refs,
                                history=history, effective=effective, protected=protected)
    for key, card in heads.items():
        card["effectiveRefs"] = effective[key]
    return reasons, cause


def _display(card, heads, reasons, cause, by_code=None):
    head = heads[card["id"]]
    if card["rev"] == head["rev"]:
        if "effectiveRefs" in head and card is not head:
            card = dict(card, **{k: head[k] for k in (
                "effectiveRefs", "decoupledRefs", "autoRefs", "provenanceTags", "localOnly"
            ) if k in head})
        issues = reasons.get(card["id"], []).copy()
    else:
        issues = [f"本卡已有第 {head['rev']} 版，此版仅供追溯。"]
        for ref in card["refs"]:
            successor = pinned_successor(ref, heads.get(ref["id"]), by_code)
            issue = _mismatch(ref, heads, successor)
            parent = successor["id"] if successor else ref["id"]
            if not issue and parent in cause:
                issue = f"上游 {_label(heads, parent)} 的依据已失效。{cause[parent]}"
            if issue:
                issues.append(issue)
    if card["state"] == "retired":
        issues.append("本卡已撤回，仅供追溯。")
    return dict(card, revisions=head["rev"], stale=bool(issues), staleReasons=issues)


def _known_database(db):
    app = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not app and not version and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        return False
    _need(app == _APP_ID and version == 1, "知识库版本不匹配，请先核对备份。")
    return True


def _archive_rechecks(cards):
    """Propagate uncertain evidence through project and personal dependencies."""
    children, stale, questions = defaultdict(list), set(), set()
    for card in cards:
        key = card["id"]
        if card.get("stale"):
            stale.add(key)
        if card.get("kind") == "question":
            questions.add(key)
        for ref in card.get("effectiveRefs", card.get("refs", ())):
            children[ref["id"]].append(key)
    pending = deque(stale | questions)
    while pending:
        for child in children[pending.popleft()]:
            if child not in stale:
                stale.add(child)
                pending.append(child)
    return stale


def classify_for_archive(cards):
    """Classify only the project's own heads. No tier or permission comes from the client."""
    cards = list(cards)
    recheck = _archive_rechecks(cards)
    classified, notes = [], []
    counts = dict.fromkeys(dict(ARCHIVE_CATEGORIES), 0)
    tiers = dict.fromkeys(ARCHIVE_TIERS, 0)
    for card in cards:
        if card.get("library", "project") != "project" or card.get("projectId") == PERSONAL_PROJECT_ID:
            continue
        state, kind = card["state"], card["kind"]
        stale = card["id"] in recheck
        tier = {"retired": "retired_trace", "draft": "unverified_draft",
                "active": "needs_recheck" if stale else "verified"}[state]
        note = ""
        if state == "active" and kind == "question":
            tier = "unverified_draft"
            note = f"{card['code']} 待解问题不作为已核实结论"
        elif tier == "verified" and (not card.get("scope", "").strip() or not card.get("source", "").strip()):
            note = f"{card['code']} 缺少明确适用条件/来源定位，跨项目复用前请人工补核"
        if note:
            notes.append(note)
        fallback = "rules" if state == "active" and card.get("pinned") else "pending"
        category = _ARCHIVE_KINDS.get(kind, fallback)
        counts[category] += 1
        tiers[tier] += 1
        classified.append(dict(
            id=card["id"], code=card["code"], rev=card["rev"], kind=kind, state=state, stale=stale,
            title=card["title"], excerpt=card["body"][:200], scope=card.get("scope", ""),
            source=card.get("source", ""), tags=card.get("tags", []), category=category, tier=tier,
            verifyNote=note, canPromotePersonal=tier == "verified",
        ))
    return dict(
        cards=classified, storageLabel=ARCHIVE_STORAGE_LABEL, tiers=ARCHIVE_TIERS.copy(),
        categories=[dict(id=k, label=v, count=counts[k]) for k, v in ARCHIVE_CATEGORIES],
        verifyNotes=[
            f"{tiers['unverified_draft']} 张未核草稿已按「未核草稿·仅备查」归档，未混入现行结论。",
            f"{tiers['needs_recheck']} 张现行卡需重验，依据失效或存在未决问题，复用前须重新核验。",
            *notes,
        ],
    )


def _safe_provenance(raw_name, fallback_id, builder_fn):
    from core_export import _private

    # A project prefix can hide an absolute path, and punctuation can complete a sensitive phrase.
    folded = raw_name.casefold()
    roots = ("/home/", "/users/", "/root/", "/tmp/", "/mnt/", "/var/", "/etc/", "/opt/")
    fallback = fallback_id[:10]
    unsafe = any(root in folded for root in roots) or "\\\\" in raw_name or _private(raw_name)
    assembled = builder_fn(fallback if unsafe else raw_name)
    return builder_fn(fallback) if _private(assembled) else assembled


def _archive_request(pid, request_id, confirm_name, summary, category_overrides, promote_personal_ids):
    _identifier(pid, "P")
    request = _request_id(request_id)
    overrides = {} if category_overrides is None else category_overrides
    promote = [] if promote_personal_ids is None else promote_personal_ids
    _need(type(overrides) is dict and type(promote) is list, "请核对归档分类和本人知识选择。")
    for key, value in overrides.items():
        _identifier(key, "K")
        _need(type(value) is str and value in dict(ARCHIVE_CATEGORIES), "请选择有效的归档分类。")
    data = dict(action="archiveAndDeleteProject", projectId=pid,
                confirmName=_text(confirm_name, 200, "确认项目名称"),
                summary=_text(summary, 4000, "结项摘要"), categoryOverrides=overrides,
                promotePersonalIds=sorted({_identifier(key, "K") for key in promote}))
    return data, request, hashlib.sha256(_dump(data).encode()).hexdigest()


def _archive_folder(name, at, archive_id):
    component = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:48].strip(" .") or "项目"
    if re.fullmatch(r"(?i)(?:con|prn|aux|nul|(?:com|lpt)[0-9¹²³])(?:\..*)?", component):
        component = "_" + component
    return f"{at[:10].replace('-', '')}_{component}_{archive_id[2:10]}"


def _archive_snapshot(db, project, data, extra_stats, stale_ids, *, pmic_only=False, worker_refs=None,
                      local_ids=(), baseline_markers=(), visibility=None):
    pid = project["id"]
    _need(extra_stats is None or type(extra_stats) is dict, "项目统计无效。")
    # Personal heads participate in dependency checks, but their content never leaves the live ledger.
    heads = _heads(db, pid, full=pmic_only, include_kind=True)
    if pmic_only:
        reasons, _ = _project_dependencies(heads, _dependency_history(db, pid, heads), worker_refs)
    else:
        reasons, _ = _staleness(heads)
    history = defaultdict(list)
    for row in db.execute("SELECT * FROM card_revisions WHERE project_id=? ORDER BY id,rev", (pid,)):
        card = _card(row)
        if pmic_only:
            # Personal input visibility is retained independently of its local
            # identity. Keep the original project-to-project pins for audit.
            card["refs"] = [r for r in card["refs"] if heads.get(r["id"], {}).get("library") == "project"]
        # Internal job receipts, credentials and machine/peer identifiers are not portable.
        history[card["id"]].append({k: card[k] for k in _CONTENT | {
            "id", "rev", "code", "at", "reason", "origin", "revalidatedRev", "needsCheck"
        } if k in card})
    current = []
    for key, head in heads.items():
        stale = bool(reasons.get(key) or key in stale_ids)
        if head.get("library", "project") == "project" and head.get("project_id", pid) == pid:
            _need(history[key] and history[key][-1]["rev"] == head["rev"], "知识修订版本不完整。")
            current.append(dict(history[key][-1], stale=stale))
            if pmic_only:
                current[-1]["effectiveRefs"] = head["effectiveRefs"]
        else:
            current.append(dict(head, library="personal", stale=stale))
    result = classify_for_archive(current)
    cards = result["cards"]
    _need(len(cards) == len(history), "知识修订缺少当前版本，请核对备份。")
    overrides = data["categoryOverrides"]
    _need(overrides.keys() <= history.keys(), "归档分类中包含不属于该项目的卡片。")
    categories = dict.fromkeys(dict(ARCHIVE_CATEGORIES), 0)
    tiers = dict.fromkeys(ARCHIVE_TIERS, 0)
    for card in cards:
        key = card["id"]
        head = history[key][-1]
        if card["kind"] != "question" or card["state"] != "active":
            card["category"] = overrides.get(key, card["category"])
        card.update(body=head["body"], refs=head["refs"], history=history[key])
        if pmic_only:
            # Keep the portable policy with the archived revision. The existing
            # history JSON survives SQLite recovery without a schema migration.
            markers = _visibility_markers(heads[key].get("provenanceTags"), (visibility or {}).get(key))
            if markers:
                card["provenanceTags"] = head["provenanceTags"] = markers
        if pmic_only and (key in local_ids or heads[key].get("localOnly")):
            # Preserve confidentiality on the reusable copy even when a source
            # job disappears on close. Never rewrite the original ledger.
            card["tags"] = _nda_tags(card["tags"], baseline_markers)
        categories[card["category"]] += 1
        tiers[card["tier"]] += 1
    stats = dict(cardCount=len(cards), verifiedCount=tiers["verified"], total=len(cards), verified=tiers["verified"],
                 categoryCounts=categories, tierCounts=tiers)
    for field in ("runCount", "drawingCount"):
        count = (extra_stats or {}).get(field, 0)
        _need(type(count) is int and count >= 0, "项目统计无效。")
        stats[field] = count
    goals = [dict(row) for row in db.execute(
        "SELECT rev,goal,at,reason FROM project_goals WHERE project_id=? ORDER BY rev", (pid,)
    )]
    architectures = _architecture_history(db, pid)
    if architectures:
        stats.update(architectureCount=len(architectures), architectureRev=architectures[0]["rev"])
    archive_id, at = "A-" + uuid.uuid4().hex, _now()
    return dict(archiveId=archive_id, projectId=pid, projectName=project["name"],
                goal=project["goal"], goalRev=project["rev"], projectHistory=goals, archivedAt=at,
                summary=data["summary"], stats=stats, verifyNotes=result["verifyNotes"],
                cards=cards, architectures=architectures,
                folderName=_archive_folder(project["name"], at, archive_id))


def _check_archive_material(snapshot):
    # Reuse the existing offline export policy, including encoded paths and credentials.
    from core_export import _private_material

    _need(not _private_material(snapshot), "知识存档含疑似凭据或本机路径，请先核对，项目已保留。")


def _archive_manifest_bytes(snapshot):
    # Keep the legacy manifest byte-identical. The latest version is an API convenience only.
    manifest = snapshot.copy()
    manifest.pop("latestArchitecture", None)
    if not manifest.get("architectures"):
        manifest.pop("architectures", None)
    return _dump(manifest).encode()


def _markdown_block(text):
    # Keep user text inside indented Markdown code blocks, including embedded HTML and links.
    return "\n".join("    " + line for line in (text or "未填写").splitlines())


def architecture_markdown(architectures):
    block = _markdown_block
    lines = ["# 项目架构与典型应用拓扑", ""]
    for arch in architectures:
        topology = json.dumps(arch["topology"], ensure_ascii=False, sort_keys=True, indent=2)
        lines.extend([
            f"## V{arch['rev']} · 目标 R{arch['goalRev']} · {arch['status']} · {arch['at']}", "",
            block(arch["title"]), "", "修订原因", "", block(arch["reason"]), "",
            "架构正文", "", block(arch["cleanMarkdown"]), "",
            "典型应用拓扑", "", block(topology), "",
            "未决风险", "", block("\n".join(arch["openRisks"]) or "无记录"), "",
            "引用版本", "", block(_dump(arch["refs"])), "",
        ])
    return "\n".join(lines)


def _archive_files(snapshot):
    block = _markdown_block
    stats = snapshot["stats"]
    overview = [
        "# 知识存档总览", "", block(snapshot["projectName"]), "",
        f"原项目 ID {snapshot['projectId']} · 归档时间 {snapshot['archivedAt']}", "",
        f"## 最终目标 R{snapshot['goalRev']}", "", block(snapshot["goal"]), "",
        "## 结项摘要", "", block(snapshot["summary"]), "",
        f"知识卡 {stats['cardCount']} 张，已核实现行 {stats['verifiedCount']} 张，"
        f"工作 {stats['runCount']} 轮，图纸 {stats['drawingCount']} 份。", "",
        "## 保守核对提示", "", *["- " + note for note in snapshot["verifyNotes"]], "",
        "## 分类目录", "",
    ]
    files = {}
    architectures = snapshot.get("architectures")
    if architectures:
        overview.append(f"- [项目架构与典型应用拓扑]({ARCHITECTURE_FILE}) · {len(architectures)} 版")
        files[ARCHITECTURE_FILE] = architecture_markdown(architectures).encode()
    for index, (category, label) in enumerate(ARCHIVE_CATEGORIES, 1):
        filename = f"{index:02d}_{label}.md"
        overview.append(f"- [{label}]({filename}) · {stats['categoryCounts'][category]} 张")
        lines = [f"# {label}", ""]
        for card in snapshot["cards"]:
            if card["category"] != category:
                continue
            lines.extend([
                f"## {card['code']} R{card['rev']} · {ARCHIVE_TIERS[card['tier']]}", "",
                block(card["title"]), "", card["verifyNote"], "",
                "适用范围", "", block(card["scope"]), "", "来源定位", "", block(card["source"]), "",
                "标签", "", block("、".join(card["tags"])), "", "正文", "", block(card["body"]), "",
                "修订历史", "",
            ])
            for rev in card["history"]:
                lines.extend([f"- R{rev['rev']} · {rev['at']} · {rev['state']}", "",
                              block(rev.get("reason", "")), ""])
        files[filename] = "\n".join(lines).encode()
    files["README_知识存档总览.md"] = ("\n".join(overview) + "\n").encode()
    files["archive_manifest.json"] = _archive_manifest_bytes(snapshot)
    files["SHA256SUMS.txt"] = "".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}\n" for name, content in files.items()
    ).encode()
    return files


def _archive_dir(root, folder, *, on_create=None):
    _need(re.fullmatch(r'[0-9]{8}_[^<>:"/\\|?*\x00-\x1f]+_[a-f0-9]{8}', folder), "存档目录名异常。")
    base = root / "knowledge_archive"
    for path in (base, base / folder):
        if on_create is not None:
            path.mkdir(mode=0o700, exist_ok=path == base)
            if path != base:
                on_create()
        info = path.lstat()
        _need(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
              "存档库不能使用重定向路径。")
    return base / folder


def _read_archive_file(path, expected_size=None, *, expected_sha=None):
    info = path.lstat()
    _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
          and not getattr(info, "st_file_attributes", 0) & 0x400
          and (expected_size is None or info.st_size == expected_size), "存档文件类型或大小异常。")
    with path.open("rb") as stream:
        _need(os.path.samestat(info, os.fstat(stream.fileno())), "存档文件已变化。")
        if expected_size is None:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if expected_sha is None:
                return digest
            # Authenticate the manifest before allocating memory for its contents.
            _need(digest == expected_sha, "存档清单校验失败。")
            stream.seek(0)
            expected_size = info.st_size
        return stream.read(expected_size + 1)


def _write_archive_files(root, snapshot, rollback):
    files = _archive_files(snapshot)
    folder = snapshot["folderName"]
    original = None
    created = {}

    def discard():
        # Never recursively remove a directory or delete an externally replaced file.
        with suppress(OSError, ValueError):
            path = _archive_dir(root, folder)
            if original is None or os.path.samestat(original, path.lstat()):
                for file, info in created.items():
                    with suppress(OSError):
                        if info is not None and os.path.samestat(info, file.lstat()):
                            file.unlink()
                path.rmdir()

    directory = _archive_dir(root, folder, on_create=lambda: rollback.callback(discard))
    original = directory.lstat()
    for name, content in files.items():
        file = _archive_dir(root, folder) / name
        created[file] = None  # An exclusive-open collision must never remove someone else's file.
        with file.open("xb") as stream:
            try:
                created[file] = os.fstat(stream.fileno())
            finally:
                if created[file] is None:
                    # Keep the descriptor identity if interrupted before registration.
                    created[file] = os.stat(stream.fileno())
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    for name, content in files.items():
        file = _archive_dir(root, folder) / name
        _need(_read_archive_file(file) == hashlib.sha256(content).hexdigest(), "存档文件回读校验失败，项目已保留。")
    return hashlib.sha256(files["archive_manifest.json"]).hexdigest()


def _read_archive_manifest(directory, row):
    manifest = _read_archive_file(directory / "archive_manifest.json", expected_sha=row["manifest_sha"])
    _need(hashlib.sha256(manifest).hexdigest() == row["manifest_sha"], "存档清单校验失败。")
    return json.loads(manifest)


def _disk_verified(root, row):
    try:
        directory = _archive_dir(root, row["folder_name"])
        manifest = _read_archive_manifest(directory, row)
        # Derive the allowed names and hashes from the trusted snapshot.
        # This also rejects a Markdown file and checksum list forged together.
        expected = _archive_files(manifest)["SHA256SUMS.txt"]
        checks = _read_archive_file(directory / "SHA256SUMS.txt", len(expected))
        if checks != expected:
            return False
        for line in checks.decode().splitlines():
            digest, name = line.split("  ", 1)
            actual = row["manifest_sha"] if name == "archive_manifest.json" else _read_archive_file(directory / name)
            if actual != digest:
                return False
        return True
    except (ValueError, OSError):
        return False


def _save_archive(db, snapshot, manifest_sha):
    key = snapshot["archiveId"]
    db.execute("INSERT INTO knowledge_archives VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
        key, snapshot["projectId"], snapshot["projectName"], snapshot["goal"], snapshot["goalRev"],
        snapshot["archivedAt"], snapshot["summary"], _dump(snapshot["verifyNotes"]),
        _dump(dict(snapshot["stats"], projectHistory=snapshot["projectHistory"])),
        snapshot["folderName"], manifest_sha,
    ))
    db.executemany("INSERT INTO archived_cards VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        (key, c["id"], c["code"], c["rev"], c["category"], c["tier"], c["state"], c["stale"],
         c["kind"], c["title"], c["body"], c["scope"], c["source"], _dump(c["tags"]), _dump(c["refs"]),
         _dump(c["history"]), c["verifyNote"]) for c in snapshot["cards"]
    ))
    db.executemany("INSERT INTO archived_architectures VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        (key, a["rev"], a["title"], a["markdown"], a["cleanMarkdown"],
         _dump(dict(a["topology"], drawingBasis=a["drawingBasis"]) if "drawingBasis" in a else a["topology"]),
         a["status"], _dump(a["openRisks"]), a["runId"], a["jobId"], a["jobVersion"], a["goalRev"],
         _dump(a["refs"]), a["reason"], a["at"]) for a in snapshot["architectures"]
    ))


def _archive_meta(row):
    stats = json.loads(row["stats"])
    return dict(archiveId=row["archive_id"], projectId=row["project_id"], projectName=row["project_name"],
                goal=row["goal"], goalRev=row["goal_rev"], archivedAt=row["archived_at"], summary=row["summary"],
                verifyNotes=json.loads(row["verify_notes"]), projectHistory=stats.pop("projectHistory"),
                folderName=row["folder_name"], stats=stats)


def _archived_card(row, *, full):
    card = dict(id=row["card_id"], code=row["code"], rev=row["rev"], category=row["category"],
                tier=row["tier"], state=row["state"], stale=bool(row["stale"]), kind=row["kind"],
                title=row["title"], excerpt=row["body"][:200], scope=row["scope"], source=row["source"],
                tags=json.loads(row["tags"]), verifyNote=row["verify_note"],
                canPromotePersonal=row["tier"] == "verified")
    if full:
        card.update(body=row["body"], refs=json.loads(row["refs"]), history=json.loads(row["history"]))
        markers = card["history"][-1].get("provenanceTags") if card["history"] else None
    else:
        markers = json.loads(row["provenance_tags"]) if row["provenance_tags"] else None
    if markers:
        card["provenanceTags"] = markers
    return card


def _archive_labels():
    return dict(categories=[dict(id=k, label=v) for k, v in ARCHIVE_CATEGORIES],
                tiers=ARCHIVE_TIERS.copy(), storageLabel=ARCHIVE_STORAGE_LABEL)


def _archives_exist(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_archives'"
    ).fetchone()


def _archive_row(db, archive_id):
    row = _archives_exist(db) and db.execute(
        "SELECT * FROM knowledge_archives WHERE archive_id=?", (archive_id,)
    ).fetchone()
    _match(row, "知识存档不存在。")
    return row


def _load_archive(db, row, root):
    snapshot = _archive_meta(row)
    snapshot["cards"] = [_archived_card(card, full=True) for card in db.execute(
        "SELECT * FROM archived_cards WHERE archive_id=? ORDER BY rowid", (row["archive_id"],)
    )]
    architectures = []
    count = snapshot["stats"].get("architectureCount", 0)
    if count and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archived_architectures'"
    ).fetchone():
        architectures = [_architecture_data(arch) for arch in db.execute(
            "SELECT * FROM archived_architectures WHERE archive_id=? ORDER BY rev DESC", (row["archive_id"],)
        )]
    if len(architectures) < count:
        # Only missing architecture rows may be recovered from the authenticated manifest.
        directory = _archive_dir(root, row["folder_name"])
        architectures = _read_archive_manifest(directory, row).get("architectures", [])
    snapshot["architectures"] = architectures
    _need(hashlib.sha256(_archive_manifest_bytes(snapshot)).hexdigest() == row["manifest_sha"], "存档快照校验失败。")
    snapshot["latestArchitecture"] = architectures[0] if architectures else None
    return snapshot


def _delete_project_rows(db, pid):
    _identifier(pid, "P")
    tables = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND (name GLOB 'collab_*' OR name GLOB 'project_*')"
    )}
    # Dependents go first. Nonces and other records without a project owner are global.
    order = ("pending_marks", "auto_publications", "legacy_publications", "goals", "outbox",
             "events", "cards", "card_proposals", "demands", "takeovers", "conflicts", "rooms")
    for suffix in order:
        table = "collab_" + suffix
        if table in tables:
            columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            column = "project" if "project" in columns else "project_id"
            db.execute(f"DELETE FROM {table} WHERE {column}=?", (pid,))
    # SQLite DDL is transactional. Never use executescript here (implicit commit).
    for table in ("project_architecture_demotions", "project_module_architectures", "project_architectures"):
        if table in tables:
            db.execute(f"DROP TRIGGER IF EXISTS {table}_DELETE")
            db.execute(f"DELETE FROM {table} WHERE project_id=?", (pid,))
            _protect(db, table, ("DELETE",))
    protected = ("project_goals", "card_revisions", "candidate_sources")
    for table in protected:
        db.execute(f"DROP TRIGGER IF EXISTS {table}_DELETE")
    for table in ("candidate_sources", "card_heads", "card_revisions", "project_goals"):
        db.execute(f"DELETE FROM {table} WHERE project_id=?", (pid,))
    db.execute("DELETE FROM projects WHERE id=?", (pid,))
    for table in protected:
        _protect(db, table, ("DELETE",))


class CoreStore:
    def __init__(self, root: Path, *, pmic_only=False, worker_refs=None):
        self.root = Path(os.path.abspath(root))
        self.pmic_only = pmic_only
        # Edition checks belong at projection/validation time. An existing
        # collaboration desk may attach the PMIC edition after construction.
        self.worker_refs = worker_refs
        _need(not self.root.drive.startswith("\\\\"), "知识库需要本机目录。")
        self.db = self.root / "core.sqlite3"
        self.collab = None

    @contextmanager
    def _open(self, write=False):
        try:
            for path in (*reversed(self.root.parents), self.root):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    if not write:
                        yield None
                        return
                    path.mkdir(exist_ok=True, mode=0o700)
                    info = path.lstat()
                _need(
                    stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                    "知识库目录不能使用重定向路径。",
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
                    and not getattr(info, "st_file_attributes", 0) & 0x400,
                    "知识库或日志文件类型异常。",
                )
            if not self.db.exists() and not write:
                yield None
                return
            mode = "rwc" if write else "ro"
            uri = self.db.as_uri() + "?mode=" + mode
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                if write:
                    # An existing foreign database must remain byte-identical. SQLite
                    # cannot switch journal mode inside a transaction. Serialize the
                    # one-time transition, then re-check identity under the write lock.
                    with _WAL_SETUP:
                        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                            _known_database(db)
                            _need(db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal",
                                  "知识库无法启用 WAL。")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if not _known_database(db):
                    if not write:
                        yield None
                        return
                    _initialize(db)
                elif write:
                    _ensure_archives(db)
                    _ensure_architectures(db)
                    _ensure_module_architectures(db)
                yield db
        except (OSError, sqlite3.Error, json.JSONDecodeError) as exc:
            if isinstance(exc, sqlite3.Error) and sqlite_busy(exc):
                raise StorageError("知识库正在写入，请稍后重试原请求。") from None
            if isinstance(exc, sqlite3.IntegrityError):
                raise Conflict("记录冲突，请刷新知识库后重试。") from None
            if isinstance(exc, sqlite3.OperationalError):
                raise StorageError("知识库暂时无法访问，请检查本地目录和存储空间。") from None
            raise StorageError("知识库无法完整读取或保存，请核对文件和备份。") from None

    classify_for_archive = staticmethod(classify_for_archive)

    def goal_history_map(self, project_id):
        """Read just the immutable goal texts for a run citation walk."""
        _identifier(project_id, "P")
        with self._open() as db:
            if db is None:
                return {}
            return dict(db.execute("SELECT rev,goal FROM project_goals WHERE project_id=?", (project_id,)))

    def list_architectures(self, project_id, *, include_refs=False, include_latest=False, include_blocks=False,
                           include_demoted=False):
        _identifier(project_id, "P")
        with self._open() as db:
            _versions(db, project_id)
            return _architecture_versions(db, project_id, include_refs=include_refs,
                                          include_latest=include_latest, include_blocks=include_blocks,
                                          include_demoted=include_demoted)

    def architecture_snapshot(self, project_id, rev, *, include_demoted=True):
        """Read one validated revision after the caller has already listed its history."""
        _identifier(project_id, "P")
        _revision(rev)
        with self._open() as db:
            _versions(db, project_id)
            if not include_demoted:
                _match(any(v["rev"] == rev for v in _architecture_versions(db, project_id)),
                       "项目架构版本不存在，请刷新后核对。")
            return _architecture(db, project_id, rev)

    def get_architecture(self, project_id, rev=None, *, include_refs=False, include_blocks=False,
                         include_demoted=False):
        _identifier(project_id, "P")
        if rev not in (None, ""):
            if type(rev) is str and re.fullmatch(r"[0-9]{1,16}", rev):
                rev = int(rev)
            _revision(rev)
        with self._open() as db:
            _versions(db, project_id)
            versions = _architecture_versions(db, project_id, include_refs=include_refs, include_blocks=include_blocks,
                                              include_demoted=include_demoted)
            current = versions[0]["rev"] if versions else 0
            _match(not rev or any(v["rev"] == rev for v in versions), "项目架构版本不存在，请刷新后核对。")
            return dict(projectId=project_id, currentRev=current, versions=versions,
                        architecture=_architecture(db, project_id, rev or current) if current else None)

    def list_module_architectures(self, project_id, *, include_refs=False):
        pid = _identifier(project_id, "P")
        with self._open() as db:
            _versions(db, pid)
            return _module_versions(db, pid, include_refs=include_refs)

    def get_module_architecture(self, project_id, module_key, rev=None, *, include_refs=False):
        pid = _identifier(project_id, "P")
        key = _text(module_key, 160, "模块编号", required=True)
        if rev not in (None, ""):
            if type(rev) is str and re.fullmatch(r"[0-9]{1,16}", rev):
                rev = int(rev)
            _revision(rev)
        with self._open() as db:
            _versions(db, pid)
            versions = _module_versions(db, pid, key, include_refs=include_refs)
            current = versions[0]["rev"] if versions else 0
            _match(current or not rev, "模块架构版本不存在，请刷新后核对。")
            return dict(projectId=pid, moduleKey=key, currentRev=current, versions=versions,
                        moduleArchitecture=_module_document(db, pid, key, rev or current) if current else None)

    def _module_receipt(self, db, pid, key, request, fingerprint):
        prior = self._receipt(db, request, fingerprint)
        if prior:
            _match(not key or key == prior["moduleKey"], "请求对应的模块已变化。")
            doc = _module_document(db, pid, prior["moduleKey"], prior["rev"])
            _match(doc["at"] == prior.pop("at"), "模块架构已清退，请刷新后核对。")
            return dict(ok=True, projectId=pid, **prior, replayed=True, moduleArchitecture=doc)

    def module_architecture_receipt(self, project_id, module_key, request_id, fingerprint):
        pid = _identifier(project_id, "P")
        request = _request_id(request_id)
        with self._open() as db:
            if db is not None:
                return self._module_receipt(db, pid, module_key, request, fingerprint)

    def save_module_architecture(self, project_id, module_key, title, markdown, topology, **fields):
        return self._write_module(project_id, module_key, title, markdown, topology, arch_rev=None, **fields)

    def demote_architecture_to_module(self, project_id, arch_rev, module_key, title, markdown, topology, **fields):
        return self._write_module(project_id, module_key, title, markdown, topology,
                                  arch_rev=_revision(arch_rev), **fields)

    def _write_module(self, project_id, module_key, title, markdown, topology, *, arch_rev, module_id, module_name,
                      sys_arch_rev=0, charter, status="manual", open_risks=None, source_key="", run_id="", job_id="",
                      job_version=0, goal_rev=None, refs=None, reason="", request_id, request_fingerprint=None):
        pid = _identifier(project_id, "P")
        request = _request_id(request_id)
        key = _text(module_key, 160, "模块编号", required=True)
        module_id = _text(module_id, 160, "模块标识")
        module_name = _text(module_name, 160, "模块名称", required=True)
        _need(type(sys_arch_rev) is int and 0 <= sys_arch_rev < 2**53, "系统架构版本无效。")
        _need(type(charter) is dict, "模块任务书应为对象。")
        title = _text(title, 160, "架构标题", required=True)
        markdown = _text(markdown, 512000, "架构正文", required=True, keep=True)
        _need(type(topology) is dict, "架构拓扑应为对象。")
        _need(status in ("verified", "needs_verify", "needs_decision", "manual"), "架构状态无效。")
        risks = [] if open_risks is None else open_risks
        _need(type(risks) is list, "未决风险应为列表。")
        risks = [_text(r, 32000, "未决风险", required=True) for r in risks]
        source_key = _text(source_key, 512, "架构来源标识")
        run_id = _text(run_id, 128, "工作包编号")
        job_id = _text(job_id, 128, "任务编号")
        _need(type(job_version) is int and 0 <= job_version < 2**53, "任务版本无效。")
        if goal_rev is not None:
            _revision(goal_rev)
        references = _refs([] if refs is None else refs, limit=EXPORT_MAX_CARDS, allow_digest=True)
        reason = _text(reason, 1000, "架构修订原因")
        fields = (title, markdown, _dump(topology), status, _dump(risks), source_key, run_id, job_id, job_version)
        identity = (module_id, module_name, sys_arch_rev, _dump(charter))
        payload = ["moduleArchitecture", pid, arch_rev, key, *identity, *fields, goal_rev, references, reason]
        fingerprint = request_fingerprint or hashlib.sha256(_dump(payload).encode()).hexdigest()
        with self._open(write=True) as db:
            project = db.execute("SELECT rev FROM projects WHERE id=?", (pid,)).fetchone()
            _match(project, "项目不存在，请刷新后重新选择。")
            if prior := self._module_receipt(db, pid, key, request, fingerprint):
                return prior
            if arch_rev:
                _match(any(v["rev"] == arch_rev for v in _architecture_versions(db, pid)),
                       "项目架构版本不存在，请刷新后核对。")
            if sys_arch_rev:
                _match(db.execute("SELECT 1 FROM project_architectures WHERE project_id=? AND rev=?",
                                  (pid, sys_arch_rev)).fetchone(), "模块所引用的系统架构不存在。")
            existing = source_key and db.execute(
                "SELECT rev FROM project_module_architectures WHERE project_id=? AND module_key=? AND source_key=?",
                (pid, key, source_key)).fetchone()
            if existing:
                rev = existing["rev"]
            else:
                rev = db.execute("SELECT coalesce(max(rev),0)+1 FROM project_module_architectures "
                                 "WHERE project_id=? AND module_key=?", (pid, key)).fetchone()[0]
                db.execute("INSERT INTO project_module_architectures VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (pid, key, rev, module_id, module_name, sys_arch_rev, *fields[:3], _dump(charter), *fields[3:],
                            goal_rev or project["rev"], _architecture_pins(db, pid, references), reason, _now()))
            doc = _module_document(db, pid, key, rev)
            locator = dict(moduleKey=key, rev=rev)
            if arch_rev:
                db.execute("INSERT INTO project_architecture_demotions VALUES(?,?,?,?,?,?)",
                           (pid, arch_rev, key, rev, reason, _now()))
                current = db.execute("SELECT coalesce(max(rev),0) FROM project_architectures WHERE project_id=?"
                                     + _arch_filter(db, False), (pid,)).fetchone()[0]
                locator.update(demotedArchRev=arch_rev, currentRev=current, moduleRev=rev)
            db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, _dump(dict(locator, at=doc["at"]))))
            return dict(ok=True, projectId=pid, **locator, replayed=bool(existing), moduleArchitecture=doc)

    def _architecture_receipt(self, db, pid, request, fingerprint):
        prior = self._receipt(db, request, fingerprint)
        if prior:
            rev = prior["rev"]
            architecture = _architecture(db, pid, rev)
            _match(architecture["at"] == prior["at"], "项目架构已清退，请刷新后核对。")
            return dict(ok=True, projectId=pid, rev=rev, replayed=True, architecture=architecture, **prior.get("patch", {}))

    def architecture_receipt(self, project_id, request_id, fingerprint):
        """Resolve a committed publication before evaluating today's job state."""
        pid = _identifier(project_id, "P")
        request = _request_id(request_id)
        with self._open() as db:
            if db is not None:
                return self._architecture_receipt(db, pid, request, fingerprint)

    def save_architecture(self, project_id, title, markdown, topology, *, status="manual",
                          open_risks=None, source_key="", run_id="", job_id="", job_version=0,
                          goal_rev=None, refs=None, reason="", request_id, request_fingerprint=None, patch=None):
        """Append a local version without advancing the export ledger's project/card counter."""
        pid = _identifier(project_id, "P")
        request = _request_id(request_id)
        title = _text(title, 160, "架构标题", required=True)
        markdown = _text(markdown, 512000, "架构正文", required=True, keep=True)
        _need(type(topology) is dict, "架构拓扑应为对象。")
        _need(status in ("verified", "needs_verify", "needs_decision", "manual"), "架构状态无效。")
        risks = [] if open_risks is None else open_risks
        _need(type(risks) is list, "未决风险应为列表。")
        risks = [_text(r, 32000, "未决风险", required=True) for r in risks]
        source_key = _text(source_key, 512, "架构来源标识")
        run_id = _text(run_id, 128, "工作包编号")
        job_id = _text(job_id, 128, "任务编号")
        _need(type(job_version) is int and 0 <= job_version < 2**53, "任务版本无效。")
        if goal_rev is not None:
            _revision(goal_rev)
        references = _refs([] if refs is None else refs, limit=EXPORT_MAX_CARDS, allow_digest=True)
        reason = _text(reason, 1000, "架构修订原因")
        fields = (title, markdown, _dump(topology), status, _dump(risks), source_key, run_id, job_id, job_version)
        payload = ["saveArchitecture", pid, *fields, goal_rev, references, reason]
        # A browser retry binds to the submitted fields. Synthesis may change with later goals or jobs.
        fingerprint = request_fingerprint or hashlib.sha256(_dump(payload).encode()).hexdigest()
        with self._open(write=True) as db:
            project = db.execute("SELECT rev FROM projects WHERE id=?", (pid,)).fetchone()
            _match(project, "项目不存在，请刷新后重新选择。")
            prior = self._architecture_receipt(db, pid, request, fingerprint)
            if prior:
                return prior
            existing = source_key and db.execute(
                "SELECT rev FROM project_architectures WHERE project_id=? AND source_key=? AND source_key!=''",
                (pid, source_key),
            ).fetchone()
            if existing:
                rev = existing["rev"]
            else:
                rev = db.execute(
                    "SELECT coalesce(max(rev),0)+1 FROM project_architectures WHERE project_id=?", (pid,)
                ).fetchone()[0]
                db.execute("INSERT INTO project_architectures VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    pid, rev, *fields, goal_rev or project["rev"], _architecture_pins(db, pid, references), reason, _now(),
                ))
            architecture = _architecture(db, pid, rev)
            # Keep only a locator in global receipts. Closing moves the full version into the archive.
            receipt = _dump(dict(rev=rev, at=architecture["at"], **({"patch": patch} if patch else {})))
            db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, receipt))
            return dict(ok=True, projectId=pid, rev=rev, replayed=bool(existing), architecture=architecture, **(patch or {}))

    def distillation_receipt(self, request_id, fingerprint, *, original=None):
        """Bind a concurrent caller's own retry ID to the committed selection, without duplicating cards."""
        request = _request_id(request_id)
        share = original is not None and original != request
        with self._open(write=share) as db:
            prior = self._receipt(db, request, fingerprint) if db is not None else None
            if prior is None and share:
                prior = self._receipt(db, _request_id(original), fingerprint)
                if prior:
                    db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, _dump(prior)))
            return prior

    def batch_capture_drafts(self, project_id, cards, request_id, *, distillation=None, origin="human",
                             _provenance_tags=None):
        """The entire batch and its per-card receipts share one write transaction."""
        _identifier(project_id, "P")
        request = _request_id(request_id)
        limit = 6 if distillation is not None else 24
        _need(origin in ("human", "worker"), "草稿来源无效。")
        _need(type(cards) is list and 1 <= len(cards) <= limit, f"请一次选择 1 至 {limit} 张草稿。")
        items = []
        for card in cards:
            _need(type(card) is dict, "请核对草稿字段。")
            item = dict(card, action="capture", requestId=uuid.uuid4().hex, projectId=project_id,
                        state="draft", library="project", shared=False, refs=[], pinned=False)
            _need(card.get("origin", "human") in ("human", "worker"), "草稿来源无效。")
            if distillation is not None or origin == "worker":
                item["origin"] = "worker"
            items.append(_prepare(item, worker=False)[0])
        # Model output may vary. Distillation retries bind to the original input, not the generated text.
        fingerprint = (distillation["fingerprint"] if distillation is not None else
                       hashlib.sha256(_dump(["batchCaptureDrafts", items]).encode()).hexdigest())
        with self._open(write=True) as db:
            if (prior := self._receipt(db, request, fingerprint)) is not None:
                return prior
            created = []
            numbers = {}
            for item in items:
                answer = self.change(dict(item, requestId=uuid.uuid4().hex), _db=db, _numbers=numbers,
                                     **({"_provenance_tags": _provenance_tags} if _provenance_tags else {}))
                title = item.get("title") or item["body"].strip().splitlines()[0][:160]
                info = dict(id=answer["id"], code=answer["code"], rev=answer["rev"], title=title)
                if distillation is not None:
                    info["kind"] = item.get("kind", "note")
                created.append(info)
            if distillation is None:
                receipt = dict(ok=True, created=created)
            else:
                receipt = dict(ok=True, source=distillation["source"], engine=distillation["engine"],
                               count=len(created), cards=created)
            db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, _dump(receipt)))
            return receipt

    @contextmanager
    def batch_adopt_cards(self, fields, request):
        """Reserve the writer before checking live heads. A replay needs no further validation."""
        fingerprint = hashlib.sha256(_dump(dict(fields, requestId=request.hex)).encode()).hexdigest()
        with self._open(write=True) as db:
            prior = self._receipt(db, request.hex, fingerprint)
            if prior is not None:
                yield None, prior
                return
            answer = dict(ok=True, projectId=fields["projectId"], adoptedCount=len(fields["items"]), adopted=[])
            yield db, answer
            _match(len(answer["adopted"]) == answer["adoptedCount"], "批量采纳未完成，请重新核对。")
            db.execute("INSERT INTO requests VALUES(?,?,?)", (request.hex, fingerprint, _dump(answer)))

    def archive_receipt(self, project_id, request_id, *, confirm_name, summary="",
                        category_overrides=None, promote_personal_ids=None):
        _, request, fingerprint = _archive_request(
            project_id, request_id, confirm_name, summary, category_overrides, promote_personal_ids
        )
        with self._open() as db:
            return self._receipt(db, request, fingerprint) if db is not None else None

    def has_project(self, project_id):
        _identifier(project_id, "P")
        with self._open() as db:
            return db is not None and bool(db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone())

    def archived_project_ids(self) -> set[str]:
        """Exclude projects re-created by joining a team after an earlier close."""
        with self._open() as db:
            if not _archives_exist(db):
                return set()
            return {row[0] for row in db.execute(
                "SELECT project_id FROM knowledge_archives EXCEPT SELECT id FROM projects"
            )}

    def _copy_draft(self, db, card, project, library, provenance, *, strip_tags=(), _numbers=None):
        # Keep the trace visible even when an original source already reached the editor's limit.
        provenance = _text(provenance, 2000, "来源")
        source = card["source"]
        available = 2000 - len(provenance) - (1 if source else 0)
        if len(source) > available:
            source = source[:available - 1] + "…" if available > 0 else ""
        composed = "\n".join(filter(None, (source, provenance)))
        data = dict(action="capture", kind=card["kind"], title=card["title"], body=card["body"],
                    scope=card["scope"], tags=card["tags"], refs=[], shared=False, state="draft",
                    library=library, source=_text(composed, 2000, "来源"))
        if self.pmic_only and (markers := _visibility_markers(card.get("provenanceTags"), card["tags"])):
            data["provenanceTags"] = markers
        if strip_tags:
            data["tags"] = [tag for tag in card["tags"] if tag not in strip_tags]
        # Archive cards keep the original identity only in the revision history.
        original = card["history"][-1] if card.get("history") else card
        worker = (original.get("aiGenerated") is True
                  or original.get("origin") == "worker" and card.get("state") != "active"
                  or bool(original.get("unverifiedWorkerDraft")))
        if worker:
            data["origin"] = "worker"
        if original.get("needsCheck") or original.get("reason") == SPEC_CHECK_REASON:
            data["reason"] = SPEC_CHECK_REASON
        owner, key, rev, code = self._write_card(
            db, project, data, worker, revalidate=False, allow_peer_edit=False, author_name="", _numbers=_numbers,
            pmic_only=self.pmic_only, worker_refs=self.worker_refs,
        )
        db.execute("UPDATE projects SET version=version+1 WHERE id=?", (owner,))
        answer = dict(ok=True, id=key, code=code, rev=rev, library=library)
        if self.collab and library == "project":
            self.collab.on_store(db, data, dict(answer, projectId=project))
        return answer

    def convert_card(self, project_id, card_id, *, target_library, request_id, stale_ids=(), source_rev=None,
                     strip_tags=(), check_personal_kind=None, _local_ids=(), _visibility=()):
        """Copy a current head to the other library as a private, unverified draft."""
        _identifier(project_id, "P")
        _identifier(card_id, "K")  # Both libraries use K- UUIDs. Their display codes differ.
        _need(target_library in ("personal", "project"), "请选择项目知识或本人知识。")
        request = _request_id(request_id)
        identity = ["convertKnowledgeCard", project_id, card_id, target_library]
        if source_rev is not None:
            identity.append(_revision(source_rev))
        fingerprint = hashlib.sha256(_dump(identity).encode()).hexdigest()
        with self._open(write=True) as db:
            if (prior := self._receipt(db, request, fingerprint)) is not None:
                return prior
            project = db.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
            _match(project, "项目不存在，请刷新后重新选择。")
            if target_library == "personal":
                owner, destination = project_id, PERSONAL_PROJECT_ID
                source_library, prefix = "project", "K"
            else:
                owner, destination = PERSONAL_PROJECT_ID, project_id
                source_library, prefix = "personal", "M"
            row = db.execute(
                """SELECT r.* FROM card_heads h JOIN card_revisions r USING(project_id,id,rev)
                   WHERE h.project_id=? AND h.id=?""", (owner, card_id)
            ).fetchone()
            _match(row, "请从当前项目知识与本人知识中选择正确的来源卡。")
            card = _card(row)
            _match(source_rev is None or card["rev"] == source_rev, "来源知识卡已有新修订，请刷新核对后再转化。")
            _match(card["library"] == source_library and re.fullmatch(prefix + r"[0-9]{3,}", card["code"]),
                   "来源卡的知识库归属或编号无效。")
            _match(card["state"] != "retired", "已撤回的知识卡不能转化。")
            stale = card["state"] != "active" or card_id in stale_ids
            if self.pmic_only:
                heads = _heads(db, project_id, full=True)
                pins = _dependency_history(db, project_id, heads)
                reasons, _ = _project_dependencies(heads, pins, self.worker_refs)
                stale = stale or card_id in reasons
                card["provenanceTags"] = _visibility_markers(heads[card_id].get("provenanceTags"), _visibility)
                if card_id in _local_ids or heads[card_id].get("localOnly"):
                    card["tags"] = _nda_tags(card["tags"], strip_tags)
            if target_library == "personal":
                if check_personal_kind:
                    check_personal_kind(card["kind"])
                provenance = _safe_provenance(
                    project["name"], project_id,
                    lambda name: f"源自项目《{name}》· {card['code']}@r{card['rev']}（跨项目复用前请核对通用工况）",
                )
                if stale or (not self.pmic_only and card_id in _staleness(_heads(db, project_id))[0]):
                    scope = "[原项目卡状态：待核或需复查 · 复用前须重新核验]\n" + card["scope"]
                    card["scope"] = scope if len(scope) <= 2000 else scope[:1999] + "…"
            else:
                provenance = f"源自本人知识 {card['code']}@r{card['rev']}（启用前请核对本项目指标与工况）"
            receipt = self._copy_draft(db, card, destination, target_library, provenance, strip_tags=strip_tags)
            receipt.update(state="draft", sourceId=card["id"], sourceCode=card["code"], sourceRev=card["rev"])
            db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, _dump(receipt)))
            return receipt

    def archive_and_delete_project(self, project_id, *, confirm_name, summary="", category_overrides=None,
                                   promote_personal_ids=None, extra_stats=None, request_id,
                                   stale_ids=(), guard=None, strip_tags=(), _local_ids=(), _visibility=None):
        data, request, fingerprint = _archive_request(
            project_id, request_id, confirm_name, summary, category_overrides, promote_personal_ids
        )
        with ExitStack() as rollback:
            with self._open(write=True) as db:
                if (prior := self._receipt(db, request, fingerprint)) is not None:
                    return prior
                project = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
                _match(project, "项目不存在，请刷新后重新选择。")
                _need(data["confirmName"] == project["name"], "输入的确认项目名称与当前项目不一致。")
                snapshot = _archive_snapshot(db, project, data, extra_stats, set(stale_ids),
                                             pmic_only=self.pmic_only, worker_refs=self.worker_refs,
                                             local_ids=_local_ids, baseline_markers=strip_tags, visibility=_visibility)
                _check_archive_material(snapshot)
                if guard:
                    guard(snapshot)
                manifest_sha = _write_archive_files(self.root, snapshot, rollback)
                promote = set(data["promotePersonalIds"])
                promoted = 0
                numbers = {}
                for card in snapshot["cards"]:
                    if card["id"] in promote and card["tier"] == "verified":
                        provenance = _safe_provenance(
                            project["name"], project_id,
                            lambda name: f"源自已结项存档 {name} · {card['code']}@r{card['rev']}（跨项目复用前请核对工况）",
                        )
                        self._copy_draft(db, card, project_id, "personal", provenance, strip_tags=strip_tags,
                                         _numbers=numbers)
                        promoted += 1
                _save_archive(db, snapshot, manifest_sha)
                _delete_project_rows(db, project_id)
                next_project = db.execute(
                    "SELECT id FROM projects WHERE id!=? ORDER BY rowid LIMIT 1", (PERSONAL_PROJECT_ID,)
                ).fetchone()
                receipt = dict(ok=True, archiveId=snapshot["archiveId"], projectName=project["name"],
                               folderName=snapshot["folderName"], archivedCount=len(snapshot["cards"]),
                               promotedCount=promoted, nextProjectId=next_project[0] if next_project else "")
                db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, _dump(receipt)))
            # Cancel rollback only after SQLite has successfully committed.
            rollback.pop_all()
            return receipt

    def archive_summary(self):
        total = cards = verified = 0
        with self._open() as db:
            if _archives_exist(db):
                total = db.execute("SELECT count(*) FROM knowledge_archives").fetchone()[0]
                cards, verified = db.execute(
                    "SELECT count(*),count(*) FILTER (WHERE tier='verified') FROM archived_cards"
                ).fetchone()
        return dict(archiveCount=total, archivedCardCount=cards, verifiedCardCount=verified,
                    storageLabel=ARCHIVE_STORAGE_LABEL)

    def list_archives(self, query="", category="", tier=""):
        terms = _fold(_text(query, 200, "存档检索内容")).split()
        _need(type(category) is str and (not category or category in dict(ARCHIVE_CATEGORIES)), "存档分类无效。")
        _need(type(tier) is str and (not tier or tier in ARCHIVE_TIERS), "核对层级无效。")
        archives = []
        with self._open() as db:
            if _archives_exist(db):
                for row in db.execute("SELECT * FROM knowledge_archives ORDER BY archived_at DESC,rowid DESC"):
                    item = _archive_meta(row)
                    item.pop("projectHistory")
                    metadata = _fold("\n".join(item[k] for k in ("projectName", "projectId", "goal", "summary")))
                    required = [term for term in terms if term not in metadata]
                    matches = []
                    markers = "json_extract(history,'$[#-1].provenanceTags')" if self.pmic_only else "NULL"
                    for card in db.execute(
                        f"""SELECT card_id,code,rev,category,tier,state,stale,kind,title,body,scope,source,tags,
                                  verify_note,{markers} AS provenance_tags
                           FROM archived_cards
                           WHERE archive_id=? AND (?='' OR category=?) AND (?='' OR tier=?) ORDER BY rowid""",
                        (item["archiveId"], category, category, tier, tier),
                    ):
                        summary = _archived_card(card, full=False)
                        if required:
                            text = _fold("\n".join((card["code"], card["title"], card["body"], card["scope"],
                                                    card["source"], *summary["tags"])))
                            if not all(term in text for term in required):
                                continue
                        matches.append(dict(summary, cardId=summary["id"]))
                    if matches or not (required or category or tier):
                        archives.append(dict(item, matchedCards=matches, diskVerified=_disk_verified(self.root, row),
                                             cardCount=item["stats"]["total"], verifiedCount=item["stats"]["verified"]))
        return dict(archives=archives, **_archive_labels())

    def get_archive(self, archive_id):
        _identifier(archive_id, "A")
        with self._open() as db:
            row = _archive_row(db, archive_id)
            archive = _load_archive(db, row, self.root)
            for card in archive["cards"]:
                card["cardId"] = card["id"]
            return dict(archive, diskVerified=_disk_verified(self.root, row), **_archive_labels(),
                        cardCount=archive["stats"]["total"], verifiedCount=archive["stats"]["verified"])

    def export_archive_zip(self, archive_id):
        _identifier(archive_id, "A")
        with self._open() as db:
            row = _archive_row(db, archive_id)
            snapshot = _load_archive(db, row, self.root)
        files = _archive_files(snapshot)
        folder = snapshot["folderName"]
        # Compare the checksum file itself with one derived from the immutable database.
        # Only pack the exact names and bytes that were checked. Ignore unrelated files.
        try:
            path = _archive_dir(self.root, folder)
            for name, expected in files.items():
                content = _read_archive_file(path / name, len(expected))
                if content != expected:
                    break
                files[name] = content
        except (OSError, ValueError):
            pass  # Remaining files already hold the byte-identical SQLite reconstruction.
        output = BytesIO()
        stamp = datetime.fromisoformat(snapshot["archivedAt"]).timetuple()[:6]
        with ZipFile(output, "w") as bundle:
            for name, content in files.items():
                bundle.writestr(ZipInfo(name, stamp), content, compress_type=ZIP_DEFLATED)
        return output.getvalue(), folder + ".zip"

    def restore_archived_card(self, archive_id, card_id, *, library="project", project_id="", request_id,
                              strip_tags=(), check_personal_kind=None, guard=None):
        _identifier(archive_id, "A")
        _identifier(card_id, "K")
        _need(library in ("personal", "project"), "请选择项目知识或本人知识。")
        if library == "project":
            _identifier(project_id, "P")
        else:
            project_id = PERSONAL_PROJECT_ID
        request = _request_id(request_id)
        fingerprint = hashlib.sha256(_dump(["restoreArchivedCard", archive_id, card_id, project_id]).encode()).hexdigest()
        with self._open(write=True) as db:
            if (prior := self._receipt(db, request, fingerprint)) is not None:
                return prior
            if library == "project":
                _versions(db, project_id)
            row = _archive_row(db, archive_id)
            snapshot = _load_archive(db, row, self.root)
            if guard:
                guard(snapshot)
            card = next((item for item in snapshot["cards"] if item["id"] == card_id), None)
            _match(card, "知识存档中没有这张卡。")
            if library == "personal" and check_personal_kind:
                check_personal_kind(card["kind"])
            if card["tier"] != "verified":
                warning = f"[原存档状态：{ARCHIVE_TIERS[card['tier']]} · 复用前须重新核验]"
                scope = (warning + "\n" + card["scope"]).rstrip()
                card["scope"] = scope if len(scope) <= 2000 else scope[:1999] + "…"
            provenance = _safe_provenance(
                row["project_name"], archive_id,
                lambda name: f"知识存档 {name} ({archive_id[:10]}) · 原 {card['code']}@r{card['rev']}",
            )
            receipt = self._copy_draft(db, card, project_id, library, provenance, strip_tags=strip_tags)
            db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, _dump(receipt)))
            return receipt

    def search(self, project_id, query):
        """Match literal terms across the current card's public fields, never old revisions."""
        _identifier(project_id, "P")
        words = _fold(_text(query, 200, "检索内容", required=True)).split()
        terms = tuple(dict.fromkeys(words))
        _need(terms, "请填写检索内容。")
        matches = []
        with self._open() as db:
            version = sum(_versions(db, project_id))
            # Keep only matching metadata in memory. Searching the stored JSON
            # directly would match hidden keys, internal locators and escapes.
            for row in db.execute(
                """SELECT r.id,r.rev,r.details FROM card_heads h JOIN card_revisions r
                   USING(project_id,id,rev) WHERE h.project_id IN (?,?)""",
                (project_id, PERSONAL_PROJECT_ID),
            ):
                details = json.loads(row["details"])
                fields = (
                    row["id"],
                    f"{details['code']}@r{row['rev']}",
                    details["title"],
                    details["body"],
                    details["scope"],
                    details["source"],
                    *details["tags"],
                )
                content = _fold("\n".join(fields))
                if all(term in content for term in terms):
                    matches.append((details["at"], details["code"], row["id"]))
        matches.sort(reverse=True)
        return {"ids": [m[2] for m in matches], "version": version}

    def view(self, project_id="", *, history_out=None):
        return self._snapshot(project_id, history_out=history_out)

    def export_snapshot(self, project_id, version):
        """Return view and grouped histories from the same read transaction."""
        _identifier(project_id, "P")
        _need(type(version) is int, "请选择有效的知识版本。")
        return self._snapshot(project_id, export_version=version)

    def personal_head_revisions(self, project_id, version):
        """Recognize job-only personal pins without loading any private bodies."""
        _identifier(project_id, "P")
        with self._open() as db:
            _match(sum(_versions(db, project_id)) == version, "知识版本已变化，请刷新。")
            return dict(db.execute("SELECT id,rev FROM card_heads WHERE project_id=?", (PERSONAL_PROJECT_ID,)))

    def _snapshot(self, project_id, export_version=None, *, _db=None, history_out=None):
        if project_id != "":
            _identifier(project_id, "P")
        with (nullcontext(_db) if _db is not None else self._open()) as db:
            projects = (
                []
                if db is None
                else [dict(r) for r in db.execute(
                    "SELECT id,name,goal,rev FROM projects WHERE id!=? ORDER BY rowid", (PERSONAL_PROJECT_ID,)
                )]
            )
            project = next((p for p in projects if not project_id or p["id"] == project_id), None)
            _match(not project_id or project is not None, "项目不存在，请刷新后重新选择。")
            if not project:
                return dict(projects=[], project=None, projectHistory=[], version=0, cards=[])
            key = project["id"]
            project_version, personal_version = _versions(db, key)
            version = project_version + personal_version
            if export_version is not None:
                _match(version == export_version, "知识版本已变化，请刷新。")
                selection = _export_selection(db, key)
                _check_export_size(db, selection)
            goals = [
                dict(r)
                for r in db.execute(
                    "SELECT rev,goal,reason,at FROM project_goals WHERE project_id=? ORDER BY rev",
                    (key,),
                )
            ]
            clipped = ()
            pins = {}
            if export_version is None:
                heads = _heads(db, key, full=True)
                if self.pmic_only:
                    pins = _dependency_history(db, key, heads)
            else:
                heads, history, clipped = _all_revisions(db, selection, pmic_only=self.pmic_only,
                                                          worker_refs=self.worker_refs, history_out=pins)
                architectures = _architecture_history(db, key)
            if self.collab:
                self.collab.annotate_cards(db, key, heads)
                if export_version is not None:
                    for card_id, head in heads.items():
                        if head.get("localThroughRev"):
                            self.collab.annotate_history(db, key, card_id, history[card_id])
        if self.pmic_only:
            reasons, cause = _project_dependencies(heads, pins, self.worker_refs, clipped)
            if history_out is not None:
                history_out.update(pins)
        else:
            reasons, cause = _staleness(heads, clipped)
        cards = [_display(card, heads, reasons, cause) for card in heads.values()]
        snapshot = dict(
            projects=projects,
            project=project.copy(),
            projectHistory=goals,
            version=version,
            cards=cards,
        )
        if export_version is None:
            return snapshot
        if architectures:
            snapshot["architectures"] = architectures
        for card in cards:
            # Share this head with the service snapshot so subsequent checks of
            # source jobs are reflected identically in the view and its history.
            history[card["id"]].append(card)
            if card["library"] == "personal":
                personal_version -= len(history[card["id"]])
        if personal_version:
            snapshot["omittedPersonalRevisions"] = personal_version
        return snapshot, history

    def batch_card_revisions(self, project_id, pins, *, heads=None, history_out=None):
        """Read only the requested revisions. Missing pins remain absent for callers to reject."""
        _identifier(project_id, "P")
        pairs = {(_identifier(key, "K"), _revision(rev)) for key, rev in pins}
        if not pairs:
            return {}
        with self._open() as db:
            _versions(db, project_id)
            if heads is None:
                heads = _heads(db, project_id, full=self.pmic_only)
                if self.collab:
                    self.collab.annotate_cards(db, project_id, heads)
            pairs = [(key, rev) for key, rev in pairs if key in heads]
            if self.pmic_only:
                # Do not mutate a caller's annotated view while checking receipts.
                heads = {key: dict(card) for key, card in heads.items()}
                history = _dependency_history(db, project_id, heads, pairs)
                if history_out is not None:
                    # A modern head can supersede a legacy dispatch revision.
                    # Its current autoRefs cannot prove continuity at dispatch.
                    workers = [history[pair] for pair in pairs if history.get(pair, {}).get("origin") == "worker"
                               and "autoRefs" not in history[pair]]
                    legacy = [card["id"] for card in workers if card["refs"]
                              and any((card["id"], n) not in history for n in range(1, card["rev"]))]
                    if legacy:
                        for row in _pinned_card_rows(db, project_id, [], full_histories=legacy):
                            history.setdefault((row["id"], row["rev"]), _card(row, project_id))
                    for card in workers:
                        _worker_history({card["id"]: card}, history, lookup=heads)
                reasons, cause = _project_dependencies(heads, history, self.worker_refs)
                if history_out is not None:
                    history_out.update(history)
                by_code = checklist_index(heads.values())
                cards = (dict(history[pair]) for pair in pairs if pair in history)
            else:
                refs = [dict(id=key, rev=rev) for key, rev in pairs]
                reasons, cause = _staleness(heads)
                by_code = None
                cards = (_card(row, project_id) for row in _pinned_card_rows(db, project_id, refs))
            result = {}
            for card in cards:
                head = heads[card["id"]]
                if head.get("sharedFromRev") and card["rev"] >= head["sharedFromRev"]:
                    domain = head.get("domain") or head.get("remoteDomain")
                    card.update(shared=True, sharedFromRev=head["sharedFromRev"],
                                **({"domain": domain} if domain else {}))
                result[card["id"], card["rev"]] = _display(card, heads, reasons, cause, by_code)
        return result

    def history(self, project_id, card_id):
        _identifier(project_id, "P")
        _identifier(card_id, "K")
        with self._open() as db:
            _versions(db, project_id)
            heads = _heads(db, project_id, full=self.pmic_only)
            _match(card_id in heads, "项目中没有这张知识卡。")
            head = heads[card_id]
            owner = (PERSONAL_PROJECT_ID if head.get("library") == "personal"
                     else head.get("project_id", project_id))
            past = [
                _card(row, project_id)
                for row in db.execute(
                    "SELECT * FROM card_revisions WHERE project_id=? AND id=? ORDER BY rev",
                    (owner, card_id),
                )
            ]
            if self.collab and owner != PERSONAL_PROJECT_ID:
                self.collab.annotate_history(db, project_id, card_id, past)
            if self.pmic_only:
                pins = _dependency_history(db, project_id, heads)
        if self.pmic_only:
            by_code = checklist_index(heads.values())
            reasons, cause = _project_dependencies(heads, pins, self.worker_refs)
        else:
            by_code = None
            reasons, cause = _staleness(heads)
        return [_display(card, heads, reasons, cause, by_code) for card in past]

    @staticmethod
    def _receipt(db, request, fingerprint):
        prior = db.execute("SELECT fingerprint,answer FROM requests WHERE request_id=?", (request,)).fetchone()
        if prior:
            _match(prior["fingerprint"] == fingerprint, "同一请求编号的内容已变化，请刷新后核对。")
            return json.loads(prior["answer"])
        return None

    def receipt(self, fields):
        """Check a browser retry before the service validates today's live dependencies."""
        _, request, fingerprint = _prepare(fields, worker=False, pmic_only=self.pmic_only)
        with self._open() as db:
            return self._receipt(db, request, fingerprint) if db is not None else None

    def change(self, d: dict, *, revalidate=False, allow_peer_edit=False, author_name="", _db=None,
               _ref_heads=None, _numbers=None, _ref_history=None, _activation_tags=None,
               _compacted_from=None, _compacted_ids=None, _merged_into_id=None, _conversion=None,
               _provenance_tags=None, _projected_provenance=None):
        return self._change(d, worker=False, revalidate=revalidate,
                            allow_peer_edit=allow_peer_edit, author_name=author_name, _db=_db,
                            _ref_heads=_ref_heads, _numbers=_numbers, _ref_history=_ref_history,
                            _activation_tags=_activation_tags, _compacted_from=_compacted_from,
                            _compacted_ids=_compacted_ids, _merged_into_id=_merged_into_id, _conversion=_conversion,
                            _provenance_tags=_provenance_tags, _projected_provenance=_projected_provenance)

    def candidate(self, d: dict, *, _provenance_tags=None):
        """Trusted receipt adapter only. The browser change API cannot set a source key."""
        return self._change(d, worker=True, _provenance_tags=_provenance_tags)

    def _change(self, fields, worker, *, revalidate=False, allow_peer_edit=False, author_name="", _db=None,
                _ref_heads=None, _numbers=None, _ref_history=None, _activation_tags=None,
                _compacted_from=None, _compacted_ids=None, _merged_into_id=None, _conversion=None,
                _provenance_tags=None, _projected_provenance=None):
        data, request, fingerprint = _prepare(fields, worker, pmic_only=self.pmic_only)
        visibility = ()
        if _conversion is not None:
            # The original request includes the source identity, before the
            # service applies NDA and tag normalization based on live policy.
            logical, visibility = _conversion
            original, rid, fingerprint = _prepare(logical, worker=False, pmic_only=self.pmic_only)
            _need(request == rid and original["convertFrom"] == data["convertFrom"], "原卡标识与转化请求不一致。")
        _need(_db is not None or (_ref_heads is None and _numbers is None and _ref_history is None),
              "批量写入须使用当前事务。")
        action = data["action"]
        if _provenance_tags:
            _need(self.pmic_only and action in ("capture", "revise", "activate", "retire"),
                  "仅知识卡片写入可记录派生保密标记。")
            markers = _visibility_markers(data.get("provenanceTags"), _provenance_tags)
            if markers:
                data["provenanceTags"] = markers
        # These identities come only from the service's transaction. Browser
        # capture/revise fields, shared payloads and card digests exclude them.
        if _compacted_from is not None or _compacted_ids is not None:
            _need(self.pmic_only and action == "capture" and "模块检查单" in data.get("tags", ()),
                  "仅模块检查单可记录合并来源。")
            pins = dict.fromkeys((_identifier(r["id"], "K"), _revision(r["rev"])) for r in (_compacted_from or ()))
            ids = list(dict.fromkeys(_identifier(key, "K") for key in (_compacted_ids or ())))
            _need(ids and set(ids) <= {key for key, _ in pins}, "合并来源缺少原卡版次。")
            data.update(compactedFrom=[dict(id=key, rev=rev) for key, rev in pins], compactedIds=ids)
        if _merged_into_id is not None:
            _need(self.pmic_only and action == "retire" and _merged_into_id != data["id"],
                  "仅合并撤回的原卡可记录归入的模块检查单。")
            data["mergedIntoId"] = _identifier(_merged_into_id, "K")
        if _activation_tags is not None:
            # Server-derived marker, outside the public activation schema and
            # the retry fingerprint, which describes only the original request.
            _need(self.pmic_only and action == "activate" and "NDA:仅本机" in _activation_tags,
                  "仅本机标记仅适用于待核卡启用。")
            data["tags"] = _tags(_activation_tags)
        _need(not revalidate or action == "revise", "人工重验只能通过重验修订提交。")
        with (nullcontext(_db) if _db is not None else self._open(write=True)) as db:
            # Recheck under the write lock even if the service already looked up the request.
            if (prior := self._receipt(db, request, fingerprint)) is not None:
                return prior
            project = data.get("projectId")
            if "convertFrom" in data:
                # Recheck under the writer lock. Never persist or publish the
                # source identifier, its job key, or its private dependencies.
                heads = _heads(db, project, full=True)
                source = _conversion_card(data.pop("convertFrom"), heads.values())
                pins = _dependency_history(db, project, heads)
                _project_dependencies(heads, pins, self.worker_refs)
                markers = _visibility_markers(source["tags"], source.get("provenanceTags"), visibility)
                if markers:
                    data["provenanceTags"] = markers
                if source.get("localOnly") or "NDA:仅本机" in markers:
                    target_shared = bool(data.get("shared"))
                    if not target_shared and action == "revise":
                        target_head = heads.get(data.get("id"))
                        target_shared = bool(
                            (target_head and target_head.get("shared"))
                            or (db.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_cards'"
                            ).fetchone() and db.execute(
                                "SELECT 1 FROM collab_cards WHERE project=? AND id=?", (project, data.get("id"))
                            ).fetchone())
                        )
                    _need(action in ("capture", "revise") and not target_shared,
                          "仅本机保密工艺资料禁止共享到团队协同。")
                    data["tags"] = _nda_tags(data.get("tags", []))
            direct_card = self.collab and not worker and action in ("revise", "retire")
            if worker:
                source = db.execute(
                    "SELECT * FROM candidate_sources WHERE source_key=?",
                    (data["sourceKey"],),
                ).fetchone()
                if source:
                    _match(source["project_id"] == project, "此任务回执已归入其他项目。")
                    answer = json.loads(source["answer"])
                    db.execute(
                        "INSERT INTO requests VALUES(?,?,?)",
                        (request, fingerprint, source["answer"]),
                    )
                    return answer
            if action == "project":
                project = "P-" + uuid.uuid4().hex
                name = data["name"]
                normalized = _project_name_key(name)
                _match(
                    not db.execute("SELECT 1 FROM projects WHERE id!=? AND name_key IN (?,?)",
                                   (PERSONAL_PROJECT_ID, normalized, _fold(name))).fetchone(),
                    "项目名已存在，请确认是否应选择已有项目。",
                )
                db.execute(
                    "INSERT INTO projects VALUES(?,?,?,?,1,1)",
                    (project, name, normalized, data["goal"]),
                )
                key, rev = project, 1
            else:
                row = db.execute("SELECT rev,goal FROM projects WHERE id=?", (project,)).fetchone()
                _match(row, "项目不存在，请刷新后重新选择。")
                if action == "goal":
                    owner = project
                    _match(row["rev"] == data["rev"], "项目目标已有更新，请先刷新。")
                    _need(row["goal"] != data["goal"], "项目目标没有变化。")
                    key, rev = project, row["rev"] + 1
                    db.execute(
                        "UPDATE projects SET goal=?,rev=? WHERE id=?",
                        (data["goal"], rev, project),
                    )
                else:
                    # A collaborator may queue a proposed edit and roll back the
                    # provisional revision until the host confirms publication.
                    if direct_card:
                        db.execute("SAVEPOINT aw_direct_card")
                    owner, key, rev, code = self._write_card(
                        db, project, data, worker, revalidate=revalidate,
                        allow_peer_edit=allow_peer_edit, author_name=author_name,
                        _ref_heads=_ref_heads, _numbers=_numbers, _ref_history=_ref_history,
                        pmic_only=self.pmic_only, worker_refs=self.worker_refs,
                        projected_provenance=_projected_provenance or (),
                    )
                db.execute("UPDATE projects SET version=version+1 WHERE id=?", (owner,))
            if action in ("project", "goal"):
                db.execute(
                    "INSERT INTO project_goals VALUES(?,?,?,?,?)",
                    (project, rev, data["goal"], _now(), data.get("reason", "")),
                )
            answer = dict(ok=True, id=key, rev=rev, projectId=project)
            if action not in ("project", "goal"):
                answer.update(code=code, library="personal" if owner == PERSONAL_PROJECT_ID else "project")
            if not worker and action != "project" and answer.get("library") != "personal":
                _need(self.collab or not data.get("shared"), "请先开启内网协同。")
                if self.collab:
                    # The edit, outbox event and retry receipt commit or roll back together.
                    if action in ("capture", "activate", "revise"):
                        data.setdefault("autoShareRefs", False)
                    self.collab.on_store(db, data, answer)
            if direct_card:
                db.execute("RELEASE aw_direct_card")
            encoded = _dump(answer)
            db.execute("INSERT INTO requests VALUES(?,?,?)", (request, fingerprint, encoded))
            if worker:
                db.execute(
                    "INSERT INTO candidate_sources VALUES(?,?,?)",
                    (data["sourceKey"], project, encoded),
                )
            return answer

    @staticmethod
    def _write_card(db, project, data, worker, *, revalidate, allow_peer_edit, author_name,
                    _ref_heads=None, _numbers=None, pmic_only=False, worker_refs=None, _ref_history=None,
                    approved_explicit=(), projected_provenance=()):
        action = data["action"]
        if action == "capture":
            if data.get("library") == "personal":
                project = PERSONAL_PROJECT_ID
                if _numbers is None or project not in _numbers:
                    _ensure_personal(db)
            key, rev = "K-" + uuid.uuid4().hex, 1
            # The writer owns this transaction until the whole import commits or rolls back.
            if _numbers is None:
                _numbers = {}
            if project not in _numbers:
                _numbers[project] = db.execute(
                    "SELECT count(*) FROM card_heads WHERE project_id=?", (project,)
                ).fetchone()[0]
            _numbers[project] += 1
            number = _numbers[project]
            card = dict(
                code=_code(project, number),
                sourceKey=data.get("sourceKey", "") if worker else "",
                kind="note",
                title="",
                scope="",
                source="",
                tags=[],
                refs=[],
                pinned=False,
                state="draft",
                origin="worker" if worker else data.get("origin", "human"),
            )
        else:
            key = data["id"]
            old = db.execute(
                """SELECT r.* FROM card_heads h JOIN card_revisions r USING(project_id,id,rev)
                   WHERE h.project_id IN (?,?) AND h.id=? ORDER BY h.project_id=? DESC LIMIT 1""",
                (project, PERSONAL_PROJECT_ID, key, project),
            ).fetchone()
            _match(old, "项目中没有这张知识卡。")
            project = old["project_id"]
            if "library" in data:
                # A browser may repeat the selected library when merging a card.
                # Its owner remains authoritative and cannot be changed by a revision.
                _need(data["library"] == ("personal" if project == PERSONAL_PROJECT_ID else "project"),
                      "修订时不能改变知识库归属，请先转化为待核副本。")
            _match(old["rev"] == data["rev"], "知识卡已有更新，请先核对最新版本。")
            _match(
                old["state"] != "retired",
                "已撤回的知识卡不能直接恢复，请按新依据建卡。",
            )
            rev = old["rev"] + 1
            card = json.loads(old["details"])
            _match(not card.get("peerReadOnly") or (
                allow_peer_edit is True and action in ("revise", "retire") and project != PERSONAL_PROJECT_ID
            ), "同事维护的共享知识卡为只读，请发起协同需求。")
            card.update(state=old["state"], refs=json.loads(old["refs"]))
        if project == PERSONAL_PROJECT_ID:
            _need(not data.get("shared"), "本人知识仅保存在本机，如需团队共享请转入项目知识。")
        promoted = False
        if pmic_only:
            explicit = set(data.get("explicitRefIds", ())) | set(approved_explicit)
            refs_after = data.get("refs", card["refs"])
            # The approving peer sees an ordinary shared card. Only the author
            # has the worker receipt and can update its automatic pin set.
            promoted = bool(approved_explicit and action == "revise")
            _need(not explicit or ((card["origin"] == "worker" or "autoRefs" in card or promoted)
                                    and explicit <= {r["id"] for r in refs_after}),
                  "手动引用须对应本次保留的工作卡依据。")
            if card["origin"] == "worker" or "autoRefs" in card:
                lookup_heads = None
                if action == "capture":
                    auto = refs_after
                else:
                    # Once removed, a pin cannot regain automatic status. Migrate
                    # an older worker at its first write, even after an empty r2.
                    auto = card.get("autoRefs")
                    if auto is None and _ref_heads is not None:
                        auto = _ref_heads.get(key, {}).get("autoRefs")
                    if auto is None and refs_after:
                        first = card.get("sharedFromRev", 1) if card.get("peerReadOnly") else 1
                        rows = db.execute(
                            "SELECT refs,details FROM card_revisions WHERE project_id=? AND id=? AND rev>=? ORDER BY rev",
                            (project, key, first),
                        ).fetchall()
                        parsed_rows = [(json.loads(r[0]), json.loads(r[1])) for r in rows]
                        auto = _continuous_refs(
                            refs_after, (dict(refs=r_refs) for r_refs, _ in parsed_rows), len(parsed_rows))
                        if auto and not card.get("peerReadOnly"):
                            lookup_heads = _ref_heads if _ref_heads is not None else _heads(db, project)
                            hist_cited = set(_CARD_CODE_TOKEN_RE.findall("\n".join(
                                str(det.get(f, "")) for _, det in parsed_rows for f in ("title", "scope", "body")
                            )))
                            if hist_cited:
                                auto = [
                                    r for r in auto
                                    if lookup_heads.get(r["id"], {}).get("code", "") not in hist_cited
                                ]
                retained = [r for r in refs_after if r in (auto or ())]
                cited_ids = set()
                if retained and action in ("capture", "revise"):
                    new_text = "\n".join(str(data.get(f, card.get(f, ""))) for f in ("title", "scope", "body"))
                    cited_codes = set(_CARD_CODE_TOKEN_RE.findall(new_text))
                    if card.get("peerReadOnly") and cited_codes:
                        old_text = "\n".join(str(card.get(f, "")) for f in ("title", "scope", "body"))
                        cited_codes -= set(_CARD_CODE_TOKEN_RE.findall(old_text))
                    if cited_codes:
                        if lookup_heads is None:
                            lookup_heads = _ref_heads if _ref_heads is not None else _heads(db, project)
                        for ref in retained:
                            local_code = lookup_heads.get(ref["id"], {}).get("code", "")
                            if local_code and local_code in cited_codes:
                                cited_ids.add(ref["id"])
                card["autoRefs"] = [r for r in retained if r["id"] not in explicit and r["id"] not in cited_ids]
                promoted = promoted or len(retained) != len(card["autoRefs"])
        pre_edit_refs = list(card.get("refs", ())) if action != "capture" else []
        if action == "activate":
            _match(card["state"] == "draft", "只有待核卡可以转为现行。")
            card["state"] = "active"
            if pmic_only and "tags" in data:
                card["tags"] = data["tags"]
        elif action == "retire":
            card["state"] = "retired"
        else:
            patch = {k: data[k] for k in _CONTENT if k in data}
            if revalidate:
                # The service alone can authorize a new human-checked baseline.
                # Keep the immutable receipt for tracing, recovery and deduplication.
                _need(card["origin"] == "worker", "仅工作交付或审阅决定卡可重设来源基线。")
                validate_revalidation(data, card["source"])
                card["revalidatedRev"] = rev
            elif action == "revise":
                _need(
                    promoted or any(card[k] != v for k, v in patch.items()),
                    "请先修改卡片内容或重新绑定依据。",
                )
            if any(field in patch and patch[field] != card.get(field) for field in ("body", "scope", "kind")):
                card.pop("needsCheck", None)
            card.update(patch)
            if not card["title"]:
                card["title"] = card["body"].strip().splitlines()[0][:160]
        card["library"] = "personal" if project == PERSONAL_PROJECT_ID else "project"
        if pmic_only:
            for field in ("compactedFrom", "compactedIds", "mergedIntoId"):
                if field in data:
                    card[field] = data[field]
        if "provenanceTags" in data:
            card["provenanceTags"] = _visibility_markers(card.get("provenanceTags"), data["provenanceTags"])
        if (not projected_provenance and pre_edit_refs and project != PERSONAL_PROJECT_ID
                and card["refs"] != pre_edit_refs):
            live_heads = _heads(db, project, full=True)
            live_pins = _dependency_history(db, project, live_heads)
            _mark_private_provenance(
                live_heads, live_pins, checklist_index(live_heads.values()), _intrinsic_private,
            )
            projected_provenance = (live_heads.get(key) or {}).get("provenanceTags", ())
        if projected_provenance:
            covered_after = set()
            if card["refs"] and project != PERSONAL_PROJECT_ID:
                for r_row in _pinned_card_rows(db, project, card["refs"]):
                    if r_row["project_id"] == project:
                        r_card = _card(r_row, project)
                        covered_after.update(
                            _visibility_markers(r_card.get("tags"), r_card.get("provenanceTags"))
                        )
            residual = [m for m in _visibility_markers(projected_provenance) if m not in covered_after]
            if residual:
                card["provenanceTags"] = _visibility_markers(card.get("provenanceTags"), residual)
        if author_name:
            card["authorName"] = _text(author_name, 40, "作者姓名", required=True)
            if "remoteAuthor" in card:
                card["remoteAuthor"] = card["authorName"]
        card["reason"] = data.get("reason", "")
        if card["state"] != "draft":
            card.pop("needsCheck", None)
        elif card["reason"] == SPEC_CHECK_REASON:
            card["needsCheck"] = True
        card["at"] = _now()
        refs, state = card.pop("refs"), card.pop("state")
        if state != "retired":
            _validate_refs(db, project, key, refs, _ref_heads, pmic_only=pmic_only, worker_refs=worker_refs,
                           card=card, history=_ref_history, worker_receipt=worker and bool(card.get("sourceKey")))
        db.execute(
            "INSERT INTO card_revisions VALUES(?,?,?,?,?,?)",
            (project, key, rev, state, _dump(refs), _dump(card)),
        )
        db.execute(
            """INSERT INTO card_heads VALUES(?,?,?)
                    ON CONFLICT(project_id,id) DO UPDATE SET rev=excluded.rev""",
            (project, key, rev),
        )
        return project, key, rev, card["code"]

    @staticmethod
    def receive_card(db, project, payload, member, *, allow_approver=False, pmic_only=False):
        """Append the author's exact revision. A peer's private pre-publication history stays private."""
        optional = {"mergedIntoId", "compactedIds", "autoRefs", "explicitRefIds", "provenanceTags"}
        _need(type(payload) is dict and set(payload) - optional == _CONTENT | {"id", "rev", "code", "reason", "at", "domain"},
              "共享知识卡字段不完整。")
        if not pmic_only:
            # Core uses the original strict graph and ignores PMIC-only hints, while
            # preserving portable provenanceTags in mixed-edition rooms.
            pmic_hints = optional - {"provenanceTags"}
            payload = {k: v for k, v in payload.items() if k not in pmic_hints}
        key, rev = _identifier(payload["id"], "K"), _revision(payload["rev"])
        _need(payload["domain"] in ("circuit", "layout", "architecture", "verification"), "共享卡职责域无效。")
        state = payload["state"]
        _need(state in ("active", "retired") and type(payload["title"]) is str and payload["title"].strip()
              and type(payload["code"]) is str and re.fullmatch(r"K[0-9]{3,12}", payload["code"]),
              "共享卡必须经过核实。")
        checked, _, _ = _prepare(dict(
            {k: payload[k] for k in _CONTENT}, state="active", reason=payload["reason"],
            action="capture", requestId=uuid.uuid4().hex, projectId=project,
        ), False)
        has_auto = pmic_only and "autoRefs" in payload
        automatic = _refs(payload["autoRefs"]) if has_auto else None
        if automatic:
            _need(all(r in checked["refs"] for r in automatic), "共享自动引用须与公开依据及版次一致。")
        shared_provenance = ()
        if "provenanceTags" in payload:
            raw_prov = payload["provenanceTags"]
            _need(type(raw_prov) is list and len(raw_prov) <= 512 and all(type(t) is str for t in raw_prov),
                  "共享保密标记格式无效。")
            shared_provenance = _visibility_markers(t.strip() for t in raw_prov)
            _need(len(shared_provenance) == len(set(t.strip() for t in raw_prov))
                  and "NDA:仅本机" not in shared_provenance,
                  "共享保密标记无效。")
        stamp = _text(payload["at"], 35, "共享时间")
        _need(re.fullmatch(r"[0-9TZ:+.\-]{10,35}", stamp) and datetime.fromisoformat(stamp).tzinfo is not None,
              "共享时间无效。")
        prior = db.execute(
            """SELECT r.* FROM card_heads h JOIN card_revisions r USING(project_id,id,rev)
               WHERE h.project_id=? AND h.id=?""", (project, key)
        ).fetchone()
        origin, remote_code = member["memberId"], payload["code"]
        if prior:
            old = _card(prior)
            if allow_approver is True:
                # Local publication is tracked in the collaboration ledger, not
                # by rewriting an already committed private revision.
                permitted = old.get("peerReadOnly") or old.get("shared") or (
                    db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_cards'").fetchone()
                    and db.execute("SELECT 1 FROM collab_cards WHERE project=? AND id=?", (project, key)).fetchone()
                )
            else:
                permitted = (old.get("peerReadOnly") and old["origin_member"] == origin
                             and old["remoteCode"] == remote_code)
            _match(permitted and old["rev"] + 1 == rev and old["state"] == "active",
                   "共享知识卡作者或版本不匹配。")
            code, first = old["code"], old.get("sharedFromRev", 1)
            origin, remote_code = old.get("origin_member", origin), old.get("remoteCode", remote_code)
        else:
            _match(state == "active", "未收到共享卡原件。")
            _match(not db.execute("SELECT 1 FROM card_heads WHERE project_id=? AND id=?",
                                  (PERSONAL_PROJECT_ID, key)).fetchone(), "共享知识卡编号冲突。")
            number = db.execute("SELECT count(*)+1 FROM card_heads WHERE project_id=?", (project,)).fetchone()[0]
            code, first = f"K{number:03d}", rev
        details = {k: checked[k] for k in _CONTENT - {"refs", "state"}}
        details.update(code=code, at=stamp, reason=checked["reason"], sourceKey="", origin="human",
                       library="project", shared=True, sharedFromRev=first, origin_member=origin, peerReadOnly=True,
                       remoteCode=remote_code, remoteAuthor=member["name"], authorName=member["name"],
                       remoteDomain=payload["domain"])
        if prior:
            # A local card can acquire a peer editor. Keep the immutable local
            # history and any task provenance on this machine only.
            if not old.get("peerReadOnly"):
                details["localThroughRev"] = old["rev"]
            for field in ("localThroughRev", "origin", "sourceKey", "revalidatedRev"):
                if field in old:
                    details[field] = old[field]
            if has_auto:
                legacy_peer = ("autoRefs" not in old and old.get("origin") == "human"
                               and old.get("peerReadOnly") and all(r in old.get("refs", ()) for r in automatic))
                _match(not old.get("revalidatedRev")
                       and (legacy_peer or all(r in old.get("autoRefs", ()) for r in automatic)),
                       "共享修订不能把手动引用改回自动引用。")
                if legacy_peer:
                    # Keep historical origin uniform for continuation export validation,
                    # while attaching autoRefs (even []) so effective decoupling and provenance match.
                    details["autoRefs"] = list(automatic)
            # An omitted list on a PMIC revision is empty, including when the
            # last automatic pin has just been promoted to a manual reference.
            _inherit_card_provenance(old, details, checked["refs"], auto_refs=automatic or ())
        elif has_auto:
            details.update(origin="worker", autoRefs=automatic)
        if shared_provenance:
            details["provenanceTags"] = _visibility_markers(details.get("provenanceTags"), shared_provenance)
        if "explicitRefIds" in payload:
            _need(prior and state == "active", "只有共享卡修订可确认原引用。")
            explicit = _explicit_ref_ids(payload["explicitRefIds"], checked["refs"])
            _need(not any(r["id"] in explicit for r in (automatic or ())), "共享引用的手动和自动标记冲突。")
            _need(all(r in old["refs"] for r in checked["refs"] if r["id"] in explicit),
                  "手动确认的引用须为原卡已有版次。")
            if details["origin"] == "worker" and "autoRefs" not in details:
                rows = db.execute("SELECT refs FROM card_revisions WHERE project_id=? AND id=? ORDER BY rev",
                                  (project, key))
                details["autoRefs"] = _continuous_refs(
                    checked["refs"], (dict(refs=json.loads(row[0])) for row in rows), rev - 1)
            if "autoRefs" in details:
                details["autoRefs"] = [r for r in details["autoRefs"] if r["id"] not in explicit]
        if "mergedIntoId" in payload:
            target = _identifier(payload["mergedIntoId"], "K")
            _need(state == "retired" and target != key and _MERGED_CHECKLIST_RE.fullmatch(checked["reason"].strip()),
                  "共享检查单的归入记录无效。")
            details["mergedIntoId"] = target
        if "compactedIds" in payload:
            sources = payload["compactedIds"]
            _need("模块检查单" in checked["tags"] and type(sources) is list and 1 <= len(sources) <= 24
                  and all(_identifier(k, "K") != key for k in sources) and len(set(sources)) == len(sources),
                  "共享检查单的原卡编号无效。")
            # The peer may know only the public subset of a locally authored
            # checklist. Keep any local-only identities through subsequent edits.
            if prior:
                _match(set(sources) <= set(details.get("compactedIds", ())), "共享检查单的原卡编号已变化。")
            else:
                details["compactedIds"] = sources
        db.execute("INSERT INTO card_revisions VALUES(?,?,?,?,?,?)",
                   (project, key, rev, state, _dump(checked["refs"]), _dump(details)))
        db.execute("""INSERT INTO card_heads VALUES(?,?,?)
                      ON CONFLICT(project_id,id) DO UPDATE SET rev=excluded.rev""", (project, key, rev))
        db.execute("UPDATE projects SET version=version+1 WHERE id=?", (project,))

    @staticmethod
    def receive_goal(db, project, name, goal, reason):
        _identifier(project, "P")
        name = _text(name, 80, "项目名", required=True)
        _need("\n" not in name and "\r" not in name, "项目名不能换行。")
        goal = _text(goal, 12000, "项目目标")
        reason = _text(reason, 1000, "记录原因")
        old = db.execute("SELECT name,goal,rev FROM projects WHERE id=?", (project,)).fetchone()
        if old and old["name"] == name and old["goal"] == goal:
            return
        rev = old["rev"] + 1 if old else 1
        if old:
            db.execute("UPDATE projects SET name=?,name_key=?,goal=?,rev=?,version=version+1 WHERE id=?",
                       (name, _project_name_key(name), goal, rev, project))
        else:
            db.execute("INSERT INTO projects VALUES(?,?,?,?,1,1)", (project, name, _project_name_key(name), goal))
        db.execute("INSERT INTO project_goals VALUES(?,?,?,?,?)", (project, rev, goal, _now(), reason))
