"""Collaboration requests are commands, never a caller-supplied replacement of the state."""

import json
import re
import unicodedata
import uuid

import design_gate
from core_store import _dump, _match, _need, _text


SHORT = {"circuit": "电路", "layout": "版图", "architecture": "架构", "verification": "验证"}
FIELDS_V12 = {"fromDomain", "toDomain", "targetMaterial", "anchors", "priority", "title", "body", "acceptance"}
FIELDS = FIELDS_V12 | {"sourceMaterial", "proposalSketch"}
PIN = ("id", "subject", "major", "rev", "sha")
SKETCH_OPS = ("comment", "supplement", "deliver")
STEPS = {
    "accept": (("open", "clarify"), "accepted"),
    "clarify": (("open", "accepted"), "clarify"),
    "supplement": (("clarify",), "open"),
    "decline": (("open", "clarify", "accepted"), "declined"),
    "deliver": (("accepted",), "delivered"),
    "verify": (("delivered",), "verified"),
    "reopen": (("delivered",), "accepted"),
}


def _id(value):
    _need(type(value) is str and re.fullmatch("DMD-[a-f0-9]{32}", value), "需求单编号无效。")
    return value


def _subject(value):
    return unicodedata.normalize("NFKC", value.strip()).casefold()


def _anchors(rows):
    _need(type(rows) is list and len(rows) <= 16, "每单最多 16 个图面定位。")
    allowed = {
        "mode",
        "objectId",
        "net",
        "pin",
        "parameter",
        "label",
        "layer",
        "signal",
        "extreme",
        "time",
        "value",
        "unit",
        "x",
        "y",
        "x2",
        "y2",
        "index",
    }
    for a in rows:
        _need(
            type(a) is dict
            and set(a) <= allowed
            and a.get("mode")
            in (
                "schematic",
                "layout",
                "connections",
                "topology",
                "pinmap",
                "wave",
                "parameters",
                "changes",
                "measure",
            ),
            "请选择有效的图面定位。",
        )
        _text(a.get("label"), 400, "定位说明", required=True)
        for key, value in a.items():
            if key in ("time", "value", "x", "y", "x2", "y2", "index") and type(value) in (float, int):
                _need(-1e100 <= value <= 1e100, "定位数值无效。")
            else:
                _text(value, 400, "定位字段")
    return rows


def _pin(gate, project, value, domain, *, owner=None):
    _need(type(value) is dict and set(value) == set(PIN), "请绑定完整的交接版图纸。")
    m = gate.detail(project, value["id"])
    _match(
        m["domain"] == domain
        and m["state"] == "approved"
        and m["shared"]
        and all(type(value[k]) is type(m[k]) and value[k] == m[k] for k in PIN),
        "图纸编号、职责域或版本与已交接材料不符。",
    )
    _match(not owner or (m["ownerId"] == owner and m["isCurrent"]), "仅当前负责人能交接最新的本域留版。")
    return m


def validate_sketch(sketch, allowed_domains):
    required = set(design_gate.SKETCH_FIELDS)
    _need(
        type(sketch) is dict and required <= set(sketch) <= required | {"checks", "baseHash", "basisSha"},
        "随单示意稿字段无效。",
    )
    _need(
        type(sketch["id"]) is str and re.fullmatch(r"S-[a-f0-9]{32}", sketch["id"]),
        "随单示意稿编号无效。",
    )
    if isinstance(allowed_domains, str):
        allowed_domains = (allowed_domains,)
    _need(
        type(sketch["domain"]) is str and sketch["domain"] in design_gate.DOMAINS
        and sketch["domain"] in allowed_domains,
        "随单示意稿不属于本次操作允许的职责域。",
    )
    basis_sha = sketch.get("basisSha", "")
    if basis_sha != "":
        design_gate._hash(basis_sha)
    _, norm, geometry = design_gate._material(
        {k: v for k, v in sketch.items() if k not in ("id", "domain", "basisSha")}
    )
    design_gate._check_sketch_size(sketch)
    result = dict(
        id=sketch["id"],
        domain=sketch["domain"],
        subject=norm["subject"],
        title=norm["title"],
        summary=norm["summary"],
        parameters=norm["parameters"],
        changes=norm["changes"],
        geometry=json.loads(geometry),
    )
    if norm["checks"]:
        result["checks"] = norm["checks"]
    if norm["baseHash"] or basis_sha:
        result["baseHash"] = norm["baseHash"] or basis_sha
    return result


def strip_sketch_geometry(demand):
    result = demand.copy()
    sketch = demand.get("proposalSketch")
    if isinstance(sketch, dict):
        summary = {k: v for k, v in sketch.items() if k != "geometry"}
        summary["hasGeometry"] = sketch.get("geometry") is not None
        result["proposalSketch"] = summary
    return result


def get(db, project, key):
    row = db.execute("SELECT data FROM collab_demands WHERE project=? AND id=?", (project, _id(key))).fetchone()
    _match(row, "当前协同项目没有这张需求单。")
    return json.loads(row[0])


def _code(db, project, domain, member):
    _need(type(domain) is str and domain in SHORT, "请选择发起职责域。")
    # A quarantined delivery removes its projection. Both logged and queued
    # openings (including blocked ones) still reserve their visible numbers.
    label, owner = SHORT[domain] + "需求", member[-8:]
    n = db.execute(
        """SELECT coalesce(max(CAST(substr(code, instr(code, '-') + 1) AS INTEGER)), 0) + 1
           FROM (
               SELECT code FROM collab_demands WHERE project=:project
               UNION ALL SELECT json_extract(body,'$.payload.code') FROM collab_events
                   WHERE project=:project AND json_extract(body,'$.kind')='demand.opened'
               UNION ALL SELECT json_extract(body,'$.payload.code') FROM collab_outbox
                   WHERE project=:project AND json_extract(body,'$.kind')='demand.opened'
           ) WHERE code GLOB :pattern""",
        dict(project=project, pattern=f"{label}-*·{owner}"),
    ).fetchone()[0]
    return f"{label}-{n:03d}·{owner}"


def prepare(db, project, fields, member):
    _need(set(fields) <= FIELDS, "需求单含未知字段。")
    domain = fields.get("fromDomain", member["domains"][0])
    values = dict(
        fromDomain=domain, targetMaterial=None, sourceMaterial=None, proposalSketch=None,
        anchors=[], priority="normal", acceptance="",
    )
    values.update(fields)
    return dict(values, id="DMD-" + uuid.uuid4().hex, code=_code(db, project, domain, member["memberId"]))


def _open(db, project, roster, gate, member, d, at):
    _need(
        type(d) is dict and (FIELDS_V12 | {"id", "code"}) <= set(d) <= (FIELDS | {"id", "code"}),
        "请补全协同需求单。",
    )
    sender, target, actor = d["fromDomain"], d["toDomain"], member["memberId"]
    _match(
        sender in member["domains"]
        and target not in member["domains"]
        and any(target in m["domains"] for m in roster.values()),
        "请选择本人职责域和另一位在席的负责人。",
    )
    _need(d["priority"] in ("normal", "urgent"), "需求优先级无效。")
    _match(
        type(d["code"]) is str and re.fullmatch(SHORT[sender] + r"需求-[0-9]{3,12}·" + actor[-8:], d["code"]),
        "需求编号不符合发起人序列。",
    )
    if d["targetMaterial"] is not None:
        _pin(gate, project, d["targetMaterial"], target)
    else:
        _need(not d["anchors"], "图面定位须关联已交接图纸。")
    if d.get("sourceMaterial") is not None:
        _pin(gate, project, d["sourceMaterial"], sender, owner=actor)
    sketch = validate_sketch(d["proposalSketch"], target) if d.get("proposalSketch") is not None else None
    result = dict(
        id=_id(d["id"]),
        code=d["code"],
        projectId=project,
        state="open",
        priority=d["priority"],
        fromMemberId=actor,
        fromName=member["name"],
        fromDomain=sender,
        toDomain=target,
        targetMaterial=d["targetMaterial"],
        sourceMaterial=d.get("sourceMaterial"),
        proposalSketch=sketch,
        anchors=_anchors(d["anchors"]),
        title=_text(d["title"], 160, "需求标题", required=True),
        body=_text(d["body"], 6000, "需求内容", required=True),
        acceptance=_text(d["acceptance"], 2000, "回验条件"),
        comments=[],
        at=at,
        updatedAt=at,
    )
    db.execute(
        "INSERT INTO collab_demands VALUES(?,?,?,?,?,?)",
        (project, result["id"], actor, sender, result["code"], _dump(result)),
    )


def check_transition(demand, member, op, note, roster=None):
    if roster is not None:
        has_holder = any(demand["fromDomain"] in m["domains"] for m in roster.values())
        author = (demand["fromDomain"] in member["domains"]) if has_holder else bool(member.get("isHost"))
    else:
        author = demand["fromMemberId"] == member["memberId"] and demand["fromDomain"] in member["domains"]
    target = demand["toDomain"] in member["domains"]
    _need(type(op) is str and (op in STEPS or op == "comment"), "需求操作无效。")
    _text(
        note,
        2000,
        "协商或交接说明",
        required=op in ("comment", "clarify", "supplement", "decline", "deliver", "reopen"),
    )
    if op == "comment":
        _match(author or target, "只有需求双方可以留言。")
        return
    _match(
        author if op in ("verify", "reopen", "supplement") else target, "当前职责域或发起人无权执行该需求操作。"
    )
    _match(demand["state"] in STEPS[op][0], "需求状态已变更，请刷新后核对。")


def check_version(demand, m, previous_item=None):
    previous = demand.get("resolvedMaterial") or demand["targetMaterial"]
    if previous:
        if (
            previous_item is not None
            and previous_item.get("ownerId")
            and m.get("ownerId")
            and previous_item["ownerId"] != m["ownerId"]
        ):
            # The original subject stays locked to its publisher after a seat transfer.
            _match(m["id"] != previous["id"], "请交接本职责域新批准的图纸。")
        else:
            _match(
                _subject(m["subject"]) == _subject(previous["subject"]) and m["major"] > previous["major"],
                "请交接同一设计对象的更新主版本。",
            )


def apply(db, project, roster, gate, member, event, *, live=False):
    d, at = event["payload"], event["at"]
    if event["kind"] == "demand.opened":
        _open(db, project, roster, gate, member, d, at)
        return
    fields = {"id", "op", "note"}
    if d.get("op") == "deliver":
        fields.add("resolvedMaterial")
    elif d.get("op") in ("verify", "reopen") and "verifiedMaterial" in d:
        fields.add("verifiedMaterial")
    if d.get("op") in SKETCH_OPS and "proposalSketch" in d:
        fields.add("proposalSketch")
    _need(set(d) == fields, "需求操作字段无效。")
    demand = get(db, project, d["id"])
    op, note = d["op"], d["note"]
    check_transition(demand, member, op, note, roster=roster)
    if op == "deliver":
        m = _pin(gate, project, d["resolvedMaterial"], demand["toDomain"], owner=member["memberId"])
        prev_pin = demand.get("resolvedMaterial") or demand["targetMaterial"]
        prev_item = gate.detail(project, prev_pin["id"]) if prev_pin else None
        check_version(demand, m, prev_item)
        demand.update(resolvedMaterial=d["resolvedMaterial"], deliveryNote=note)
    elif op in ("verify", "reopen") and (live or "verifiedMaterial" in d):
        # Only historical events may omit the delivery seen by the reviewer.
        reviewed, current = d.get("verifiedMaterial"), demand.get("resolvedMaterial")
        _need(
            type(reviewed) is dict and set(reviewed) == {"id", "rev", "sha"}
            and type(reviewed["id"]) is str and type(reviewed["rev"]) is int and type(reviewed["sha"]) is str,
            "回验或打回时请提供交付图纸的编号、版本及摘要。",
        )
        _match(current and all(current[k] == v for k, v in reviewed.items()), "交付图纸已更新，请重新核对后提交。")
    if op != "comment":
        demand["state"] = STEPS[op][1]
    demand["updatedAt"] = max(at, demand["updatedAt"])
    comment = dict(
        op=op, memberId=member["memberId"], name=member["name"], note=note, at=at, eventId=event["eventId"]
    )
    if "proposalSketch" in d:
        sketch = validate_sketch(d["proposalSketch"], {demand["fromDomain"], demand["toDomain"]})
        demand["proposalSketch"] = sketch
        # The latest attachment can come from either side, independently of its design domain.
        from_target = op == "deliver" or (op == "comment" and demand["toDomain"] in member["domains"])
        demand["sketchAuthor"] = dict(name=member["name"], domain=demand["toDomain" if from_target else "fromDomain"])
        comment.update(sketchTitle=sketch["title"], sketchDomain=sketch["domain"])
    demand["comments"].append(comment)
    # A comment can cross an offline reply or a status transition in flight.
    demand["comments"].sort(key=lambda x: (x["at"], x["eventId"]))
    db.execute("UPDATE collab_demands SET data=? WHERE project=? AND id=?", (_dump(demand), project, d["id"]))


