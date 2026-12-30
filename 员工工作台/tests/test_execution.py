"""Offline runner contract. Only the isolated Python child below can be launched.

Run directly or via unittest discovery. No CLI installation or credentials needed.
"""

from functools import partial
import importlib.util
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


# Private import and module-local replacements: other tests keep their own Popen.
_spec = importlib.util.spec_from_file_location(
    "_execution_runner", Path(__file__).resolve().parents[1] / "runner.py"
)
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

PROMPT = "仅供离线检查\n第二行输入"
SCHEMA = {"type": "object", "properties": {"结果": {"type": "string"}}}
MARKER = "fixture-internal-note"
THREAD = "00112233-4455-6677-8899-aabbccddeeff"
FAKE_EXE = "offline-fixture-only"
FAKE_MODEL = "offline-fixture"

# No model, shell, network, project files, or persistent sessions. The child
# only gets a case name and synthetic values. All its files live in the turn cwd.
CHILD = r"""
import json, sys, time
from pathlib import Path

case, thread, note = sys.argv[1:]
def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)

if case == "pending_input":
    # Simulate a worker that is not yet consuming the parent's input pipe.
    time.sleep(4)
if sys.stdin.buffer.read().decode("utf-8") != "仅供离线检查\n第二行输入":
    sys.exit(21)
out = Path("result.txt")
if case == "noisy":
    print("ordinary progress line")
    print("null")
    emit([], details=note)
    emit("item.completed", text=note)
    thread = "not-an-id"
emit("thread.started", thread_id=thread)
emit("turn.started")
if case == "slow":
    emit("error", message="Reconnecting... 1/2 " + note)
    time.sleep(.25)
if case == "waiting":
    time.sleep(4)
if case == "late":
    deadline = time.monotonic() + 3
    while not Path("release").exists():
        if time.monotonic() > deadline:
            sys.exit(22)
        time.sleep(.01)
if case == "schema":
    spec = json.loads(Path("format.json").read_text(encoding="utf-8"))
    if spec["properties"]["结果"]["type"] != "string":
        sys.exit(23)
    out.write_text('{"结果":"已核对"}', encoding="utf-8-sig")
elif case == "invalid_json":
    out.write_text("unfinished " + note, encoding="utf-8")
elif case == "encoding":
    out.write_bytes(b"\xff")
elif case == "blank":
    out.write_bytes(b"  \r\n")
elif case == "oversize":
    out.write_bytes(b"x" * (512 * 1024 + 1))
elif case == "limit":
    out.write_bytes(b"x" * (512 * 1024))
elif case != "missing_file":
    out.write_text("  离线结果  \n", encoding="utf-8")

if case == "failed":
    emit("turn.failed", error="usage limit " + note)
if case == "no_completion":
    print(note, file=sys.stderr)
    sys.exit(0)
usage = {"input_tokens": 17, "output_tokens": 3, "other": note}
if case == "noisy":
    usage["input_tokens"] = True
emit("turn.completed", usage=usage, details=note)
if case == "bad_exit":
    sys.exit(9)
if case == "waiting_for_exit":
    time.sleep(4)
"""


@unittest.skipUnless(os.name == "nt", "requires Windows executable lookup and junctions")
class WindowsPathLookup(unittest.TestCase):
    def test_regular_executable_wins_but_junction_requires_fallback(self):
        import _winapi

        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "_windows_exe", return_value="bundled") as fallback:
            folder = Path(tmp).resolve() / "test tools"
            folder.mkdir()
            exe = folder / "codex.exe"
            exe.write_bytes(b"lookup only")
            with patch.dict(os.environ, PATH=f' "{folder}" '):
                self.assertEqual(Path(runner._exe()), exe)
                fallback.assert_not_called()
            redirect = folder.parent / "redirect"
            _winapi.CreateJunction(str(folder), str(redirect))
            with patch.dict(os.environ, PATH=str(redirect)):
                self.assertEqual(runner._exe(), "bundled")
                fallback.assert_called_once_with(os.environ)


