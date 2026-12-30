"""Windows desktop core browser regression; never use a configured account or project.

Run: py -B -X utf8 tests/core_fixture.py
For local extensions: with fixture() as (srv, desk, calls): ...
In-memory entry grants may be sent only over the child's private standard input.
"""

from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path.insert(0, str(ROOT))

RULE = "合成规则 R-A：比较接口时必须说明输入条件和适用范围。"
UPDATED = "合成规则 R-B：比较接口时须另列最坏负载。"
OUTPUT = (
    "合成结论：同一组接口应在相同输入条件下核对。\n适用条件：仅限本次合成数据。\n反例：空载不能代表满载。"
)
PROJECT = "隔离项目 · 资料版本验收"
ORDER = ["feasibility", "architect", "design", "tech_challenge", "knowledge"]


def check(ok, msg):
    if not ok:
        raise AssertionError(msg)


def synthetic_roles():
    names = dict(
        research="资料研究",
        feasibility="预研",
        architect="架构",
        design="电路",
        rd_budget="预算",
        rd_interface="接口",
        layout="版图",
        rd_floorplan="布局",
        rd_interconnect="互连",
        tech_challenge="独立复核",
        knowledge="知识汇总",
    )
    result = []
    for i, (code, role) in enumerate(names.items(), 1):
        center = (
            "技术中心"
            if code in ("research", "feasibility", "tech_challenge")
            else ("知识中心" if code == "knowledge" else "研发中心")
        )
        result.append(
            dict(
                id=code,
                name=f"样本{i:02d}",
                role=role,
                center=center,
                department="合成" + role + "部",
                brief=role + "隔离走查",
                centerOwners=["隔离负责人"],
                owners=["隔离负责人"],
            )
        )
    return result


@contextmanager
def fixture(*, delivery=OUTPUT, native=False, package=None):
    if os.name != "nt":
        raise RuntimeError("本走查需要支持本机受控目录的 Windows 环境。")
    with ExitStack() as stack:
        if package:
            installed = Path(package).resolve()
            check((installed / "CORE_ONLY").read_bytes() == b"aw.core.v1", "不是独立核心包")
            source = installed / "员工工作台"
            original = sys.path[:]
            stack.callback(setattr, sys, "path", original)
            sys.path = [str(source), *(s for s in sys.path if Path(s).resolve() != ROOT)]
        else:
            source = ROOT
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-core-ui-"))).resolve()
        stack.enter_context(
            patch.dict(
                os.environ,
                {"LOCALAPPDATA": str(root), "CODEX_HOME": str(root / "unused")},
            )
        )
        # The packaged modules may contain built-in fallback roles. Neither the real
        # organization files nor personal provider settings participate in this test.
        exists = Path.exists
        with patch.object(Path, "exists", lambda p: False if "中心设计" in p.parts else exists(p)):
            import team
        workers = synthetic_roles()
        stack.enter_context(patch.object(team, "WORKERS", workers))
        stack.enter_context(patch.object(team, "ROLES", {role["id"]: role for role in workers}))
        import runner
        import server
        import jobs
        import core_review
        for module in (team, runner, server, jobs, core_review):
            check(Path(module.__file__).resolve().parent == source, "意外加载了包外业务模块")

        guards = []

        def blocked(*args, **kwargs):
            guards.append(True)
            raise RuntimeError("禁止外部调用")

        targets = [
            (runner, ("available", "run")),
            (core_review, ("trial",)),
        ]
        if not package:
            import eda_bridge
            targets.append((eda_bridge, ("execute", "make_book", "has_trial", "trial_snapshot")))
        for module, keys in targets:
            for key in keys:
                stack.enter_context(patch.object(module, key, blocked))
        stack.enter_context(patch.object(core_review, "_trial_path", lambda: root / "no-trial-data"))
        stack.enter_context(patch.object(server, "HOME", root / "unused"))
        stack.enter_context(patch.object(runner, "model_label", lambda: "合成执行器"))
        stack.enter_context(
            patch.object(
                runner,
                "model_status",
                lambda enabled, warning="": dict(enabled=enabled, model="合成执行器", warning=warning),
            )
        )
        calls = []

        def fake(prompt, progress, stop, schema):
            data = json.loads(prompt.split("工作包 JSON\n", 1)[1])
            calls.append(data)
            progress("临时工作区 · 合成执行器")
            if data["phase"] == "work":
                result = "合成岗位交付 " + data["id"] + "。列出输入条件与适用范围。"
            elif schema is None:
                result = "合成答复 · " + data["最新要求"]
            elif data["phase"] == "check":
                result = dict(report="合成复核。尚未进行真实工程验证。", fixes=[])
            else:
                result = dict(
                    deliverable=delivery,
                    needs_decision=False,
                    decision="",
                    next_step="核对实际工况。",
                )
            return dict(
                text=result if isinstance(result, str) else json.dumps(result, ensure_ascii=False),
                proof="synthetic-only",
                engine="offline",
            )

        desk = jobs.Desk(root / "queue", execute=jobs.default_engine if native else fake, enabled=True, limit=3)
        stack.callback(desk.close)
        srv = stack.enter_context(server.Local(0, core_only=True, book_factory=blocked))
        srv.desk = desk
        check(
            srv.server_address[0] == "127.0.0.1"
            and srv.server_port not in (8743, server.PORT, server.CORE_PORT),
            "禁止访问正式端口",
        )
        srv.core().recover()
        dispatcher = threading.Thread(target=desk.serve, daemon=True)
        http = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        dispatcher.start()
        http.start()
        try:
            yield srv, desk, calls
        finally:
            srv.shutdown()
            http.join(5)
            desk.close()
            dispatcher.join(5)
            check(not dispatcher.is_alive() and not http.is_alive(), "隔离服务未能停止")
            check(not guards, "存在禁止的外部调用尝试")