# PMIC-only, local-owner data. None of this state is a collaboration event.
import base64
from collections import OrderedDict, defaultdict
import copy
from datetime import datetime
from functools import lru_cache
import hashlib
import importlib.util
import inspect
from itertools import islice
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

import core_sysread
import model_router
from core_store import _now


_BAD_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")
_HOST = re.compile(r"[A-Za-z0-9._@-]{1,96}")
_TOOL_NAMES = ("python3", "virtuoso", "dbAccess", "spectre")
_EMPTY_ENV = dict(mode="ssh", sshHost="", localRoot="", remoteToolsDir="", lastCheck=None)
CUTIN_PRESETS = dict(circuit="电路优化专项", layout="版图寄生与匹配优化", waveform="仿真波形异常诊断",
                     shell_only="仅建库绑定壳")


def _line(value, field, limit=400):
    _need(type(value) is str and len(value) <= limit and value.isprintable() and not _BAD_CTRL.search(value),
          f"{field}应为不超过 {limit} 字的单行文本。")
    return value.strip()


def _local_target(path, protected, *, file=None):
    """Do not stat, resolve or enumerate a caller-supplied UNC path before _root."""
    try:
        if file is not True:
            try:
                return core_sysread._root(str(path), protected=protected)[0]
            except ValueError:
                if file is False:
                    raise
        core_sysread._root(str(path.parent), protected=protected)
        _need(core_sysread._part(path.name), "库定义文件不可用。")
        info = core_sysread._checked(path, file=True)
        _need(core_sysread._allowed_link_count(path, info), "库定义文件不可用。")
        return path
    except (OSError, RuntimeError):
        raise ValueError("本机工程目录或库定义文件不可读，请核对路径。") from None


@lru_cache(maxsize=1)
def _load_virtuoso_to_aw():
    """Only the PMIC distribution ships the optional, adjacent exporter."""
    path = Path(__file__).resolve().parents[1] / "EDA导出工具" / "virtuoso_to_aw.py"
    try:
        info = path.lstat()
        _need(stat.S_ISREG(info.st_mode) and core_sysread._allowed_link_count(path, info)
              and not (getattr(info, "st_file_attributes", 0) & 0x400) and path.resolve(strict=True) == path,
              "网表解析工具须为原包普通文件。")
        spec = importlib.util.spec_from_file_location("aw_virtuoso_to_aw", path)
        _need(spec and spec.loader, "网表解析工具不可用。")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError, RuntimeError):
        raise ValueError("网表解析工具不可用，请核对 PMIC 安装包。") from None


def is_testbench_cell(name: str) -> bool:
    return bool(re.search(r"^(?:tb|sim|testbench)[_-]|[_-](?:tb|sim|testbench)$|^testbench$", name, re.I))


def _cadence_probe(payload, local=None, allowed=None):
    """Shared read-only scanner. The SSH copy has no workbench dependencies."""
    if payload["op"] == "test":
        directory = os.path.expanduser(payload.get("remoteToolsDir", ""))
        search = os.environ.get("PATH", os.defpath)
        if directory:
            search = os.pathsep.join((directory, os.path.join(directory, "bin"), search))
        tools = {"python3": sys.version_info.major == 3}
        for name in ("virtuoso", "dbAccess", "spectre"):
            tools[name] = bool(shutil.which(name, path=search))
        missing = [name for name in tools if not tools[name]]
        summary = "SSH 已连接，Python " + sys.version.split()[0]
        summary += "，未找到 " + "、".join(missing) if missing else "，Cadence 工具均可定位。"
        return dict(ok=tools["python3"], tools=tools, summary=summary)

    def target(path, file=None):
        if local:
            return local(path, file=file)
        path = path.resolve(strict=True)
        if not ((file is not False and path.is_file()) or (file is not True and path.is_dir())):
            raise ValueError("工程目录或库定义文件不可读。")
        return path

    def reference(parent, value):
        value = value.strip()
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        value = os.path.expanduser(os.path.expandvars(value))
        return Path(os.path.normpath(str(parent / value)))

    def uncomment(line):
        # Keep whitespace, Windows separators and comment tokens inside quoted names.
        quote = None
        for i, char in enumerate(line):
            if quote:
                if char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif (not i or line[i - 1].isspace()) and line.startswith(("#", "--"), i):
                return line[:i]
        return line

    warnings = []

    def warn(message):
        if message not in warnings:
            warnings.append(message)

    class _ProbeTimeout(Exception):
        pass

    budget = 100000
    deadline = time.monotonic() + 15

    def check_deadline():
        if time.monotonic() > deadline:
            raise _ProbeTimeout

    def entries(directory):
        nonlocal budget
        check_deadline()
        # Bound work even for a directory containing millions of simulator outputs.
        if not budget:
            warn("已达 100000 项扫描上限。")
            return
        if local:
            local(directory, file=False)
        with os.scandir(str(directory)) as children:
            rows = sorted(islice(children, min(10000, budget)), key=lambda x: x.name)
            budget -= len(rows)
            if next(children, None) is not None:
                warn("已达单目录 10000 项上限。" if budget else "已达 100000 项扫描上限。")
            for child in rows:
                check_deadline()
                if not child.name.isprintable() or child.name.startswith("."):
                    continue
                lower = child.name.lower()
                if ".cdslck" in lower or ".oacache" in lower or lower.endswith(("~", ".tmp", ".bak")):
                    continue
                if allowed and not allowed(child.name):
                    continue
                try:
                    info = child.stat(follow_symlinks=False)
                except OSError:
                    warn("部分目录项不可读。")
                    continue
                if getattr(info, "st_file_attributes", 0) & 0x400:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    yield child.name, True, info
                elif stat.S_ISREG(info.st_mode):
                    yield child.name, False, info

    workspace = target(Path(os.path.expanduser(payload["workspacePath"])))
    if payload["op"] == "read_netlist":
        base = workspace if workspace.is_dir() else workspace.parent
        path = Path(os.path.expanduser(payload["netlistPath"]))
        if not path.is_absolute():
            if ".." in path.parts or path.anchor:
                raise ValueError("相对网表路径不能越界。")
            path = base / path
            if not local and base not in path.resolve(strict=True).parents:
                raise ValueError("相对网表路径不能越界。")
        if path.name.lower().endswith((".spf", ".dspf", ".pex", ".spef")):
            raise ValueError("不支持 SPF、DSPF、PEX 或 SPEF 寄生网表。")
        if local:
            local(path, file=True)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("网表须为普通文件。")
        limit = 16 * 1024 * 1024
        if info.st_size > limit:
            raise ValueError("网表不能超过 16 MiB。")
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (not os.path.samestat(info, opened)
                    or local and not os.path.samestat(local(path, file=True).lstat(), opened)):
                raise ValueError("网表已变化。")
            data = stream.read(limit + 1)
        if len(data) > limit or b"\x00" in data:
            raise ValueError("仅支持不超过 16 MiB 的文本网表。")
        return dict(ok=True, filename=path.name, content=data.decode("utf-8-sig", "replace"), size=len(data))

    cds = None
    if workspace.is_file():
        cds, base = workspace, workspace.parent
    else:
        base = workspace
        for name in ("cds.lib", "lib.defs"):
            try:
                cds = target(base / name, file=True)
                break
            except (OSError, ValueError, RuntimeError):
                continue

    seen, definitions = set(), {}

    def parse(path, depth):
        if path in seen:
            return
        if depth > 3 or len(seen) >= 64:
            warn("已达库定义文件嵌套或数量上限。")
            return
        with path.open("rb") as stream:
            if local and not os.path.samestat(local(path, file=True).lstat(), os.fstat(stream.fileno())):
                raise ValueError("库定义文件已变化。")
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("库定义文件过大。")
        seen.add(path)
        for line in data.decode("utf-8-sig", "replace").splitlines():
            parts = uncomment(line).strip().split(None, 1)
            if len(parts) != 2:
                continue
            op, arg = parts[0].upper(), parts[1]
            if op == "UNDEFINE":
                definitions.pop(arg, None)
            elif op == "DEFINE":
                fields = arg.split(None, 1)
                if len(fields) == 2 and fields[0].isprintable() and len(fields[0]) <= 255:
                    definitions[fields[0]] = reference(path.parent, fields[1])
            elif op in ("INCLUDE", "SOFTINCLUDE"):
                try:
                    parse(target(reference(path.parent, arg), file=True), depth + 1)
                except (OSError, RuntimeError, ValueError):
                    if op == "INCLUDE":
                        warn("部分 INCLUDE 库定义文件不可读。")

    if cds:
        parse(cds, 0)
    system = {"analogLib", "basic", "US_8ths", "cdsDefTechLib", "ahdlLib", "functional", "sample"}
    known_views = {"schematic", "layout", "symbol", "config", "adexl", "maestro", "veriloga",
                   "av_extracted", "calibreview"}

    def design(name):
        n = name.lower()
        return n.endswith((".oa", ".cdb")) or n in ("master.tag", "veriloga.va")

    def digest(rows):
        return hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode()).hexdigest()

    full = payload.get("fullInventory")
    wanted = payload.get("targetLib") if full else ""
    digests = {}
    libraries, skipped = [], 0

    def scan_library(name, path):
        nonlocal skipped
        if wanted and name != wanted:
            return
        if name in system:
            skipped += 1
            return
        if len(libraries) >= 40:
            warn("已达 40 个设计库上限。")
            return
        try:
            path = target(path, file=False)
            if "/tools/dfII/" in path.as_posix() or "/tools.lnx86/" in path.as_posix():
                skipped += 1
                return
            cells = []
            libraries.append(dict(name=name, cells=cells))
            for cell, directory, _ in entries(path):
                if not directory:
                    continue
                try:
                    views, records = [], []
                    for item, folder, info in entries(path / cell):
                        if folder:
                            files = [(f, s.st_size, int(s.st_mtime)) for f, sub, s in entries(path / cell / item)
                                     if not sub and design(f)]
                            if files or item in known_views:
                                views.append(item)
                                records.append((item, digest(files)))
                        elif design(item):
                            records.append((item, info.st_size, int(info.st_mtime)))
                    if records:
                        if full and len(digests) >= 1000:
                            warn("已达 1000 个单元上限。")
                            break
                        if not full and len(cells) >= 80:
                            warn("已达单库 80 个单元上限。")
                            break
                        digests[name + "/" + cell] = digest(records)[:16]
                        row = dict(name=cell, views=views)
                        # Legacy direct callers omit fullInventory and compare the complete row.
                        testbench = is_testbench_cell(cell)
                        if "fullInventory" in payload or testbench:
                            row["isTestbench"] = testbench
                        cells.append(row)
                except (OSError, ValueError):
                    warn("部分单元或视图不可读。")
                    continue
        except (OSError, RuntimeError, ValueError):
            warn("部分 DEFINE 设计库不可读。")

    netlists, metadata = [], []
    extensions = (".scs", ".sp", ".cdl", ".cir", ".vcsv", ".psf")

    def collect(folder, prefix=""):
        for name, directory, info in entries(folder):
            if directory and not prefix:
                try:
                    if collect(folder / name, name + "/"):
                        return True
                except (OSError, ValueError):
                    continue
            elif not directory and name.lower().endswith(extensions):
                if len(netlists) >= 60:
                    warn("已达 60 个网表或波形文件上限。")
                    return True
                netlists.append(prefix + name)
                metadata.append((prefix + name, info.st_size, int(info.st_mtime)))

    try:
        for name, path in definitions.items():
            check_deadline()
            scan_library(name, path)
        collect(base)
        check_deadline()
    except _ProbeTimeout:
        warn("扫描达到 15 秒时限，仅返回部分结果。")
    count = sum(len(lib["cells"]) for lib in libraries)
    summary = (("发现 " + cds.name) if cds else "未发现 cds.lib 或 lib.defs")
    summary += "，设计库 {} 个，单元 {} 个，网表或波形文件 {} 个。".format(len(libraries), count, len(netlists))
    if warnings:
        summary += " 仅显示部分结果：" + "".join(warnings)
    fingerprint = digest([("cells", sorted(digests.items())), ("files", sorted(metadata))])
    return dict(ok=True, cdsLibPath=str(cds) if cds else "", libraries=libraries, netlists=netlists,
                cellDigests=digests, libraryFingerprint=fingerprint,
                systemLibCount=skipped, summary=summary, partial=bool(warnings), warnings=warnings)


