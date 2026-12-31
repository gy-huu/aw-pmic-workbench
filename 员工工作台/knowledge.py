"""Offline work-group materials. Use a snapshot, never hold a database lock here."""

from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

_ID = re.compile(r"W-[0-9]{1,16}", re.ASCII)
_LIMIT = 16 * 1024 * 1024
_BUSY = {"queued", "running", "waiting", "asking"}
_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
# Only public position identifiers may leave the ledger. Never export staff IDs,
# login names, role descriptions, owner strings or a user-supplied scope string.
_PUBLIC = frozenset(
    {
        "product",
        "product_change",
        "research",
        "feasibility",
        "tech_challenge",
        "architect",
        "design",
        "rd_interface",
        "rd_budget",
        "layout",
        "rd_floorplan",
        "rd_interconnect",
        "rd_power",
        "rd_loop",
        "rd_analog",
        "rd_protect",
        "rd_parasitic",
        "rd_pvt",
        "test",
        "knowledge",
        "knowledge_verify",
        "runtime",
        "ai_context",
    }
)
_PHASES = {"plan": "拆解", "work": "执行", "check": "复核", "summary": "汇总"}
_STATES = {
    "review": "待负责人决定",
    "approved": "本机已接收",
    "done": "AI 已交付",
    "stopped": "已停止",
    "failed": "失败",
    "blocked": "受阻",
}
_VALIDITY = {
    "superseded": "已被新部门包取代，仅供追溯",
    "stale": "所依据版本失效，仅供追溯",
    "missing": "无已保存成果",
    "review": "待负责人决定",
    "unresolved": "仍有复核问题",
    "incomplete": "未完成，旧稿仅供追溯",
    "delivered": "当前交付，仅供评阅",
    "accepted": "本机已接收当前稿",
    "unconfirmed": "缺少同版接收事件，待核对",
    "plan_only": "拆解计划仅存定位与指纹",
    "numeric_review": "当前版复算有差异或无法计算，待核对",
    "paused": "已暂停汇总，待核对",
    "scope_changed": "授权范围、岗位修订或任务包不一致",
    "inputs_changed": "复核或汇总对应的输入版本已变化",
    "revoked": "原授权已撤销，仅供追溯",
}
_EVENTS = {
    "assign": "分派",
    "question": "追问",
    "answer": "答复",
    "choice_question": "员工提问",
    "choice_answer": "工程师拍板",
    "resume": "继续执行",
    "agent_tool": "工具调用",
    "result": "交付",
    "feedback": "修订意见",
    "approve": "接收意见",
    "error": "出错",
    "stop": "停止",
    "retry": "重试",
    "supersede": "部门包已替换",
    "invalidate": "依据已失效",
    "authorize": "本机确认多岗授权",
    "pauseSummary": "汇总暂停",
    "summaryPaused": "汇总暂停",
    "continueSummary": "允许按本次复核额外汇总一次，保留未决项",
    "revoke": "原授权已撤销",
    "revokeAuthorization": "原授权已撤销",
}
# Initial assignment contains the full prompt. No source material or runtime logs.
_TEXT = {"question", "answer", "result", "feedback", "approve"}


class _Invalid(ValueError):
    pass


def _need(condition, message):
    if not condition:
        raise _Invalid(message)


def _number(value):
    return type(value) is int and 0 < value < 2**53


def _digest(value):
    return value.lower() if type(value) is str and _DIGEST.fullmatch(value) else None


def _checks(entry):
    if "checks" not in entry:
        return None
    checks = entry["checks"]
    _need(type(checks) is list, "复算记录格式异常，请核对台账")
    counters = {"pass": 0, "mismatch": 0, "invalid": 0}
    for item in checks:
        state = item.get("status") if type(item) is dict else None
        counters[state if type(state) is str and state in counters else "invalid"] += 1
    return counters


def _versions(mapping, allowed):
    if type(mapping) is not dict:
        return {}
    return {k: n for k, n in mapping.items() if k in allowed and _number(n)}


def _paused(task, entry):
    # In early ledgers the scheduler used a fixed feedback message for this gate.
    return entry["kind"] in ("pauseSummary", "summaryPaused") or (
        entry["kind"] == "feedback"
        and task.get("phase") == "check"
        and not entry.get("from_id")
        and type(entry.get("text")) is str
        and entry["text"].startswith("复核仍有明确缺陷，汇总已暂停")
    )


