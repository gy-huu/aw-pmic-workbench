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
