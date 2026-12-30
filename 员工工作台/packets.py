"""A hash binds two files. It is not identity, approval, or a grant of control."""

import hashlib
import json
import re
import team

# An imported role uses a local seat of the same department, never changes the local roster.
SEATS = {
    "总控": "lead",
    "交付": "delivery",
    "规格": "product",
    "情报": "research",
    "预研": "feasibility",
    "架构": "architect",
    "电路": "design",
    "版图": "layout",
    "验证": "test",
    "签核": "review",
    "资料": "knowledge_verify",
    "归档": "knowledge",
    "调度": "runtime",
}
SIZES = {
    "schema": 50,
    "domain": 32,
    "dept": 16,
    "worker": 64,
    "workerName": 24,
    "role": 32,
    "brief": 800,
    "title": 120,
    "goal": 12000,
    "accept": 3000,
    "boundary": 1000,
    "version": 64,
    "stamp": 256,
    "sha": 64,
}
POS = ("id", "rev", "workerRev")
OPT = ("topic", "round", "sourceSeq")
BASE_FIELDS = set(SIZES) | set(POS) | set(OPT)
SYSTEM = {"lead", "review", "delivery"}


def checked(condition, reason):
    if not condition:
        raise ValueError(reason)


def _internal(worker, seat):
    role = team.ROLES.get(worker)
    parent = team.ROLES[seat]
    return (
        role
        and worker not in SYSTEM
        and not worker.startswith("staff_")
        and role.get("active", True) is True
        and role.get("enabled", True) is True
        and (role["center"], role["department"]) == (parent["center"], parent["department"])
    )


def authorized_workers(data):
    """The packet pins the remote roster revision. Never broaden it from the local roster."""
    seat = SEATS.get(data["dept"])
    ids = [data["worker"]]
    checked(seat in team.ROLES and _internal(ids[0], seat), "仅本部内置主岗可发起协作")
    entries = data.get("collaborators")
    checked(type(entries) is list and 2 <= len(entries) <= 4, "需随包明确授权 2 至 4 名本部执行岗位")
    for entry in entries:
        checked(type(entry) is dict and set(entry) == {"id", "rev"}, "协作岗位字段不完整")
        ident, rev = entry["id"], entry["rev"]
        checked(type(rev) is int and 0 < rev < 2**53, "协作岗位修订号无效")
        checked(
            type(ident) is str and ident not in ids and _internal(ident, seat),
            "协作岗须为本部有效内置岗位，不能重复或由主岗兼任",
        )
        ids.append(ident)
    return ids


def authorize_import(request, data):
    enabled = request.get("collaborate", False)
    checked(type(enabled) is bool, "请明确是否启用多岗协作")
    scope = request.get("scope", [])
    if not enabled:
        checked(scope == [], "单岗任务不能指定额外岗位")
        return []
    allowed = authorized_workers(data)
    checked(
        request.get("confirmed") is True
        and type(scope) is list
        and len(scope) == len(allowed)
        and all(type(k) is str for k in scope)
        and set(scope) == set(allowed),
        "请明确核对同部主岗、全部执行岗及额外模型调用",
    )
    return allowed


def verify(data):
    checked(
        type(data) == dict and set(data) in (BASE_FIELDS, BASE_FIELDS | {"collaborators"}),
        "任务包字段不完整或版本不兼容",
    )
    for k, n in SIZES.items():
        v = data[k]
        checked(
            type(v) == str
            and len(v) <= n
            and "\0" not in v
            and (k in ("version", "stamp") or v.strip()),
            "任务包字段不符合约定 " + k,
        )
    for k in (*POS, *OPT):
        v = data[k]
        if k in OPT and data["topic"] is None:
            checked(v is None, "缺少交接编号")
        else:
            checked(type(v) == int and 0 < v < 2**53, "任务包版本无效 " + k)
    checked(data["schema"] == "aw.department.task.v1", "任务包版本错误")
    checked(re.fullmatch("[0-9a-f]{32}", data["domain"]), "缺少部门域标识")
    data = dict(data)
    if "collaborators" in data:
        authorized_workers(data)
        data["collaborators"] = [dict(item) for item in data["collaborators"]]
    signature = data.pop("sha")
    raw = json.dumps(
        data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")
    checked(hashlib.sha256(raw).hexdigest() == signature, "部门任务包指纹改变，请重新导出")
    data["sha"] = signature
    seat = SEATS.get(data["dept"])
    checked(seat in team.ROLES, "本机没有对应部门的执行席位")
    if data["worker"] in team.ROLES:
        checked(
            team.ROLES[seat]["department"] == team.ROLES[data["worker"]]["department"],
            "岗位与部门不一致",
        )
        seat = data["worker"]
    else:
        checked(re.fullmatch("staff_[a-f0-9]{20}", data["worker"]), "未知部门岗位")
    return seat, data


def receipt(t, item):
    p = t.get("packet")
    checked(
        p and item and t["state"] in ("done", "approved")
        and not t.get("supersededBy") and not t.get("staleSource"),
        "请先完成本部任务并核对待决事项",
    )
    if t.get("collaborate"):
        checked(t["phase"] == "summary" and not t.get("open_findings"), "仅已复核且无未决缺陷的本部汇总可回传")
    verify(p)
    result = item["text"]
    checked(len(result) <= 32000, "结果超出接收上限，请先要求原岗位压缩后重新交付")
    return dict(
        schema="aw.department.result.v1",
        id=p["id"],
        rev=p["rev"],
        sha=p["sha"],
        job=t["id"],
        jobVersion=item["version"],
        result=result,
        resultSHA=hashlib.sha256(result.encode("utf8")).hexdigest(),
    )
