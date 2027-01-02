"""Durable, bounded, single-workstation workflow scheduler.

A transaction owns the desk RLock. Mutated records are copied on first write,
and cancellation is delivered *after* the SQLite commit. HTTP snapshots have
their own lock. No model calls or ordinary network I/O run under either lock.
"""

import copy
import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time
from contextlib import closing
from collections import Counter, defaultdict, deque

import team
import core_agent
import core_jobs
import core_peer
import core_sysread
import knowledge
import model_router
import packets
import runner
from snapshots import Feed, encode

LOG = logging.getLogger("staff")
ACCEPTED = {"done", "approved", "review"}
WAITING = {"waiting", "blocked", "queued"}
STATES = ACCEPTED | WAITING | {"running", "asking", "stopped", "failed"}
GUARD_RETRY = "项目存储暂不可用，已保留回执，将自动重试核验，不会重发模型。"
BAD_RECEIPT = "本次执行回执损坏或缺少必要字段，未采用。请核对原作业后重试。"
CORE_ERROR = "核心任务未完成，请核对执行器及当前授权。"
CORE_SAFE_ERRORS = runner.SAFE_ERRORS | model_router.SAFE_ERRORS | core_agent.SAFE_ERRORS
XHIGH_TIMEOUT = (
    "单步深度推理（xhigh）达到执行时限，已停止本次调用。"
    "高密度全芯片任务建议将推理强度调为 high 或按模块拆分后点「带入下一轮」。"
)
RECEIPT_ERRORS = (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError)


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def need(value, reason):
    if not value:
        raise ValueError(reason)


def text(d, key, limit, required=True):
    val = d.get(key, "")
    need(
        isinstance(val, str) and len(val) <= limit and "\0" not in val and (val.strip() or not required),
        "请检查 " + key + "，上限 " + str(limit) + " 字",
    )
    val.encode("utf8")
    return val.strip()


def current(t):
    return next((x for x in reversed(t["history"]) if x["kind"] == "result"), None)


def body(t):
    r = current(t)
    return r["text"] if r else ""


def accepted(t):
    return t["state"] in ACCEPTED and not t.get("supersededBy") and not t.get("staleSource")


def _question_resume(t):
    if t.get("mode") == "ask" and t.get("resume_state") in ("done", "review") and current(t):
        return t["resume_state"]
    return None


def _can_correct(t):
    # An upstream question can itself wait for another question to finish.
    # The delivered version is still current. _correct_core cancels the question.
    return t["state"] == "done" or (t.get("coreRun") and _question_resume(t) == "done")


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def default_engine(*args):
    return runner.run(*args)


def short_error(exc, protect):
    fallback = "执行未完成，请核对输入与模型回执。"
    try:
        message = (str(exc) if isinstance(exc, (ValueError, RuntimeError))
                   else fallback + "类型 " + type(exc).__name__)
        # Check before truncating: a credential can straddle the public text limit.
        protect(message)
        return message[:300]
    except Exception:
        return fallback


def _core_error(exc, task, protect):
    """Only fixed, checked diagnostics may reach a Core task's public history."""
    if type(exc) not in (RuntimeError, ValueError):
        return CORE_ERROR
    try:
        message = str(exc)
        if type(message) is not str or message not in CORE_SAFE_ERRORS:
            return CORE_ERROR
        protect(message)
        if message == runner.TIMEOUT_ERROR and (task.get("resolvedModel") or {}).get("effort") == "xhigh":
            message = XHIGH_TIMEOUT
            protect(message)
        return message
    except Exception:
        return CORE_ERROR


def arithmetic(msg):
    """Only opt-in, fenced numeric rows. Treat all other model text as inert."""
    heads = re.findall(r"^[ \t]*(`{3,}|~{3,})[ \t]*aw-calc\b", msg, re.MULTILINE | re.IGNORECASE)
    if not heads:
        return []
    import calc_verify
    try:
        if len(heads) != 1:
            raise ValueError
        block = re.search(r"^[ \t]*(```|~~~)[ \t]*aw-calc\b[ \t]*\r?\n(.*?)^[ \t]*\1[ \t]*\r?$",
                          msg, re.MULTILINE | re.DOTALL | re.IGNORECASE)
        if not block:
            raise ValueError
        def unique(pairs):
            row=dict(pairs)
            if len(row)!=len(pairs):
                raise ValueError
            return row
        # Preserve decimal literals until calc_verify checks their exact value and exponent.
        rows=json.loads(block[2],object_pairs_hook=unique,parse_float=str)
        if type(rows) is not list or not 1<=len(rows)<=32:
            raise ValueError
        return calc_verify.verify_rows(rows)
    except (TypeError,ValueError,OverflowError,RecursionError):
        return [dict(label="计算附表",status="invalid",claimed="",unit="",tolerance="",computed=None,
                     expression="",formatError=True,message="格式不符，需一个完整 aw-calc 数组且不超过 32 行。")]


def preserve_failed_checks(t, rows, *, slim_prior=False, input_versions=None):
    """Only a PMIC rebuild with changed inputs retires the previous calculation set."""
    old_entry = current(t) or {}
    if (slim_prior and t.get("coreRun") and t.get("mode") == "normal"
            and input_versions is not None and old_entry.get("source_versions") != input_versions):
        return rows
    old = old_entry.get("checks", [])
    outstanding = [r for r in old if r["status"] != "pass"]
    if not outstanding:
        return rows

    def identity(row):
        return tuple(row[k] for k in ("label", "expression", "claimed", "unit", "tolerance"))

    # A surviving pass on another rail cannot stand in for a missing correction.
    passed = Counter(identity(r) for r in old if r["status"] == "pass")
    available = Counter()
    for row in rows:
        if row["status"] == "pass" and passed[key := identity(row)]:
            passed[key] -= 1
        else:
            available[row["label"], row["unit"]] += 1
    unresolved = []
    for prior in outstanding:
        key=(prior["label"],prior["unit"])
        if available[key]:
            available[key]-=1
        elif prior.get("formatError") and rows and any(not x.get("formatError") for x in rows):
            continue
        else:
            unresolved.append({**prior,"status":"invalid","computed":None,
                               "message":"前版待核行未在本版提供。请按原名称与单位补充算式并复核。"})
    need(len(rows)+len(unresolved)<=64, "待复算行数过多，请按原指标分组修订。")
    return rows + unresolved


def _clear_core_review(check):
    """Invalidate the live verdict while keeping the result and feedback history."""
    check["pendingFixes"] = {}
    for field in ("reviewedVersions", "summaryPaused", "summaryAuthorization", "releaseAuthorized",
                  "open_findings", "needs_decision"):
        check.pop(field, None)


def _clear_core_downstream(card):
    card.pop("mathPending", None)
    if card.get("phase") in ("check", "summary", "manual"):
        _clear_core_review(card)


def reviewed_body(t):
    result = current(t)
    if not result:
        return ""
    checks=result.get("checks",[])
    if not checks:
        return result["text"]
    values=[{k:v[k] for k in ("label","computed","unit","status","message")} for v in checks]
    return result["text"]+"\n\n本机复算记录（仅算术）\n"+json.dumps(values,ensure_ascii=False)


def _check_receipt(t, output):
    """Check host-generated fields before reading pins, changing a card or sealing a step."""
    need(type(output) is dict, BAD_RECEIPT)
    if output.keys() == {"error"}:
        need(type(output["error"]) is str, BAD_RECEIPT)
        return
    if output.keys() == {"coreConflict"}:
        need(t.get("coreRun") and type(output["coreConflict"]) is str and output["coreConflict"], BAD_RECEIPT)
        return
    if "response" in output:
        r = output["response"]
        need(type(r) is dict and all(type(r.get(k)) is str for k in ("text", "engine", "proof")), BAD_RECEIPT)
        if output.keys() == {"response"}:  # legacy terminal receipt
            need(not t.get("agentState"), BAD_RECEIPT)
            return
    step = output["agentStep"]
    previous = t.get("agentState") or core_agent.initial()
    action = step["action"]
    need(t.get("coreRun") and type(output["engine"]) is str and type(output["proof"]) is str
         and type(step["attempt"]) is int and type(step["step"]) is int
         and step["attempt"] == t["attempts"] and step["step"] == previous["steps"] + 1
         and action in core_agent.actions(previous, t["mode"], t.get("systemRoots"), t.get("sysReadChars", 0),
                                         bool(t.get("coreSkills")), t.get("coreFlow"), t.get("coreMaturityStage", "")),
         BAD_RECEIPT)
    base = {"agentStep", "engine", "proof"}
    if action == "deliver":
        need(output.keys() == base | {"response"}, BAD_RECEIPT)
        return
    state = output["agentState"]
    base.add("agentState")
    turn = state["turns"][-1]
    need(all(type(state[k]) is int for k in ("steps", "tools", "asks"))
         and state["steps"] == step["step"] and state["turns"][:-1] == previous["turns"]
         and turn["action"] == action and state["tools"] == previous["tools"] + (action != "ask_engineer")
         and state["asks"] == previous["asks"] + (action == "ask_engineer")
         and state["receipts"][:-1] == previous["receipts"] and type(state["receipts"][-1]) is str,
         BAD_RECEIPT)
    prior_digests = previous.get("refDigests", {})
    digests = state.get("refDigests", {})
    need(type(digests) is dict and prior_digests.items() <= digests.items()
         and (action == "search_knowledge" or digests == prior_digests), BAD_RECEIPT)
    if action == "ask_engineer":
        q = output["pendingChoice"]
        need(output.keys() == base | {"pendingChoice"} and type(q["multi_select"]) is bool
             and core_agent._choice(q) == turn["choice"], BAD_RECEIPT)
    elif action == "search_knowledge":
        info = turn["result"]
        limit = core_agent.MAX_SEARCH_HITS
        if "bundleSizes" in output:
            sizes = output["bundleSizes"]
            need(type(sizes) is list and len(sizes) <= core_agent.MAX_SEARCH_HITS
                 and all(type(n) is int and n > 0 for n in sizes)
                 and sum(sizes) == len(output["refs"]), BAD_RECEIPT)
            base.add("bundleSizes")
            limit = core_agent.MAX_SEARCH_CARDS
        need(output.keys() == base | {"refs"} and type(output["refs"]) is list
             and type(info["cards"]) is list and type(info["notices"]) is list
             and len(output["refs"]) == len(info["cards"]) <= limit
             and all(type(c["body"]) is str for c in info["cards"])
             and sum(len(c["body"]) for c in info["cards"]) <= core_agent.MAX_SEARCH_CHARS
             and step["hits"] == [f"{c['code']}@r{c['rev']}" for c in info["cards"]], BAD_RECEIPT)
        prior = core_jobs.question_refs(t) if t["mode"] == "ask" else t.get("coreDynamicRefs", [])
        pins = {r["id"]: r for r in prior}
        for ref, card in zip(output["refs"], info["cards"], strict=True):
            need(ref.keys() == {"id", "rev"} and core_jobs.match(core_jobs.ENTRY, ref["id"])
                 and type(ref["rev"]) is int and 0 < ref["rev"] < 2**53 and ref["rev"] == card["rev"]
                 and pins.setdefault(ref["id"], ref) == ref, BAD_RECEIPT)
        need(digests.keys() <= prior_digests.keys() | {ref["id"] for ref in output["refs"]}
             and all(core_jobs.match(core_jobs.SHA, value) for value in digests.values()), BAD_RECEIPT)
    elif action == "use_skill":
        skill = core_agent.frozen_skill(t, turn["skill_name"], turn["skill_ref"])
        need(output.keys() == base and turn.keys() == {"action", "skill_name", "skill_ref", "result"}
             and step.keys() <= {"step", "action", "attempt", "usage", "skill", "skillRev", "skillRef", "chars"}
             and type(turn["result"]) is str and type(step["skillRev"]) is int
             and step["skill"] == skill["name"] and step["skillRev"] == skill["rev"]
             and step["skillRef"] == turn["skill_ref"] and type(step["chars"]) is int
             and step["chars"] == len(turn["result"]) <= core_agent.MAX_SKILL_CHARS, BAD_RECEIPT)
    else:
        need(output.keys() == base | {"audit", "chars"} and type(output["chars"]) is int
             and type(turn["result"]) is str and output["chars"] == len(turn["result"])
             and output["chars"] <= core_sysread.MAX_BATCH
             and output["chars"] + t.get("sysReadChars", 0) <= core_sysread.MAX_TOTAL, BAD_RECEIPT)
        core_sysread.audit_records(output["audit"])


