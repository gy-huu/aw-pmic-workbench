"""Browser regressions for delayed replies, project changes and stale work pages.

Run on Windows with py -B -X utf8 tests/core_races.py. All business data is
generated inside the same isolated fixture used by the core UI acceptance test.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent


def main():
    from core_fixture import check, fixture

    node = shutil.which("node")
    check(node, "需要本机 Node 与 Playwright。")
    with fixture() as (srv, desk, calls):
        service = srv.core()

        def operate(action, **body):
            return service.operate(dict(action=action, requestId=str(uuid4()), **body))

        a = operate("project", name="延迟回执甲组", goal="只用合成依据核对输入")["id"]
        b = operate("project", name="延迟回执乙组", goal="保留本组草稿")["id"]

        def research(pid):
            spec = dict(projectId=pid, flow="technical", task="独立复核合成记录", budget=3200)
            preview = service.preview(spec)
            check(not preview["blockers"], "临时技术预研流程受阻")
            start = len(calls)
            run = operate("dispatch", spec=spec, confirmed=True, digest=preview["digest"])
            until = time.monotonic() + 7
            while time.monotonic() < until:
                with desk.lock:
                    if (
                        not desk.active
                        and desk.rows[run["ids"][-1]]["state"] == "done"
                        and service.view(pid)["cards"]
                    ):
                        check(len(calls) == start + 3, "预研调用次数异常")
                        return run
                time.sleep(0.005)
            raise AssertionError("合成预研没有按计划完成")

        run = research(a)
        key = run["ids"][-1]
        root_pid = operate("project", name="首卡重验", goal="按原目标复核")["id"]
        research(root_pid)
        (root_card,) = service.view(root_pid)["cards"]
        check(
            root_card["code"] == "K001" and not root_card["refs"] and root_card["source"],
            "首卡来源错误",
        )
        operate("activate", projectId=root_pid, id=root_card["id"], rev=1, reason="采纳本版交付")
        proposal = dict(subject="Ｓtraße Ⅰ", title="甲项目审阅专用", summary="合成材料")
        source = operate("stage", projectId=a, proposal=proposal)
        operate(
            "decide",
            projectId=a,
            id=source["id"],
            rev=1,
            sha=source["sha"],
            confirmed=True,
            ackUnknown=True,
            decision="approve",
            note="接收合成材料",
        )
        tmp = str(desk.root.parent)
        env = dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        env.setdefault("NODE_PATH", str(Path(node).parents[1] / "node_modules"))
        request = dict(
            a=a,
            b=b,
            run=run["id"],
            card=key,
            rootProject=root_pid,
            material=source["id"],
            baseHash=source["sha"],
            origin=srv.origin,
            ticket=srv.access.issue(),
        )
        result = subprocess.run(
            [node, str(TESTS / "core_races.cjs")],
            input=json.dumps(request).encode("utf8"),
            cwd=TESTS,
            env=env,
            timeout=100,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise SystemExit(result.returncode)
        with desk.lock:
            cards = service.view(a)["cards"]
            human = [item["body"] for item in cards if item["origin"] == "human"]
            check(
                sorted(human) == sorted(["模拟丢回执重试", "甲的延迟保存", "独立窗口新增知识"]),
                "人工记录数量或内容不一致",
            )
            check(not service.view(b)["cards"], "乙项目意外新增了甲项目材料")
            check(len(calls) == 9 and len(desk.rows) == 6, "存在非预期的派工或重复执行")
            (head,) = service.view(root_pid)["cards"]
            check(
                head["id"] == root_card["id"]
                and head["sourceKey"] == root_card["sourceKey"]
                and head["state"] == "active"
                and not head["stale"]
                and head["rev"] == 3
                and head["refs"] == []
                and head["source"] == "Datasheet R2 第 7 页",
                "仅有外部定位的根卡未完成重验",
            )
            check(
                calls[-1]["最新要求"] == "接着说明上次的口径"
                and calls[-1]["相关历史"]
                == [
                    {"类型": "feedback", "内容": "第二窗口修订"},
                    {"类型": "question", "内容": "先核对参考单位"},
                    {"类型": "answer", "内容": "合成答复 · 先核对参考单位"},
                ],
                "同版追问上下文不连贯",
            )
            check(
                [entry["version"] for entry in desk.rows[key]["history"] if entry["kind"] == "result"]
                == [1, 2],
                "用于错版验证的原稿和修订稿未完整留存",
            )
            check(len(service.state(a)["runs"]) == 1, "预览阶段触发了新增工作")
        print("PASS 临时账本复核，甲项目只有 3 条预期人工记录，乙项目无串入记录，原工作仅一次受控修订。")
        print("PASS 仅本机回环与合成执行器，真实模型、个人项目与工程服务未接入。")


if __name__ == "__main__":
    main()
