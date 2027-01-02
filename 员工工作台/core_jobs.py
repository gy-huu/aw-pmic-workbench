"""Validated, immutable input bindings for the existing employee queue. No scheduler or I/O."""

import copy
import core_basis
import core_context
import core_sysread
import model_router
from hashlib import sha256
import json
import re
from uuid import UUID


PROJECT = re.compile(r"P-[0-9a-f]{32}")
RUN = re.compile(r"R-[0-9a-f]{32}")
ENTRY = re.compile(r"K-[0-9a-f]{32}")
SKILL = re.compile(r"S-[0-9a-f]{32}")
PRELOAD_BUDGET = 12000
SHA = re.compile(r"[0-9a-f]{64}")
RESEARCH = {"research", "feasibility"}
DESIGN = {
    "architect",
    "design",
    "layout",
    "rd_interface",
    "rd_budget",
    "rd_floorplan",
    "rd_interconnect",
}
TASK_TIERS = {"system", "module", "subblock_opt"}
MATURITY_STAGES = {"m1", "m2", "m3", "m4"}
UPSTREAM_LIMIT = 96000
QUESTION_CHANGED = "追问时查阅的知识已变化。"
BASE = {"requestId", "projectId", "project", "runId", "task", "accept", "flow", "steps"}
_STEP_REQUIRED = {"worker", "phase", "goal"}
STEP = _STEP_REQUIRED | {"subtask", "wave"}
_FROZEN_REQUIRED = _STEP_REQUIRED | {"context", "digest", "refs"}
_FROZEN_STEP = _FROZEN_REQUIRED | STEP | {"resolvedModel", "coreSkills", "corePreloads", "coreRefDigests"}
OPTIONAL = {
    "guardHash", "goalRev", "previewDigest", "specHash", "basis", "systemRoots", "excluded", "demandId",
    "deliveryTarget", "preloadSkills", "excludeSkills", "taskTier", "maturityStage", "sourceDrill",
}
PRIVATE = {"coreContext", "coreSeal", "coreCorrection", "coreInputs", "systemRoots", "agentState", "agentSeal",
           "coreSkills", "corePreloads", "coreRefDigests", "coreSourceDrill"}
RESERVED = {
    "projectId",
    "runId",
    "steps",
    "refs",
    "context",
    "digest",
    "flow",
    "resolvedModel",
    "agentState",
    "agentSteps",
    "pendingChoice",
    "sysReadAudit",
    "sysReadChars",
} | OPTIONAL


class InputBudget(ValueError):
    """A dependency cannot be passed intact within the agreed context budget."""


class SourceConflict(ValueError):
    """A frozen source or an upstream version is no longer authoritative."""


class GuardUnavailable(RuntimeError):
    """Source validity could not be determined. Keep any staged receipt for retry."""


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def match(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def validate_drill(source):
    check(type(source) is dict and set(source) == {"runId", "stepId", "stepRev", "frameRev"}
          and match(RUN, source["runId"])
          and type(source["stepId"]) is str and re.fullmatch(r"W-[0-9]+", source["stepId"])
          and all(type(source[k]) is int and source[k] >= 0 for k in ("stepRev", "frameRev")),
          "bad_sources")


def string(value, maximum, *, empty=False):
    check(
        type(value) is str and len(value) <= maximum and "\0" not in value and (empty or value.strip()),
        "核心任务文字缺失或超出上限",
    )
    try:
        value.encode("utf8")
    except UnicodeError:
        raise ValueError("核心任务文字编码无效") from None
    return value


def fingerprint(item):
    raw = json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode("utf8")).hexdigest()


def _design_subtasks(flow, steps, target, key):
    if flow != "design":
        return None
    work_count = len(steps) - (1 if target == "analysis" else 2)
    titles = [step.get(key, "") for step in steps[1:work_count]]
    return titles if any(titles) else None