class ExecutableLookup(unittest.TestCase):
    def setUp(self):
        self.env = {"PATH": r"C:\Tools"}
        self.os = SimpleNamespace(name="nt", pathsep=";", environ=self.env,
                                  access=Mock(return_value=True), X_OK=os.X_OK)
        self.which = Mock(return_value=r"C:\Tools\codex.exe")
        self.fallback = Mock(return_value="bundled")
        self.plain = Mock(return_value=True)
        overrides = patch.multiple(
            runner, os=self.os, Path=PureWindowsPath, shutil=SimpleNamespace(which=self.which),
            _windows_exe=self.fallback, _plain_path=self.plain,
        )
        overrides.start()
        self.addCleanup(overrides.stop)

    def test_only_absolute_drive_entries_reach_windows_lookup(self):
        self.env["PATH"] = (
            r';.;..; .\bin;relative;\root;/root;C:bin;\\host\share;//host/share;\\?\C:\bin;'
            r'\\.\device;C:\tmp\..\bin; "C:\Tools" ; D:/Program Files/cli ;'
        )
        found = self.which.return_value
        self.assertEqual(runner._exe(), found)
        self.which.assert_called_once_with("codex.exe", path=r"C:\Tools;D:/Program Files/cli")
        self.plain.assert_called_once_with(PureWindowsPath(found), file=True)
        self.os.access.assert_called_once_with(found, os.X_OK)
        self.fallback.assert_not_called()

    def test_empty_filtered_path_never_calls_which(self):
        for value in (r';.;..;" ";\\host\share;\bin;C:bin;bin', "", None):
            with self.subTest(value=value):
                self.env.clear()
                if value is not None:
                    self.env["PATH"] = value
                self.assertEqual(runner._exe(), "bundled")
                self.fallback.assert_called_with(self.env)
        self.which.assert_not_called()

    def test_rejects_implicit_cwd_other_directories_and_pathext(self):
        for found in (None, r".\codex.exe", r"C:\Other\codex.exe", r"C:\Tools\codex.exe.cmd"):
            with self.subTest(found=found):
                self.which.return_value = found
                self.assertEqual(runner._exe(), "bundled")
        self.os.access.assert_not_called()

    def test_invalid_reparse_unreadable_missing_or_nonexecutable_falls_back(self):
        self.plain.side_effect = [None, PermissionError(), FileNotFoundError(), True]
        self.os.access.return_value = False
        for _ in range(4):
            self.assertEqual(runner._exe(), "bundled")
        self.assertEqual(self.plain.call_count, 4)
        self.os.access.assert_called_once_with(self.which.return_value, os.X_OK)

    def test_non_windows_lookup_unchanged(self):
        self.os.name = "posix"
        self.which.return_value = "/bin/codex"
        self.assertEqual(runner._exe(), "/bin/codex")
        self.which.assert_called_once_with("codex")
        self.fallback.assert_not_called()


