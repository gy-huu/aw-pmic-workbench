"""All file, link and token fixtures live in one disposable local workspace."""

from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_jobs
import core_service
import core_store
import core_sysread as sr
import jobs


def redirect(location, target):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(location))
    else:
        location.symlink_to(target, target_is_directory=True)


class SystemRead(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        repo_dir = Path(__file__).resolve().parents[2]
        safe_dir = None if any(p.lower() in sr._BLOCKED for p in repo_dir.parts) else repo_dir
        tmp = tempfile.TemporaryDirectory(prefix="read-fixture-", dir=safe_dir)
        self.temp = Path(stack.enter_context(tmp)).resolve()
        self.root = self.temp / "只读 project"
        self.root.mkdir()
        self.local = self.temp / "local-only"
        self.local.mkdir()
        self.app = self.temp / "app-only"
        self.app.mkdir()
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(self.local), APPDATA=str(self.app)))

    def grant(self):
        return sr.authorize([str(self.root)])

    def file(self, name, data):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data if type(data) is bytes else data.encode("utf-8"))
        return path

    def test_multiple_roots_list_search_and_precision_read_receipts(self):
        path = self.file("src/设计.scs", "M1 D G S B\nVDD 5\nVIN 2\n")
        second = self.temp / "another"
        second.mkdir()
        (second / "top.sv").write_bytes(b"wire VDD;\n")
        grants = sr.authorize([str(self.root), str(second)])
        self.assertEqual([x["count"] for x in grants], [1, 1])
        listing = sr.read_system_files(grants, "list")
        self.assertIn("R1/src/设计.scs", listing["text"])
        self.assertIn("R2/top.sv", listing["text"])
        self.assertNotIn(str(self.root), str(listing))
        with patch.object(sr, "MAX_LIST", 1):
            capped = sr.read_system_files(grants, "list")
            self.assertEqual([r["root"] for r in capped["audit"]], ["R1"])
            self.assertTrue(capped["limited"])
        with patch.object(sr, "MAX_SEARCH", 1):
            capped = sr.read_system_files(grants, "search", queries=["GND"])
            self.assertEqual([(r["root"], r["status"]) for r in capped["audit"]], [("R1", "empty")])
            self.assertTrue(capped["limited"])
        self.assertEqual(len(listing["audit"]), 2)
        for i, record in enumerate(listing["audit"], 1):
            self.assertEqual(
                record,
                dict(
                    op="list",
                    root=f"R{i}",
                    path="",
                    startLine=0,
                    endLine=0,
                    bytes=0,
                    sha256="",
                    status="listed",
                    count=1,
                ),
            )
        hits = sr.read_system_files(grants, "search", queries=["vdd"])
        self.assertIn("R2/top.sv:1: wire VDD;", hits["text"])
        self.assertIn("R1/src/设计.scs:2: VDD 5", hits["text"])
        self.assertEqual(
            [(a["root"], a["startLine"], a["endLine"]) for a in hits["audit"]], [("R1", 2, 2), ("R2", 1, 1)]
        )
        result = sr.read_system_files(
            grants,
            "read",
            files=[
                dict(root="R1", path="src/设计.scs", start_line=2, end_line=2),
                dict(root="R2", path="top.sv"),
            ],
        )
        self.assertNotIn("VIN 2", result["text"])
        self.assertIn("VDD 5", result["text"])
        raw = path.read_bytes()
        self.assertEqual(
            result["audit"][0],
            dict(
                op="read",
                root="R1",
                path="src/设计.scs",
                startLine=2,
                endLine=2,
                bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest()[:12],
                status="ok",
            ),
        )
        for receipt in (listing, hits, result):
            self.assertEqual(sr.audit_records(receipt["audit"]), receipt["audit"])
        for change in (
            dict(count=True),
            dict(count=301),
            dict(count=0),
            dict(path="open.txt"),
            dict(op="read"),
            dict(sha256="c" * 12),
            dict(bytes=123),
        ):
            with self.assertRaises(ValueError):
                sr.audit_records([dict(listing["audit"][0], **change)])
        # Historical per-file list receipts remain verifiable without rewriting the seal.
        legacy = dict(result["audit"][0], op="list")
        self.assertEqual(sr.audit_records([legacy]), [legacy])
        for change in (
            dict(root=str(self.root)),
            dict(path="../outside.txt"),
            dict(extra="unsafe"),
            dict(sha256="edit"),
            dict(startLine=True),
            dict(path="private.key"),
        ):
            with self.assertRaises(ValueError):
                sr.audit_records([dict(result["audit"][0], **change)])

    def test_forbidden_roots_absolute_path_requirements_and_count(self):
        for item in (
            self.local,
            self.app,
            self.temp / "Windows",
            self.temp / "Program Files (x86)",
            self.root / "a/.ssh/x",
            self.root / "code/node_modules",
            self.root / ".codex",
            self.root / ".git",
            self.root / ".gemini",
            self.root / ".gnupg",
            self.root / ".aws",
            self.root / ".venv",
            self.root / "AppData/sub",
        ):
            item.mkdir(exist_ok=True, parents=True)
            with self.assertRaises(ValueError):
                sr.authorize([str(item)])
        for paths in (
            [],
            [str(self.root)] * 2,
            [str(self.root)] * 5,
            ["relative"],
            ["."],
            [str(Path.home())],
            [self.root.anchor],
            [r"\\server\share"],
            ["//host/x"],
            [r"\\?\C:\Windows"],
            [str(self.root / "../another")],
            [123],
            "R1",
        ):
            with self.assertRaises(ValueError):
                sr.authorize(paths)
        with self.assertRaises(ValueError):
            sr.authorize([str(self.root)], protected=[self.root / "db"])

    def test_credentials_binary_alternate_streams_and_traversal_never_surface(self):
        forbidden = [
            ".env.local.txt",
            "user.pem",
            "cfg.key",
            "secrets.txt",
            "aCREDENTIALS.yml",
            "x.sqlite3.json",
            "foo.exe",
            "token.md",
            ".git/config.txt",
            ".aws/test.json",
            "sub/.ssh/read.log",
            "node_modules/lib.js",
            "a.dll",
            "model_routing.json",
        ]
        for name in forbidden:
            self.file(name, "PRIVATE-FIXTURE")
        for i, data in enumerate(
            [
                b"bin\x00ary",
                b"\xff\xff\xee",
                b"\x01\x02",
                b"-----BEGIN OPENSSH PRIVATE KEY-----",
                b"sk-abc123456789",
                b"ghp_123456789",
                b"Bearer token42",
                b"api_key = 'abc'",
                b'{"apiKey":"abc"}',
                b'{"GEMINI_API_KEY": "test"}',
                b"Authorization: test",
                b"AIzaSynthetictest0000001",
                b"password: xxx",
                b"harmless\n" * 1024 + b"auth_token=abc",
            ]
        ):
            fname = f"p{i}.log"
            forbidden.append(fname)
            self.file(fname, b"PRIVATE-FIXTURE\n" + data)
        self.file("ok.vh", "module valid;")
        grants = self.grant()
        # Metadata cannot determine whether an otherwise safe log is text or contains credentials.
        self.assertEqual(grants[0]["count"], i + 2)
        for op, q in (("list", []), ("search", ["PRIVATE-FIXTURE"])):
            res = sr.read_system_files(grants, op, queries=q)
            self.assertNotIn("PRIVATE", json.dumps(res))
            self.assertEqual(len(res["audit"]), 1)
            self.assertEqual(res["audit"][0]["status"], "listed" if op == "list" else "empty")
        for name in forbidden + [
            "../ok.vh",
            "..\\ok.vh",
            "bad/../ok.vh",
            "ok.vh:ads.txt",
            "/absolute.txt",
            r"C:\bad.txt",
            "//server/bad.txt",
            "NUL.txt",
        ]:
            res = sr.read_system_files(grants, "read", root="R1", files=[dict(path=name, end_line=1)])
            self.assertEqual(res["audit"][0]["status"], "denied", name)
            self.assertNotIn("PRIVATE", str(res))

    def test_preview_and_listing_never_open_candidate_contents(self):
        self.file("sub/top.scs", "VISIBLE-BODY")
        self.file("untested.log", "api_key=SENSITIVE-CONTENT")
        self.file("not-text.csv", b"\x00\x01")
        self.file("ignored.key", "hidden")
        self.file(".git/hidden.txt", "hidden")
        self.file(".env.local.txt", "hidden")
        self.file("private.pem.txt", "hidden")
        with self.file("oversize.lib", "").open("wb") as fp:
            fp.truncate(sr.MAX_FILE_BYTES + 1)
        with (
            patch.object(sr, "_file", side_effect=AssertionError("opened body")),
            patch.object(Path, "open", side_effect=AssertionError("read content")),
            patch.object(sr, "_SCAN_BYTES", 1),
        ):
            grants = self.grant()
            listing = sr.read_system_files(grants, "list")
        self.assertEqual(grants[0]["count"], 3)
        self.assertFalse(grants[0]["limited"])
        self.assertEqual(
            set(listing["text"].splitlines()),
            {"R1/sub/top.scs · 12 B", "R1/untested.log · 25 B", "R1/not-text.csv · 2 B"},
        )
        self.assertEqual(len(listing["audit"]), 1)
        self.assertEqual(listing["audit"][0]["count"], 3)
        self.assertFalse(listing["limited"])
        self.assertEqual(sr.read_system_files(grants, "search", queries=["SENSITIVE"])["text"], "")

    def test_search_only_records_emitted_hits_and_one_empty_summary_per_root(self):
        path = self.file("src/main.v", "header\nHIT_a\nblank\nHIT_b\nfooter\n")
        self.file("no-result.txt", "miss")
        other = self.temp / "empty-root"
        other.mkdir()
        (other / "other.txt").write_text("miss", encoding="utf-8")
        grants = sr.authorize([str(self.root), str(other)])
        result = sr.read_system_files(grants, "search", queries=["hit"])
        self.assertEqual(len(result["text"].splitlines()), 2)
        matching, empty = sr.audit_records(result["audit"])
        self.assertEqual(
            (matching["path"], matching["startLine"], matching["endLine"]), ("src/main.v", 2, 4)
        )
        self.assertEqual(matching["sha256"], hashlib.sha256(path.read_bytes()).hexdigest()[:12])
        self.assertEqual((empty["root"], empty["status"], empty["path"]), ("R2", "empty", ""))
        clipped = sr.read_system_files(grants, "search", queries=["hit"], used=sr.MAX_TOTAL - 1)
        self.assertTrue(clipped["limited"])
        self.assertFalse(clipped["text"])
        self.assertNotIn("main.v", str(clipped["audit"]))
        self.assertEqual(clipped["audit"][0]["status"], "limit")

    def test_scan_stops_while_enumerating_even_before_the_first_sorted_entry(self):
        self.file("a.v", "wire clk;")
        self.file("b.v", "wire rst;")
        grants = self.grant()
        stop = threading.Event()
        scandir = os.scandir

        @contextmanager
        def interrupted(directory):
            with scandir(directory) as children:
                def entries():
                    yield next(children)
                    stop.set()
                    yield next(children)
                    self.fail("continued enumerating after cancellation")

                yield entries()

        for op in ("authorize", "list", "search"):
            stop.clear()
            with self.subTest(op=op), patch.object(os, "scandir", interrupted), self.assertRaisesRegex(
                RuntimeError, "已停止"
            ):
                if op == "authorize":
                    sr.authorize([str(self.root)], stop=stop)
                else:
                    sr.read_system_files(grants, op, queries=["clk"] if op == "search" else [], stop=stop)

    def test_search_deadline_is_checked_inside_a_file_and_never_becomes_empty_or_denied(self):
        self.file("scan.rpt", "unused")
        grants = self.grant()
        now = time.monotonic()

        def lines(text):
            nonlocal now
            yield "hit\n"
            now += 2
            for _ in range(512):
                yield "miss\n"
            self.fail("expired search continued to EOF")

        with (
            patch.object(sr, "_lines", lines),
            patch.object(time, "monotonic", side_effect=lambda: now),
            self.assertRaisesRegex(RuntimeError, "时限"),
        ):
            sr.read_system_files(grants, "search", queries=["hit"], deadline=now + 1)

    def test_search_budgets_the_open_handle_before_any_read_even_for_rejected_content(self):
        first = self.file("a.txt", "x")
        self.file("b.txt", "hit")
        grants = self.grant()
        original = Path.open
        reads = []

        @contextmanager
        def changed(path, mode, **kwargs):
            if path == first:
                # Same inode, different size between lstat and open.
                with original(path, "wb") as out:
                    out.write(body)
            with original(path, mode, **kwargs) as stream:
                observed = Mock(wraps=stream)
                yield observed
                if observed.read.called:
                    reads.append((path.name, observed.read.call_args.args))

        for body, expected in ((b"over-budget", []), (b"hit!!", ["a.txt"]), (b"hit\0!", [])):
            first.write_bytes(b"x")
            reads.clear()
            with self.subTest(body=body), patch.object(sr, "_SCAN_BYTES", 6), patch.object(
                Path, "open", changed
            ):
                result = sr.read_system_files(grants, "search", queries=["hit"])
                self.assertTrue(result["limited"])
                self.assertEqual([r["path"] for r in result["audit"] if r["path"]], expected)
                self.assertEqual(reads, [] if len(body) > 6 else [("a.txt", (len(body),))])

    def test_stop_interrupts_a_single_large_file_before_the_next_read(self):
        self.file("large.net", b"A" * (1024 * 1024))
        grants = self.grant()
        stop = threading.Event()
        original = Path.open

        @contextmanager
        def interrupted(path, *args, **kwargs):
            with original(path, *args, **kwargs) as stream:
                def read(n):
                    self.assertFalse(stop.is_set())
                    self.assertLess(n, 1024 * 1024)
                    stop.set()
                    return stream.read(n)

                observed = Mock(wraps=stream)
                observed.read.side_effect = read
                yield observed

        with patch.object(Path, "open", interrupted), self.assertRaisesRegex(RuntimeError, "已停止"):
            sr.read_system_files(grants, "search", queries=["missing"], stop=stop)

    def test_normal_token_and_secret_variables_are_readable(self):
        scripts = {
            "parse.py": "token = line.strip()\nsecret = False\ntoken = line.split()[0]\n",
            "parse.tcl": "token = line.strip()\nset token [lindex $line 0]\n",
            "clk.sv": "token: clk_en\n",
            "parser.js": 'const token = "short"; const secret = "0000000000000000";\n',
        }
        for name, text in scripts.items():
            self.file(name, text)
        grants = self.grant()
        result = sr.read_system_files(grants, "read", root="R1", files=[dict(path=k) for k in scripts])
        self.assertTrue(all(item["status"] == "ok" for item in result["audit"]))
        for value in scripts.values():
            self.assertIn(value, result["text"])
        hits = sr.read_system_files(grants, "search", queries=["token"])
        self.assertEqual(len(hits["audit"]), len(scripts))

    def test_named_secrets_and_credential_prefixes_remain_blocked(self):
        keys = [
            "api_key",
            "API-key",
            "api token",
            "access_token",
            "refresh-token",
            "authToken",
            "id_token",
            "session token",
            "client-token",
            "private_token",
            "bearer_token",
            "secret_token",
            "client_secret",
            "api-secret",
            "app secret",
            "JWT_SECRET",
            "webhook_secret",
            "secret_key",
            "private_key",
            "authorization",
            "password",
            "passwd",
            "密钥",
            "口令",
            "密码",
            "访问令牌",
        ]
        examples = (
            [f'{key}="value"' for key in keys]
            + [
                'token = "aZ7_xK3-Qm2Ey6bD"',
                "secret: '0123AaXz_78cDeN1'",
                '{"token": "Abc1234DE8920xyz"}',
                "-----BEGIN EC PRIVATE KEY-----",
                "sk-abcdef123456",
                "s\u200bk-proj-abcdef123456",
                "ａｐｉ＿ｋｅｙ：value",
                "密\u200c码：value",
                'to\u200dken："aZ7_xK3-Qm2Ey6bD"',
                "AW12@192.0.2.1:9000/R-" + "a" * 32 + "/" + "b" * 32,
                "ＡＷ\u206012@192.0.2.1：9000/R-" + "a" * 32 + "/" + "b" * 32,
                "AIza12345678901234",
                "github_pat_abcdef00",
                "AKIA0123456789ABCDEF",
                "ASIA0123456789ABCDEF",
                "xoxb-1234567",
                "Bearer abcde",
                "eyJabcdefghijk.abcdef1234.zxcvbnm123",
                "https://fixture:pass@example.invalid/v1",
                "/entry#D.123",
                "/entry#M.123",
                "awdesk_17500=value",
            ]
            + [f"gh{prefix}_abcdef" for prefix in "pousr"]
        )
        for n, example in enumerate(examples):
            self.file(f"code{n}.rpt", "NEVER_SHOW\n" + example)
        grants = self.grant()
        for n, example in enumerate(examples):
            with self.subTest(example=example):
                result = sr.read_system_files(
                    grants, "read", root="R1", files=[dict(path=f"code{n}.rpt", end_line=1)]
                )
                self.assertEqual(result["audit"][0]["status"], "denied")
                self.assertNotIn("NEVER_SHOW", result["text"])
        hits = sr.read_system_files(grants, "search", queries=["NEVER_SHOW"])
        self.assertEqual(hits["text"], "")
        self.assertEqual([row["status"] for row in hits["audit"]], ["empty"])

    def test_short_net_names_and_original_unicode_survive_credential_screening(self):
        text = "SK-01 vdd-sk-1 sk-01234567890 vdd-sk-012345678901 ＶＯＵＴ\u200b １.８Ｖ\n"
        raw = text.encode("utf-8-sig")
        self.file("SK-01.scs", raw)
        result = sr.read_system_files(self.grant(), "read", root="R1", files=[dict(path="SK-01.scs")])
        self.assertIn(text, result["text"])
        receipt = result["audit"][0]
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(receipt["bytes"], len(raw))
        self.assertEqual(receipt["sha256"], hashlib.sha256(raw).hexdigest()[:12])

    def test_utf8_bom_gbk_and_gb18030_keep_original_byte_receipts_and_credential_checks(self):
        files = {
            "report.csv": ("中文,电压\n合格,5.0\n", "gbk"),
            "chip.rpt": ("中文报告\n扩展汉字𠀀\n", "gb18030"),
            "utf.csv": ("中文温度\n测试\n", "utf-8-sig"),
        }
        for name, (text, encoding) in files.items():
            self.file(name, text.encode(encoding))
        self.file("bad.rpt", "不应返回\n密码=1234".encode("gb18030"))
        self.file("bad.csv", b"\xff\xff\xfe")
        grants = self.grant()
        result = sr.read_system_files(
            grants, "read", root="R1", files=[dict(path=k) for k in [*files, "bad.rpt", "bad.csv"]]
        )
        for item, (text, encoding) in zip(result["audit"][:3], files.values(), strict=True):
            raw = text.encode(encoding)
            self.assertIn(text, result["text"])
            self.assertEqual(item["bytes"], len(raw))
            self.assertEqual(item["sha256"], hashlib.sha256(raw).hexdigest()[:12])
        self.assertNotIn("\ufeff", result["text"])
        self.assertNotIn("不应返回", result["text"])
        self.assertEqual([r["status"] for r in result["audit"][3:]], ["denied", "denied"])
        hits = sr.read_system_files(grants, "search", queries=["中文"])
        self.assertEqual({r["path"] for r in hits["audit"]}, set(files))

    def test_reparse_hardlink_and_post_preview_swap(self):
        outside = self.temp / "other"
        outside.mkdir()
        private = outside / "bypass.txt"
        private.write_bytes(b"UNAUTHORIZED")
        redirect(self.root / "external", outside)
        os.link(private, self.root / "hard.txt")
        with self.assertRaises(ValueError):
            sr.authorize([str(self.root / "external")])
        original = self.file("src/a.txt", "authorized")
        grants = self.grant()
        self.assertEqual(grants[0]["count"], 1)
        original.parent.rename(self.root / "moved")
        redirect(self.root / "src", outside)
        for path in ("hard.txt", "src/bypass.txt", "external/bypass.txt"):
            data = sr.read_system_files(grants, "read", files=[dict(root="R1", path=path)])
            self.assertEqual(data["audit"][0]["status"], "denied")
            self.assertNotIn("UNAUTHORIZED", str(data))
        self.root.rename(self.temp / "old")
        self.root.mkdir()
        self.file("src/a.txt", "UNAUTHORIZED")
        for op, kwargs in (
            ("read", dict(files=[dict(root="R1", path="src/a.txt")])),
            ("list", {}),
            ("search", dict(queries=["UNAUTHORIZED"])),
        ):
            data = sr.read_system_files(grants, op, **kwargs)
            self.assertNotIn("UNAUTHORIZED", str(data))
            self.assertEqual(data["audit"][0]["status"], "denied")

    def test_real_file_symlink_rejected_even_if_target_is_inside_root(self):
        original = self.file("visible.scs", "local text")
        linked = self.root / "converted.scs"
        try:
            linked.symlink_to(original)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows account cannot create a symlink")
            raise
        grants = self.grant()
        self.assertEqual(grants[0]["count"], 1)
        data = sr.read_system_files(grants, "read", root="R1", files=[dict(path=linked.name)])
        self.assertEqual(data["audit"][0]["status"], "denied")
        self.assertNotIn("local text", data["text"])

    def test_scan_and_batch_limits_and_partial_lines(self):
        for i in range(510):
            self.file(f"{i:04d}.v", "wire VDD;\n")
        grants = self.grant()
        self.assertEqual(grants[0]["count"], 510)
        listing = sr.read_system_files(grants, "list")
        self.assertEqual(len(listing["text"].splitlines()), 300)
        self.assertTrue(listing["limited"])
        self.assertEqual([r["count"] for r in listing["audit"]], [300])
        quiet = sr.read_system_files(grants, "search", queries=["GND"])
        self.assertEqual([r["status"] for r in quiet["audit"]], ["empty"])
        self.assertTrue(quiet["limited"])
        self.file("0499.v", "wire GND;")
        self.file("0500.v", "wire GND;")
        with patch.object(sr, "_file", wraps=sr._file) as read_file:
            one = sr.read_system_files(grants, "search", queries=["GND"])
        self.assertEqual(read_file.call_count, 500)
        self.assertEqual([r["path"] for r in one["audit"]], ["0499.v"])
        self.assertEqual(sr.read_system_files(grants, "search", queries=["VDD"])["text"].count("VDD"), 40)
        self.file("chunk.net", "long\n" * 9000)
        files = [dict(root="R1", path="chunk.net", start_line=2)]
        for used in (0, 24_000, 48_000, 64_000):
            result = sr.read_system_files(grants, "read", files=files, used=used)
            self.assertTrue(result["limited"])
            self.assertEqual(len(result["text"]), min(24_000, 64_000 - used))
        for bad in (files * 9, [], [dict(files[0], start_line=True)], [dict(files[0], end_line=1)]):
            with self.assertRaises(ValueError):
                sr.read_system_files(grants, "read", files=bad)
        for op in ("write", "delete", "search"):
            with self.assertRaises(ValueError):
                sr.read_system_files(grants, op)

    def test_long_unbroken_netlist_line_is_bounded_and_checked_to_end(self):
        wire = b"A" * 100_000
        self.file("one.net", wire)
        self.file("bad.net", wire + b"\napi_key=DO_NOT_REVEAL")
        grants = self.grant()
        self.assertEqual(grants[0]["count"], 2)
        rejected = sr.read_system_files(grants, "read", files=[dict(root="R1", path="bad.net")])
        self.assertEqual(rejected["audit"][0]["status"], "denied")
        result = sr.read_system_files(grants, "read", files=[dict(root="R1", path="one.net")])
        self.assertEqual(len(result["text"]), 24_000)
        self.assertEqual(result["audit"][0]["status"], "partial")

    def test_preview_grants_are_scoped_to_one_run_and_covered_by_seal(self):
        desk = jobs.Desk(self.temp / "desk", enabled=True, execute=lambda *_: None)
        self.addCleanup(desk.close)
        service = core_service.CoreService(desk)
        pid = service.operate(
            dict(action="project", name="边界样本", goal="核对范围", requestId=uuid4().hex)
        )["id"]
        spec = dict(projectId=pid, task="核对授权", flow="technical")
        self.assertEqual(service.preview(spec)["systemRoots"], [])
        self.file("top.spi", "resistor 1 2")
        granted = dict(spec, systemRoots=[str(self.root)])
        preview = service.preview(granted)
        self.assertEqual(
            preview["systemRoots"], [dict(alias="R1", path=str(self.root), limited=False, count=1)]
        )
        self.assertNotEqual(service.preview(spec)["digest"], preview["digest"])
        req = dict(
            action="dispatch", spec=granted, digest=preview["digest"], requestId=uuid4().hex, confirmed=True
        )
        with self.assertRaises(core_store.Conflict):
            service.operate(dict(req, spec=spec))
        result = service.operate(req)
        row = desk.rows[result["ids"][0]]
        self.assertNotIn("systemRoots", desk.detail(row["id"]))
        self.assertNotIn(str(self.root), str(service.state(pid)))
        row["systemRoots"][0]["path"] = str(self.local)
        self.assertFalse(core_jobs.bound(row, desk.members(row), service.router.roster))
        with self.assertRaises(ValueError):
            service.preview(dict(granted, flow="distill"))
        self.assertEqual(service.preview(spec)["systemRoots"], [])


if __name__ == "__main__":
    unittest.main()
