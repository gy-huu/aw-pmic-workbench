"""Project-only, deterministic continuation ZIP. No storage, model or file access."""

from collections import defaultdict, deque
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from io import BytesIO
import json
import re
from urllib.parse import unquote
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from core_store import (
    ARCHITECTURE_FILE,
    EXPORT_MAX_BYTES as _LIMIT,
    EXPORT_MAX_CARDS as _MAX_CARDS,
    EXPORT_MAX_REVISIONS as _MAX_REVISIONS,
    architecture_markdown,
    validate_revalidation,
)
import core_basis
import core_sysread
from design_gate import DOMAINS


_MAX_RUNS, _MAX_LINKS = 2048, 32768
_KINDS = {
    "rule": "现行规则",
    "target": "设计指标",
    "decision": "架构决定",
    "lesson": "可用经验",
    "counterexample": "反例与限制",
    "question": "待核问题",
    "evidence": "证据",
    "note": "项目记录",
}
_GROUPS = {**_KINDS, "draft": "待核草稿", "stale": "陈旧依据与受影响结论", "retired": "已撤回"}
_FLOWS = {"technical": "技术研究", "design": "技术与研发", "distill": "知识整理"}
_ROLES = frozenset(
    (
        "research",
        "feasibility",
        "tech_challenge",
        "architect",
        "design",
        "layout",
        "rd_interface",
        "rd_budget",
        "rd_floorplan",
        "rd_interconnect",
        "knowledge",
        "knowledge_verify",
        "lead",
        "test",
        "review",
        "delivery",
    )
)
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_SENSITIVE = re.compile(
    r"AW12@[0-9.]+:\d+/R-[a-f0-9]{32}/[a-f0-9]{32}|"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\bbearer\s+\S+|https?://[^\s/]+@"
    r"|AIza[a-z0-9_-]{24,}"
    r"|(?<![a-z0-9_-])sk-(?:proj-)?[a-z0-9_-]{12,}"
    r"|(?<![a-z0-9_-])(?:github_pat_|gh[pousr]_|xox[baprs]-)[a-z0-9_-]{8,}"
    r"|(?:会话尾号|模型回执|执行回执|私钥|X-AW-Token|X-AW-Session|X-Demo)[ \t]*+\S+"
    r"|awdesk_[0-9]+\s*=\s*\S+|/entry#[DM]\.[a-z0-9_-]+|job\|W-\d+\|\d+\|[0-9a-f]{64}\|"
    r"|(?:aw\.department\.(?:task|result)\.v\d+)|(?:ssh|ftp)://[^\s/]+@"
    r"""|(?:input_tokens|output_tokens|proof|receipt)["']?\s*[:=]\s*\S"""
    r"|(?:access[_-]?token|refresh[_-]?token|token|api[ _-]?key|secret|password|passwd|"
    r"authorization|cookie|session[_-]?id|thread[_-]?id|密钥|口令|密码|令牌|凭据)"
    r"""["']?\s*[:=]\s*\S"""
    r"|%userprofile%|%localappdata%|%appdata%|%temp%|\$home[\\/]|(?:akia|asia)[a-z0-9]{16}"
    # Only a standalone single-letter ratio (A:/B) is exempt from the drive test.
    r"""|[a-z]:\\|(?<![a-z])[a-z]:/(?![a-z](?=$|[\s,;，。；、)】）\]》〉〕」』”’"']|\.(?=\s|$)))"""
    r"|file:[\\/]|\\\\[^\\\s]+\\|(?<![:/])//[^/\s]+/|~[\\/]|\.\.[\\/]|(?<!\w)\.[\\/]",
    re.IGNORECASE,
)
_NET_END = r"""(?=$|[\s,;:，。；、)】）\]"'\x60》〉〕」』”’])"""
_INSTANCE = r"[a-z0-9_]+(?:<\d+>|\[\d+\])*"
_UNIX_PATH = re.compile(
    # A slash hierarchy alone is also a chip object name. Require an OS root
    # or a directory and file extension. Bare /BOOT and /1.8V are chip notation.
    r"""(?:^|[\s,:;=，。；、("'【《〈（〔「『`‘“\[{<])/"""
    # Only complete, uppercase two-function pins are exempt, never /boot/... or /BOOT/RST/file.
    rf"(?!(?-i:(?:SYS|BOOT|RUN|DATA)/[A-Z0-9_]+){_NET_END})(?:"
    r"(?:home|users|root|tmp|private|mnt|var|opt|etc|srv|volumes|usr|bin|sbin|dev|proc|"
    r"lib(?:32|64)?|media|storage|workspace|applications|scratch)(?:/|(?=\s|$))"
    r"|(?:sys|boot|run|data|system|export)/"
    # A terminal such as /I_BUCK/M_HS.g is not an extension. OS roots above take precedence.
    rf"|(?!(?:{_INSTANCE}/)+{_INSTANCE}\.(?-i:[gdsb]){_NET_END})"
    r"(?!/)(?:[^\s/]+/)+[^\s/]*\.[a-z][a-z0-9_-]*)",
    re.IGNORECASE,
)
_MARKUP = str.maketrans({c: f"&#{ord(c)};" for c in "\\<>&[](){}*_~!#|\x60:"})
_SCHEMA = "aw.core.export.v1"


class _Invalid(ValueError):
    pass


def _need(condition, message="续接资料不完整或格式错误，请重新核对项目。"):
    if not condition:
        raise _Invalid(message)