def scan_local_cadence_tree(workspace_path: str, protected_roots=(), **options) -> dict:
    path = _line(workspace_path, "工程路径", 512)
    _need(path, "请填写工程路径。")
    try:
        options.setdefault("fullInventory", False)
        return _cadence_probe(dict(op="scan", workspacePath=path, **options),
                              lambda p, file: _local_target(p, protected_roots, file=file), core_sysread._part)
    except (OSError, RuntimeError):
        raise ValueError("本机工程目录或库定义文件不可读，请核对路径。") from None


# OpenSSH joins argv with spaces. Keep the fixed program on one ASCII line
# for both POSIX shells and csh/tcsh. Dynamic data only travels on stdin.
_PROBE_MARKER = "__AW_CADENCE_PROBE_JSON__:"
_PROBE_SOURCE = (
    "import hashlib, json, os, re, shutil, stat, sys, time\nfrom pathlib import Path\nfrom itertools import islice\n"
    + inspect.getsource(is_testbench_cell)
    + inspect.getsource(_cadence_probe)
    + f"\nprint({_PROBE_MARKER!r} + json.dumps(_cadence_probe(json.loads(sys.stdin.read()))))\n"
)
_REMOTE_PROBE_CODE = (
    '"import base64;exec(base64.b64decode('
    + repr(base64.b64encode(_PROBE_SOURCE.encode("utf-8")).decode("ascii")) + '))"'
)


def _ssh_probe(host, payload):
    try:
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "--", host,
             "python3", "-I", "-B", "-c", _REMOTE_PROBE_CODE],
            input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True,
        )
        payload_json = next((line[len(_PROBE_MARKER):] for line in reversed(proc.stdout.splitlines())
                             if line.startswith(_PROBE_MARKER)), proc.stdout.strip())
        result = json.loads(payload_json)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, RecursionError):
        raise subprocess.SubprocessError("SSH 探针未返回有效 JSON。") from None


def _read_object(path):
    info = model_router._check_path(path, check_size=False)
    if info is None:
        return {}
    with path.open("r", encoding="utf-8") as stream:
        _need(os.path.samestat(info, os.fstat(stream.fileno())), "助手本机存档已变化。")
        value = json.load(stream)
    _need(type(value) is dict, "助手本机存档格式错误。")
    return value


_BUNDLE_SCHEMA = "aw.pmic.pdk_bundle.v1"
_DEVICE_FIELDS = ("alias", "category", "voltageDomain", "maxRatings",
                  "dcChar", "acChar", "onResistance", "switching",
                  "sizingNote", "sourceRef")


def _rows(value, field, limit=None):
    _need(type(value) is list and (limit is None or len(value) <= limit)
          and all(type(item) is dict for item in value),
          f"{field}应为对象列表" + (f"，最多 {limit} 项。" if limit else "。"))
    return value


def _flag(value, field):
    _need(type(value) is bool, f"{field}必须是布尔值。")
    return value


def _number(value, field, minimum=0):
    _need(type(value) is int and value >= minimum, f"{field}必须是至少为 {minimum} 的整数。")
    return value


def _pdk_code(value, *, optional=False):
    code = unicodedata.normalize("NFKC", _line(value, "工艺代号", 24))
    _need((code or optional) and len(code) <= 24 and all(
        "\u3400" <= c <= "\u9fff" or ("!" <= c <= "~" and c not in ":/\\") for c in code
    ), "工艺代号限 24 字以内的汉字或 ASCII 字符，不能含空格、冒号或斜杠。")
    return code


def _pdk_summary(row):
    visibility = row.get("visibility", "model_allowed")
    _need(visibility in ("model_allowed", "local_only"), "请指定有效的工艺资料可见范围。")
    code = _pdk_code(row.get("code", ""))
    return dict(code=code, name=_line(row.get("name", ""), "工艺名称", 80) or code,
                node=_line(row.get("node", ""), "工艺节点", 80), visibility=visibility)


def _device_text(item, key):
    return re.sub(r"\s*[\r\n]+\s*", " ", _text(item.get(key, ""), 800, key)).strip()


def _pdk_devices(devices):
    return [{key: _device_text(item, key) for key in _DEVICE_FIELDS}
            for item in _rows(devices, "器件选型表", 40)]


def _import_devices(incoming, previous):
    """Recover omitted legacy fields only from unambiguous one-to-one matches."""
    def index(rows):
        pairs, aliases = defaultdict(list), defaultdict(list)
        for row in rows:
            alias = _subject(_device_text(row, "alias"))
            domain = _subject(_device_text(row, "voltageDomain"))
            if alias:
                pairs[alias, domain].append(row)
                aliases[alias].append(row)
        return pairs, aliases

    devices = [dict(row) for row in _rows(incoming, "器件选型表", 40)]
    new_pairs, new_aliases = index(devices)
    old_pairs, old_aliases = index(previous)
    for (alias, domain), rows in new_pairs.items():
        if len(rows) != 1:
            continue
        matches = old_pairs[alias, domain]
        if len(matches) == 1:
            match = matches[0]
        elif (len(new_aliases[alias]) == len(old_aliases[alias]) == 1
              and (not domain or not _device_text(old_aliases[alias][0], "voltageDomain"))):
            match = old_aliases[alias][0]
        else:
            continue
        row = rows[0]
        for field in ("dcChar", "acChar"):
            if field not in row and match.get(field):
                row[field] = match[field]
                row.setdefault("sourceRef", match.get("sourceRef", ""))
    return devices


def _pdk_fields(row):
    rules, slots = [], set()
    for i, rule in enumerate(_rows(row.get("rules", []), "工艺规则", 8), 1):
        slot = _line(rule.get("slotKey", ""), "规则键", 128) or f"rule_{i}"
        _need(slot not in slots, "工艺规则键不能重复。")
        slots.add(slot)
        rules.append(dict(slotKey=slot, title=_line(rule.get("title", ""), "规则标题", 80),
                          body=_text(rule.get("body", ""), 800, "规则正文", required=True)))
    return dict(_pdk_summary(row), docPath=_line(row.get("docPath", ""), "工艺文档路径", 512),
                rules=rules, devices=_pdk_devices(row.get("devices", [])))


def _reference_summary(row):
    name = _line(row.get("name", ""), "参考库名称", 80)
    _need(name, "请填写参考库名称。")
    return dict(name=name, pdkCode=_pdk_code(row.get("pdkCode", ""), optional=True),
                lib=_line(row.get("lib", ""), "库名", 255),
                topCell=_line(row.get("topCell", ""), "顶层单元", 255),
                acceptedFingerprint=_line(row.get("acceptedFingerprint", ""), "基线指纹", 64))


def _reference_fields(row, identity):
    cells = []
    for item in _rows(row.get("cells", []), "参考库单元", 1000):
        name = _line(item.get("name", ""), "单元名", 255)
        views = item.get("views", [])
        _need(name and type(views) is list, "请核对单元名和视图列表。")
        cells.append(dict(name=name, views=[_line(view, "视图名", 255) for view in views],
                          isTestbench=_flag(item.get("isTestbench", is_testbench_cell(name)), "测试平台标志")))
    return dict(_reference_summary(row), cells=cells,
                environmentIdentity=_line(row.get("environmentIdentity", ""), "环境标识", 32) or identity,
                workspacePath=_line(row.get("workspacePath", ""), "工程路径", 512),
                cdsLibPath=_line(row.get("cdsLibPath", ""), "库定义路径", 512),
                summary=_text(row.get("summary", ""), 1200, "参考库摘要"),
                scannedAt=_line(row.get("scannedAt", ""), "扫描时间", 64))


def _cell_digests(value):
    _need(type(value) is dict, "单元指纹格式无效。")
    result = {}
    for key, digest in value.items():
        name = _line(key, "库与单元", 511)
        result[name] = _line(digest, "单元指纹", 64)
        _need(name and result[name], "单元名称和指纹不能为空。")
    return result


def _source_timestamp(value):
    if type(value) is str and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OSError, OverflowError):
            return 0
    if type(value) in (int, float) and value > 0:
        return value / 1000 if value > 10**11 else value
    return 0


def _profile_fields(row):
    _need(_number(row.get("schemaVersion", 1), "项目配置格式") == 1, "不支持该项目配置格式。")
    target = row.get("targetPdk")
    if target is not None:
        _need(type(target) is dict, "目标工艺格式无效。")
        target = dict(_pdk_summary(target), id=_line(target.get("id", ""), "工艺编号", 80),
                      rev=_number(target.get("rev", 1), "工艺版次", 1))
    refs = []
    for ref in _rows(row.get("references", []), "参考库"):
        count = ref["cellCount"] if "cellCount" in ref else len(_rows(ref.get("cells", []), "参考库单元", 1000))
        refs.append(dict(_reference_summary(ref), id=_line(ref.get("id", ""), "参考库编号", 80),
                         cellCount=_number(count, "单元数量"), rev=_number(ref.get("rev", 1), "参考库版次", 1)))
    cards = row.get("materializedCards", {})
    _need(type(cards) is dict, "项目卡片映射格式无效。")
    slots = {}
    for key, card in cards.items():
        slot = _line(key, "卡片键", 255)
        if type(card) is str:
            card = dict(cardId=card)
        _need(slot and slot not in slots and type(card) is dict, "项目卡片映射格式无效。")
        slots[slot] = dict(cardId=_line(card.get("cardId", ""), "卡片编号", 128),
                           cardRev=_number(card.get("cardRev", 1), "卡片版次", 1),
                           contentDigest=_line(card.get("contentDigest", ""), "卡片摘要指纹", 64),
                           kind=_line(card.get("kind", ""), "卡片类型", 64))
        _need(slots[slot]["cardId"], "卡片编号不能为空。")
    return dict(schemaVersion=1, targetPdk=target, references=refs, materializedCards=slots,
                environmentIdentity=_line(row.get("environmentIdentity", ""), "环境标识", 32),
                acceptedLibraryFingerprint=_line(row.get("acceptedLibraryFingerprint", ""), "基线指纹", 64),
                acceptedCellDigests=_cell_digests(row.get("acceptedCellDigests", {})),
                acceptedLocalSourcesAt=_line(row.get("acceptedLocalSourcesAt", ""), "原件确认时间", 64),
                topCell=_line(row.get("topCell", ""), "顶层单元", 255),
                netlistPath=_line(row.get("netlistPath", ""), "网表路径", 512),
                hasHierarchy=_flag(row.get("hasHierarchy", False), "网表层次标志"))


