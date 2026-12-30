"""Run local Chromium against an isolated copy or an empty, test-only database."""

import os, sys, tempfile, threading, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server, jobs, test_jobs, bench


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "ui"
    out = Path(os.environ.get("CHECKOUT", str(Path(tempfile.gettempdir()) / 'staff-test-artifacts')))
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="office-ui-") as tmp:
        root = Path(tmp)
        if mode == "many":
            desk = bench.populate(jobs, root, 1000)
        else:
            desk = jobs.Desk(root, execute=test_jobs.answer, enabled=True)
        worker = threading.Thread(target=desk.serve, daemon=True)
        if mode == "ui":
            desk.action(
                dict(
                    action="delegate",
                    goal="隔离检查：核对交接与反例",
                    scope=["layout", "rd_floorplan"],
                    project="隔离用例",
                )
            )
            for _ in range(120):
                desk.tick()
                if desk.rows.get("W-005", {}).get("state") == "review":
                    break
                threading.Event().wait(0.02)
            assert desk.rows["W-005"]["state"] == "review"
            worker.start()
        import eda_runs
        book=eda_runs.RunBook(root / "isolated-engineering",lambda *args: None,allowed=())
        with server.Local(0,book=book) as srv:
            srv.desk = desk
            bg = threading.Thread(target=srv.serve_forever, daemon=True)
            bg.start()
            try:
                print("RESULTS", out)
                result = subprocess.run(
                    ["node", str(ROOT / "tests/visual.cjs"), srv.origin, mode, str(out)],
                    cwd=ROOT,
                    env=dict(os.environ,AW_VISUAL_TICKET=srv.access.issue()),
                    timeout=100,
                )
                if result.returncode:
                    raise SystemExit(result.returncode)
            finally:
                desk.close()
                srv.shutdown()
                bg.join(2)
                if worker.is_alive():
                    worker.join(2)


if __name__ == "__main__":
    main()