def order(flow, roles, delivery_target=None, *, subtasks=None):
    """Only the server's fixed project-flow recipes can be dispatched."""
    check(subtasks is None or flow == "design", "仅设计流程可设置子任务")
    if delivery_target is not None:
        check(
            delivery_target in ("architecture", "cards", "analysis")
            and (flow != "distill" or delivery_target == "cards"),
            "产出归宿设置无效",
        )
    if flow == "distill":
        check(roles == ["knowledge"], "意见整理限知识岗单卡")
        return ["manual"]
    check(flow in ("technical", "design"), "未知的核心任务流程")
    analysis = delivery_target == "analysis"
    final_roles = ["tech_challenge"] if analysis else ["tech_challenge", "knowledge"]
    work_count = len(roles) - len(final_roles)
    check(
        work_count == 1 if flow == "technical" else 2 <= work_count <= 7,
        "核心任务阶段数不符合流程",
    )
    check(
        roles[0] in RESEARCH and roles[work_count:] == final_roles,
        "专项分析须由技术研究与独立复核构成" if analysis else "核心流程须由技术研究、独立复核与知识汇总构成",
    )
    workers = roles[1:work_count]
    check(all(role in DESIGN for role in workers), "研发阶段须使用本轮授权岗位")
    if subtasks is None:
        check(len(set(roles)) == len(roles), "研发阶段须使用不同的本轮授权岗位")
    else:
        check(
            type(subtasks) is list and len(subtasks) == work_count - 1
            and all(type(s) is str and 1 <= len(s.strip()) <= 80 and "\0" not in s for s in subtasks),
            "每个并行研发步骤都须设置有效的子任务",
        )
        pairs = [(role, s.strip()) for role, s in zip(workers, subtasks, strict=True)]
        check(len(set(pairs)) == len(pairs), "同一研发岗位的子任务不能重复")
    return ["work"] * work_count + (["check"] if analysis else ["check", "summary"])


def normalize_waves(phases, raw_waves, *, flow="design", task_tier=""):
    """Validate the supplied waves before collapsing single-wave recipes."""
    check(len(phases) == len(raw_waves), "bad_steps")
    waves = []
    has_base = False
    for phase, wave in zip(phases, raw_waves, strict=True):
        if phase != "work":
            check(wave is None or wave == "" or (type(wave) is int and wave in (0, 1)), "bad_steps")
            waves.append(1)
            continue
        check(type(wave) is int and wave in (1, 2), "bad_steps")
        waves.append(wave)
        has_base |= wave == 1
    if flow != "design" or task_tier == "subblock_opt" or not has_base:
        return [1] * len(waves)
    return waves


def step_waves(flow, steps, task_tier=""):
    # The queue historically labels the leading researcher "work". It supplies
    # the frame even when every actual designer requested the second wave.
    phases = ["frame" if flow == "design" and s["worker"] in RESEARCH else s["phase"] for s in steps]
    return normalize_waves(phases, [s.get("wave", 1) for s in steps], flow=flow, task_tier=task_tier)


def validate_steps(flow, raw, roles, task_tier=""):
    """Normalize planned steps without changing the caller's draft or the legacy shape."""
    check(type(raw) is list and 1 <= len(raw) <= 9, "bad_steps")
    for step in raw:
        check(type(step) is dict and _STEP_REQUIRED <= step.keys() <= STEP
              and type(step["worker"]) is str and step["worker"] in roles
              and step["phase"] in ("frame", "work", "check", "summary", "manual")
              and type(step["goal"]) is str and step["goal"].strip() and len(step["goal"]) <= 4000
              and "\0" not in step["goal"], "bad_steps")
        if "subtask" in step:
            title = step["subtask"]
            check(flow == "design" and type(title) is str and title.strip() and len(title) <= 80
                  and "\0" not in title, "bad_steps")
    waves = step_waves(flow, raw, task_tier)
    steps = []
    for original, wave in zip(raw, waves, strict=True):
        item = original.copy()
        if wave == 1:
            item.pop("wave", None)
        steps.append(item)
    return steps


def dependencies(ids, index, phases=None, waves=None):
    if index == 0:
        return []

    def is_work(i):
        return phases[i] == "work" if phases is not None else i < len(ids) - 2

    if not is_work(index):
        return ids[:index]
    if waves is not None and waves[index] == 2:
        return [ids[0], *(ids[i] for i in range(1, len(ids)) if is_work(i) and waves[i] != 2)]
    return ids[:1]


def validate_skill_selection(spec):
    for field, limit in (("preloadSkills", 8), ("excludeSkills", 64)):
        ids = spec.get(field, [])
        check(type(ids) is list and len(ids) <= limit and all(match(SKILL, k) for k in ids)
              and len(set(ids)) == len(ids), f"技能清单 {field} 应为最多 {limit} 个不重复的技能编号。")