def _public_fields(value, binding, env):
    if isinstance(value, str):
        return public_text(value, binding, env)
    if isinstance(value, list):
        return [_public_fields(item, binding, env) for item in value]
    if isinstance(value, dict):
        return {key: _public_fields(item, binding, env) for key, item in value.items()}
    return value


def _netlist_hierarchy(content, filename, top, binding, env):
    module = _load_virtuoso_to_aw()
    try:
        if hasattr(module, "extract_netlist_hierarchy"):
            raw = module.extract_netlist_hierarchy(content, top_cell=top, filename=filename)
        else:
            # Older exporters can count declarations but cannot infer reachability.
            dialect = "spectre" if filename.lower().endswith(".scs") else "spice"
            _, cells, _ = module.sections(content, dialect)
            raw = dict(ok=True, topCell=top, dialect=dialect, subcktCount=len(cells), needsVerify=True,
                       warnings=["当前导出工具仅能识别子电路声明，网表层次待核。"])
    except (ValueError, OSError, RuntimeError):
        raise ValueError("网表层次解析失败，请核对格式和顶层单元。") from None
    _need(type(raw) is dict and raw.get("ok") is True, "未能提取网表层次。")
    # Only these fields belong to the engineering summary. Never return source text or local metadata.
    result = {key: raw[key] for key in ("ok", "dialect", "topCell", "subcktCount", "needsVerify") if key in raw}
    for key in ("warnings", "unreferencedCells", "unresolvedMasters"):
        result[key] = raw.get(key, [])
    for key, fields in (
        ("reachableCells", ("name", "instanceCount", "depth", "ports", "signals", "busWidth")),
        ("projectedBlocks", ("id", "name", "group", "summary", "signals")),
        ("projectedFlows", ("from", "to", "label", "kind")),
    ):
        result[key] = [{k: item[k] for k in fields if k in item} for item in _rows(raw.get(key, []), key)]
    return _public_fields(result, binding, env)


def _library_diff(scan, profile, lib):
    # An incomplete inventory cannot prove that a previously observed cell disappeared.
    _need(scan.get("ok") is True and not scan.get("partial"), "未能完整扫描工程。")
    fingerprint = _line(scan.get("libraryFingerprint", ""), "库指纹", 64)
    _need(fingerprint, "缺少库指纹。")
    prefix = lib + "/"

    def selected(digests):
        if not lib:
            return digests
        return {k if "/" in k else prefix + k: v for k, v in digests.items() if "/" not in k or k.startswith(prefix)}

    def label(key):
        return key[len(prefix):] if lib else key

    before = selected(profile.get("acceptedCellDigests", {}))
    after = selected(_cell_digests(scan.get("cellDigests")))
    libraries = _rows(scan.get("libraries", []), "设计库")
    _need(not lib or after or any(item.get("name") == lib for item in libraries), "未找到绑定的设计库。")
    _need(not before or after or libraries or scan.get("cdsLibPath"), "未找到原库定义文件。")
    baseline = profile.get("acceptedLibraryFingerprint", "")
    if not before and baseline == fingerprint:
        before = after
    views = {}
    for library in libraries:
        name = _line(library.get("name", ""), "库名", 255)
        for cell in _rows(library.get("cells", []), "单元"):
            key = name + "/" + _line(cell.get("name", ""), "单元名", 255)
            _need(type(cell.get("views", [])) is list, "单元视图格式无效。")
            views[key] = [_line(view, "视图名", 255) for view in cell.get("views", [])]
    added = [label(k) for k in sorted(after.keys() - before.keys())]
    removed = [label(k) for k in sorted(before.keys() - after.keys())]
    modified = [dict(name=label(k), views=views.get(k, [])) for k in sorted(before.keys() & after.keys())
                if before[k] != after[k]]
    changed = bool(added or removed or modified or (baseline and baseline != fingerprint))
    return dict(status="changed" if changed else "clean", observedFingerprint=fingerprint,
                observedCellDigests=after, addedCells=added, removedCells=removed, modifiedCells=modified)