def _limit_search_refs(output, pins):
    """Trim at a complete group boundary. Later groups may depend on earlier ones."""
    refs = output["refs"]
    keep = groups = 0
    for size in output.get("bundleSizes", [1] * len(refs)):
        group = {r["id"] for r in refs[keep:keep + size]}
        if len(pins | group) > core_agent.MAX_RUN_REFS:
            break
        pins.update(group)
        keep += size
        groups += 1
    if keep == len(refs):
        return output
    # Preserve the staged receipt for a retry if the ledger commit fails.
    output = copy.deepcopy(output)
    refs = output["refs"]
    if "bundleSizes" in output:
        del output["bundleSizes"][groups:]
    state = output["agentState"]
    info = state["turns"][-1]["result"]
    for ref in refs[keep:]:
        state.get("refDigests", {}).pop(ref["id"], None)
    del refs[keep:]
    del info["cards"][keep:]
    del output["agentStep"]["hits"][keep:]
    info["notices"].append("已达本轮 64 项引用上限，并发超额条目已略过。")
    return output


class Desk:
    def __init__(self, root, execute=default_engine, enabled=None, limit=6, resume_report="", core_guard=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "team.sqlite3"
        self.pending_dir = self.root / "pending"
        self.pending_dir.mkdir(exist_ok=True)
        self.execute = execute
        self.custom_executor = execute is not default_engine
        self.core_router = None
        self.core_protect = None
        self._readonly_credentials = None
        self._auto_enabled = enabled is None
        self.enabled = runner.available() if enabled is None else enabled
        need(type(limit) is int and 1 <= limit <= 8, "并发数应为 1 到 8")
        self.n = limit
        self.lock = threading.RLock()
        self.active = {}
        self.shutdown = False
        self.wake = threading.Event()
        self.stored = Feed()
        self.warning = ""
        self.rows = {}
        self._before = None
        self._stops = {}
        self._queued = {}
        self._dirty = deque()
        self._children = defaultdict(list)
        self._copies = defaultdict(list)
        self._groups = defaultdict(list)
        self.core_guard = core_guard
        self.core_search = None
        self.core_skill = None
        self.core_delivery = None
        self._core_groups = defaultdict(list)
        self._pending = {}
        self._guard_retry = {}
        self._next = 1
        with closing(self.connect()) as c, c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            c.execute(
                "CREATE TABLE IF NOT EXISTS changes(seq INTEGER PRIMARY KEY AUTOINCREMENT, stamp TEXT, items TEXT)"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS requests(rid TEXT PRIMARY KEY, digest TEXT NOT NULL, ids TEXT NOT NULL)"
            )
            if c.execute("pragma quick_check(1)").fetchone() != ("ok",):
                raise RuntimeError("本机任务库检查失败，保留原文件，请用已验证备份恢复。")
            for k, v in c.execute("SELECT id,body FROM jobs ORDER BY rowid"):
                t = json.loads(v)
                need(
                    re.fullmatch(r"W-\d+", k)
                    and t["id"] == k
                    and t["state"] in STATES
                    and isinstance(t["history"], list),
                    "任务结构异常，请先检查备份。",
                )
                self.rows[k] = t
                self._next = max(self._next, int(k[2:]) + 1)
            self.version = c.execute("SELECT coalesce(max(seq),0) FROM changes").fetchone()[0]
            # Retained request receipts must never point at a reused work number.
            last_purge = c.execute(
                """SELECT items FROM changes WHERE items LIKE '{"purged":%' ORDER BY seq DESC LIMIT 1"""
            ).fetchone()
            if last_purge:
                self._next = max(self._next, json.loads(last_purge[0])["next"])
        self._reindex()
        self._restored_core = set(self._core_groups)
        self._recovering = True
        self.change(lambda: self._recover(resume_report))
        self._recovering = False
        for key in self._recovered:
            self._remove_stage(key)
        self._publish(list(self.rows.values()))

    def connect(self):
        # Avoid a multi-second stall under the dispatcher lock. Retain the durable journal policy.
        c = sqlite3.connect(self.db, timeout=0.5)
        c.execute("pragma synchronous=FULL")
        return c

    @property
    def core_enabled(self):
        # A Gemini-only installation has no local Codex binary. Explicit offline
        # mode still applies to both channels. Non-Core cards keep their own gate.
        return self.enabled or (self._auto_enabled and self.core_router is not None)

    def _reindex(self):
        self._queued.clear()
        self._children.clear()
        self._copies.clear()
        self._groups.clear()
        self._core_groups.clear()
        for t in self.rows.values():
            self._index(t)
            if t["state"] == "queued":
                self._queued[t["id"]] = None

    def _index(self, t):
        self._groups[t["group"]].append(t["id"])
        if t.get("source"):
            self._copies[t["source"]].append(t["id"])
        if t.get("coreRun"):
            self._core_groups[t["coreRun"]].append(t["id"])
        for dep in t["deps"]:
            need(dep in self.rows and dep != t["id"], "依赖无效 " + t["id"])
            self._children[dep].append(t["id"])

    def _publish(self, items):
        self.stored.publish(items, self.version, self.enabled, self.warning)

    def _warn(self, msg):
        with self.lock:
            if self.warning != msg:
                self.warning = msg
                self._publish([])

    def feed(self, since=""):
        return self.stored.read(since)

    def detail(self, tid):
        with self.lock:
            need(tid in self.rows, "未找到任务")
            out = self._public_task(self.rows[tid])
        return out

    def _protect_material(self, value):
        """Check shared ledger data even before CoreService binds its guards."""
        if self.core_protect is not None:
            self.core_protect(value)
            return
        if self._readonly_credentials is None:
            root = self.root / "core"
            markers = (model_router.VAULT, core_peer.KEY_FILE, "core.sqlite3")
            if (self.core_router is None and not self._core_groups
                    and not any(os.environ.get(k) for k in model_router._PROTECTED_KEY_ENV)
                    and not any((root / name).exists() for name in markers)):
                return
            # Do not bind core_router here: that would enable dispatch on an offline desk.
            router = model_router.Router(root, team.ROLES)
            self._readonly_credentials = router, core_peer.Keyring(router)
        router, keys = self._readonly_credentials
        (self.core_router or router).protect(value)
        # Mirror Collaboration.contains_key without starting rooms or opening the Core DB.
        # Until Core is bound, an unreadable keyring must fail closed.
        raw = value if isinstance(value, bytes) else core_peer.wire(value)
        need(not re.search(rb"AW12@[0-9.]+:\d+/R-[0-9a-f]{32}/[0-9a-f]{32}", raw, re.I)
             and not keys.contains_key(raw),
             "资料包含协同凭据，请先脱敏。")

    def archive(self, tid, rev, expected):
        """Check the caller's entire selection. Compression must never hold the desk lock."""
        def selected():
            task = self.rows.get(tid)
            need(task and type(rev) is int and task["rev"] == rev, "任务已变化，请重新打开详情。")
            group = self.members(task) if task.get("group") else [task]
            rows = {t["id"]: t for t in group if t["project"] == task["project"]}
            current_set = ",".join(sorted(k + ":" + str(t["rev"]) for k, t in rows.items()))
            need(expected == current_set, "组内版本已变化，请刷新后重新确认归档范围。")
            need(
                all(t["state"] not in ("queued", "running", "waiting", "asking") for t in rows.values()),
                "本组尚有排队、执行或等待中的工作，请稍后再试。",
            )
            return rows

        with self.lock:
            snapshot = copy.deepcopy(selected())
        self._protect_material(snapshot)
        data = knowledge.build_archive(snapshot, tid, rev)
        with self.lock:
            selected()
        return data

    def result_packet(self, tid, rev):
        with self.lock:
            t = self.rows.get(tid)
            need(t and type(rev) is int and rev == t["rev"], "请重新核对当前工作版本")
            need(not t.get("supersededBy"), "已有更新的部门任务包，旧版结果不可回传。")
            need(not t.get("mathPending"), "存在未核对算式，请先退回修订")
            need(not t.get("releasedWithRisks"), "带挂账放行稿含未核销风险，不可作为正式部门结果包回传。")
            if t.get("collaborate"):
                need(t["phase"] == "summary", "本部协作仅可从最终汇总卡回传")
                root = self.rows[t["group"]]
                members = self.members(t)
                need(all(accepted(x) and current(x) for x in members), "本组尚有未完成或失效工作")
                for card in members:
                    self._packet_scope(card)
                    if card["phase"] in ("check", "summary"):
                        need(
                            not card.get("open_findings")
                            and card.get("reviewedVersions") == self._versions(card),
                            "原始交付已变化或仍有未决项，请先按当前版重新核对",
                        )
                t = dict(t, packet=root["packet"])
            return packets.receipt(t, current(t))

    def _public_task(self, t):
        if t.get("collaborate") and t["phase"] == "summary":
            t = dict(t, packet=self.rows[t["group"]]["packet"])
        private = {"runkey", "mission", "reference","frozenExcerpt"} | core_jobs.PRIVATE
        out = {k: copy.deepcopy(v) for k, v in t.items() if k not in private}
        if t.get("coreRun") and t["state"] in ("done", "review", "approved"):
            # Capture treats an ordinary retry as an outstanding revision. Distinguish only
            # retries of an answered or stopped question, including those in older ledgers.
            # Keep the append-only desk history intact for audit and rollback.
            retries = None
            for event in out["history"]:
                kind = event["kind"]
                if kind == "assign":
                    retries = [] if event.get("mode") == "ask" else None
                elif kind in ("question", "result", "feedback", "invalidate"):
                    retries = None
                elif retries is not None and kind == "retry":
                    retries.append(event)
                elif retries is not None and kind in ("answer", "stop"):
                    for retry in retries:
                        if retry["version"] == event["version"]:
                            retry["kind"] = "question_retry"
                    retries = None
        return out

    def _versions(self, t):
        return {i: current(self.rows[i])["version"] for i in t["deps"] if current(self.rows[i])}

    def _packet_scope(self, t):
        if not t.get("collaborate"):
            return
        root = self.rows[t["group"]]
        seat, packet = packets.verify(root["packet"])
        scope = packets.authorized_workers(packet)
        need(
            not root.get("supersededBy") and not root.get("staleSource")
            and scope == t["collaborationScope"] and scope[1:] == root["scope"]
            and (t["worker"] in scope[1:] if t["phase"] == "work" else t["worker"] == seat),
            "本部岗位授权或任务包已变化，请核对后重新导入",
        )

    def view(self):
        # Compatibility endpoint. Main UI uses feed + one detail at a time.
        with self.lock:
            return dict(
                version=self.version,
                **runner.model_status(self.enabled, self.warning),
                workers=copy.deepcopy(self.stored.workers),
                tasks=[self._public_task(t) for t in reversed(self.rows.values())],
            )

    def touch(self, t, new=False):
        if self._before is None:
            return
        k = t["id"]
        if k not in self._before:
            # Past log entries are append-only and are never edited in place.
            self._before[k] = None if new else dict(t, history=t["history"][:])

    def _save(self, changed, request):
        if not changed and not request:
            return self.version
        packed = [(t["id"], encode(t).decode()) for t in changed]
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            need(
                db.execute("SELECT coalesce(max(seq),0) FROM changes").fetchone()[0] == self.version,
                "任务库由其他实例更新，请重新打开本机工作台。",
            )
            db.executemany(
                "INSERT INTO jobs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body", packed
            )
            if request:
                db.execute("INSERT INTO requests VALUES(?,?,?)", request)
            seq = db.execute(
                "INSERT INTO changes(stamp,items) VALUES(?,?)",
                (now(), json.dumps([(t["id"], t["rev"], t["state"]) for t in changed])),
            ).lastrowid
        return seq

    def change(self, fn, receipt=None):
        with self.lock:
            need(self._before is None, "不支持嵌套操作")
            self._before = {}
            self._stops = {}
            self._dirty.clear()
            old_next = self._next
            try:
                result = fn()
                self.propagate()
                changed = [self.rows[k] for k in self._before]
                saved = (*receipt, json.dumps(result)) if receipt else None
                self.version = self._save(changed, saved)
            except BaseException:
                for k, t in self._before.items():
                    if t is None:
                        self.rows.pop(k, None)
                    else:
                        self.rows[k] = t
                self._next = old_next
                if self._before:
                    self._reindex()
                raise
            finally:
                self._before = None
            for stop in self._stops.values():
                stop.set()
            self._stops = {}
            if changed:
                for t in changed:
                    k = t["id"]
                    if t["state"] == "queued":
                        self._queued[k] = None
                    else:
                        self._queued.pop(k, None)
                if not self._recovering:
                    self._publish(changed)
                self.wake.set()
            return result

    def log(self, t, k, msg, by="", state=None, engine="", proof="", at=None, **more):
        self.touch(t)
        item = current(t)
        if state:
            t["state"] = state
        t["rev"] += 1
        t["updated"] = at or now()
        if t["state"] != "running":
            t["live"] = ""
        t["history"].append(
            dict(
                kind=k,
                text=msg,
                at=t["updated"],
                by=by or team.ROLES[t["worker"]]["name"],
                engine=engine,
                proof=proof,
                version=(item["version"] if item else 0) + int(k == "result"),
                **more,
            )
        )
        if self._before is not None:
            self._dirty.append(t["id"])

    def create(
        self,
        worker,
        title,
        goal,
        accept,
        project,
        source="",
        parent=None,
        phase="manual",
        deps=None,
        scope=None,
        stamp=None,
        report_mode="standard",
        evidence=None,
        core=None,
        defer_index=False,
    ):
        tid = "W-%03d" % self._next
        self._next += 1
        t = dict(
            id=tid,
            title=title,
            worker=worker,
            goal=goal,
            accept=accept,
            created=stamp or now(),
            started="",
            updated=stamp or now(),
            state="waiting" if deps else "queued",
            live="",
            history=[],
            rev=0,
            project=project,
            source=source,
            group=parent["id"] if parent else tid,
            phase=phase,
            deps=deps or [],
            scope=scope or [],
            mission=parent["mission"] if parent else goal,
            mode="normal",
            attempts=0,
            cycles=0,
            runkey="",
            reference="",
        )
        if (parent and parent.get("reportMode")=="engineering") or report_mode=="engineering":
            t["reportMode"]="engineering"
        if evidence:
            t["sourceDigest"]=digest(evidence["text"])
            t["evidenceLabel"]=evidence["label"]
            t["evidenceVersion"]=evidence["version"]
            t["frozenExcerpt"]=evidence["text"]
        if source:
            src = self.rows[source]
            r = current(src)
            need(r, "找不到引用原文")
            t["source_version"] = r["version"]
            t["reference"] = (
                f"引用 {source} / V{r['version']} / SHA256 {digest(r['text'])}\n" + r["text"]
            )
        if parent:
            t["mission"] = parent["goal"] + "\n验收：" + parent["accept"]
            t["reference"] = parent["reference"]
            if parent.get("sourceDigest"):
                for k in ("sourceDigest","evidenceLabel","evidenceVersion"):
                    t[k]=parent[k]
            if parent.get("packet"):
                t["packetBoundary"]=parent["packet"]["boundary"]
            if parent.get("collaborate"):
                t.update(
                    collaborate=True,
                    collaborationScope=parent["collaborationScope"][:],
                    packetRoot=parent["id"],
                    mission=parent["mission"],
                )
        if source and self.rows[source].get("collaborationScope"):
            t["collaborationScope"] = self.rows[source]["collaborationScope"][:]
        if core is not None:
            t.update(core)
            t["coreSeal"] = core_jobs.seal(t)
        self.touch(t, True)
        self.rows[tid] = t
        if not defer_index:
            self._index(t)
        by = "总控 · " + team.ROLES[parent["worker"]]["name"] if parent else "本机负责人"
        self.log(t, "assign", goal, by, at=stamp)
        return t

    def members(self, t):
        return [self.rows[k] for k in self._groups[t["group"]]]

    def propagate(self):
        """Visit the affected portion of the bounded graph, not all old projects."""
        while self._dirty:
            root = self._dirty.popleft()
            for k in (root, *self._children.get(root, ())):
                t = self.rows[k]
                if t.get("staleSource") or t.get("supersededBy") or not t["deps"] or t["state"] not in WAITING:
                    continue
                deps = [self.rows[i] for i in t["deps"]]
                bad = any(d["state"] in ("failed", "stopped", "blocked") for d in deps)
                waiting = [
                    x["id"]
                    for x in deps
                    if not accepted(x) or x.get("summaryPaused") or (x["state"] == "review" and x["phase"] == "check")
                ]
                state = "blocked" if bad else "waiting" if waiting else "queued"
                info = "等待上游 " + ", ".join(waiting) if waiting else ""
                if t["state"] == state and t["live"] == info:
                    continue
                self.touch(t)
                t.update(state=state, rev=t["rev"] + 1, updated=now(), live=info)
                self._dirty.append(k)

    def add_jobs(self, t, jobs, stamp=None):
        works = [
            self.create(
                j["worker"],
                j["title"],
                j["goal"],
                j["accept"],
                t["project"],
                parent=t,
                phase="work",
                deps=[t["id"]],
                stamp=stamp,
            )
            for j in jobs
        ]
        ids = [w["id"] for w in works]
        check = self.create(
            t["worker"] if t.get("collaborate") else "review",
            "独立复核 · " + t["title"],
            "核对委派范围、反例、遗漏与关键矛盾。",
            "仅退回本轮能够纠正的缺陷。",
            t["project"],
            parent=t,
            phase="check",
            deps=ids,
            stamp=stamp,
        )
        self.create(
            t["worker"] if t.get("collaborate") else "delivery",
            "综合交付 · " + t["title"],
            t["goal"],
            t["accept"],
            t["project"],
            parent=t,
            phase="summary",
            deps=ids + [check["id"]],
            stamp=stamp,
        )

    def _dismiss_core(self, members):
        """Close an entire inbox item in the caller's queue transaction."""
        for task in members:
            if task["state"] in WAITING | {"running", "asking"}:
                self.cancel(task)
                self._interrupted(task, "stop", "本机负责人已终止并关闭本轮待办", "本机负责人", "stopped")
            self.touch(task)
            task["inboxDismissed"] = True
            task.pop("releaseAuthorized", None)
            if task.get("summaryPaused") and not (task["phase"] == "check" and task["state"] == "review"):
                task["summaryPaused"] = False
                task.pop("summaryAuthorization", None)
        return [t["id"] for t in sorted(members, key=lambda t: t.get("coreStep", 0))]

    def submit_core(self, spec, *, replaces_run_id=""):
        """Only service-side frozen bundles may enter this path; no HTTP action accepts this structure."""
        spec = copy.deepcopy(spec)
        rid, phases = core_jobs.validate(spec, team.ROLES)
        spec["requestId"] = rid
        receipt = ("core:" + rid, core_jobs.fingerprint(spec))
        with self.lock:
            with closing(self.connect()) as db:
                seen = db.execute("SELECT digest,ids FROM requests WHERE rid=?", (receipt[0],)).fetchone()
            if seen:
                need(seen[0] == receipt[1], "核心请求已使用，不能更换项目、资料或步骤")
                return json.loads(seen[1])
            need(not self.shutdown and self.core_enabled, "当前无法派发知识项目工作")
            need(not self._core_groups.get(spec["runId"]), "该轮已派工，请查原工作卡")

            def commit():
                ids = self._create_core(spec, phases)
                if replaces_run_id and replaces_run_id != spec["runId"]:
                    old = [self.rows[k] for k in self._core_groups.get(replaces_run_id, ())
                           if self.rows[k].get("coreProject") == spec["projectId"]]
                    if old and not any(t["state"] in ("running", "queued") for t in old):
                        self._dismiss_core(old)
                return ids

            return self.change(commit, receipt)

    def _create_core(self, spec, phases):
        ids = ["W-%03d" % (self._next + i) for i in range(len(phases))]
        waves = core_jobs.step_waves(spec["flow"], spec["steps"], spec.get("taskTier", ""))
        root = None
        target = dict(coreTarget=spec.get("deliveryTarget")) if spec.get("deliveryTarget") else {}
        tier = dict(coreTaskTier=spec["taskTier"]) if spec.get("taskTier") else {}
        maturity = dict(coreMaturityStage=spec["maturityStage"]) if spec.get("maturityStage") else {}
        for i, (part, phase) in enumerate(zip(spec["steps"], phases,strict=True)):
            role = team.ROLES[part["worker"]]
            sub = dict(coreSubtask=part["subtask"]) if part.get("subtask") else {}
            title = f"第 {i+1} 步 · {role['role']}"
            if part.get("subtask"):
                title += f" · {part['subtask']}"
            frozen = {k: part[k] for k in ("coreSkills", "corePreloads", "coreRefDigests") if part.get(k)}
            if "sourceDrill" in spec:
                frozen["coreSourceDrill"] = dict(spec["sourceDrill"])
            if waves[i] == 2:
                frozen["coreWave"] = 2
            card = self.create(
                part["worker"], title, part["goal"],
                spec["accept"], spec["project"], parent=root, phase=phase,
                deps=core_jobs.dependencies(ids, i, phases, waves), defer_index=True,
                core=dict(coreRun=spec["runId"], coreProject=spec["projectId"],
                          coreFlow=spec["flow"], coreStep=i+1, coreRefs=part["refs"],coreBasis=spec.get("basis"),
                          coreDemand=spec.get("demandId"),
                          coreDigest=part["digest"], coreContext=part["context"],
                          coreGuard=spec.get("guardHash"), mission=spec["task"],
                          resolvedModel=part.get("resolvedModel"),
                          systemRoots=spec.get("systemRoots", []),
                          coreExcluded=list(spec.get("excluded", [])),
                          coreAcceptance=spec["accept"], coreGoalRev=spec.get("goalRev"),
                          corePreview=spec.get("previewDigest"),coreSpecHash=spec.get("specHash"),
                          **target, **frozen, **tier, **maturity, **sub),
            )
            need(card["id"] == ids[i], "核心工作卡顺序异常")
            if root is None:
                root = card
        # Preserve the preview order even if a wave-2 card names a later
        # wave-1 card. Index only once all referenced rows exist.
        for tid in ids:
            self._index(self.rows[tid])
        return ids

    def core_runs(self, project_id):
        """Small immutable-by-copy projection for a single project; never return material or history."""
        need(core_jobs.match(core_jobs.PROJECT, project_id), "知识项目编号无效")
        with self.lock:
            return [
                core_jobs.metadata(t, (current(t) or {}).get("version", 0))
                for t in self.rows.values()
                if t.get("coreRun") and t.get("coreProject") == project_id
            ]

    def active_project_jobs(self, pid, project_name="") -> list[str]:
        need(core_jobs.match(core_jobs.PROJECT, pid), "知识项目编号无效")
        with self.lock:
            return [
                t["id"] for t in self.rows.values()
                if t.get("coreProject") == pid and (
                    t["state"] in ("running", "queued", "waiting", "asking")
                    or t["id"] in self.active or t["id"] in self._pending
                )
            ]

    def purge_project_jobs(self, pid) -> int:
        with self.lock:
            need(self._before is None, "不支持嵌套操作")
            need(not self.active_project_jobs(pid), "项目仍有未结束或待提交的任务，请先完成或停止。")
            removed = {k: t for k, t in self.rows.items() if t.get("coreProject") == pid}
            if not removed:
                return 0
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                need(db.execute("SELECT coalesce(max(seq),0) FROM changes").fetchone()[0] == self.version,
                     "任务库由其他实例更新，请重新打开本机工作台。")
                db.executemany("DELETE FROM jobs WHERE id=?", ((k,) for k in removed))
                seq = db.execute(
                    "INSERT INTO changes(stamp,items) VALUES(?,?)",
                    (now(), json.dumps(dict(purged=list(removed), next=self._next))),
                ).lastrowid
            for k, task in removed.items():
                del self.rows[k]
                self._restored_core.discard(task.get("coreRun"))
                self._guard_retry.pop(k, None)
            self._reindex()
            self.version = seq
            # Incremental feed updates cannot express removals. Rotate its epoch.
            fresh = Feed()
            fresh.publish(self.rows.values(), self.version, self.enabled, self.warning)
            self.stored = fresh
            self._purge_stages(removed)
            return len(removed)

    def _purge_stages(self, removed):
        # Completed work normally has its runkey cleared. A leftover receipt
        # still identifies its task and key in the header emitted by _stage.
        keys = {t.get("runkey") for t in removed.values()}
        try:
            info = self.pending_dir.lstat()
            if (not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                    or self.pending_dir.resolve() != self.pending_dir.absolute()):
                return
            for path in self.pending_dir.iterdir():
                if not re.fullmatch(r"[a-f0-9]{24}\.(json|new)", path.name):
                    continue
                try:
                    info = path.lstat()
                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                            or getattr(info, "st_file_attributes", 0) & 0x400):
                        continue
                    if path.stem not in keys:
                        with path.open("rb") as f:
                            header = re.match(rb'\{"id":"(W-\d+)","key":"([a-f0-9]{24})","output":', f.read(128))
                        if not header or header[1].decode() not in removed or header[2].decode() != path.stem:
                            continue
                    path.unlink(missing_ok=True)
                except OSError:
                    LOG.warning("未能清除一份项目暂存回执，继续清理其余回执")
        except OSError:
            LOG.warning("未完全清除项目的本地暂存回执")

    def _core_conflict(self, t):
        """Called with the desk lock, but outside any SQLite write transaction."""
        if not core_jobs.bound(t, self.members(t), team.ROLES):
            return "核心工作卡与冻结资料、项目或岗位不一致，未继续执行。"
        versions = self._versions(t)
        if t["state"] in ("running", "asking") and (
            versions != t.get("coreInputs") or len(versions) != len(t["deps"])
        ):
            return "本轮前置交付已变化，需重新复核后再提交。"
        for key in t["deps"]:
            dep = self.rows[key]
            if dep.get("staleSource") or dep.get("supersededBy"):
                return "前置依据已失效，请重新核对项目。"
            if dep.get("phase") == "check" and (
                dep.get("reviewedVersions") != self._versions(dep)
                or dep.get("summaryPaused")
                or (dep.get("open_findings") and dep.get("summaryAuthorization") != versions.get(key))
            ):
                return "复核依据或继续汇总授权已变化，未继续执行。"
        guard = self.core_guard
        if guard is None:
            if t.get("coreGuard") or t["coreRun"] in self._restored_core:
                return "项目授权尚未恢复，未继续执行。请重新核对项目资料。"
            return ""
        try:
            result = guard(core_jobs.metadata(t, (current(t) or {}).get("version", 0)))
        except core_jobs.GuardUnavailable:
            raise
        except Exception:
            return "项目依据暂时无法核验，已停止本轮。"
        if result == core_jobs.QUESTION_CHANGED:
            return result
        return "" if result is None or result == "" else "项目依据、版本或授权已变化，请核对后重新发起。"

    def _invalidate_core(self, failed, reason):
        """Abort a supplementary question in isolation, otherwise stop the immutable run."""
        if _question_resume(failed):
            # Restore the delivery. Its own goal and pins determine whether it is stale.
            self.cancel(failed)
            self._interrupted(failed, "error", reason, "调度服务", "failed")
            return
        affected = {failed["id"]}
        for item in self.members(failed):
            if item["id"] == failed["id"] or affected.intersection(item["deps"]):
                affected.add(item["id"])
            if item.get("staleSource"):
                continue
            self.cancel(item)
            self._cancel_question(item)
            item["staleSource"] = failed["id"]
            item["mode"] = "normal"
            item["summaryPaused"] = False
            item.pop("coreCorrection", None)
            item.pop("summaryAuthorization", None)
            if item["id"] == failed["id"]:
                state = "failed"
            elif item["id"] in affected:
                state = "blocked"
            elif item["state"] in WAITING | {"running", "asking"}:
                state = "stopped"
            else:
                state = item["state"]
            self.log(item,"invalidate",reason,"调度服务",state,from_id=failed["id"])

    def answer_choice(self, d):
        """Commit one human decision and its retry receipt in the same transaction."""
        with self.lock:
            rid = "choice:" + d["requestId"]
            signature = core_jobs.fingerprint(d)
            with closing(self.connect()) as db:
                seen = db.execute("SELECT digest,ids FROM requests WHERE rid=?", (rid,)).fetchone()
            if seen:
                need(seen[0] == signature, "这个答复编号已使用，不可更改选项。")
                return dict(ok=True, ids=json.loads(seen[1]), replayed=True)
            t = self.rows.get(d["id"])
            need(not self.shutdown and self.core_enabled, "服务正在退出或执行已禁用。")
            need(t and t.get("coreRun") and t.get("coreProject") == d.get("projectId")
                 and t["state"] == "asking" and t.get("pendingChoice") and t.get("agentState")
                 and type(d.get("rev")) is int and d["rev"] == t["rev"], "问题或工作版本已变化，请刷新。")
            if conflict := self._core_conflict(t):
                self.change(lambda: self._invalidate_core(t, conflict))
                raise ValueError(conflict)
            answer, message = core_agent.answer(t["pendingChoice"], d.get("selectedOptionIds"),
                                                d.get("customText", ""))

            def commit():
                self.touch(t)
                state = t["agentState"]
                turn = dict(action="choice_answer", **answer)
                t["agentState"] = dict(state, turns=[*state["turns"], turn])
                t.pop("pendingChoice")
                t["agentSeal"] = core_jobs.checkpoint(t)
                self.log(t, "choice_answer", message, "本机负责人", "queued", **answer)
                return [t["id"]]

            ids = self.change(commit, (rid, signature))
            return dict(ok=True, ids=ids, replayed=False)

    def replay_request(self, receipt):
        """Read a committed result while holding the same lock as the next change."""
        rid, signature = receipt
        with closing(self.connect()) as db:
            seen = db.execute("SELECT digest,ids FROM requests WHERE rid=?", (rid,)).fetchone()
        if seen:
            need(seen[0] == signature, "这个请求已使用，不可改动后重放")
            return json.loads(seen[1])

    def action(self, d):
        need(type(d) is dict, "操作格式不正确")
        need(not any(type(k) is not str or k.startswith("core") or k in core_jobs.RESERVED for k in d),
             "核心任务只能由已核对的项目入口提交")
        rid = d.get("requestId")
        with self.lock:
            receipt = None
            if rid is not None:
                need(type(rid) is str and re.fullmatch("[0-9a-fA-F-]{24,64}", rid), "请重新打开操作窗口")
                sig = digest(
                    json.dumps(
                        d, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                    )
                )
                receipt = (rid, sig)
                if (ids := self.replay_request(receipt)) is not None:
                    return ids
            if d.get("action") in ("approve", "continueSummary") and type(d.get("id")) is str:
                card = self.rows.get(d["id"])
                if card and card.get("coreRun") and card["rev"] == d.get("rev") and not card.get("staleSource"):
                    conflict = self._core_conflict(card)
                    if conflict:
                        self.change(lambda: self._invalidate_core(card, conflict))
                        raise ValueError(conflict)
            return self.change(lambda: self._process(d), receipt)

    def _interrupted(self, t, kind, reason, by, default, *, crash=False):
        # A question is not a rejection. A lost supplemental reply must not erase
        # the pending decision or invalidate the previously delivered version.
        self.touch(t)
        if t.get("coreRun") and t.get("phase") == "summary" and not _question_resume(t):
            for dep in t.get("deps", ()):
                check = self.rows.get(dep)
                if check and check.get("phase") == "check" and check.get("releaseAuthorized"):
                    self.touch(check)
                    check.pop("releaseAuthorized", None)
        if (
            kind == "error" and (default == "failed" or crash) and t.get("coreRun")
            and t.get("agentState") and not t.get("pendingChoice")
            and t.get("agentSeal") == core_jobs.checkpoint(t)
        ):
            # Keep the last committed step, including answers and consumed quota.
            # A retry must still pass the normal input and project guards.
            self.log(t, kind, reason, by, default, resumeCheckpoint=True)
            t["runkey"] = ""
            return
        self._clear_agent(t)
        if resume := _question_resume(t):
            default = resume
            reason = "追问未完成，保留原版。" + reason
            t["mode"] = "normal"
        self.log(t, kind, reason, by, default)
        t["runkey"] = ""

    def _process(self, d):
        need(not self.shutdown, "本机服务正在退出")
        op = text(d, "action", 20)
        core_action = type(d.get("id")) is str and self.rows.get(d["id"], {}).get("coreRun")
        need(op in ("approve", "stop") or self.enabled or
             (op in ("retry", "ask", "return", "continueSummary") and core_action and self.core_enabled),
             "模型不可用，不能执行 AI 任务")
        if op == "import":
            need("reportMode" not in d and "evidence" not in d, "部门包只能使用原负责人核定的内容与范围")
            need(d.get("confirmed") is True, "请先核对本部任务及材料授权")
            seat, p = packets.verify(d.get("packet"))
            roster = packets.authorize_import(d, p)
            name = text(d, "project", 60, False) or "部门任务"
            previous = []
            for existing in self.rows.values():
                original = existing.get("packet")
                if not original or (p["domain"], p["id"]) != (original["domain"], original["id"]):
                    continue
                need(p["rev"] > original["rev"], "相同或更高版本已接收，请查原工作卡")
                if not existing.get("supersededBy"):
                    group = self.members(existing)
                    need(all(
                        x["state"] not in ("running", "queued")
                        and x["id"] not in self.active and x["id"] not in self._pending
                        for x in group
                    ), "上一版本部仍有排队、执行或待保存的工作，请先核清原调用")
                    previous.extend(group)
            t = self.create(
                seat, p["title"], p["goal"], p["accept"], name,
                phase="plan" if roster else "manual", scope=roster[1:],
            )
            t["packet"] = p
            if roster:
                t.update(collaborate=True, collaborationScope=roster, packetRoot=t["id"])
                names = "、".join(team.ROLES[k]["name"] + "（" + k + "）" for k in roster[1:])
                n = len(roster) - 1
                t["mission"] += (
                    "\n验收：" + p["accept"] + "\n部门边界：" + p["boundary"]
                    + "\n同部授权。主岗仅负责拆解、独立复核和汇总。拆解时每个执行岗须各承担一项工作："
                    + names + "。不得增加岗位、越过部门边界或宣称工程签核。"
                )
                self.log(
                    t,"authorize",
                    "本机负责人确认本部协作。主岗 " + p["workerName"]
                    + " 仅负责拆解、复核与汇总。执行岗 " + names
                    + f"。常规 {n+3} 次模型调用，一次自动返工及复核后最多 {2*n+4} 次。"
                      "复核仍有缺陷时在汇总前暂停，主动追问、退回及重试另计。此确认不含工程签核。",
                    "本机负责人", scope=roster[:], packetSHA=p["sha"], callLimit=2*n+4,
                )
            if previous:
                self._invalidate_references({old["id"] for old in previous})
            for old in previous:
                self.touch(old)
                old["supersededBy"] = t["id"]
                self.log(old, "supersede", "已由 " + t["id"] + " 取代，保留旧版只读。", "调度服务",
                         "stopped" if old["state"] in WAITING else None)
            return [t["id"]]
        if op in ("create", "delegate"):
            report_mode=d.get("reportMode","standard")
            need(report_mode in ("standard","engineering"),"详表模式无效")
            evidence=d.get("evidence")
            if evidence is not None:
                need(type(evidence) is dict and set(evidence)=={"label","version","text","confirmed"}
                     and evidence["confirmed"] is True and report_mode=="engineering",
                     "请核对本轮允许使用的资料摘录")
                text(evidence,"text",12000)
                evidence={"label":text(evidence,"label",120),"version":text(evidence,"version",80),
                          "text":evidence["text"]}
            goal = text(d, "goal", 12000)
            title = text(d, "title", 120, False)
            if not title or title in (goal[:44], goal[:58]):
                title = ("协作组 " if op == "delegate" else "岗位任务 ") + f"W-{self._next:03d}"
            accept = text(d, "accept", 3000, False) or "交出可直接使用的成果，标明待核条件。"
            project = text(d, "project", 60, False) or "通用工作区"
            source = text(d, "source", 60, False)
            if source:
                need(source in self.rows and accepted(self.rows[source]), "引用的工作必须已交回")
                need(not self.rows[source].get("coreRun"), "核心成果须从所属知识项目重新确认后引用")
                need(self.rows[source]["project"] == project, "不能跨项目引用任务正文")
                need(not self.rows[source].get("mathPending") and not self.rows[source].get("open_findings"),
                     "上游尚有待更正的核验意见，暂不作为有效引用")
                if "sourceRev" in d or "requestId" in d:
                    need(
                        type(d.get("sourceRev")) is int and d["sourceRev"] == self.rows[source]["rev"],
                        "引用版本改变，请核对后重新选择。",
                    )
            scope = d.get("scope", [])
            ids = ["lead"] if op == "delegate" else d.get("workers")
            for a in (scope, ids):
                need(
                    type(a) is list
                    and all(isinstance(k, str) and k in team.ROLES for k in a)
                    and len(set(a)) == len(a),
                    "请检查岗位列表",
                )
            need(1 <= len(ids) <= 4, "每次直接派发1到4人")
            if source and self.rows[source].get("collaborationScope"):
                src = self.rows[source]
                need(
                    not src.get("summaryPaused") and not src.get("open_findings")
                    and op == "create" and set(ids) <= set(src["collaborationScope"]),
                    "本部协作材料仅可在已授权的本部席位间引用，请先解决未决项",
                )
            if d.get("route") == "cross-center":
                need(
                    op == "create" and source and len(ids) == 1 and "sourceRev" in d,
                    "交接必须选一份明确版本的成果、一个接收人。",
                )
                src_worker = team.ROLES.get(self.rows[source]["worker"])
                need(
                    src_worker and team.ROLES[ids[0]]["center"] != src_worker["center"],
                    "请指定其他中心的接收人。",
                )
            if op == "delegate" and scope:
                need(set(scope) - {"review", "lead", "delivery"}, "仅选择总控或审核岗时请直接点名派工")
            for j in self.rows.values():
                if j["phase"] != ("plan" if op == "delegate" else "manual"):
                    continue
                if (j["project"], j["source"], j["goal"]) != (project, source, goal):
                    continue
                if j["worker"] not in ids or set(j["scope"]) != set(scope):
                    continue
                need(
                    not any(x["state"] in ("queued", "waiting", "running") for x in self.members(j)),
                    "相同工作已派出，请查看原任务或修改目标。",
                )
            return [
                self.create(
                    w,
                    title,
                    goal,
                    accept,
                    project,
                    source,
                    phase="plan" if op == "delegate" else "manual",
                    scope=scope,
                    report_mode=report_mode,
                    evidence=evidence,
                )["id"]
                for w in ids
            ]

        t = self.rows.get(text(d, "id", 60))
        need(t and type(d.get("rev")) is int and t["rev"] == d.get("rev"), "工作卡有新变化，请刷新复查")
        need(not t.get("supersededBy"), "已有新版本，仅保留历史，可按当前版另行交接。")
        if op != "stop":
            need(not t.get("staleSource"), "已有新版本，仅保留历史，可按当前版另行交接。")
        note = text(d, "note", 5000, op in ("ask", "return"))
        if op == "continueSummary":
            self._continue_summary(t, d.get("confirmed"))
        elif op == "stop":
            need(t["state"] in ("waiting", "running", "queued", "blocked", "asking"), "当前任务无需停止")
            self.cancel(t)
            self._interrupted(t, "stop", note or "停止本次执行", "本机负责人", "stopped")
        elif op == "retry":
            need(t["state"] in ("stopped", "failed"), "只有已停止或失败的工作可重试")
            need(
                t["id"] not in self.active and t["id"] not in self._pending,
                "原进程或待保存的结果仍在处理",
            )
            need(t["worker"] in team.ROLES, "岗位配置已变化，请恢复原岗位")
            self.log(t, "retry", note or "重新执行原要求", "本机负责人", "queued")
        elif op in ("approve", "ask", "return"):
            need(t["state"] in ("review", "done") and current(t), "需要一份尚未确认的交付")
            need(
                not t.get("summaryPaused") or op == "ask",
                "请退回对应执行卡修订，或明确继续一次带未决项的汇总",
            )
            if op == "approve":
                need(not t.get("coreRun") or t["phase"] in ("summary","manual"),
                     "核心流程只接收最终知识稿，中间稿须按原链路复核")
                need(not t.get("mathPending"), "存在复算差异或格式错误，请退回修订后核验")
                need(not t.get("open_findings"), "未决意见仍需复核，请退回原执行卡修订。")
                if t["phase"] in ("summary","check"):
                    need(not any(card.get("mathPending") for card in self.members(t) if card["phase"]=="work"),
                         "组内仍有复算差异，请先核对原执行卡。")
                need(not t.get("collaborate") or t["phase"] == "summary",
                     "本部协作只接收已复核的最终汇总，避免提前锁定中间稿")
                pmic = bool(getattr(self, "slim_prior", False) and t.get("coreRun"))
                self.log(
                    t, "approve", note or ("已放行本版成果" if pmic else "已接收本版材料，不代表外部放行"),
                    "本机负责人", "approved"
                )
            else:
                need(t["worker"] in team.ROLES, "原岗位缺失，请核对配置")
                self.touch(t)
                t["resume_state"] = t["state"]
                if op == "return":
                    need(t["phase"] != "plan", "调整整组方向请用新一轮委派，并引用当前计划。")
                    t.pop("releaseAuthorized", None)
                    t.pop("releasedWithRisks", None)
                    if t["phase"] == "summary":
                        # An explicit rewrite is a new delivery, even with the same review inputs.
                        for dep in t["deps"]:
                            check = self.rows[dep]
                            if check["phase"] == "check" and check.get("releaseAuthorized"):
                                self.touch(check)
                                check.pop("releaseAuthorized")
                    affected = {t["id"]}
                    for sub in self.members(t):
                        if not affected.intersection(sub["deps"]):
                            continue
                        need(sub["state"] != "approved", "已有下游确认，需引用旧成果发起新一轮")
                        affected.add(sub["id"])
                    self._invalidate_references(affected)
                    for k in sorted(affected - {t["id"]}):
                        sub = self.rows[k]
                        self.cancel(sub)
                        self._cancel_question(sub)
                        sub["mode"] = "normal"
                        sub.pop("coreCorrection", None)
                        sub.pop("releaseAuthorized", None)
                        sub.pop("releasedWithRisks", None)
                        if sub.get("coreRun"):
                            _clear_core_downstream(sub)
                        elif sub["phase"] == "check":
                            sub["summaryPaused"] = False
                            sub.pop("summaryAuthorization", None)
                        self.log(
                            sub,
                            "feedback",
                            t["id"] + " 按负责人意见修订，待重新核验",
                            "调度服务",
                            "stopped" if sub["state"] == "stopped" else "waiting",
                            from_id=t["id"],
                        )
                t["mode"] = op
                self.log(t, "question" if op == "ask" else "feedback", note, "本机负责人", "queued")
        else:
            raise ValueError("操作不支持")
        if t.get("coreRun") and op in ("continueSummary", "retry", "ask", "return"):
            for m in self.members(t):
                if m.get("inboxDismissed"):
                    self.touch(m)
                    m.pop("inboxDismissed", None)
        return [t["id"]]

    def _continue_summary(self, check, confirmed, *, release_after_summary=False, note=""):
        need(confirmed is True, "继续汇总将使用额外模型额度，请明确确认")
        # Older PMIC inbox dismissals cleared the pause bit but kept the review open.
        pmic = bool(getattr(self, "slim_prior", False) and check.get("coreRun"))
        need(
            check["phase"] == "check" and check["state"] == "review" and check.get("open_findings")
            and current(check)
            and (pmic or (not release_after_summary and check.get("summaryPaused") and check.get("pendingFixes"))),
            "当前复核没有可继续的待定汇总",
        )
        self._packet_scope(check)
        versions = self._versions(check)
        need(
            versions == check.get("reviewedVersions")
            and all(accepted(self.rows[i]) for i in check["deps"]),
            "原工作已变化，请完成本轮重新核验",
        )
        summaries = [s for s in self.members(check) if s["phase"] == "summary" and check["id"] in s["deps"]]
        eligible = ("waiting", "stopped") if pmic else ("waiting",)
        need(
            len(summaries) == 1 and summaries[0]["state"] in eligible
            and not summaries[0].get("supersededBy") and not summaries[0].get("staleSource"),
            "对应汇总已变化，请先核对工作状态",
        )
        summary = summaries[0]
        if summary["state"] == "stopped":
            self.log(summary, "retry", "负责人确认继续本轮汇总，恢复等待复核交付。", "本机负责人", "waiting")
        self.touch(check)
        check["summaryPaused"] = False
        check["summaryAuthorization"] = current(check)["version"]
        if release_after_summary:
            check["releaseAuthorized"] = check["summaryAuthorization"]
            message = "已带挂账授权汇总，汇总算式通过后自动放行，未决项转入挂账清单。"
            if note:
                message += f" 备注：{note}"
        else:
            check.pop("releaseAuthorized", None)
            message = (
                "已授权继续汇总，未决项转入挂账清单供后续核销。"
                if pmic else "本机负责人同意按本次复核额外运行一轮汇总。保留未决缺陷，不代表通过复核或工程签核。"
            )
        self.log(
            check, "continueSummary", message, "本机负责人", "done", source_versions=versions, summaryId=summary["id"],
        )

    def _cancel_question(self, t):
        if t.get("mode") == "ask":
            self.log(
                t,
                "stop",
                "来源更新，本次追问已停止。旧版意见不用于新交付。",
                "调度服务",
                discard_question=True,
            )

    def _invalidate_references(self, source_ids):
        # Version-pinned copies are never silently upgraded or re-run.
        todo = deque((k, k) for k in sorted(source_ids))
        seen = set()
        while todo:
            key, origin = todo.popleft()
            for child in self._copies.get(key, ()):
                for t in self.members(self.rows[child]):
                    if t["id"] in seen or t.get("staleSource"):
                        continue
                    seen.add(t["id"])
                    self.cancel(t)
                    self._cancel_question(t)
                    t["staleSource"] = origin
                    state = "stopped" if t["state"] in WAITING | {"running"} else t["state"]
                    self.log(
                        t,
                        "invalidate",
                        origin + " 依据有变，保留原交接记录，仅可查阅。请按新版另行交接。",
                        "调度服务",
                        state,
                    )
                    todo.append((t["id"], origin))

    @staticmethod
    def _clear_agent(t):
        for key in ("agentState", "agentSeal", "pendingChoice"):
            t.pop(key, None)

    def cancel(self, t):
        self.touch(t)
        self._clear_agent(t)
        if t["id"] in self.active:
            self._stops[t["id"]] = self.active[t["id"]][0]
        t["runkey"] = ""

    def prior(self, t):
        if t.get("coreRun"):
            prior = {k: body(self.rows[k]) for k in t["deps"]}
            if getattr(self, "slim_prior", False) and t.get("phase") in ("check", "review"):
                for key in prior:
                    prior[key] += team.calc_diagnostics(current(self.rows[key]) or {})
            if sum(len(text) for text in prior.values()) > core_jobs.UPSTREAM_LIMIT:
                raise core_jobs.InputBudget(
                    f"前置正文合计超过 {core_jobs.UPSTREAM_LIMIT} 字，未发送。请先退回上游压缩并保留关键项，再重新核验。"
                )
            return prior
        return {k: reviewed_body(self.rows[k]) for k in t["deps"] if self.rows[k]["phase"] != "plan"}

    def _interpret(self, t, message):
        self._packet_scope(t)
        parsed = team.interpret(t, message, self.prior(t))
        if t.get("collaborate") and t["phase"] == "plan" and t["mode"] != "ask":
            need({part["worker"] for part in parsed[1]} == set(t["scope"]), "须逐一分配已确认的本部执行岗")
        if t["phase"]=="check" and t["mode"]!="ask":
            for key in t["deps"]:
                if self.rows[key].get("mathPending"):
                    reason="本机数值复核存在差异或无效算式。请核对单位、输入与公式并重新交付。"
                    if key not in parsed[1]:
                        parsed[1][key]=reason
                        parsed=(parsed[0]+"\n"+key+" · "+reason,parsed[1])
        checks = None
        # Core dispatch uses standard reports. Verify explicit aw-calc blocks there too,
        # without changing the report mode or interpreting ordinary prose as arithmetic.
        if (
            (t.get("reportMode") == "engineering" or t.get("coreRun"))
            and t["phase"] in ("work", "manual", "summary", "check")
            and t["mode"] != "ask"
        ):
            slim_prior = getattr(self, "slim_prior", False)
            checks = preserve_failed_checks(
                t, arithmetic(parsed[0]), slim_prior=slim_prior,
                input_versions=self._versions(t) if slim_prior and t.get("coreRun") else None,
            )
        return parsed[0], parsed[1], checks

    def finish(self, t, r, stamp=None, *, interpreted=None):
        msg, extra, checked_rows = interpreted if interpreted is not None else self._interpret(t, r["text"])
        if t["mode"] == "ask":
            self.log(
                t, "answer", msg, "", t.get("resume_state", "review"), r["engine"], r["proof"], stamp
            )
        else:
            phase = t["phase"]
            target = "review" if phase in ("manual", "summary") and extra else "done"
            math_pending = (any(row.get("status") != "pass" for row in checked_rows)
                            if checked_rows is not None else t.get("mathPending"))
            if phase in ("check", "summary"):
                self.touch(t)
                t["reviewedVersions"] = self._versions(t)
            if phase == "summary":
                unresolved = [self.rows[k] for k in t["deps"] if self.rows[k].get("open_findings")]
                t["open_findings"] = bool(unresolved)
                t["pendingFixes"] = {k:v for check in unresolved for k,v in check.get("pendingFixes",{}).items()}
                # Ordinary summaries (including automatic architecture continuation)
                # do not carry the owner's explicit, version-bound release decision.
                if (unresolved and getattr(self, "slim_prior", False) and not math_pending
                        and not extra and "请你决定" not in msg
                        and all(check["phase"] == "check" and check.get("releaseAuthorized")
                                and check["releaseAuthorized"] == t["reviewedVersions"].get(check["id"])
                                for check in unresolved)):
                    t["releasedWithRisks"] = bool(unresolved)
                    target = "approved"
                elif unresolved:
                    target = "review"
                    items = "\n".join(k + " · " + v for k,v in t["pendingFixes"].items())
                    preamble = (
                        "本轮保留以下待核销项（已转入挂账清单）：\n"
                        if getattr(self, "slim_prior", False) and t.get("coreRun")
                        else "仍有未决缺陷。以下是带风险的汇总草稿，未经重新核验，不能作为工程签核。\n"
                    )
                    msg = preamble + items + "\n\n" + msg
                if target != "approved":
                    for dep in t["deps"]:
                        check = self.rows[dep]
                        if check["phase"] == "check" and check.get("releaseAuthorized"):
                            self.touch(check)
                            check.pop("releaseAuthorized", None)
            math_fields={}
            if t.get("coreRun"):
                math_fields["source_versions"] = self._versions(t)
                t.pop("coreCorrection", None)
                if phase in ("manual", "summary"):
                    structured = team.core_result(r["text"], team.delivery_limit(t))
                    # Architecture revisions track unresolved findings separately from actual decisions.
                    if target != "approved" and t.get("open_findings") and t.get("coreTarget") != "architecture":
                        structured.update(needs_decision=True, decision=structured.get("decision") or "仍有未决缺陷，请先修订并独立复核。")
                    math_fields["structured"] = structured
            if checked_rows is not None:
                self.touch(t)
                t["mathPending"] = math_pending
                if checked_rows:
                    math_fields["checks"] = checked_rows
                if math_pending and phase != "work":
                    target = "review"
            self.log(t, "result", msg, "", target, r["engine"], r["proof"], stamp,**math_fields)
            if phase == "plan":
                self.add_jobs(t, extra, stamp)
            if phase == "check":
                t["open_findings"] = bool(extra)
                t["pendingFixes"] = dict(extra)
                t["summaryPaused"] = False
                t.pop("summaryAuthorization", None)
                t.pop("releaseAuthorized", None)
                if extra and not t.get("mathPending"):
                    group = {k: self.rows[k] for k in t["deps"]}
                    if t["cycles"] == 0 and all(_can_correct(group[k]) for k in extra):
                        t["cycles"] += 1
                        if t.get("coreRun"):
                            self._correct_core(t, group, extra)
                        else:
                            for k, v in extra.items():
                                sub = group[k]
                                self.touch(sub)
                                self._invalidate_references({k})
                                sub["mode"] = "return"
                                self.log(
                                    sub,
                                    "feedback",
                                    v,
                                    team.ROLES[t["worker"]]["name"] + " · AI 复核",
                                    "queued",
                                    from_id=t["id"],
                                )
                        self.log(
                            t, "retry", "第一轮有明确缺口，等原作者修订后再核。", "调度服务", "waiting"
                        )
                    elif t.get("coreTarget") == "analysis":
                        self.log(
                            t, "feedback",
                            "第二轮复核仍保留待核对项，专项分析已收尾并在复核报告中保留风险边界。",
                            "调度服务", "review",
                        )
                    elif t.get("coreTarget") == "architecture" and current(t):
                        t["summaryPaused"] = False
                        t["summaryAuthorization"] = current(t)["version"]
                        self.log(
                            t, "feedback",
                            "第二轮复核仍保留待验证假设或边界项，系统架构流程自动继续汇总并在风险专章完整列出。",
                            "调度服务", "done",
                        )
                    else:
                        t["summaryPaused"] = True
                        self.log(
                            t,
                            "feedback",
                            "复核仍有明确缺陷，汇总已暂停。请退回原执行卡修订重验，或明确同意再执行一轮汇总形成未决草稿。",
                            "调度服务",
                            "review",
                        )
        t["runkey"] = ""
        t["mode"] = "normal"

    def _correct_core(self, review, group, corrections, *, by="独立复核"):
        # All designs depend directly on the frame, and wave 2 on all of wave 1.
        # Seed every named fix so this holds even for interleaved preview order.
        changed = set(corrections)
        if review.get("phase") in ("check", "summary", "manual"):
            self.touch(review)
            _clear_core_review(review)
        # The review's work group excludes the final delivery that copied its findings.
        for key in self._children.get(review["id"], ()):
            delivery = self.rows[key]
            if delivery["phase"] in ("summary", "manual") and delivery["state"] == "waiting":
                self.touch(delivery)
                _clear_core_downstream(delivery)
        for key, card in group.items():
            upstream = bool(changed.intersection(card["deps"]))
            if key not in corrections and not upstream:
                continue
            changed.add(key)
            self.cancel(card)
            self._cancel_question(card)
            self._invalidate_references({key})
            card["mode"] = "normal" if upstream else "return"
            if upstream:
                _clear_core_downstream(card)
                if key in corrections:
                    card["coreCorrection"] = corrections[key]
            note = corrections.get(key, "前置参数已调整，请按新版依据重新执行。" if card.get("coreWave") == 2
                                   else "所依赖的研究稿需修订，请按新版依据重新执行。")
            self.log(card, "feedback", note, by, "waiting" if upstream else "queued",
                     from_id=review["id"])

    @staticmethod
    def _worker_slot(t):
        if t.get("coreRun") and t.get("coreSubtask"):
            return (t["coreRun"], t["id"])
        return t["worker"]

    def select(self):
        busy = {
            self._worker_slot(self.rows[k]) if k in self.rows else a[1]
            for k, a in self.active.items()
        }
        busy.update(self._worker_slot(self.rows[k]) for k in self._pending if k in self.rows)
        for k in self._queued:
            t = self.rows[k]
            if (
                t["state"] == "queued"
                and (self.enabled or (self.core_enabled and t.get("coreRun")))
                and not t.get("supersededBy")
                and self._worker_slot(t) not in busy
                and k not in self.active
            ):
                return t
        return None

    def _start(self, t, key):
        self.touch(t)
        if t.get("coreRun") and t.get("agentState"):
            # Preserve the original input versions, attempt number and step limits.
            t["runkey"] = key
            self.log(t, "resume", "继续执行本轮第 " + str(t["agentState"]["steps"] + 1) + " 步",
                     "调度服务", "running")
            t["live"] = "继续核对本轮依据"
            return
        # A new attempt has no previous tool text in its context. Retain the
        # historical ledger. Never re-seal tampered inputs before _core_conflict.
        if t.get("coreRun") and t.get("sysReadChars") and t.get("coreSeal") == core_jobs.seal(t):
            t["sysReadChars"] = 0
            t["coreSeal"] = core_jobs.seal(t)
        t.update(runkey=key, started=now(), attempts=t["attempts"] + 1)
        inputs = self._versions(t)
        if t.get("coreRun"):
            t["coreInputs"] = inputs.copy()
            if t.get("coreFlow") == "distill" and t["mode"] == "ask":
                # A selected-material follow-up has no tool turn to checkpoint.
                # Keep it retryable without admitting any additional knowledge.
                t["agentState"] = core_agent.initial()
                t["agentSeal"] = core_jobs.checkpoint(t)
        self.log(
            t,
            "assign",
            "第 " + str(t["attempts"]) + (" 次执行准备" if t.get("coreRun") else " 次模型调用"),
            "调度服务",
            "running",
            source_versions=inputs,
            mode=t.get("mode", "normal"),
        )
        t["live"] = "分配独立工作进程"

    def tick(self):
        with self.lock:
            if self.shutdown:
                return
            for k in list(self._pending):
                self._flush(k)
            if not self.core_enabled:
                return
            while len(self.active) < self.n:
                t = self.select()
                if not t:
                    break
                key = secrets.token_hex(12)
                stop = threading.Event()
                self.change(lambda task=t, run=key: self._start(task, run))
                self.active[t["id"]] = (stop, t["worker"])
                try:
                    threading.Thread(
                        target=self.perform,
                        args=(t["id"], key, stop),
                        daemon=True,
                        name="worker-" + t["id"],
                    ).start()
                except Exception:
                    self.active.pop(t["id"], None)
                    self._pending[t["id"]] = (key, {"error": "无法创建执行线程，请检查主机资源。"})
                    self._flush(t["id"])
                    raise

    def perform(self, tid, key, stop):
        protect = self._protect_material

        def valid():
            return self.rows[tid]["runkey"] == key and not stop.is_set()

        def step(msg):
            if task.get("coreRun"):
                msg = "正在核对本步骤的冻结资料与交付要求"
            else:
                protect(msg)
            with self.lock:
                if valid():
                    t = self.rows[tid]
                    if t["live"] != msg[:130]:
                        t["live"] = msg[:130]
                        self._publish([t])

        try:
            try:
                with self.lock:
                    if not valid():
                        return
                    t = self.rows[tid]
                    self._packet_scope(t)
                    if t.get("coreRun"):
                        conflict = self._core_conflict(t)
                        if conflict:
                            raise core_jobs.SourceConflict(conflict)
                    if t["phase"] == "summary" and t.get("mode") != "ask":
                        for dep in t["deps"]:
                            check = self.rows[dep]
                            if check["phase"] == "check" and check.get("open_findings"):
                                need(not check.get("summaryPaused") and current(check)
                                     and check.get("summaryAuthorization") == current(check)["version"],
                                     "未获本次复核后继续汇总的明确授权")
                    source_text=t["coreContext"] if t.get("coreRun") else t["reference"]
                    if t.get("sourceDigest"):
                        root=self.rows[t["group"]]
                        excerpt=root.get("frozenExcerpt","")
                        need(excerpt and digest(excerpt)==t["sourceDigest"], "资料摘录指纹已改变，暂停执行")
                        source_text+="\n只读资料摘录\n"+json.dumps(
                            dict(label=t["evidenceLabel"], version=t["evidenceVersion"],text=excerpt),ensure_ascii=False)
                    peers = [
                        dict(id=m["id"], worker=m["worker"], subtask=m.get("coreSubtask", ""))
                        for m in self.members(t)
                        if m["phase"] == "work" and m["id"] != t["id"] and m["deps"] == t["deps"]
                    ] if t.get("coreRun") and t["phase"] == "work" else []
                    group = self._core_groups.get(t.get("coreRun"))
                    prompt, sch = team.assignment(
                        t, self.prior(t), source_text, peers=peers, slim_prior=bool(getattr(self, "slim_prior", False)),
                        two_wave=any(int(self.rows[m].get("coreWave") or 0) == 2 for m in group)
                        if group else int(t.get("coreWave") or 0) == 2,
                    )
                    task = t.copy()
                if task.get("coreRun"):
                    search = self.core_search
                    prepared = task
                    if not core_jobs.can_search(task):
                        # V1.0 granted no mid-turn tools. Project a zero remaining tool budget
                        # into the prompt and schema, without rewriting the persisted checkpoint.
                        state = task.get("agentState") or core_agent.initial()
                        prepared = dict(task, agentState=dict(state, tools=core_agent.MAX_TOOL_STEPS))
                        search = None
                    prompt, spec = core_agent.prepare(prompt, prepared)
                    protect(prompt)
                    if not self.custom_executor and task.get("resolvedModel"):
                        response = self.core_router.run(task["resolvedModel"], prompt, step, stop, spec)
                    else:
                        # A pre-V1.1 injected queue may enforce its exact legacy schema.
                        original = (self.custom_executor and not task.get("coreSkills")
                                    and (not task.get("resolvedModel") or task["mode"] == "ask"))
                        response = self.execute(prompt, step, stop, sch if original else spec)
                    command = core_agent.parse(response["text"], task, spec, synthetic=self.custom_executor)
                    if command["action"] != "deliver":
                        with self.lock:
                            if not valid():
                                return
                            if conflict := self._core_conflict(self.rows[tid]):
                                raise core_jobs.SourceConflict(conflict)
                    protected = (self.root, self.core_router.root) if self.core_router else (self.root,)
                    result = core_agent.advance(task, command, response, search=search, load_skill=self.core_skill,
                                                protected=protected, stop=stop)
                    # Tool text enters the next prompt through the persisted agent state.
                    protect(result)
                else:
                    protect(prompt)
                    result = {"response": self.execute(prompt, step, stop, sch)}
                    protect(result)
            except core_jobs.SourceConflict as exc:
                result = {"coreConflict": short_error(exc, protect)}
            except core_jobs.GuardUnavailable:
                result = {"error": "项目存储暂不可用，未继续执行。请稍后重试。"}
            except core_jobs.InputBudget as exc:
                result = {"error": short_error(exc, protect)}
            except Exception as exc:
                t = self.rows[tid]
                result = {"error": _core_error(exc, t, protect) if t.get("coreRun") else short_error(exc, protect)}
            with self.lock:
                if not valid():
                    return
                self._pending[tid] = (key, result)
                try:
                    self._flush(tid)
                except Exception as exc:
                    self._warn("结果暂未提交，已暂停新派工并等待重试。" + type(exc).__name__)
        finally:
            with self.lock:
                self.active.pop(tid, None)
                self.wake.set()

    def _flush(self, tid):
        """Retry a commit, never a model invocation. Run inside lock."""
        key, result = self._pending[tid]
        notify = False
        if self.rows[tid]["runkey"] == key:
            t = self.rows[tid]
            due, delay = self._guard_retry.get(tid, (0, 0))
            if time.monotonic() < due:
                return
            # Persist the response first. Recheck the source after potentially
            # slow fsync and immediately before applying it to the task ledger.
            try:
                _check_receipt(t, result)
                self._stage(key, tid, result)
            except RECEIPT_ERRORS:
                result = {"error": BAD_RECEIPT}
            if t.get("coreRun") and ("response" in result or "agentState" in result):
                try:
                    if self.core_guard is None and (t.get("coreGuard") or t["coreRun"] in self._restored_core):
                        raise core_jobs.GuardUnavailable()
                    conflict = self._core_conflict(t)
                except core_jobs.GuardUnavailable:
                    delay = min(5, delay * 2 or 0.25)
                    self._guard_retry[tid] = (time.monotonic() + delay, delay)
                    self._warn(GUARD_RETRY)
                    return
                if not conflict and result.get("refs"):
                    pins = {r["id"] for m in self.members(t) for r in core_jobs.refs(m)}
                    pins.update(r["id"] for r in core_jobs.question_refs(t))
                    result = _limit_search_refs(result, pins)
                if conflict:
                    result = {"coreConflict": conflict}
                    self._pending[tid] = (key, result)
            self.change(lambda: self._commit_output(tid, key, result))
            notify = (t.get("coreRun") and t["phase"] in ("summary", "manual")
                      and (t["state"] in ("done", "approved")
                           or (t.get("coreTarget") == "architecture" and t["state"] == "review"))
                      and t["history"][-1]["kind"] == "result")
        self._pending.pop(tid, None)
        self._guard_retry.pop(tid, None)
        if not self._guard_retry and self.warning == GUARD_RETRY:
            self._warn("")
        self._remove_stage(key)
        if notify and self.core_delivery is not None:
            try:
                self.core_delivery(tid)
            except Exception:
                LOG.warning("知识稿已保存，收录回调未完成，待补采。")

    def _commit_output(self, tid, key, output):
        t = self.rows[tid]
        if t["runkey"] != key or t["state"] != "running":
            return
        if t.get("coreRun") and output.get("coreConflict"):
            self._invalidate_core(t, output["coreConflict"])
            return
        if t.get("coreRun") and "agentState" in output:
            self._record_agent_step(t, output)
            self._checkpoint(t, output)
            return
        if "response" in output:
            try:
                r = output["response"]
                # Validate before logging so malformed outputs cannot create child jobs.
                interpreted = self._interpret(t, r["text"])
            except (
                TypeError,
                AttributeError,
                ValueError,
                IndexError,
                KeyError,
                RecursionError,
                UnicodeError,
            ) as exc:
                output = {"error": "模型交付未通过格式检查。" + short_error(exc, self._protect_material)}
            else:
                if t.get("coreRun") and "agentStep" in output:
                    # A rejected delivery is still retryable from the preceding step.
                    self._record_agent_step(t, output)
                    self._clear_agent(t)
                self.finish(t, r, interpreted=interpreted)
                return
        self._interrupted(t, "error", str(output.get("error", "执行未完成"))[:400], "调度服务", "failed")

    def _record_agent_step(self, t, output):
        self.touch(t)
        t["agentSteps"] = [*t.get("agentSteps", []), dict(output["agentStep"], at=now())]
        t["engine"], t["proof"] = output["engine"], output["proof"]

    def _checkpoint(self, t, output):
        """Install host-generated data only. New lists keep rollback snapshots intact."""
        asking = t["mode"] == "ask"
        previous = core_jobs.question_refs(t) if asking else t.get("coreDynamicRefs", [])
        pins = {r["id"]: r for r in previous}
        for ref in output.get("refs", []):
            need(pins.setdefault(ref["id"], ref) == ref, "动态引用不能混用修订。")
        if asking:
            t["agentState"] = dict(output["agentState"], questionRefs=list(pins.values()))
        else:
            t["coreDynamicRefs"] = list(pins.values())
            t["agentState"] = output["agentState"].copy()
            if digests := t["agentState"].pop("refDigests", None):
                t["coreRefDigests"] = {**t.get("coreRefDigests", {}), **digests}
        if "audit" in output:
            records = core_sysread.audit_records(output["audit"])
            t["sysReadAudit"] = [*t.get("sysReadAudit", []), *records]
            t["sysReadChars"] = t.get("sysReadChars", 0) + output["chars"]
            need(t["sysReadChars"] <= core_sysread.MAX_TOTAL, "本轮只读额度已用尽。")
        t["coreSeal"] = core_jobs.seal(t)
        t["runkey"] = ""
        if "pendingChoice" in output:
            q = t["pendingChoice"] = output["pendingChoice"]
            question = "\n".join([q["question"], q["why"], *(
                f"{o['id']} · {o['label']}　{o['tradeoff']}" for o in q["options"]
            )])
            self.log(t, "choice_question", question, state="asking",
                     engine=t["engine"], proof=t["proof"])
        else:
            message = "已查阅授权工程资料" if "audit" in output else "已在当前项目检索知识"
            if output["agentStep"]["action"] == "use_skill":
                message = "已查阅全局技能 " + output["agentStep"]["skill"]
            self.log(t, "agent_tool", message, "调度服务", "queued", t["engine"], t["proof"])
        t["agentSeal"] = core_jobs.checkpoint(t)

    def _stage(self, key, tid, result):
        need(re.fullmatch("[0-9a-f]{24}", key), "未知运行标识")
        dest = self.pending_dir / (key + ".json")
        payload = dict(id=tid, key=key, output=result)
        data = encode(payload)
        if dest.exists() and dest.read_bytes() == data:
            return
        tmp = dest.with_suffix(".new")
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)

    def _remove_stage(self, key):
        if not re.fullmatch("[0-9a-f]{24}", key):
            return
        try:
            (self.pending_dir / (key + ".json")).unlink(missing_ok=True)
        except OSError:
            LOG.warning("未清除已处理的本地回执")

    @staticmethod
    def _read_stage(path):
        # Use stat directly so even Python versions that suppress OSError in
        # is_file() distinguish a sharing violation from a missing receipt.
        for delay in (0.02, 0.05, None):
            try:
                return path.read_bytes() if stat.S_ISREG(path.stat().st_mode) else None
            except FileNotFoundError:
                return None
            except OSError:
                if delay is None:
                    raise
                time.sleep(delay)

    def _recover(self, resume):
        recovered = []
        deferred = set()
        for t in list(self.rows.values()):
            if t["state"] != "running":
                continue
            key = t["runkey"]
            if not re.fullmatch("[0-9a-f]{24}", key):
                continue
            path = self.pending_dir / (key + ".json")
            try:
                data = self._read_stage(path)
            except OSError as exc:
                # Preserve the running state and key for the next startup.
                deferred.add(t["id"])
                LOG.warning("暂存回执读取失败，保留工作卡 %s 待下次启动恢复（%s）", t["id"], type(exc).__name__)
                continue
            if data is None:
                continue
            try:
                obj = json.loads(data, object_pairs_hook=runner._unique_fields)
                need(
                    obj["id"] == t["id"] and obj["key"] == key and type(obj["output"]) is dict,
                    "回执不匹配",
                )
                _check_receipt(t, obj["output"])
                encode(obj)  # Reject non-finite numbers and malformed Unicode before journaling.
            except RECEIPT_ERRORS:
                self._commit_output(t["id"], key, {"error": BAD_RECEIPT})
                recovered.append(key)
                continue
            if t.get("coreRun"):
                # Let the service install its read-only guard before processing
                # a durable but uncommitted model receipt on the next tick.
                self._pending[t["id"]] = (key, obj["output"])
                continue
            self._commit_output(t["id"], key, obj["output"])
            recovered.append(key)
        self._dirty.extend(self.rows)
        self.propagate()
        for t in list(self.rows.values()):
            if t["id"] in self._pending or t["id"] in deferred:
                continue
            if t["state"] == "queued" and t.get("coreRun") and t.get("agentState"):
                # Committed tool result or answer. No next model request was issued.
                continue
            if (
                t["id"] == resume
                and t["phase"] == "summary"
                and t["state"] == "queued"
                and t["attempts"] == 0
                and not current(t)
            ):
                self.log(t, "retry", "显式继续尚未发出模型请求的汇总。", "调度服务", "waiting")
                continue
            if t["state"] in ("running", "queued"):
                self._interrupted(
                    t,
                    "error",
                    "上次进程未交回或尚未派发。请先确认原作业已结束，再手动重试。",
                    "调度服务",
                    "stopped",
                    crash=True,
                )
        self._recovered = recovered

    def serve(self):
        # Sleep on an event when idle. A transient busy DB must not kill dispatch.
        retry = 0.25
        while not self.shutdown:
            self.wake.clear()
            try:
                self.tick()
                with self.lock:
                    self._warn(GUARD_RETRY if self._guard_retry else "")
                    wait = min((due - time.monotonic() for due, _ in self._guard_retry.values()), default=10)
                retry = 0.25
                self.wake.wait(max(0, wait))
            except Exception as exc:
                self._warn("调度暂停，自动重试保存或调度，不重发模型。" + type(exc).__name__)
                self.wake.wait(retry)
                retry = min(retry * 2, 5)

    def close(self):
        with self.lock:
            self.shutdown = True
            for stop, _ in self.active.values():
                stop.set()
            self.wake.set()
