"""Real Chrome, HTTP, routing, DPAPI and SQLite. Both paid transports are replaced locally."""

from contextlib import ExitStack
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.error
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from core_fixture import fixture, check

TESTS = Path(__file__).resolve().parent
OUTPUT = "合成知识交付，复验温度边界。"
CHOICE = dict(
    action="ask_engineer",
    question="本次重点验证哪组启动条件？",
    why="低温偏置与额定负载可能分别限制启动余量。",
    multi_select=True,
    options=[
        dict(id="A", label="低温启动", tradeoff="覆盖偏置下限，需额外冷却时间"),
        dict(id="B", label="额定负载", tradeoff="贴近实际工作点，不能替代空载测试"),
        dict(id="C", label="空载边界", tradeoff="便于观察过冲，无法验证带载恢复"),
    ],
)


def main():
    paths = []
    node = shutil.which("node")
    check(bool(node), "需要本机 Node、Playwright 和 Chrome。")
    api_key = "SyntheticOnly_" + uuid4().hex
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ))
        for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AW_CODEX_MODEL", "AW_CODEX_TIER"):
            os.environ.pop(k, None)
        # A sibling of the isolated LOCALAPPDATA fixture, never its descendant.
        materials = Path(
            stack.enter_context(tempfile.TemporaryDirectory(prefix="v11-project-", dir=TESTS.parents[1]))
        ).resolve()
        netlist = "private-raw-header\nRTEST out 0 4k 温度边界\nend\n".encode("gb18030")
        (materials / "top.scs").write_bytes(netlist)
        (materials / "parse.py").write_bytes(b"token = line.strip()\n")
        (materials / "skip.log").write_bytes(b"Bearer no-model-access-fixture")
        (materials / ".env.local.txt").write_bytes(b"do-not-transfer")
        package = Path(sys.argv[1]) if len(sys.argv) == 2 else None
        srv, desk, calls = stack.enter_context(fixture(native=True, package=package))
        import model_router
        import runner

        svc = srv.core()
        root = desk.root.parent
        check(srv.server_port not in (18743, 18745, 8743), "require disposable port")
        pid = svc.operate(
            dict(action="project", name="V1.1 冷启动", goal="比较电源架构", requestId=uuid4().hex)
        )["id"]
        card = svc.operate(
            dict(
                action="capture",
                projectId=pid,
                body="rareFixture47 · 低温样本",
                title="K 试样",
                source="bench A",
                scope="样本一",
                state="active",
                requestId=uuid4().hex,
            )
        )
        check(card["code"] == "K001", "wrong seed")
        svc.operate(
            dict(action="capture", projectId=pid, body="rareFixture47 · DRAFT_ONLY", requestId=uuid4().hex)
        )

        def respond(prompt, schema, model, effort):
            for banned in (
                api_key,
                str(materials),
                "DRAFT_ONLY",
                "no-model-access-fixture",
                "private-raw-header",
                "do-not-transfer",
            ):
                check(banned not in prompt, "unapproved material in prompt")
            data = json.loads(prompt.split("工作包 JSON\n", 1)[1])
            step = data["本轮步骤"]["step"]
            paths.append((data["id"], model, effort, step))
            check(set(schema["properties"]) == set(schema["required"]), "loose schema")
            check(not schema["additionalProperties"], "open schema")
            replies = [
                dict(action="search_knowledge", card_codes=["K001"], queries=["rareFixture47"]),
                dict(action="read_system_files", op="list", root="R1"),
                dict(action="read_system_files", op="search", queries=["RTEST"]),
                dict(
                    action="read_system_files",
                    op="read",
                    files=[dict(root="R1", path="top.scs", start_line=2, end_line=2)],
                ),
                CHOICE,
                dict(action="deliver", deliverable="按工程师选择核对冷启动和带载工况。"),
            ]
            if data["id"] == "W-001":
                check(model == "gemini-helium" and effort == "high", "department routing")
                if step > 1:
                    check("低温样本" in prompt, "missing second search")
                if step == 3:
                    check("R1/top.scs" in prompt and "RTEST out" not in prompt, "listing exposed body")
                if step == 6:
                    check(
                        "RTEST out 0 4k 温度边界" in prompt and "同时记录峰值" in prompt, "lost checkpoint"
                    )
                    check(data["本轮步骤"]["allowed"] == ["deliver"], "cap not enforced")
                result = replies[step - 1]
            elif data["phase"] == "check":
                check(model == "gemini-4-carbon" and effort == "xhigh", "review routing")
                result = dict(action="deliver", report="隔离复核完成。", fixes=[])
            elif data["phase"] == "summary":
                result = dict(action="deliver", deliverable=OUTPUT, next_step="实测后再决定。")
            else:
                result = dict(action="deliver", deliverable="合成设计材料。")
            defaults = {"string": "", "array": [], "boolean": False}
            shaped = {k: defaults[v["type"]] for k, v in schema["properties"].items()}
            return json.dumps({**shaped, **result}, ensure_ascii=False)

        retries = []

        class Interactions:
            def open(self, req, timeout):
                check(req.full_url == model_router.GEMINI_URL and req.get_method() == "POST", "endpoint")
                check(req.get_header("X-goog-api-key") == api_key and timeout > 0, "credential blocked")
                raw = json.loads(req.data)
                data = json.loads(raw["input"].split("工作包 JSON\n", 1)[1])
                if data["id"] == "W-001" and data["本轮步骤"]["step"] == 6:
                    retries.append(raw["input"])
                    if len(retries) == 1:
                        raise urllib.error.HTTPError(req.full_url, 429, api_key, None, io.BytesIO())
                check(
                    raw["store"] is False and raw["response_format"]["mime_type"] == "application/json",
                    "request storage or format",
                )
                answer = respond(
                    raw["input"],
                    raw["response_format"]["schema"],
                    raw["model"],
                    raw["generation_config"]["thinking_level"],
                )
                return io.BytesIO(
                    json.dumps(
                        dict(
                            steps=[dict(type="model_output", content=[dict(type="text", text=answer)])],
                            usage=dict(
                                total_input_tokens=42, total_output_tokens=12, total_thought_tokens=3
                            ),
                        )
                    ).encode()
                )

        def codex(prompt, event, stop, schema, *, profile, effort):
            check(not stop.is_set(), "unexpected cancel")
            check(profile.model == "gpt-6.3-astra", "unexpected local model")
            event("临时执行器")
            return dict(
                text=respond(prompt, schema, profile.model, effort),
                engine="fixture",
                proof="输入 30 / 输出 12 tokens · 耗时 0.1 秒",
            )

        stack.enter_context(patch.object(runner, "_exe", return_value="isolated"))
        stack.enter_context(patch.object(runner, "run", side_effect=codex))
        stack.enter_context(
            patch.object(model_router.urllib.request, "build_opener", return_value=Interactions())
        )
        env = dict(os.environ, TEMP=str(root), TMP=str(root), TMPDIR=str(root))
        env.setdefault("NODE_PATH", str(Path(node).parents[1] / "node_modules"))
        config = dict(
            origin=srv.origin,
            ticket=srv.access.issue(),
            key=api_key,
            project=pid,
            materials=str(materials),
            out=str(root),
        )
        result = subprocess.run(
            [node, str(TESTS / "core_v11.cjs")],
            env=env,
            timeout=112,
            input=json.dumps(config).encode(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        check(result.returncode == 0, "Chrome V1.1 场景未完成")
        check(not calls and len(paths) == 10, "unexpected transport use")
        check(len(retries) == 2 and retries[0] == retries[1], "retry must reuse the same checkpoint")
        check([p[3] for p in paths if p[0] == "W-001"] == list(range(1, 7)), "duplicate tool or question")
        check(("W-003", "gpt-6.3-astra", "high", 1) in paths, "missing worker override")
        check(("W-002", "gpt-6.3-astra", "medium", 1) in paths, "missing default")
        first = desk.rows["W-001"]
        check(first["attempts"] == 1 and len(first["agentSteps"]) == 6, "resume lost its step")
        check([x["op"] for x in first["sysReadAudit"]] == ["list", "search", "read"], "wrong audit")
        listing, search, read = first["sysReadAudit"]
        check(listing["status"] == "listed" and listing["count"] == 3, "not a compact listing")
        check(
            not listing["path"] and not listing["bytes"] and not listing["sha256"],
            "unexpected file receipt",
        )
        for row in (search, read):
            check(
                row["path"] == "top.scs" and row["startLine"] == row["endLine"] == 2, "wrong emitted line"
            )
            check(
                row["bytes"] == len(netlist) and row["sha256"] == hashlib.sha256(netlist).hexdigest()[:12],
                "audit must hash original bytes",
            )
        check([x["kind"] for x in first["history"]].count("retry") == 1, "missing explicit retry")
        check([x["kind"] for x in first["history"]].count("choice_question") == 1, "duplicate question")
        check([x["kind"] for x in first["history"]].count("choice_answer") == 1, "duplicate answer")
        check(not desk.active and not desk._pending, "worker still active")
        check(api_key.encode() not in (svc.store.root / "gemini_key.dpapi").read_bytes(), "plaintext")
        with ZipFile(root / "handoff.zip") as z:
            check(z.testzip() is None, "bad zip")
            for line in z.read("SHA256SUMS.txt").decode().splitlines():
                digest, name = line.split("  ", 1)
                check(hashlib.sha256(z.read(name)).hexdigest() == digest, "bad hash")
            index = json.loads(z.read("index.json"))
            step = index["runs"][0]["steps"][0]
            check(step["sysReadAudit"] == first["sysReadAudit"], "missing read receipts")
            check("仅列目录 · 3 项" in z.read("版本与复验.md").decode(), "missing listing summary")
            check(step["coreDynamicRefs"] == [dict(id=card["id"], rev=card["rev"])], "missing reference")
            content = b"".join(z.read(name) for name in z.namelist())
            for needle in (
                api_key,
                api_key[:9],
                api_key[-10:],
                str(materials),
                "RTEST out",
                "private-raw-header",
                "skip.log",
                "parse.py",
            ):
                check(needle.encode() not in content, "unexpected archive content")
        check(api_key not in json.dumps(desk.rows), "credential in queue")
        print(
            "PASS 真实 DPAPI、临时 SQLite、三级路由与双通道请求。模拟 429 后原步续跑，10 次成功回执，交接包摘要一致。"
        )


if __name__ == "__main__":
    main()