class PmicAssistantStore:
    """Local settings, bindings and conversations. Never hold the lock across SSH or model calls."""

    def __init__(self, root, protect, protected_roots=()):
        self.root = Path(root).absolute()
        _need(not str(self.root).startswith(("\\\\", "//")) and ".." not in self.root.parts, "助手存档须在本机。")
        self.protected_roots = tuple(protected_roots)
        self.protect = protect
        self.probe_runner = None
        self.lock = threading.RLock()
        self.stamp = 0
        # Stay inside JavaScript's exact integer range, including subsequent increments.
        self._boot_generation = uuid.uuid4().int & ((1 << 52) - 1)
        self._env_gen = self._boot_generation
        self._thread_gen = {}
        self._env = {**_EMPTY_ENV, **_read_object(self.root / "cadence_env.json")}
        self._bindings = _read_object(self.root / "project_bindings.json")
        self._registry = dict(pdkProfiles=[], referenceLibs=[])
        self._registry.update(_read_object(self.root / "pdk_registry.json"))
        for profile in self._registry["pdkProfiles"]:
            profile["devices"] = _pdk_devices(profile.get("devices", []))
        self._profiles = _read_object(self.root / "project_profiles.json")
        self._scan_cache = _read_object(self.root / "cadence_scan_cache.json")
        self._inventory_snapshots = OrderedDict()
        self._threads = _read_object(self.root / "assistant_threads.json")
        self._request_threads = {}
        for key, turns in self._threads.items():
            self._index_requests(key, turns)

    def _index_requests(self, key, turns):
        for turn in turns:
            if marker := turn.get("_receipt"):
                self._request_threads[marker["request"]] = key

    def _save_threads(self, changes):
        updated = dict(self._threads)
        for key, rows in changes.items():
            if rows:
                updated[key] = rows
            else:
                updated.pop(key, None)
        self._write("assistant_threads.json", updated)
        for key in changes:
            for turn in self._threads.get(key, ()):
                if marker := turn.get("_receipt"):
                    self._request_threads.pop(marker["request"], None)
        for key, rows in changes.items():
            self._index_requests(key, rows)
        self._threads = updated

    def _write(self, name, value):
        path = self.root / name
        model_router._check_path(path, create=True, check_size=False)
        stream = tempfile.NamedTemporaryFile("w", dir=self.root, encoding="utf-8", delete=False)
        try:
            with stream:
                stream.write(_dump(value))
                stream.flush()
                os.fsync(stream.fileno())
            model_router._check_path(path, check_size=False)
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)
        self.stamp += 1

    def _guard(self, value):
        self.protect(value)
        _need(not core_sysread._CREDENTIAL.search(core_sysread.normalized_for_scan(_dump(value))),
              "助手资料疑似包含凭据，请先脱敏。")

    def _snapshot(self, value, empty):
        # Re-check on read as the owner can change their configured keys.
        try:
            self._guard(value)
        except ValueError:
            return copy.deepcopy(empty)
        return copy.deepcopy(value)

    def get_env(self):
        with self.lock:
            env = self._snapshot(self._env, _EMPTY_ENV)
            identity = self.current_environment_identity(env)
            return dict(env, configured=bool(identity), environmentIdentity=identity)

    def current_environment_identity(self, env=None):
        if env is None:
            with self.lock:
                env = self._snapshot(self._env, _EMPTY_ENV)
        mode = env.get("mode", "ssh")
        location = env.get("sshHost" if mode == "ssh" else "localRoot", "").strip()
        if not location:
            return ""
        key = location.lower() if mode == "ssh" else os.path.normcase(os.path.normpath(location))
        return hashlib.sha256(_dump([mode, key]).encode()).hexdigest()[:16]

    def get_registry(self):
        with self.lock:
            return self._snapshot(self._registry, dict(pdkProfiles=[], referenceLibs=[]))

    def local_only_pdk_codes(self):
        # Redacting a different registry field must never turn off model restrictions.
        with self.lock:
            return {p["code"].casefold() for p in self._registry["pdkProfiles"] if p["visibility"] == "local_only"}

    def public_registry_bundle(self, include_archived=False, *, include_local_only=False):
        with self.lock:
            env = self.get_env()
            profiles = []
            for row in self.get_registry()["pdkProfiles"]:
                if (row["archived"] and not include_archived
                        or row["visibility"] == "local_only" and not include_local_only):
                    continue
                fields = _pdk_fields(row)
                private = dict(workspacePath=fields.pop("docPath"))
                fields.update(id=row["id"], rev=row["rev"], archived=row["archived"], updatedAt=row["updatedAt"])
                profiles.append(_public_fields(fields, private, env))
            return dict(schema=_BUNDLE_SCHEMA, pdkProfiles=profiles)

    def _upsert_registry(self, registry, entry, *, pdk, importing=False):
        rows = registry["pdkProfiles" if pdk else "referenceLibs"]
        prefix = "PDK-" if pdk else "REF-"
        key = "" if importing else _line(entry.get("id", ""), "条目编号", 20)
        _need(not key or re.fullmatch(prefix + r"[0-9a-fA-F]{16}", key), "条目编号格式无效。")
        previous = next((r for r in rows if r["id"] == key), None)
        if pdk and ("code" in entry or not previous):
            code = _pdk_code(entry.get("code", "")).casefold()
            match = next((r for r in rows if r["code"].casefold() == code), None)
            _need(not key or not match or match == previous, "工艺代号与已有条目重复。")
            previous = previous or match
        prior_fields = previous
        if pdk and previous:
            prior_fields = dict(_pdk_fields(previous), archived=previous.get("archived", False))
        if importing:
            # A shared bundle cannot replace local paths, unarchive or relax an existing local restriction.
            entry = {k: v for k, v in entry.items() if k not in ("docPath", "id", "archived")}
            if previous and previous["visibility"] == "local_only":
                entry["visibility"] = "local_only"
            if pdk and previous and "devices" in entry:
                entry["devices"] = _import_devices(entry["devices"], prior_fields["devices"])
        merged = {**(previous or {}), **entry}
        archived = _flag(merged.get("archived", False), "归档标志")
        _need(previous or not archived, "未找到要归档的条目。")
        fields = _pdk_fields(merged) if pdk else _reference_fields(merged, self.current_environment_identity())
        fields["archived"] = archived
        if previous and all(prior_fields.get(k) == v for k, v in fields.items()):
            return previous
        saved = dict(fields, id=previous["id"] if previous else key or prefix + uuid.uuid4().hex[:16],
                     rev=previous.get("rev", 1) + 1 if previous else 1, updatedAt=_now())
        if previous:
            rows[rows.index(previous)] = saved
        else:
            rows.append(saved)
        return saved

    def save_registry_entry(self, data):
        _need(type(data) is dict, "登记请求格式无效。")
        kind = data.get("entryType")
        if kind == "export":
            return dict(bundle=self.public_registry_bundle())
        _need(kind in ("pdk", "ref", "import"), "未知的登记类型。")
        with self.lock:
            registry = copy.deepcopy(self._registry)
            if kind == "import":
                bundle = data.get("bundle")
                _need(type(bundle) is dict and bundle.get("schema") == _BUNDLE_SCHEMA, "工艺包格式无效。")
                rows = _rows(bundle.get("pdkProfiles"), "工艺资料")
                for row in rows:
                    self._upsert_registry(registry, row, pdk=True, importing=True)
                result = dict(importedCount=len(rows))
            else:
                entry = data.get("entry", data)
                _need(type(entry) is dict, "请提交有效的登记条目。")
                if "archive" in data:
                    entry = dict(entry, archived=_flag(data["archive"], "归档标志"))
                saved = self._upsert_registry(registry, entry, pdk=kind == "pdk")
                result = dict(entry=copy.deepcopy(saved))
            self._guard(registry)
            if registry != self._registry:
                self._write("pdk_registry.json", registry)
                self._registry = registry
            return dict(result, pdkRegistry=self.get_registry())

    def get_project_profile(self, project_id):
        with self.lock:
            row = self._snapshot(self._profiles.get(project_id), None)
            if not row:
                return None
            target = row.get("targetPdk") or {}
            revision = target.get("rev", 0)
            latest = next((p["rev"] for p in self._registry["pdkProfiles"]
                           if p["id"] == target.get("id") or (not target.get("id")
                           and p["code"].casefold() == target.get("code", "").casefold())), revision)
            return dict(row, pdkUpdateAvailable=latest > revision, latestPdkRev=latest)

    def public_project_profile(self, project_id):
        with self.lock:
            row = self.get_project_profile(project_id)
            if not row:
                return None
            target = row["targetPdk"]
            summary = dict(targetPdk={k: target[k] for k in ("code", "name", "node", "rev", "visibility")}
                           if target else None,
                           references=[{k: r[k] for k in ("name", "pdkCode", "cellCount")} for r in row["references"]],
                           topCell=row["topCell"], hasHierarchy=row["hasHierarchy"])
            return _public_fields(summary, self.get_binding(project_id), self.get_env())

    def save_project_profile(self, project_id, profile):
        _need(type(project_id) is str and project_id and type(profile) is dict, "请指定项目及项目配置。")
        with self.lock:
            previous = self._profiles.get(project_id, {})
            fields = _profile_fields(profile)
            # A retried profile receipt may predate the separate watch acceptance write.
            if (previous.get("environmentIdentity") == fields["environmentIdentity"]
                    and _source_timestamp(previous.get("acceptedLocalSourcesAt"))
                    > _source_timestamp(fields["acceptedLocalSourcesAt"])):
                fields["acceptedLocalSourcesAt"] = previous["acceptedLocalSourcesAt"]
            if previous and all(previous.get(k) == v for k, v in fields.items()):
                self._guard(previous)
                return self.get_project_profile(project_id)
            row = dict(fields, profileRev=previous.get("profileRev", 0) + 1, updatedAt=_now())
            updated = {**self._profiles, project_id: row}
            self._guard(updated)
            self._write("project_profiles.json", updated)
            self._profiles = updated
            return self.get_project_profile(project_id)

    def _environment(self, data, *, check_local=True, require_host=False):
        mode = data.get("mode", self._env["mode"])
        _need(mode in ("ssh", "local"), "请选择 SSH 或本机目录。")
        env = dict(mode=mode)
        for key in ("sshHost", "localRoot", "remoteToolsDir"):
            env[key] = _line(data.get(key, self._env[key]), key)
        host = env["sshHost"]
        if mode == "ssh" and (host or require_host):
            _need(_HOST.fullmatch(host) and not host.startswith("-"), "请填写有效的 SSH 主机名或别名。")
        self._guard(env)
        if check_local and mode == "local" and env["localRoot"]:
            _local_target(Path(os.path.expanduser(env["localRoot"])), self.protected_roots, file=False)
        return env

    def save_env(self, data):
        with self.lock:
            env = self._environment(data)
            same = all(self._env[k] == v for k, v in env.items())
            env["lastCheck"] = self._env["lastCheck"] if same else None
            self._write("cadence_env.json", env)
            self._env = env
            self._env_gen += 1
            return self.get_env()

    def record_check(self, env, result):
        with self.lock:
            keys = ("mode", "sshHost", "remoteToolsDir") if env["mode"] == "ssh" else ("mode", "localRoot")
            if all(self._env[k] == env[k] for k in keys):
                check = dict(result, at=_now())
                self._guard(check)
                updated = dict(self._env, lastCheck=check)
                self._write("cadence_env.json", updated)
                self._env = updated
            return self.get_env()

    def _probe(self, env, op, **fields):
        mode = env["mode"]
        payload = dict(op=op, **fields)
        if callable(self.probe_runner):
            result = self.probe_runner(mode, dict(env), op, payload)
        elif mode == "ssh":
            result = _ssh_probe(env["sshHost"], payload)
        elif op == "read_netlist":
            result = _cadence_probe(payload, lambda p, file: _local_target(p, self.protected_roots, file=file))
        else:
            try:
                result = scan_local_cadence_tree(fields["workspacePath"], self.protected_roots,
                                                 fullInventory=fields.get("fullInventory", False),
                                                 targetLib=fields.get("targetLib", ""))
            except ValueError:
                # Only a path failure is diagnostic. Credential checks below must still raise.
                if op != "test":
                    raise
                result = dict(ok=False, summary="本机工程目录或库定义文件不可读，请核对路径。")
        _need(type(result) is dict, "环境探测结果无效。")
        if op != "read_netlist":
            self._guard(result)
        return result

    def test_env(self, data):
        with self.lock:
            env = self._environment(data, check_local=False, require_host=False)
        ssh = env["mode"] == "ssh"
        tools = dict.fromkeys(_TOOL_NAMES, False)
        if ssh and not env["sshHost"]:
            return dict(ok=False, summary="请先填写 SSH 主机名或别名。", tools=tools, cadenceEnv=self.get_env())
        if not ssh and not env["localRoot"]:
            return dict(ok=False, summary="请先填写本机工程或网表目录。", tools=tools, cadenceEnv=self.get_env())
        try:
            fields = dict(remoteToolsDir=env["remoteToolsDir"]) if ssh else dict(workspacePath=env["localRoot"])
            result = self._probe(env, "test", **fields)
            tools["python3"] = not ssh
            if isinstance(result.get("tools"), dict):
                tools.update({name: bool(result["tools"][name]) for name in tools if name in result["tools"]})
            result = dict(ok=result.get("ok") is True, tools=tools, summary=_line(result.get("summary", ""), "诊断", 800))
        except (OSError, subprocess.SubprocessError) as exc:
            reason = "连接超时。" if isinstance(exc, subprocess.TimeoutExpired) else "请检查主机、免交互连接和 Python 3。"
            result = dict(ok=False, tools=tools, summary="SSH 连接未就绪：" + reason if ssh else "本机工程目录不可读。")
        return dict(result, cadenceEnv=self.record_check(env, result))

    def _workspace(self, value, mode, *, optional=False, file=None):
        path = _line(value, "工程路径", 512)
        _need(path or optional, "请填写工程路径。")
        self._guard(path)
        if path and mode == "local":
            _local_target(Path(os.path.expanduser(path)), self.protected_roots, file=file)
        return path

    def parse_project_netlist(self, data):
        content = data.get("netlistContent")
        path = _line(data.get("netlistPath", ""), "网表路径", 512)
        top = _line(data.get("topCell", ""), "顶层单元", 255)
        with self.lock:
            env = self._environment({}, check_local=False, require_host=not content)
            if data.get("envGeneration") is not None:
                _match(data["envGeneration"] == self._env_gen, "Cadence 环境已变更，请重新扫描。")
        workspace = _line(data.get("workspacePath", ""), "工程路径", 512)
        self._guard([workspace, path, top])
        limit = 16 * 1024 * 1024
        if content:
            filename = _line(data.get("netlistFilename", ""), "网表文件名", 255)
        else:
            _need(workspace and path, "请指定工程和网表路径。")
            _need(not path.lower().endswith((".spf", ".dspf", ".pex", ".spef")), "不支持 SPF、DSPF、PEX 或 SPEF 寄生网表。")
            try:
                result = self._probe(env, "read_netlist", workspacePath=workspace, netlistPath=path)
            except (OSError, subprocess.SubprocessError, UnicodeError):
                raise ValueError("读取网表失败，请核对路径、权限、UTF-8 编码及 16 MiB 上限。") from None
            _need(result.get("ok") is True, "未能读取网表。")
            _need(_number(result.get("size", 0), "网表大小") <= limit, "网表不能超过 16 MiB。")
            filename, content = result.get("filename"), result.get("content")
        _need(type(filename) is str and not filename.lower().endswith((".spf", ".dspf", ".pex", ".spef")),
              "不支持 SPF、DSPF、PEX 或 SPEF 寄生网表。")
        _need(type(content) is str and "\x00" not in content and len(content.encode("utf-8")) <= limit,
              "仅支持不超过 16 MiB 的 UTF-8 文本网表。")
        binding = dict(workspacePath=workspace, cdsLibPath=path)
        hierarchy = _netlist_hierarchy(content, re.split(r"[/\\]", filename)[-1], top, binding, env)
        self._guard(hierarchy)
        return hierarchy

    def _inventory_page(self, data, result=None):
        offset = _number(data.get("offset", 0), "起始位置")
        limit = min(1000, _number(data.get("limit", 200), "分页大小", 1))
        query = _line(data.get("query", ""), "单元检索", 255).casefold()
        hide = _flag(data.get("hideTestbench", False), "隐藏测试平台")
        with self.lock:
            snapshots = self._inventory_snapshots
            now = time.monotonic()
            for key, (created, _, _) in list(snapshots.items()):
                if now - created >= 600:
                    del snapshots[key]
            if result is not None:
                key = uuid.uuid4().hex
                snapshots[key] = (now, copy.deepcopy(result), data["workspacePath"])
                if len(snapshots) > 8:
                    snapshots.popitem(last=False)
            else:
                key = _line(data["snapshotId"], "扫描编号", 64)
                _need(key in snapshots and snapshots[key][1]["envGeneration"] == self._env_gen,
                      "扫描快照已失效，请重新扫描。")
                snapshots.move_to_end(key)
                _, scan, workspace = snapshots[key]
                result = copy.deepcopy(scan)
                self._guard(result)
        if data.get("snapshotId") and (data.get("netlistPath") or data.get("netlistContent")):
            result["hierarchy"] = self.parse_project_netlist(dict(data, workspacePath=workspace,
                                                                   envGeneration=result["envGeneration"]))
        rows = [dict(cell, lib=lib["name"]) for lib in result.get("libraries", []) for cell in lib["cells"]
                if query in cell["name"].casefold()]
        count = sum(row["isTestbench"] for row in rows)
        if hide:
            rows = [row for row in rows if not row["isTestbench"]]
        return dict(result, snapshotId=key, totalCells=len(rows), testbenchCount=count,
                    cells=rows[offset:offset + limit], offset=offset, limit=limit)

    def scan_project(self, data):
        if data.get("snapshotId"):
            return self._inventory_page(data)
        with self.lock:
            env = self._environment({}, check_local=False, require_host=True)
            env_gen = self._env_gen
        workspace = self._workspace(data.get("workspacePath", ""), env["mode"])
        full = _flag(data.get("fullInventory", False), "完整清单")
        target = _line(data.get("targetLib") or data.get("lib", ""), "库名", 255) if full else ""
        self._guard(target)
        try:
            scan = self._probe(env, "scan", workspacePath=workspace, fullInventory=full, targetLib=target)
        except (OSError, subprocess.SubprocessError):
            raise ValueError("工程扫描失败，请核对路径、只读权限和连接状态。") from None
        result = dict(scan, envGeneration=env_gen, environmentIdentity=self.current_environment_identity(env))
        for lib in result.get("libraries", []):
            for cell in lib["cells"]:
                cell.setdefault("isTestbench", is_testbench_cell(cell["name"]))
        if data.get("netlistPath") or data.get("netlistContent"):
            result["hierarchy"] = self.parse_project_netlist(dict(data, envGeneration=env_gen))
        return self._inventory_page(data, result) if full else result

    def validate_binding(self, data, optional_workspace=False):
        with self.lock:
            generation = data.get("envGeneration")
            if generation is not None:
                _match(type(generation) is int and generation == self._env_gen,
                       "Cadence 环境配置已变更，请重新扫描或确认模块。")
            mode = self._env["mode"]
        preset = data.get("preset", "circuit")
        _need(isinstance(preset, str) and preset in CUTIN_PRESETS, "专项类型无效。")
        binding = dict(
            workspacePath=self._workspace(data.get("workspacePath", ""), mode, optional=optional_workspace),
            cdsLibPath=self._workspace(data.get("cdsLibPath", ""), mode, optional=True, file=True),
            lib=_line(data.get("lib", ""), "库名", 255),
            cell=_line(data.get("cell", ""), "单元名", 255),
            schView=_line(data.get("schView", ""), "原理图视图", 128) or "schematic",
            layView=_line(data.get("layView", ""), "版图视图", 128) or "layout",
            preset=preset, note=_text(data.get("note", ""), 2000, "专项备注"),
        )
        self._guard(binding)
        return binding

    def bind_project(self, project_id, binding):
        _need(project_id, "请先选择项目。")
        with self.lock:
            value = dict(self.validate_binding(binding, optional_workspace=True), updatedAt=_now())
            previous = self._bindings.get(project_id, {})
            updated = {**self._bindings, project_id: value}
            self._write("project_bindings.json", updated)
            self._bindings = updated
            location = ("workspacePath", "cdsLibPath", "lib", "cell", "schView", "layView")
            if any(previous.get(key) != value[key] for key in location):
                self._advance_thread(project_id)
                self._remove_project_row(project_id, "_scan_cache", "cadence_scan_cache.json")
            return dict(value)

    def get_binding(self, project_id):
        with self.lock:
            row = self._bindings.get(project_id)
            return self._snapshot(row, None) if row else None

    def get_cadence_watch(self, project_id):
        with self.lock:
            row = self._snapshot(self._scan_cache.get(project_id), None)
            if row is not None:
                row.pop("_checkedEpoch", None)
                row.pop("checkedMono", None)
            return row

    def _save_watch(self, project_id, row):
        updated = {**self._scan_cache, project_id: row}
        self._guard(updated)
        self._write("cadence_scan_cache.json", updated)
        self._scan_cache = updated
        return self.get_cadence_watch(project_id)

    def accept_cadence_watch(self, project_id):
        """Only the caller applying the project profile can advance the accepted baseline."""
        with self.lock:
            row = self._scan_cache.get(project_id)
            _need(row and row["status"] in ("clean", "changed") and row["observedFingerprint"]
                  and row["environmentIdentity"] == self.current_environment_identity(),
                  "请重新检查当前环境的工程变更。")
            # Use the observation time so edits made while awaiting confirmation remain visible.
            checked_at = row.get("checkedAt") or _now()
            profile = self._profiles.get(project_id, {})
            self.save_project_profile(project_id, dict(profile, acceptedLocalSourcesAt=checked_at))
            return self._save_watch(project_id, dict(row, status="clean", checkedAt=checked_at,
                                                     addedCells=[], removedCells=[],
                                                     modifiedCells=[], changedLocalFiles=[], summary="已接受本次扫描结果。"))

    def _changed_sources(self, sources, binding, env, profile=None):
        roots, changed = [], []
        if not sources:
            return changed
        accepted_ts = _source_timestamp((profile or {}).get("acceptedLocalSourcesAt", ""))
        workspace = binding.get("workspacePath") or binding.get("cdsLibPath")
        for value in (workspace if env["mode"] == "local" else "", env.get("localRoot")):
            if not value:
                continue
            try:
                root = _local_target(Path(os.path.expanduser(value)), self.protected_roots)
                roots.append(root if root.is_dir() else root.parent)
            except (OSError, ValueError):
                continue
        for item in sources:
            if not roots or not isinstance(item, dict):
                continue
            try:
                path = os.path.expanduser(_line(item.get("path", ""), "本机原件", 1024))
                path = Path(re.sub(r"\s*\[SHA-256:\s*[0-9a-fA-F]{12,64}\]$", "", path))
                if not path.is_absolute():
                    path = roots[0] / path
                if ".." in path.parts or not any(root in path.parents for root in roots):
                    continue
                imported_ts = _source_timestamp(item.get("importedAt"))
                if imported_ts <= 0:
                    continue
                info = _local_target(path, self.protected_roots, file=True).lstat()
                # Profile and import timestamps are truncated to milliseconds.
                if info.st_mtime > max(imported_ts, accepted_ts) + 0.002:
                    row = {key: _line(item.get(key, ""), key) for key in ("reviewId", "title", "kind")}
                    self._guard(row)
                    changed.append(_public_fields(row, binding, env))
            except (ValueError, OSError, OverflowError):
                continue
        return changed

    def check_cadence_updates(self, project_id, *, local_sources=(), force=False):
        _need(type(project_id) is str and project_id, "请指定项目。")
        with self.lock:
            binding = self.get_binding(project_id) or {}
            profile = self.get_project_profile(project_id) or {}
            env = self.get_env()
            identity = env["environmentIdentity"]
            generation = self._env_gen
            expected = profile.get("environmentIdentity", "")
            workspace = binding.get("workspacePath") or binding.get("cdsLibPath") or profile.get("workspacePath")
            lib = binding.get("lib") or profile.get("lib", "")
            cached = self._scan_cache.get(project_id)
            row = dict(environmentIdentity=identity, observedFingerprint="", observedCellDigests={},
                       addedCells=[], removedCells=[], modifiedCells=[], changedLocalFiles=[],
                       checkedAt=_now(), _checkedEpoch=time.time())
            recent = (not force and cached and cached["environmentIdentity"] == identity
                      and 0 <= time.time() - cached.get("_checkedEpoch", 0) < 120)
            if not workspace and not lib:
                if recent and cached["status"] == "unbound":
                    return self.get_cadence_watch(project_id)
                return self._save_watch(project_id, dict(row, status="unbound", summary="项目尚未绑定工程或设计库。"))
            if expected and expected != identity:
                if recent and cached["status"] == "env_mismatch":
                    return self.get_cadence_watch(project_id)
                return self._save_watch(project_id, dict(row, status="env_mismatch", summary="环境已切换，请核对工程绑定。"))
            if recent and cached["status"] not in ("unbound", "env_mismatch"):
                return self.get_cadence_watch(project_id)
        try:
            if env["mode"] == "ssh":
                _need(env["configured"], "尚未配置 SSH 环境。")
            else:
                workspace = workspace or env["localRoot"]
            _need(workspace, "请核对工程路径。")
            scan = self._probe(env, "scan", workspacePath=workspace, targetLib=lib, fullInventory=bool(lib))
            row.update(_library_diff(scan, profile, lib))
        except (OSError, ValueError, subprocess.SubprocessError):
            row.update(status="unknown", summary="工程扫描未完成，无法判断变更，请核对连接与只读权限。")
        row["changedLocalFiles"] = self._changed_sources(local_sources, binding, env, profile)
        if row["status"] != "unknown":
            if row["changedLocalFiles"]:
                row["status"] = "changed"
            row["summary"] = ("工程与基线一致。" if row["status"] == "clean" else
                              f"工程有变更。新增 {len(row['addedCells'])}，移除 {len(row['removedCells'])}，"
                              f"修改 {len(row['modifiedCells'])}，本机原件更新 {len(row['changedLocalFiles'])}。")
        with self.lock:
            # Discard a late probe after a rebind, baseline change, environment switch, or project deletion.
            _match(generation == self._env_gen and binding == (self.get_binding(project_id) or {})
                   and profile == (self.get_project_profile(project_id) or {}), "工程配置已变化，请重新检查。")
            if self._scan_cache.get(project_id) is not cached:
                return self.get_cadence_watch(project_id)
            row.update(checkedAt=_now(), _checkedEpoch=time.time())
            return self._save_watch(project_id, row)

    def thread_generation(self, project_id):
        with self.lock:
            return self._thread_gen.get(project_id or "_global", self._boot_generation)

    def _advance_thread(self, project_id):
        self._thread_gen[project_id or "_global"] = self.thread_generation(project_id) + 1

    def history(self, project_id):
        with self.lock:
            rows = self._threads.get(project_id or "_global", [])[-24:]
            result = self._snapshot(rows, []) if rows else []
            for turn in result:
                turn.pop("_receipt", None)
            return result

    def assistant_receipt(self, project_id, request, fingerprint):
        """The retry marker and the reply are committed in the same local thread write."""
        with self.lock:
            key = project_id or "_global"
            if request not in self._request_threads:
                return
            _match(self._request_threads[request] == key, "原对话已移入其他项目，请刷新后核对。")
            rows = self._threads.get(key, [])[-24:]
            for index, row in enumerate(rows):
                marker = row.get("_receipt")
                if marker and marker["request"] == request:
                    _match(marker["fingerprint"] == fingerprint, "同一请求编号的内容已变化，请刷新后核对。")
                    history = self.history(project_id)
                    _match(history and row["role"] == "assistant", "对话记录已变化，请重新核对。")
                    return dict(ok=True, reply=history[index], history=history, replayed=True)

    def adopt_global_history(self, project_id):
        """Move the welcome conversation once and invalidate any late global reply."""
        _need(project_id and project_id != "_global", "请先选择项目。")
        with self.lock:
            # A first reply can still be in flight while the welcome thread is empty.
            self._advance_thread("_global")
            if self._threads.get(project_id) or not self._threads.get("_global"):
                return False
            rows = self._snapshot(self._threads["_global"][-24:], [])
            if not rows:
                return False
            self._save_threads({project_id: rows, "_global": []})
            return True

    def append_turn(self, project_id, turn, *more_turns):
        with self.lock:
            key = project_id or "_global"
            rows = [*self._threads.get(key, []), turn, *more_turns][-24:]
            self._guard(rows)
            self._save_threads({key: copy.deepcopy(rows)})
            return self.history(project_id)

    def clear_history(self, project_id):
        with self.lock:
            self._save_threads({project_id or "_global": []})
            self._advance_thread(project_id)
            return []

    def _remove_project_row(self, project_id, attr, filename):
        rows = getattr(self, attr)
        if project_id in rows:
            updated = dict(rows)
            del updated[project_id]
            self._write(filename, updated)
            setattr(self, attr, updated)

    def delete_project(self, project_id):
        with self.lock:
            previous = self.stamp
            self._remove_project_row(project_id, "_profiles", "project_profiles.json")
            self._remove_project_row(project_id, "_scan_cache", "cadence_scan_cache.json")
            if project_id in self._bindings:
                updated = dict(self._bindings)
                del updated[project_id]
                self._write("project_bindings.json", updated)
                self._bindings = updated
            if project_id in self._threads:
                self.clear_history(project_id)
            else:
                self._advance_thread(project_id)
            if self.stamp == previous:
                self.stamp += 1


