"""Immutable small task projections. Incremental reads never transmit the transcript."""

from collections import deque
import json
import secrets
import threading

import runner
import team


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def projection(t):
    keys = (
        "id",
        "title",
        "worker",
        "state",
        "phase",
        "group",
        "source",
        "deps",
        "project",
        "created",
        "updated",
        "rev",
        "started",
        "live",
        "attempts",
        "mode",
    )
    item = {k: t.get(k) for k in keys}
    # Legacy default titles copied a piece of the body. Do not project that text.
    goal = t.get("goal", "")
    if goal and any(
        item["title"].removeprefix("综合交付 · ").removeprefix("独立复核 · ") == goal[:n]
        for n in (44, 58)
    ):
        item["title"] = "工作记录 " + t["id"]
    result_version = 0
    rework = []
    attempts = []
    for entry in t["history"]:
        if (
            entry["kind"] == "assign"
            and entry["by"] == "调度服务"
            and entry.get("mode") != "ask"
            and t.get("deps")
            and t.get("phase") in ("check", "summary")
        ):
            attempts.append(
                {"at": entry["at"], "versions": entry.get("source_versions", {}), "n": len(attempts) + 1}
            )
        if entry["kind"] == "result":
            result_version = entry.get("version", 0)
        if entry["kind"] == "feedback" and (entry.get("from_id") or "AI 复核" in entry["by"]):
            rework.append(
                {"from": entry.get("from_id", ""), "at": entry["at"], "version": entry.get("version", 0)}
            )
    item.update(resultVersion=result_version)
    for flag in ("summaryPaused", "open_findings", "collaborate","mathPending"):
        if t.get(flag):
            item[flag] = True
    if t.get("staleSource"):
        item["staleSource"] = t["staleSource"]
    if t.get("supersededBy"):
        item["supersededBy"] = t["supersededBy"]
    if attempts:
        item["transfers"] = attempts
    if rework:
        item["rework"] = rework
    if t.get("source_version") is not None:
        item["sourceVersion"] = t["source_version"]
    return item


class Feed:
    """One in-process generation. Reboot, old cursor or a lost delta forces a complete snapshot."""

    def __init__(self):
        self.lock = threading.Lock()
        self.epoch = secrets.token_hex(10)
        self.serial = 0
        self.entries = {}
        self.events = deque(maxlen=256)
        self.version = 0
        self.enabled = False
        self.warning = ""
        self.workers = [{k: v for k, v in w.items() if k != "instructions"} for w in team.WORKERS]
        self._cached = None

    def publish(self, tasks, version, enabled, warning):
        changes = {t["id"]: projection(t) for t in tasks}
        with self.lock:
            if (
                not changes
                and self.version == version
                and self.enabled == enabled
                and self.warning == warning
                and self.serial
            ):
                return
            self.version, self.enabled, self.warning = version, enabled, warning
            self.serial += 1
            self.entries.update(changes)
            self.events.append((self.serial, tuple(changes)))
            self._cached = None

    def read(self, since):
        with self.lock:
            cursor = self.epoch + "." + str(self.serial)
            if since == cursor:
                return cursor, b""
            epoch, _, index = since.partition(".")
            sn = (
                int(index)
                if epoch == self.epoch and index.isascii() and index.isdecimal() and len(index) < 18
                else -1
            )
            keys = None
            if self.events and self.events[0][0] - 1 <= sn < self.serial:
                keys = dict.fromkeys(k for seq, ids in self.events if seq > sn for k in ids)
            if keys is None and self._cached is not None:
                return cursor, self._cached
            data = {
                "cursor": cursor,
                "full": keys is None,
                "version": self.version,
                **runner.model_status(self.enabled, self.warning),
                "tasks": [self.entries[k] for k in (self.entries if keys is None else keys)],
            }
            if keys is None:
                data["workers"] = self.workers
        # Encoding must not delay start, cancellation or receipt of an active job.
        buf = encode(data)
        if keys is None:
            with self.lock:
                if cursor == self.epoch + "." + str(self.serial):
                    self._cached = buf
        return cursor, buf
