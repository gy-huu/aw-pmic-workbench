"""Authenticated loopback search, batched exports and version-bound downloads only.

Uses CoreHTTP's disposable local service, isolated stores, and disabled CLI/EDA.
"""

from contextlib import contextmanager
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS)]
import core_export
import test_core_http as http_fixture


@unittest.skipUnless(os.name == "nt", "The isolated desktop fixture uses a local Windows scratch area")
class CoreSearch(unittest.TestCase):
    def setUp(self):
        # Share only the existing test harness. Each test gets its own Desk,
        # local port, one-use login, private directory and trial path.
        self.http = http_fixture.CoreHTTP()
        self.addCleanup(self.http.doCleanups)
        self.http.setUp()
        self.addCleanup(self.http.tearDown)
        self.pid = self.http.project()
        self.service = self.http.srv.core()
        self.store = self.service.store

    def tearDown(self):
        self.assertFalse(self.http.calls)

    def capture(self, body, **overrides):
        fields = dict(
            projectId=self.pid, body=body, title="中文条目", state="active", scope="室温", source="纸面资料"
        )
        return self.http.post("capture", **dict(fields, **overrides))

    def revise(self, card, **changes):
        return self.http.post(
            "revise", projectId=self.pid, id=card["id"], rev=card["rev"], reason="合成回归修订", **changes
        )

    def search(self, query, **fields):
        return self.http.get("search", q=query, **dict(dict(project=self.pid), **fields))

    def test_private_get_requires_explicit_project_login_and_bounded_nonempty_query(self):
        card = self.capture("AUTH_ONLY")
        url = "/api/core?read=search&project=" + self.pid + "&q=AUTH_ONLY"
        for auth in (
            {},
            {"Cookie": self.http.auth["Cookie"]},
            {"X-AW-Session": self.http.auth["X-AW-Session"]},
        ):
            result, _ = self.http.request(url, auth=auth, expected=401)
            self.assertNotIn(card["id"], str(result))
        for bad in ("", " \t ", "\0", "a" * 201, "中" * 201):
            self.search(bad, expected=400)
        self.search("x", project="invalid", expected=400)
        self.search("x", project="P-" + uuid4().hex, expected=409)
        self.http.get("search", q="AUTH_ONLY", expected=400)
        self.http.get("search", project=self.pid, expected=400)
        self.http.request(url + "&q=another", expected=400)
        self.assertEqual(self.search("中" * 200)["ids"], [])
        self.assertEqual(self.search("AUTH_ONLY")["ids"], [card["id"]])

    def test_terms_can_match_across_columns_and_after_the_state_excerpt(self):
        a = self.capture(
            "段" * 330 + "末端反馈 Ω",
            title="热关断",
            scope="VIN=3.3V",
            source="AN-07 第 9 页",
            tags=["QFN", "测试批号123"],
        )
        self.capture("末端反馈 Ω", title="热关断", scope="VIN=3.3V", source="AN-07 第 9 页", tags=["QFN"])
        state = self.http.get(project=self.pid)
        first = next(c for c in state["cards"] if c["id"] == a["id"])
        self.assertNotIn("末端反馈", first["excerpt"])
        response = self.search(" 热关断　ＶＩＮ=3.3ｖ an-07\tqfn 末端反馈   测试批号123 ")
        self.assertEqual(response, dict(ids=[a["id"]], version=state["version"]))
        self.assertEqual(self.search(a["code"].lower())["ids"], [a["id"]])
        self.assertEqual(self.search(a["id"].upper())["ids"], [a["id"]])
        self.assertEqual(self.search(a["code"] + "@R1")["ids"], [a["id"]])
        self.assertEqual(self.search("热关断 QFN 并不存在的词")["ids"], [])
        self.assertEqual(self.http.get(project=self.pid)["version"], state["version"])

    def test_same_project_heads_include_review_statuses_but_never_older_text(self):
        a = self.capture("原修订符号", title="搜本项目")
        b = self.capture("待核材料", title="搜本项目", state="draft")
        c = self.capture("撤回材料", title="搜本项目")
        self.http.post("retire", projectId=self.pid, id=c["id"], rev=c["rev"], reason="不再沿用")
        self.revise(a, body="替换正文")
        foreign = self.http.project("隔离项目", "外部目标")
        outside = self.capture("原修订符号", title="搜本项目", projectId=foreign)
        self.assertEqual(self.search("原修订符号")["ids"], [])
        self.assertEqual(self.search("搜本项目", project=foreign)["ids"], [outside["id"]])
        selected = self.search("搜本项目")
        state = self.http.get(project=self.pid)
        self.assertEqual(selected["ids"], [card["id"] for card in state["cards"]])
        self.assertEqual(set(selected["ids"]), {a["id"], b["id"], c["id"]})
        self.assertNotIn(outside["id"], json.dumps(selected))
        self.assertEqual(self.search("替换正文")["ids"], [a["id"]])

    def test_literal_words_cross_case_folding_and_private_metadata_exclusion(self):
        a = self.capture("最坏偏差 2.5% Straße", tags=["I_LOAD"])
        self.capture("最坏偏差 2.5x Strasse", tags=["IXLOAD"])
        self.assertEqual(self.search("STRASSE I_LOAD 2.5%")["ids"], [a["id"]])
        self.assertEqual(self.search("％")["ids"], [a["id"]])
        self.assertEqual(self.search("_")["ids"], [a["id"]])
        self.assertFalse(self.search("sourceKey")["ids"])
        self.assertFalse(self.search("paperNOTUSED")["ids"])
        old = self.http.get(project=self.pid)
        self.revise(a, body="新修订")
        current = self.search("新修订")
        self.assertGreater(current["version"], old["version"])
        self.assertEqual(current["ids"], [a["id"]])

    @contextmanager
    def traced(self):
        statements = []
        open_db = self.store._open

        @contextmanager
        def record(*args, **kwargs):
            with open_db(*args, **kwargs) as db:
                if db is not None:
                    db.set_trace_callback(lambda s: statements.append(" ".join(s.lower().split())))
                yield db

        with patch.object(self.store, "_open", record):
            yield statements

    def test_all_revisions_match_prior_per_card_history_and_archive_bytes(self):
        a = self.capture("初版", kind="evidence")
        b = self.capture("依赖 A", kind="lesson", refs=[{"id": a["id"], "rev": 1}])
        c = self.capture("传递引用", kind="decision", refs=[{"id": b["id"], "rev": 1}])
        self.revise(c, body="已改写")
        self.revise(a, body="新依据")
        self.http.post("retire", projectId=self.pid, id=b["id"], rev=1, reason="撤回旧依据")
        another = self.http.project("其他隔离项目", "不应归入本项目")
        self.capture("NOT_IN_SNAPSHOT", projectId=another)
        for n in range(36):
            row = self.capture(f"合成 {n}")
            if n % 3 == 0:
                self.revise(row, body=f"补充 {n}")
        expected = self.service.view(self.pid)
        version = expected["version"]
        prior = {item["id"]: self.store.history(self.pid, item["id"]) for item in expected["cards"]}
        for item in expected["cards"]:
            prior[item["id"]][-1] = item
        reference = core_export.build_export(expected, self.service._runs(expected), prior)
        with self.traced() as trace:
            snapshot, history = self.store.export_snapshot(self.pid, version)
        self.assertEqual(snapshot, expected)
        self.assertEqual(history, prior)
        self.assertEqual(sum("card_revisions" in stmt and stmt.startswith("select") for stmt in trace), 1)
        with patch.object(self.store, "history", side_effect=AssertionError("per-card history read")):
            with self.traced() as export_trace:
                actual = self.service.export(self.pid, version)
        self.assertEqual(actual, reference)
        # One query supplies all revisions, the other is the original post-ZIP version check.
        self.assertEqual(
            sum("card_revisions" in stmt and stmt.startswith("select") for stmt in export_trace), 2
        )
        with ZipFile(BytesIO(actual[0])) as z:
            self.assertNotIn(b"NOT_IN_SNAPSHOT", z.read("knowledge.json"))
            self.assertEqual(json.loads(z.read("index.json"))["counts"]["cards"], 39)

    def test_empty_snapshot_and_concurrent_change_during_compression(self):
        v = self.http.get(project=self.pid)["version"]
        raw = self.http.get("export", project=self.pid, version=v)
        with ZipFile(BytesIO(raw)) as z:
            self.assertEqual(json.loads(z.read("knowledge.json"))["history"], {})
        first = self.capture("原始内容")
        self.http.get("export", project=self.pid, version=v, expected=409)
        latest = self.http.get(project=self.pid)["version"]
        original = core_export.build_export
        pinned = {}

        def revised(view, runs, history):
            pinned["value"] = deepcopy(history[first["id"]])
            blob = original(view, runs, history)
            self.revise(first, body="打包过程中修订")
            return blob

        with patch.object(core_export, "build_export", side_effect=revised):
            self.http.get("export", project=self.pid, version=latest, expected=409)
        self.assertEqual([c["body"] for c in pinned["value"]], ["原始内容"])
        self.assertEqual(self.search("打包过程中修订")["ids"], [first["id"]])

    def test_download_pins_must_match_the_exact_revision_and_sha(self):
        item = self.http.stage(self.pid)
        query = dict(project=self.pid, id=item["id"])
        for args in ({}, dict(sha=item["sha"], rev=item["rev"])):
            raw = self.http.get("page", **query, **args)
            self.assertIn(item["sha"].encode(), raw)
        for bad in (
            dict(sha=item["sha"]),
            dict(rev=item["rev"]),
            dict(sha="0" * 64, rev=item["rev"]),
            dict(sha=item["sha"], rev=item["rev"] + 1),
        ):
            self.http.get("page", **query, **bad, expected=409)
        self.http.decide(self.pid, item, decision="return")
        changed = self.http.stage(self.pid, id=item["id"], rev=item["rev"], summary="已更新材料")
        self.http.get("page", **query, sha=item["sha"], rev=item["rev"], expected=409)
        raw = self.http.get("page", **query, sha=changed["sha"], rev=changed["rev"])
        self.assertIn(changed["sha"].encode(), raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
