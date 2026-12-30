"""Standalone local smoke driver. Only synthetic input under a temporary home."""

from pathlib import Path
import sys, tempfile, os, subprocess, json, threading, shutil
from unittest.mock import patch
from contextlib import ExitStack

root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "员工工作台"))
with ExitStack() as stack:
    home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aw-core-review-"))).resolve()
    os.environ["LOCALAPPDATA"] = str(home)
    os.environ["CODEX_HOME"] = str(home / "unused")
    os.environ["TMP"] = os.environ["TEMP"] = str(home)

    import jobs, server, runner

    def refuse(*a, **k):
        raise AssertionError("unplanned execution")

    stack.enter_context(patch.object(runner, "run", side_effect=refuse))
    stack.enter_context(patch.object(runner, "available", side_effect=refuse))
    stack.enter_context(patch.object(runner, "model_label", return_value="test-only"))
    stack.enter_context(
        patch.object(
            runner,
            "model_status",
            side_effect=lambda enabled, warning="": dict(
                enabled=enabled, model="test-only", warning=warning
            ),
        )
    )
    srv = stack.enter_context(server.Local(0, core_only=True, book_factory=refuse))
    desk = jobs.Desk(home / "isolated", execute=refuse, enabled=False, limit=1)
    stack.callback(desk.close)
    srv.desk = desk
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
    thread.start()
    stack.callback(thread.join, 3)
    stack.callback(srv.shutdown)
    info = dict(origin=srv.origin, one=srv.access.issue(), out=str(home))
    p = subprocess.run(
        [
            shutil.which("node"),
            str(Path(__file__).resolve().with_name("core_review_flow.cjs")),
        ],
        input=json.dumps(info).encode(),
        timeout=90,
    )
    if p.returncode:
        raise SystemExit(p.returncode)
    assert not desk.rows
    files = list((desk.root / "core").glob("projects/*/*/material.json"))
    assert len(files) == 2, len(files)
    for f in files:
        d = json.loads(f.read_bytes())
        assert d["state"] == "approved" and not d["engineeringApproved"]
        assert d["sha"].encode() in f.with_name("index.html").read_bytes()
    assert max(d["major"] for d in (json.loads(f.read_bytes()) for f in files)) == 2
    latest = next(d for d in (json.loads(f.read_bytes()) for f in files) if d["major"] == 2)
    assert latest["comparison"]["changed"] >= 1
    assert not list(home.rglob("cache-trace.tmp"))
    assert len(list(home.rglob("waveform.json"))) == 1
    print(
        "OK | 2 accepted immutable milestones matched | original untouched | 1 waveform.json / 0 CSV cache | no model"
    )