def audit(srv, desk, calls):
    service = srv.core()
    projects = service.store.view("")["projects"]
    check(len(projects) == 1 and projects[0]["name"] == PROJECT, "临时项目数量错误")
    pid = projects[0]["id"]
    state = service.state(pid)
    check(len(calls) == len(desk.rows) == 5, "本轮必须恰好执行五次")
    check(
        len(state["runs"]) == 1 and state["runs"][0]["stale"],
        "原依据换版后工作关联未失效",
    )
    steps = state["runs"][0]["steps"]
    check([card["worker"] for card in steps] == ORDER, "默认岗位与预期不一致")
    check(
        all(card["state"] == "done" and card["attempts"] == 1 for card in steps),
        "存在未完成或重复执行",
    )
    check(len(state["cards"]) == 2, "知识库不应存在额外记录")
    human = next(card for card in state["cards"] if card["origin"] == "human")
    revised = next(card for card in state["cards"] if card["origin"] == "worker")
    draft, head = service.history(pid, revised["id"])["history"]
    check(
        human["kind"] == "rule" and human["state"] == "active" and human["rev"] >= 3,
        "人工规则未完成修订",
    )
    check(
        draft["state"] == "draft" and draft["stale"] and revised["sourceJob"] == steps[-1]["id"],
        "自动待核稿未保留关联或失效状态",
    )
    check(
        draft["refs"] == [dict(id=human["id"], rev=human["rev"] - 1)],
        "知识草稿未锁定本轮现行规则",
    )
    check(all(step["coreRefs"] == draft["refs"] for step in steps), "各岗位冻结引用不一致")
    check(
        head["rev"] == head["revalidatedRev"] == 2
        and head["state"] == "active"
        and not head["stale"]
        and head["sourceKey"] == draft["sourceKey"]
        and head["refs"] == [dict(id=human["id"], rev=human["rev"])],
        "重验基线或旧回执未保留",
    )
    check(
        all(RULE in item["指定参考"] and UPDATED not in item["指定参考"] for item in calls),
        "工作包未引用本轮有效材料",
    )
    check(
        len(service.store.history(pid, human["id"])) == human["rev"],
        "规则版本历史不完整",
    )
    print("PASS 独立临时库回读。5 张工作卡共执行 5 次，1 份自动待核稿，旧规则与待核稿的依赖均可追溯。")
    print("PASS 合成执行器，无真实模型、EDA、TEST 或外部网络。")


def run():
    node = shutil.which("node")
    if not node:
        raise RuntimeError("需本机 Node、Playwright 和 Chromium 浏览器。")
    with fixture() as (srv, desk, calls):
        tmp = str(desk.root.parent)
        env = dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        env.setdefault("NODE_PATH", str(Path(node).parents[1] / "node_modules"))
        payload = dict(
            origin=srv.origin,
            ticket=srv.access.issue(),
            rule=RULE,
            updated=UPDATED,
            project=PROJECT,
            order=ORDER,
            output=OUTPUT,
        )
        trial = subprocess.run(
            [node, str(TESTS / "core_flow.cjs")],
            cwd=TESTS,
            env=env,
            input=json.dumps(payload).encode("utf8"),
            timeout=110,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if trial.returncode:
            raise SystemExit(trial.returncode)
        audit(srv, desk, calls)


if __name__ == "__main__":
    run()