def _members(rows, tid, rev):
    _need(
        type(rows) is dict and type(tid) is str and _ID.fullmatch(tid),
        "请选择有效工作卡",
    )
    selected = rows.get(tid)
    _need(type(selected) is dict and selected.get("id") == tid, "未找到工作卡")
    _need(
        _number(rev) and type(selected.get("rev")) is int and selected["rev"] == rev,
        "工作卡版本已变化，请刷新后重试",
    )
    project, group = selected.get("project"), selected.get("group")
    _need(type(project) is str and project.strip(), "工作卡缺少项目归属")
    _need(group is None or type(group) is str, "工作组编号无效")
    members = {tid: selected}
    if group and group.strip():
        for key, task in rows.items():
            if (
                type(task) is not dict
                or task.get("project") != project
                or task.get("group") != group
            ):
                continue
            _need(
                type(key) is str and _ID.fullmatch(key) and key == task.get("id"),
                "组内工作卡编号无效",
            )
            members[key] = task
    for task in members.values():
        _need(_number(task.get("rev")), "组内工作卡版本无效")
        state = task.get("state")
        _need(state not in _BUSY, "工作组仍在执行、排队或等待，请稍后归档")
        _need(
            state in _STATES and type(task.get("history")) is list,
            "工作组状态或历史无效",
        )
    return members


def _validity(task, version, approved):
    kinds = {e["kind"] for e in task["history"]}
    if task.get("supersededBy") or "supersede" in kinds:
        return "superseded"
    if task.get("staleSource") or "invalidate" in kinds:
        return "stale"
    if task.get("summaryPaused"):
        return "paused"
    if {"revoke", "revokeAuthorization"} & kinds:
        return "revoked"
    if not version:
        return "missing"
    state = task["state"]
    if state in ("failed", "blocked", "stopped"):
        return "incomplete"
    if state == "review":
        return "review"
    if task.get("open_findings"):
        return "unresolved"
    if state == "approved":
        return "accepted" if approved else "unconfirmed"
    return "delivered"


def _safe_at(value):
    if (
        type(value) is not str
        or len(value) > 35
        or not re.fullmatch(r"[0-9T:+.Z-]+", value)
    ):
        return None
    try:
        return datetime.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _record(key, task, allowed):
    deps = task.get("deps", [])
    _need(type(deps) is list, "任务依赖格式无效")
    rec = dict(
        id=key,
        rev=task["rev"],
        state=task["state"],
        deps=[d for d in deps if d in allowed],
        events=[],
        versions=[],
    )
    source = task.get("source")
    if source in allowed:
        rec["source"] = source
        if _number(task.get("source_version")):
            rec["sourceVersion"] = task["source_version"]
    rec["externalLinksOmitted"] = bool(source and source not in allowed) or len(
        rec["deps"]
    ) != len(deps)
    if (key == task.get("group") or not (task.get("group") or "").strip()) and _digest(
        task.get("sourceDigest")
    ):
        rec["sourceDigest"] = _digest(task["sourceDigest"])
    if task.get("phase") in _PHASES:
        rec["phase"] = task["phase"]
    if task.get("phase") in ("check", "summary"):
        rec["reviewedVersions"] = _versions(task.get("reviewedVersions"), allowed)
        rec["summaryPaused"] = task.get("summaryPaused") is True
        if _number(task.get("summaryAuthorization")):
            rec["summaryAuthorization"] = task["summaryAuthorization"]
    # Scope the numeric locators to the exported packet without exposing its raw input.
    packet = task.get("packet")
    if type(packet) is dict and packet.get("schema") == "aw.department.task.v1":
        rec["evidence"] = {
            k: packet[k]
            for k in ("id", "rev", "topic", "round", "sourceSeq")
            if _number(packet.get(k))
        }
        fingerprint = packet.get("sha")
        if type(fingerprint) is str and re.fullmatch("[a-f0-9]{64}", fingerprint):
            rec["evidence"]["packetSHA"] = fingerprint
    return rec