def _validate_step_skills(step, spec):
    skills, preloads = step.get("coreSkills", []), step.get("corePreloads", [])
    check(type(skills) is list and type(preloads) is list and len(preloads) <= 8
          and (spec["flow"] != "distill" or not (skills or preloads)), "技能工作包无效。")
    names, ids = {}, set()
    for item in skills:
        check(type(item) is dict and set(item) == {"id", "name", "rev", "description", "refFiles"}
              and match(SKILL, item["id"]) and item["id"] not in ids
              and item["id"] not in spec.get("excludeSkills", [])
              and type(item["rev"]) is int and 0 < item["rev"] < 2**53
              and type(item["refFiles"]) is list and len(item["refFiles"]) <= 16, "技能快照无效。")
        name = string(item["name"], 64)
        string(item["description"], 600)
        for path in item["refFiles"]:
            string(path, 255)
        check(name not in names, "技能名称重复。")
        names[name] = item["id"]
        ids.add(item["id"])
    remaining = PRELOAD_BUDGET
    for preload in preloads:
        check(type(preload) is dict and set(preload) == {"name", "body"} and type(preload["name"]) is str
              and names.pop(preload["name"], None) in spec.get("preloadSkills", []), "预载技能未授权。")
        remaining -= len(string(preload["body"], remaining, empty=True))


def validate(spec, roster):
    check(
        type(spec) is dict and BASE <= set(spec) <= BASE | OPTIONAL,
        "核心任务字段不完整",
    )
    check(
        match(PROJECT, spec["projectId"]) and match(RUN, spec["runId"]),
        "项目或运行编号无效",
    )
    if "deliveryTarget" in spec:
        check(spec["deliveryTarget"] is not None, "产出归宿设置无效")
    if "taskTier" in spec:
        check(type(spec["taskTier"]) is str and spec["taskTier"] in TASK_TIERS, "任务拆解层级设置无效")
    if "maturityStage" in spec:
        check(type(spec["maturityStage"]) is str and spec["maturityStage"] in MATURITY_STAGES
              and spec["flow"] != "distill", "迭代阶段设置无效")
    if "sourceDrill" in spec:
        validate_drill(spec["sourceDrill"])
    validate_skill_selection(spec)
    if "basis" in spec:
        core_basis.validate(spec["basis"])
    if "systemRoots" in spec:
        check(spec["flow"] != "distill", "整理意见不读取工程目录")
        core_sysread.validate_grants(spec["systemRoots"])
    if "excluded" in spec:
        check(type(spec["excluded"]) is list and all(match(ENTRY, k) for k in spec["excluded"]),
              "本轮排除项无效。")
    if "guardHash" in spec:
        check(match(SHA, spec["guardHash"]), "项目规则指纹无效")
    if "specHash" in spec:
        check(match(SHA, spec["specHash"]), "派工指令指纹无效")
    if "previewDigest" in spec:
        check(match(SHA, spec["previewDigest"]), "派工预览指纹无效")
    if "goalRev" in spec:
        check(
            type(spec["goalRev"]) is int and 0 < spec["goalRev"] < 2**53,
            "项目目标版本无效",
        )
    rid = spec["requestId"]
    try:
        request = UUID(rid) if type(rid) is str else None
    except ValueError:
        request = None
    check(request and rid.lower() in (request.hex, str(request)), "核心请求需要 UUID")
    string(spec["project"], 120)
    assigned = "demandId" in spec
    if assigned:
        check(type(spec["demandId"]) is str and re.fullmatch(r"DMD-[a-f0-9]{32}", spec["demandId"]), "协同需求号无效")
    string(spec["task"], 12000 if assigned else 4000)
    string(spec["accept"], 2000 if assigned else 1500, empty=True)
    steps = spec["steps"]
    check(type(steps) is list and 1 <= len(steps) <= 9, "请核对核心步骤")
    check(
        all(type(s) is dict
            and _FROZEN_REQUIRED <= s.keys() <= _FROZEN_STEP
            and type(s["worker"]) is str for s in steps),
        "核心步骤字段不完整",
    )
    target = spec.get("deliveryTarget")
    subtasks = _design_subtasks(spec["flow"], steps, target, "subtask")
    phases = order(spec["flow"], [s["worker"] for s in steps], target, subtasks=subtasks)
    step_waves(spec["flow"], steps, spec.get("taskTier", ""))
    revisions = {}
    for step, phase in zip(steps, phases, strict=True):
        if "subtask" in step:
            check(spec["flow"] == "design", "仅设计流程可设置子任务")
            string(step["subtask"], 80)
        _validate_step_skills(step, spec)
        if "resolvedModel" in step:
            model_router.validate_profile(step["resolvedModel"])
        role = roster.get(step["worker"])
        check(
            role and role.get("active", True) is True and role.get("enabled", True) is True,
            "核心岗位已停用或不存在",
        )
        check(
            step["phase"] == ("summary" if phase == "manual" else phase),
            "核心岗位与阶段不匹配",
        )
        string(step["goal"], 4000)
        context = string(step["context"], core_context.MAX_BUDGET, empty=True)
        check(
            match(SHA, step["digest"]) and sha256(context.encode("utf8")).hexdigest() == step["digest"],
            "知识包摘要不一致，未派工",
        )
        refs = step["refs"]
        check(type(refs) is list and len(refs) <= 512, "知识引用列表无效或过长")
        seen = set()
        for ref in refs:
            check(
                type(ref) is dict
                and set(ref) == {"id", "rev"}
                and match(ENTRY, ref["id"])
                and type(ref["rev"]) is int
                and 0 < ref["rev"] < 2**53,
                "知识条目编号或版本无效",
            )
            ident = ref["id"]
            check(
                ident not in seen and revisions.setdefault(ident, ref["rev"]) == ref["rev"],
                "同一轮知识依据重复或混用版本",
            )
            seen.add(ident)
        if "coreRefDigests" in step:
            digests = step["coreRefDigests"]
            check(type(digests) is dict and digests.keys() == seen and all(match(SHA, h) for h in digests.values()),
                  "知识依据指纹无效。")
    return request.hex, phases


