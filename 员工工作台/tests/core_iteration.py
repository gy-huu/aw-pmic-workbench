"""A complete engineering iteration, on a synthetic, in-memory-authorized local desktop."""

from pathlib import Path
import sys
import os
import json
import shutil
import subprocess
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).parent))
from core_fixture import fixture

delivery = """合成支路算术核对。
~~~aw-calc
[{"label":"支路电流合计","expression":"2+3","claimed":"5","unit":"mA","tolerance":"0"}]
~~~"""

with fixture(delivery=delivery) as (srv, desk, calls):
    svc = srv.core()

    def change(action, **fields):
        return svc.operate(dict(action=action, requestId=uuid4().hex, **fields))

    pid = change("project", name="材料联调 · 合成", goal="评估接口尺寸优化，区分输入与实际修改。")["id"]
    old = change(
        "stage",
        projectId=pid,
        proposal=dict(
            title="隔离候选",
            subject="合成支路",
            summary="尺寸与稳定性仍需复核",
            geometry=dict(
                schema="aw.design.geometry.v1",
                layout=dict(
                    bbox=[0, 0, 8.5, 4.2],
                    unit="µm",
                    shapes=[
                        dict(type="rect", id="x1", layer="LOCAL_REFERENCE_SHAPE", bbox=[0.1, 1.1, 2.3, 3.5])
                    ],
                ),
            ),
            checks=[dict(name="接口核对", detail="需要重新核实边界。", status="unverified")],
        ),
    )
    feedback = "需同时比较接口面积与信号摆幅。"
    change(
        "decide",
        projectId=pid,
        **{k: old[k] for k in ("id", "rev", "sha")},
        decision="return",
        confirmed=True,
        note=feedback,
    )
    node = shutil.which("node")
    env = dict(os.environ, TEMP=str(desk.root.parent), TMP=str(desk.root.parent))
    config = dict(origin=srv.origin, grant=srv.access.issue(), feedback=feedback, out=str(desk.root.parent))
    result = subprocess.run(
        [node, str(Path(__file__).with_suffix(".cjs"))],
        env=env,
        input=json.dumps(config).encode(),
        timeout=70,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise SystemExit(result.returncode)
    assert len(calls) == 5
    assert all(feedback in json.dumps(c, ensure_ascii=False) for c in calls)
    assert "LOCAL_REFERENCE_SHAPE" not in json.dumps(calls)
    accepted = svc.reviews.gate.detail(pid, old["id"])
    assert accepted["state"] == "approved" and accepted["major"] == 1 and accepted["rev"] == 2
    assert accepted["sourceJob"] == calls[-1]["id"]
    old_delivery = svc.reviews._job(pid, accepted["sourceJob"])
    assert old_delivery["basisUnavailable"] and old_delivery["checks"][-1]["name"] == "参考图纸"
    assert accepted["checks"] == old_delivery["checks"][:-1]
    assert [row["status"] for row in accepted["checks"]] == ["passed", "unverified"]
    assert list(item["decision"] for item in accepted["feedback"]) == ["return", "approve"]
    assert len(svc.view(pid)["cards"]) == 3
    assert not accepted["engineeringApproved"]
    print(
        "PASS 原候选退回 → 5 岗分别执行一次 → 绑定新来源 r2 → 接收 1 个材料节点，3 张待核卡。未写工程库。"
    )