_PRIVATE_LOCATION = re.compile(
    r"(?i)(?:[a-z]:[\\/]|[\\/]{2}|~[\\/]|(?:\$\{?home\}?|%userprofile%)[\\/]|"
    # Chinese prose often has no space before an absolute path. Preserve engineering
    # expressions like 环路/驱动 and Buck/OTA while removing filesystem hierarchies.
    r"(?<![a-z0-9_.+-])/(?:[a-z0-9_.-]{1,255}/|"
    r"(?:home|users|tmp|var|etc|opt|usr|mnt|root|data|work|proj|srv|nfs|afs|eda|cad|scratch|volumes)\b)|"
    r"(?<![\w.+-])\.\.?[\\/]|(?<![a-z0-9_.+-])[a-z0-9_.+-]{1,64}@[a-z0-9_.-]+)[^\s,;，。；、）」】\"']*"
)


def public_text(text, binding=None, env=None):
    """Remove private Cadence locations without treating a lib/cell pair as a filesystem path."""
    private, hosts = set(), set()
    for source in (binding, env):
        host = (source or {}).get("sshHost")
        if host:
            hosts.update((host, host.split("@")[-1]))
        for key in ("workspacePath", "cdsLibPath", "localRoot", "remoteToolsDir"):
            value = (source or {}).get(key)
            if value:
                private.update((value, value.replace("\\", "/"), value.replace("\\", "\\\\")))
    for value in sorted(private, key=len, reverse=True):
        text = re.sub(re.escape(value), "〔已隐去〕", text, flags=re.I)
    # Redact user@host and paths as a unit before an alias can split them.
    text = _PRIVATE_LOCATION.sub("〔已隐去〕", text)
    for host in sorted(hosts - {""}, key=len, reverse=True):
        text = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(host)}(?![A-Za-z0-9_.-])", "〔已隐去〕", text,
                      flags=re.I | re.ASCII)
    return text