def _scope(root, members):
    """Validate the original authorization, without consulting today's roster or any external service."""
    packet = root.get("packet")
    if type(packet) is not dict or packet.get("schema") != "aw.department.task.v1":
        return [], False
    seats = packet.get("collaborators")
    if type(seats) is not list or not 2 <= len(seats) <= 4:
        return [], False
    roles = [{"id": packet.get("worker"), "rev": packet.get("workerRev")}]
    for seat in seats:
        if type(seat) is not dict or set(seat) != {"id", "rev"}:
            return [], False
        roles.append({"id": seat["id"], "rev": seat["rev"]})
    if not all(
        type(r["id"]) is str and r["id"] in _PUBLIC and _number(r["rev"]) for r in roles
    ):
        return [], False
    scope = [r["id"] for r in roles]
    if len(set(scope)) != len(scope):
        return [], False
    fingerprint = _digest(packet.get("sha"))
    unsigned = {k: v for k, v in packet.items() if k != "sha"}
    raw = json.dumps(
        unsigned,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    if not fingerprint or sha256(raw.encode("utf8")).hexdigest() != fingerprint:
        return [], False
    grants = [entry for entry in root["history"] if entry["kind"] == "authorize"]
    authorized = (
        len(grants) == 1
        and grants[0].get("scope") == scope
        and _digest(grants[0].get("packetSHA")) == fingerprint
        and root.get("scope") == scope[1:]
        and all(
            card.get("collaborate") is True
            and card.get("packetRoot") == root["id"]
            and card.get("collaborationScope") == scope
            and card.get("phase") in _PHASES
            and (
                card.get("worker") in scope[1:]
                if card.get("phase") == "work"
                else card.get("worker") == scope[0]
            )
            and ("packet" not in card or card["packet"] == packet)
            for card in members.values()
        )
    )
    return roles, authorized


def _collaboration(members, records):
    index = {r["id"]: r for r in records}
    plans = [r for r in records if r.get("phase") == "plan"]
    gates = [r for r in records if r.get("phase") == "check"]
    summaries = [r for r in records if r.get("phase") == "summary"]
    work = [r for r in records if r.get("phase") == "work"]
    group = dict(
        scopeMatched=False,
        roles=[],
        availability="scope_changed",
        usableSummaryVersion=None,
    )
    if len(plans) != 1 or members[plans[0]["id"]].get("group") != plans[0]["id"]:
        return group
    root = members[plans[0]["id"]]
    roles, confirmed = _scope(root, members)
    group.update(root=root["id"], roles=roles, scopeMatched=confirmed)
    if roles:
        by_role = {role["id"]: role["rev"] for role in roles}
        for rec in records:
            role = members[rec["id"]].get("worker")
            if role in by_role:
                rec.update(worker=role, workerRev=by_role[role], packetRoot=root["id"])
    versions = {r["id"]: r["latestVersion"] for r in work}
    if len(gates) == 1:
        gate = gates[0]
        group.update(
            review=gate["id"],
            paused=gate["summaryPaused"],
            continuedForVersion=gate.get("summaryAuthorization"),
        )
    if len(summaries) == 1:
        group["summary"] = summaries[0]["id"]
    stopped = {r["validity"] for r in records}
    status = next((v for v in ("superseded", "stale", "revoked") if v in stopped), None)
    if not status and not confirmed:
        status = "scope_changed"
    if not status and group.get("paused"):
        status = "paused"
    if not status and (
        len(gates) != 1
        or len(summaries) != 1
        or len(work) != len(roles) - 1
        or {r["worker"] for r in work} != {r["id"] for r in roles[1:]}
        or any(r["validity"] in ("missing", "incomplete") for r in records)
    ):
        status = "incomplete"
    if not status:
        final = summaries[0]
        reviewed = {**versions, gate["id"]: gate["latestVersion"]}
        if not all(
            r["reviewedVersions"] == expected
            and set(r["deps"]) == set(expected)
            and members[r["id"]]["reviewedVersions"] == expected
            and not r["externalLinksOmitted"]
            for r, expected in ((gate, versions), (final, reviewed))
        ):
            status = "inputs_changed"
        elif any(r["numericReview"] for r in records):
            status = "numeric_review"
        elif any(r["openFindings"] for r in records):
            status = "unresolved"
        elif any(r["validity"] in ("review", "unconfirmed") for r in records):
            status = "review"
        else:
            status = final["validity"]
    group["availability"] = status
    if "summary" in group and status in ("accepted", "delivered"):
        group["usableSummaryVersion"] = index[group["summary"]]["usableVersion"]
    return group


def _collect(members, tid, rev):
    allowed = set(members)
    files = {}
    remaining = _LIMIT
    records = []
    manifest = dict(
        schema="aw.staff.archive.v1",
        selected=tid,
        rev=rev,
        localOnly=True,
        engineeringApproval=False,
        tasks=records,
    )
    guide = [
        "工作组材料归档  |  仅供本机复核，不可外传",
        f"选择卡 {tid}　卡片修订 r{rev}　范围 {len(members)} 张同项目工作卡",
        "本机接收只针对具体材料，不是工程验收、签核或操作授权。",
        "目录按工作卡编号排列，同一卡的事件按原始追加顺序编号。r 是工作卡修订，V 是交付物版本。",
        "index.json 可供程序读取。SHA256SUMS.txt 校验除清单本身外的各文件，摘要不证明作者身份。",
        "仅保留本组成果、追问答复、修订和接收意见。任务输入、附件、账号和模型运行回执不打包。",
        "交付正文中的复算附表按原稿保留，单独的复算明细只汇总数量。正文可能含敏感引用，未自动脱敏。状态只对应导出时的本机记录。",
    ]
    collaborative = any(
        t.get("collaborate")
        or any(type(e) is dict and e.get("kind") == "authorize" for e in t["history"])
        for t in members.values()
    )
    if collaborative:
        guide.append(
            "多岗拆解稿只存任务编号与指纹。授权范围按原任务包记录，当前岗位和交接权限请在团队台另行核对。"
        )
    lines_by_card = {}
    event_count = 0
    for key in sorted(members, key=lambda value: (int(value[2:]), value)):
        task = members[key]
        history = task["history"]
        event_count += len(history)
        _need(event_count <= 32768, "工作组历史过长，请分组归档")
        rec = _record(key, task, allowed)
        version, approval = 0, None
        lines = []
        for seq, entry in enumerate(history, 1):
            _need(
                type(entry) is dict and entry.get("kind") in _EVENTS,
                "存在无法识别的历史事件",
            )
            kind = entry["kind"]
            version += int(kind == "result")
            # A legacy approval can only be inferred when a single delivery exists.
            # Zero leaves an ambiguous event unbound in both the index and the guide.
            v = entry.get("version", 0 if kind == "approve" and version > 1 else version)
            _need(
                type(v) is int
                and 0 <= v <= version
                and (kind != "result" or v == version),
                "历史交付版号不连续，请核查台账",
            )
            event = dict(seq=seq, kind=kind, version=v)
            at = _safe_at(entry.get("at"))
            if at:
                event["at"] = at
            if entry.get("from_id") in allowed:
                event["from"] = entry["from_id"]
            pinned = _versions(entry.get("source_versions"), allowed)
            if pinned:
                event["inputs"] = pinned
            pause = _paused(task, entry)
            if pause:
                event["summaryPaused"] = True
            if kind == "authorize":
                if _digest(entry.get("packetSHA")):
                    event["packetSHA"] = _digest(entry["packetSHA"])
                if _number(entry.get("callLimit")):
                    event["callLimit"] = entry["callLimit"]
                if type(entry.get("scope")) is list:
                    event["roleCount"] = len(entry["scope"])
            if kind == "continueSummary" and entry.get("summaryId") in allowed:
                event["summaryId"] = entry["summaryId"]
            if kind == "approve" and v == version and v:
                approval = v
            checks = _checks(entry) if kind == "result" else None
            if kind in _TEXT and not pause:
                value = entry.get("text")
                _need(type(value) is str and "\0" not in value, "历史正文格式无效")
                _need(len(value) <= remaining, "工作组归档原文超过 16 MiB")
                _need(kind != "result" or value.strip(), "交付原文为空")
                raw = value.encode("utf-8")
                event["sha256"] = sha256(raw).hexdigest()
                if collaborative and rec.get("phase") == "plan" and kind == "result":
                    event["textOmitted"] = True
                else:
                    remaining -= len(raw)
                    _need(remaining >= 0, "工作组归档原文超过 16 MiB")
                    dest = (
                        f"tasks/{key}/v{v:04}.txt"
                        if kind == "result"
                        else f"tasks/{key}/events/e{seq:05}-{kind}.txt"
                    )
                    files[dest] = raw
                    event.update(file=dest, bytes=len(raw))
                if kind == "result":
                    record = {
                        k: event[k]
                        for k in (
                            "version",
                            "seq",
                            "file",
                            "sha256",
                            "bytes",
                            "textOmitted",
                        )
                        if k in event
                    }
                    if checks is not None:
                        record["checks"] = checks
                    rec["versions"].append(record)
            rec["events"].append(event)
            stamp = (at + "　") if at else ""
            number = f" V{v}" if v else ""
            label = "汇总暂停" if pause else _EVENTS[kind]
            desc = event.get(
                "file", "仅存拆解稿指纹" if event.get("textOmitted") else ""
            )
            lines.append(f"  {seq:05}　{stamp}{label}{number}　{desc}".rstrip())
            if checks is not None:
                lines.append(
                    f"    数值复算　通过 {checks['pass']} · 差异 {checks['mismatch']} · 无法计算 {checks['invalid']}"
                )
        valid = _validity(task, version, approval == version)
        latest = rec["versions"][-1].get("checks", {}) if version else {}
        rec["numericReview"] = bool(
            latest.get("mismatch")
            or latest.get("invalid")
            or (not latest and task.get("mathPending") is True)
        )
        if valid in ("accepted", "delivered") and rec["numericReview"]:
            valid = "numeric_review"
        if (
            collaborative
            and rec.get("phase") == "plan"
            and valid in ("accepted", "delivered")
        ):
            valid = "plan_only"
        rec.update(
            latestVersion=version or None,
            validity=valid,
            usableVersion=version if valid in ("delivered", "accepted") else None,
            acceptanceVersion=approval,
            openFindings=bool(task.get("open_findings")),
        )
        lines_by_card[key] = lines
        records.append(rec)
    if collaborative:
        group = _collaboration(members, records)
        manifest["collaboration"] = group
        roles = "、".join(f"{r['id']} v{r['rev']}" for r in group["roles"])
        guide.extend(
            [
                "原包岗位修订　" + (roles or "无法确认"),
                "原包与组内授权　" + ("一致" if group["scopeMatched"] else "待核对"),
                "组内汇总可用性　" + _VALIDITY[group["availability"]],
                "继续一次汇总仅允许形成带未决项的草稿。未解决问题仍需处理并重验。",
            ]
        )
        for rec in records:
            if rec.get("phase") == "summary" and not group["usableSummaryVersion"]:
                rec["usableVersion"] = None
                if rec["validity"] in ("accepted", "delivered"):
                    rec["validity"] = group["availability"]
    for rec in records:
        key = rec["id"]
        phase = _PHASES.get(rec.get("phase"), "")
        guide.extend(
            [
                "",
                f"{key}  r{rec['rev']}　{phase}　{_STATES[rec['state']]}　{_VALIDITY[rec['validity']]}",
                "  本组前置　" + ("、".join(rec["deps"]) or "无"),
            ]
        )
        if rec.get("sourceDigest"):
            guide.append("  已确认文字快照 SHA-256　" + rec["sourceDigest"])
        if rec.get("reviewedVersions"):
            guide.append(
                "  核对输入　"
                + "、".join(f"{k} V{n}" for k, n in rec["reviewedVersions"].items())
            )
        if rec["externalLinksOmitted"]:
            guide.append("  组外引用未收录。")
        guide.extend(lines_by_card[key] or ["  无历史记录。"])
    # A local acceptance on a summary must not conceal a separate unresolved review.
    pending = [
        r["id"]
        for r in records
        if r["openFindings"]
        or r["state"] == "review"
        or r["numericReview"]
        or r["validity"]
        in (
            "unconfirmed",
            "paused",
            "inputs_changed",
            "scope_changed",
            "numeric_review",
        )
    ]
    manifest["attention"] = pending
    if pending:
        guide.insert(2, "需复核的工作卡　" + "、".join(pending))
        guide.insert(
            3, "请逐项检查待决记录和未解决意见。接收汇总稿不会关闭其他卡的复核意见。"
        )
    manifest["textBytes"] = _LIMIT - remaining
    files["README.txt"] = ("\n".join(guide) + "\n").encode("utf8")
    files["index.json"] = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf8")
    files["SHA256SUMS.txt"] = "".join(
        f"{sha256(value).hexdigest()}  {key}\n" for key, value in sorted(files.items())
    ).encode("ascii")
    return files


def build_archive(rows, tid, rev):
    """Return (ZIP bytes, ASCII filename); no filesystem, database or network access."""
    try:
        members = _members(rows, tid, rev)
        files = _collect(members, tid, rev)
        out = BytesIO()
        with ZipFile(out, "w", compression=ZIP_DEFLATED, allowZip64=False) as archive:
            for name, data in sorted(files.items()):
                info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                archive.writestr(info, data)
        return out.getvalue(), f"AW-{tid}-r{rev}.zip"
    except _Invalid as exc:
        raise ValueError(str(exc)) from None
    except (
        ArithmeticError,
        AttributeError,
        TypeError,
        ValueError,
        KeyError,
        RecursionError,
    ):
        raise ValueError("工作记录格式异常，请先核对台账再归档") from None
