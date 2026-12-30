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
import copy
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
        _need(core_sysread._part(path.name) and core_sysread._checked(path, file=True).st_nlink == 1,
              "库定义文件不可用。")
        return path
    except (OSError, RuntimeError):
        raise ValueError("本机工程目录或库定义文件不可读，请核对路径。") from None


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

    budget = 100000

    def entries(directory):
        nonlocal budget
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
                if not child.name.isprintable() or child.name.startswith("."):
                    continue
                if allowed and not allowed(child.name):
                    continue
                try:
                    info = child.stat(follow_symlinks=False)
                except OSError:
                    continue
                if getattr(info, "st_file_attributes", 0) & 0x400:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    yield child.name, True
                elif stat.S_ISREG(info.st_mode):
                    yield child.name, False

    workspace = target(Path(os.path.expanduser(payload["workspacePath"])))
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

    def oa_file(name):
        return name.endswith(".oa") or name == "master.tag"

    def view_directory(folder, name):
        if name in known_views:
            return True
        try:
            return any(not sub and oa_file(file) for file, sub in entries(folder / name))
        except (OSError, ValueError):
            return False

    libraries, skipped = [], 0
    for name, path in definitions.items():
        if name in system:
            skipped += 1
            continue
        if len(libraries) >= 40:
            warn("已达 40 个设计库上限。")
            continue
        try:
            path = target(path, file=False)
            if "/tools/dfII/" in path.as_posix() or "/tools.lnx86/" in path.as_posix():
                skipped += 1
                continue
            cells = []
            for cell, directory in entries(path):
                if not directory:
                    continue
                try:
                    views, marker = [], False
                    for item, folder in entries(path / cell):
                        if folder and view_directory(path / cell, item):
                            views.append(item)
                        if not folder and oa_file(item):
                            marker = True
                    if views or marker:
                        if len(cells) >= 80:
                            warn("已达单库 80 个单元上限。")
                            break
                        cells.append(dict(name=cell, views=views))
                except (OSError, ValueError):
                    continue
            libraries.append(dict(name=name, cells=cells))
        except (OSError, RuntimeError, ValueError):
            continue

    netlists = []
    extensions = (".scs", ".sp", ".cdl", ".cir", ".vcsv", ".psf")

    def collect(folder, prefix=""):
        for name, directory in entries(folder):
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

    collect(base)
    count = sum(len(lib["cells"]) for lib in libraries)
    summary = (("发现 " + cds.name) if cds else "未发现 cds.lib 或 lib.defs")
    summary += "，设计库 {} 个，单元 {} 个，网表或波形文件 {} 个。".format(len(libraries), count, len(netlists))
    if warnings:
        summary += " 仅显示部分结果：" + "".join(warnings)
    return dict(ok=True, cdsLibPath=str(cds) if cds else "", libraries=libraries, netlists=netlists,
                systemLibCount=skipped, summary=summary, partial=bool(warnings), warnings=warnings)


def scan_local_cadence_tree(workspace_path: str, protected_roots=()) -> dict:
    path = _line(workspace_path, "工程路径")
    _need(path, "请填写工程路径。")
    try:
        return _cadence_probe(dict(op="scan", workspacePath=path),
                              lambda p, file: _local_target(p, protected_roots, file=file), core_sysread._part)
    except (OSError, RuntimeError):
        raise ValueError("本机工程目录或库定义文件不可读，请核对路径。") from None


# OpenSSH joins argv with spaces. Keep the fixed program on one ASCII line
# for both POSIX shells and csh/tcsh. Dynamic data only travels on stdin.
_PROBE_MARKER = "__AW_CADENCE_PROBE_JSON__:"
_PROBE_SOURCE = (
    "import json, os, shutil, stat, sys\nfrom pathlib import Path\nfrom itertools import islice\n"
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
        self._env_gen = 1
        self._thread_gen = {}
        self._env = {**_EMPTY_ENV, **_read_object(self.root / "cadence_env.json")}
        self._bindings = _read_object(self.root / "project_bindings.json")
        self._threads = _read_object(self.root / "assistant_threads.json")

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
            return dict(env, configured=bool(env["sshHost"] if env["mode"] == "ssh" else env["localRoot"]))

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
        else:
            try:
                result = scan_local_cadence_tree(fields["workspacePath"], self.protected_roots)
            except ValueError:
                # Only a path failure is diagnostic. Credential checks below must still raise.
                if op != "test":
                    raise
                result = dict(ok=False, summary="本机工程目录或库定义文件不可读，请核对路径。")
        _need(type(result) is dict, "环境探测结果无效。")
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
        path = _line(value, "工程路径")
        _need(path or optional, "请填写工程路径。")
        self._guard(path)
        if path and mode == "local":
            _local_target(Path(os.path.expanduser(path)), self.protected_roots, file=file)
        return path

    def scan_project(self, data):
        with self.lock:
            env = self._environment({}, require_host=True)
            env_gen = self._env_gen
        workspace = self._workspace(data.get("workspacePath", ""), env["mode"])
        try:
            return dict(self._probe(env, "scan", workspacePath=workspace), envGeneration=env_gen)
        except (OSError, subprocess.SubprocessError):
            raise ValueError("工程扫描失败，请核对路径、只读权限和连接状态。") from None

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
            updated = {**self._bindings, project_id: value}
            self._write("project_bindings.json", updated)
            self._bindings = updated
            self._advance_thread(project_id)
            return dict(value)

    def get_binding(self, project_id):
        with self.lock:
            row = self._bindings.get(project_id)
            return self._snapshot(row, None) if row else None

    def thread_generation(self, project_id):
        with self.lock:
            return self._thread_gen.get(project_id or "_global", 0)

    def _advance_thread(self, project_id):
        self._thread_gen[project_id or "_global"] = self.thread_generation(project_id) + 1

    def history(self, project_id):
        with self.lock:
            rows = self._threads.get(project_id or "_global", [])[-24:]
            return self._snapshot(rows, []) if rows else []

    def append_turn(self, project_id, turn, *more_turns):
        with self.lock:
            key = project_id or "_global"
            rows = [*self._threads.get(key, []), turn, *more_turns][-24:]
            self._guard(rows)
            updated = {**self._threads, key: copy.deepcopy(rows)}
            self._write("assistant_threads.json", updated)
            self._threads = updated
            return copy.deepcopy(rows)

    def clear_history(self, project_id):
        with self.lock:
            updated = dict(self._threads)
            updated.pop(project_id or "_global", None)
            self._write("assistant_threads.json", updated)
            self._threads = updated
            self._advance_thread(project_id)
            return []

    def delete_project(self, project_id):
        with self.lock:
            previous = self.stamp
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


def build_cutin_preset_spec(project_id, preset, binding, note=""):
    _need(isinstance(preset, str) and preset in CUTIN_PRESETS, "专项类型无效。")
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
    note = _text(note, 2000, "专项备注")
    _need(not core_sysread._CREDENTIAL.search(core_sysread.normalized_for_scan(note)), "专项备注含有凭据。")
    task = f"针对已有项目模块「{module_label(binding)}」开展{title}：{public_text(note, binding) or default}"
    return dict(projectId=project_id, flow="design", deliveryTarget="analysis", task=task, accept=accept,
                researcher="feasibility" if preset == "waveform" else "research",
                workers=["layout" if preset == "layout" else "design"])