def seal(t):
    """Bind a queue card to its exact project, instructions, revisions and graph edges."""
    return fingerprint(
        {
            k: t.get(k)
            for k in (
                "id",
                "group",
                "worker",
                "phase",
                "project",
                "goal",
                "accept",
                "mission",
                "deps",
                "coreRun",
                "coreProject",
                "coreRefs",
                "coreDigest",
                "coreGuard",
                "coreStep",
                "coreFlow",
                "coreTarget",
                "coreTaskTier",
                "coreMaturityStage",
                "coreSourceDrill",
                "coreSubtask",
                "coreWave",
                "coreGoalRev",
                "corePreview",
                "coreSpecHash",
                "coreBasis",
                "coreDemand",
                "coreAcceptance",
                "resolvedModel",
                "systemRoots",
                "sysReadAudit",
                "sysReadChars",
                "coreDynamicRefs",
                "coreExcluded",
                "coreSkills",
                "corePreloads",
                "coreRefDigests",
            )
            if k not in ("coreBasis", "coreDemand", "resolvedModel", "systemRoots", "sysReadAudit", "sysReadChars",
                         "coreDynamicRefs", "coreExcluded", "coreTarget", "coreSkills", "corePreloads",
                         "coreRefDigests", "coreTaskTier", "coreSubtask", "coreMaturityStage", "coreWave",
                         "coreSourceDrill") or t.get(k)
        }
    )


def refs(task):
    return [*task.get("coreRefs", []), *task.get("coreDynamicRefs", [])]


def can_search(task):
    # V1.0 stored the selected cards but not the user's exclusions. Never infer an empty list.
    excluded = task.get("coreExcluded")
    return type(excluded) is list and all(match(ENTRY, key) for key in excluded)


def followup(task):
    return (
        task.get("mode") == "ask" and task.get("resume_state") in ("done", "review")
        and task.get("state") in ("queued", "running", "failed", "stopped")
    )


def question_refs(task):
    """These pins live only in the sealed checkpoint for a supplementary answer."""
    return (task.get("agentState") or {}).get("questionRefs", []) if task.get("mode") == "ask" else []


def read_receipts(task):
    if task.get("systemRoots") or task.get("sysReadAudit") or task.get("sysReadChars"):
        check(task.get("coreSeal") == seal(task), "只读回执已变化，请核对工作记录。")
    return core_sysread.audit_records(task.get("sysReadAudit", []))


def checkpoint(task):
    return fingerprint([task["agentState"], task.get("pendingChoice"), task["coreInputs"], task["mode"]])


