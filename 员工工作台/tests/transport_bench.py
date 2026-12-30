"""Synthetic HTTP comparison. No live URL, user database or model runner is used."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode

HERE = Path(__file__).resolve()
NEW = HERE.parents[1]
SIZE = 4096
LOOP = "127.0.0.1"
SCHEMA = "staff.transport.v1"


class Invalid(Exception):
    """Keep exceptions in benchmark output independent of paths and response data."""


def check(condition, reason):
    if not condition:
        raise Invalid(reason)


def stats(samples):
    times = sorted(t for t, _, _ in samples)
    lengths = sorted(n for _, n, _ in samples)
    p95 = (95 * len(samples) + 99) // 100 - 1
    return {
        "n": len(samples),
        "median_ms": round(statistics.median(times), 4),
        "p95_ms": round(times[p95], 4),
        "median_bytes": statistics.median(lengths),
        "p95_bytes": lengths[p95],
        "min_bytes": lengths[0],
        "max_bytes": lengths[-1],
        "sum_bytes": sum(lengths),
        "statuses": dict(Counter(status for _, _, status in samples)),
    }


@contextmanager
def isolated(server, desk):
    # Use the application's own HTTP handler. Never invoke server.run, Desk.serve or tick.
    with server.Local(0) as srv:
        check(
            srv.server_address == (LOOP, srv.server_port) and srv.server_port > 0,
            "expected ephemeral loopback server",
        )
        srv.desk = desk
        # One session per temporary server, outside the measured intervals.
        access = getattr(srv, "access", None)
        session = access.redeem(access.issue()) if access is not None else {}
        worker = threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield srv.server_port, session
        finally:
            srv.shutdown()
            worker.join(5)
            check(not worker.is_alive(), "server did not exit")


def request(port, route, body=None, token=None, *, session=None):
    conn = http.client.HTTPConnection(LOOP, port, timeout=25)
    headers = {"Connection": "close", "Accept-Encoding": "identity", "Sec-Fetch-Site": "same-origin"}
    headers.update(session or {})
    if body is not None:
        headers.update(
            {"Content-Type": "application/json", "Origin": f"http://{LOOP}:{port}", "X-AW-Token": token}
        )
    try:
        start = time.perf_counter_ns()
        conn.request("GET" if body is None else "POST", route, body, headers)
        response = conn.getresponse()
        data = response.read()
        end = time.perf_counter_ns()
        check(response.getheader("Content-Length") == str(len(data)), "length mismatch")
        check(response.getheader("Content-Encoding", "identity") == "identity", "unexpected encoding")
        return (
            ((end - start) / 1e6, len(data), str(response.status)),
            data,
            response.getheader("X-AW-Token"),
        )
    finally:
        conn.close()


def decoded(reply, status=200):
    sample, data, _ = reply
    check(sample[2] == str(status), "HTTP status " + sample[2])
    if status == 204:
        check(not data, "204 with body")
        return None
    return json.loads(data)


def fixture_hash(desk, count):
    check(len(desk.rows) == count, "fixture count")
    h = hashlib.sha256()
    for i, item in enumerate(desk.rows.values(), 1):
        check(item["id"] == f"W-{i:03}" and item["state"] == "done", "fixture keys")
        check(item["history"][-1]["text"] == "x" * SIZE, "fixture result")
        h.update(json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        h.update(b"\n")
    return h.hexdigest()


def exercise(port, opts, report, *, session=None):
    fetch = partial(request, port, session=session)
    modern = opts.child == "after"
    init_path = "/api/feed" if modern else "/api/state"
    measures = defaultdict(list)
    total = opts.warmup + opts.repeat
    report["metrics"] = {}

    def record(name, sample, i):
        if i >= opts.warmup:
            measures[name].append(sample)

    def read_full(reply):
        data = decoded(reply)
        tasks = data["tasks"]
        check(len(tasks) == opts.count, "full task count")
        if modern:
            check(
                data["full"] is True and data["cursor"] and not any("history" in t for t in tasks),
                "invalid initial feed",
            )
        else:
            check(
                all(
                    any(h["kind"] == "result" and len(h["text"]) == SIZE for h in t["history"])
                    for t in tasks
                ),
                "missing legacy results",
            )
        return data

    def detail(row, key, rev, expected):
        check((row["id"], row["rev"], row["state"]) == (key, rev, expected), "detail identity")
        check(
            any(h["kind"] == "result" and h["text"] == "x" * SIZE for h in row["history"]),
            "detail result mismatch",
        )

    def card_path(key, rev):
        return "/api/task?" + urlencode({"id": key, "rev": rev}) if modern else init_path

    def feed_path():
        return "/api/feed?" + urlencode({"after": cursor}) if modern else init_path

    def idle(reply):
        if modern:
            decoded(reply, 204)
        else:
            check(read_full(reply)["version"] == version, "unexpected idle version")

    def one_card(reply, key, rev, expected):
        if modern:
            row = decoded(reply)
        else:
            data = read_full(reply)
            check(data["version"] == version, "unexpected state version")
            row = next(t for t in data["tasks"] if t["id"] == key)
        detail(row, key, rev, expected)

    report["phase"] = "first"
    initial = fetch(init_path)
    data = read_full(initial)
    token = initial[2] if modern else data["token"]
    check(isinstance(token, str) and token, "missing session")
    version = data["version"]
    cursor = data.get("cursor", "")
    revisions = {t["id"]: t["rev"] for t in data["tasks"]}
    check(len(revisions) == opts.count, "duplicate id")
    report["first"] = {"ms": round(initial[0][0], 4), "bytes": initial[0][1], "status": initial[0][2]}
    del initial, data

    report["phase"] = "warm_full"
    for i in range(total):
        rep = fetch(init_path)
        full = read_full(rep)
        check(full["version"] == version and full.get("cursor", "") == cursor, "warm snapshot drift")
        record("warm_full", rep[0], i)
        del rep, full

    report["phase"] = "idle"
    for i in range(total):
        rep = fetch(feed_path())
        idle(rep)
        record("idle", rep[0], i)

    # Only a single done -> approved transition per round. Both clients send the same POST.
    # Select the changed detail with the revision learned over HTTP, never from the DB.
    report["phase"] = "one_change"
    for i in range(total):
        key = f"W-{i + 1:03}"
        old = revisions[key]
        body = json.dumps(
            dict(action="approve", id=key, rev=old, note="fixture", requestId=f"{i + 1:032x}")
        ).encode()
        ack = fetch("/api/action", body, token)
        check(decoded(ack) == {"ok": True, "ids": [key]}, "unexpected action receipt")
        record("action_post", ack[0], i)
        rep = fetch(feed_path())
        data = decoded(rep)
        check(data["version"] == version + 1, "expected one committed change")
        version = data["version"]
        if modern:
            check(
                data["full"] is False and len(data["tasks"]) == 1 and data["cursor"] != cursor,
                "expected exactly one delta, no full fallback",
            )
            cursor = data["cursor"]
            row = data["tasks"][0]
            check("history" not in row, "delta contains history")
        else:
            check(len(data["tasks"]) == opts.count, "legacy change must be a full state")
            row = next(t for t in data["tasks"] if t["id"] == key)
        check(
            (row["id"], row["rev"], row["state"]) == (key, old + 1, "approved"), "changed row mismatch"
        )
        revisions[key] = row["rev"]
        record("one_change", rep[0], i)
        cost, size, status = rep[0]
        if modern:
            single = fetch(card_path(key, row["rev"]))
            detail(decoded(single), key, old + 1, "approved")
            cost += single[0][0]
            size += single[0][1]
            status += "+" + single[0][2]
        else:
            detail(row, key, old + 1, "approved")
        record("change_with_detail", (cost, size, status), i)
        del rep, data, row
    report["phase"] = "single_card"
    # An uncached, independently refreshed detail. A legacy in-memory click has no HTTP cost.
    for i in range(total):
        key = f"W-{i + 1:03}"
        rep = fetch(card_path(key, revisions[key]))
        one_card(rep, key, revisions[key], "approved")
        record("single_card", rep[0], i)

    # One reader opens a detail. Other users simultaneously poll an unchanged list.
    # Parse responses only after the whole wave has finished reading its bytes.
    report["phase"] = "concurrent"
    with ThreadPoolExecutor(max_workers=opts.clients) as pool:
        for i in range(total):
            key = f"W-{i + 1:03}"
            routes = [card_path(key, revisions[key])] + [feed_path()] * (opts.clients - 1)
            gate = threading.Barrier(opts.clients, timeout=10)

            def in_wave(route, gate=gate):
                gate.wait()
                return fetch(route)

            batch = list(pool.map(in_wave, routes))
            one_card(batch[0], key, revisions[key], "approved")
            record("concurrent_card", batch[0][0], i)
            for rep in batch[1:]:
                idle(rep)
                record("concurrent_idle", rep[0], i)
            for rep in batch:
                record("concurrent_all", rep[0], i)
            del batch

    report["phase"] = "verify"
    report["metrics"] = {k: stats(v) for k, v in measures.items()}
    check(
        all(
            m["n"]
            == opts.repeat
            * ({"concurrent_idle": opts.clients - 1, "concurrent_all": opts.clients}.get(k, 1))
            for k, m in report["metrics"].items()
        ),
        "sample count mismatch",
    )
    report["committed_changes"] = total


def child(opts):
    result = {"variant": opts.child, "phase": "setup", "ok": False, "errors": []}
    try:
        # Separate interpreters prevent legacy and current modules sharing import state.
        with tempfile.TemporaryDirectory(prefix="staff-http-") as td:
            root = Path(td)
            os.environ["LOCALAPPDATA"] = td
            sys.path[:0] = [str(HERE.parent), str(opts.root.resolve())]
            import bench
            import server

            jobs = server.jobs
            check(
                Path(jobs.__file__).resolve().parent == opts.root.resolve()
                and Path(server.__file__).resolve().parent == opts.root.resolve(),
                "incorrect source",
            )
            check(
                Path(bench.__file__).resolve() == HERE.with_name("bench.py"), "incorrect populate helper"
            )
            desk = bench.populate(jobs, root, opts.count, SIZE)
            try:
                check(
                    Path(desk.db).resolve().parent == root.resolve()
                    and desk.execute is bench.never_execute,
                    "fixture isolation",
                )
                result["fixture_sha256"] = fixture_hash(desk, opts.count)
                base = desk.version
                with isolated(server, desk) as (port, session):
                    exercise(port, opts, result, session=session)
                check(
                    desk.version == base + opts.repeat + opts.warmup and not desk.active,
                    "unexpected desk changes",
                )
                result["ok"] = True
                result["phase"] = "complete"
            finally:
                desk.close()
    except Exception as exc:
        result["ok"] = False
        result["errors"].append(
            {
                "phase": result["phase"],
                "type": type(exc).__name__,
                "reason": str(exc) if isinstance(exc, Invalid) else "benchmark did not complete",
            }
        )
    return result


def run(opts):
    result = {
        "schema": SCHEMA,
        "ok": False,
        "environment": {
            "os": platform.system(),
            "release": platform.release(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "cpu_threads": os.cpu_count(),
            "client_and_server": "same interpreter, different threads",
            "transport": "HTTP loopback, fresh TCP, uncompressed body only",
        },
        "settings": {
            "tasks": opts.count,
            "result_bytes_each": SIZE,
            "repeat": opts.repeat,
            "warmup": opts.warmup,
            "clients": opts.clients,
            "p95": "nearest rank",
        },
        "errors": [],
    }
    for label, root in (("before", opts.before), ("after", opts.after)):
        cmd = [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            str(HERE),
            "--child",
            label,
            "--root",
            str(root.resolve()),
            "--count",
            str(opts.count),
            "--repeat",
            str(opts.repeat),
            "--warmup",
            str(opts.warmup),
            "--clients",
            str(opts.clients),
        ]
        try:
            cp = subprocess.run(cmd, capture_output=True, timeout=600)
            result[label] = json.loads(cp.stdout)
            check(cp.returncode == 0 and result[label]["ok"], "child failed")
        except (subprocess.TimeoutExpired, ValueError, KeyError, Invalid) as exc:
            result["errors"].append({"variant": label, "type": type(exc).__name__})
    if result["errors"]:
        return result
    before, after = result["before"], result["after"]
    if before["fixture_sha256"] != after["fixture_sha256"]:
        result["errors"].append({"reason": "different synthetic task fixtures; comparison refused"})
        return result
    result["comparison"] = {}
    for key, old in before["metrics"].items():
        new = after["metrics"][key]
        result["comparison"][key] = {
            "median_speedup_x": round(old["median_ms"] / new["median_ms"], 3)
            if new["median_ms"]
            else None,
            "p95_speedup_x": round(old["p95_ms"] / new["p95_ms"], 3) if new["p95_ms"] else None,
            "body_reduction_pct": round((1 - new["sum_bytes"] / old["sum_bytes"]) * 100, 6)
            if old["sum_bytes"]
            else None,
        }
    result["ok"] = True
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--before", type=Path, default=NEW.parents[1] / "before" / NEW.name)
    p.add_argument("--after", type=Path, default=NEW)
    p.add_argument("--count", type=int, default=1000)
    p.add_argument("--repeat", type=int, default=25)
    p.add_argument("--warmup", type=int, default=2)
    p.add_argument("--clients", type=int, default=4)
    p.add_argument("--out", type=Path)
    p.add_argument("--child", choices=("before", "after"), help=argparse.SUPPRESS)
    p.add_argument("--root", type=Path, help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.count < 1000 or args.warmup < 0 or args.repeat < 1 or args.repeat + args.warmup > args.count:
        p.error("count >= 1000; repeat >= 1; warmup >= 0; repeat + warmup <= count")
    if not 2 <= args.clients <= 6:
        p.error("2 to 6 clients")
    if not args.child and any(not (d / "server.py").is_file() for d in (args.before, args.after)):
        p.error("pass source directories with --before and --after")
    if args.out and (args.out.exists() or args.out.is_symlink()):
        p.error("choose a new --out file or omit it for stdout")
    report = child(args) if args.child else run(args)
    payload = json.dumps(report, ensure_ascii=True, indent=2)
    print(payload)
    if args.out:
        with args.out.open("x", encoding="utf-8") as f:
            f.write(payload + "\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