class Execution(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="offline-execution-")
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.stop = threading.Event()
        self.events = []
        self.children = []
        self.io_threads = []
        self.folders = []
        self.case = None
        # Never resolve the installed executable. Never forward runner argv.
        self.exe = Mock(return_value=FAKE_EXE)
        local_process = SimpleNamespace(**vars(subprocess))
        local_process.Popen = self.spawn
        local_threads = SimpleNamespace(**vars(threading))
        local_threads.Thread = self.io_thread
        local_temp = SimpleNamespace(
            TemporaryDirectory=partial(tempfile.TemporaryDirectory, dir=self.root)
        )
        overrides = patch.multiple(
            runner,
            _exe=self.exe,
            MODEL=FAKE_MODEL,
            TIMEOUT=6,
            subprocess=local_process,
            tempfile=local_temp,
            threading=local_threads,
        )
        overrides.start()
        self.addCleanup(overrides.stop)
        self.addCleanup(self.cleanup_children)

    def io_thread(self, *args, **kwargs):
        thread = threading.Thread(*args, **kwargs)
        self.io_threads.append(thread)
        return thread

    def spawn(self, argv, **kwargs):
        self.assertEqual(argv[:2], [FAKE_EXE, "exec"])
        self.assertEqual(argv[argv.index("-m") + 1], FAKE_MODEL)
        self.assertEqual(argv[-1], "-")
        self.assertNotIn(PROMPT, " ".join(argv))
        self.assertIn("--ephemeral", argv)
        for flag in ("--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, argv)
        for old in ("--effort", "--service-tier", "--web-search", "--no-subagents", "--no-read-memories", "--search"):
            self.assertNotIn(old, argv)
        self.assertIn('model_reasoning_effort="medium"', argv)
        self.assertIn('web_search="disabled"', argv)
        self.assertTrue(
            {"apps", "plugins", "shell_tool", "memories", "multi_agent", "unified_exec",
             "view_image", "image_generation", "goals", "multi_agent_v2", "sleep_tool"}
            <= {argv[i + 1] for i, opt in enumerate(argv) if opt == "--disable"}
        )
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        self.assertEqual(kwargs["stdin"], subprocess.PIPE)
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        folder = Path(kwargs["cwd"]).resolve()
        self.assertEqual(folder.parent, self.root)
        self.assertEqual(
            Path(argv[argv.index("--output-last-message") + 1]).resolve(), folder / "result.txt"
        )
        if "--output-schema" in argv:
            spec = Path(argv[argv.index("--output-schema") + 1])
            self.assertEqual(spec.resolve(), folder / "format.json")
            self.assertEqual(json.loads(spec.read_bytes()), SCHEMA)
        self.assertNotIn(folder, self.folders)
        self.folders.append(folder)
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        env.update(TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-u", "-X", "utf8", "-c", CHILD, self.case, THREAD, MARKER],
            cwd=folder,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.children.append(proc)
        return proc

    def cleanup_children(self):
        # Emergency cleanup is restricted to this test's own Popen handles.
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            child.stdin.close()
            child.stdout.close()

    def invoke(self, case, *, schema=None, callback=None, prompt=PROMPT):
        self.case = case
        before = len(self.children)

        def observe(message):
            self.events.append(message)
            if callback:
                callback(message)

        try:
            return runner.run(prompt, observe, self.stop, schema)
        finally:
            self.assertEqual(len(self.children), before + 1)
            child = self.children[-1]
            self.assertIsNotNone(child.returncode, "runner returned without reaping the child")
            self.assertFalse(any(t.is_alive() for t in self.io_threads), "I/O thread still running")
            self.assertTrue(child.stdin.closed and child.stdout.closed)
            self.assertFalse(self.folders[-1].exists(), "turn files survived runner.run")
            self.assertEqual(list(self.root.iterdir()), [])

    def assert_redacted(self, *parts):
        visible = "\n".join([*self.events, *map(str, parts)])
        for protected in (MARKER, THREAD, THREAD[:8], PROMPT, str(self.root)):
            self.assertNotIn(protected, visible)

    def test_slow_response_and_redacted_receipt(self):
        start = time.monotonic()
        result = self.invoke("slow")
        self.assertGreaterEqual(time.monotonic() - start, 0.20)
        self.assertEqual(result["text"], "离线结果")
        self.assertEqual((result["usage"]["input"], result["usage"]["output"]), (17, 3))
        self.assertTrue(result["engine"])
        self.assertRegex(
            result["proof"], r"^会话尾号 aabbccddeeff · 输入 17 / 输出 3 tokens · 耗时 \d+\.\d 秒$"
        )

        def position(fragment):
            matches = [i for i, message in enumerate(self.events) if fragment in message]
            self.assertEqual(len(matches), 1)
            return matches[0]

        self.assertLess(position("等待模型响应"), position("1/2"))
        self.assertLess(position("1/2"), position("核验交付"))
        self.assert_redacted(result)

    def test_unrecognized_lines_and_invalid_receipt_fields_are_ignored(self):
        result = self.invoke("noisy")
        self.assertEqual(result["text"], "离线结果")
        self.assertRegex(result["proof"], r"^耗时 \d+\.\d 秒$")
        self.assert_redacted(result)
        self.assertNotIn("not-an-id", str(self.events) + result["proof"])

    def test_schema_roundtrip_and_invalid_json(self):
        result = self.invoke("schema", schema=SCHEMA)
        self.assertEqual(json.loads(result["text"]), {"结果": "已核对"})
        with self.assertRaisesRegex(RuntimeError, "JSON") as error:
            self.invoke("invalid_json", schema=SCHEMA)
        self.assert_redacted(error.exception)

    def test_invalid_deliveries_do_not_count(self):
        for case, message in [
            ("blank", "空内容"),
            ("encoding", "格式"),
            ("oversize", "512 KiB"),
            ("missing_file", "正常完成"),
        ]:
            with self.subTest(case=case):
                with self.assertRaisesRegex(RuntimeError, message) as error:
                    self.invoke(case)
                self.assertEqual(self.children[-1].returncode, 0)
                self.assert_redacted(error.exception)

    def test_size_limit_is_inclusive(self):
        self.assertEqual(len(self.invoke("limit")["text"]), 512 * 1024)

    def test_exit_zero_and_output_without_completion_are_insufficient(self):
        with self.assertRaises(RuntimeError) as error:
            self.invoke("no_completion")
        self.assertEqual(self.children[-1].returncode, 0)
        self.assert_redacted(error.exception)

    def test_failed_turn_wins_even_if_completion_follows(self):
        with self.assertRaisesRegex(RuntimeError, "额度") as error:
            self.invoke("failed")
        self.assertEqual(self.children[-1].returncode, 0)
        self.assert_redacted(error.exception)

    def test_nonzero_exit_rejects_an_otherwise_complete_result(self):
        with self.assertRaises(RuntimeError) as error:
            self.invoke("bad_exit")
        self.assertEqual(self.children[-1].returncode, 9)
        self.assert_redacted(error.exception)

    def test_bad_inputs_and_pre_cancel_never_launch(self):
        with self.assertRaisesRegex(RuntimeError, "任务内容为空"):
            runner.run("  ", self.events.append, self.stop)
        with self.assertRaisesRegex(RuntimeError, "JSON Schema"):
            runner.run(PROMPT, self.events.append, self.stop, [])
        self.stop.set()
        with self.assertRaisesRegex(RuntimeError, "已停止"):
            runner.run(PROMPT, self.events.append, self.stop)
        self.exe.assert_not_called()
        self.assertFalse(self.children)
        self.assertFalse(self.events)

    def test_missing_executable_does_not_start_a_turn(self):
        self.exe.return_value = None
        self.assertFalse(runner.available())
        with self.assertRaisesRegex(RuntimeError, "找不到"):
            runner.run(PROMPT, self.events.append, self.stop)
        self.assertFalse(self.children or self.events or list(self.root.iterdir()))

    def test_executable_gone_or_unavailable_after_lookup(self):
        for error, message in [
            (FileNotFoundError(MARKER), "找不到"),
            (PermissionError(MARKER), "执行权限"),
        ]:
            with self.subTest(error=type(error).__name__):
                with patch.object(runner.subprocess, "Popen", side_effect=error):
                    with self.assertRaisesRegex(RuntimeError, message) as raised:
                        runner.run(PROMPT, self.events.append, self.stop, SCHEMA)
                self.assert_redacted(raised.exception)
                self.assertFalse(self.children or self.io_threads or list(self.root.iterdir()))

    def test_stop_in_start_notification_prevents_spawn(self):
        def stop_before_spawn(message):
            self.events.append(message)
            self.stop.set()

        self.case = "normal"
        with self.assertRaisesRegex(RuntimeError, "已停止"):
            runner.run(PROMPT, stop_before_spawn, self.stop, SCHEMA)
        self.assertTrue(self.events and self.stop.is_set())
        self.assertFalse(self.children, "stop during startup must prevent Popen")
        self.assertFalse(self.io_threads or list(self.root.iterdir()))

    def test_stop_during_spawn_never_starts_input(self):
        def stop_before_popen_returns(*args, **kwargs):
            child = self.spawn(*args, **kwargs)
            self.stop.set()
            return child

        with patch.object(runner.subprocess, "Popen", stop_before_popen_returns):
            with self.assertRaisesRegex(RuntimeError, "已停止"):
                self.invoke("normal")
        self.assertFalse(self.io_threads)

    def test_stop_at_writer_entry_sends_no_prompt(self):
        original = runner._write
        writes = Mock()

        def stop_before_write(pipe, *args):
            self.stop.set()
            original(SimpleNamespace(write=writes, close=pipe.close), *args)

        with patch.object(runner, "_write", stop_before_write):
            with self.assertRaisesRegex(RuntimeError, "已停止"):
                self.invoke("normal")
        self.assertTrue(self.stop.is_set())
        writes.assert_not_called()

    def test_pipe_failure_rejects_an_otherwise_valid_turn(self):
        # Report a failed final flush even though the fixture got its bytes.
        # The runner must not treat uncertain input as a valid delivery.
        original = runner._write

        def fail_on_close(pipe, *args):
            def close():
                pipe.close()
                raise BrokenPipeError(MARKER)

            original(SimpleNamespace(write=pipe.write, close=close), *args)

        with patch.object(runner, "_write", fail_on_close):
            with self.assertRaisesRegex(RuntimeError, "未完整传输") as error:
                self.invoke("normal")
        self.assertEqual(self.children[-1].returncode, 0)
        self.assert_redacted(error.exception)

    def test_deadline_elapsed_in_start_callback_prevents_launch(self):
        # Advance only this module's clock past the deadline, not the OS clock.
        clock = SimpleNamespace(monotonic=time.monotonic)

        def expire(_message):
            clock.monotonic = lambda: time.monotonic() + runner.TIMEOUT + 1

        self.case = "normal"
        with patch.object(runner, "time", clock):
            with self.assertRaisesRegex(RuntimeError, "执行时限"):
                runner.run(PROMPT, expire, self.stop)
        self.assertFalse(self.children or self.io_threads or list(self.root.iterdir()))

    def test_stop_while_reading_result_rejects_success(self):
        stop = self.stop

        class CancelOnResultRead(type(Path())):
            def read_text(self, *args, **kwargs):
                result = super().read_text(*args, **kwargs)
                if self.name == "result.txt":
                    stop.set()
                return result

        with patch.object(runner, "Path", CancelOnResultRead):
            with self.assertRaisesRegex(RuntimeError, "已停止"):
                self.invoke("schema", schema=SCHEMA)
        self.assertTrue(stop.is_set())
        self.assertEqual(self.children[-1].returncode, 0)

    def test_stop_while_cleaning_up_also_rejects_success(self):
        stop = self.stop

        class CancelOnExit(tempfile.TemporaryDirectory):
            def __exit__(self, *args):
                super().__exit__(*args)
                stop.set()

        with patch.object(runner.tempfile, "TemporaryDirectory", partial(CancelOnExit, dir=self.root)):
            with self.assertRaisesRegex(RuntimeError, "已停止"):
                self.invoke("normal")
        self.assertTrue(stop.is_set())

    def test_timeout_reaps_a_blocked_writer(self):
        with patch.object(runner, "TIMEOUT", 0.55):
            with self.assertRaisesRegex(RuntimeError, "执行时限"):
                self.invoke("pending_input", prompt=PROMPT * 8192)
        self.assertNotEqual(self.children[-1].returncode, 0)

    def test_partial_thread_start_cleans_up_both_pipes(self):
        def unable_to_start(*args, **kwargs):
            thread = self.io_thread(*args, **kwargs)
            if len(self.io_threads) == fail_at:
                thread.start = Mock(side_effect=RuntimeError("离线线程未启动"))
            return thread

        for index in (1, 2):
            fail_at = len(self.io_threads) + index
            with self.subTest(thread=index), patch.object(runner.threading, "Thread", unable_to_start):
                with self.assertRaisesRegex(RuntimeError, "离线线程未启动"):
                    self.invoke("normal")

    def test_timeout_reaps_sleeping_child(self):
        with patch.object(runner, "TIMEOUT", 0.55):
            with self.assertRaisesRegex(RuntimeError, "执行时限"):
                self.invoke("waiting")
        self.assertNotEqual(self.children[-1].returncode, 0)

    def test_completion_without_exit_still_times_out(self):
        # A result and a completed event alone do not release a running worker.
        with patch.object(runner, "TIMEOUT", 1.25):
            with self.assertRaisesRegex(RuntimeError, "执行时限"):
                self.invoke("waiting_for_exit")
        self.assertTrue(any("核验交付" in message for message in self.events))
        self.assertNotEqual(self.children[-1].returncode, 0)

    def test_callback_failure_also_reaps_the_child(self):
        def broken_observer(message):
            if "等待模型响应" in message:
                raise RuntimeError("离线回调中止")

        with self.assertRaisesRegex(RuntimeError, "离线回调中止"):
            self.invoke("waiting", callback=broken_observer)
        self.assertNotEqual(self.children[-1].returncode, 0)

    def test_stop_during_wait_reaps_sleeping_child(self):
        def cancel(message):
            if "等待模型响应" in message:
                self.stop.set()

        with self.assertRaisesRegex(RuntimeError, "已停止"):
            self.invoke("waiting", callback=cancel)
        self.assertTrue(self.stop.is_set())
        self.assertNotEqual(self.children[-1].returncode, 0)

    def test_success_written_after_stop_is_rejected(self):
        # A handshake fixes the order without racing sleeps: stop -> release
        # child -> write result + completion -> exit 0 -> runner checks again.
        def cancel_then_release(message):
            if "等待模型响应" in message:
                self.stop.set()
                folder = self.folders[-1]
                self.assertFalse((folder / "result.txt").exists())
                (folder / "release").touch()
                self.assertEqual(self.children[-1].wait(timeout=4), 0)
                self.assertTrue((folder / "result.txt").is_file())

        with self.assertRaisesRegex(RuntimeError, "已停止"):
            self.invoke("late", callback=cancel_then_release)
        self.assertTrue(self.stop.is_set())
        self.assertEqual(self.children[-1].returncode, 0)

    def test_stop_at_completion_callback_takes_precedence(self):
        def cancel(message):
            if "核验交付" in message:
                self.stop.set()

        with self.assertRaisesRegex(RuntimeError, "已停止"):
            self.invoke("normal", callback=cancel)
        self.assertTrue(self.stop.is_set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
