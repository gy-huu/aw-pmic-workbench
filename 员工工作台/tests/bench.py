"""Reproducible, synthetic load only. No credentials, no live calls and no real DB."""

import sys
import json
import argparse
from pathlib import Path
import time
import sqlite3
from contextlib import closing
import statistics
import tempfile


def bootstrap(base):
    sys.path.insert(0, str(base.resolve()))
    import jobs

    return jobs


def never_execute(*args):
    raise AssertionError("this benchmark must never start an agent")


def populate(jobs, root, count, size=4096):
    d = jobs.Desk(root, execute=never_execute, enabled=True)
    # Reproducible long ASCII documents, identical in both versions.
    data = "x" * size
    start = "2026-01-01T00:00:00+00:00"
    with closing(sqlite3.connect(d.db)) as c, c:
        for ix in range(count):
            w = jobs.team.WORKERS[ix % len(jobs.team.WORKERS)]
            base = d.create(w["id"], f"离线基准 {ix}", data[:512], "测试数据", "基准测试", stamp=start)
            d.log(base, "result", data, engine="isolated fixture", state="done", at=start)
            c.execute("insert into jobs values(?,?)", (base["id"], json.dumps(base, ensure_ascii=False)))
        c.execute("insert into changes(stamp,items) VALUES(?,?)", (start, "[]"))
    return jobs.Desk(root, execute=never_execute, enabled=True)


def percentile(values):
    vals = sorted(values)
    return {
        "median_ms": round(statistics.median(vals), 4),
        "p95_ms": round(vals[max(0, (95 * len(vals) + 99) // 100 - 1)], 4),
    }


def clock(fn, reps):
    t = []
    for i in range(reps):
        st = time.perf_counter()
        out = fn(i)
        t.append(1000 * (time.perf_counter() - st))
    return percentile(t), out


def run(base, count, reps):
    jobs = bootstrap(base)
    with tempfile.TemporaryDirectory(prefix="staff-bench-") as td:
        start = time.perf_counter()
        desk = populate(jobs, Path(td), count)
        report = {"tasks": count, "repetitions": reps, "result_bytes_each": 4096}
        report["fixture_build_ms"] = round(1000 * (time.perf_counter() - start), 4)

        def full(i):
            return len(json.dumps(desk.view(), ensure_ascii=False, separators=(",", ":")).encode())

        report["legacy_view"], report["legacy_bytes"] = clock(full, reps)
        has_feed = hasattr(desk, "feed")
        if has_feed:

            def initial(i):
                return desk.feed("")

            report["summary_view"], data = clock(initial, reps)
            report["summary_bytes"] = len(data[1])
            cursor = data[0]

            def idle(i):
                return len(desk.feed(cursor)[1])
        else:
            idle = full
            report["summary_view"] = report["legacy_view"]
            report["summary_bytes"] = report["legacy_bytes"]
        report["idle_read"], report["idle_bytes"] = clock(idle, reps)
        report["idle_tick"], _ = clock(lambda _: desk.tick(), reps * 3)

        def action(i):
            k = f"W-{i + 1:03}"
            t = desk.rows[k]
            desk.action(dict(action="approve", id=k, rev=t["rev"], note="fixture"))

        report["approve"], _ = clock(action, reps)
        if has_feed:
            report["incremental_bytes_after_approvals"] = len(desk.feed(cursor)[1])
        desk.close()
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--repeat", type=int, default=25)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not 1 <= args.repeat <= args.count:
        parser.error("repeat must be between 1 and count")
    output = json.dumps(run(Path(args.root), args.count, args.repeat), ensure_ascii=False, indent=2)
    print(output)
    if args.out:
        args.out.write_text(output + "\n", encoding="utf8")
