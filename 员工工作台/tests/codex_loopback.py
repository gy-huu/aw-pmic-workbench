"""Optional real CLI contract probe against an ephemeral synthetic Responses server only.

Run with Python -I -S -B. No user profiles, model credentials, external endpoints or desktop ports.
"""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_agent
import runner

SCHEMA = core_agent.schema(["deliver", "search_knowledge", "ask_engineer", "read_system_files"])
EMPTY = {"string": "", "array": [], "boolean": False}
RESULT = {k: EMPTY[v["type"]] for k, v in SCHEMA["properties"].items()}
RESULT.update(action="deliver", deliverable="offline verified")


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.send_error(403)

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        message = json.dumps(RESULT)
        item = dict(
            type="message",
            id="msg_0001",
            role="assistant",
            status="completed",
            phase="final_answer",
            content=[dict(type="output_text", text=message)],
        )
        usage = dict(
            input_tokens=20,
            input_tokens_details=dict(cached_tokens=0),
            output_tokens=16,
            output_tokens_details=dict(reasoning_tokens=5),
            total_tokens=36,
        )
        frames = [
            dict(type="response.created", response=dict(id="resp_001", status="in_progress")),
            dict(
                type="response.output_item.added",
                output_index=0,
                item=dict(item, status="in_progress", content=[]),
            ),
            dict(
                type="response.content_part.added",
                item_id=item["id"],
                output_index=0,
                content_index=0,
                part=dict(type="output_text", text=""),
            ),
            dict(
                type="response.output_text.delta",
                item_id=item["id"],
                output_index=0,
                content_index=0,
                delta=message,
            ),
            dict(
                type="response.output_text.done",
                item_id=item["id"],
                output_index=0,
                content_index=0,
                text=message,
            ),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(
                type="response.completed",
                response=dict(id="resp_001", status="completed", output=[item], usage=usage),
            ),
        ]
        data = "".join(
            "event: " + frame["type"] + "\ndata: " + json.dumps(dict(frame, sequence_number=i)) + "\n\n"
            for i, frame in enumerate(frames)
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def probe(exe):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-cli-probe-")))
        tmp = root / "temp"
        tmp.mkdir()
        home = root / "user"
        home.mkdir()
        srv = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Model))
        assert srv.server_port not in (18745, 18743, 8743)
        srv.requests = []
        url = f"http://127.0.0.1:{srv.server_port}"
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        stack.callback(thread.join, 2)
        stack.callback(srv.shutdown)
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in ("WINDIR", "SYSTEMROOT", "COMSPEC", "PATHEXT", "SYSTEMDRIVE")
        }
        env.update(
            dict.fromkeys(("CODEX_HOME", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA"), str(home))
        )
        env.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(tmp)))
        env.update(
            PATH=str(Path(exe).parent) + os.pathsep + os.environ["SYSTEMROOT"] + "\\System32",
            HTTPS_PROXY=url,
            HTTP_PROXY=url,
            ALL_PROXY=url,
            NO_PROXY="127.0.0.1,localhost",
            OTEL_SDK_DISABLED="true",
            DO_NOT_TRACK="1",
        )
        version = (
            subprocess.check_output(
                [exe, "--version"], env=env, cwd=tmp, timeout=10, stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )

        def local_process(cmd, **kw):
            assert 'service_tier="priority"' in cmd
            options = [
                'model_provider="awlocal"',
                'model_providers.awlocal.name="AW local test"',
                f'model_providers.awlocal.base_url="{url}/v1"',
                'model_providers.awlocal.wire_api="responses"',
                "model_providers.awlocal.requires_openai_auth=false",
                "model_providers.awlocal.supports_websockets=false",
                "model_providers.awlocal.request_max_retries=0",
                "model_providers.awlocal.stream_max_retries=0",
                "analytics.enabled=false",
                "feedback.enabled=false",
            ]
            kw["env"] = env
            return subprocess.Popen(
                [*cmd[:-1], *[part for val in options for part in ("-c", val)], cmd[-1]], **kw
            )

        process = SimpleNamespace(**{**vars(subprocess), "Popen": local_process})
        stack.enter_context(patch.multiple(runner, _exe=lambda: exe, TIMEOUT=20, subprocess=process))
        result = runner.run(
            "Synthetic loopback response only.",
            lambda _: None,
            threading.Event(),
            SCHEMA,
            profile=runner.ModelProfile(runner.MODEL, "priority"),
            effort="high",
        )
        assert json.loads(result["text"]) == RESULT
        assert result["usage"]["input"] == 20 and result["usage"]["output"] == 16
        (raw,) = srv.requests
        assert raw["model"] == runner.MODEL and raw["reasoning"]["effort"] == "high"
        assert raw["text"]["format"]["schema"] == SCHEMA
        assert all(tool.get("name") == "request_user_input" for tool in raw.get("tools", []))
        print(
            version,
            "PASS · 本机模拟请求 1 次 · 严格 Schema · high · 输入 20 / 输出 16 tokens",
            "· 模拟通道收到的档位",
            raw.get("service_tier") or "未转发",
        )


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("此离线探测仅面向 Windows 上已安装的 Codex CLI。")
    candidates = [
        runner._exe(),
        runner._windows_exe({"LOCALAPPDATA": os.getenv("LOCALAPPDATA")}),
        runner._windows_exe({"ProgramFiles": os.getenv("ProgramFiles")}),
    ]
    if not any(candidates):
        raise SystemExit("未找到可用于离线探测的 Codex CLI。")
    for executable in dict.fromkeys(filter(None, candidates)):
        probe(executable)