def metadata(task, version=0):
    out = {
        k: copy.deepcopy(task.get(k))
        for k in (
            "id",
            "rev",
            "title",
            "project",
            "group",
            "worker",
            "phase",
            "state",
            "coreStep",
            "coreRun",
            "coreProject",
            "coreFlow",
            "coreRefs",
            "coreDigest",
            "coreGuard",
            "created",
            "updated",
            "attempts",
            "live",
            "staleSource",
            "coreGoalRev",
            "corePreview",
            "coreSpecHash",
            "coreBasis",
            "resolvedModel",
        )
    }
    if task.get("coreDemand"):
        out["coreDemand"] = task["coreDemand"]
    if task.get("coreTarget"):
        out["coreTarget"] = task["coreTarget"]
    if task.get("coreTaskTier"):
        out["coreTaskTier"] = task["coreTaskTier"]
    if task.get("coreMaturityStage"):
        out["coreMaturityStage"] = task["coreMaturityStage"]
    if task.get("coreSubtask"):
        out["coreSubtask"] = task["coreSubtask"]
    if int(task.get("coreWave") or 0) == 2:
        out["coreWave"] = 2
    if task.get("releasedWithRisks"):
        out["releasedWithRisks"] = True
    if followup(task):
        out["followup"] = True
    out.update(
        coreDynamicRefs=copy.deepcopy(task.get("coreDynamicRefs", [])),
        agentSteps=copy.deepcopy(task.get("agentSteps", [])),
        pendingChoice=copy.deepcopy(task.get("pendingChoice")),
        sysReadChars=task.get("sysReadChars", 0),
        resultVersion=version,
        open_findings=bool(task.get("open_findings")),
        summaryPaused=bool(task.get("summaryPaused")),
        mathPending=bool(task.get("mathPending")),
    )
    return out


def bound(t, group, roles):
    """Fail closed on mismatched IDs, changed frozen text, switched workers or cross-run edges."""
    try:
        ids = [x["id"] for x in group]
        # Empty legacy targets were omitted from both the seal and metadata.
        target = t.get("coreTarget")
        subtasks = _design_subtasks(t["coreFlow"], group, target, "coreSubtask")
        phases = order(t["coreFlow"], [x["worker"] for x in group], None if target == "" else target,
                       subtasks=subtasks)
        waves = []
        for card in group:
            wave = card.get("coreWave")
            if wave is not None and (type(wave) is not int or wave not in (0, 1, 2)):
                return False
            waves.append(wave or 1)
        if waves != normalize_waves(["frame", *phases[1:]], waves, flow=t["coreFlow"],
                                    task_tier=t.get("coreTaskTier")):
            return False
        if (
            t["group"] != ids[0]
            or t["id"] not in ids
            or (t.get("coreTaskTier") and t["coreTaskTier"] not in TASK_TIERS)
            or (t.get("coreMaturityStage") not in (None, "") and t["coreMaturityStage"] not in MATURITY_STAGES)
            or not match(PROJECT, t["coreProject"])
            or not match(RUN, t["coreRun"])
        ):
            return False
        for i, card in enumerate(group):
            if card.get("coreSubtask"):
                if card["coreFlow"] != "design":
                    return False
                string(card["coreSubtask"], 80)
            if (
                any(
                    card.get(k) != t.get(k)
                    for k in (
                        "group",
                        "coreRun",
                        "coreProject",
                        "coreGuard",
                        "coreFlow",
                        "coreTarget",
                        "coreTaskTier",
                        "coreMaturityStage",
                        "coreSourceDrill",
                        "project",
                        "coreGoalRev",
                        "corePreview",
                        "coreSpecHash",
                        "coreBasis",
                        "coreDemand",
                        "systemRoots",
                        "coreExcluded",
                        "coreAcceptance",
                        "mission",
                    )
                )
                or card.get("coreStep") != i + 1
                or card["phase"] != phases[i]
                or card["deps"] != dependencies(ids, i, phases, waves)
                or card.get("source")
                or card.get("reference")
                or card.get("coreSeal") != seal(card)
                or (card.get("agentState") and card.get("agentSeal") != checkpoint(card))
                or (card.get("pendingChoice") and card["state"] != "asking")
                or (card["state"] == "asking" and not (card.get("pendingChoice") and card.get("agentState")))
                or card.get("supersededBy")
                or card.get("staleSource")
                or sha256(card["coreContext"].encode("utf8")).hexdigest() != card["coreDigest"]
            ):
                return False
            role = roles.get(card["worker"])
            if not role or role.get("active", True) is not True or role.get("enabled", True) is not True:
                return False
        return True
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return False