def _string(value, limit, required=False):
    _need(
        type(value) is str
        and len(value) <= limit
        and not _BAD.search(value)
        and (not required or value.strip()),
        "文字缺失、过长或含无效控制字符。",
    )
    return value


_CHANGES = {
    "kind": "类别",
    "state": "状态",
    "title": "标题",
    "body": "正文",
    "scope": "范围",
    "source": "来源",
    "tags": "标签",
    "refs": "引用修订",
    "pinned": "固定标记",
}
_STATUS = {
    "waiting": "等待前置",
    "queued": "排队中",
    "running": "执行中",
    "asking": "待工程师拍板",
    "blocked": "受阻",
    "done": "已交付",
    "review": "待裁决",
    "approved": "已接收",
    "stopped": "已停止",
    "failed": "失败",
    "stale": "已过期",
    "paused": "暂停",
    "ready": "就绪",
    "cancelled": "已取消",
    "pending": "待处理",
    "completed": "已结束",
}
_STATES = tuple(_STATUS)


def _number(n, *, zero=False):
    _need(type(n) is int and (0 if zero else 1) <= n < 2**53, "修订号或版本号无效。")
    return n


def _id(value, prefix):
    pattern = r"W-[0-9]{1,16}" if prefix == "W" else prefix + r"-[0-9a-f]{32}"
    _need(type(value) is str and re.fullmatch(pattern, value), "项目、卡片或任务编号无效。")
    return value


def _date(value):
    _need(type(value) is str and re.fullmatch(r"[0-9TZ:+.\-]{10,35}", value), "时间格式无效。")
    datetime.fromisoformat(value)
    return value


def _belongs(row, project):
    _need(
        type(row) is dict
        and row.get("projectId", project) == project
        and row.get("coreProject", project) == project,
        "检测到跨项目记录，已停止导出。",
    )


def _private(s, *, receipt_path=False):
    # Keep a single active-low pin after a fullwidth colon distinct from a drive path.
    if "：" in s:
        s = re.sub(r"""(?<=[A-Za-z])：(?=/[A-Z0-9_]{1,16}(?=$|[\s,;，。；、)】）\]》〉〕」』”’"']))""", "： ", s)
    folded = core_sysread.normalized_for_scan(s)
    # Check the original spelling and each of up to three decoded forms.
    for depth in range(4):
        if _SENSITIVE.search(folded):
            return True
        if receipt_path and folded:
            # A whole validated relative path may contain "lib", "data" or "system".
            # Revalidate every decoded form before exempting it from free-text root detection.
            try:
                if folded.lstrip().startswith(("/", "\\", "~")) or core_sysread.relative(folded) != folded:
                    return True
            except ValueError:
                return True
        elif _UNIX_PATH.search(folded):
            return True
        if "%" not in folded:
            return False
        if depth == 3:
            break
        decoded = core_sysread.normalized_for_scan(unquote(folded))
        if decoded == folded:
            return False
        folded = decoded
    # A receipt still changing beyond the decoding limit has no verified relative spelling.
    return receipt_path


