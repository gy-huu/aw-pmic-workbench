"""Project-scoped, star-topology replication for the local CoreService.

The desktop lock orders business commands, event publication and replay. It is
never held while long-polling. The knowledge WAL owns the global cursor, durable
outbox and demand state. The design ledger has a durable publication bit and
idempotent inserts so either database can recover after an interrupted handoff.
"""

from collections import deque
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import partial
from graphlib import TopologicalSorter
import hashlib
import hmac
import inspect
import json
import random
import re
import secrets
import sqlite3
import threading
import time
import uuid

import core_context
import core_demand
import core_export
import core_intake
import core_peer as peer
import core_review
import core_store as store
import design_gate
import model_router
from core_store import _dump, _match, _need, _now, _text
from design_gate import DOMAINS


ACTIONS = {
    "collabAddresses": set(),
    "collabClearCorruptKeys": {"confirmed"},
    "collabHost": {"ip", "port", "name", "domains", "autoShareCards", "shareArchitecture"},
    "collabRebind": {"ip", "port"},
    "collabRetarget": {"ip", "port", "code"},
    "collabPublishArch": {"rev"},
    "collabInvite": set(),
    "collabInspect": {"code"},
    "collabJoin": {"code", "name", "domains", "requestDomains", "note"},
    "collabLeave": {"to"},
    "collabTakeoverRequest": {"domain", "note"},
    "collabTakeoverDecide": {"id", "decision", "note"},
    "collabSeat": {"op", "domain", "memberId"},
    "collabSync": set(),
    "collabPause": set(),
    "shareCard": {"id", "rev"},
    "proposeCard": {"op", "targetId", "baseRev", "card", "reason"},
    "supplementCardProposal": {
        "id", "note", "op", "targetId", "baseRev", "card", "reason", "expectedLastEventId",
    },
    "decideCardProposal": {
        "id", "decision", "note", "mergedCard", "mergeTargetId", "mergeTargetRev", "allowConflict",
        "expectedLastEventId",
    },
    "shareMaterial": {"id", "rev", "sha"},
    "stageSandbox": {"proposal"},
    "deleteSandbox": {"id", "rev", "sha"},
    "collabCoSync": {
        "materialId", "materialRev", "materialSha", "sandboxId", "sandboxRev", "sandboxSha", "demand",
    },
    "createDemand": {"demand"},
    "demand": {
        "id", "op", "note", "materialId", "verifiedMaterial", "sandboxId", "sandboxRev", "sandboxSha",
    },
}
_INVITE_SECONDS = 600
_CARD_FIELDS = {"kind", "title", "body", "scope", "source", "tags", "refs", "pinned"}
_ARCH_FIELDS = {"rev", "title", "status", "markdown", "topology", "openRisks", "reason"}
_PROPOSAL_EVENTS = ("card.proposed", "card.supplemented", "card.decided")
_PERSONAL_REF = "团队项目知识不能直接引用仅限本机的本人知识，请先将该依据转入项目知识。"
_UNSHARED_CHECKLIST = "所引依据已归入未共享的模块检查单，请先共享该检查单或改绑已共享依据。"
_PROPOSE_FIRST = "待核卡转为团队共享知识须先提交提案，由主机或系统与架构负责人核实。"
_CONFLICT = "仍与现有项目知识存在冲突，请先通知上传者补充适用边界或合并内容。"
_MEMBERSHIP_EVENTS = "json_extract(body,'$.kind') IN ('seats.changed','member.left','takeover.decided')"
_PENDING_LEAVE = "state IN ('pending','sent') AND json_extract(body,'$.kind')='member.left'"
_PENDING_GOAL_RE = re.compile(r"^\s*正在从《.+》后台提炼长期目标")
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS collab_rooms(
      project TEXT PRIMARY KEY REFERENCES projects(id), room TEXT UNIQUE NOT NULL,
      member TEXT NOT NULL, host TEXT NOT NULL, ip TEXT NOT NULL, port INTEGER NOT NULL,
      roster TEXT NOT NULL, last_seq INTEGER NOT NULL, initial_seq INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS collab_events(
      project TEXT NOT NULL, seq INTEGER NOT NULL, event_id TEXT NOT NULL, body TEXT NOT NULL,
      PRIMARY KEY(project,seq), UNIQUE(project,event_id))""",
    # Snapshots should not parse every published geometry to find roster changes.
    f"CREATE INDEX IF NOT EXISTS collab_membership ON collab_events(project,seq) WHERE {_MEMBERSHIP_EVENTS}",
    """CREATE INDEX IF NOT EXISTS collab_architectures ON collab_events(project,seq)
       WHERE json_extract(body,'$.kind')='architecture.published'""",
    """CREATE INDEX IF NOT EXISTS collab_card_publications ON collab_events(
         project,json_extract(body,'$.memberId'),json_extract(body,'$.payload.id'),seq)
       WHERE json_extract(body,'$.kind')='card.published'""",
    """CREATE TABLE IF NOT EXISTS collab_outbox(
      project TEXT NOT NULL, event_id TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL,
      attempted INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(project,event_id))""",
    "CREATE INDEX IF NOT EXISTS collab_outbox_state ON collab_outbox(project, state)",
    # Private revision fields must never enter the serialized event or its replay log.
    """CREATE TABLE IF NOT EXISTS collab_outbox_local(
      project TEXT NOT NULL, event_id TEXT NOT NULL, local_source TEXT NOT NULL, revalidated INTEGER NOT NULL,
      PRIMARY KEY(project,event_id),
      FOREIGN KEY(project,event_id) REFERENCES collab_outbox(project,event_id) ON DELETE CASCADE)""",
    """CREATE TRIGGER IF NOT EXISTS collab_outbox_blocked AFTER UPDATE OF state ON collab_outbox
       WHEN NEW.state='blocked' BEGIN
         DELETE FROM collab_outbox_local WHERE project=NEW.project AND event_id=NEW.event_id;
       END""",
    """CREATE TABLE IF NOT EXISTS collab_goals(
      project TEXT PRIMARY KEY REFERENCES collab_rooms(project), goal TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS collab_legacy_publications(
      project TEXT NOT NULL, event_id TEXT NOT NULL, PRIMARY KEY(project,event_id),
      FOREIGN KEY(project,event_id) REFERENCES collab_outbox(project,event_id) ON DELETE CASCADE)""",
    f"CREATE UNIQUE INDEX IF NOT EXISTS collab_pending_leave ON collab_outbox(project) WHERE {_PENDING_LEAVE}",
    """CREATE TABLE IF NOT EXISTS collab_auto_publications(
      project TEXT NOT NULL, event_id TEXT NOT NULL, parent_id TEXT NOT NULL,
      PRIMARY KEY(project,event_id,parent_id),
      FOREIGN KEY(project,event_id) REFERENCES collab_outbox(project,event_id) ON DELETE CASCADE,
      FOREIGN KEY(project,parent_id) REFERENCES collab_outbox(project,event_id)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED)""",
    """CREATE TABLE IF NOT EXISTS collab_pending_marks(
      project TEXT NOT NULL, request_id TEXT PRIMARY KEY REFERENCES requests(request_id) ON DELETE CASCADE,
      member TEXT NOT NULL, pins TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS collab_cards(
      project TEXT NOT NULL, id TEXT NOT NULL, member TEXT NOT NULL, domain TEXT NOT NULL, first_rev INTEGER NOT NULL,
      PRIMARY KEY(project,id))""",
    """CREATE TABLE IF NOT EXISTS collab_card_proposals(
      project TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(project,id))""",
    """CREATE TABLE IF NOT EXISTS collab_demands(
      project TEXT NOT NULL, id TEXT NOT NULL, author TEXT NOT NULL, domain TEXT NOT NULL, code TEXT NOT NULL,
      data TEXT NOT NULL, PRIMARY KEY(project,id), UNIQUE(project,code))""",
    """CREATE TABLE IF NOT EXISTS collab_takeovers(
      project TEXT NOT NULL, id TEXT NOT NULL, domain TEXT NOT NULL, data TEXT NOT NULL,
      PRIMARY KEY(project,id))""",
    """CREATE TABLE IF NOT EXISTS collab_conflicts(
      project TEXT NOT NULL, seq INTEGER NOT NULL, object_id TEXT NOT NULL,
      PRIMARY KEY(project,seq))""",
    """CREATE TABLE IF NOT EXISTS collab_nonces(
      nonce BLOB PRIMARY KEY, until INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS collab_poll_nonces(
      room TEXT NOT NULL REFERENCES collab_rooms(room) ON DELETE CASCADE,
      nonce BLOB NOT NULL, until INTEGER NOT NULL, PRIMARY KEY(room,nonce))""",
)
_SECRET_FIELDS = {
    "systemroots", "sysreadaudit", "corecontext", "apikey", "peersecret", "authorization",
    "token", "password", "modelrouting", "receipt", "prompt", "runkey", "session", "privatekey",
    "cookie", "sourcekey", "proof", "proto", "accesstoken", "refreshtoken", "clientsecret",
    "sessiontoken", "localsource", "sourcemeta",
}


def _schema(db):
    for statement in _SCHEMA:
        db.execute(statement)
    if not any(row[1] == "attempted" for row in db.execute("PRAGMA table_info(collab_outbox)")):
        db.execute("ALTER TABLE collab_outbox ADD COLUMN attempted INTEGER NOT NULL DEFAULT 0")
        # A legacy pending (or subsequently blocked) publication may already be
        # on the host. No prior row is provably safe to replace.
        db.execute("UPDATE collab_outbox SET attempted=1")
        db.execute(
            """INSERT OR IGNORE INTO collab_legacy_publications SELECT project,event_id FROM collab_outbox
               WHERE json_extract(body,'$.kind') IN ('material.published','card.published')"""
        )
    if not db.execute("SELECT 1 FROM collab_rooms LIMIT 1").fetchone():
        return
    # Upgrade existing rooms once. Before the first goal event, use the local
    # history entry preceding the outstanding edits (a no-op join adds no row).
    db.execute(
        """INSERT INTO collab_goals
           SELECT r.project,coalesce(
             (SELECT json_extract(body,'$.payload.goal') FROM collab_events
              WHERE project=r.project AND r.last_seq>=r.initial_seq AND json_extract(body,'$.kind')='project.goal'
              ORDER BY seq DESC LIMIT 1),
             (SELECT goal FROM project_goals WHERE project_id=r.project AND rev=max(1,p.rev-(
                SELECT count(*) FROM collab_outbox WHERE project=r.project AND json_extract(body,'$.kind')='project.goal'
             ))),p.goal)
           FROM collab_rooms r JOIN projects p ON p.id=r.project
           WHERE NOT EXISTS (SELECT 1 FROM collab_goals WHERE project=r.project)"""
    )


def _public(value, checked=None):
    # Geometry repeats the same field names, nets, layers and component names
    # thousands of times. Cache only within this one validation, never across users.
    if checked is None:
        checked = set()
    if type(value) is dict:
        for k, child in value.items():
            name = k.casefold().replace("_", "").replace("-", "")
            _need(name not in _SECRET_FIELDS, "交接内容含仅限本机的字段，请先移除。")
            _public(k, checked)
            _public(child, checked)
    elif type(value) is list:
        for child in value:
            _public(child, checked)
    elif type(value) is str:
        if value in checked:
            return
        _need(not core_export._private(value), "协同内容疑似含本机路径、配对码或凭据，请先脱敏。")
        if len(value) <= 128 and len(checked) < 65536:
            checked.add(value)


_GEOMETRY_EVENTS = ("material.published", "demand.opened", "demand.changed")


def _require_public_geometry(payload):
    for item in (payload, payload.get("proposalSketch")):
        if isinstance(item, dict) and item.get("geometry") is not None:
            design_gate._require_public_geometry(item["geometry"])
            _public(item["geometry"])


def _replay_event(event):
    """Keep a cursor placeholder instead of retransmitting unsafe legacy geometry."""
    if event["kind"] in _GEOMETRY_EVENTS:
        data = event["payload"]
        try:
            _require_public_geometry(data)
        except (ValueError, RecursionError):
            prefix = "D" if event["kind"] == "material.published" else "DMD"
            return dict(event, payload=dict(id=store._identifier(data["id"], prefix), quarantined=True))
    return event


def _member(key, name, domains, project, host=False):
    _need(type(key) is str and peer.MEMBER.fullmatch(key), "成员编号无效。")
    store._identifier(project, "P")
    name = _text(name, 40, "姓名", required=True)
    _need(not any(c in name for c in "\r\n\t"), "姓名不能换行。")
    _public(name)
    _need(
        type(domains) is list
        and (1 if host else 0) <= len(domains) <= 4
        and all(type(k) is str and k in DOMAINS for k in domains)
        and len(set(domains)) == len(domains),
        "主机请认领 1～4 个不同的职责域。" if host else "请选择最多 4 个不同的职责域。",
    )
    return dict(memberId=key, name=name, domains=domains, projectId=project, isHost=host)


def _validate_roster(roster, host):
    _need(type(roster) is dict and host in roster and 1 <= len(roster) <= 8, "房间席位无效。")
    taken = set()
    for key, entry in roster.items():
        _need(
            type(entry) is dict
            and entry == _member(key, entry["name"], entry["domains"], entry["projectId"], key == host)
            and entry["isHost"] is (key == host),
            "成员身份不一致。",
        )
        _match(not taken.intersection(entry["domains"]), "该职责域已由同事认领，请选择空缺职责域。")
        taken.update(entry["domains"])


def _check_join_domains(domains, requested, available, occupied):
    _need(
        type(requested) is list
        and all(type(k) is str and k in DOMAINS for k in requested)
        and len(set(requested)) == len(requested)
        and not set(domains).intersection(requested),
        "请选择不同的接手职责域，不能与认领的空缺职责域重复。",
    )
    _need(domains or requested, "请认领空缺职责域，或勾选要申请接手的模块。")
    _match(set(domains) <= set(available), "该职责域已由同事认领。")
    _match(set(requested) <= set(occupied), "请选择已有负责人在席的职责域申请接手。")


def _has_room_table(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_rooms'"
    ).fetchone() is not None


def _room(db, project):
    row = db.execute("SELECT * FROM collab_rooms WHERE project=?", (project,)).fetchone()
    _match(row, "请先在本项目开启内网协同。")
    return dict(row, roster=json.loads(row["roster"]))


def _me(room):
    _match(room["last_seq"] >= room["initial_seq"], "正在同步初始交接记录，请稍后再试。")
    entry = room["roster"].get(room["member"])
    _match(entry, "本机职责席位已释放，协同资料仅供查阅。")
    return entry


def can_approve_knowledge(member):
    return bool(member and (member.get("isHost") or "architecture" in member.get("domains", ())))


def _shared_architecture(db, project):
    # A revision is local to its publisher. Only the host sequence orders snapshots.
    row = db.execute(
        """SELECT body FROM collab_events WHERE project=? AND json_extract(body,'$.kind')='architecture.published'
           ORDER BY seq DESC LIMIT 1""", (project,)
    ).fetchone()
    if row:
        data = json.loads(row[0])["payload"]
        return {k: data[k] for k in _ARCH_FIELDS | {"authorName", "at"}}


_ARCH_PATH = re.compile(
    r"(?<![A-Za-z0-9_/℃°Ωμµ¹²³⁻⁺⁰-⁹%‰□])/(?!/)"
    r"(?:(?:[A-Za-z0-9_][\w.-]{1,63}|\.[A-Za-z0-9_-][\w.-]{0,62})/[\w./-]*|[A-Za-z0-9_]/[\w./-]+)"
    r"|~[\\/]|(?<![A-Za-z])[A-Za-z]:[\\/]"
    r"""|(?:^|[\s"'=(])\\\\[A-Za-z0-9_.-]+\\[A-Za-z0-9_.$ -]+"""
    r"|(?<![\w.-])[\w.-]+@[\w.-]+:(?:[~/]|[A-Za-z]:[\\/])[\w./\\-]+"
)


def arch_paths(*sources):
    return {path.strip() for source in sources if source
            for key in ("workspacePath", "designPath", "cdsLib", "cdsLibPath", "wavePath",
                        "localRoot", "remoteToolsDir", "netlistPath")
            if isinstance(path := source.get(key), str) and len(path.strip()) >= 3}


_MATH_PAREN_RATIO = re.compile(r"\([0-9A-Za-z_+\-*/.^=℃°Ωμµ\s]+\)$")


def private_arch_text(value, extra_paths=()):
    """A measurement condition (@), unit ratio, math formula or Verilog-A comment is not a location."""
    scan_value = re.sub(r"(?:…|\.{3,})\\[nrt]", "\n", value) if isinstance(value, str) else value
    if core_export._private_material(scan_value):
        return True
    for match in _ARCH_PATH.finditer(value):
        token = match.group(0)
        if (token.startswith("/") and not token.startswith(("/.", "//"))
                and not re.match(r"^/[0-9]{3,}(?:/|$)", token)
                and _MATH_PAREN_RATIO.search(value[:match.start()])):
            continue
        return True
    if not extra_paths:
        return False
    normalized = value.replace("\\\\", "\\").replace("\\", "/").casefold()
    return any(len(path) >= 3 and path.replace("\\", "/").casefold() in normalized for path in extra_paths)


def _check_shared_topology(graph, *, pmic_only=False):
    # Keep partial/empty native diagrams intact. A shared graph is display data,
    # never an arbitrary object to be persisted in a colleague's project.
    error = "团队架构拓扑字段或连线无效。"
    _need(type(graph) is dict and set(graph) <= {"title", "application", "pins", "blocks", "flows"}, error)
    _text(graph.get("title", ""), 160, "拓扑标题")
    app = graph.get("application", {})
    _need(type(app) is dict and set(app) <= {"vin", "vout", "fsw", "inductor", "cout", "feedback"}, error)
    for value in app.values():
        _text(value, 320, "典型应用")
    block_fields = ({"id", "name", "group", "summary", "signals", "phase", "targets", "interface"}
                    if pmic_only else {"id", "name", "group", "summary", "signals"})
    ids = set()
    for name, limit, fields, required in (
        ("pins", 64, {"name", "side", "kind", "desc"}, {"name"}),
        ("blocks", 32, block_fields, {"id", "name"}),
        ("flows", 96, {"from", "to", "kind", "label"}, {"from", "to"}),
    ):
        rows = graph.get(name, [])
        _need(type(rows) is list and len(rows) <= limit, error)
        for row in rows:
            _need(type(row) is dict and required <= set(row) <= fields, error)
            for key, value in row.items():
                if key == "signals":
                    _need(type(value) is list and len(value) <= 24, error)
                    for signal in value:
                        _text(signal, 320, "模块信号")
                elif key in ("targets", "interface"):
                    _text(value, 240, "模块任务书", required=True)
                    _need(value == " ".join(value.split()), "模块任务书须为单行文本。")
                    _need(not private_arch_text(value), "架构含本机或 Cadence 位置，请先脱敏。")
                else:
                    _text(value, 320, "架构拓扑", required=key in required)
                    if key == "phase":
                        _need(value in ("P1", "P2", "P3"), error)
            if name == "blocks":
                _need(row["id"] not in ids, error)
                ids.add(row["id"])
            if name == "flows":
                _need(row["from"] in ids and row["to"] in ids, error)


def _check_architecture(data, member, at, *, binding=None, env=None, extra_paths=(), pmic_only=False, protect=_public):
    _match(can_approve_knowledge(member), "只有主机或系统与架构负责人可发布团队架构。")
    _need(set(data) == _ARCH_FIELDS | {"authorName", "domain", "at"}
          and data["authorName"] == member["name"] and data["domain"] == "architecture"
          and data["at"] == at and data["status"] in ("verified", "needs_verify", "needs_decision", "manual")
          and type(data["topology"]) is dict and type(data["openRisks"]) is list, "团队架构字段无效。")
    store._revision(data["rev"])
    _text(data["title"], 160, "架构标题", required=True)
    _text(data["markdown"], 512000, "架构正文", required=True)
    _text(data["reason"], 1000, "架构修订原因")
    for risk in data["openRisks"]:
        _text(risk, 32000, "未决风险", required=True)
    _check_shared_topology(data["topology"], pmic_only=pmic_only)
    paths = arch_paths(binding, env).union(extra_paths)
    hosts = {source["sshHost"].split("@")[-1] for source in (binding, env) if source and source.get("sshHost")}

    def check(value):
        if type(value) is dict:
            for key, item in value.items():
                _need(key.casefold().replace("_", "").replace("-", "") not in
                      {"refs", "runid", "jobid", "workspacepath", "cdslibpath", "sshhost", "localroot",
                       "remotetoolsdir"}, "团队架构不能包含本机引用或环境信息。")
                check(key)
                check(item)
        elif type(value) is list:
            for item in value:
                check(item)
        elif type(value) is str:
            if pmic_only:
                _need(not private_arch_text(value, paths) and not any(
                    re.search(rf"(?<![\w.-]){re.escape(host)}(?![\w.-])", value, re.I | re.ASCII) for host in hosts
                ), "架构含本机或 Cadence 位置，请先脱敏。")
            else:
                _need(core_demand.public_text(value, binding, env) == value, "架构含本机或 Cadence 位置，请先脱敏。")

    check(data)
    # The Markdown may retain the original JSON, including fields discarded by
    # the display parser. Check decoded strings too, before any transmission.
    for match in store._TOPOLOGY_FENCE.finditer(data["markdown"]):
        try:
            original = json.loads(match[1], object_pairs_hook=peer._unique)
            protect(original)
            check(original)
        except (ValueError, RecursionError):
            raise ValueError("架构正文中的拓扑数据无效或含私有信息，请先核对。") from None


def _pending_leave(db, project):
    row = db.execute(
        f"SELECT event_id FROM collab_outbox WHERE project=? AND {_PENDING_LEAVE}", (project,)
    ).fetchone()
    return row[0] if row else None


def _takeover_request(roster, member, domain, note):
    _need(type(domain) is str and domain in DOMAINS, "请选择有效的接手职责域。")
    _match(domain not in member["domains"], "你已负责该职责域。")
    owner = next((m for m in roster.values() if domain in m["domains"]), None)
    _match(owner, "该职责域当前空缺，请核对席位。")
    return dict(
        id="TKO-" + uuid.uuid4().hex, domain=domain,
        fromMemberId=member["memberId"], fromName=member["name"],
        ownerMemberId=owner["memberId"], ownerName=owner["name"],
        note=_text(note, 500, "接手说明"),
    )


def _takeover_id(key):
    _need(type(key) is str and re.fullmatch(r"TKO-[0-9a-f]{32}", key), "接手申请编号无效。")
    return key


def _check_decision(db, pid, roster, actor, key, decision):
    _need(decision in ("approve", "decline"), "请选择同意或拒绝接手。")
    row = db.execute(
        "SELECT data FROM collab_takeovers WHERE project=? AND id=?", (pid, _takeover_id(key))
    ).fetchone()
    _match(row, "当前项目没有这条接手申请。")
    ticket = json.loads(row[0])
    _match(ticket["state"] == "pending", "该接手申请已处理。")
    _match(actor in roster and ticket["domain"] in roster[actor]["domains"], "仅当前职责域负责人可处理接手申请。")
    if decision == "approve":
        _match(ticket["fromMemberId"] in roster, "申请人已不在协同房间。")
        _match(ticket["fromMemberId"] != actor, "申请人已负责该职责域。")
        _match(
            not roster[actor]["isHost"] or len(roster[actor]["domains"]) >= 2,
            "主机至少需要保留一个职责域，请先认领其他职责域后再移交。",
        )
    return ticket


def _save_takeover(db, pid, ticket, state, at, note):
    ticket.update(state=state, updatedAt=max(at, ticket["updatedAt"]), decisionNote=note)
    db.execute(
        "UPDATE collab_takeovers SET data=? WHERE project=? AND id=?", (_dump(ticket), pid, ticket["id"])
    )


def _reconcile_takeovers(db, pid, roster, at, *, leaving=None):
    pending = db.execute(
        "SELECT data FROM collab_takeovers WHERE project=? AND json_extract(data,'$.state')='pending'", (pid,)
    ).fetchall()
    for row in pending:
        ticket = json.loads(row[0])
        applicant, owner, domain = ticket["fromMemberId"], ticket["ownerMemberId"], ticket["domain"]
        if leaving in (applicant, owner):
            state, note = "declined", "成员已退出团队，原接手申请已关闭。"
        elif applicant in roster and domain in roster[applicant]["domains"]:
            state, note = "approved", "职责席位已直接分配给申请人。"
        elif applicant not in roster or owner not in roster or domain not in roster[owner]["domains"]:
            state, note = "declined", "职责席位已调整，原接手申请已关闭。"
        else:
            continue
        _save_takeover(db, pid, ticket, state, at, ticket["decisionNote"] or note)


def _leave_to(roster, host, actor, to):
    _match(actor != host and actor in roster, "主机不能退出团队，仅在册成员可以退出。")
    _match(type(to) is str and to != actor and to in roster, "请选择本人以外的在册成员接手。")
    return to


def _depart(roster, host, event):
    # Resolve against the roster at this exact log position, never live presence.
    actor, to = event["memberId"], event["payload"]["to"]
    recipient = roster[_leave_to(roster, host, actor, to if to in roster else host)]
    leaving = roster.pop(actor)
    recipient["domains"].extend(leaving["domains"])
    return leaving, recipient


def _apply_leave(db, pid, host, roster, event):
    actor, data = event["memberId"], event["payload"]
    _need(set(data) == {"to"} and type(data["to"]) is str and peer.MEMBER.fullmatch(data["to"]),
          "退出团队的交接信息无效。")
    to = data["to"]
    if to not in roster:
        # An offline command can name a colleague who left before it reached
        # the host. Never accept an invented recipient or another room's id.
        _match(db.execute(
            """SELECT 1 FROM collab_events WHERE project=? AND json_extract(body,'$.kind')='seats.changed'
               AND json_type(body, '$.payload.' || ?)='object' LIMIT 1""", (pid, to)
        ).fetchone(), "接手人不在本团队。")
    _depart(roster, host, event)
    _validate_roster(roster, host)
    _reconcile_takeovers(db, pid, roster, event["at"], leaving=actor)


def _transfer_domain(roster, data):
    roster[data["ownerMemberId"]]["domains"].remove(data["domain"])
    roster[data["fromMemberId"]]["domains"].append(data["domain"])


def _membership_history(db, project, host):
    history = deque(maxlen=50)
    roster = {}

    def record(at, kind, member, to=""):
        # Later takeovers can mutate this member's domain list in place.
        history.appendleft(dict(at=at, kind=kind, name=member["name"], domains=list(member["domains"]), to=to))

    for (body,) in db.execute(
        f"SELECT body FROM collab_events WHERE project=? AND {_MEMBERSHIP_EVENTS} ORDER BY seq", (project,)
    ):
        event = json.loads(body)
        data, at = event["payload"], event["at"]
        if event["kind"] == "seats.changed":
            # Legacy joins and host removals use complete seat snapshots. Merely
            # assigning a domain to an existing member is not another join.
            for key, member in roster.items():
                if key not in data:
                    record(at, "left", member)
            for key, member in data.items():
                if key not in roster:
                    record(at, "joined", member)
            roster = data
        elif event["kind"] == "member.left":
            member, recipient = _depart(roster, host, event)
            record(at, "left", member, recipient["name"])
        elif data["decision"] == "approve":
            _transfer_domain(roster, data)
    return list(history)


def _check_bundle_counts(db, pid, actor, data):
    # Check the named objects, not just how many other publications by this
    # owner might have arrived while the application was pending.
    received = dict(db.execute(
        """WITH published(kind,id,rev) AS (
               SELECT json_extract(body,'$.kind'),json_extract(body,'$.payload.id'),json_extract(body,'$.payload.rev')
               FROM collab_events WHERE project=:pid AND json_extract(body,'$.memberId')=:actor
                 AND seq > (SELECT seq FROM collab_events WHERE project=:pid
                            AND json_extract(body,'$.kind')='takeover.requested'
                            AND json_extract(body,'$.payload.id')=:ticket)
           )
           SELECT p.kind,count(DISTINCT p.id) FROM published p
           LEFT JOIN collab_cards c ON c.project=:pid AND c.id=p.id
           WHERE p.id IN (SELECT value FROM json_each(:ids))
             AND (p.kind='material.published' OR (p.kind='card.published' AND c.first_rev=p.rev))
           GROUP BY p.kind""",
        dict(pid=pid, actor=actor, ticket=data["id"], ids=_dump(data.get("bundledIds", []))),
    ))
    _match(data["bundledCards"] == received.get("card.published", 0)
           and data["bundledMaterials"] == received.get("material.published", 0), "接手资料尚未完整交接。")


def _apply_takeover(db, pid, host, roster, event, *, host_receive=False):
    """Apply to the roster at this point in the log, including during historical replay."""
    data, at, actor = event["payload"], event["at"], event["memberId"]
    key, domain = _takeover_id(data.get("id")), data.get("domain")
    _need(type(domain) is str and domain in DOMAINS, "接手职责域无效。")
    _match(actor in roster, "发送方不在当前席位表。")
    _text(data.get("note"), 500, "接手说明")
    common = {"id", "domain", "fromMemberId", "ownerMemberId", "note"}
    if event["kind"] == "takeover.requested":
        _need(set(data) == common | {"fromName", "ownerName"}, "接手申请字段无效。")
        owner = data["ownerMemberId"]
        _match(
            data["fromMemberId"] == actor and data["fromName"] == roster[actor]["name"]
            and domain not in roster[actor]["domains"] and type(owner) is str and owner in roster
            and domain in roster[owner]["domains"] and data["ownerName"] == roster[owner]["name"],
            "接手申请人与当前职责席位不符。",
        )
        _match(
            not db.execute(
                """SELECT 1 FROM collab_takeovers WHERE project=? AND domain=?
                   AND json_extract(data,'$.state')='pending' AND json_extract(data,'$.fromMemberId')=?""",
                (pid, domain, actor),
            ).fetchone(),
            "已提交该职责域的接手申请，请等待处理。",
        )
        ticket = dict(
            data, state="pending", at=at, updatedAt=at, decisionNote="", bundledCards=0, bundledMaterials=0
        )
        db.execute("INSERT INTO collab_takeovers VALUES(?,?,?,?)", (pid, key, domain, _dump(ticket)))
        return

    counts = ("bundledCards", "bundledMaterials")
    _need(
        set(data) - {"bundledIds"} == common | {"decision", *counts}
        and all(type(data[k]) is int and data[k] >= 0 for k in counts)
        and (data["decision"] == "approve" or not any(data[k] for k in counts)),
        "接手决定字段无效。",
    )
    if "bundledIds" in data:
        ids = data["bundledIds"]
        _need(
            type(ids) is list and len(ids) == sum(data[k] for k in counts)
            and all(type(item) is str and re.fullmatch(r"[DK]-[a-f0-9]{32}", item) for item in ids)
            and len(set(ids)) == len(ids), "接手资料编号无效。",
        )
    ticket = _check_decision(db, pid, roster, actor, key, data["decision"])
    _match(
        ticket["domain"] == domain and ticket["fromMemberId"] == data["fromMemberId"]
        and data["ownerMemberId"] == actor,
        "接手决定与申请或当前负责人不符。",
    )

    approved = data["decision"] == "approve"
    if approved:
        # Old committed decisions predate the manifest. Only the host admits
        # new decisions, after their exact publications have been logged.
        if host_receive and any(data[k] for k in counts):
            _check_bundle_counts(db, pid, actor, data)
        _transfer_domain(roster, data)
        _validate_roster(roster, host)
        others = db.execute(
            """SELECT data FROM collab_takeovers WHERE project=? AND domain=? AND id!=?
               AND json_extract(data,'$.state')='pending'""", (pid, domain, key)
        ).fetchall()
        for row in others:
            _save_takeover(db, pid, json.loads(row[0]), "declined", at, "该职责域已移交其他成员。")
    ticket.update(ownerMemberId=actor, ownerName=roster[actor]["name"], **{k: data[k] for k in counts})
    _save_takeover(db, pid, ticket, "approved" if approved else "declined", at, data["note"])


def _project(db, pid):
    row = db.execute("SELECT name,goal FROM projects WHERE id=?", (pid,)).fetchone()
    _match(row, "项目不存在，请先建立或选择项目。")
    return dict(row)


def _host_project(db, pid):
    _match(db is not None, "项目不存在，请先建立或选择项目。")
    project = _project(db, pid)
    _match(not _PENDING_GOAL_RE.match(project.get("goal", "")),
           "规格书后台提炼尚未完成，请等待目标自动更新或先手动修订确认项目目标后再开启团队协同。")
    return project


def _insert_room(db, project, room, member, host, ip, port, roster, initial=0):
    db.execute(
        "INSERT INTO collab_rooms VALUES(?,?,?,?,?,?,?,0,?)",
        (project, room, member, host, ip, port, _dump(roster), initial),
    )
    db.execute("INSERT INTO collab_goals SELECT id,goal FROM projects WHERE id=?", (project,))


def _append(db, project, seq, event):
    db.execute("INSERT INTO collab_events VALUES(?,?,?,?)", (project, seq, event["eventId"], _dump(event)))
    db.execute("UPDATE collab_rooms SET last_seq=? WHERE project=?", (seq, project))
    if event["kind"] == "project.goal":
        # The signed join receipt already includes every change through initial_seq.
        db.execute(
            """UPDATE collab_goals SET goal=? WHERE project=? AND
               ? > (SELECT initial_seq FROM collab_rooms WHERE project=?)""",
            (event["payload"]["goal"], project, seq, project),
        )


def _restore_goal(db, project):
    row = db.execute(
        "SELECT p.name,g.goal FROM collab_goals g JOIN projects p ON p.id=g.project WHERE g.project=?", (project,)
    ).fetchone()
    store.CoreStore.receive_goal(db, project, row["name"], row["goal"], "恢复主机已确认的共同目标")


class _GoalConflict(store.Conflict):
    """The host advanced past an offline edit's base goal."""


def _goal_sha(goal):
    return hashlib.sha256(goal.encode("utf-8")).hexdigest()


def _event_id(key):
    return "E-" + uuid.uuid5(uuid.NAMESPACE_URL, "aw.lan.material." + key).hex


def _echo_outbox_id(db, pid, event):
    key = event["eventId"]
    prior = db.execute("SELECT body FROM collab_outbox WHERE project=? AND event_id=?", (pid, key)).fetchone()
    if prior and prior["body"] == _dump(event):
        return key
    # Before attempted existed, a retry could have *already* replaced the
    # timestamp, and for a card also its random id. Restrict repair to migrated
    # rows and require every other byte, including the entire payload, to match.
    kind = event["kind"]
    if kind in ("card.published", "material.published"):
        _need(re.fullmatch(r"E-[0-9a-f]{32}", key)
              and datetime.fromisoformat(_text(event["at"], 35, "事件时间")).tzinfo is not None, peer.INVALID)
        for old_id, body in db.execute(
            """SELECT event_id,body FROM collab_legacy_publications JOIN collab_outbox USING(project,event_id)
               WHERE project=? AND json_extract(body,'$.kind')=? AND json_extract(body,'$.payload.id')=?""",
            (pid, kind, event["payload"]["id"]),
        ):
            if old_id != key and (prior or kind != "card.published"):
                continue
            if body == _dump(dict(event, eventId=old_id, at=json.loads(body)["at"])):
                return old_id
    raise store.Conflict("返回的本机事件不匹配。")


def _material_committed(db, project, material_id, *, allow_queued=True):
    """A local approval bit can precede publication. Only the sender can rely on its queue."""
    if type(material_id) is not str:
        return False
    params = (project, _event_id(material_id))
    if db.execute("""SELECT 1 FROM collab_events e WHERE project=? AND event_id=?
                     AND NOT EXISTS (SELECT 1 FROM collab_conflicts c
                                     WHERE c.project=e.project AND c.seq=e.seq)""", params).fetchone():
        return True
    return allow_queued and db.execute(
        "SELECT 1 FROM collab_outbox WHERE project=? AND event_id=? AND state!='blocked'", params
    ).fetchone() is not None


def _retain_material(db, project, event_id, parent_id=None):
    # Only a queued automatic publication needs another link. A direct share
    # links the publication to itself so no failed parent can suppress it.
    db.execute(
        """INSERT OR IGNORE INTO collab_auto_publications
           SELECT project,event_id,coalesce(?,event_id) FROM collab_auto_publications
           WHERE project=? AND event_id=? LIMIT 1""", (parent_id, project, event_id)
    )


def _block_orphan_publications(db, project):
    # The push lane consumes publications before their parent. Suppress only
    # unsent work that has lost every consumer, preserving independent shares.
    rows = db.execute(
        """UPDATE collab_outbox SET state='blocked' WHERE project=? AND state='pending'
           AND attempted=0 AND event_id IN (
               SELECT a.event_id FROM collab_auto_publications a
               JOIN collab_outbox p ON p.project=a.project AND p.event_id=a.parent_id
               WHERE a.project=? GROUP BY a.event_id HAVING max(p.state!='blocked')=0
           ) RETURNING json_extract(body,'$.kind'), json_extract(body,'$.payload.id'),
                       json_extract(body,'$.payload.rev')""", (project, project)
    ).fetchall()
    for kind, key, rev in rows:
        if kind == "card.published":
            # An unsent first revision must stay private on later local edits.
            db.execute("DELETE FROM collab_cards WHERE project=? AND id=? AND first_rev=?", (project, key, rev))
    return bool(rows)


def _rewind_card_dependents(db, project, key, rev, confirmed, *, lost_markers=None, prov_map=None, live_pins=None):
    # A host revision may reuse the same number for different content. Pin
    # every affected local revision to the last common basis so it goes stale.
    rows = db.execute(
        "SELECT id, rev, refs, details FROM card_revisions WHERE project_id=? AND id!=? AND instr(refs, ?)>0",
        (project, key, key),
    ).fetchall()
    for other, number, raw, raw_details in rows:
        pins = {}
        changed = False
        inherited_lost = []
        for ref in json.loads(raw):
            if ref["id"] == key and ref["rev"] >= rev:
                if lost_markers:
                    inherited_lost.extend(lost_markers.get(ref["rev"], lost_markers.get("all", ())))
                ref = {"id": key, "rev": confirmed}
                changed = True
            pins[ref["id"], ref["rev"]] = ref
        if changed:
            if lost_markers is not None:
                det = json.loads(raw_details)
                extra = store._visibility_markers(
                    det.get("provenanceTags"),
                    inherited_lost,
                    (prov_map or {}).get(other, ()),
                    ((live_pins or {}).get((other, number)) or {}).get("provenanceTags", ()),
                )
                if extra:
                    det["provenanceTags"] = extra
                db.execute(
                    "UPDATE card_revisions SET refs=?, details=? WHERE project_id=? AND id=? AND rev=?",
                    (_dump(list(pins.values())), _dump(det), project, other, number),
                )
            else:
                db.execute("UPDATE card_revisions SET refs=? WHERE project_id=? AND id=? AND rev=?",
                           (_dump(list(pins.values())), project, other, number))

    # Leave the original wire bodies blocked. An explicit retry rebuilds them
    # from the repaired history and retains any already confirmed shares.
    blocked = db.execute(
        """UPDATE collab_outbox SET state='blocked',attempted=0
           WHERE project=? AND state='pending' AND json_extract(body,'$.kind')='card.published'
             AND EXISTS (SELECT 1 FROM json_each(body,'$.payload.refs') ref
                         WHERE json_extract(ref.value,'$.id')=? AND json_extract(ref.value,'$.rev')>=?)
           RETURNING json_extract(body,'$.payload.id'),json_extract(body,'$.payload.rev')""",
        (project, key, rev),
    ).fetchall()
    for other, number in blocked:
        db.execute(
            """DELETE FROM collab_cards WHERE project=? AND id=? AND first_rev=?
               AND NOT EXISTS (SELECT 1 FROM collab_events e WHERE e.project=collab_cards.project
                               AND json_extract(e.body,'$.kind')='card.published'
                               AND json_extract(e.body,'$.payload.id')=collab_cards.id)""",
            (project, other, number),
        )


def _retain_card_chain(db, project, card, parent_id):
    # A separately shared card also needs any queued versions of its ancestors.
    # A self-link denotes independent publication, even if the bundle later fails.
    required = [card["id"], *(ref["id"] for ref in card["refs"])]
    db.execute(
        """WITH RECURSIVE queued(event_id,id,refs) AS (
               SELECT DISTINCT event_id,json_extract(body,'$.payload.id'),json_extract(body,'$.payload.refs')
               FROM collab_auto_publications a JOIN collab_outbox o USING(project,event_id)
               WHERE project=:project AND state='pending' AND parent_id!=coalesce(:parent,'')
                 AND json_extract(body,'$.kind')='card.published'
           ), needed(id) AS (
               SELECT value FROM json_each(:required)
               UNION SELECT json_extract(ref.value,'$.id')
                     FROM needed JOIN queued USING(id), json_each(queued.refs) ref
           )
           INSERT OR IGNORE INTO collab_auto_publications
           SELECT :project,event_id,coalesce(:parent,event_id) FROM queued JOIN needed USING(id)""",
        dict(project=project, parent=parent_id, required=_dump(required)),
    )


def _card_conflicted(db, project, key, refs, *, approver=False, compacted_ids=()):
    # A copied project can carry the exact UUID of a remote card. A later
    # revision of a quarantined child may no longer list its original parents.
    lineage = [key, *(ref["id"] for ref in refs), *compacted_ids]
    return db.execute(
        """SELECT 1 FROM card_heads h JOIN card_revisions r USING(project_id,id,rev)
           WHERE project_id IN (?,?) AND id=? AND NOT coalesce(json_extract(details,'$.peerReadOnly'),0)
           AND NOT (? AND EXISTS (SELECT 1 FROM collab_cards WHERE project=h.project_id AND id=h.id))
           UNION ALL SELECT 1 FROM collab_conflicts WHERE project=?
           AND object_id IN (SELECT value FROM json_each(?)) LIMIT 1""",
        (project, getattr(store, "PERSONAL_PROJECT_ID", None), key, approver, project, _dump(lineage)),
    ).fetchone()


def _record_card(db, project, actor, card):
    db.execute(
        """INSERT INTO collab_cards VALUES(?,?,?,?,?)
           ON CONFLICT(project,id) DO UPDATE SET member=excluded.member,domain=excluded.domain,
             first_rev=min(first_rev,excluded.first_rev)""",
        (project, card["id"], actor, card["domain"], card["rev"]),
    )


def _shared_head(db, project, key):
    row = db.execute(
        """SELECT r.*,s.first_rev,s.member FROM card_heads h JOIN card_revisions r USING(project_id,id,rev)
           JOIN collab_cards s ON s.project=h.project_id AND s.id=h.id WHERE h.project_id=? AND h.id=?""",
        (project, key),
    ).fetchone()
    if not row:
        return None
    card = store._card(row)
    _match(card.get("library") != "personal", _PERSONAL_REF)
    return dict(card, sharedFromRev=row["first_rev"], publisher=row["member"])


def _unshared_checklist(refs, heads, by_code):
    pending, seen = list(refs), set()
    while pending:
        ref = pending.pop()
        pin = ref["id"], ref["rev"]
        if pin in seen:
            continue
        seen.add(pin)
        parent = heads.get(ref["id"])
        if not parent:
            continue
        chain = store.pinned_successor_chain(ref, parent, by_code)
        if (not chain and parent.get("state") == "retired" and (parent.get("mergedIntoId")
                or store._MERGED_CHECKLIST_RE.fullmatch((parent.get("reason") or "").strip()))):
            return True
        if any(not hop.get("shared") for hop in chain):
            return True
        # The live graph can replace a pin with a final checklist. Keep the
        # raw edge as well so a private intermediate hop cannot disappear.
        for row in chain or (parent,):
            pending.extend(row.get("refs", ()))
            pending.extend(row.get("effectiveRefs", ()))
    return False


def _checklist_links(db, project, revision):
    """Send the retirement pointer and only the public, reciprocal source IDs."""
    links = {}
    if revision["state"] == "retired" and revision.get("mergedIntoId"):
        links["mergedIntoId"] = revision["mergedIntoId"]
    if "模块检查单" in revision["tags"]:
        sources = [key for key in revision.get("compactedIds", ())
                   if (old := _shared_head(db, project, key)) and old["state"] == "retired"
                   and old.get("mergedIntoId") == revision["id"]]
        if sources:
            links["compactedIds"] = sources
    return links


def _projected_provenance_map(db, project, core=None):
    live_heads = store._heads(db, project, full=True)
    live_pins = store._dependency_history(db, project, live_heads)
    extra_origins = (
        {cid: core._origin_pins(c, project) for cid, c in live_heads.items()}
        if core is not None and hasattr(core, "_origin_pins") else None
    )
    store._mark_private_provenance(
        live_heads, live_pins, store.checklist_index(live_heads.values()),
        store._intrinsic_private, extra_origins,
    )
    return {cid: c.get("provenanceTags", ()) for cid, c in live_heads.items()}, live_pins


def _card_payload(db, project, revision, *, pmic_only=False, approved_explicit=(), derived_provenance=None):
    """The publisher has already verified that every raw pin is shared."""
    payload = {k: revision[k] for k in _CARD_FIELDS | {"state", "id", "rev", "code", "reason", "at"}}
    payload["code"] = revision.get("remoteCode") or revision["code"]
    if derived_provenance is None:
        prov_map, live_pins = _projected_provenance_map(db, project)
        key = revision["id"]
        derived_provenance = (
            *prov_map.get(key, ()),
            *(live_pins.get((key, revision["rev"])) or {}).get("provenanceTags", ()),
        )
    own_prov = set(store._visibility_markers(revision.get("provenanceTags")))
    if own_prov or derived_provenance:
        covered_prov = set()
        if payload.get("refs"):
            for r_row in store._pinned_card_rows(db, project, payload["refs"]):
                r_card = store._card(r_row, project)
                covered_prov.update(store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags")))
        prov = [
            m for m in store._visibility_markers(own_prov, derived_provenance)
            if m != "NDA:仅本机" and (m in own_prov or m not in covered_prov)
        ]
        _need(len(prov) <= 512, "共享知识卡关联的工艺保密标记超过 512 项上限，请先拆分依据。")
        if prov:
            payload["provenanceTags"] = prov
    if pmic_only:
        payload.update(_checklist_links(db, project, revision))
        if approved_explicit:
            payload["explicitRefIds"] = store._explicit_ref_ids(approved_explicit, payload["refs"])
        if not revision.get("revalidatedRev") and (revision.get("origin") == "worker" or "autoRefs" in revision):
            auto_source = revision.get("autoRefs")
            rows_data = None
            if auto_source is None and payload["refs"]:
                first = revision.get("sharedFromRev", 1) if revision.get("peerReadOnly") else 1
                rows = db.execute(
                    "SELECT refs,details FROM card_revisions WHERE project_id=? AND id=? AND rev BETWEEN ? AND ? ORDER BY rev",
                    (project, revision["id"], first, revision["rev"]),
                ).fetchall()
                if len(rows) == revision["rev"] - first + 1:
                    rows_data = [(json.loads(r[0]), json.loads(r[1])) for r in rows]
                    auto_source = store._continuous_refs(
                        payload["refs"], (dict(refs=r_refs) for r_refs, _ in rows_data), len(rows_data))
            candidates = [r for r in (auto_source or ())
                          if r in payload["refs"] and r["id"] not in approved_explicit]
            if candidates and not revision.get("peerReadOnly"):
                # Resolve explicit textual citations in the original author's namespace across revisions
                # so peers whose local K-codes differ retain the dependency monotonically.
                heads = store._heads(db, project)
                texts = ["\n".join(revision.get(k, "") for k in ("title", "scope", "body"))]
                if rows_data:
                    texts.extend("\n".join(det.get(k, "") for k in ("title", "scope", "body"))
                                 for _, det in rows_data)
                combined_text = "\n".join(texts)
                filtered = []
                for ref in candidates:
                    local_code = heads.get(ref["id"], {}).get("code", "")
                    if local_code and re.search(
                            rf"(?<![A-Za-z0-9_]){re.escape(local_code)}(?![A-Za-z0-9_])", combined_text):
                        continue
                    filtered.append(ref)
                candidates = filtered
            payload["autoRefs"] = store._refs(candidates)
    if core_export._private(payload["source"]) or revision.get("origin") == "worker" or revision.get("sourceKey"):
        payload["source"] = ""
    return payload


def _active_target(db, project, key, rev):
    target = _shared_head(db, project, store._identifier(key, "K"))
    _match(target and target["state"] == "active" and target["rev"] == store._revision(rev),
           "目标项目知识已更新、已撤回或尚未共享，请核对最新版本。")
    return target


_PMIC_SPEC_ONLY_KINDS = ("target", "question")
_PMIC_SPEC_KINDS = (*_PMIC_SPEC_ONLY_KINDS, "rule", "note")
_PMIC_KNOWLEDGE_ONLY_KINDS = store._KINDS.difference(_PMIC_SPEC_KINDS)
_BASELINE_MARKERS = {"规格基线", "文档导入"}


def _is_pmic_spec_card(card):
    return card.get("kind") in _PMIC_SPEC_ONLY_KINDS or (
        card.get("kind") in ("rule", "note") and bool(_BASELINE_MARKERS.intersection(card.get("tags") or ()))
    )


def _check_pmic_merge_advice(result, candidate, cards, *, pmic_module=None):
    """Apply the same module boundary to local advice and shared proposal audits."""
    combined = result.get("combined")
    if not combined:
        return
    target = next(c for c in cards if c["id"] == combined["targetId"])
    if pmic_module in ("specs", "memory"):
        want_spec = pmic_module == "specs"
    else:
        want_spec = _is_pmic_spec_card(candidate) or result["suggestedKind"] in _PMIC_SPEC_ONLY_KINDS
    # A suggested reclassification must not hide an incompatible original kind.
    incoming = {candidate.get("kind"), result["suggestedKind"]}
    knowledge = _PMIC_KNOWLEDGE_ONLY_KINDS
    if (_is_pmic_spec_card(target) != want_spec
            or (target["kind"] in _PMIC_SPEC_ONLY_KINDS and incoming & knowledge)
            or (target["kind"] in knowledge and incoming.intersection(_PMIC_SPEC_ONLY_KINDS))):
        result.update(combined=None, verdict="needs_detail",
                      questions=["项目规格与工程经验需分开记录，请核对分类和适用范围。", *result["questions"]][:32])


def _card_fields(project, card):
    _need(type(card) is dict and set(card) <= _CARD_FIELDS, "项目知识提案字段无效。")
    # Use the same type, length, pin and control-character checks as a local capture.
    values = dict(kind="note", title="", scope="", source="", tags=[], refs=[], pinned=False)
    values.update(card)
    checked, _, _ = store._prepare(dict(values, action="capture", state="active", projectId=project,
                                        requestId=uuid.uuid4().hex), False)
    if not checked["title"]:
        checked["title"] = checked["body"].strip().splitlines()[0][:160]
    return {k: checked[k] for k in _CARD_FIELDS}


def _append_card_revision(db, project, old, fields, state, reason, stamp, **metadata):
    """Append an authorized revision without changing the existing local card identity."""
    key, rev = old["id"], old["rev"] + 1
    details = {k: v for k, v in fields.items() if k != "refs"}
    details.update(code=old["code"], at=stamp, reason=reason, sourceKey=old.get("sourceKey", ""),
                   origin=old.get("origin", "human"), **metadata)
    if hasattr(store, "_inherit_card_provenance"):
        store._inherit_card_provenance(old, details, fields["refs"])
    db.execute("INSERT INTO card_revisions VALUES(?,?,?,?,?,?)",
               (project, key, rev, state, _dump(fields["refs"]), _dump(details)))
    db.execute("UPDATE card_heads SET rev=? WHERE project_id=? AND id=?", (rev, project, key))
    return key, rev, old["code"]


def _proposal(db, project, key):
    store._identifier(key, "KPR")
    row = db.execute("SELECT data FROM collab_card_proposals WHERE project=? AND id=?", (project, key)).fetchone()
    return json.loads(row[0]) if row else None


def _open_proposal(db, project, key, *, expected_last_event_id=None):
    proposal = _proposal(db, project, key)
    if expected_last_event_id not in (None, ""):
        _match(proposal and proposal["lastEventId"] == expected_last_event_id,
               "该知识提案已有新补充或状态更新，请刷新核对最新版。")
    _match(proposal and proposal["state"] in ("needs_detail", "pending"), "项目知识提案不存在或已经处理。")
    return proposal


def _save_proposal(db, project, proposal):
    db.execute(
        """INSERT INTO collab_card_proposals VALUES(?,?,?)
           ON CONFLICT(project,id) DO UPDATE SET data=excluded.data""",
        (project, proposal["id"], _dump(proposal)),
    )


def _undo_proposal(db, project, key):
    """Restore the last host-confirmed state before applying a competing decision or an echo."""
    proposal = _proposal(db, project, key)
    if proposal and "_confirmed" in proposal:
        if proposal["_confirmed"]:
            _save_proposal(db, project, proposal["_confirmed"])
        else:
            db.execute("DELETE FROM collab_card_proposals WHERE project=? AND id=?", (project, key))


def _enqueue(db, project, event, parent_id=None, queue_position=None):
    db.execute(
        "INSERT INTO collab_outbox(rowid,project,event_id,body,state) VALUES(?,?,?,?,'pending')",
        (queue_position, project, event["eventId"], _dump(event)),
    )
    if parent_id:
        db.execute("INSERT INTO collab_auto_publications VALUES(?,?,?)", (project, event["eventId"], parent_id))


def _outgoing_packet(db, project, event):
    """An architect's approval has two log entries but one authenticated, atomic push."""
    if event["kind"] == "card.published":
        decision = db.execute(
            """UPDATE collab_outbox SET attempted=1 WHERE project=? AND state='pending'
               AND event_id IN (SELECT parent_id FROM collab_auto_publications WHERE project=? AND event_id=?)
               AND json_extract(body,'$.kind')='card.decided'
               AND json_extract(body,'$.payload.resolvedCardId')=?
               AND json_extract(body,'$.payload.resolvedRev')=? RETURNING body""",
            (project, project, event["eventId"], event["payload"]["id"], event["payload"]["rev"]),
        ).fetchone()
        if decision:
            return dict(publication=event, decision=json.loads(decision[0]))
    return event


def _uploader(roster, member, proposal):
    if member["memberId"] == proposal["fromMemberId"]:
        return True
    domain = proposal["fromDomain"]
    holder = next((m for m in roster.values() if domain in m["domains"]), None)
    return holder == member if holder else member["isHost"]


def _fallback_audit(candidate, cards):
    """Older intake ranks overlap, but can omit a short numeric rule from its top five."""
    body = candidate["body"]
    scope = candidate.get("scope", "")
    if scope:
        def different_scope(card):
            other = card["scope"] or card["body"]
            if scope == other:
                return False
            for group in core_intake._REGIME:
                new = {s for s in group if s in scope}
                old = {s for s in group if s in other}
                if new and old and new.isdisjoint(old):
                    return True
            return len(scope) >= 6 and scope not in other and re.search(r"仅限|仅适用|只适用|条件下|例外", scope)
        cards = [c for c in cards if not different_scope(c)]
    suggestion = core_intake.suggest(body, cards)
    hits = {hit["id"]: hit for hit in suggestion["related"]}
    def metrics(text):
        values = core_intake._conditions(text)
        for label, number, unit in re.findall(
            r"(vref|纹波|过冲|相位裕度|限流)\s*(?:目标|阈值|峰值)?\s*(?:为|=|:|≤|不超过)?\s*"
            r"([0-9]{1,10}(?:\.[0-9]{1,10})?)\s*(mv|v|ma|a|°|%)", text
        ):
            values[label, unit] = float(number)
        return values

    points = metrics(core_intake._normal(body))
    clean = core_intake._compact(core_intake._normal(body))
    related, conflicts = [], []
    for c in cards:
        hit = hits.get(c["id"])
        old = core_intake._compact(core_intake._normal(c["body"]))
        other = metrics(old) if points else {}
        if any(points[k] != other[k] for k in points.keys() & other.keys()):
            hit = dict(id=c["id"], title=c["title"], why="同一参数的数值不同")
        elif clean == old:
            hit = dict(id=c["id"], title=c["title"], why="正文疑似重复")
        if hit:
            item = dict(hit, code=c["code"])
            related.append(item)
            if "数值不同" in item["why"] or "相反" in item["why"]:
                conflicts.append(item)
    questions = [f'{c["code"]} 与本条表述不一致，请说明对应的工况、适用边界和核实依据。' for c in conflicts]
    if suggestion["kind"] == "question" or candidate.get("kind") == "question" or core_intake._QUESTION.search(body):
        questions.append("请补充已确认的结论、条件和证据。")
    verdict = "duplicate" if any("疑似重复" in c["why"] for c in related) else "clear"
    if questions:
        verdict = "conflict" if conflicts else "needs_detail"
    return dict(verdict=verdict, related=related, conflicts=conflicts, questions=questions, summary=suggestion["warning"])


def _batches(cursor):
    # Demand sketches may be several MiB each.
    while batch := cursor.fetchmany(8):
        yield from batch


def _require_free_revision(db, project, key, rev):
    # A queued approval owns its exact revision before the local head advances.
    # Older optimistic revisions by the same author may still drain in order.
    _match(not db.execute(
        """SELECT 1 FROM collab_outbox WHERE project=? AND state IN ('pending','sent')
           AND json_extract(body,'$.kind')='card.published' AND json_extract(body,'$.payload.id')=?
           AND json_extract(body,'$.payload.rev')>=?""", (project, key, rev),
    ).fetchone(), "该共享卡已有修订等待主机确认，请同步后再试。")


def _prepare_card_retry(db, project, key):
    """Keep logged or in-flight revisions and release rejected attempts in this transaction."""
    card = """project=? AND json_extract(body,'$.kind')='card.published'
                        AND json_extract(body,'$.payload.id')=?"""
    params = (project, key)
    # Keep both the exact wire body and its position relative to dependent revisions.
    resumed = db.execute(
        f"UPDATE collab_outbox SET state='pending' WHERE {card} AND state='blocked' AND attempted=1", params
    ).rowcount
    published = {
        row[0] for row in db.execute(
            f"SELECT json_extract(body,'$.payload.rev') FROM collab_events WHERE {card}", params,
        )
    }
    last_pending = 0
    for number, state in db.execute(
        f"""SELECT json_extract(body,'$.payload.rev'),state FROM collab_outbox
            WHERE {card} AND state IN ('pending','sent')""",
        params,
    ):
        published.add(number)
        if state == "pending":
            last_pending = max(last_pending, number)
    # Push consumes rowid order. If r3 is still pending, retry rejected r2 in
    # its original position without changing r3's identity or moving other cards.
    positions = {}
    for number, position in db.execute(
        f"""DELETE FROM collab_outbox WHERE {card} AND state='blocked' AND attempted=0
            RETURNING json_extract(body,'$.payload.rev'),rowid""",
        params,
    ):
        if number < last_pending:
            positions[number] = position
    return published, positions, resumed


class _PublishedMaterials:
    """The drawing pins visible at a particular point in the host log."""

    def __init__(self, fallback=None):
        self.items = {}
        self.majors = {}
        self.fallback = fallback

    def publish(self, event):
        data = event["payload"]
        item = {k: data[k] for k in ("id", "rev", "sha", "major", "domain", "state", "shared")}
        item.update(subject=data["material"]["subject"], ownerId=event["memberId"])
        self.items[item["id"]] = item
        name = core_demand._subject(item["subject"])
        self.majors[name] = max(self.majors.get(name, 0), item["major"])

    def detail(self, project, key):
        item = self.items.get(key)
        if not item and self.fallback is not None:
            return self.fallback.detail(project, key)
        _match(item, "当前项目没有这份交接材料。")
        return dict(item, isCurrent=item["major"] == self.majors[core_demand._subject(item["subject"])])


_DEMAND_PINS = ("targetMaterial", "sourceMaterial", "resolvedMaterial")


def _check_demand_pins(db, project, data, *, allow_queued):
    for field in _DEMAND_PINS:
        pin = data.get(field)
        if pin is not None:
            _match(
                isinstance(pin, dict) and _material_committed(db, project, pin.get("id"), allow_queued=allow_queued),
                "请先完成发起图纸的团队交接。" if field == "sourceMaterial" else "请先完成目标图纸的团队交接。",
            )


def _demand_conflicted(data, quarantined):
    _need(type(data) is dict, "需求事件无效。")
    return data["id"] in quarantined or any(
        isinstance(data.get(field), dict) and data[field].get("id") in quarantined for field in _DEMAND_PINS
    )


def _match_version(item, rev, sha, message):
    _match(
        (rev is None or (type(rev) is int and item["rev"] == rev)) and (sha is None or item["sha"] == sha),
        message,
    )


@contextmanager
def _bundle_item(db, savepoint):
    # A rejected card can already have inserted its collab_cards row. Keep neither
    # that row nor any of its events, but do not mask an actual storage failure.
    db.execute(f"SAVEPOINT {savepoint}")
    try:
        yield
    except (store.StorageError, design_gate.StorageError):
        raise
    except (ValueError, KeyError):
        db.execute(f"ROLLBACK TO {savepoint}")
    finally:
        db.execute(f"RELEASE {savepoint}")


def _backoff(wake, delay):
    wake.wait(min(15, delay * random.uniform(0.95, 1.05)))
    return min(15, 2 * delay)


class _Runtime:
    def __init__(self, room):
        self.project = room["project"]
        self.room = room["room"]
        self.is_host = room["member"] == room["host"]
        self.server = None
        self.invite = None
        self.stop = threading.Event()
        self.kick = threading.Event()
        self.wake = {lane: threading.Event() for lane in ("push", "poll")}
        self._finish_lock = threading.Lock()
        self._finished = False
        self.poll_nonces = peer.Nonces()
        self._poll_store = None
        self.threads = []
        self.clients = []
        self.seen = {}
        self.online = False
        self.tick = secrets.token_hex(12)
        self.connection_issue = ""
        self.recovery_issue = ""
        self.architecture_pending = False
        self.unmark_issue = ""

    @property
    def issue(self):
        return self.connection_issue or self.recovery_issue or self.unmark_issue

    def fail_invite(self):
        self.invite["failed"] += 1
        if self.invite["failed"] >= 5:
            self.invite = None

    def start(self, target, *args):
        worker = threading.Thread(target=target, args=args, daemon=True, name="aw-collab-" + target.__name__)
        worker.start()
        self.threads.append(worker)

    def notify_workers(self):
        self.kick.set()
        for event in self.wake.values():
            event.set()

    def interrupt(self):
        self.stop.set()
        self.notify_workers()
        self.invite = None
        for client in self.clients:
            client.close()

    def restore_poll_nonces(self, storage):
        # Read-only polls need no per-request write. Keep the remaining replay
        # window across a graceful pause or restart without filling the push ledger.
        self._poll_store = storage
        now = int(time.time())
        with storage._open() as db:
            for nonce, until in db.execute(
                "SELECT nonce,until FROM collab_poll_nonces WHERE room=? AND until>=? ORDER BY until",
                (self.room, now),
            ):
                self.poll_nonces(nonce, until - 120, now)

    def finish(self):
        # Pause, resume and shutdown can all wait for the same listener.
        with self._finish_lock:
            if self._finished:
                return
            for worker in self.threads:
                worker.join(8)
            if any(worker.is_alive() for worker in self.threads):
                raise store.StorageError("协同线程尚未退出，请稍后重试。")
            if self.server:
                self.server.server_close()
            if self._poll_store and self.poll_nonces.seen:
                now = int(time.time())
                with self._poll_store._open(write=True) as db:
                    db.execute("DELETE FROM collab_poll_nonces WHERE room=? OR until<?", (self.room, now))
                    db.executemany("INSERT INTO collab_poll_nonces VALUES(?,?,?)", (
                        (self.room, nonce, until) for nonce, until in self.poll_nonces.seen.items() if until >= now
                    ))
            self._finished = True


class Collaboration:
    def __init__(self, core, *, allow_loopback=False):
        self.core, self.store, self.gate = core, core.store, core.reviews.gate
        self.allow_loopback = allow_loopback is True
        self.keys = peer.Keyring(core.router)
        self.lock = core.desk.lock
        self.changed = threading.Condition(self.lock)
        self.rooms = {}
        self.unavailable_rooms = set()
        self._pending_joins = {}
        self._pairings = {}
        self._pair_clients = set()
        self.closed = False
        self.store.collab = self
        self._marking_member = ContextVar("marking_member", default=None)
        self.gate.identity = self._gate_identity
        if not self.store.db.is_file():
            return
        with self.store._open() as db:
            if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='collab_rooms'").fetchone():
                return
        # Upgrade existing V1.2 rooms before snapshots or either replication lane can run.
        with self.store._open(write=True) as db:
            _schema(db)
            saved = [_room(db, row[0]) for row in db.execute("SELECT project FROM collab_rooms")]
        with self.lock:
            for room in saved:
                self._start(room)

    def _start(self, room, runtime=None):
        project = room["project"]
        self.gate.wal = True
        previous = self.rooms.get(project)
        runtime = self.rooms[project] = runtime or _Runtime(room)
        try:
            self.unavailable_rooms.discard(project)
            if previous and not previous.stop.is_set():
                # A live endpoint swap runs inside the receipt transaction. Recovery
                # owns a separate writer and has already run for this same seat.
                runtime.recovery_issue = previous.recovery_issue
                runtime.unmark_issue = previous.unmark_issue
                runtime.architecture_pending = previous.architecture_pending
                self._start_workers(room, runtime)
                return
            member = room["roster"].get(room["member"])
            if not member or room["last_seq"] < room["initial_seq"]:
                self._clean_peer_materials(project)
            if not member and room["last_seq"] >= room["initial_seq"]:
                # A released copy stays read-only across restarts, even with the host offline.
                self._released(runtime)
                return
            if self.keys.keyring_error:
                # Preserve the room and seat checks, including on a cold start.
                runtime.interrupt()
                if runtime.server:
                    runtime.server.server_close()
                self._signal(project)
                return
            if not runtime.is_host and not self.keys.known(room["room"], room["member"]):
                # Also finish an interrupted initial replay: it can no longer fetch the remaining seats.
                self._released(runtime)
                runtime.connection_issue = "协同密钥已清理或缺失，本机副本已转为只读，可归档旧副本后重新配对。"
                return
            if member and room["last_seq"] >= room["initial_seq"]:
                self.gate.bind_existing(project, member)
                self._recover_publications(project)
            if runtime.is_host:
                runtime.restore_poll_nonces(self.store)
            elif member and room["last_seq"] >= room["initial_seq"]:
                # Recover a shutdown between committing the cursor and seeding the local copy.
                self._seed_architecture(runtime)
            self._start_workers(room, runtime)
        except BaseException:
            self.rooms.pop(project, None)
            self.unavailable_rooms.add(project)
            runtime.interrupt()
            # A host can have a bound socket before the first worker even starts.
            if runtime.server:
                runtime.server.server_close()
            raise

    def _start_workers(self, room, runtime):
        if runtime.is_host:
            runtime.start(self._listen, runtime, room)
        else:
            for lane in ("poll", "push"):
                runtime.start(self._replicate, runtime, room, lane)
        self._signal(room["project"])

    def _bind(self, rt, ip, port):
        def accept(room, member, path, packet):
            return self._receive(rt.project, room, member, path, packet, runtime=rt)

        return peer.PeerServer(ip, port, accept, allow_loopback=self.allow_loopback)

    def _listen(self, rt, room):
        while not rt.stop.is_set():
            try:
                if not rt.server:
                    server = self._bind(rt, room["ip"], room["port"])
                    with self.lock:
                        if rt.stop.is_set():
                            server.server_close()
                            return
                        rt.server = server
                with self.lock:
                    if rt.stop.is_set():
                        return
                    rt.online, rt.connection_issue = True, ""
                    self._signal(rt.project)
                rt.server.timeout = 0.05
                while not rt.stop.is_set():
                    rt.server.handle_request()
                return
            except (OSError, ValueError):
                with self.lock:
                    rt.connection_issue = "协同监听未就绪，将自动重试。请检查内网地址或端口。"
                    self._signal(rt.project)
                rt.kick.wait(3)
                rt.kick.clear()

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self._pending_joins.clear()
            for client in self._pair_clients:
                client.close()
            rooms = list(self.rooms.values())
            for rt in rooms:
                try:
                    rt.interrupt()
                except Exception:
                    # Still attempt finish() for this room and all others.
                    continue
            self.changed.notify_all()
        for rt in rooms:
            try:
                rt.finish()
            except Exception:
                continue

    def project_delete_blockers(self, pid) -> list[str]:
        store._identifier(pid, "P")
        with self.lock:
            if pid in self._pairings.values():
                return ["本项目正在配对，请完成团队席位核对后再结项。"]
            snap = self.snapshot(pid)
            if not snap.get("enabled"):
                return []
            members = snap.get("members", [])
            host = snap["isHost"]
            blockers = []
            # Pausing the listener or losing connectivity does not release a seat.
            if host and len(members) > 1:
                blockers.append("团队房间内仍有其他在席成员，请先等待同事退出或完成交接后再结项删除。")
            if not host and (snap.get("catchingUp") or not snap.get("memberId") or
                             any(m.get("memberId") == snap["memberId"] for m in members)):
                blockers.append("当前项目仍在团队协同房间中，请先在「团队」页退出团队并交回职责，再结项归档本机副本。")
            if snap.get("pending") and not (host and len(members) <= 1):
                blockers.append("仍有协同事件尚未发出，请先同步或暂停协同并核对交接状态。")
            return blockers

    def prune_orphan_keys(self):
        # A detached or paused room still owns its keys until SQLite commits the deletion.
        with self.lock, self.store._open() as db:
            if not _has_room_table(db):
                return
            rooms = {row[0] for row in db.execute("SELECT room FROM collab_rooms")}
            rooms.update(self._pairings)
            with self.keys.lock:
                for name in tuple(self.keys._keys()):
                    room, _, member = name.partition("/")
                    if room not in rooms and peer.ROOM.fullmatch(room) and peer.MEMBER.fullmatch(member):
                        self.keys.put(room, member, None)

    def detach_deleted_project(self, pid):
        with self.lock:
            blockers = self.project_delete_blockers(pid)
            if blockers:
                raise store.Conflict(" ".join(blockers))
            rt = self.rooms.pop(pid, None)
            if rt is None:
                return None
            was_paused = rt.stop.is_set()
            rt.interrupt()
            self.changed.notify_all()
        try:
            rt.finish()
        except BaseException:
            with self.lock:
                # Keep seat checks in force if the listener could not be closed.
                self.rooms.setdefault(pid, rt)
            raise
        return was_paused

    def resume_project(self, pid, was_paused):
        """Recover a detached room only if the archive transaction did not commit."""
        with self.lock:
            if was_paused is None or self.closed or pid in self.rooms:
                return
            # If restoring the saved seat fails, never grant unbound local writes.
            self.unavailable_rooms.add(pid)
            with self.store._open() as db:
                if not db.execute("SELECT 1 FROM collab_rooms WHERE project=?", (pid,)).fetchone():
                    self.unavailable_rooms.discard(pid)
                    return
                room = _room(db, pid)
            if was_paused:
                rt = self.rooms[pid] = _Runtime(room)
                rt.interrupt()
                self._signal(pid)
                self.unavailable_rooms.discard(pid)
            else:
                self._start(room)

    def _signal(self, project):
        with self.changed:
            rt = self.rooms.get(project)
            if rt:
                rt.tick = secrets.token_hex(12)
            self.changed.notify_all()

    def wait(self, project, tick):
        with self.changed:
            rt = self.rooms.get(project)
            _need(rt and type(tick) is str, "当前项目未开启协同。")
            self.changed.wait_for(lambda: self.closed or rt.tick != tick or self.rooms.get(project) is not rt, 15)
            return dict(changed=rt.tick != tick or self.rooms.get(project) is not rt)

    def _gate_identity(self, project):
        # A bundled publication precedes the seat transfer in the committed log.
        # Only the mark on this call stack uses the publisher's pre-transfer seat.
        member = self._marking_member.get()
        if member and member["projectId"] == project:
            return member
        return self.identity(project)

    def identity(self, project):
        if project not in self.rooms:
            return None
        with self.store._open() as db:
            room = _room(db, project)
            entry = room["roster"].get(room["member"])
            if not entry or room["last_seq"] < room["initial_seq"]:
                return dict(domains=[], memberId=room["member"], name="")
            owners = {d: m["name"] for m in room["roster"].values() for d in m["domains"]}
            return dict(entry, owners=owners)

    def is_catching_up(self, project_id) -> bool:
        # Replay progress lives in SQLite even while the runtime is detached.
        with self.lock, self.store._open() as db:
            return _has_room_table(db) and db.execute(
                "SELECT 1 FROM collab_rooms WHERE project=? AND last_seq < initial_seq",
                (project_id,),
            ).fetchone() is not None

    def is_removed_member(self, project_id) -> bool:
        # A late join may not have replayed its own seat yet.
        with self.lock, self.store._open() as db:
            if not _has_room_table(db):
                return False
            row = db.execute(
                "SELECT member,roster FROM collab_rooms WHERE project=? AND last_seq>=initial_seq",
                (project_id,),
            ).fetchone()
            return bool(row and row["member"] not in json.loads(row["roster"]))

    def removed_member_projects(self, db=None) -> set[str]:
        """Read the same completed-replay seats as is_removed_member in one snapshot."""
        if db is None:
            return set()
        try:
            return {row[0] for row in db.execute(
                """SELECT project FROM collab_rooms AS r WHERE last_seq>=initial_seq
                   AND NOT EXISTS (SELECT 1 FROM json_each(r.roster) WHERE key=r.member)"""
            )}
        except sqlite3.OperationalError as exc:
            if str(exc) == "no such table: collab_rooms":
                return set()
            raise

    def approver_identity(self, project):
        me = self.identity(project)
        return me["name"] if can_approve_knowledge(me) else ""

    def can_edit_shared_card(self, project, card):
        return bool(project in self.rooms and card and card.get("shared")
                    and card.get("library", "project") == "project" and self.approver_identity(project))

    def check_assignment(self, project, key):
        """Check again at dispatch, since a seat can change after a browser preview."""
        with self.lock:
            _match(project in self.rooms, "需求不属于当前协同项目。")
            with self.store._open() as db:
                member = _me(_room(db, project))
                ticket = core_demand.get(db, project, key)
                _match(
                    ticket["state"] == "accepted" and ticket["toDomain"] in member["domains"],
                    "需求状态或职责席位已变化，请由当前接单人重新核对。",
                )

    def snapshot(self, project):
        rt = self.rooms.get(project)
        error = self.keys.keyring_error
        if not rt:
            return dict(enabled=False, domains=DOMAINS, history=[], cardProposals=[], sharedArchitecture=None,
                        **(dict(keyringError=error, issue=error) if error else {}))
        with self.store._open() as db:
            room = _room(db, project)
            history = _membership_history(db, project, room["host"])
            shared_architecture = _shared_architecture(db, project)
            queue = dict(
                db.execute(
                    "SELECT state,count(*) FROM collab_outbox WHERE project=? GROUP BY state", (project,)
                )
            )
            # Keep large sketch bodies out of the polling response and the Python heap.
            demands = []
            for body, geometry_type in db.execute(
                """SELECT json_remove(data,'$.proposalSketch.geometry'),
                          json_type(data,'$.proposalSketch.geometry')
                   FROM collab_demands WHERE project=?""", (project,)
            ):
                demand = json.loads(body)
                sketch = demand.get("proposalSketch")
                if isinstance(sketch, dict):
                    sketch["hasGeometry"] = geometry_type not in (None, "null")
                demands.append(demand)
            takeovers = [
                json.loads(row[0])
                for row in db.execute("SELECT data FROM collab_takeovers WHERE project=?", (project,))
            ]
            takeovers.sort(key=lambda t: (t["updatedAt"], t["id"]), reverse=True)
            proposals = [
                json.loads(row[0]) for row in db.execute(
                    """SELECT json_remove(data,'$._confirmed') FROM collab_card_proposals WHERE project=?
                       ORDER BY json_extract(data,'$.state') IN ('needs_detail','pending') DESC,
                                json_extract(data,'$.updatedAt') DESC,id DESC""", (project,)
                )
            ]
            conflicts = [
                r[0]
                for r in db.execute("SELECT seq FROM collab_conflicts WHERE project=? ORDER BY seq", (project,))
            ]
            demands.sort(key=lambda d: (d["updatedAt"], d["id"]), reverse=True)
        online = rt.online and not rt.stop.is_set() and not error
        members = []
        for key, entry in room["roster"].items():
            live = key == room["member"] or (
                online and (key == room["host"] or time.monotonic() - rt.seen.get(key, -100) <= 32)
            )
            members.append(
                dict(
                    memberId=key,
                    name=entry["name"],
                    domains=entry["domains"],
                    isHost=entry["isHost"],
                    online=live,
                )
            )
        return dict(
            enabled=True,
            tick=rt.tick,
            online=online,
            paused=rt.stop.is_set(),
            ip=room["ip"],
            port=room["port"],
            memberId=room["member"],
            isHost=rt.is_host,
            members=members,
            history=history,
            domains=DOMAINS,
            occupied={
                domain: dict(memberId=key, name=member["name"])
                for key, member in room["roster"].items() for domain in member["domains"]
            },
            takeovers=takeovers,
            cardProposals=proposals,
            sharedArchitecture=shared_architecture,
            lastSeq=room["last_seq"],
            pending=queue.get("pending", 0),
            blocked=queue.get("blocked", 0),
            conflicts=conflicts,
            issue=error or rt.issue,
            keyringError=error,
            catchingUp=room["last_seq"] < room["initial_seq"],
            demands=demands,
        )

    def demand_sketch(self, project, demand_id):
        with self.store._open() as db:
            _match(db is not None and project in self.rooms, "请先在本项目开启内网协同。")
            demand = core_demand.get(db, project, demand_id)
        sketch = demand.get("proposalSketch")
        _match(type(sketch) is dict, "该需求单未附带推演示意稿。")
        author = demand.get("sketchAuthor", {})
        detail = dict(
            id=sketch["id"], projectId=project, demandId=demand["id"], demandCode=demand["code"],
            subject=sketch["subject"], subjectKey=core_demand._subject(sketch["subject"]),
            domain=sketch["domain"], ownerName=author.get("name", demand["fromName"]),
            fromDomain=author.get("domain", demand["fromDomain"]), title=sketch["title"], summary=sketch["summary"],
            parameters=sketch["parameters"], changes=sketch["changes"], checks=sketch.get("checks", []), feedback=[],
            geometry=sketch["geometry"], hasGeometry=sketch["geometry"] is not None,
            rev=1, major=0, sha=hashlib.sha256(peer.wire(sketch)).hexdigest(),
            state="sketch", origin="peer", sandbox=True,
        )
        if sketch.get("baseHash"):
            detail["baseHash"] = sketch["baseHash"]
        return detail

    def _protect(self, data):
        self.keys.require_available()
        self.core.router.protect(data)
        _need(not self.contains_key(data), "协同内容疑似含配对信息或凭据，请先脱敏。")
        _public(data)

    def contains_key(self, value):
        raw = value if isinstance(value, bytes) else peer.wire(value)
        if re.search(rb"AW12@[0-9.]+:\d+/R-[0-9a-f]{32}/[0-9a-f]{32}", raw, re.I):
            return True
        return self.keys.contains_key(raw, allow_unreadable=True)

    def _clear_corrupt_keys(self, d):
        _need(d.get("confirmed") is True, "请先确认清理损坏的协同密钥库，清理后需重新配对。")
        with self.lock:
            _match(not self._pairings, "正在配对，请稍后重试。")
            if not self.keys.clear_corrupt():
                return dict(ok=True, cleared=False)
            # Never keep using a key held by a previously connected client.
            self._pending_joins.clear()
            rooms = list(self.rooms.values())
            for rt in rooms:
                rt.interrupt()
            for rt in rooms:
                if rt.is_host:
                    # Hosts have no self key. They can still release the old seats locally while paused.
                    rt.connection_issue = "损坏的协同密钥库已清理，请先释放旧成员席位，再归档或恢复监听并重新配对。"
                    self._signal(rt.project)
                else:
                    self._released(rt)
                    rt.connection_issue = "损坏的协同密钥库已清理，本机副本已转为只读，可归档旧副本后重新配对。"
        for rt in rooms:
            rt.finish()
        return dict(ok=True, cleared=True)

    def _host(self, d):
        self.keys.require_available()
        project, ip, port = d["projectId"], d["ip"], d.get("port", 0)
        _need(type(d.get("autoShareCards", False)) is bool, "是否自动共享项目知识应为布尔值。")
        share_arch = d.get("shareArchitecture", bool(d.get("autoShareCards", False)))
        _need(type(share_arch) is bool, "是否共享项目架构应为布尔值。")
        _match(project not in self.rooms, "本项目已在协同房间内。")
        _match(project not in self._pairings.values(), "本项目正在配对，请稍候。")
        # Reject placeholders before binding, then recheck in the publication transaction.
        with self.store._open() as db:
            _host_project(db, project)
        key, room = "M-" + uuid.uuid4().hex, "R-" + uuid.uuid4().hex
        member = _member(key, d["name"], d["domains"], project, True)
        runtime = _Runtime(dict(project=project, room=room, member=key, host=key))
        try:
            server = runtime.server = self._bind(runtime, ip, port)
        except OSError:
            raise ValueError("无法监听所选内网地址，请核对本机网卡和端口占用。") from None
        try:
            with self.store._open(write=True) as db:
                self._protect(_host_project(db, project))
                _schema(db)
                _insert_room(db, project, room, key, key, ip, server.server_port, {key: member})
                self._seat_event(db, project, {key: member})
                if d.get("autoShareCards"):
                    self._auto_share_cards(db, project)
                if share_arch:
                    with _bundle_item(db, "aw_bundle_architecture"):
                        self._publish_architecture(db, project, member)
                saved = _room(db, project)
        except BaseException:
            server.server_close()
            raise
        self._start(saved, runtime)
        return dict(ok=True, projectId=project, memberId=key, port=server.server_port)

    def _publish_architecture(self, db, project, member, rev=None):
        _match(can_approve_knowledge(member), "只有主机或系统与架构负责人可发布团队架构。")
        if rev is None:
            rev = db.execute("SELECT max(rev) FROM project_architectures WHERE project_id=?", (project,)).fetchone()[0]
            _match(rev, "请先保存本机项目架构。")
        local = store._architecture(db, project, store._revision(rev))
        data = {k: local[k] for k in _ARCH_FIELDS}
        data.update(authorName=member["name"], at=_now())
        payload = dict(data, domain="architecture")
        assist = getattr(self.core, "pmic_assist", None)
        if assist:
            _, codes = self.core._project_pdk_guard(project)
            versions = store._architecture_versions(db, project, include_refs=True)
            restricted = self.core._restricted_arch_revs(self.core.store.view(project), versions, codes)
            _need(rev not in restricted,
                  "本版项目架构引用仅限本机或不可用的依据，禁止发布。")
        _check_architecture(payload, member, data["at"], binding=assist and assist.get_binding(project),
                            extra_paths=self.core._project_arch_paths(project) if assist else (),
                            env=assist and assist.get_env(),
                            pmic_only=bool(getattr(self.core, "pmic_only", False)), protect=self._protect)
        self._emit(db, project, "architecture.published", payload)
        return dict(ok=True, sharedArchitecture=data)

    def _seed_architecture(self, rt):
        # save_architecture owns its own writer. Keep the desk lock and call it only after
        # the event transaction commits, and after the whole initial history has replayed.
        project = rt.project
        rt.architecture_pending = True
        with self.store._open() as db:
            data = _shared_architecture(db, project)
        if data and not self.store.list_architectures(project):
            self.store.save_architecture(
                project, data["title"], data["markdown"], data["topology"], status="needs_verify",
                open_risks=data["openRisks"], reason="团队同步 · 来自 " + data["authorName"], request_id=uuid.uuid4().hex,
            )
        rt.architecture_pending = False

    def _rebind(self, d, cleanup):
        project = store._identifier(d.get("projectId"), "P")
        rid = store._request_id(d.get("requestId"))
        fingerprint = hashlib.sha256(peer.wire(d)).hexdigest()
        ip, port = d.get("ip"), d.get("port")
        with self.lock:
            _need(not self.closed, "工作台正在关闭。")
            self.core._ensure_open(project)
            self.keys.require_available()
            rt = self.rooms.get(project)
            if d["action"] == "collabRetarget":
                _match(rt and not rt.is_host and not self.is_removed_member(project),
                       "只有仍在团队中的非主机成员可更新主机地址。")
            else:
                _match(rt and rt.is_host, "只有协同主机可更换监听地址。")
            was_paused = rt.stop.is_set()
            replacement = None
            try:
                with self.store._open(write=True) as db:
                    prior = self.store._receipt(db, rid, fingerprint)
                    if prior:
                        return prior
                    room = _room(db, project)
                    replacement = _Runtime(room)
                    if not rt.is_host:
                        if "code" in d:
                            _need("ip" not in d and "port" not in d, "请只提交配对码或主机地址与端口。")
                            ip, port, room_id, _ = peer.parse_invite(d["code"], allow_loopback=self.allow_loopback)
                            _match(room_id == room["room"], "配对码与当前协同房间不符。")
                        else:
                            peer.endpoint(ip, port, allow_loopback=self.allow_loopback)
                    elif was_paused or (rt.server and (ip, port) == (room["ip"], room["port"])):
                        # A paused room must not even reserve a socket. Port zero
                        # keeps the last chosen port so peers have a usable address.
                        peer.endpoint(ip, port, allow_loopback=self.allow_loopback, bind=True)
                        _need(ip in peer.local_addresses(allow_loopback=self.allow_loopback),
                              "请选择本机当前可用的内网地址。")
                        if port == 0:
                            port = room["port"]
                            peer.endpoint(ip, port, allow_loopback=self.allow_loopback)
                        if not was_paused:
                            # The requested endpoint already owns the exclusive listener.
                            replacement = rt
                    else:
                        try:
                            replacement.server = self._bind(replacement, ip, port)
                        except OSError:
                            raise ValueError("无法监听所选内网地址，请核对本机网卡和端口占用。") from None
                        port = replacement.server.server_port
                    answer = dict(ok=True, ip=ip, port=port)
                    db.execute("UPDATE collab_rooms SET ip=?,port=? WHERE project=?", (ip, port, project))
                    db.execute("INSERT INTO requests VALUES(?,?,?)", (rid, fingerprint, _dump(answer)))
                    if was_paused:
                        replacement.stop.set()
                    elif replacement is not rt:
                        # Both replication lanes and the listener take the desk lock
                        # before doing work. Keep the old runtime live through COMMIT.
                        saved = dict(room, ip=ip, port=port)
                        self._start(saved, replacement)
                        _match(self.rooms.get(project) is replacement and not replacement.stop.is_set(),
                               "协同连接启动失败，请重试。")
            except BaseException:
                if replacement is not None and replacement is not rt:
                    self.rooms[project] = rt
                    self.unavailable_rooms.discard(project)
                    replacement.interrupt()
                    cleanup.callback(replacement.finish)
                raise
            if replacement is not rt:
                if rt.is_host and not was_paused:
                    # Transfer the live replay window and its sole persistence owner.
                    replacement.poll_nonces = rt.poll_nonces
                    replacement._poll_store, rt._poll_store = rt._poll_store, None
                self.rooms[project] = replacement
                rt.interrupt()
                self._signal(project)
                # Workers may need the desk lock to exit.
                cleanup.callback(rt.finish)
            return answer

    def _invite(self, project):
        def current_host():
            _need(not self.closed, "工作台正在关闭。")
            self.core._ensure_open(project)
            self.keys.require_available()
            rt = self.rooms.get(project)
            _match(rt and rt.is_host and not rt.stop.is_set() and rt.server, "请先开启本机协同监听。")
            return rt

        store._identifier(project, "P")
        with self.lock:
            rt = current_host()
            previous = rt.invite
        token = secrets.token_bytes(16)
        secret = peer.handshake(token, rt.room)
        with self.lock:
            _match(current_host() is rt and rt.invite is previous, "协同房间或配对码已更新，请重新核对。")
            rt.invite = dict(secret=secret, expires=time.monotonic() + _INVITE_SECONDS, failed=0, seen=peer.Nonces())
            # The clear invitation exists only in this response to an authenticated, explicit POST.
            return dict(ok=True, code=f"AW12@{rt.server.host}/{rt.room}/{token.hex()}", expiresIn=_INVITE_SECONDS)

    @contextmanager
    def _membership(self, room, member):
        # The DPAPI write precedes SQLite COMMIT. Remove only a key created
        # by this attempt so a retry can still use the same member identity.
        existed = self.keys.known(room, member)
        try:
            with self.store._open(write=True) as db:
                yield db
        except BaseException:
            if not existed and self.keys.known(room, member):
                self.keys.put(room, member, None)
            raise

    def _pair(self, rt, member, scope, packet):
        invitation = rt.invite
        _match(invitation and time.monotonic() < invitation["expires"], "配对码失效。")
        key = invitation["secret"]
        try:
            fields = peer.unseal(key, scope, packet, invitation["seen"])
        except (store.StorageError, model_router.VaultUnavailable, peer.KeyringUnavailable):
            raise
        except ValueError:
            rt.fail_invite()
            raise
        completed = invitation.get("completed")
        if completed:
            _match(completed[:2] == (member, fields), "配对码已使用。")
            return peer.seal(key, peer.reply_scope(scope, packet), completed[2])
        project = rt.project
        try:
            with self._membership(rt.room, member) as db:
                room = _room(db, project)
                roster = room["roster"]
                info = _project(db, project)
                self._protect(info)
                occupied = {d: m["name"] for m in roster.values() for d in m["domains"]}
                remaining = [k for k in DOMAINS if k not in occupied]
                if fields == {"op": "inspect"}:
                    result = dict(ok=True, name=info["name"], domains=remaining, occupied=occupied)
                else:
                    _need(
                        set(fields) - {"requestDomains"} == {"op", "name", "domains", "projectId"}
                        and fields["op"] == "join",
                        "配对信息不完整。",
                    )
                    _match(member not in roster and not self.keys.known(rt.room, member), "该成员编号已使用。")
                    roster[member] = _member(member, fields["name"], fields["domains"], fields["projectId"])
                    # A holder may have released a seat since inspection. Fail before
                    # consuming the invite or admitting a member with no viable request.
                    _check_join_domains(fields["domains"], fields.get("requestDomains", []), remaining, occupied)
                    _validate_roster(roster, room["host"])
                    secret = secrets.token_bytes(32)
                    self.keys.put(rt.room, member, secret)
                    self._seat_event(db, project, roster)
                    result = dict(
                        ok=True,
                        host=room["host"],
                        roster=roster,
                        secret=secret.hex(),
                        through=room["last_seq"] + 1,
                        project=info,
                    )
            if "secret" in result:
                invitation["completed"] = (member, dict(fields), result)
                rt.seen[member] = time.monotonic()
        except (store.StorageError, model_router.VaultUnavailable, peer.KeyringUnavailable):
            raise
        except (ValueError, TypeError, KeyError):
            rt.fail_invite()
            result = dict(ok=False, message="职责域已被认领或成员资料无效，请核对空缺席位。")
        return peer.seal(key, peer.reply_scope(scope, packet), result)

    def _join(self, d):
        def check_available():
            self.keys.require_available()
            _need(not self.closed, "工作台正在关闭。")

        inspect = d["action"] == "collabInspect"
        with self.lock:
            check_available()
        ip, port, room, token = peer.parse_invite(d.get("code"), allow_loopback=self.allow_loopback)
        secret = peer.handshake(token, room)
        with self.lock:
            check_available()
            _match(all(rt.room != room for rt in self.rooms.values()), "本机已经加入这个房间。")
            with self.store._open() as db:
                if _has_room_table(db):
                    _match(not db.execute("SELECT 1 FROM collab_rooms WHERE room=?", (room,)).fetchone(),
                           "本机已经加入这个房间。")
            pid = d.get("projectId")
            if pid:
                store._identifier(pid, "P")
            pending = None
            if not inspect:
                name = _text(d["name"], 40, "姓名", required=True)
                key = "M-" + hmac.digest(secret, b"member/" + (pid or name).encode("utf-8"), "sha256")[:16].hex()
                # Lost join receipts are retried with the same member and local project.
                now = time.monotonic()
                self._pending_joins = {k: v for k, v in self._pending_joins.items() if v[0] > now}
                pending = self._pending_joins.get(key)
                pid = pending[1] if pending else pid or "P-" + uuid.uuid4().hex
                _match(pid not in self.rooms, "此项目已经绑定其他房间。")
                domains, requested = d.get("domains", []), d.get("requestDomains", [])
                me = _member(key, name, domains, pid)
                note = _text(d.get("note", ""), 500, "接手说明")
                self._protect(note)
                if d.get("projectId"):
                    with self.store._open() as db:
                        _match(db is not None, "项目不存在，请先建立或选择项目。")
                        _project(db, pid)
            self.core._ensure_open(pid)
            _match(room not in self._pairings and (not pid or pid not in self._pairings.values()),
                   "本项目或房间正在配对，请稍候。")
            self._pairings[room] = pid

        def check_reservation():
            check_available()
            self.core._ensure_open(pid)
            _match(room in self._pairings and self._pairings[room] == pid and pid not in self.rooms,
                   "配对已失效，请重新核对。")

        def pair(member, **fields):
            with self.lock:
                check_reservation()
                client = peer.Client(ip, port, room, member, secret, allow_loopback=self.allow_loopback)
                self._pair_clients.add(client)
            try:
                return client.send(peer.PAIR, fields)
            finally:
                client.close()
                with self.lock:
                    self._pair_clients.discard(client)

        def check_project(db, project_name):
            if d.get("projectId"):
                _project(db, pid)
            _match(not db.execute(
                "SELECT 1 FROM projects WHERE name_key=? AND id NOT IN (?, ?)",
                (store._project_name_key(project_name), pid, store.PERSONAL_PROJECT_ID),
            ).fetchone(), "已有同名项目，请明确绑定本机已有项目。")

        try:
            info = pending[2] if pending else pair("M-" + uuid.uuid4().hex, op="inspect")
            with self.lock:
                check_reservation()
                _match(info.get("ok") is True, "未能核对房间信息。")
                project_name = _text(info["name"], 80, "项目名", required=True)
                occupied = info.get("occupied", {})
                _need(
                    type(info["domains"]) is list
                    and all(type(x) is str and x in DOMAINS for x in info["domains"])
                    and type(occupied) is dict
                    and not set(info["domains"]).intersection(occupied)
                    and all(k in DOMAINS and _text(v, 40, "姓名", required=True) for k, v in occupied.items()),
                    "席位无效。",
                )
                if inspect:
                    return dict(ok=True, name=project_name, domains=info["domains"], occupied=occupied)
                _check_join_domains(domains, requested, info["domains"], occupied)
                with self.store._open() as db:
                    if db is not None:
                        check_project(db, project_name)
                if not pending:
                    self._pending_joins[key] = (now + _INVITE_SECONDS, pid, info)
                fields = dict(op="join", name=me["name"], domains=domains, projectId=pid)
                if requested:
                    fields["requestDomains"] = requested

            result = pair(key, **fields)
            with self.lock:
                check_reservation()
                if result.get("ok") is not True:
                    self._pending_joins.pop(key, None)
                    raise store.Conflict("配对失败，请核对剩余职责域和一次性配对码。")
                host, roster = result["host"], result["roster"]
                _validate_roster(roster, host)
                _match(roster.get(key) == me and result["project"]["name"] == project_name, "入席回执与本机申请不一致。")
                self._protect(result["project"])
                with self._membership(room, key) as db:
                    _schema(db)
                    check_project(db, project_name)
                    self.keys.put(room, key, bytes.fromhex(result["secret"]))
                    self.store.receive_goal(db, pid, project_name, result["project"]["goal"], "加入团队，采用当前共同目标")
                    _insert_room(db, pid, room, key, host, ip, port, roster, store._revision(result["through"]))
                    saved = _room(db, pid)
                    for domain in requested:
                        self._emit(db, pid, "takeover.requested", _takeover_request(roster, me, domain, note))
                self._pending_joins.pop(key, None)
                self._start(saved)
                return dict(ok=True, projectId=pid, memberId=key)
        finally:
            with self.lock:
                self._pairings.pop(room, None)

    def _seat_event(self, db, project, roster):
        db.execute("UPDATE collab_rooms SET roster=? WHERE project=?", (_dump(roster), project))
        event = self._emit(db, project, "seats.changed", roster)
        _reconcile_takeovers(db, project, roster, event["at"])

    def _seat(self, db, room, me, d):
        _match(me["isHost"], "仅主机可以调整团队席位。")
        roster = room["roster"]
        key, op = d.get("memberId"), d.get("op")
        if op == "remove":
            _match(
                type(key) is str and key in roster and key != room["host"] and not roster[key]["domains"],
                "请先释放该成员负责的职责域，主机不可移除。",
            )
            del roster[key]
        else:
            domain = d.get("domain")
            _need(
                type(domain) is str and domain in DOMAINS and type(key) is str and key in roster
                and op in ("assign", "release"),
                "请核对席位和职责域。",
            )
            domains = roster[key]["domains"]
            if op == "assign":
                _match(not any(domain in x["domains"] for x in roster.values()), "请先释放已占用的职责域。")
                domains.append(domain)
            else:
                _match(domain in domains, "该成员不负责此职责域。")
                domains.remove(domain)
                if not domains:
                    _match(key != room["host"], "主机至少需要保留一个职责域。")
                    del roster[key]
        _validate_roster(roster, room["host"])
        self._seat_event(db, room["project"], roster)

    def _emit(self, db, project, kind, payload, event_id=None, *, queue_position=None, demand_gate=None,
              parent_id=None):
        room = _room(db, project)
        if room["member"] != room["host"]:
            # The exit must remain the last command in the durable queue. Earlier
            # publications and decisions still drain before it, even after restart.
            _match(not _pending_leave(db, project), "已申请退出团队，请等待主机确认。")
        event = dict(
            eventId=event_id or "E-" + uuid.uuid4().hex,
            kind=kind,
            memberId=room["member"],
            roomId=room["room"],
            at=payload["at"] if kind == "architecture.published" else _now(),
            payload=payload,
        )
        if kind in _GEOMETRY_EVENTS:
            _require_public_geometry(payload)
        if kind != "material.published":
            self._protect(payload)
            _need(len(peer.wire(event)) < peer.MAX_PACKET - 65536, "材料过大，请缩小后再共享。")
        if kind.startswith("demand."):
            core_demand.apply(db, project, room["roster"], demand_gate or self.gate, _me(room), event, live=True)
        elif kind.startswith("takeover.") or kind in _PROPOSAL_EVENTS:
            self._apply(db, room, event, room["member"])
        if room["member"] == room["host"]:
            _append(db, project, room["last_seq"] + 1, event)
        else:
            _enqueue(db, project, event, parent_id, queue_position)
            if not parent_id and kind.startswith("demand."):
                # A second request may reuse a still-queued automatic publication.
                for field in _DEMAND_PINS:
                    if payload.get(field):
                        _retain_material(db, project, _event_id(payload[field]["id"]), event["eventId"])
            if project in self.rooms:
                self.rooms[project].notify_workers()
        self._signal(project)
        return event

    def annotate_cards(self, db, project, heads):
        if project not in self.rooms:
            return
        for row in db.execute("SELECT id,domain,first_rev FROM collab_cards WHERE project=?", (project,)):
            heads[row["id"]].update(shared=True, domain=row["domain"], sharedFromRev=row["first_rev"])

    def annotate_history(self, db, project, card_id, past):
        if project not in self.rooms:
            return
        row = db.execute(
            "SELECT domain,first_rev FROM collab_cards WHERE project=? AND id=?", (project, card_id)
        ).fetchone()
        if row:
            for item in past:
                if item["rev"] >= row["first_rev"]:
                    item.update(shared=True, domain=row["domain"], sharedFromRev=row["first_rev"])

    def _check_refs(self, db, project, key, refs):
        for ref in store._refs(refs):
            parent = db.execute(
                """SELECT r.state FROM card_revisions r JOIN collab_cards s ON r.project_id=s.project AND r.id=s.id
                   WHERE r.project_id=? AND r.id=? AND r.rev=? AND r.rev>=s.first_rev""",
                (project, ref["id"], ref["rev"]),
            ).fetchone()
            _match(
                key != ref["id"] and parent and parent["state"] == "active",
                "请先共享所引用的上游依据卡。",
            )

    def _is_local_only_card(self, project_id, card):
        tags = card.get("tags") or ()
        if "NDA:仅本机" in tags:
            return True
        check = getattr(self.core, "is_local_only_card", None)
        if check is not None:
            return bool(check(project_id, card))
        # Older services expose the project and registry restrictions as PDK codes.
        guard = getattr(self.core, "_project_pdk_guard", None)
        return bool(guard and core_context.extract_pdk_codes(tags)
                    and core_context.is_local_only_card(card, guard(project_id)[1]))

    def _require_shareable_card(self, project_id, card):
        _need(not self._is_local_only_card(project_id, card), "仅本机保密工艺资料禁止共享到团队协同。")

    def _require_publication_provenance(self, db, pid, item, *, proposal=None):
        if item.get("state") != "active":
            return
        prov_map, live_pins = None, None

        def ensure_map():
            nonlocal prov_map, live_pins
            if prov_map is None:
                prov_map, live_pins = _projected_provenance_map(db, pid, self.core)

        indep_req, all_req = set(), set()
        if proposal is not None:
            p_indep = store._visibility_markers(proposal.get("provenanceTags"))
            indep_req.update(p_indep)
            all_req.update(p_indep)
            if pt_id := proposal.get("targetId"):
                ensure_map()
                retargeted = pt_id != item.get("id")
                if pt_head := _shared_head(db, pid, pt_id):
                    indep_req.update(store._visibility_markers(pt_head.get("provenanceTags")))
                    all_req.update(store._visibility_markers(
                        pt_head.get("tags") if retargeted else (), pt_head.get("provenanceTags")
                    ))
                all_req.update(store._visibility_markers(prov_map.get(pt_id, ())))
                if pt_rev := proposal.get("baseRev"):
                    all_req.update(
                        store._visibility_markers((live_pins.get((pt_id, pt_rev)) or {}).get("provenanceTags", ()))
                    )
            p_card = proposal.get("card") or {}
            all_req.update(store._visibility_markers(p_card.get("tags"), p_card.get("provenanceTags")))
            if p_refs := (p_card.get("refs") or ()):
                ensure_map()
                for ref in p_refs:
                    all_req.update(store._visibility_markers(prov_map.get(ref["id"], ())))
                    all_req.update(
                        store._visibility_markers((live_pins.get((ref["id"], ref["rev"])) or {}).get("provenanceTags", ()))
                    )
                for r_row in store._pinned_card_rows(db, pid, store._refs(p_refs)):
                    r_card = store._card(r_row, pid)
                    all_req.update(store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags")))
        if existing := _shared_head(db, pid, store._identifier(item.get("id"), "K")):
            ensure_map()
            indep_req.update(store._visibility_markers(existing.get("provenanceTags")))
            all_req.update(store._visibility_markers(existing.get("provenanceTags")))
            all_req.update(store._visibility_markers(prov_map.get(existing["id"], ())))
        if not indep_req and not all_req:
            return
        ensure_map()
        direct_prov = set(store._visibility_markers(item.get("provenanceTags")))
        covered = direct_prov | set(store._visibility_markers(item.get("tags")))
        if i_refs := (item.get("refs") or ()):
            checked_refs = store._refs(i_refs)
            for ref in checked_refs:
                covered.update(store._visibility_markers(prov_map.get(ref["id"], ())))
                covered.update(
                    store._visibility_markers((live_pins.get((ref["id"], ref["rev"])) or {}).get("provenanceTags", ()))
                )
            for r_row in store._pinned_card_rows(db, pid, checked_refs):
                r_card = store._card(r_row, pid)
                covered.update(store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags")))
        _match(indep_req <= direct_prov and all_req <= covered,
               "共享知识卡缺少原提案或原卡关联的工艺保密标记。")

    def _sharing_graph(self, db, project, *, view=None, shared=None):
        if view is None:
            view = self.store._snapshot(project, _db=db)
        if shared is None:
            shared = {r[0] for r in db.execute("SELECT id FROM collab_cards WHERE project=?", (project,))}
        heads = {c["id"]: dict(c, shared=c["id"] in shared) for c in view["cards"]}
        return heads, store.checklist_index(heads.values())

    def _blocked_checklist(self, db, project, card, graph=None):
        if not getattr(self.core, "pmic_only", False) or card.get("state") == "retired":
            return False
        refs = list(card.get("refs", ()))
        if card.get("sourceKey") or card.get("sourceJob"):
            refs.extend(self.core._origin_pins(card, project))
        return bool(refs) and _unshared_checklist(refs, *(graph or self._sharing_graph(db, project)))

    def _validate_shared_refs(self, db, project, key, refs):
        if getattr(self.core, "pmic_only", False):
            _match(not self._blocked_checklist(db, project, dict(refs=refs)), _UNSHARED_CHECKLIST)
            store._validate_refs(db, project, key, refs, pmic_only=True, worker_refs=self.store.worker_refs)
        else:
            store._validate_refs(db, project, key, refs)

    def _publish_upstream(self, db, project, card, preferred_domain, parent_id):
        heads = {c["id"]: c for c in self.core.view(project)["cards"]}
        by_code = store.checklist_index(heads.values()) if getattr(self.core, "pmic_only", False) else None
        pending, dependencies = list(card["refs"]), {}
        while pending:
            ref = pending.pop()
            key = ref["id"]
            upstream = heads.get(key)
            _match(upstream, "请先共享所引用的上游依据卡。")
            _match(upstream.get("library") != "personal", _PERSONAL_REF)
            self._require_shareable_card(project, upstream)
            if by_code and upstream.get("shared"):
                chain = store.pinned_successor_chain(ref, upstream, by_code)
                if (chain and all(c.get("shared") for c in chain)
                        and chain[-1]["state"] == "active" and not chain[-1]["stale"]):
                    continue
            _match(upstream["rev"] == ref["rev"] and upstream["state"] == "active" and not upstream["stale"],
                   "请先核实现行知识卡及其依据。")
            if key in dependencies or upstream.get("shared"):
                continue
            _match(not upstream.get("peerReadOnly"), "请先共享所引用的上游依据卡。")
            dependencies[key] = [item["id"] for item in upstream["refs"]]
            pending.extend(upstream["refs"])
        for key in TopologicalSorter(dependencies).static_order():
            if key in dependencies:
                self._protect(heads[key]["source"])
                self._publish_card(db, project, key, heads[key]["rev"],
                                   preferred_domain=preferred_domain, parent_id=parent_id)

    def _publish_card(self, db, project, key, rev, *, preferred_domain="", parent_id=None, auto_refs=False,
                      takeover_id=None, direct_retire=False, sharing_graph=None, approved_explicit=()):
        room = _room(db, project)
        me = _me(room)
        known = db.execute("SELECT * FROM collab_cards WHERE project=? AND id=?", (project, key)).fetchone()
        row = db.execute(
            """SELECT r.* FROM card_heads h JOIN card_revisions r USING(project_id,id,rev)
               WHERE project_id=? AND id=?""",
            (project, key),
        ).fetchone()
        _match(row and row["rev"] == rev, "请刷新当前知识卡。")
        card = store._card(row)
        retiring_shared = direct_retire and known and card["state"] == "retired"

        def revision_emitter(revision):
            # The service's _emit rechecks current PDK visibility. Use the base
            # emitter only to close a previously public chain after that changed.
            if (retiring_shared and "NDA:仅本机" not in (revision.get("tags") or ())
                    and self._is_local_only_card(project, revision)):
                return partial(Collaboration._emit, self)
            self._require_shareable_card(project, revision)
            return self._emit

        head_emit = revision_emitter(card)
        _match(not self._blocked_checklist(db, project, card, sharing_graph), _UNSHARED_CHECKLIST)
        _match(card.get("library") != "personal", _PERSONAL_REF)
        _match(not card.get("peerReadOnly") or (known and can_approve_knowledge(me)),
               "同事的共享卡为只读，请发起协同需求。")
        _match(me["domains"], "请先取得职责域后再共享知识卡。")
        # V1.2 permits an owner to record a new active r1 and maintain its
        # shared chain. A private draft cannot become a shared r2 by activating
        # it first and then using shareCard (or automatic upstream sharing).
        if not known and rev > 1 and not can_approve_knowledge(me):
            _match(takeover_id and parent_id, _PROPOSE_FIRST)
            _check_decision(db, project, room["roster"], me["memberId"], takeover_id, "approve")
        pmic_mode = getattr(self.core, "pmic_only", False)
        derived_prov_map, live_pins = _projected_provenance_map(db, project, self.core)
        _card_payload(
            db, project, card, pmic_only=pmic_mode, approved_explicit=approved_explicit,
            derived_provenance=(
                *derived_prov_map.get(key, ()),
                *(live_pins.get((key, rev)) or {}).get("provenanceTags", ()),
            ),
        )
        if auto_refs and card["refs"] and card["state"] == "active":
            self._publish_upstream(db, project, card, preferred_domain, parent_id)
        published, positions, resumed = _prepare_card_retry(db, project, key)
        domain = preferred_domain if preferred_domain in me["domains"] else me["domains"][0]
        if known:
            changing_author = known["member"] != me["memberId"]
            _match(not changing_author or can_approve_knowledge(me), "无权修改此共享卡。")
            if known["domain"] in me["domains"]:
                domain = known["domain"]
            if changing_author:
                _match(rev not in published, "共享卡已发布，请先修订。")
            # The local head can advance while the host rejects an offline edit.
            # A later revision must not skip that edit or expose private earlier drafts.
            first = max(known["first_rev"], rev) if changing_author else known["first_rev"]
        else:
            first = min(published, default=rev)
            _match(card["state"] == "active", "只有核实后的现行知识卡才能共享，已共享卡请使用撤回。")
        staged = []
        for number in range(first, rev + 1):
            if number in published:
                continue
            revision, emit = card, head_emit
            if number != rev:
                row = db.execute(
                    "SELECT * FROM card_revisions WHERE project_id=? AND id=? AND rev=?",
                    (project, key, number),
                ).fetchone()
                _match(row, "共享知识卡版本不连续，请核对本机记录。")
                revision = store._card(row)
                emit = revision_emitter(revision)
                _match(not self._blocked_checklist(db, project, revision, sharing_graph), _UNSHARED_CHECKLIST)
            _match(revision["state"] in ("active", "retired"), "不能共享待核知识卡。")
            self._check_refs(db, project, key, revision["refs"])
            _match(revision.get("library") != "personal", _PERSONAL_REF)
            payload = _card_payload(
                db, project, revision, pmic_only=pmic_mode,
                approved_explicit=approved_explicit if number == rev else (),
                derived_provenance=(
                    *derived_prov_map.get(key, ()),
                    *(live_pins.get((key, number)) or {}).get("provenanceTags", ()),
                ),
            )
            if takeover_id and not known and number > 1 and not can_approve_knowledge(me):
                payload["takeoverId"] = takeover_id
            staged.append((number, emit, payload))
        if not me["isHost"] and (known or published or card["refs"]):
            _retain_card_chain(db, project, card, parent_id)
        if known:
            db.execute("UPDATE collab_cards SET member=?,domain=? WHERE project=? AND id=?",
                       (me["memberId"], domain, project, key))
        else:
            db.execute(
                "INSERT INTO collab_cards VALUES(?,?,?,?,?)", (project, key, me["memberId"], domain, first)
            )
        for number, emit, payload in staged:
            emit(db, project, "card.published", dict(payload, domain=domain),
                 queue_position=positions.get(number), parent_id=parent_id)
        if resumed:
            self.rooms[project].notify_workers()
            self._signal(project)
        return card

    def on_store(self, db, data, answer):
        if answer.get("library") == "personal" or data.get("library") == "personal":
            return
        project = answer["projectId"]
        if data.get("shared"):
            self._require_shareable_card(project, data)
        if project not in self.rooms:
            _need(not data.get("shared"), "请先开启内网协同。")
            return
        # Even a private edit must not mutate a released project copy.
        me = _me(_room(db, project))
        if data["action"] == "goal":
            _match(me["isHost"] or "architecture" in me["domains"], "共同目标仅由主机或系统与架构负责人修订。")
            previous = db.execute("SELECT goal FROM project_goals WHERE project_id=? AND rev=?",
                                  (project, data["rev"])).fetchone()
            _match(previous, "项目目标历史不完整，请先核对。")
            self._emit(db, project, "project.goal",
                       dict(_project(db, project), reason=data["reason"], prevGoalSha=_goal_sha(previous[0])))
            return
        known = db.execute(
            "SELECT 1 FROM collab_cards WHERE project=? AND id=?", (project, answer["id"])
        ).fetchone()
        if known or data.get("shared"):
            _match(data.get("shared", True), "已交接的知识卡将连续同步，终止使用请撤回。")
            _match(known or can_approve_knowledge(me) or data["action"] == "capture", _PROPOSE_FIRST)
            # Authors can build on their own offline revisions. Only an approver
            # editing a peer's copy must wait for the host's exact echo.
            row = (known and data["action"] in ("revise", "retire") and db.execute(
                "SELECT details FROM card_revisions WHERE project_id=? AND id=? AND rev=?",
                (project, answer["id"], answer["rev"]),
            ).fetchone())
            peer_card = bool(row and json.loads(row[0]).get("peerReadOnly"))
            defer = (known and peer_card and not me["isHost"] and can_approve_knowledge(me)
                     and data["action"] in ("revise", "retire") and getattr(store, "DIRECT_CARD_SAVEPOINT", False))
            if row and not me["isHost"]:
                _require_free_revision(db, project, answer["id"], 1 if defer else answer["rev"])
            local = self._publish_card(db, project, answer["id"], answer["rev"],
                                       auto_refs=bool(data.get("autoShareRefs")),
                                       direct_retire=data["action"] == "retire")
            if defer:
                # Like an offline proposal approval, don't occupy an immutable
                # revision until the exact event comes back from the host.
                events = db.execute(
                    """SELECT body FROM collab_outbox WHERE project=? AND state='pending'
                       AND json_extract(body,'$.kind')='card.published' AND json_extract(body,'$.payload.id')=?""",
                    (project, answer["id"]),
                ).fetchall()
                _match(len(events) == 1, "请先核对未同步的共享卡修订。")
                event = json.loads(events[0][0])
                db.execute("ROLLBACK TO aw_direct_card")
                card = event["payload"]
                if data.get("autoShareRefs") and card["refs"] and card["state"] == "active":
                    self._publish_upstream(db, project, card, "", None)
                self._check_refs(db, project, answer["id"], card["refs"])
                _prepare_card_retry(db, project, answer["id"])
                _retain_card_chain(db, project, card, None)
                _enqueue(db, project, event)
                revalidated = local.get("revalidatedRev") == local["rev"]
                db.execute("INSERT INTO collab_outbox_local VALUES(?,?,?,?)",
                           (project, event["eventId"], local["source"], int(revalidated)))
                answer["pending"] = True

    def _confirm_direct_card(self, db, room, event_id, card, prior):
        # _echo_outbox_id matched the exact event accepted by the host. A subsequent
        # seat change cannot revoke that decision or turn a local author into a peer.
        pid, me = room["project"], _me(room)
        if prior.get("peerReadOnly"):
            options = {"pmic_only": True} if getattr(self.core, "pmic_only", False) else {}
            self.store.receive_card(db, pid, card, me, allow_approver=True, **options)
            return
        local = db.execute(
            "SELECT local_source,revalidated FROM collab_outbox_local WHERE project=? AND event_id=?",
            (pid, event_id),
        ).fetchone()
        fields = {k: card[k] for k in _CARD_FIELDS}
        metadata = dict(library="project", shared=True, sharedFromRev=prior.get("sharedFromRev", 1),
                        authorName=me["name"])
        if getattr(self.core, "pmic_only", False) and "mergedIntoId" in card:
            metadata["mergedIntoId"] = card["mergedIntoId"]
        prov_map, _ = _projected_provenance_map(db, pid, self.core)
        covered_after = set()
        if fields.get("refs"):
            for r_row in store._pinned_card_rows(db, pid, fields["refs"]):
                if r_row["project_id"] == pid:
                    r_card = store._card(r_row, pid)
                    covered_after.update(
                        store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags"))
                    )
        residual = [m for m in store._visibility_markers(prov_map.get(prior["id"], ()))
                    if m not in covered_after]
        combined_prov = store._visibility_markers(
            prior.get("provenanceTags"), card.get("provenanceTags"), residual,
        )
        if combined_prov:
            metadata["provenanceTags"] = combined_prov
        if local:
            fields["source"] = local["local_source"]
        if local and local["revalidated"]:
            metadata["revalidatedRev"] = card["rev"]
        elif "revalidatedRev" in prior:
            metadata["revalidatedRev"] = prior["revalidatedRev"]
        _append_card_revision(db, pid, prior, fields, card["state"], card["reason"], card["at"], **metadata)
        db.execute("UPDATE projects SET version=version+1 WHERE id=?", (pid,))

    def _save_conflict_draft(self, db, pid, card, *, extra_provenance=(), prov_map=None, live_pins=None):
        # A conflict is private and unverified. In particular, do not bind old
        # references to the host's different version of the same material.
        values = {k: card[k] for k in _CARD_FIELDS}
        note = f"离线修订冲突，原卡 {card['code']}@r{card['rev']}，请重新核实依据。"
        values.update(action="capture", state="draft", refs=[], pinned=False,
                      reason=(note + card["reason"])[:1000])
        write_kw = dict(revalidate=False, allow_peer_edit=False, author_name="")
        if prov_map is None or live_pins is None:
            prov_map, live_pins = _projected_provenance_map(db, pid, self.core)
        ref_prov = list(extra_provenance or ())
        if card.get("refs"):
            for ref in card["refs"]:
                ref_prov.extend(prov_map.get(ref["id"], ()))
                ref_prov.extend((live_pins.get((ref["id"], ref["rev"])) or {}).get("provenanceTags", ()))
            for r_row in store._pinned_card_rows(db, pid, card["refs"]):
                r_card = store._card(r_row, pid)
                ref_prov.extend(store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags")))
        markers = store._visibility_markers(card.get("provenanceTags"), ref_prov)
        if markers:
            values["provenanceTags"] = markers
        if getattr(self.store, "pmic_only", False) and "pmic_only" in inspect.signature(self.store._write_card).parameters:
            write_kw["pmic_only"] = True
        self.store._write_card(db, pid, values, False, **write_kw)
        db.execute("UPDATE projects SET version=version+1 WHERE id=?", (pid,))

    def _save_goal_draft(self, db, pid, payload):
        # The host's update can arrive before or after the rejection. Recover
        # the original from this outbox entry, never from the mutable projection.
        values = dict(action="capture", kind="target", state="draft", title="离线目标冲突（待核）",
                      body=payload["goal"], reason=("共同目标已有更新，请核实后再合入。" + payload["reason"])[:1000])
        self.store._write_card(db, pid, values, False, revalidate=False, allow_peer_edit=False, author_name="")
        db.execute("UPDATE projects SET version=version+1 WHERE id=?", (pid,))

    def _reconcile_direct_card(self, db, room, incoming):
        """Fork a losing local edit, never an approved proposal or a private UUID collision."""
        pid, key, rev = room["project"], incoming["id"], store._revision(incoming["rev"])
        if rev == 1:
            return
        head = _shared_head(db, pid, key)
        if not head or head["sharedFromRev"] >= rev or head["rev"] < rev - 1:
            return
        queued = db.execute(
            """SELECT event_id,body,state FROM collab_outbox o
               WHERE project=? AND json_extract(body,'$.kind')='card.published'
                 AND json_extract(body,'$.memberId')=? AND json_extract(body,'$.payload.id')=?
                 AND json_extract(body,'$.payload.rev')>=?
                 AND NOT EXISTS (SELECT 1 FROM collab_auto_publications a JOIN collab_outbox p
                                 ON p.project=a.project AND p.event_id=a.parent_id
                                 WHERE a.project=o.project AND a.event_id=o.event_id
                                   AND json_extract(p.body,'$.kind')='card.decided')
               ORDER BY json_extract(body,'$.payload.rev')""",
            (pid, room["member"], key, rev),
        ).fetchall()
        if not queued:
            return
        edits = [json.loads(row["body"])["payload"] for row in queued]
        if edits[0]["rev"] != rev:
            return
        prov_map, live_pins = _projected_provenance_map(db, pid, self.core)
        if head["rev"] < rev:
            if queued[0]["state"] == "blocked":
                return  # already saved on push rejection
            self._save_conflict_draft(db, pid, edits[0], prov_map=prov_map, live_pins=live_pins)
        else:
            # An author optimistically appended the edits. Only compensate an
            # exact, unconfirmed tail above the last logged revision.
            confirmed = db.execute(
                """SELECT max(json_extract(body,'$.payload.rev')) FROM collab_events
                   WHERE project=? AND json_extract(body,'$.kind')='card.published'
                     AND json_extract(body,'$.payload.id')=?""", (pid, key),
            ).fetchone()[0]
            if confirmed != rev - 1 or [e["rev"] for e in edits] != list(range(rev, head["rev"] + 1)):
                return
            rows = db.execute(
                "SELECT * FROM card_revisions WHERE project_id=? AND id=? AND rev>=? ORDER BY rev", (pid, key, rev)
            ).fetchall()
            lost_markers = {}
            all_lost = []
            for row, edit in zip(rows, edits, strict=True):
                card = store._card(row)
                _match(all(card[k] == edit[k] for k in (_CARD_FIELDS - {"source"}) | {"rev", "at", "state"}),
                       "本机离线记录与待发版本不一致，请核对。")
                ref_extra = []
                for r in card.get("refs", ()):
                    ref_extra.extend(prov_map.get(r["id"], ()))
                    ref_extra.extend((live_pins.get((r["id"], r["rev"])) or {}).get("provenanceTags", ()))
                rev_prov = store._visibility_markers(
                    card.get("tags"), card.get("provenanceTags"),
                    (live_pins.get((key, card["rev"])) or {}).get("provenanceTags", ()),
                    prov_map.get(key, ()), ref_extra,
                )
                lost_markers[card["rev"]] = rev_prov
                all_lost.extend(rev_prov)
                self._save_conflict_draft(db, pid, card, extra_provenance=rev_prov,
                                          prov_map=prov_map, live_pins=live_pins)
            if all_lost:
                lost_markers["all"] = store._visibility_markers(all_lost)
            else:
                lost_markers = None
            db.execute("UPDATE card_heads SET rev=? WHERE project_id=? AND id=?", (confirmed, pid, key))
            # Both guards, the repaired pins, drafts and host insert share the poll transaction.
            db.execute("DROP TRIGGER card_revisions_DELETE")
            db.execute("DROP TRIGGER card_revisions_UPDATE")
            _rewind_card_dependents(db, pid, key, rev, confirmed,
                                    lost_markers=lost_markers, prov_map=prov_map, live_pins=live_pins)
            db.execute("DELETE FROM card_revisions WHERE project_id=? AND id=? AND rev>=?", (pid, key, rev))
            db.execute("UPDATE projects SET version=version-? WHERE id=?", (len(rows), pid))
            store._protect(db, "card_revisions", ("DELETE", "UPDATE"))
        db.executemany("UPDATE collab_outbox SET state='blocked',attempted=0 WHERE project=? AND event_id=?",
                       [(pid, row["event_id"]) for row in queued])

    def _receive_card(self, db, project, data, member):
        approver = can_approve_knowledge(member)
        prior = _shared_head(db, project, store._identifier(data.get("id"), "K"))
        if prior:
            _match(prior["publisher"] == member["memberId"] or approver, "无权修改此共享卡。")
        elif approver:
            # A local UUID collision must never authorize editing an unshared original.
            _match(not db.execute("SELECT 1 FROM card_heads WHERE project_id=? AND id=?",
                                  (project, data["id"])).fetchone(), "共享知识卡编号冲突。")
        params = inspect.signature(self.store.receive_card).parameters
        if "allow_approver" in params:
            options = {"allow_approver": approver}
            if getattr(self.core, "pmic_only", False) and "pmic_only" in params:
                options["pmic_only"] = True
                if "compactedIds" in data:
                    sources = data["compactedIds"]
                    _need(type(sources) is list and 1 <= len(sources) <= 24, "共享检查单的原卡编号无效。")
                    for key in sources:
                        original = _shared_head(db, project, store._identifier(key, "K"))
                        _match(original and original["state"] == "retired"
                               and original.get("mergedIntoId") == data["id"], "共享检查单与原卡不对应。")
            self.store.receive_card(db, project, data, member, **options)
        elif not (approver and prior):
            self.store.receive_card(db, project, data, member)
        else:
            _need(set(data) == _CARD_FIELDS | {"state", "id", "rev", "code", "reason", "at", "domain"}
                  and data["state"] in ("active", "retired") and type(data["title"]) is str
                  and data["title"].strip() and re.fullmatch(r"K[0-9]{3,12}", data["code"]),
                  "共享知识卡字段无效。")
            _match(prior["state"] == "active" and prior["rev"] + 1 == store._revision(data["rev"]),
                   "共享知识卡作者或版本不匹配。")
            fields = _card_fields(project, {k: data[k] for k in _CARD_FIELDS})
            stamp = _text(data["at"], 35, "共享时间")
            _need(datetime.fromisoformat(stamp).tzinfo is not None, "共享时间无效。")
            _append_card_revision(
                db, project, prior, fields, data["state"], _text(data["reason"], 1000, "修订原因"), stamp,
                shared=True, peerReadOnly=True, sharedFromRev=prior["sharedFromRev"],
                origin_member=prior.get("origin_member", member["memberId"]), remoteCode=data["code"],
                remoteAuthor=member["name"], remoteDomain=data["domain"],
            )
            db.execute("UPDATE projects SET version=version+1 WHERE id=?", (project,))

    def _write_shared_card(self, db, project, data, author_name, *, parent_id=None, approved_explicit=(),
                           extra_provenance=(), independent_provenance=()):
        me = _me(_room(db, project))
        _match(can_approve_knowledge(me), "仅主机或系统与架构负责人可以维护共享项目知识。")
        _need(data["action"] in ("capture", "revise", "retire") and data.get("library") != "personal",
              "项目知识操作无效。")
        clean_data = {k: v for k, v in data.items() if k != "provenanceTags"}
        raw_indep = store._visibility_markers(data.get("provenanceTags"), independent_provenance)
        fields, _, _ = store._prepare(dict(clean_data, projectId=project, requestId=uuid.uuid4().hex), False)
        old = None if fields["action"] == "capture" else _active_target(db, project, fields["id"], fields["rev"])
        params = inspect.signature(self.store._write_card).parameters
        options = {"allow_peer_edit": True, "author_name": author_name, "revalidate": False}
        if raw_indep:
            fields["provenanceTags"] = raw_indep
        prov_map, _ = _projected_provenance_map(db, project, self.core)
        projected_prov = store._visibility_markers(
            extra_provenance,
            prov_map.get(old["id"], ()) if old else (),
        )
        if projected_prov:
            options["projected_provenance"] = projected_prov
        if getattr(self.store, "pmic_only", False):
            options.update(pmic_only=True, worker_refs=self.store.worker_refs)
            if approved_explicit:
                options["approved_explicit"] = approved_explicit
        if old and old.get("peerReadOnly") and "allow_peer_edit" not in params:
            card = _card_fields(project, {k: fields.get(k, old[k]) for k in _CARD_FIELDS})
            state = "retired" if fields["action"] == "retire" else "active"
            if state == "active":
                store._validate_refs(db, project, old["id"], card["refs"])
                _need(any(old[k] != card[k] for k in card), "请先修改卡片内容或重新绑定依据。")
            combined_meta_prov = store._visibility_markers(raw_indep, projected_prov)
            extra_meta = {"provenanceTags": combined_meta_prov} if combined_meta_prov else {}
            key, rev, code = _append_card_revision(
                db, project, old, card, state, fields["reason"], _now(),
                remoteCode=old.get("remoteCode") or old["code"], authorName=author_name,
                **extra_meta,
            )
        else:
            written = self.store._write_card(db, project, fields, False,
                                             **{k: v for k, v in options.items() if k in params})
            if len(written) == 4:
                owner, key, rev, code = written
                _match(owner == project, _PERSONAL_REF)
            else:
                key, rev, code = written
        db.execute("UPDATE projects SET version=version+1 WHERE id=?", (project,))
        self._publish_card(db, project, key, rev, parent_id=parent_id,
                           **({"approved_explicit": approved_explicit} if approved_explicit else {}))
        return key, rev, code

    def _audit_card_candidate(self, project, candidate, *, target_id=""):
        # Only published content can appear in a shared audit. Local display numbers,
        # source locators and private drafts need not agree between two workstations.
        pmic = getattr(self.core, "pmic_only", False)
        spec = _is_pmic_spec_card(candidate) if pmic else None
        cards = [
            dict({k: c[k] for k in ("id", "rev", "state", "title", "body", "scope", "kind", "tags", "pinned")},
                 code=c.get("remoteCode") or c["code"], library="project", shared=True)
            for c in self.core.view(project)["cards"]
            if c.get("shared") and c.get("library") != "personal" and c["state"] == "active"
            and c["id"] != target_id and not c["stale"]
            and not self._is_local_only_card(project, c)
            and (not pmic or _is_pmic_spec_card(c) == spec)
        ]
        cards.sort(key=lambda c: c["id"])
        if hasattr(core_intake, "analyze_knowledge"):
            fields = {k: v for k, v in candidate.items() if k not in ("refs", "pinned")}
            result = core_intake.analyze_knowledge(dict(fields, targetId=target_id, library="project"), cards)
            if pmic:
                _check_pmic_merge_advice(result, candidate, cards)
            return result

        return _fallback_audit(candidate, cards)

    def _proposal_card(self, op, card, target, *, merge_source=None):
        if not getattr(self.core, "pmic_only", False) or not target:
            return card
        spec = _is_pmic_spec_card(target)
        if op == "revise" and spec and card["kind"] in _PMIC_SPEC_KINDS:
            card = dict(card, tags=list(dict.fromkeys(["规格基线", *card["tags"]]))[:24])
        if op in ("revise", "merge") or merge_source is not None:
            # An approval edit must not disguise a cross-module proposal.
            _need(_is_pmic_spec_card(card) == spec
                  and (merge_source is None or _is_pmic_spec_card(merge_source) == spec),
                  "项目规格基线与工程经验知识分属不同模块，不能跨模块修订或跨模块合并。")
        return card

    def _candidate(self, db, project, values, previous=None):
        prior = previous or {}
        op = values.get("op", prior.get("op", "create"))
        if "explicitRefIds" in values:
            _need(getattr(self.core, "pmic_only", False) and op in ("revise", "merge")
                  and type(values["explicitRefIds"]) is list, "请在修订或融合提案中指定手动引用。")
        _need(op in ("create", "merge", "revise", "retire") and
              (not previous or (op == "retire") == (prior["op"] == "retire")), "项目知识操作无效。")
        reason = _text(values.get("reason", prior.get("reason", "")), 1000, "提报原因", required=op == "retire")
        target_id = values.get("targetId", "" if op == "create" else prior.get("targetId", ""))
        base = values.get("baseRev", prior.get("baseRev", 0) if target_id else 0)
        code = ""
        if op == "create":
            _need(target_id == "" and type(base) is int and base == 0, "新建项目知识不能指定目标卡或已有版本。")
        else:
            target = _active_target(db, project, target_id, base)
            code = target.get("remoteCode") or target["code"]
        pmic_mode = getattr(self.core, "pmic_only", False)
        prov_map, live_pins = (None, None)
        merged_p = ()
        if "provenanceTags" in values or "provenanceTags" in prior:
            raw_p = values.get("provenanceTags")
            if raw_p is not None:
                _need(type(raw_p) is list and len(raw_p) <= 512 and all(type(t) is str for t in raw_p),
                      "共享保密标记格式无效。")
                cleaned_p = store._visibility_markers(t.strip() for t in raw_p)
                _need(len(cleaned_p) == len(set(t.strip() for t in raw_p)) and "NDA:仅本机" not in cleaned_p,
                      "共享保密标记无效。")
            else:
                cleaned_p = ()
            merged_p = store._visibility_markers(prior.get("provenanceTags"), cleaned_p)
        if op not in ("create", "retire"):
            prov_map, live_pins = _projected_provenance_map(db, project, self.core)
            target_prov = store._visibility_markers(target.get("provenanceTags"), prov_map.get(target_id, ()))
            self._require_shareable_card(
                project, dict(target, provenanceTags=target_prov) if target_prov else target
            )
        supplied = op != "retire" or "card" in values
        card = _card_fields(project, values.get("card")) if supplied else prior.get("card", {})
        if op != "retire" and (prior.get("card") or prior.get("targetId") or op != "create"):
            if prov_map is None:
                prov_map, live_pins = _projected_provenance_map(db, project, self.core)
            prior_prov = []
            indep_prior = []
            if old_tid := prior.get("targetId"):
                retargeted = old_tid != target_id
                if old_head := _shared_head(db, project, old_tid):
                    indep_prior.extend(store._visibility_markers(old_head.get("provenanceTags")))
                    prior_prov.extend(store._visibility_markers(
                        old_head.get("tags") if retargeted else (), old_head.get("provenanceTags")
                    ))
                prior_prov.extend(prov_map.get(old_tid, ()))
                if old_brev := prior.get("baseRev"):
                    prior_prov.extend((live_pins.get((old_tid, old_brev)) or {}).get("provenanceTags", ()))
                    for r_row in store._pinned_card_rows(db, project, [dict(id=old_tid, rev=old_brev)]):
                        r_card = store._card(r_row, project)
                        indep_prior.extend(store._visibility_markers(r_card.get("provenanceTags")))
                        prior_prov.extend(store._visibility_markers(
                            r_card.get("tags") if retargeted else (), r_card.get("provenanceTags")
                        ))
            if op != "create":
                indep_prior.extend(store._visibility_markers(target.get("provenanceTags")))
                prior_prov.extend(store._visibility_markers(target.get("provenanceTags")))
                prior_prov.extend(prov_map.get(target_id, ()))
            if prior_card := prior.get("card"):
                prior_prov.extend(store._visibility_markers(prior_card.get("tags")))
                for ref in prior_card.get("refs", ()):
                    prior_prov.extend(prov_map.get(ref["id"], ()))
                    prior_prov.extend((live_pins.get((ref["id"], ref["rev"])) or {}).get("provenanceTags", ()))
                if prior_card.get("refs"):
                    for r_row in store._pinned_card_rows(db, project, prior_card["refs"]):
                        r_card = store._card(r_row, project)
                        prior_prov.extend(store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags")))
            covered_new = set()
            if card:
                covered_new.update(store._visibility_markers(card.get("tags")))
            if card and card.get("refs"):
                for ref in card["refs"]:
                    covered_new.update(store._visibility_markers(prov_map.get(ref["id"], ())))
                    covered_new.update(
                        store._visibility_markers((live_pins.get((ref["id"], ref["rev"])) or {}).get("provenanceTags", ()))
                    )
                for r_row in store._pinned_card_rows(db, project, card["refs"]):
                    r_card = store._card(r_row, project)
                    covered_new.update(store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags")))
            indep_set = set(store._visibility_markers(indep_prior))
            uncovered_prior = [
                m for m in store._visibility_markers(indep_prior, prior_prov)
                if m != "NDA:仅本机" and (m in indep_set or m not in covered_new)
            ]
            if uncovered_prior:
                merged_p = store._visibility_markers(merged_p, uncovered_prior)
        if card:
            self._require_shareable_card(project, dict(card, provenanceTags=merged_p) if merged_p else card)
        if supplied:
            if op in ("revise", "merge"):
                card = self._proposal_card(op, card, target)
            self._check_refs(db, project, target_id, card["refs"])
            self._validate_shared_refs(db, project, target_id, card["refs"])
        audit = {} if op == "retire" else self._audit_card_candidate(project, card, target_id=target_id)
        result = dict(op=op, targetId=target_id, targetCode=code, baseRev=base, card=card, reason=reason, audit=audit)
        if merged_p:
            result["provenanceTags"] = merged_p
        if pmic_mode and op in ("revise", "merge"):
            ids = values.get("explicitRefIds")
            if ids is None and prior.get("targetId") == target_id:
                ids = [r["id"] for r in card["refs"] if r["id"] in prior.get("explicitRefIds", ())]
            if ids:
                selected = store._explicit_ref_ids(ids, card["refs"])
                _need(all(r in target["refs"] for r in card["refs"] if r["id"] in selected),
                      "手动确认的引用须为原卡已有版次。")
                result["explicitRefIds"] = selected
        return result

    def _approve_card(self, db, project, proposal, d, event_id):
        target, rev = proposal["targetId"], proposal["baseRev"]
        approval = {}
        target_card = _active_target(db, project, target, rev) if target else None
        if proposal["op"] == "retire":
            _need(not {"mergedCard", "mergeTargetId", "mergeTargetRev"}.intersection(d), "撤回不能修改正文或目标。")
            fields = dict(action="retire", id=target, rev=rev)
        else:
            if "mergeTargetId" in d or "mergeTargetRev" in d:
                target, rev = d.get("mergeTargetId"), d.get("mergeTargetRev")
                target_card = _active_target(db, project, target, rev)
            merged = d.get("mergedCard", {})
            _need(type(merged) is dict, "请核对结合后的项目知识。")
            card = _card_fields(project, {**proposal["card"], **merged})
            self._require_shareable_card(project, card)
            # The approval form also sends mergeTargetId for an unchanged revision target.
            op = proposal["op"] if proposal["targetId"] == target else "merge"
            source = proposal["card"] if op in ("revise", "merge") else None
            card = self._proposal_card(op, card, target_card, merge_source=source)
            self._check_refs(db, project, target, card["refs"])
            self._validate_shared_refs(db, project, target, card["refs"])
            if not d.get("allowConflict"):
                audit = self._audit_card_candidate(project, card, target_id=target)
                _match(audit["verdict"] != "conflict", _CONFLICT)
            fields = dict(card, action="capture", state="active")
            if proposal.get("provenanceTags"):
                approval["independent_provenance"] = proposal["provenanceTags"]
            prov_map, live_pins = _projected_provenance_map(db, project, self.core)
            extra_prov = []
            indep_prov = list(approval.get("independent_provenance", ()))
            if proposal.get("targetId"):
                retargeted_approval = proposal["targetId"] != target
                orig_target = _shared_head(db, project, proposal["targetId"])
                if orig_target:
                    indep_prov.extend(store._visibility_markers(orig_target.get("provenanceTags")))
                    extra_prov.extend(store._visibility_markers(
                        orig_target.get("tags") if retargeted_approval else (), orig_target.get("provenanceTags")
                    ))
                extra_prov.extend(prov_map.get(proposal["targetId"], ()))
            if target_card:
                indep_prov.extend(store._visibility_markers(target_card.get("provenanceTags")))
                extra_prov.extend(store._visibility_markers(target_card.get("provenanceTags")))
                extra_prov.extend(prov_map.get(target, ()))
            if cleaned_indep := store._visibility_markers(indep_prov):
                approval["independent_provenance"] = cleaned_indep
            prop_card = proposal.get("card") or {}
            extra_prov.extend(store._visibility_markers(prop_card.get("tags")))
            prop_refs = prop_card.get("refs") or ()
            if prop_refs:
                for ref in prop_refs:
                    extra_prov.extend(prov_map.get(ref["id"], ()))
                    extra_prov.extend((live_pins.get((ref["id"], ref["rev"])) or {}).get("provenanceTags", ()))
                for r_row in store._pinned_card_rows(db, project, prop_refs):
                    r_card = store._card(r_row, project)
                    extra_prov.extend(store._visibility_markers(r_card.get("tags"), r_card.get("provenanceTags")))
            if cleaned_extra := store._visibility_markers(extra_prov):
                approval["extra_provenance"] = cleaned_extra
            if target:
                fields.update(action="revise", id=target, rev=rev)
                if target == proposal["targetId"] and proposal.get("explicitRefIds"):
                    approval["approved_explicit"] = [r["id"] for r in card["refs"]
                                                     if r in proposal["card"]["refs"]
                                                     and r["id"] in proposal["explicitRefIds"]]
        fields["reason"] = proposal["reason"] or d.get("note", "").strip() or "负责人确认合入项目知识"
        if _me(_room(db, project))["isHost"]:
            return self._write_shared_card(db, project, fields, proposal["fromName"], **approval)

        # The host may have declined the proposal or advanced the target while this
        # architect was offline. Prepare the exact revision with CoreStore, but only
        # append it to immutable local history when its signed publication comes back.
        if target:
            _require_free_revision(db, project, target, rev + 1)
        db.execute("SAVEPOINT aw_pending_approval")
        result = self._write_shared_card(db, project, fields, proposal["fromName"], parent_id=event_id, **approval)
        publication = db.execute(
            """SELECT body FROM collab_outbox JOIN collab_auto_publications USING(project,event_id)
               WHERE project=? AND parent_id=? AND state='pending' AND json_extract(body,'$.kind')='card.published'
               AND json_extract(body,'$.payload.id')=? AND json_extract(body,'$.payload.rev')=?""",
            (project, event_id, result[0], result[1]),
        ).fetchone()
        _match(publication, "未生成项目知识修订。")
        db.execute("ROLLBACK TO aw_pending_approval")
        db.execute("RELEASE aw_pending_approval")
        _enqueue(db, project, json.loads(publication[0]), event_id)
        return result

    def _proposal_command(self, db, room, me, d):
        action, project = d["action"], room["project"]
        self._protect(d)
        event_id = "E-" + uuid.uuid4().hex
        if action == "proposeCard":
            _match(me["domains"], "请先取得职责域后再提报项目知识。")
            kind = "card.proposed"
            payload = dict(self._candidate(db, project, d), id="KPR-" + uuid.uuid4().hex)
        else:
            p = _open_proposal(db, project, d.get("id"), expected_last_event_id=d.get("expectedLastEventId"))
            payload = dict(id=p["id"], previous=p["lastEventId"])
            if action == "supplementCardProposal":
                kind = "card.supplemented"
                _match(_uploader(room["roster"], me, p), "仅上传者或其职责域接手人可以补充项目知识。")
                payload.update(self._candidate(db, project, d, p),
                               note=_text(d.get("note", ""), 1000, "补充说明", required=True))
            else:
                kind = "card.decided"
                _match(can_approve_knowledge(me), "仅主机或系统与架构负责人可以审批项目知识。")
                decision = d.get("decision")
                _need(decision in ("needs_detail", "decline", "approve"), "项目知识审批决定无效。")
                payload.update(decision=decision,
                               note=_text(d.get("note", ""), 1000, "审核留言", required=decision != "approve"))
                if decision == "approve":
                    _need(type(d.get("allowConflict", False)) is bool, "请明确是否允许冲突。")
                    key, rev, _ = self._approve_card(db, project, p, d, event_id)
                    payload.update(resolvedCardId=key, resolvedRev=rev, allowConflict=d.get("allowConflict", False))
                else:
                    _need(not {"mergedCard", "mergeTargetId", "mergeTargetRev", "allowConflict"}.intersection(d),
                          "只有批准时可以指定合入内容。")
        self._emit(db, project, kind, payload, event_id)
        p = _proposal(db, project, payload["id"])
        result = dict(ok=True, id=p["id"], state=p["state"], audit=p["audit"])
        if p["state"] == "approved":
            result.update(resolvedCardId=p["resolvedCardId"], resolvedRev=p["resolvedRev"])
        return result

    def check_material(self, project, key, rev, sha, *, record=None, recover=False):
        item = record or self.gate.detail(project, key, rev)
        if not recover:
            _match(self.core.reviews._valid(project, item), "图纸关联的本机工作依据已失效，请重新提报并批准后再交接。")
        payload = self.gate.publication(project, key, rev, sha, record=item)
        self._protect(payload)
        _need(len(peer.wire(payload)) < peer.MAX_PACKET - 131072, "图纸超过协同传输上限。")
        return payload

    def publish_material(self, db, project, key, rev, sha, *, prepared=None, defer_mark=False, parent_id=None):
        _me(_room(db, project))
        event_id = _event_id(key)
        if prepared is None:
            # Approval-time preparation may inspect a candidate. A standalone
            # share must already have an approval before it enters either log.
            item = self.gate.detail(project, key, rev)
            _match(item["state"] == "approved", "只能交接自己已批准的里程碑。")
            prepared = self.check_material(project, key, rev, sha, record=item)
        if not defer_mark:
            self.gate.mark_published(project, key, rev, sha)
        if _material_committed(db, project, key):
            if not parent_id:
                _retain_material(db, project, event_id)
            return
        # A retry must keep the exact timestamp, payload and queue position once
        # the host could have seen the deterministic event id.
        if db.execute(
            """UPDATE collab_outbox SET state='pending' WHERE project=? AND event_id=?
               AND state='blocked' AND attempted=1""", (project, event_id)
        ).rowcount:
            _retain_material(db, project, event_id, parent_id)
            self.rooms[project].notify_workers()
            self._signal(project)
            return
        db.execute(
            "DELETE FROM collab_outbox WHERE project=? AND event_id=? AND state='blocked' AND attempted=0",
            (project, event_id),
        )
        self._emit(db, project, "material.published", prepared, event_id, parent_id=parent_id)

    def _queue_demand_material(self, db, project, member, prepared, parent_id, deferred_marks):
        # Validate the demand against this transaction's pin before the separate
        # design ledger can be marked shared.
        args = (project, prepared["id"], prepared["rev"], prepared["sha"])
        self.publish_material(db, *args, prepared=prepared, defer_mark=True, parent_id=parent_id)
        deferred_marks.append(args)
        gate = _PublishedMaterials(self.gate)
        gate.publish(dict(payload=prepared, memberId=member["memberId"]))
        return gate

    def share_approved(self, project, key, rev, sha, *, prepared=None):
        with self.store._open(write=True) as db:
            self.publish_material(db, project, key, rev, sha, prepared=prepared)

    def _finish_marks(self, project, rid, member, deferred_marks):
        # The core transaction has committed. If marking or cleanup is interrupted,
        # retry just these immutable pins, never the publication or transfer events.
        token = self._marking_member.set(member)
        try:
            with self.store._open() as db:
                for args in deferred_marks:
                    if _material_committed(db, project, args[1]):
                        self.gate.mark_published(*args)
        finally:
            self._marking_member.reset(token)
        with self.store._open(write=True) as db:
            db.execute("DELETE FROM collab_pending_marks WHERE project=? AND request_id=?", (project, rid))

    def _clear_blocked_marks(self, project):
        # Only after the core commit. A crash between databases is retried on
        # startup, and the blocked outbox row prevents automatic re-publication.
        rt = self.rooms[project]
        try:
            with self.store._open() as db:
                blocked = [row[0] for row in db.execute(
                    """SELECT json_extract(body,'$.payload.id') FROM collab_outbox o
                       WHERE project=? AND state='blocked' AND json_extract(body,'$.kind')='material.published'
                         AND NOT EXISTS (SELECT 1 FROM collab_events e
                                         WHERE e.project=o.project AND e.event_id=o.event_id)""", (project,)
                )]
            if blocked:
                with self.gate._open(write=True) as db:
                    db.execute(
                        """UPDATE design_seats SET shared=0 WHERE project=? AND origin='local'
                           AND shared=1 AND id IN (SELECT value FROM json_each(?))""", (project, _dump(blocked))
                    )
            rt.unmark_issue = ""
        except (ValueError, OSError):
            rt.unmark_issue = "部分未交接图纸的共享标记未能撤回，将自动重试。"

    def _clean_peer_materials(self, project):
        """Compensate a design commit that has no corresponding CoreStore commit."""
        if not self.gate.db.is_file():
            return
        with self.store._open() as db, self.gate._open(write=True) as gate:
            _need(db is not None, "无法核实协同事件，请检查本机知识库。")
            # Only immutable imports created by receive() have both the publisher
            # marker and a peer seat. Local approvals must never enter this list.
            orphaned = [
                (project, key) for (key,) in gate.execute(
                    """SELECT id FROM accepted JOIN design_seats USING(project,id,subject)
                       WHERE project=? AND origin='peer' AND json_type(material,'$._publisherProject')='text'""",
                    (project,),
                )
                if not db.execute(
                    """SELECT 1 FROM collab_events e WHERE project=? AND event_id=?
                       AND json_extract(body,'$.kind')='material.published'
                       AND NOT EXISTS (SELECT 1 FROM collab_conflicts c WHERE c.project=e.project AND c.seq=e.seq)""",
                    (project, _event_id(key)),
                ).fetchone()
            ]
            if not orphaned:
                return
            # The append-only guard covers both local and imported rows. DDL and
            # compensation share one BEGIN IMMEDIATE, so no observer can write
            # without the guard, even if the process stops during this repair.
            guard = gate.execute(
                "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='accepted_DELETE'"
            ).fetchone()
            if guard:
                gate.execute("DROP TRIGGER accepted_DELETE")
            gate.executemany("DELETE FROM accepted WHERE project=? AND id=?", orphaned)
            gate.executemany("DELETE FROM design_seats WHERE project=? AND id=? AND origin='peer'", orphaned)
            if guard:
                gate.execute(guard[0])

    @contextmanager
    def _receive_transaction(self, project, has_material):
        try:
            with self.store._open(write=True) as db:
                yield db
        except BaseException:
            # Run after rollback, including failures raised by COMMIT itself.
            if has_material:
                self._clean_peer_materials(project)
            raise

    def _recover_publications(self, project):
        self._clean_peer_materials(project)
        # A previous process may have stopped during a push while a poll
        # invalidated its parent. Re-evaluate it before either lane starts.
        with self.store._open(write=True) as db:
            _block_orphan_publications(db, project)
            # Older clients could already be at the host cursor with a rejected
            # goal still visible. There may never be another goal event to heal it.
            if db.execute(
                """SELECT 1 FROM collab_outbox WHERE project=? AND json_extract(body,'$.kind')='project.goal'
                   GROUP BY project HAVING max(state!='blocked')=0""", (project,)
            ).fetchone():
                _restore_goal(db, project)
            pending = db.execute(
                "SELECT request_id,member,pins FROM collab_pending_marks WHERE project=?", (project,)
            ).fetchall()
            known = {
                row[0]
                for row in db.execute(
                    """SELECT event_id FROM collab_events WHERE project=?
                   UNION ALL SELECT event_id FROM collab_outbox WHERE project=?""",
                    (project, project),
                )
            }
        self._clear_blocked_marks(project)
        for rid, member, pins in pending:
            try:
                self._finish_marks(project, rid, json.loads(member), json.loads(pins))
            except (ValueError, OSError):
                self.rooms[project].recovery_issue = "部分交接图纸的共享标记未能恢复，请核对本机存储后重试。"
        for item in reversed(self.gate.view(project)):
            if (
                item["shared"]
                and item["origin"] == "local"
                and item["state"] == "approved"
                and _event_id(item["id"]) not in known
            ):
                try:
                    args = (project, item["id"], item["rev"], item["sha"])
                    prepared = self.check_material(*args, recover=True)
                    self.share_approved(*args, prepared=prepared)
                except (ValueError, OSError):
                    self.rooms[project].recovery_issue = "启动时部分已批准图纸未能恢复交接，请核对职责席位和交接记录。"

    def _apply_proposal(self, db, room, event, member, *, host_receive, replica_seq):
        project, roster = room["project"], room["roster"]
        data, kind, at = event["payload"], event["kind"], event["at"]
        key = store._identifier(data.get("id"), "KPR")
        if kind == "card.decided":
            _match(can_approve_knowledge(member), "仅主机或系统与架构负责人可以审批项目知识。")
        if replica_seq is not None:
            _undo_proposal(db, project, key)
        prior = _proposal(db, project, key)
        if kind == "card.proposed":
            _match(not prior and member["domains"], "提案编号重复或未取得职责域。")
            p = dict(id=key, fromMemberId=member["memberId"], fromName=member["name"],
                     fromDomain=member["domains"][0], comments=[], at=at)
        else:
            _match(prior and prior["state"] in ("needs_detail", "pending")
                   and data.get("previous") == prior["lastEventId"], "提案已变化，请核对最新内容。")
            p = dict(prior, comments=list(prior["comments"]))
            if kind == "card.supplemented":
                _match(_uploader(roster, member, p), "仅上传者或其职责域接手人可以补充项目知识。")
            note = _text(data.get("note"), 1000, "补充或审核说明", required=data.get("decision") != "approve")
            p["comments"].append(dict(memberId=member["memberId"], name=member["name"], at=at, note=note,
                                      decision=data.get("decision", "")))

        if kind == "card.decided":
            decision = data.get("decision")
            states = {"approve": "approved", "decline": "declined", "needs_detail": "needs_detail"}
            _need(type(decision) is str and decision in states, "项目知识审批决定无效。")
            fields = {"id", "previous", "decision", "note"}
            if decision == "approve":
                fields.update(("resolvedCardId", "resolvedRev", "allowConflict"))
                _need(type(data.get("allowConflict")) is bool, "请明确是否允许冲突。")
                resolved = store._identifier(data.get("resolvedCardId"), "K")
                rev = store._revision(data.get("resolvedRev"))
                # The publication must immediately precede this decision, including on a late join.
                if member["memberId"] == room["member"] and not member["isHost"] and replica_seq is None:
                    row = db.execute("SELECT body FROM collab_outbox WHERE project=? ORDER BY rowid DESC LIMIT 1",
                                     (project,)).fetchone()
                else:
                    row = db.execute("SELECT body FROM collab_events WHERE project=? AND seq=?",
                                     (project, room["last_seq"])).fetchone()
                last = json.loads(row[0]) if row else {}
                card = last.get("payload", {})
                retire = p["op"] == "retire"
                _match(last.get("kind") == "card.published" and last["memberId"] == member["memberId"]
                       and card["id"] == resolved and card["rev"] == rev
                       and card["state"] == ("retired" if retire else "active")
                       and (not retire or resolved == p["targetId"])
                       and (resolved != p["targetId"] or rev == p["baseRev"] + 1),
                       "提案未绑定本次发布的项目知识。")
                if host_receive and not retire and not data["allowConflict"]:
                    final = {k: card[k] for k in _CARD_FIELDS}
                    _match(self._audit_card_candidate(project, final, target_id=resolved)["verdict"] != "conflict",
                           _CONFLICT)
                p.update(resolvedCardId=resolved, resolvedRev=rev)
            _need(set(data) == fields, "项目知识审批字段无效。")
            p.update(state=states[decision], decisionNote=note)
        else:
            pmic_mode = getattr(self.core, "pmic_only", False)
            fields = {"op", "targetId", "targetCode", "baseRev", "reason", "card", "audit"}
            allowed_fields = set(fields)
            if pmic_mode or not host_receive:
                if "explicitRefIds" in data:
                    if not pmic_mode:
                        store._explicit_ref_ids(data["explicitRefIds"], (data.get("card") or {}).get("refs"))
                    allowed_fields.add("explicitRefIds")
                    if pmic_mode:
                        fields.add("explicitRefIds")
            if "provenanceTags" in data:
                raw_pt = data["provenanceTags"]
                _need(type(raw_pt) is list and len(raw_pt) <= 512 and all(type(t) is str for t in raw_pt),
                      "共享保密标记格式无效。")
                cleaned_pt = store._visibility_markers(t.strip() for t in raw_pt)
                _need(len(cleaned_pt) == len(set(t.strip() for t in raw_pt)) and "NDA:仅本机" not in cleaned_pt,
                      "共享保密标记无效。")
                allowed_fields.add("provenanceTags")
                fields.add("provenanceTags")
            extra = {"id"} if not prior else {"id", "previous", "note"}
            _need(set(data) == allowed_fields | extra, "项目知识提案字段无效。")
            content = {k: data[k] for k in fields}
            # Recheck client-supplied audits on the host. Replicas replay the accepted
            # audit unchanged, even if their private card numbers or intake version differ.
            if host_receive:
                values = dict(content)
                if values["op"] == "retire" and not values["card"]:
                    values.pop("card")
                _match(_dump(self._candidate(db, project, values, prior)) == _dump(content),
                       "查重结果或目标版本已变化，请重新核对。")
            needs_detail = data["audit"].get("verdict") in ("conflict", "needs_detail")
            p.update(content, state="needs_detail" if needs_detail else "pending")
        if not host_receive and replica_seq is None and not member["isHost"]:
            p["_confirmed"] = prior.get("_confirmed", prior) if prior else None
        p.update(updatedAt=at, lastEventId=event["eventId"])
        _save_proposal(db, project, p)

    def _apply(self, db, room, event, actor, *, host_receive=False, replica_seq=None):
        _need(
            type(event) is dict
            and set(event) == {"roomId", "eventId", "memberId", "at", "kind", "payload"}
            and event["roomId"] == room["room"]
            and event["memberId"] == actor
            and re.fullmatch(r"E-[0-9a-f]{32}", event["eventId"])
            and datetime.fromisoformat(_text(event["at"], 35, "事件时间")).tzinfo is not None,
            "事件身份或格式无效。",
        )
        pid, roster = room["project"], room["roster"]
        kind, data = event["kind"], event["payload"]
        _need(type(data) is dict and type(kind) is str, "未知事件。")
        if kind in _GEOMETRY_EVENTS:
            _require_public_geometry(data)
        self._protect(data)
        if kind == "seats.changed":
            _match(not host_receive and actor == room["host"], "成员不可改动席位。")
            _validate_roster(data, actor)
            db.execute("UPDATE collab_rooms SET roster=? WHERE project=?", (_dump(data), pid))
            _reconcile_takeovers(db, pid, data, event["at"])
            return
        member = roster.get(actor)
        _match(member, "发送方不在当前席位表。")
        if kind == "member.left":
            _apply_leave(db, pid, room["host"], roster, event)
            db.execute("UPDATE collab_rooms SET roster=? WHERE project=?", (_dump(roster), pid))
        elif kind in ("takeover.requested", "takeover.decided"):
            _apply_takeover(db, pid, room["host"], roster, event, host_receive=host_receive)
            if data.get("decision") == "approve":
                db.execute("UPDATE collab_rooms SET roster=? WHERE project=?", (_dump(roster), pid))
        elif kind in _PROPOSAL_EVENTS:
            self._apply_proposal(db, room, event, member, host_receive=host_receive, replica_seq=replica_seq)
        elif kind == "architecture.published":
            _check_architecture(data, member, event["at"],
                                pmic_only=bool(getattr(self.core, "pmic_only", False)), protect=self._protect)
        elif kind == "project.goal":
            _match(
                member["isHost"] or "architecture" in member["domains"], "只有主机或架构负责人可修订共同目标。"
            )
            current = _project(db, pid)
            _need(
                set(data) - {"prevGoalSha"} == {"name", "goal", "reason"} and data["name"] == current["name"],
                "共同目标字段无效。",
            )
            if "prevGoalSha" in data:
                previous = data["prevGoalSha"]
                _need(type(previous) is str and re.fullmatch("[0-9a-f]{64}", previous), "共同目标依据无效。")
                if host_receive and previous != _goal_sha(current["goal"]):
                    raise _GoalConflict("共同目标已有更新。")
            if room["last_seq"] >= room["initial_seq"]:
                self.store.receive_goal(db, pid, data["name"], data["goal"], data["reason"])
        elif kind == "material.published":
            _match(
                data["domain"] in member["domains"] and event["eventId"] == _event_id(data["id"]),
                "不能跨职责域交接图纸。",
            )
            if data.get("geometry") is not None:
                core_review.geometry_check(data["geometry"])
            self.gate.receive(pid, data, member)
        elif kind == "card.published":
            _match(data["domain"] in member["domains"], "不能跨职责域维护知识卡。")
            if host_receive:
                self._require_shareable_card(pid, data)
                self._require_publication_provenance(db, pid, data)
            if "takeoverId" in data:
                data = data.copy()
                _check_decision(db, pid, roster, actor, data.pop("takeoverId"), "approve")
            elif host_receive and not can_approve_knowledge(member) and store._revision(data["rev"]) > 1:
                _match(_shared_head(db, pid, data["id"]), _PROPOSE_FIRST)
            if replica_seq is not None and _card_conflicted(
                db, pid, data["id"], data["refs"], approver=can_approve_knowledge(member),
                compacted_ids=data.get("compactedIds", ()) if getattr(self.core, "pmic_only", False) else (),
            ):
                db.execute("INSERT INTO collab_conflicts VALUES(?,?,?)", (pid, replica_seq, data["id"]))
                return
            self._check_refs(db, pid, data["id"], data["refs"])
            if host_receive:
                _match(not self._blocked_checklist(db, pid, data), _UNSHARED_CHECKLIST)
            if replica_seq is not None:
                self._reconcile_direct_card(db, room, data)
            self._receive_card(db, pid, data, member)
            _record_card(db, pid, actor, data)
        elif kind in ("demand.opened", "demand.changed"):
            if replica_seq is None:
                _check_demand_pins(db, pid, data, allow_queued=not host_receive)
            sketch = data.get("proposalSketch")
            if isinstance(sketch, dict) and sketch.get("geometry") is not None:
                core_review.geometry_check(sketch["geometry"])
            if replica_seq is None:
                core_demand.apply(db, pid, roster, self.gate, member, event, live=True)
        else:
            raise ValueError("不支持的团队事件。")

    def _remember(self, nonce, stamp, now):
        # Persist authenticated request nonces through a restart for the whole skew window.
        with self.store._open(write=True) as db:
            db.execute("DELETE FROM collab_nonces WHERE until<?", (now,))
            _need(db.execute("SELECT count(*) FROM collab_nonces").fetchone()[0] < 32768, peer.INVALID)
            db.execute("INSERT INTO collab_nonces VALUES(?,?)", (nonce, stamp + 120))

    def _push(self, pid, actor, event):
        publication = None
        if set(event) == {"publication", "decision"}:
            publication, event = event["publication"], event["decision"]
            _need(type(publication) is dict and type(event) is dict
                  and publication.get("kind") == "card.published" and event.get("kind") == "card.decided"
                  and type(event.get("payload")) is dict and event["payload"].get("decision") == "approve"
                  and publication.get("eventId") != event.get("eventId"), "项目知识合入事件无效。")
        with self._receive_transaction(pid, event.get("kind") == "material.published") as db:
            room = _room(db, pid)
            _match(actor != room["host"] and event["memberId"] == actor, "推送者身份不符。")
            _match(actor in room["roster"] or event["kind"] == "member.left", "推送者身份不符。")
            old = db.execute(
                "SELECT seq,body FROM collab_events WHERE project=? AND event_id=?", (pid, event["eventId"])
            ).fetchone()
            if old:
                _match(old["body"] == _dump(event), "事件编号冲突。")
                if publication:
                    _match(db.execute("SELECT 1 FROM collab_events WHERE project=? AND seq=? AND body=?",
                                      (pid, old["seq"] - 1, _dump(publication))).fetchone(), "合入记录不符。")
                return old["seq"]
            _match(actor in room["roster"], "推送者身份不符。")
            if publication:
                _match(can_approve_knowledge(room["roster"][actor]), "无权批准合入项目知识。")
                _match(not db.execute("SELECT 1 FROM collab_events WHERE project=? AND event_id=?",
                                      (pid, publication["eventId"])).fetchone(), "项目知识已发布。")
                proposal = _open_proposal(db, pid, event["payload"].get("id"))
                if proposal["targetId"]:
                    _active_target(db, pid, proposal["targetId"], proposal["baseRev"])
                item = publication["payload"]
                if item["state"] == "active":
                    self._require_publication_provenance(db, pid, item, proposal=proposal)
                    if getattr(self.core, "pmic_only", False):
                        # Validate signed peer approvals before the publication replaces the shared head.
                        target = _shared_head(db, pid, item["id"])
                        if target:
                            op = proposal["op"] if proposal["targetId"] == item["id"] else "merge"
                            card = _card_fields(pid, {k: item[k] for k in _CARD_FIELDS})
                            source = proposal["card"] if op in ("revise", "merge") else None
                            checked = self._proposal_card(op, card, target, merge_source=source)
                            _need(checked == card, "项目规格基线修订须保留规格基线标签。")
                    self._validate_shared_refs(db, pid, item["id"], store._refs(item["refs"]))
                self._apply(db, room, publication, actor, host_receive=True)
                room["last_seq"] += 1
                _append(db, pid, room["last_seq"], publication)
            elif event.get("kind") == "card.decided":
                _need(type(event.get("payload")) is dict and event["payload"].get("decision") != "approve",
                      "批准提案须同时发布项目知识。")
            self._apply(db, room, event, actor, host_receive=True)
            seq = room["last_seq"] + 1
            _append(db, pid, seq, event)
        self._signal(pid)
        return seq

    def _poll(self, rt, actor, after, wait, *, leave_id=None):
        deadline = time.monotonic() + wait
        while True:
            _match(not rt.stop.is_set(), "协同已暂停。")
            with self.store._open() as db:
                room = _room(db, rt.project)
                through = room["last_seq"]
                released = actor not in room["roster"]
                if released:
                    # Ordinary polling ends immediately. A member still waiting for
                    # its exact exit receipt may finish replay up to that event only.
                    if not leave_id:
                        return dict(released=True)
                    leave = db.execute(
                        """SELECT seq FROM collab_events WHERE project=? AND event_id=?
                           AND json_extract(body,'$.kind')='member.left'
                           AND json_extract(body,'$.memberId')=?""", (rt.project, leave_id, actor)
                    ).fetchone()
                    if not leave or after >= leave["seq"]:
                        return dict(released=True)
                    through = leave["seq"]
                _match(after <= through, "协同游标越界。")
                remaining = deadline - time.monotonic()
                if after < through or remaining <= 0:
                    records, size = [], 0
                    for row in db.execute(
                        "SELECT seq,body FROM collab_events WHERE project=? AND seq>? AND seq<=? ORDER BY seq LIMIT 64",
                        (rt.project, after, through),
                    ):
                        size += len(row["body"].encode())
                        if records and size > peer.MAX_PACKET - 16384:
                            break
                        records.append(dict(seq=row["seq"], event=_replay_event(json.loads(row["body"]))))
                    online = [] if released else [
                        k for k in room["roster"] if time.monotonic() - rt.seen.get(k, -100) < 32
                    ]
                    return dict(events=records, online=online)
            self.changed.wait(remaining)

    def _receive(self, project, room, actor, path, packet, *, runtime=None):
        scope = room + "/" + actor + path
        with self.changed:
            self.keys.require_available()
            rt = self.rooms.get(project)
            _match(rt and (runtime is None or runtime is rt), peer.INVALID)
            _match(rt.room == room and rt.is_host and not rt.stop.is_set(), peer.INVALID)
            self.core._ensure_open(project)
            if path == peer.PAIR:
                return self._pair(rt, actor, scope, packet)
            key = self.keys.get(room, actor)
            body = peer.unseal(key, scope, packet, self._remember if path == peer.PUSH else rt.poll_nonces)
            with self.store._open() as db:
                current = _room(db, project)
            seated = actor in current["roster"]
            if seated:
                if time.monotonic() - rt.seen.get(actor, -100) > 32:
                    self._signal(project)
                rt.seen[actor] = time.monotonic()
            if path != peer.PUSH:
                after, wait = map(int, peer.POLL.fullmatch(path).groups())
                leave_id = None
                if "leaveId" in body:
                    leave_id = body.pop("leaveId")
                    _need(not seated and not wait and type(leave_id) is str
                          and re.fullmatch(r"E-[0-9a-f]{32}", leave_id), peer.INVALID)
                _need(body == dict(after=after, wait=wait), peer.INVALID)
                result = self._poll(rt, actor, after, wait, leave_id=leave_id)
            elif not seated and body.get("kind") != "member.left":
                result = dict(released=True)
            else:
                try:
                    result = dict(seq=self._push(project, actor, body))
                except (store.StorageError, design_gate.StorageError, model_router.VaultUnavailable,
                        peer.KeyringUnavailable):
                    result = dict(retry=True)
                except _GoalConflict:
                    result = dict(rejected=True, goalConflict=True)
                except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                    result = dict(rejected=True)
            self.keys.require_available()
        return peer.seal(key, peer.reply_scope(scope, packet), result)

    def _apply_replica(self, db, room, event, seq):
        # A global event may refer to a name already used by a private, offline object.
        # Keep the original, quarantine the conflict and its dependants, never stall unrelated work.
        pid, data = room["project"], event["payload"]
        try:
            self._apply(db, room, event, event["memberId"], replica_seq=seq)
        except design_gate.SubjectConflict:
            db.execute("INSERT INTO collab_conflicts VALUES(?,?,?)", (pid, seq, data["id"]))

    def _rebuild_demands(self, db, pid, *, restore_seats_only=False):
        # A later seat transfer or drawing revision must not invalidate a past delivery.
        # Replay published drawing pins without touching the design ledger. Decisions
        # move seats at their original position, not after all historical demands.
        room = _room(db, pid)
        db.execute("DELETE FROM collab_takeovers WHERE project=?", (pid,))
        materials = _PublishedMaterials()
        roster, quarantined = {}, set()
        if restore_seats_only:
            rows = db.execute(
                """SELECT seq,body FROM collab_events WHERE project=? AND json_extract(body,'$.kind') IN
                     ('seats.changed','member.left','takeover.requested','takeover.decided') ORDER BY seq""", (pid,)
            )
        else:
            db.execute("DELETE FROM collab_demands WHERE project=?", (pid,))
            conflicts = dict(db.execute("SELECT seq,object_id FROM collab_conflicts WHERE project=?", (pid,)))
            rows = db.execute(
                """SELECT seq,CASE json_extract(body,'$.kind') WHEN 'material.published'
                                THEN json_remove(body,'$.payload.geometry') ELSE body END
                   FROM collab_events
                   WHERE project=? AND json_extract(body,'$.kind') IN
                     ('seats.changed','member.left','takeover.requested','takeover.decided',
                      'material.published','demand.opened','demand.changed') ORDER BY seq""",
                (pid,),
            )
        for seq, body in _batches(rows):
            event = json.loads(body)
            data = event["payload"]
            if event["kind"] == "seats.changed":
                roster = data
                _reconcile_takeovers(db, pid, roster, event["at"])
            elif event["kind"] == "member.left":
                _apply_leave(db, pid, room["host"], roster, event)
            elif event["kind"].startswith("takeover."):
                _apply_takeover(db, pid, room["host"], roster, event)
            elif event["kind"] == "material.published":
                if seq in conflicts:
                    quarantined.add(conflicts[seq])
                else:
                    materials.publish(event)
            elif seq in conflicts or _demand_conflicted(data, quarantined) or _replay_event(event) is not event:
                # A later delivery can invalidate an earlier acceptance, on every replay.
                quarantined.add(data["id"])
                db.execute("DELETE FROM collab_demands WHERE project=? AND id=?", (pid, data["id"]))
                if seq not in conflicts:
                    db.execute("INSERT INTO collab_conflicts VALUES(?,?,?)", (pid, seq, data["id"]))
            else:
                core_demand.apply(db, pid, roster, materials, roster[event["memberId"]], event)

        if roster and roster != room["roster"]:
            room["roster"] = roster
            db.execute("UPDATE collab_rooms SET roster=? WHERE project=?", (_dump(roster), pid))
        # A join request was prepared from the receipt at initial_seq. In an earlier
        # batch neither the requester nor the intended owner may yet be seated.
        if restore_seats_only or room["last_seq"] < room["initial_seq"]:
            return

        # Push and poll run independently. A sent event is still optimistic until its echo arrives.
        # Keep advancing the log's material view in queue order: the local ledger may
        # already contain a newer approval than the one used by an earlier delivery.
        pending = db.execute(
            """SELECT event_id,CASE json_extract(body,'$.kind') WHEN 'material.published'
                                THEN json_remove(body,'$.payload.geometry') ELSE body END
               FROM collab_outbox o
               WHERE project=? AND state IN ('pending','sent')
                 AND json_extract(body,'$.kind') IN
                     ('material.published','demand.opened','demand.changed',
                      'takeover.requested','takeover.decided')
                 AND NOT EXISTS (SELECT 1 FROM collab_events e
                                  WHERE e.project=o.project AND e.event_id=o.event_id)
               ORDER BY o.rowid""",
            (pid,),
        )
        for event_id, body in _batches(pending):
            try:
                event = json.loads(body)
                if event["kind"] == "material.published":
                    materials.publish(event)
                elif event["kind"].startswith("demand."):
                    _match(not _demand_conflicted(event["payload"], quarantined), "需求关联的交接记录存在冲突。")
                    core_demand.apply(db, pid, room["roster"], materials, _me(room), event)
                else:
                    # Do not transfer a seat on the strength of a rejected
                    # publication. The owner can retry with a fresh bundle.
                    if event["kind"] == "takeover.decided":
                        _match(not db.execute(
                            """SELECT 1 FROM collab_auto_publications a JOIN collab_outbox o USING(project,event_id)
                               WHERE project=? AND parent_id=? AND state='blocked'""", (pid, event_id)
                        ).fetchone(), "接手资料未能交接。")
                    self._apply(db, room, event, room["member"])
                    room = _room(db, pid)
            except (store.StorageError, design_gate.StorageError, model_router.VaultUnavailable,
                    peer.KeyringUnavailable):
                raise
            except (ValueError, KeyError, TypeError, OverflowError, RecursionError, sqlite3.IntegrityError):
                db.execute(
                    "UPDATE collab_outbox SET state='blocked' WHERE project=? AND event_id=?", (pid, event_id)
                )
        return _block_orphan_publications(db, pid)

    def _ingest(self, rt, result):
        pid = rt.project
        _need(type(result["events"]) is list and type(result["online"]) is list, peer.INVALID)
        rt.seen = {key: time.monotonic() for key in result["online"]}
        if not result["events"]:
            return
        caught_up = gained_domain = received_architecture = False
        # Commit the poll batch, cursor, acknowledgements and projection together. Never
        # validate an edit against an intermediate state when its echo is in this batch.
        has_material = any(record["event"]["kind"] == "material.published" for record in result["events"])
        with self._receive_transaction(pid, has_material) as db:
            room = _room(db, pid)
            had_domains = bool(room["roster"].get(room["member"], {}).get("domains"))
            queued = {
                row[0] for row in db.execute(
                    """SELECT DISTINCT json_extract(body,'$.kind') FROM collab_outbox
                       WHERE project=? AND state IN ('pending','sent')""", (pid,)
                )
            }
            optimistic = any(kind.startswith("takeover.") for kind in queued)
            rebuild = optimistic or any(kind.startswith("demand.") for kind in queued)
            if optimistic:
                # Undo optimistic transfers before checking *any* event in this batch.
                # An earlier publication or another request can still target the old holder.
                self._rebuild_demands(db, pid, restore_seats_only=True)
            for record in result["events"]:
                event = _replay_event(record["event"])
                room = _room(db, pid)
                seq = room["last_seq"] + 1
                _match(seq == record["seq"], "同步序号不连续。")
                if event["kind"] in _GEOMETRY_EVENTS and event["payload"].get("quarantined") is True:
                    data = event["payload"]
                    prefix = "D" if event["kind"] == "material.published" else "DMD"
                    _need(set(data) == {"id", "quarantined"} and event["roomId"] == room["room"], peer.INVALID)
                    db.execute("INSERT INTO collab_conflicts VALUES(?,?,?)",
                               (pid, seq, store._identifier(data["id"], prefix)))
                    if event["memberId"] == room["member"]:
                        pending = db.execute("SELECT body FROM collab_outbox WHERE project=? AND event_id=?",
                                             (pid, event["eventId"])).fetchone()
                        _match(pending and _replay_event(json.loads(pending[0])) == event, peer.INVALID)
                        db.execute("DELETE FROM collab_outbox WHERE project=? AND event_id=?",
                                   (pid, event["eventId"]))
                elif event["memberId"] == room["member"]:
                    acknowledged = _echo_outbox_id(db, pid, event)
                    # Re-apply seat changes stripped above and any concurrent common goal
                    # in host order. Deferred card edits also wait for this acknowledgement.
                    if event["kind"] in ("project.goal", "member.left") or event["kind"].startswith("takeover."):
                        self._apply(db, room, event, room["member"])
                    elif event["kind"] in _PROPOSAL_EVENTS:
                        self._apply(db, room, event, room["member"], replica_seq=seq)
                    elif event["kind"] == "card.published":
                        decision = db.execute(
                            """SELECT json_extract(o.body,'$.payload.id') FROM collab_auto_publications a
                               JOIN collab_outbox o ON o.project=a.project AND o.event_id=a.parent_id
                               WHERE a.project=? AND a.event_id=? AND json_extract(o.body,'$.kind')='card.decided'""",
                            (pid, acknowledged),
                        ).fetchone()
                        if decision:
                            proposal = _proposal(db, pid, decision[0])
                            editor = dict(_me(room), name=proposal["fromName"])
                            self._receive_card(db, pid, event["payload"], editor)
                        elif (prior := _shared_head(db, pid, event["payload"]["id"])) and (
                            prior["rev"] + 1 == event["payload"]["rev"]
                        ):
                            self._confirm_direct_card(db, room, acknowledged, event["payload"], prior)
                        _record_card(db, pid, room["member"], event["payload"])
                    elif event["kind"] == "material.published":
                        # A subsequent transfer can already have changed the current
                        # seat. Use the publisher and immutable pin of this exact echo.
                        item = event["payload"]
                        with self.gate._open(write=True) as gate:
                            _match(gate.execute(
                                """UPDATE design_seats SET shared=1 WHERE project=? AND id=?
                                   AND origin='local' AND owner_id=? AND EXISTS (
                                       SELECT 1 FROM accepted a WHERE a.project=design_seats.project
                                       AND a.id=design_seats.id AND a.rev=? AND a.sha=?)""",
                                (pid, item["id"], room["member"], item["rev"], item["sha"]),
                            ).rowcount, "本机交接图纸与回声不符。")
                    db.execute(
                        "DELETE FROM collab_outbox WHERE project=? AND event_id=?", (pid, acknowledged)
                    )
                else:
                    self._apply_replica(db, room, event, seq)
                _append(db, pid, seq, event)
                kind = event["kind"]
                received_architecture |= kind == "architecture.published"
                if kind == "takeover.decided":
                    data = event["payload"]
                    if data["decision"] == "approve" and data["fromMemberId"] == room["member"]:
                        gained_domain = True
                if kind.startswith(("demand.", "takeover.")) or kind in (
                    "seats.changed", "member.left", "material.published"
                ):
                    rebuild = True
                caught_up = caught_up or seq == room["initial_seq"]
            blocked = rebuild and self._rebuild_demands(db, pid)
            room = _room(db, pid)
            member = room["roster"].get(room["member"])
            if not had_domains and member and member["domains"]:
                gained_domain = True
        if blocked:
            self._clear_blocked_marks(pid)
        if not member and room["last_seq"] >= room["initial_seq"]:
            self._released(rt)
            return
        if caught_up:
            rt.wake["push"].set()
        if caught_up or gained_domain:
            # A zero-seat join cannot claim pre-existing local designs until a transfer.
            self.gate.bind_existing(pid, self.identity(pid))
        if (caught_up or received_architecture) and room["last_seq"] >= room["initial_seq"]:
            self._seed_architecture(rt)
        self._signal(pid)

    def _released(self, rt):
        with self.store._open(write=True) as db:
            pid = rt.project
            for (key,) in db.execute(
                """SELECT id FROM collab_card_proposals WHERE project=?
                   AND json_type(data,'$._confirmed') IS NOT NULL""", (pid,)
            ).fetchall():
                _undo_proposal(db, pid, key)
            db.execute(
                "UPDATE collab_outbox SET state='blocked' WHERE project=? AND state IN ('pending','sent')", (pid,)
            )
            self._rebuild_demands(db, pid)
            _restore_goal(db, pid)
            room = _room(db, pid)
            db.execute("DELETE FROM collab_cards WHERE project=? AND member=?", (pid, room["member"]))
            cards = db.execute(
                """SELECT json_extract(body,'$.memberId'),json_extract(body,'$.payload') FROM collab_events
                   WHERE project=? AND json_extract(body,'$.kind')='card.published'
                   AND seq NOT IN (SELECT seq FROM collab_conflicts WHERE project=?) ORDER BY seq""", (pid, pid)
            )
            for actor, payload in _batches(cards):
                _record_card(db, pid, actor, json.loads(payload))
            if room["roster"].pop(room["member"], None):
                _reconcile_takeovers(db, pid, room["roster"], _now(), leaving=room["member"])
            db.execute("UPDATE collab_rooms SET roster=?, initial_seq=min(initial_seq,last_seq) WHERE project=?",
                       (_dump(room["roster"]), pid))
        # All exit paths converge here under the desk lock, after durable release.
        self.core._stop_exited_tasks(pid)
        self._clear_blocked_marks(pid)
        rt.connection_issue = "主机已释放本机全部席位，交接资料仅供查阅。"
        rt.interrupt()
        self._signal(rt.project)

    def _replicate(self, rt, room, lane):
        pid, client, delay = rt.project, None, 0.25
        wake = rt.wake[lane]
        while not rt.stop.is_set():
            try:
                with self.lock:
                    if rt.stop.is_set():
                        return
                    wake.clear()
                    self.keys.require_available()
                    if lane == "poll" and rt.architecture_pending:
                        self._seed_architecture(rt)
                        self._signal(pid)
                    if client is None:
                        key = self.keys.get(rt.room, room["member"])
                        client = peer.Client(
                            room["ip"],
                            room["port"],
                            rt.room,
                            room["member"],
                            key,
                            allow_loopback=self.allow_loopback,
                        )
                        rt.clients.append(client)
                    if lane == "push" and rt.unmark_issue:
                        self._clear_blocked_marks(pid)
                        if not rt.unmark_issue:
                            self._signal(pid)
                    with self.store._open(write=lane == "push") as db:
                        if lane == "push":
                            # Commit the intent before releasing the desk lock and
                            # before the first byte can leave this process.
                            row = db.execute(
                                """UPDATE collab_outbox SET attempted=1 WHERE rowid=(
                                       SELECT o.rowid FROM collab_outbox o JOIN collab_rooms USING(project)
                                       WHERE project=? AND state='pending' AND last_seq>=initial_seq
                                       ORDER BY o.rowid LIMIT 1
                                   ) RETURNING body,event_id""",
                                (pid,),
                            ).fetchone()
                            if row is not None:
                                packet = _outgoing_packet(db, pid, json.loads(row["body"]))
                        else:
                            after = _room(db, pid)["last_seq"]
                            # A retargeted replica may already be current. Confirm
                            # reachability before entering the first long poll.
                            wait = 20 if rt.online or not after else 0
                if lane == "push":
                    if row is None:
                        if rt.unmark_issue:
                            delay = _backoff(wake, delay)
                        else:
                            wake.wait(20)
                        continue
                    # Old outboxes predate the current extension allowlist. Use the
                    # normal permanent rejection path without sending any bytes.
                    if "kind" in packet and _replay_event(packet) is not packet:
                        result = dict(rejected=True)
                    else:
                        result = client.send(peer.PUSH, packet)
                    if result.get("retry"):
                        delay = _backoff(wake, delay)
                        continue
                else:
                    result = client.send(f"/peer/poll?after={after}&wait={wait}", dict(after=after, wait=wait))
                    if result.get("released"):
                        # A long poll can predate the leave command. Recheck the
                        # durable outbox before treating a release as host removal.
                        with self.lock, self.store._open() as db:
                            leave_id = _pending_leave(db, pid)
                        if leave_id:
                            self.keys.require_available()
                            result = client.send(f"/peer/poll?after={after}&wait=0",
                                                 dict(after=after, wait=0, leaveId=leave_id))
                with self.lock:
                    if rt.stop.is_set():
                        return
                    self.keys.require_available()
                    if result.get("released"):
                        self._released(rt)
                        return
                    if lane == "push":
                        state = "blocked" if result.get("rejected") else "sent"
                        _need(state == "blocked" or store._revision(result.get("seq")), peer.INVALID)
                        with self.store._open(write=True) as db:
                            events = (packet["publication"], packet["decision"]) if "publication" in packet else (packet,)
                            updated = db.executemany(
                                """UPDATE collab_outbox SET state=?, attempted=?
                                   WHERE project=? AND event_id=? AND state='pending'""",
                                [(state, int(state != "blocked"), pid, e["eventId"]) for e in events],
                            ).rowcount
                            if updated and state == "blocked":
                                event = events[-1]
                                if event["kind"] == "project.goal":
                                    if result.get("goalConflict") is True:
                                        self._save_goal_draft(db, pid, event["payload"])
                                    _restore_goal(db, pid)
                                elif event["kind"] == "card.published":
                                    card = event["payload"]
                                    prior = _shared_head(db, pid, card["id"])
                                    if prior and prior["rev"] + 1 == card["rev"]:
                                        self._save_conflict_draft(db, pid, card)
                                elif event["kind"] in _PROPOSAL_EVENTS:
                                    _undo_proposal(db, pid, event["payload"]["id"])
                                self._rebuild_demands(db, pid)
                        if state == "blocked":
                            self._clear_blocked_marks(pid)
                        self._signal(pid)
                    else:
                        self._ingest(rt, result)
                        if rt.stop.is_set():
                            return
                    if not rt.online or rt.connection_issue:
                        rt.online, rt.connection_issue = True, ""
                        self._signal(pid)
                    delay = 0.25
            except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError):
                with self.lock:
                    if rt.stop.is_set():
                        return
                    if rt.online or not rt.connection_issue:
                        rt.online, rt.connection_issue = False, "离线待同步，正在自动重连。请核对网络、席位和系统时钟。"
                        self._signal(pid)
                delay = _backoff(wake, delay)

    def _auto_bundle_handover(self, db, project, owner_me, *, transferring_domain, parent_id, takeover_id):
        retained = [k for k in owner_me["domains"] if k != transferring_domain]
        preferred_domain = retained[0] if retained else owner_me["domains"][0]
        bundled_cards = self._auto_share_cards(db, project, preferred_domain=preferred_domain,
                                               parent_id=parent_id, takeover_id=takeover_id)
        deferred_marks = self._auto_share_materials(db, project, owner_me, parent_id)
        return bundled_cards, deferred_marks

    def share_adopted(self, db, project, adopted) -> int:
        status = self.share_adopted_status(db, project, adopted)
        return status["sharedCount"] + status["queuedCount"]

    def share_adopted_status(self, db, project, adopted) -> dict:
        """Publish only this batch's approved project heads within its receipt transaction."""
        room = _room(db, project)
        if not can_approve_knowledge(_me(room)):
            return dict(sharedCount=0, queuedCount=0)
        selected = {item["id"]: item["rev"] for item in adopted
                    if item["library"] == "project" and item["state"] == "active"}
        count = len(self._auto_share_cards(db, project, selected=selected))
        if room["member"] == room["host"]:
            return dict(sharedCount=count, queuedCount=0)
        return dict(sharedCount=0, queuedCount=count)

    def _auto_share_cards(self, db, project, *, preferred_domain="", parent_id=None, takeover_id=None, selected=None):
        shared = {row[0] for row in db.execute("SELECT id FROM collab_cards WHERE project=?", (project,))}
        blocked = {
            row[0] for row in db.execute(
                """SELECT DISTINCT json_extract(body,'$.payload.id') FROM collab_outbox
                   WHERE project=? AND state='blocked' AND json_extract(body,'$.kind')='card.published'""",
                (project,),
            )
        }
        ready_shared = shared - blocked
        # Batch adoption has uncommitted heads. An independent read would still see drafts.
        view = self.core.view(project) if selected is None else self.store._snapshot(project, _db=db)
        graph = (self._sharing_graph(db, project, view=view, shared=ready_shared)
                 if getattr(self.core, "pmic_only", False) else None)
        # Room creation, seat handover and batch adoption all publish through this filter.
        cards = {
            c["id"]: c for c in view["cards"]
            if (selected is None or selected.get(c["id"]) == c["rev"])
            and c["id"] not in ready_shared and c["state"] == "active"
            and not c["stale"] and not c.get("peerReadOnly") and c.get("library") != "personal"
            and not self._is_local_only_card(project, c)
            and not self._blocked_checklist(db, project, c, graph)
        }
        parents = {key: {r["id"] for r in c["refs"]} for key, c in cards.items()}
        # on_store already published revisions of previously shared heads.
        bundled_cards = [] if selected is None else list(ready_shared.intersection(selected))
        for key in TopologicalSorter(parents).static_order():
            if key not in cards or not parents[key] <= ready_shared:
                continue
            card = cards[key]
            with _bundle_item(db, "aw_bundle_card"):
                self._protect(card.get("source", ""))
                self._publish_card(
                    db, project, key, card["rev"], preferred_domain=preferred_domain, parent_id=parent_id,
                    takeover_id=takeover_id, sharing_graph=graph
                )
                ready_shared.add(key)
                if key not in shared or selected is not None:
                    bundled_cards.append(key)
        return bundled_cards

    def _auto_share_materials(self, db, project, owner_me, parent_id):
        # A conflicting remote drawing can be quarantined locally and absent from
        # the design ledger, while its subject is already taken on the host.
        taken = set()
        if not owner_me["isHost"]:
            taken = {
                core_demand._subject(row[0]) for row in db.execute(
                    """SELECT DISTINCT json_extract(body,'$.payload.material.subject') FROM collab_events
                       WHERE project=? AND json_extract(body,'$.kind')='material.published'
                         AND json_extract(body,'$.memberId')!=?
                         AND json_extract(body,'$.payload.material.subject') IS NOT NULL""", (project, owner_me["memberId"])
                )
            }
        deferred_marks = []
        for item in self.gate.view(project):
            if (item["state"] == "approved" and item["isCurrent"] and item["origin"] == "local"
                    and not item["shared"] and item["ownerId"] == owner_me["memberId"]
                    and core_demand._subject(item["subject"]) not in taken
                    and not _material_committed(db, project, item["id"])):
                with _bundle_item(db, "aw_bundle_material"):
                    args = (project, item["id"], item["rev"], item["sha"])
                    prepared = self.check_material(*args)
                    self.publish_material(db, *args, prepared=prepared, defer_mark=True, parent_id=parent_id)
                    deferred_marks.append(args)
        return deferred_marks

    def _checked_sandbox(self, project, key, rev, sha):
        item = self.gate.sandbox_detail(project, key)
        _match_version(item, rev, sha, "本机沙盒稿已在其他窗口修改，请刷新后核对。")
        return item

    def _sandbox_sketch(self, project, d, *, envelope=None):
        # Export all fields from the same checked revision.
        raw_sb = self._checked_sandbox(project, d["sandboxId"], d.get("sandboxRev"), d.get("sandboxSha"))
        sketch = {key: raw_sb[key] for key in design_gate.SKETCH_FIELDS}
        if raw_sb.get("checks"):
            sketch["checks"] = raw_sb["checks"]
        base = raw_sb.get("baseHash") or raw_sb.get("basisSha")
        if base:
            sketch["baseHash"] = base
        if envelope is not None:
            _match(sketch == envelope, "本机沙盒稿已在其他窗口修改，请刷新后核对。")
        design_gate._check_sketch_size(sketch)
        return sketch

    def _command(self, db, room, d, deferred_marks):
        action, project = d["action"], room["project"]
        me = _me(room)
        if action in ("proposeCard", "supplementCardProposal", "decideCardProposal"):
            return self._proposal_command(db, room, me, d)
        if action == "collabSeat":
            self._seat(db, room, me, d)
        elif action == "collabPublishArch":
            return self._publish_architecture(db, project, me, d.get("rev"))
        elif action == "collabLeave":
            to = _leave_to(room["roster"], room["host"], me["memberId"], d.get("to", room["host"]))
            self._emit(db, project, "member.left", dict(to=to))
        elif action == "collabTakeoverRequest":
            payload = _takeover_request(room["roster"], me, d.get("domain"), d.get("note", ""))
            self._emit(db, project, "takeover.requested", payload)
            return dict(ok=True, id=payload["id"])
        elif action == "collabTakeoverDecide":
            decision = d.get("decision")
            event_id = "E-" + uuid.uuid4().hex
            ticket = _check_decision(db, project, room["roster"], me["memberId"], d.get("id"), decision)
            payload = dict(
                id=ticket["id"], domain=ticket["domain"], decision=decision,
                fromMemberId=ticket["fromMemberId"], ownerMemberId=me["memberId"],
                note=_text(d.get("note", ""), 500, "接手说明"), bundledCards=0, bundledMaterials=0,
            )
            if decision == "approve":
                self._protect(payload)
                cards, marks = self._auto_bundle_handover(
                    db, project, me, transferring_domain=ticket["domain"], parent_id=event_id, takeover_id=ticket["id"]
                )
                if cards or marks:
                    payload.update(bundledCards=len(cards), bundledMaterials=len(marks),
                                   bundledIds=cards + [args[1] for args in marks])
                deferred_marks.extend(marks)
            self._emit(db, project, "takeover.decided", payload, event_id)
            return dict(ok=True, id=ticket["id"], bundledCards=payload["bundledCards"],
                        bundledMaterials=payload["bundledMaterials"])
        elif action == "shareCard":
            head = next((c for c in self.core.view(project)["cards"] if c["id"] == d["id"]), None)
            if head:
                self._require_shareable_card(project, head)
            _match(
                head and (
                    (not head["stale"] and head["state"] == "active")
                    or (head.get("shared") and head["state"] == "retired")
                ),
                "请先核实现行知识卡及其依据。",
            )
            self._publish_card(db, project, d["id"], store._revision(d["rev"]))
        elif action == "shareMaterial":
            args = (project, d["id"], store._revision(d["rev"]), d["sha"])
            self.publish_material(db, *args, defer_mark=True)
            deferred_marks.append(args)
        elif action in ("createDemand", "collabCoSync"):
            _match(me["domains"], "请先取得职责域后再发起需求。")
            _need(type(d.get("demand")) is dict, "请补全协同需求单。")
            fields = dict(d["demand"])
            prepared = None
            if action == "collabCoSync" and d.get("materialId"):
                m = self.gate.detail(project, d["materialId"])
                _match_version(m, d.get("materialRev"), d.get("materialSha"), "发起图纸版本已变化，请刷新后重试。")
                _match(
                    m["state"] == "approved" and m["origin"] == "local" and m["isCurrent"]
                    and m["ownerId"] == me["memberId"] and m["domain"] == fields.get("fromDomain", me["domains"][0]),
                    "请选择发起职责域本人最新的已批准图纸。",
                )
                prepared = self.check_material(project, m["id"], m["rev"], m["sha"], record=m)
                fields["sourceMaterial"] = {k: m[k] for k in core_demand.PIN}
            sandbox_id = d.get("sandboxId") if action == "collabCoSync" else None
            unpinned = sandbox_id and d.get("sandboxRev") is None and d.get("sandboxSha") is None
            if sandbox_id:
                sketch = self.gate.sketch_envelope(project, sandbox_id) if unpinned else self._sandbox_sketch(project, d)
                _match(sketch["domain"] == fields.get("toDomain"), "随单推演示意稿的职责域须与目标职责域一致。")
                self._protect(sketch)
                fields["proposalSketch"] = sketch
            sketch = fields.get("proposalSketch")
            if isinstance(sketch, dict) and sketch.get("geometry") is not None:
                core_review.geometry_check(sketch["geometry"])
            if unpinned:
                # Unpinned clients use the gate's eight-field export. Only extend it if it still matches.
                fields["proposalSketch"] = self._sandbox_sketch(project, d, envelope=sketch)
                self._protect(fields["proposalSketch"].get("checks", []))
            payload = core_demand.prepare(db, project, fields, me)
            event_id = "E-" + uuid.uuid4().hex
            demand_gate = self.gate
            if prepared is not None:
                demand_gate = self._queue_demand_material(db, project, me, prepared, event_id, deferred_marks)
            _check_demand_pins(db, project, payload, allow_queued=True)
            if prepared is None and payload.get("sourceMaterial") is not None:
                source = self.gate.detail(project, payload["sourceMaterial"]["id"])
                _match(
                    source["ownerId"] == me["memberId"] and source["isCurrent"],
                    "请选择发起职责域本人最新的已批准图纸。",
                )
            self._emit(db, project, "demand.opened", payload, event_id, demand_gate=demand_gate)
            return dict(ok=True, id=payload["id"], code=payload["code"])
        elif action == "demand":
            demand = core_demand.get(db, project, d["id"])
            payload = dict(id=d["id"], op=d["op"], note=d.get("note", ""))
            if "verifiedMaterial" in d:
                payload["verifiedMaterial"] = d["verifiedMaterial"]
            core_demand.check_transition(demand, me, payload["op"], payload["note"], roster=room["roster"])
            if d.get("sandboxId"):
                _need(d["op"] in core_demand.SKETCH_OPS, "仅留言、补充资料或交接新版时可以附带沙盒稿。")
                _need(
                    d.get("sandboxRev") is not None and d.get("sandboxSha") is not None,
                    "请同时提供本机沙盒稿的修订号和指纹。",
                )
                sketch = self._sandbox_sketch(project, d)
                _match(
                    sketch["domain"] in (demand["fromDomain"], demand["toDomain"]),
                    "随单示意稿须属于需求双方的职责域。",
                )
                if sketch["geometry"] is not None:
                    core_review.geometry_check(sketch["geometry"])
                self._protect(sketch)
                payload["proposalSketch"] = sketch
            event_id = "E-" + uuid.uuid4().hex
            demand_gate = self.gate
            if d["op"] == "deliver":
                m = self.gate.detail(project, d["materialId"])
                _match(
                    m["state"] == "approved"
                    and m["domain"] == demand["toDomain"]
                    and m["ownerId"] == me["memberId"]
                    and m["origin"] == "local"
                    and m["isCurrent"],
                    "请选择本域最新的已批准图纸。",
                )
                prev = demand.get("resolvedMaterial") or demand["targetMaterial"]
                prev_item = self.gate.detail(project, prev["id"]) if prev else None
                core_demand.check_version(demand, m, previous_item=prev_item)
                self._protect(payload)
                args = (project, m["id"], m["rev"], m["sha"])
                prepared = self.check_material(*args, record=m)
                demand_gate = self._queue_demand_material(db, project, me, prepared, event_id, deferred_marks)
                payload["resolvedMaterial"] = {key: m[key] for key in core_demand.PIN}
            self._emit(db, project, "demand.changed", payload, event_id, demand_gate=demand_gate)
        else:
            raise ValueError("未知协同操作。")
        return dict(ok=True)

    def operate(self, d, *, _provenance_tags=(), _fingerprint=None):
        action, project = d["action"], d.get("projectId")
        allowed = ACTIONS[action] | {"action", "requestId", "projectId"}
        if getattr(self.core, "pmic_only", False) and action in ("proposeCard", "supplementCardProposal"):
            allowed.add("explicitRefIds")
        _need(set(d) <= allowed, "协同操作含未授权字段。")
        command = dict(d, provenanceTags=list(_provenance_tags)) if _provenance_tags else d
        if action == "collabAddresses":
            details = peer.local_address_details(allow_loopback=self.allow_loopback)
            return dict(addresses=[d["ip"] for d in details], addressDetails=details)
        if action == "collabClearCorruptKeys":
            return self._clear_corrupt_keys(d)
        if action in ("collabJoin", "collabInspect"):
            return self._join(d)
        if action == "collabInvite":
            return self._invite(project)
        if action in ("collabRebind", "collabRetarget"):
            with ExitStack() as cleanup:
                return self._rebind(d, cleanup)
        with self.lock:
            _need(not self.closed, "工作台正在关闭。")
            store._identifier(project, "P")
            self.core._ensure_open(project)
            if action in ("stageSandbox", "deleteSandbox"):
                self.core.reviews.project(project)
                if project in self.rooms:
                    with self.store._open() as db:
                        _me(_room(db, project))
                if action == "deleteSandbox":
                    return self.gate.delete_sandbox(
                        project, d["id"], d.get("requestId"), rev=d.get("rev"), sha=d.get("sha")
                    )
                proposal = d.get("proposal")
                _need(type(proposal) is dict, "请提交本机沙盒稿。")
                if proposal.get("geometry") is not None:
                    geometry, _ = design_gate._extract_geometry_source_meta(proposal["geometry"])
                    core_review.geometry_check(geometry)
                return self.gate.stage_sandbox(project, proposal, d.get("requestId"))
            if action == "collabHost":
                return self._host(d)
            if action != "collabPause":
                self.keys.require_available()
            rt = self.rooms.get(project)
            _match(rt, "请先开启团队协同。")
            if action == "collabSync":
                if not rt.stop.is_set():
                    rt.notify_workers()
                    return dict(ok=True)
            elif action == "collabPause":
                rt.interrupt()
                self._signal(project)
            else:
                rid = store._request_id(d["requestId"])
                fingerprint = _fingerprint or hashlib.sha256(peer.wire(d)).hexdigest()
                deferred_marks = []
                with self.store._open(write=True) as db:
                    prior = db.execute("SELECT * FROM requests WHERE request_id=?", (rid,)).fetchone()
                    if prior:
                        _match(prior["fingerprint"] == fingerprint, "本次请求编号已用于其他操作。")
                        answer = json.loads(prior["answer"])
                        pending = db.execute(
                            "SELECT member,pins FROM collab_pending_marks WHERE project=? AND request_id=?",
                            (project, rid),
                        ).fetchone()
                        if not pending:
                            return answer
                        member, deferred_marks = json.loads(pending["member"]), json.loads(pending["pins"])
                    else:
                        room = _room(db, project)
                        answer = self._command(db, room, command, deferred_marks)
                        db.execute("INSERT INTO requests VALUES(?,?,?)", (rid, fingerprint, _dump(answer)))
                        if deferred_marks:
                            member = _me(room)
                            db.execute(
                                "INSERT INTO collab_pending_marks VALUES(?,?,?,?)",
                                (project, rid, _dump(member), _dump(deferred_marks)),
                            )
                if deferred_marks:
                    self._finish_marks(project, rid, member, deferred_marks)
                return answer
        # Workers may need the desk lock to exit. Finish before rebinding the exclusive port.
        rt.finish()
        if action == "collabSync":
            with self.lock:
                _need(not self.closed, "工作台正在关闭。")
                self.core._ensure_open(project)
                if self.rooms.get(project) is rt:
                    with self.store._open() as db:
                        saved = _room(db, project)
                    _match(
                        saved["last_seq"] < saved["initial_seq"] or saved["member"] in saved["roster"],
                        "主机已释放本机席位。",
                    )
                    self._start(saved)
        return dict(ok=True)
