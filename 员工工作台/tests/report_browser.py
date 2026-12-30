"""Isolated Chromium acceptance of the engineering-report editor. No external executors."""

from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import ModuleType
from unittest.mock import patch

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
STAFF = TESTS.parent
sys.path.insert(0, str(STAFF))
SOURCE = "  SYNTHETIC_SOURCE_74C2\n保留换行与两侧空格  "
SNAPSHOT = sha256(SOURCE.encode("utf8")).hexdigest()


def ensure(ok, message):
    if not ok:
        raise AssertionError(message)


def rows(corrected):
    return [
        dict(
            label="电压合计",
            expression="0.1 + 0.2",
            claimed="0.3",
            tolerance="0",
            unit="V",
        ),
        dict(
            label="测试差异",
            expression="7 * 3",
            claimed="21" if corrected else "22",
            tolerance="0",
            unit="mV",
        ),
        dict(
            label="测试分母",
            expression="8 / 2" if corrected else "8 / 0",
            claimed="4",
            tolerance="0",
            unit="µA",
        ),
    ]


def report(corrected):
    fence = chr(96) * 3
    heading = "第二版修订" if corrected else "第一版检查"
    return (
        heading
        + "\n\n"
        + fence
        + "aw-calc\n"
        + json.dumps(rows(corrected), ensure_ascii=False)
        + "\n"
        + fence
    )


def run():
    node = shutil.which("node")
    if not node:
        raise SystemExit("需要本机 Node、Chrome 和 Playwright。")
    external, calls = [], []

    def forbidden(*args, **kwargs):
        external.append(True)
        raise AssertionError("本用例禁止真实配置、模型调用及工程作业")

    with ExitStack() as stack:
        root = Path(
            stack.enter_context(
                tempfile.TemporaryDirectory(prefix="aw-report-browser-")
            )
        )
        # No runner import, credential checks or model profile lookup, including during service startup.
        inert = ModuleType("runner")
        inert.MODEL = "synthetic-model"
        inert.model_label = lambda: "隔离替身"
        inert.available = inert.run = forbidden
        inert.model_status = lambda enabled, warning="": dict(
            enabled=enabled, model="隔离替身", warning=warning
        )
        stack.enter_context(patch.dict(sys.modules, {"runner": inert}))
        stack.enter_context(
            patch.dict(os.environ, {"LOCALAPPDATA": str(root), "CODEX_HOME": str(root)})
        )
        exists = Path.exists

        def only_fixture(p):
            if "中心设计" in p.parts:
                return False
            return exists(p)

        with patch.object(Path, "exists", only_fixture):
            import team

        # Replace even the built-in fallback roster before creating a feed.
        team.WORKERS = [
            dict(
                id="design",
                name="样本岗",
                center="研发中心",
                department="电路设计部",
                role="数值校核",
                brief="本机隔离验收",
                owners=["测试负责人"],
                centerOwners=["测试负责人"],
            )
        ]
        team.ROLES = {entry["id"]: entry for entry in team.WORKERS}
        import eda_runs
        import jobs
        import server

        def fake(prompt, step, stop, schema):
            ensure(schema == team.FINAL and not stop.is_set(), "只允许合成单岗交付")
            text, body = prompt.split("工作包 JSON\n", 1)
            item = json.loads(body)
            ensure(item["phase"] == "manual" and "aw-calc" in text, "未启用工程详表")
            ensure(item["受控摘录指纹"] == SNAPSHOT, "摘录指纹不一致")
            ensure("SYNTHETIC_SOURCE_74C2" in item["指定参考"], "未提供已授权摘录")
            ensure(
                "选入 2/3 行" in item["goal"] and "测试分母" not in item["goal"],
                "选入的核算范围不符",
            )
            corrected = len(calls) == 1
            ensure(len(calls) < 2, "出现额外调用")
            if corrected:
                ensure(
                    "按原名修正" in str(item.get("最新要求")), "退回意见未传给执行岗"
                )
            calls.append(item["phase"])
            step("本机隔离模拟")
            return dict(
                text=json.dumps(
                    dict(
                        deliverable=report(corrected),
                        needs_decision=False,
                        decision="",
                        next_step="请复核本版指标",
                    ),
                    ensure_ascii=False,
                ),
                engine="合成执行器",
                proof="本机替身",
            )

        desk = jobs.Desk(root / "staff", execute=fake, enabled=True, limit=1)
        worker = threading.Thread(target=desk.serve, daemon=True)
        worker.start()
        try:
            book = eda_runs.RunBook(root / "empty", execute=forbidden, allowed=())
            with server.Local(0, book=book) as srv:
                srv.desk = desk
                srv.peer_origin = None
                bg = threading.Thread(
                    target=srv.serve_forever,
                    kwargs={"poll_interval": 0.04},
                    daemon=True,
                )
                bg.start()
                try:
                    cfg = dict(
                        origin=srv.origin,
                        ticket=srv.access.issue(),
                        source=SOURCE,
                        digest=SNAPSHOT,
                        rows=rows(False),
                        fixed=rows(True),
                        v1=report(False),
                        v2=report(True),
                    )
                    env = dict(
                        os.environ, TEMP=str(root), TMP=str(root), TMPDIR=str(root)
                    )
                    env.setdefault(
                        "NODE_PATH", str(Path(node).parents[1] / "node_modules")
                    )
                    result = subprocess.run(
                        [node, str(TESTS / "report_browser.cjs")],
                        input=json.dumps(cfg).encode("utf8"),
                        cwd=TESTS,
                        env=env,
                        timeout=90,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if result.returncode:
                        raise SystemExit(result.returncode)
                    ensure(not book.summary()["jobs"], "工程台账非空")
                finally:
                    srv.shutdown()
                    bg.join(3)
            ensure(
                not external and len(calls) == 2 and len(desk.rows) == 1,
                "执行次数或临时任务数异常",
            )
            card = next(iter(desk.rows.values()))
            ensure(
                card["state"] == "approved" and not card["mathPending"],
                "修订稿未接收或仍有待核项",
            )
            ensure(
                card["sourceDigest"] == SNAPSHOT and card["frozenExcerpt"] == SOURCE,
                "保存的只读快照不一致",
            )
            deliverables = [e for e in card["history"] if e["kind"] == "result"]
            ensure(len(deliverables) == 2, "结果版次数量不正确")
            for i, item in enumerate(deliverables):
                expected = ["pass"] * 3 if i else ["pass", "mismatch", "invalid"]
                ensure(
                    [r["status"] for r in item["checks"]] == expected, "复算状态不一致"
                )
                ensure(
                    report(bool(i)) in item["text"] and SOURCE not in item["text"],
                    "交付正文不完整或混入摘录",
                )
            ensure(
                [e["version"] for e in card["history"] if e["kind"] == "approve"]
                == [2],
                "错误版本被接收",
            )
            print(
                "PASS 临时台账回读，V1 超差与无效均保留，V2 三行通过且仅接收 V2。合成执行 2 次，外部调用 0 次。"
            )
        finally:
            desk.close()
            worker.join(4)


if __name__ == "__main__":
    run()