def module_label(binding):
    names = []
    for key in ("lib", "cell"):
        value = (binding or {}).get(key, "")
        if (isinstance(value, str) and re.fullmatch(r"\w[\w.$-]{0,254}", value)
                and not core_sysread._CREDENTIAL.search(value) and public_text(value, binding) == value):
            names.append(value)
    return "/".join(names) or "目标子模块"


def optimization_subtasks(preset):
    if preset == "layout":
        schemes = (
            ("方案A：主电流/开关路径宽铜与多排孔降寄生",
             "比较主电流路径加宽、缩短开关回路和增设多排过孔前后的压降、寄生电感与过孔电流裕量。"),
            ("方案B：关键管共心对称匹配与敏感节点屏蔽护环",
             "提出共心阵列、对称引线及屏蔽护环布局，核对差分路径寄生失配与开关节点耦合。"),
            ("方案C：紧凑面积框内热耦合与电迁移均衡改版",
             "在原面积约束内调整热源间距和并联支路分流，核对温差、峰值电流密度及电迁移裕量。"),
        )
    elif preset == "waveform":
        schemes = (
            ("方案A：环路补偿零极点与驱动边沿参数修正路线",
             "对齐振铃频率和驱动边沿，分别扫补偿零极点与边沿斜率，比较过冲、稳定时间和相位裕量。"),
            ("方案B：版图寄生电感/耦合回路抑制与去耦优化路线",
             "对照前后仿波形，分离回路寄生电感与耦合影响，评估去耦位置和阻尼变化对尖峰的抑制效果。"),
            ("方案C：偏置钳位/消隐阈值微调的最小改动验证路线",
             "对齐偏置、钳位和消隐窗口与异常时刻，提出单参数微调试验，核查误触发与保护响应延迟。"),
        )
    else:
        schemes = (
            ("方案A：拓扑支路微调与动态驱动/补偿增强路线",
             "提出局部支路与动态驱动或补偿网络调整，比较负载突变时的过冲、恢复时间和稳定裕量。"),
            ("方案B：关键管 Gm/Id 尺寸与工作点裕量重分配路线",
             "按 Gm/Id 重分配关键管尺寸与支路电流，核算饱和裕量、增益带宽与静态功耗。"),
            ("方案C：极限 PVT/失配鲁棒优先的低风险参数折中路线",
             "保持拓扑不变，按最坏 PVT 和失配敏感度收敛参数范围，列出性能代价及最小回验工况。"),
        )
    worker = "layout" if preset == "layout" else "design"
    return [dict(worker=worker, title=name, goal=goal) for name, goal in schemes]


def build_cutin_preset_spec(project_id, preset, binding, note=""):
    _need(isinstance(preset, str) and preset in CUTIN_PRESETS, "专项类型无效。")
    note = _text(note, 2000, "专项备注")
    _need(not core_sysread._CREDENTIAL.search(core_sysread.normalized_for_scan(note)), "专项备注含有凭据。")
    if preset == "layout":
        title = "局部版图寄生与匹配专项优化"
        default = "核查大电流路径寄生阻抗/电感、敏感节点屏蔽隔离、匹配器件对称性与过孔阵列裕量，给出改版检查清单。"
        accept = "明确版图层级走线/过孔/匹配/隔离改进项、关键测距与寄生控制判据及后仿回验工况。"
    elif preset == "waveform":
        title = "仿真波形专项诊断"
        default = "定位瞬态尖峰、跌落、振荡或偏置异常的根因，区分电路参数与版图寄生影响并给出最小改动验证步骤。"
        accept = "给出异常机理拆解、待补观测节点/仿真工况清单与量化判据。"
    else:
        # shell_only provides the same editable template and never dispatches work.
        title = "局部电路专项优化"
        default = "核算关键工作点、环路/驱动裕量与极限 PVT 风险，给出可验证的参数调整方案与算式依据。"
        accept = "给出定量参数调整前后对比、关键角落（PVT）风险核查项及 aw-calc 复算式；不改写原始设计文件。"
    subtasks = optimization_subtasks(preset)
    task = f"针对已有项目模块「{module_label(binding)}」开展{title}：{public_text(note, binding) or default}"
    return dict(projectId=project_id, flow="design", deliveryTarget="analysis", task=task, accept=accept,
                researcher="feasibility", taskTier="subblock_opt",
                workers=[item["worker"] for item in subtasks], subtasks=subtasks)


# The first matching role is an interpretation of a name, never a measured function.
_FLOW_ROLES = {
    "protect": ("protect", "保护与状态", r"UVLO|OVP|UVP|OCP|OTP|SCP|FAULT|PROT|PGOOD|(?<![A-Z])PG(?![A-Z])|保护|过温|限流|欠压"),
    "bias": ("analog", "基准与偏置", r"BANDGAP|BGR|(?<![A-Z])BG(?![A-Z])|BIAS|VREF|基准|偏置|带隙"),
    "error": ("control", "反馈与误差放大", r"(?<![A-Z])EA(?![A-Z])|COMP|LOOP|V?FB(?![A-Z])|OTA|反馈|误差|比较|补偿|环路"),
    "clock": ("control", "时钟与时序", r"OSC|CLOCK|CLK|时钟|振荡|时序"),
    "drive": ("power", "栅极驱动", r"DRV|DRIVER|GATE|驱动|死区"),
    "control": ("control", "调制与控制", r"PWM|PFM|COT|LOGIC|CTRL|CONTROL|FSM|控制|调制|逻辑|使能"),
    "power": ("power", "功率通路", r"POWER|FET|MOS|LDO|SW(?![A-Z])|VOUT|VIN|功率|开关管|稳压|输出级"),
    "other": ("analog", "局部电路", ""),
}
_GROUND = re.compile(r"0|(?:[ADPS]?GND|[ADP]?VSS)[ADP]?(?:[_\d].*)?!?", re.I)
_SUPPLY = re.compile(r"(?:[ADP]?V(?:DD|CC|IN)|VBAT)[ADPQ]?(?:[_\d].*)?!?", re.I)
_PRIMITIVE = re.compile(r"[np]?(?:mos|fet)|[np]ch|npn|pnp|bjt|res(?!et)|cap|diode|inductor|mimcap|[rcd]$", re.I)
_ROLE_LINKS = {
    "bias": (("error", "control", "power", "drive"), "VREF"),
    "error": (("control", "drive", "power"), "COMP"),
    "clock": (("control", "drive"), "CLK"),
    "control": (("drive", "power"), "PWM"),
    "drive": (("power",), "GATE"),
    "power": (("error", "protect"), "反馈采样"),
    "protect": (("control", "drive", "power"), "FAULT"),
    "other": (("control",), "接口"),
}


def _role(name):
    return next(k for k, (_, _, pattern) in _FLOW_ROLES.items() if re.search(pattern, name, re.I))


def _identifier_text(value):
    if type(value) is int:
        return str(value)
    if not isinstance(value, str) or len(value) > 255:
        return ""
    value = value.strip()
    if (_BAD_CTRL.search(value) or any(c in value for c in ("|", "`", "\\"))
            or public_text(value) != value or core_sysread._CREDENTIAL.search(core_sysread.normalized_for_scan(value))):
        return ""
    return value


def _global_net(net):
    return (net.endswith("!") or _GROUND.fullmatch(net) or _SUPPLY.fullmatch(net)
            or net.upper() in ("NC", "N/C", "UNCONNECTED", "FLOAT", "NULL"))


def _interface(name, direction="", provisional=False):
    key = name.upper().rstrip("!")
    if _GROUND.fullmatch(key):
        side, kind = "bottom", "ground"
    elif _SUPPLY.fullmatch(key):
        side, kind = "left", "power"
    elif re.fullmatch(r"(?:SW|LX|PH)[_\d]*", key):
        side, kind = "right", "sw"
    elif re.match(r"V?OUT", key):
        side, kind = "right", "power"
    elif re.match(r"V?FB|SENSE", key):
        side, kind = "right", "sense"
    elif re.match(r"PG|FAULT", key):
        side, kind = "right", "status"
    elif key in ("EN", "CLK"):
        side, kind = "left", "control"
    else:
        side = "right" if direction.lower() in ("output", "out", "o") else "left"
        kind = "control"
    return dict(name=name[:40], side=side, kind=kind, desc="候选接口，待核" if provisional else direction[:40])


def _flow_result(source, binding, project_name, pins, blocks, flows, note):
    target = module_label(binding)
    name = _identifier_text(project_name) or target
    title = name[:80] + " · " + source + "信号流（待核）"
    lines = [f"# {title}", "", f"模块范围 · {target}", "", note, "",
             "接口 · " + ("、".join(pin["name"] for pin in pins) or "未提供，待核"), "", "## 片内模块"]
    names = {b["id"]: b["name"] for b in blocks}
    for b in blocks:
        signals = "、".join(b["signals"]) or "接口待核"
        lines.append(f'- {b["name"]} · {b["summary"]} · {signals}')
    lines.extend(["", "## 信号关系"])
    for edge in flows:
        lines.append(f'- {names[edge["from"]]} → {names[edge["to"]]} · {edge["label"]}')
    if not flows:
        lines.append("未找到模块间共享信号，连接关系待核。")
    application = dict.fromkeys(("vin", "vout", "fsw", "inductor", "cout", "feedback"), "待核")
    return dict(title=title, application=application, pins=pins, blocks=blocks, flows=flows), "\n".join(lines)


def _items(rows):
    """Accept exported object lists and compact pin-to-net / instance-to-net maps."""
    if isinstance(rows, dict):
        for key, value in rows.items():
            if isinstance(value, dict):
                yield {"name": key, **value}
            elif isinstance(value, list):
                yield dict(name=key, nets=value)
            else:
                yield dict(name=key, net=value)
    elif isinstance(rows, list):
        for row in rows:
            yield row if isinstance(row, dict) else dict(name=row, net=row)


def _record_endpoint(nets, net, score):
    # Explicit direction outranks pin-name heuristics and undirected net lists.
    if net not in nets or (abs(score), score) > (abs(nets[net]), nets[net]):
        nets[net] = score


def _device_nets(device):
    """Keep exact, case-sensitive net names for matching. A pin name alone is not a connection."""
    terminals = ("drain", "gate", "source", "bulk") if "drain" in device else ("d", "g", "s", "b")
    nets = {n: 0 for k in terminals if (n := _identifier_text(device.get(k)))}
    for field in ("pins", "connections", "nodes", "nets", "signals", "inputs", "outputs"):
        for pin in _items(device.get(field)):
            net = _identifier_text(pin.get("net", pin.get("name") if field != "pins" else None))
            if not net:
                continue
            name = _identifier_text(pin.get("name")).upper()
            direction = _identifier_text(pin.get("dir") or pin.get("direction")).upper()
            if field == "outputs" or direction in ("OUT", "OUTPUT", "O"):
                score = 2
            elif field == "inputs" or direction in ("IN", "INPUT", "I"):
                score = -2
            elif name in ("OUT", "VOUT", "Y", "Q", "Z", "O"):
                score = 1
            elif name in ("IN", "VIN", "A", "B", "I", "INP", "INN", "EN", "FB"):
                score = -1
            else:
                score = 0
            _record_endpoint(nets, net, score)
    return nets