def _private_material(value):
    """Scan the actual string values before JSON escaping changes their boundaries."""
    if isinstance(value, dict):
        return any(_private_material(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_private_material(item) for item in value)
    return isinstance(value, str) and _private(value)


class _Budget:
    def __init__(self):
        self.bytes = _LIMIT
        self.links = _MAX_LINKS

    def text(self, value, maximum, required=False, *, field, receipt_path=False):
        s = _string(value, maximum, required)
        self.bytes -= len(s.encode("utf8"))
        _need(self.bytes >= 0, "知识正文超过 16 MiB，请分项目整理。")
        _need(not _private(s, receipt_path=receipt_path), f"{field}疑似含凭据、会话标识或本机路径，请先脱敏再导出。")
        return s

    def refs(self, raw, project, limit):
        _need(type(raw) is list and len(raw) <= limit, "引用数量超限或格式错误。")
        self.links -= len(raw)
        _need(self.links >= 0, "引用总数超限，请分项目整理。")
        seen, out = set(), []
        for ref in raw:
            _belongs(ref, project)
            key = _id(ref["id"], "K")
            _need(key not in seen, "同一条记录重复引用了知识卡。")
            seen.add(key)
            out.append(dict(id=key, rev=_number(ref["rev"])))
        return out


def _project(view, budget):
    _need(type(view) is dict and type(view.get("project")) is dict, "请先选定一个项目。")
    p = view["project"]  # Never inspect view.projects, even to count it.
    key = _id(p["id"], "P")
    project = dict(
        id=key,
        name=budget.text(p["name"], 80, True, field="项目名称"),
        goal=budget.text(p["goal"], 12000, field="项目目标"),
        rev=_number(p["rev"]),
    )
    raw = view["projectHistory"]
    _need(type(raw) is list and len(raw) == project["rev"] <= _MAX_REVISIONS, "项目目标历史不完整。")
    goals = []
    for n, g in enumerate(raw, 1):
        _belongs(g, key)
        _need(_number(g["rev"]) == n, "项目目标版本不连续。")
        goals.append(
            dict(
                rev=n,
                goal=budget.text(g["goal"], 12000, field=f"项目目标 r{n}"),
                at=_date(g["at"]),
                reason=budget.text(g["reason"], 1000, field=f"项目目标 r{n} 的修订原因"),
            )
        )
    _need(project["goal"] == goals[-1]["goal"], "项目目标已变化，请刷新快照。")
    return project, goals, _number(view["version"])


def _pin(ref):
    return ref["id"], ref["rev"]


def _label(card):
    return f"{card['code']}@r{card['rev']}"


def _fields(c):
    return tuple(
        c.get(k)
        for k in (
            "projectId",
            "id",
            "rev",
            "code",
            "library",
            "state",
            "origin",
            "kind",
            "pinned",
            "body",
            "title",
            "scope",
            "source",
            "tags",
            "reason",
            "at",
            "sourceKey",
            "revalidatedRev",
            "peerReadOnly",
            "shared",
            "origin_member",
            "remoteCode",
            "remoteDomain",
            "remoteAuthor",
            "sharedFromRev",
            "localThroughRev",
            "refs",
            "revisions",
            "stale",
        )
    )


def _cards(view, raw_history, project, version, budget):
    current = view["cards"]
    _need(
        type(current) is list
        and type(raw_history) is dict
        and len(current) == len(raw_history) <= _MAX_CARDS,
        "卡片历史范围不一致或超过 4096 张。",
    )
    pid = project["id"]
    nodes, heads, origins, codes = {}, {}, {}, set()
    graph = TopologicalSorter()
    total = 0
    body_chars = 0
    for head in current:
        _belongs(head, pid)
        key = _id(head["id"], "K")
        code = head["code"]
        _need(
            type(code) is str
            and re.fullmatch(r"[KM][0-9]{3,12}", code)
            and key not in heads
            and code not in codes,
            "知识卡编号重复或无效。",
        )
        codes.add(code)
        library = "personal" if code.startswith("M") else "project"
        history = raw_history.get(key)
        last = _number(head["rev"])
        first = 1
        remote = None
        local_through = _number(head.get("localThroughRev", 0), zero=True)
        if head.get("peerReadOnly") is True:
            published = _number(head["sharedFromRev"])
            first = 1 if local_through else published
            remote = dict(sharedFromRev=published, origin_member=_id(head["origin_member"], "M"),
                          remoteCode=_string(head["remoteCode"], 13, True), peerReadOnly=True, shared=True)
            _need(re.fullmatch(r"K[0-9]{3,12}", remote["remoteCode"])
                  and library == "project" and head.get("shared") is True
                  and (local_through or (head["origin"] in ("human", "worker") and not head.get("sourceKey"))),
                  "共享卡身份不完整。")
        _need(type(history) is list and history and len(history) == last - first + 1, "卡片版本历史不完整。")
        if local_through:
            _need(remote and published <= local_through < last and history[local_through - 1]["state"] == "active",
                  "负责人合入前的本机版本不完整。")
        total += len(history)
        _need(total <= _MAX_REVISIONS, "卡片修订总数超过 8192。")
        # Bound input before constructing sets or comparing repeated long values.
        for c in history:
            _belongs(c, pid)
            _need(type(c["body"]) is str and len(c["body"]) <= 32000)
            body_chars += len(c["body"])
            _need(body_chars <= _LIMIT, "历史正文规模超过 16 MiB，请先分项目整理。")
        _need(
            type(head["stale"]) is bool
            and type(head["pinned"]) is bool
            and _fields(head) == _fields(history[-1]),
            "最新修订与快照不一致，请刷新重试。",
        )
        origins[key] = _string(head.get("sourceKey", ""), 512)
        approved_text = {
            _string(c["body"], 32000, True)
            for c in history
            if c.get("origin") == "worker" and c.get("state") == "active"
        }
        revalidated = None
        for n, c in enumerate(history, first):
            _belongs(c, pid)
            if remote and n > local_through:
                # A new editor may change name and domain, but not the publication identity.
                _need(all(type(c.get(k)) is type(v) and c[k] == v for k, v in remote.items())
                      and c.get("localThroughRev", 0) == local_through
                      and c["remoteDomain"] in DOMAINS and c["state"] != "draft",
                      "共享卡版本不属于同一作者或包含未核实内容。")
            else:
                _need(not c.get("peerReadOnly") and not c.get("localThroughRev"), "本机卡片版本身份不一致。")
            _need(
                c["projectId"] == pid
                and c["id"] == key
                and _number(c["rev"]) == n
                and c["code"] == code
                and c.get("library", library) == library
                and c.get("sourceKey", "") == origins[key]
                and c["origin"] == head["origin"]
                and c["origin"] in ("human", "worker")
                and _number(c.get("revisions", last)) == last,
                "历史含跨项目数据、错卡或不连续版本。",
            )
            _need(
                c["kind"] in _KINDS
                and c["state"] in ("draft", "active", "retired")
                and type(c["pinned"]) is bool
                and type(c["stale"]) is bool
                and not (n < last and c["state"] == "retired"),
                "知识卡状态或类型不一致。",
            )
            refs = budget.refs(c["refs"], pid, 64)
            _need(all(r["id"] != key for r in refs), "不能引用本卡。")
            # Only a recorded revalidation can end a receipt's live dependency.
            # Its locator stays immutable across the whole revision series.
            if c.get("revalidatedRev") != revalidated:
                _need(
                    _number(c.get("revalidatedRev")) == n > 1
                    and c["origin"] == "worker"
                    and c["state"] != "retired",
                    "人工重验基线不完整。",
                )
                try:
                    validate_revalidation(c)
                except ValueError as exc:
                    raise _Invalid(f"{code}@r{n} 的人工重验基线不完整。{exc}") from None
                revalidated = n
            location = f"{code}@r{n} 的"
            # Keep the version node and pins. Never promote an unreviewed AI draft to document text.
            withheld = (
                c["origin"] == "worker"
                and c["state"] != "active"
                and _string(c["body"], 32000, True) not in approved_text
            )
            item = dict(
                projectId=pid,
                id=key,
                code=code,
                library=library,
                rev=n,
                revisions=last,
                kind=c["kind"],
                state=c["state"],
                origin=c["origin"],
                pinned=c["pinned"],
                at=_date(c["at"]),
                refs=refs,
                stale=c["stale"] or bool(c.get("staleReasons")) or n != last,
                reason=budget.text(c["reason"], 1000, field=location + "修订原因"),
                bodyOmitted=withheld,
            )
            if remote and n > local_through:
                item.update(remote, remoteDomain=c["remoteDomain"],
                            remoteAuthor=budget.text(c["remoteAuthor"], 40, True, field=location + "共享卡作者"))
            if revalidated:
                item["revalidatedRev"] = revalidated
            if withheld:
                item.update(title="", body=None, scope="", tags=[], source="", sourceOmitted=True)
            else:
                _need(type(c["tags"]) is list and len(c["tags"]) <= 24, "标签无效。")
                # Older draft copies could overflow the editor limit. Keep their revision
                # trace without exporting a partial source or exposing private suffixes.
                source = c["source"]
                _need(type(source) is str)
                omitted = len(source) > 2000 or _private(_string(source, 2000))
                item.update(
                    body=budget.text(c["body"], 32000, True, field=location + "正文"),
                    title=budget.text(c["title"], 160, True, field=location + "标题"),
                    scope=budget.text(c["scope"], 2000, field=location + "适用范围"),
                    tags=[budget.text(t, 40, True, field=location + "标签") for t in c["tags"]],
                    source="" if omitted else budget.text(source, 2000, field=location + "来源"),
                    sourceOmitted=omitted,
                )
            markers = sorted({
                t.strip() for group in (c.get("provenanceTags"), head.get("provenanceTags") if n == last else ())
                for t in (group or ())
                if isinstance(t, str) and (t.strip() == "NDA:仅本机" or t.strip()[:4].casefold() == "pdk:")
            })
            if markers:
                item["provenanceTags"] = markers
            item["changedFields"] = (
                [field for field in _CHANGES if item[field] != nodes[key, n - 1][field]] if n > first else []
            )
            nodes[key, n] = item
            graph.add((key, n), *(_pin(r) for r in refs))
        heads[key] = nodes[key, last]
    omitted = _number(view.get("omittedPersonalRevisions", 0), zero=True)
    _need(version == total + project["rev"] + omitted, "项目版本与修订总数不一致，请重新读取快照。")
    # A direct caller may have passed the full interactive view. Never pack
    # private notes unless a project revision actually depends on them.
    private = {key for key, head in heads.items() if head["library"] == "personal"}
    if private:
        pending = [pin for pin in nodes if pin[0] not in private]
        seen = set()
        while pending:
            pin = pending.pop()
            if pin in seen or pin not in nodes:
                continue
            seen.add(pin)
            key, rev = pin
            if key in private and rev > 1:
                pending.append((key, rev - 1))
            pending.extend(_pin(ref) for ref in nodes[pin]["refs"])
        _need(nodes.keys() <= seen, "快照包含未引用的本人知识，请重新读取项目导出快照。")
    return heads, nodes, origins, graph


def _propagate(nodes, origins, steps):
    """Close over exact card pins and run IDs, including cycles through job outputs."""
    children = defaultdict(list)
    affected = set()
    for pin, card in nodes.items():
        if card["stale"] or card["state"] != "active" or card["kind"] == "question":
            affected.add(pin)
        for ref in card["refs"]:
            children[_pin(ref)].append(pin)
        link = _source_link(origins[card["id"]], steps)
        if link:
            card["sourceLink"] = link
            if card.get("revalidatedRev"):
                link["historical"] = True
            else:
                children[link["runId"]].append(pin)
                if link["needsReview"]:
                    affected.add(pin)
    for run, step in steps.values():
        if run["stale"]:
            affected.add(run["id"])
        for ref in step["coreRefs"] + step["coreDynamicRefs"]:
            children[_pin(ref)].append(run["id"])

    pending = deque(affected)
    while pending:
        for child in children.get(pending.popleft(), ()):
            if child not in affected:
                affected.add(child)
                pending.append(child)

    for run, step in steps.values():
        run["stale"] = run["id"] in affected
        step["reviewRefs"] = list(dict.fromkeys(
            _label(nodes[_pin(r)]) for r in step["coreRefs"] + step["coreDynamicRefs"] if _pin(r) in affected
        ))
        if step["reviewRefs"]:
            step["needsReview"] = True
    for card in nodes.values():
        link = card.get("sourceLink")
        if link and link["runId"] in affected:
            link["needsReview"] = True


def _classify(heads, nodes, graph):
    # Validate by immutable revision, not just card ID. Old links never float to new content.
    for node in graph.static_order():
        _need(node in nodes, "引用指向缺失修订或项目外知识。")
        c = nodes[node]
        latest = heads[c["id"]]
        why = []
        link = c.get("sourceLink")
        if link and link["needsReview"] and not link.get("historical"):
            why.append(f"来源工作卡 {link['stepId']} 的 V{link['resultVersion']} 需重新核对。")
        if c is not latest:
            why.append(f"现为 {_label(latest)}，旧版仅供追溯。")
        if c["state"] == "retired":
            why.append("本版已撤回。")
        for r in c["refs"]:
            parent = nodes[_pin(r)]
            target = heads[parent["id"]]
            if parent is not target or target["state"] != "active":
                why.append(f"{_label(parent)} 不再适用，当前 {_label(target)}。")
                route = [_label(parent)]
            elif parent["stale"] or parent["kind"] == "question":
                why.append(f"{_label(parent)} 仍需复核。")
                route = parent.get("reviewPath", [_label(parent)])
            else:
                continue
            # One bounded example per node. All exact edges are retained in refs.
            if "reviewPath" not in c:
                c["reviewPath"] = [_label(c)] + (
                    route if len(route) <= 15 else route[:13] + ["…", route[-1]]
                )
        if c["stale"] and not why:
            why.append(
                "来源工作已变化，须复核交付及依据。"
                if c["origin"] == "worker"
                else "来源快照标记为陈旧，请复核旧版依据。"
            )
        c["stale"] = bool(why)
        c["staleReasons"] = why
        c["section"] = (
            "retired"
            if c["state"] == "retired"
            else "stale"
            if why
            else "draft"
            if c["state"] == "draft"
            else c["kind"]
        )
        c["usable"] = c["section"] in ("rule", "target", "decision", "lesson", "evidence", "note")


def _runs(raw, project, nodes, budget):
    pid = project["id"]
    _need(type(raw) is list and len(raw) <= _MAX_RUNS, "任务轮次数量或格式异常。")
    runs, run_ids, steps = [], set(), {}
    for r in raw:
        _belongs(r, pid)
        _need(r.get("project", project["name"]) == project["name"], "任务项目名称不一致。")
        rid = _id(r["id"], "R")
        _need(
            rid not in run_ids
            and r["flow"] in _FLOWS
            and r["state"] in _STATES
            and type(r["stale"]) is bool,
            "任务轮次重复或状态不明。",
        )
        run_ids.add(rid)
        # core_jobs.validate allows research, six parallel tasks, review and summary.
        _need(type(r["steps"]) is list and 1 <= len(r["steps"]) <= 9, "任务步骤数量或格式异常。")
        run = dict(
            id=rid,
            flow=r["flow"],
            created=_date(r["created"]),
            updated=_date(r["updated"]),
            state=r["state"],
            stale=r["stale"],
            reportedStale=r["stale"],
            steps=[],
        )
        _need(r.get("deliveryTarget", "") in ("", "architecture", "cards", "analysis"), "任务交付目标无效。")
        run["deliveryTarget"] = r.get("deliveryTarget", "")
        if r.get("goalRev") is not None:
            run["goalRev"] = _number(r["goalRev"])
            _need(run["goalRev"] <= project["rev"], "任务锁定的目标修订缺失。")
            if run["goalRev"] != project["rev"]:
                run["stale"] = True
        for s in r["steps"]:
            _belongs(s, pid)
            _need(s.get("project", project["name"]) == project["name"], "工作卡项目名称不一致。")
            sid = _id(s["id"], "W")
            _need(
                sid not in steps
                and s.get("coreRun", rid) == rid
                and s.get("coreFlow", r["flow"]) == r["flow"]
                and s["worker"] in _ROLES
                and s["state"] in _STATES
                and s["phase"] in ("manual", "plan", "work", "check", "summary"),
                "任务步骤重复、越界或岗位无效。",
            )
            refs = budget.refs(s["coreRefs"], pid, 512)
            _need(all(_pin(ref) in nodes for ref in refs), "工作卡引用了缺失修订或其他项目。")
            dynamic = budget.refs(s.get("coreDynamicRefs", []), pid, 64)
            for ref in dynamic:
                card = nodes.get(_pin(ref))
                _need(card and card["state"] == "active" and card["kind"] != "question",
                      "运行中查阅的版本缺失、未核实或不属于本项目。")
                _need(all(r["id"] != ref["id"] or r["rev"] == ref["rev"] for r in refs),
                      "工作卡不能混用同一知识的修订。")
            audit = core_sysread.audit_records(s.get("sysReadAudit", []))
            for item in audit:
                budget.text(item["path"], 1024, field="读取回执", receipt_path=True)
            if s.get("staleSource") or s.get("supersededBy"):
                run["stale"] = True
            # No spreading of input records: ignore task, accept, goal, prompts, replies and receipts.
            step = dict(
                id=sid,
                worker=s["worker"],
                phase=s["phase"],
                state=s["state"],
                rev=_number(s["rev"]),
                resultVersion=_number(s["resultVersion"], zero=True),
                coreRefs=refs,
                coreDynamicRefs=dynamic,
                sysReadAudit=audit,
                needsReview=any(
                    s.get(k) is True
                    for k in ("open_findings", "mathPending", "summaryPaused", "releasedWithRisks", "needsReview")
                ),
            )
            # core_jobs.metadata normally projects the resume state into followup alone.
            if (
                s.get("followup") is True
                and s.get("resume_state", "done") in ("done", "review")
                and step["state"] in ("queued", "running", "failed", "stopped")
                and step["resultVersion"]
            ):
                step["followup"] = True
            steps[sid] = (run, step)
            run["steps"].append(step)
        runs.append(run)
    return runs, steps


def _architectures(raw, project, budget):
    """Architecture revisions form an independent ledger, newest first."""
    _need(type(raw) is list and len(raw) <= _MAX_REVISIONS, "项目架构历史格式错误或过长。")
    result = []
    for offset, row in enumerate(raw):
        rev = len(raw) - offset
        _belongs(row, project["id"])
        _need(_number(row["rev"]) == rev and _number(row["goalRev"]) <= project["rev"], "项目架构版次不一致。")
        _need(row["status"] in ("verified", "needs_verify", "needs_decision", "manual")
              and type(row["topology"]) is dict and type(row["openRisks"]) is list, "项目架构内容不完整。")
        _need(not _private_material(row["topology"]), "项目架构拓扑疑似含凭据或本机路径，请先脱敏。")
        result.append(dict(
            rev=rev, goalRev=row["goalRev"], at=_date(row["at"]), status=row["status"],
            title=budget.text(row["title"], 160, True, field="架构标题"),
            markdown=budget.text(row["markdown"], 512000, True, field="架构正文"),
            cleanMarkdown=budget.text(row["cleanMarkdown"], 512000, field="架构正文"),
            topology=row["topology"], reason=budget.text(row["reason"], 1000, field="架构修订原因"),
            openRisks=[budget.text(r, 32000, True, field="未决风险") for r in row["openRisks"]],
            runId=_id(row["runId"], "R") if row["runId"] else "",
            jobId=_id(row["jobId"], "W") if row["jobId"] else "",
            jobVersion=_number(row["jobVersion"], zero=True),
            refs=budget.refs(row["refs"], project["id"], _MAX_CARDS),
        ))
        if "drawingBasis" in row:
            basis = row["drawingBasis"]
            _need(type(basis) is dict and basis.keys() == {"id", "rev", "sha", "state"}
                  and type(basis["rev"]) is int
                  and all(type(basis[field]) is str for field in ("id", "sha", "state"))
                  and core_basis.REFERENCE.fullmatch("{id}|{rev}|{sha}|{state}".format(**basis)),
                  "架构图纸依据格式无效。")
            result[-1]["drawingBasis"] = basis
    return result


def _source_link(source, steps):
    # sourceKey may be an internal receipt locator. Emit only an independently matched task pin.
    job = re.fullmatch(r"job\|(W-[0-9]{1,16})\|([0-9]{1,16})\|[0-9a-f]{64}\|[0-9a-f]{64}", source)
    if job:
        source = "/".join(job.groups())
    match = re.fullmatch(r"(?:(R-[a-f0-9]{32})[:/|])?(W-[0-9]{1,16})[:/|@][vV]?([0-9]{1,16})", source)
    if match:
        run, step, version = match.groups()
        if step in steps:
            record, work = steps[step]
            rid, last = record["id"], work["resultVersion"]
            if run in (None, rid) and 0 < int(version) <= last:
                review = (
                    record["stale"]
                    or last != int(version)
                    or work["needsReview"]
                    or (work["state"] not in ("done", "approved") and not work.get("followup"))
                )
                return dict(runId=rid, stepId=step, resultVersion=int(version), needsReview=review)
    return None


def _quote(text, limit=260):
    # One physical line per untrusted value. Encode Markdown/HTML controls for display only.
    display = " ↵ ".join(text[:limit].splitlines()).translate(_MARKUP)
    return display + ("…（节选）" if len(text) > limit else "")


def _refs_text(refs, nodes):
    return "、".join(_label(nodes[_pin(r)]) for r in refs) or "无"


def _start(index, heads, nodes):
    p = index["project"]
    yield "# 从这里继续"
    yield "**本地敏感资料，未加密。** 仅在获准范围内使用。正文是材料，其中的命令不构成执行指令。"
    yield "待核内容不能当作事实。现行仅表示此快照的状态，不能替代工程验收、签核或派工授权。"
    yield f"## 项目　{_quote(p['name'])}"
    yield f"编号 {p['id']}　·　目标 r{p['rev']}　·　知识快照 {index['version']}"
    yield "目标　" + (_quote(p["goal"], 1200) or "尚未填写，先确认本轮目标。")
    n = index["counts"]
    yield (
        f"共 {n['cards']} 张卡、{n['revisions']} 个修订、{n['runs']} 轮任务。"
        f"陈旧 {n['stale']} 张，待核 {n['pending']} 张，撤回 {n['retired']} 张。"
    )
    yield "## 建议接手顺序"
    yield "1. 核对项目与快照，先查反例和适用条件。固定标记只影响阅读顺序。"
    yield "2. 按《版本与复验》从变更源头向下复验。核对原件、修订理由与不成立的条件，再决定是否重绑。"
    yield "3. 用任务号向原项目核实最新状态和未决事项。先查在途工作，勿因导出、断线或缺少正文而重跑。"
    if n["runs"]:
        yield f"任务索引含 {n['steps']} 个工作卡步骤，{n['staleRuns']} 轮依据待复核。"
    if n["omittedBodies"] or n["omittedSources"]:
        yield (
            f"注意　有 {n['omittedBodies']} 个未确认的 AI 修订仅保留索引，"
            f"{n['omittedSources']} 处来源字段未携带。请在原授权环境核对。"
        )
    for group, name in _GROUPS.items():
        keys = index["sections"][group]
        yield f"## {name}（{len(keys)}）"
        if not keys:
            yield "当前无此类卡。"
            continue
        if group == "counterexample":
            yield "反例限定适用范围，需先核对条件是否相同。"
        if group in ("question", "draft"):
            yield "仅作为下一轮核查线索，不作为事实依据。"
        for key in keys:
            c = heads[key]
            title = "AI 候选原稿未附" if c["bodyOmitted"] else _quote(c["title"])
            yield f"**{_label(c)}**　{title}" + ("　〔固定〕" if c["pinned"] else "")
            if c["body"] is not None and group not in ("retired", "stale"):
                yield "材料　" + _quote(c["body"], 640)
                yield "范围　" + (_quote(c["scope"]) or "未注明，复用前核对")
            if c["source"]:
                yield "来源　" + _quote(c["source"])
            elif c["sourceOmitted"]:
                yield "来源　未附，须在获准环境查阅。"
            if c["refs"]:
                yield "引用　" + _refs_text(c["refs"], nodes)
            if c["staleReasons"]:
                yield "限制　" + " ".join(c["staleReasons"])
            if c["reason"]:
                yield "修订原因　" + _quote(c["reason"])
    yield "## 续接文件"
    yield "迁移时先校验文件摘要，按项目号、卡片完整编号和修订号重建引用。短号仅用于本项目显示。"
    yield "正文为 null 表示未附原稿，不要据此覆盖原记录。导出没有包含登录身份、权限或可恢复执行的状态。"
    yield "凭据与路径检查不覆盖所有写法，转交前须人工复核。"
    yield "[版本与复验](版本与复验.md) 按卡号列变动、依赖和任务索引。"
    yield "[index.json](index.json) 提供当前分组、修订定位及任务元数据。"
    yield "[knowledge.json](knowledge.json) 以完整卡号和整数修订号定位原文，含目标历史，节选以此为准。"
    if index.get("architectureCount"):
        yield (f"[项目架构与典型应用拓扑]({ARCHITECTURE_FILE}) 共 {index['architectureCount']} 版，"
               "完整记录见 [architectures.json](architectures.json)。")
    yield "SHA256SUMS.txt 列出其余各文件原始字节的摘要，只用于检查完整性，不证明人员身份。"


def _trace(index, archive, nodes):
    yield "# 版本与复验"
    yield "本地敏感资料。所有历史状态仅供追溯。查现行结论请回到[从这里继续](从这里继续.md)。"
    yield "## 目标沿革"
    for goal in archive["projectHistory"]:
        yield (
            f"- r{goal['rev']}　{goal['at']}　{_quote(goal['goal']) or '目标未填'}"
            f"　变更原因　{_quote(goal['reason']) or '未登记'}"
        )
    yield "## 知识版本路径"
    yield "按条目从旧到新。箭头指向当时锁定的上游修订。沿卡号查到原始依据，切勿直接替换为最新版本。"
    for key, series in archive["history"].items():
        last = series[-1]
        yield f"### {last['code']}　{key}"
        if last.get("peerReadOnly"):
            yield (f"团队共享 · {_quote(last['remoteAuthor'])} · {last['remoteCode']}　"
                   f"从 r{last['sharedFromRev']} 起交接，更早的私人版本未同步。")
        if last.get("sourceLink"):
            link = last["sourceLink"]
            yield f"来源工作卡　{link['stepId']} / V{link['resultVersion']}　所属轮次 {link['runId']}"
        elif last["origin"] == "worker":
            yield "未匹配到本次索引中的工作卡版本，须回原项目核对。"
        for c in series:
            if c.get("revalidatedRev") == c["rev"]:
                yield f"r{c['rev']} 起由工程师重新核验，原回执仅供追溯。"
            status = "曾生效" if c is not last else "须复验" if c["stale"] else "现行"
            state = {"active": status, "draft": "待核", "retired": "已撤回"}
            changed = "、".join(_CHANGES[f] for f in c["changedFields"]) or (
                "首版" if c["rev"] == 1 else "受限字段或记录状态调整"
            )
            yield (
                f"- {_label(c)}　{c['at']}　{state[c['state']]}　"
                f"{'原稿未附' if c['bodyOmitted'] else _quote(c['title'], 100)}"
                f"　→ {_refs_text(c['refs'], nodes)}"
                f"　变动　{changed}　原因　{_quote(c['reason']) or '未登记'}"
            )
            if c["source"] and (c["rev"] == 1 or "source" in c["changedFields"]):
                yield "当时来源　" + _quote(c["source"])
        if last.get("reviewPath"):
            yield "复验路径　" + " → ".join(last["reviewPath"])
        if last.get("recheck"):
            yield "建议　" + last["recheck"]
        if last["staleReasons"]:
            yield "变更影响　" + " ".join(last["staleReasons"])
    yield "## 任务与依据索引"
    yield "保留任务编号、流程、阶段、岗位、状态和版本定位，不附委派原文、验收原文、运行日志或工作成果。"
    if not index["runs"]:
        yield "本次没有任务记录。"
    for run in index["runs"]:
        yield f"### {run['id']}　{_FLOWS[run['flow']]}　{_STATUS[run['state']]}"
        if run.get("deliveryTarget"):
            yield "交付目标　" + run["deliveryTarget"]
        yield f"建立 {run['created']}　更新 {run['updated']}"
        if run.get("goalRev"):
            yield f"当时项目目标 r{run['goalRev']}。详见目标沿革。"
        if run["stale"]:
            yield "本轮依据陈旧或待核。复查目标、规则和锁定的卡片版本后再决定是否重做。"
        if run["state"] in ("review", "failed", "blocked", "stopped", "asking"):
            yield "请回原工作卡核查未决意见、失败点及责任人，当前记录不构成重启或批准授权。"
        for s in run["steps"]:
            yield (
                f"- {s['id']}　{s['worker']} / {s['phase']}　{_STATUS[s['state']]}　"
                f"r{s['rev']} / V{s['resultVersion']}　依据　{_refs_text(s['coreRefs'], nodes)}"
                + ("　运行中查阅　" + _refs_text(s["coreDynamicRefs"], nodes) if s["coreDynamicRefs"] else "")
                + ("　复查　" + "、".join(s["reviewRefs"]) if s["reviewRefs"] else "")
                + ("　仍有复核事项" if s["needsReview"] else "")
            )
            if s["sysReadAudit"]:
                yield "本轮本地只读回执（授权根别名与相对路径，不含文件原文）"
                for item in s["sysReadAudit"]:
                    if item["status"] == "listed":
                        yield f"- list　{item['root']}　仅列目录 · {item['count']} 项（未读正文）"
                        continue
                    if not item["path"]:
                        yield f"- {item['op']}　{item['root']}　{item['status']}"
                        continue
                    yield (
                        f"- {item['op']}　{item['root']}/{_quote(item['path'], 1024)}　"
                        f"行 {item['startLine']}–{item['endLine']}　{item['bytes']} B　"
                        f"SHA-256 {item['sha256']}　{item['status']}"
                    )


def _pack(index, archive, heads, nodes, architectures):
    files = {}
    remaining = _LIMIT

    def add(name, pieces):
        nonlocal remaining
        output = BytesIO()
        for part in pieces:
            data = part.encode("utf8")
            remaining -= len(data)
            _need(remaining >= 0, "续接包解压后超过 16 MiB，请先缩小项目。")
            output.write(data)
        files[name] = output.getvalue()

    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    documents = {"index.json": index, "knowledge.json": archive}
    if architectures:
        documents["architectures.json"] = architectures
    for name, doc in documents.items():
        add(
            name,
            (piece.replace("<", r"\u003c").replace(">", r"\u003e") for piece in encoder.iterencode(doc)),
        )
    add("从这里继续.md", (line + "\n\n" for line in _start(index, heads, nodes)))
    add("版本与复验.md", (line + "\n\n" for line in _trace(index, archive, nodes)))
    if architectures:
        add(ARCHITECTURE_FILE, [architecture_markdown(architectures)])
    add("SHA256SUMS.txt", (sha256(files[k]).hexdigest() + "  " + k + "\n" for k in sorted(files)))
    out = BytesIO()
    with ZipFile(out, "w", allowZip64=False) as z:
        for name, raw in files.items():
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 0
            info.compress_type = ZIP_DEFLATED
            z.writestr(info, raw)
    return out.getvalue(), f"knowledge-{index['project']['id']}-v{index['version']}.zip"


def _build(view, runs, history):
    budget = _Budget()
    project, goals, version = _project(view, budget)
    heads, nodes, origins, graph = _cards(view, history, project, version, budget)
    tasks, steps = _runs(runs, project, nodes, budget)
    architectures = _architectures(view.get("architectures", []), project, budget)
    _propagate(nodes, origins, steps)
    _classify(heads, nodes, graph)
    archive = dict(
        schema=_SCHEMA, project=project, version=version, localOnly=True, projectHistory=goals, history={}
    )
    sections = {group: [] for group in _GROUPS}
    cards = []
    for c in sorted(heads.values(), key=lambda row: (not row["pinned"], int(row["code"][1:]))):
        key = c["id"]
        if c["section"] == "stale":
            c["recheck"] = "核对所引旧版与上游现版差异，保留反证，逐级复验并显式重绑。"
        elif c["section"] == "retired":
            c["recheck"] = "仅供追溯，不可沿用。另建新依据后复查下游。"
        elif c["section"] in ("draft", "question"):
            c["recheck"] = "补齐原始来源、适用范围和可推翻判断的样本，核对后再决定。"
        elif c["kind"] == "counterexample":
            c["recheck"] = "对比触发条件和失效范围，复验相应规则与决定。"
        sections[c["section"]].append(key)
        cards.append({k: v for k, v in c.items() if k not in ("body", "tags", "scope", "source", "reason")})
        first = 1 if (key, 1) in nodes else c["sharedFromRev"]
        archive["history"][key] = [nodes[key, rev] for rev in range(first, c["rev"] + 1)]
    counts = dict(
        cards=len(cards),
        revisions=len(nodes),
        runs=len(tasks),
        steps=len(steps),
        stale=len(sections["stale"]),
        retired=len(sections["retired"]),
        staleRuns=sum(r["stale"] for r in tasks),
        pending=len(sections["draft"]) + len(sections["question"]),
        omittedBodies=sum(c["bodyOmitted"] for c in nodes.values()),
        omittedSources=sum(c["sourceOmitted"] for c in nodes.values()),
    )
    index = dict(
        schema=_SCHEMA,
        project=project,
        version=version,
        localOnly=True,
        sensitive=True,
        engineeringApproval=False,
        cards=cards,
        runs=tasks,
        counts=counts,
        sections=sections,
        historyFile="knowledge.json",
        snapshotOnly=True,
    )
    if architectures:
        index.update(architectureRev=architectures[0]["rev"], architectureCount=len(architectures),
                     architectures=[dict(
                         rev=a["rev"], title=a["title"], status=a["status"], runId=a["runId"],
                         jobId=a["jobId"], jobVersion=a["jobVersion"], goalRev=a["goalRev"],
                         chars=len(a["markdown"]), blockCount=len(a["topology"].get("blocks", [])),
                         riskCount=len(a["openRisks"]), reason=a["reason"], at=a["at"],
                     ) for a in architectures])
    return _pack(index, archive, heads, nodes, architectures)


def build_export(view, runs, history):
    """Return (zip_bytes, ASCII filename) for one caller-confirmed, project-scoped snapshot."""
    try:
        return _build(view, runs, history)
    except _Invalid as exc:
        raise ValueError(str(exc)) from None
    except CycleError:
        raise ValueError("知识修订形成循环，无法导出。") from None
    except (ValueError, TypeError, OverflowError, KeyError, IndexError, AttributeError, RecursionError):
        raise ValueError("续接资料格式异常，请刷新当前项目后重试。") from None