def _shared_flows(blocks, connections, layout):
    # Reserve one edge per connected pair first, so a wide bus cannot hide another path.
    first, extra, seen = [], [], set()
    endpoints = {}
    for block, nets in zip(blocks, connections):
        for net, score in nets.items():
            if not _global_net(net):
                endpoints.setdefault(net, []).append((block, score))
    for net, peers in endpoints.items():
        if len(peers) < 2:
            continue
        drivers = [b for b, score in peers if score > 0]
        receivers = [b for b, score in peers if score <= 0]
        if not drivers:
            # Without a driver, only an unmarked endpoint can be the provisional source.
            drivers = [b for b, score in peers if score == 0][:1]
        for start in drivers:
            for end in receivers:
                if start is end:
                    continue
                pair = (start["id"], end["id"])
                if pair in seen and len(first) + len(extra) >= 96:
                    continue
                role = _role(net)
                kind = "sense" if role == "error" else _FLOW_ROLES[role][0] if role != "other" else start["group"]
                label = net[:72] + ("（待核）" if layout else "")
                (extra if pair in seen else first).append({"from": start["id"], "to": end["id"], "label": label, "kind": kind})
                seen.add(pair)
                if len(first) == 96:
                    return first
    return (first + extra)[:96]


def topology_from_drawing(drawing, binding=None, project_name=""):
    """Read top-level connectivity only. Never infer physical contact from proximity."""
    _need(isinstance(drawing, dict), "请提供原理图或版图。")
    geometry = drawing.get("geometry") or drawing
    _need(isinstance(geometry, dict), "图纸几何格式有误。")
    sch = geometry.get("schematic")
    if isinstance(sch, dict) and geometry.get("layout") and not any(sch.get(k) for k in (
            "instances", "terminals", "shapes", "nets", "devices", "pins", "blocks", "subckts")):
        sch = None
    layout = not sch and bool(geometry.get("layout"))
    view = sch or geometry.get("layout") or geometry
    _need(isinstance(view, dict), "图纸视图格式有误。")
    pins, names = {}, {}
    for term in _items(view.get("terminals") or view.get("pins")):
        name = _identifier_text(term.get("name") or term.get("net"))
        direction = _identifier_text(term.get("dir") or term.get("direction"))
        if name and len(pins) < 64:
            pins[name] = _interface(name, direction, layout)
    groups, primitive, aliases = {}, {}, {}
    for field in ("subckts", "blocks", "instances", "devices", "regions"):
        for device in _items(view.get(field)):
            inst = _identifier_text(device.get("name") or device.get("id"))
            master = _identifier_text(device.get("master") or device.get("cell") or device.get("model")
                                      or device.get("subckt"))
            # Virtuoso master strings have the form library/cell/view.
            parts = master.split("/")
            cell = parts[1] if len(parts) in (2, 3) else master
            name = cell or inst
            if not name or re.fullmatch(r"CIN|COUT|RLOAD|RPU|EXT_L", inst, re.I):
                continue
            nets = _device_nets(device)
            small = (field in ("instances", "devices") and not inst.upper().startswith("X")
                     and (_PRIMITIVE.match(cell) or (not cell and re.match(r"[MQRCD](?:[NP]?\d|_|$)", inst, re.I))))
            role = _role(inst if small else name + " " + inst)
            if small:
                role = next((k for net in nets if not _global_net(net) and (k := _role(net)) != "other"), role)
                prefix = inst[:1].upper() if role == "other" else ""
                group = primitive.setdefault((role, prefix), dict(
                    name=_FLOW_ROLES[role][1] + (f" · {prefix}" if prefix else ""),
                    role=role, count=0, nets={}))
            else:
                key = inst or name
                if key not in groups and len(groups) >= 12:
                    continue
                group = groups.setdefault(key, dict(name=name, role=role, count=0, instance=inst, nets={}))
            group["count"] += 1
            for net, score in nets.items():
                _record_endpoint(group["nets"], net, score)
            for alias in (inst, _identifier_text(device.get("id"))):
                if alias:
                    aliases[alias] = group

    for field in ("nets", "signals", "flows", "shapes"):
        for row in _items(view.get(field)):
            net = _identifier_text(row.get("net") or row.get("signal") or row.get("label")
                                   or (row.get("name") if field != "shapes" else None))
            if not net:
                continue
            names[net] = None
            if field == "shapes":
                if layout and row.get("purpose") == "pin" and len(pins) < 64:
                    pins.setdefault(net, _interface(net, provisional=True))
                region = _identifier_text(row.get("region"))
                if region and (region in groups or len(groups) < 12):
                    group = groups.setdefault(region, dict(name=region, role=_role(region), count=0, nets={}))
                    _record_endpoint(group["nets"], net, 0)
                continue
            for key, score in (("from", 2), ("to", -2), ("connections", 0), ("nodes", 0), ("nets", 0)):
                endpoints = row.get(key, [])
                for endpoint in endpoints if isinstance(endpoints, list) else [endpoints]:
                    direction = score
                    if isinstance(endpoint, dict):
                        if not direction:
                            hint = _identifier_text(endpoint.get("direction") or endpoint.get("dir")).upper()
                            if hint in ("IN", "INPUT", "I"):
                                direction = -2
                            elif hint in ("OUT", "OUTPUT", "O"):
                                direction = 2
                        endpoint = endpoint.get("instance") or endpoint.get("device") or endpoint.get("name")
                    owner = re.split(r"[.:/]", _identifier_text(endpoint))[0]
                    if owner in aliases:
                        _record_endpoint(aliases[owner]["nets"], net, direction)

    selected = [*groups.values(), *primitive.values()]
    if not pins and layout:
        for net in islice(names, 64):
            pins[net] = _interface(net, provisional=True)
    if not selected:
        for net in names or pins:
            role = "power" if _global_net(net) else _role(net)
            region = groups.setdefault(role, dict(name=_FLOW_ROLES[role][1] + " · 候选网组",
                                                   role=role, count=0, nets={}))
            region["nets"][net] = 0
        selected = list(groups.values())
    _need(selected, "图纸中未发现具名实例、接口或网络，请补充连接信息。")
    blocks, connections = [], []
    selected = selected[:12]
    labels = [item["name"] for item in selected]
    for i, item in enumerate(selected):
        group, purpose, _ = _FLOW_ROLES[item["role"]]
        nets = item["nets"]
        summary = item.get("instance") or (f'{item["count"]} 个器件' if item["count"] else "依据网名归类")
        signals = [n[:40] for n in sorted(nets, key=lambda n: bool(_global_net(n)))[:24]]
        name = item["name"]
        if labels.count(name) > 1 and item.get("instance"):
            name = item["instance"] + " · " + name
        desc = purpose if summary == name else f"{summary[:140]} · {purpose}"
        blocks.append(dict(id=f"m{i + 1}", name=name[:80], group=group, summary=desc + "，待核", signals=signals))
        connections.append(nets)
    flows = _shared_flows(blocks, connections, layout)
    note = ("按版图顶层网名和区域归纳。接口、连通性与方向均待核，需以提取网表和 LVS 结果复核。" if layout else
            "按原理图顶层实例及同名信号网归纳。箭头参考引脚方向与名称，未标方向时按列举顺序展示，实际驱动关系待核。")
    note += " 共地与全局电源不作为信号连线，最多列出 12 个模块和 96 条连接。"
    if len(blocks) == 1:
        blocks.append(dict(id="boundary", name="片内接口边界（待核）", group="control",
                           summary="待补上下游模块与端口定义", signals=[]))
        flows.append({"from": "m1", "to": "boundary", "label": "接口待核", "kind": "control"})
        note += " 仅有一个分组，边界连线是待补提示。"
    return _flow_result("版图" if layout else "原理图", binding, project_name, list(pins.values()), blocks, flows, note)


def topology_from_modules(scanned_modules, brief, binding=None, project_name="", specs=()):
    """Build a review hypothesis without transmitting the scan, paths or document content."""
    names, arrows = {}, []
    text = public_text(brief, binding)
    spec = " ".join(str(c.get(k, ""))[:1200] for c in islice(specs, 48) for k in ("title", "body"))
    evidence = text + " " + spec
    pin_pattern = r"(?<![A-Z0-9_])(?:VIN|EN|CLK|SW|LX|VOUT|FB|PG|PGND|GND|VSS|VDD)(?![A-Z0-9_])"
    pins = list(dict.fromkeys(re.findall(pin_pattern, evidence.upper())))

    def add(value):
        name = _identifier_text(value)
        if not name or re.search(r"^(?:TB(?:_|$)|TESTBENCH|CIN$|COUT$|RLOAD$|RPU$|EXT_L$)", name, re.I):
            return ""
        key = name.casefold()
        if key not in names and len(names) < 12:
            names[key] = name
        return key if key in names else ""

    # A label in "EA --COMP--> PWM" is a net, never another scanned module.
    prose = []
    for line in re.split(r"[\n;,；，。]", text):
        chain = re.split(r"-+>|=>|→|⇒", line.strip())
        if len(chain) < 2:
            prose.append(line)
            continue
        previous, label = "", ""
        for part in chain:
            head, *tail = re.split(r"--+|\s+-\s+", part.strip(), maxsplit=1)
            endpoint, *annotation = re.split(r"[:：\(（]", head, maxsplit=1) if previous else [head]
            tokens = re.findall(r"[\w.$]+(?:-[\w.$]+)*", endpoint)
            current = add(tokens[-1 if not previous else 0]) if tokens else ""
            if previous and current and previous != current:
                label = label or (annotation[0].rstrip(")）") if annotation else "")
                arrows.append((previous, current, _identifier_text(label.strip(" []()（）"))))
            previous, label = current, tail[0] if tail else ""

    scanned = [_identifier_text(r.get("name")) for r in _items(scanned_modules)]
    cell = _identifier_text((binding or {}).get("cell"))
    if cell and (not scanned or _role(cell) != "other" or cell in scanned):
        add(cell)
    for name in sorted(scanned, key=lambda n: _role(n) == "other"):
        add(name)
    prose = " ".join(prose)
    for token in re.findall(r"[A-Za-z][A-Za-z0-9_.$]*(?:-[A-Za-z0-9_.$]+)*", prose):
        if _role(token) != "other" and token.upper() not in (*pins, "VREF", "VFB"):
            add(token)
    for role, (_, name, pattern) in _FLOW_ROLES.items():
        if role != "other" and re.search(pattern, prose + " " + spec, re.I) and not any(
                _role(n) == role for n in names.values()):
            add(name)
    if not names:
        add("目标模块")
    if len(names) == 1:
        add("上下游接口（待核）" if "上下游接口（待核）" not in names else "目标模块")
    blocks, flows, roles = {}, [], {}
    for i, (key, name) in enumerate(names.items()):
        role = _role(name)
        group, purpose, _ = _FLOW_ROLES[role]
        blocks[key] = dict(id=f"m{i + 1}", name=name[:80], group=group, summary=purpose + "，职责与接口待核", signals=[])
        roles.setdefault(role, key)

    def link(src, dst, signal):
        if src == dst or src not in blocks or dst not in blocks or len(flows) >= 96:
            return
        a, b = blocks[src], blocks[dst]
        signal = signal[:40] or "接口"
        kind = "sense" if re.search("反馈|FB|采样", signal, re.I) else a["group"]
        edge = {"from": a["id"], "to": b["id"], "label": signal + "（待核）", "kind": kind}
        if edge not in flows:
            flows.append(edge)
            for block in (a, b):
                if signal not in block["signals"] and len(block["signals"]) < 24:
                    block["signals"].append(signal)

    for a, b, signal in arrows:
        link(a, b, signal or _ROLE_LINKS[_role(names[a])][1])
    explicit = {a for a, _, _ in arrows}
    for key, name in names.items():
        if key in explicit:
            continue
        targets, signal = _ROLE_LINKS[_role(name)]
        target = next((roles[t] for t in targets if t in roles), None)
        if target:
            link(key, target, signal)
    for key, block in blocks.items():
        if not block["signals"]:
            link(key, next(k for k in names if k != key), "接口")
    note = "依据模块名称、文字描述与现行规格推断。所有模块职责、端口、连线与方向均待核，请对照同版原理图与网表逐项确认。"
    return _flow_result("局部模块", binding, project_name, [_interface(n, provisional=True) for n in pins],
                        list(blocks.values()), flows, note)
