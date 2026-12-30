"""Offline checks for the standalone PMIC source tree and GitHub publication."""

import argparse
import base64
from contextlib import redirect_stdout
from hashlib import sha1, sha256
import io
import json
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parents[1]
REPO = "gy-huu/aw-pmic-workbench"
API = f"repos/{REPO}"
TAG = "bba7672"
RELEASE = "v1.0-bba7672"


def setUpModule():
    global PACK, SYNC
    PACK = runpy.run_path(str(HERE / "生成PMIC包.py"))
    SYNC = runpy.run_path(str(HERE / "同步PMIC独立仓库.py"))


def temp_root(test):
    return Path(test.enterContext(tempfile.TemporaryDirectory(prefix="pmic-sync-"))).resolve()


class CleanTreeExportTests(unittest.TestCase):
    def test_exact_80_file_inventory_and_no_legacy_dirs(self):
        entries = SYNC["build_clean_entries"](ROOT)
        self.assertEqual(len(entries), 80)
        self.assertEqual(entries["PMIC_ONLY"], b"aw.pmic.v1")
        self.assertEqual(len(PACK["FILES"]), 66)
        self.assertEqual(len(SYNC["LAUNCHER_FILES"]), 5)
        self.assertEqual(len(SYNC["BUILDER_FILES"]), 5)
        self.assertEqual(set(entries), {
            *PACK["FILES"], *SYNC["LAUNCHER_FILES"], *SYNC["BUILDER_FILES"],
            "PMIC_ONLY", ".gitignore", ".gitattributes", "README.md",
        })
        self.assertEqual(set(SYNC["FORBIDDEN_DIRS"]), {
            "部门协作", "工程接口", "研究", "审核", "桌面入口", "engine",
        })
        for name in entries:
            self.assertNotIn(name.split("/")[0], SYNC["FORBIDDEN_DIRS"], name)

        readme = entries["README.md"].decode("utf-8")
        for text in ("AW PMIC辅助工作台 V1.0", "127.0.0.1:18746",
                     r"%LOCALAPPDATA%\AW-PMIC-Workbench", "GitHub Releases"):
            self.assertIn(text, readme)
        for link in re.findall(r"\[[^\]]*\]\(([^)]+)\)", readme):
            target = link.strip().strip("<>")
            if not target.startswith(("http://", "https://", "#")):
                path = unquote(urlsplit(target).path).removeprefix("./")
                self.assertIn(path, entries.keys(), link)

    def test_deterministic_export_and_pmic_package_roundtrip(self):
        tmp = temp_root(self)
        dest1, dest2 = tmp / "first", tmp / "second"
        entries = SYNC["build_clean_entries"](ROOT)
        export = SYNC["export_tree"]
        res1, res2 = export(ROOT, dest1), export(ROOT, dest2)
        self.assertEqual(res1["fileCount"], 80)
        self.assertEqual(res1["treeDigest"], res2["treeDigest"])
        self.assertEqual(res1["treeDigest"], SYNC["tree_manifest_digest"](entries))
        for dest in (dest1, dest2):
            files = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
            self.assertEqual(files, set(entries))
            for name, data in entries.items():
                self.assertEqual((dest / name).read_bytes(), data, name)

        out_zip = tmp / "pmic.zip"
        with redirect_stdout(io.StringIO()):
            digest = PACK["build"](dest1, out_zip)
        self.assertEqual(digest, sha256(out_zip.read_bytes()).hexdigest())
        with ZipFile(out_zip) as archive:
            prefix = PACK["PREFIX"]
            names = sorted([*PACK["FILES"], "PMIC_ONLY"])
            self.assertIsNone(archive.testzip())
            self.assertCountEqual(archive.namelist(), [prefix + n for n in [*names, "SHA256SUMS.txt"]])
            contents = {n: archive.read(prefix + n) for n in names}
            manifest = "".join(f"{sha256(data).hexdigest()}  {n}\n" for n, data in contents.items())
            self.assertEqual(archive.read(prefix + "SHA256SUMS.txt"), manifest.encode())
            self.assertEqual(contents.pop("PMIC_ONLY"), b"aw.pmic.v1")
            PACK["audit"](contents)
            for name, data in contents.items():
                original = entries[name]
                if name.endswith(".cmd"):
                    original = original.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                self.assertEqual(data, original, name)

        with self.assertRaises(FileExistsError):
            export(ROOT, dest1)
        self.assertEqual(export(ROOT, dest1, clean_dest=True)["treeDigest"], res1["treeDigest"])
        git = dest1 / ".git"
        git.mkdir()
        (git / "HEAD").write_bytes(b"keep")
        with self.assertRaises(ValueError):
            export(ROOT, dest1, clean_dest=True)
        self.assertEqual((git / "HEAD").read_bytes(), b"keep")

    def test_audit_rejects_secrets_personal_paths_forbidden_dirs_and_binaries(self):
        entries = SYNC["build_clean_entries"](ROOT)
        audit = SYNC["audit_clean_tree"]
        audit(entries)
        for text in (
            "sk-" + "A" * 28, "ghp_" + "B" * 28, "github_pat_" + "C" * 28,
            "gho_" + "D" * 36, "AKIA1234567890ABCDEF", "AIza" + "E" * 35,
            "-----BEGIN RSA PRIVATE KEY-----", r"C:\Users\Engineer\test", "/Users/engineer/test",
        ):
            with self.subTest(text=text):
                bad = entries.copy()
                bad["README.md"] += b"\n" + text.encode() + b"\n"
                with self.assertRaises(ValueError):
                    audit(bad)

        for old, new in ((None, "部门协作/app.py"), ("PMIC_ONLY", None),
                         ("launch.py", "员工工作台/core.sqlite3"),
                         ("桌面启动器/build_icon.py", "桌面启动器/test.exe"),
                         (None, "readme.md")):
            with self.subTest(old=old, new=new):
                bad = entries.copy()
                data = bad.pop(old) if old else b"x"
                if new:
                    bad[new] = data
                with self.assertRaises(ValueError):
                    audit(bad)


def make_artifacts(art_dir):
    """Supply only the binaries and predict the two checksum records as well."""
    art_dir.mkdir()
    binaries = {
        f"AW-PMIC-Workbench-1.0-Setup-{TAG}.exe": b"MZ\x00\xffsetup",
        f"AW-PMIC-Workbench-1.0-Portable-{TAG}.zip": b"PK\x03\x04portable",
    }
    expected = binaries.copy()
    for name, data in binaries.items():
        (art_dir / name).write_bytes(data)
        checksum = f"SHA256-{Path(name).stem}.txt"
        expected[checksum] = f"{sha256(data).hexdigest()}  {name}".encode()
    return expected


def check_asset(test, name, data, expected):
    # A text checksum may have LF or CRLF. Its reported size and hash cover the raw bytes.
    if name.endswith(".txt"):
        test.assertEqual(data.splitlines(), [expected[name]])
    else:
        test.assertEqual(data, expected[name])


class ReleaseArtifactValidationTests(unittest.TestCase):
    def test_collect_release_artifacts_verifies_checksums_and_rejects_tampering(self):
        tmp = temp_root(self)
        art_dir, stage_dir = tmp / "artifacts", tmp / "stage"
        expected = make_artifacts(art_dir)
        collect = SYNC["collect_release_artifacts"]
        stage_dir.mkdir()
        items = collect(art_dir, TAG, stage_dir)
        self.assertEqual(len(items), 4)
        self.assertEqual({item["name"] for item in items}, set(expected))
        self.assertEqual({p.name for p in stage_dir.iterdir()}, set(expected))
        for item in items:
            name = item["name"]
            with self.subTest(name=name):
                self.assertEqual(Path(item["path"]), stage_dir / name)
                data = (stage_dir / name).read_bytes()
                check_asset(self, name, data, expected)
                self.assertEqual(item["sha256"], sha256(data).hexdigest())
                self.assertEqual(item["size"], len(data))

        setup = f"AW-PMIC-Workbench-1.0-Setup-{TAG}"
        checksum = art_dir / f"SHA256-{setup}.txt"
        checksum.write_bytes(("0" * 64 + f"  {setup}.exe\n").encode())
        (tmp / "tampered").mkdir()
        with self.assertRaises(ValueError):
            collect(art_dir, TAG, tmp / "tampered")
        checksum.unlink()
        (tmp / "unsafe").mkdir()
        for tag in ("../evil", "a b"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                collect(art_dir, tag, tmp / "unsafe")


def blob_sha(data):
    # Compute the Git object ID independently of the publisher under test.
    return sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


class FakeGitHub:
    """A single remote. Only a ref update makes a posted commit visible on main."""

    def __init__(self, private=None):
        self.private = private  # None means the repository hasn't been created yet.
        self.calls = []
        self.uploads = []
        self.releases = {}
        self.blobs = {}
        # Simulate the disposable README and commit created by auto_init.
        self.head = "1" * 40
        self.commits = {self.head: {"tree": "2" * 40, "parents": []}}
        self.trees = {"2" * 40: [{"path": "README.md", "type": "blob", "mode": "100644",
                                 "sha": blob_sha(b"# aw-pmic-workbench\n")}]}

    def bodies(self, method, path):
        return [body for verb, endpoint, body in self.calls if (verb, endpoint) == (method, path)]

    def __call__(self, gh_bin, args, *, cwd=None):
        args = list(map(str, args))
        command = [str(gh_bin), *args]
        if args[:2] == ["release", "upload"]:
            self._upload(args[2:], cwd)
            return subprocess.CompletedProcess(command, 0, "", "")
        if args[:1] != ["api"]:
            raise AssertionError(f"unexpected gh command: {args}")

        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("endpoint")
        parser.add_argument("-X", "--method")
        parser.add_argument("-H", "--header", action="append")
        parser.add_argument("--input")
        opts = parser.parse_args(args[1:])
        path = urlsplit(opts.endpoint).path.lstrip("/")
        method = opts.method or ("POST" if opts.input else "GET")
        body = None
        if opts.input:
            payload = Path(cwd or ".") / opts.input
            body = json.loads(payload.read_bytes())
        self.calls.append((method, path, body))
        result = self._api(method, path, body)
        if result is None:
            return subprocess.CompletedProcess(command, 1, '{"message":"Not Found","status":"404"}',
                                               "gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(command, 0, json.dumps(result), "")

    def _upload(self, args, cwd):
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("-R", "--repo", required=True, choices=[REPO])
        parser.add_argument("--clobber", action="store_true")
        parser.add_argument("tag")
        parser.add_argument("files", nargs="+")
        opts = parser.parse_intermixed_args(args)
        if not cwd or opts.tag not in self.releases:
            raise AssertionError("upload requires a staging directory and an existing release")
        assets = self.releases[opts.tag]["assets"]
        for name in opts.files:
            if not name.isascii() or "/" in name or "\\" in name or ":" in name:
                raise AssertionError(f"expected a bare ASCII file name: {name!r}")
            # The staging directory may have been cleaned up by the time sync returns.
            data = (Path(cwd) / name).read_bytes()
            self.uploads.append((opts.tag, name, data))
            if opts.clobber:
                assets[:] = [asset for asset in assets if asset["name"] != name]
            elif any(asset["name"] == name for asset in assets):
                raise AssertionError(f"duplicate release asset without --clobber: {name}")
            assets.append({"name": name, "size": len(data), "digest": f"sha256:{sha256(data).hexdigest()}"})

    def _api(self, method, path, body):
        if (method, path) == ("GET", "user"):
            return {"login": REPO.split("/")[0]}
        if (method, path) == ("POST", "user/repos"):
            if self.private is not None:
                raise AssertionError("repository already exists")
            self.private = body["private"]
            return self._api("GET", API, None)
        if (method, path) == ("GET", API):
            if self.private is None:
                return None
            return {"full_name": REPO, "private": self.private, "default_branch": "main"}
        if self.private is None or not path.startswith(API + "/"):
            raise AssertionError(f"unexpected repository: {method} {path}")
        route = path[len(API) + 1:]
        if method == "GET":
            if route in ("git/ref/heads/main", "git/refs/heads/main"):
                return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.head}}
            if route == "branches/main":
                return {"name": "main", "commit": self._api("GET", API + "/commits/main", None)}
            if route.startswith(("git/commits/", "commits/")):
                ref = route.split("/")[-1]
                oid = self.head if ref == "main" else ref
                commit = self.commits[oid]
                tree = {"sha": commit["tree"]}
                parents = [{"sha": p} for p in commit["parents"]]
                if route.startswith("git/"):
                    return {"sha": oid, "tree": tree, "parents": parents}
                return {"sha": oid, "commit": {"tree": tree}, "parents": parents}
            if route.startswith("git/trees/"):
                ref = route.split("/")[-1]
                oid = self.commits[self.head]["tree"] if ref == "main" else ref
                return {"sha": oid, "tree": self.trees[oid], "truncated": False}
            if route.startswith("releases/tags/"):
                return self.releases.get(route.split("/")[-1])
        if method == "POST":
            if route == "git/blobs":
                if body["encoding"] != "base64":
                    raise AssertionError("expected base64 blob")
                data = base64.b64decode(body["content"], validate=True)
                oid = blob_sha(data)
                self.blobs[oid] = data
                return {"sha": oid}
            if route == "git/trees":
                base = self.trees[body["base_tree"]] if "base_tree" in body else []
                files = {item["path"]: item for item in base}
                for item in body["tree"]:
                    if item["type"] != "blob" or item["sha"] not in self.blobs:
                        raise AssertionError(f"unknown blob: {item}")
                    files[item["path"]] = item
                oid = f"{len(self.trees):040x}"
                self.trees[oid] = list(files.values())
                return {"sha": oid, "tree": self.trees[oid]}
            if route == "git/commits":
                if body["tree"] not in self.trees:
                    raise AssertionError("commit references an unknown tree")
                oid = f"{len(self.commits) + 1000:040x}"
                self.commits[oid] = body
                return {"sha": oid}
            if route == "releases":
                release = {"id": len(self.releases) + 1, "assets": [],
                           "html_url": "https://example.invalid/release", **body}
                self.releases[body["tag_name"]] = release
                return release
        if method == "PATCH" and route.startswith("releases/"):
            for release in self.releases.values():
                if route == f"releases/{release['id']}":
                    release.update({key: body[key] for key in ("name", "body") if key in body})
                    return release
            return None
        if (method, route) == ("PATCH", "git/refs/heads/main"):
            if body["sha"] not in self.commits:
                raise AssertionError("ref points to an unknown commit")
            self.head = body["sha"]
            return self._api("GET", API + "/git/ref/heads/main", None)
        raise AssertionError(f"unexpected GitHub request: {method} {path}")


class GitHubSyncStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_root(self)
        self.gh = self.tmp / "gh.exe"
        self.gh.touch()
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("unexpected subprocess")))

    def sync(self, runner, source=ROOT, tag=TAG, **kwargs):
        return SYNC["sync_github"](source, tag=tag, runner=runner, gh_path=self.gh, **kwargs)

    def assert_remote_tree(self, remote, entries):
        tree = remote.trees[remote.commits[remote.head]["tree"]]
        self.assertEqual(len(tree), len(entries))
        self.assertEqual({item["path"]: item["sha"] for item in tree},
                         {name: blob_sha(data) for name, data in entries.items()})

    def test_initial_private_repo_creation_bootstrap_and_release_upload(self):
        remote = FakeGitHub()
        art_dir = self.tmp / "artifacts"
        assets = make_artifacts(art_dir)
        entries = SYNC["build_clean_entries"](ROOT)
        self.sync(remote, artifacts_dir=art_dir)

        create, = remote.bodies("POST", "user/repos")
        self.assertLess(remote.calls.index(("GET", API, None)),
                        remote.calls.index(("POST", "user/repos", create)))
        self.assertEqual(create["name"], "aw-pmic-workbench")
        self.assertIs(create["private"], True)
        self.assertIs(create["auto_init"], True)
        self.assertEqual(len(remote.bodies("POST", API + "/git/blobs")), 80)
        self.assertEqual(set(remote.blobs), {SYNC["git_blob_sha1"](data) for data in entries.values()})
        tree, = remote.bodies("POST", API + "/git/trees")
        self.assertNotIn("base_tree", tree)
        self.assertEqual(len(tree["tree"]), 80)
        commit, = remote.bodies("POST", API + "/git/commits")
        self.assertEqual(commit["parents"], [])
        update, = remote.bodies("PATCH", API + "/git/refs/heads/main")
        self.assertEqual(update["sha"], remote.head)
        self.assertEqual(remote.commits[remote.head], commit)
        self.assert_remote_tree(remote, entries)
        release, = remote.bodies("POST", API + "/releases")
        self.assertEqual(release["tag_name"], RELEASE)
        self.assertCountEqual([name for _, name, _ in remote.uploads], assets.keys())
        for tag, name, data in remote.uploads:
            self.assertEqual(tag, RELEASE)
            check_asset(self, name, data, assets)

        published = remote.releases[RELEASE]
        expected_assets = [
            {"name": name, "size": len(data), "digest": f"sha256:{sha256(data).hexdigest()}"}
            for _, name, data in remote.uploads
        ]
        self.assertCountEqual(published["assets"], expected_assets)
        published.update(name="Old title", body="Old notes")
        remote.calls.clear()
        remote.uploads.clear()
        self.sync(remote, artifacts_dir=art_dir)

        notes = {"name": release["name"], "body": release["body"]}
        self.assertEqual(remote.bodies("PATCH", f"{API}/releases/{published['id']}"), [notes])
        self.assertEqual(remote.bodies("POST", API + "/releases"), [])
        self.assertEqual(published["name"], notes["name"])
        self.assertEqual(published["body"], notes["body"])
        self.assertCountEqual(published["assets"], expected_assets)
        self.assertEqual(remote.uploads, [])

    def test_idempotent_noop_when_remote_tree_matches_and_incremental_single_blob_on_change(self):
        remote = FakeGitHub()
        source = self.tmp / "source"
        SYNC["export_tree"](ROOT, source)
        first = self.sync(remote, source, no_release=True)
        first_commit_sha = remote.head
        self.assertEqual(first["commitSha"], first_commit_sha)
        remote.calls.clear()

        result = self.sync(remote, source, no_release=True)
        self.assertIs(result["treeChanged"], False)
        self.assertEqual(result["uploadedBlobs"], 0)
        self.assertEqual(result["commitSha"], first_commit_sha)
        self.assertEqual(len(remote.bodies("POST", API + "/git/blobs")), 0)
        self.assertEqual([path for verb, path, _ in remote.calls if verb != "GET"], [])
        remote.calls.clear()

        changed = "docs/项目初衷.md"
        with (source / changed).open("ab") as stream:
            stream.write(b"\n")
        result = self.sync(remote, source, tag="c0ffee1", no_release=True)
        self.assertIs(result["treeChanged"], True)
        self.assertEqual(result["uploadedBlobs"], 1)
        self.assertEqual(result["changedFiles"], [changed])
        self.assertEqual(len(remote.bodies("POST", API + "/git/blobs")), 1)
        self.assertNotEqual(remote.head, first_commit_sha)
        self.assertEqual(result["commitSha"], remote.head)
        self.assertEqual(remote.commits[remote.head]["parents"], [first_commit_sha])
        update, = remote.bodies("PATCH", API + "/git/refs/heads/main")
        self.assertIs(update["force"], False)
        self.assert_remote_tree(remote, SYNC["build_clean_entries"](source))
        self.assertFalse(remote.releases)

    def test_retries_transient_tunnel_502_eof_and_completes(self):
        remote = FakeGitHub(private=True)
        attempts = []

        def runner(gh_bin, args, *, cwd=None):
            attempts.append(args)
            if len(attempts) <= 2:
                error = "gh: HTTP 502\n\nBackend error: EOF (tunnel api.github.com:443)"
                return subprocess.CompletedProcess(args, 1, "", error)
            return remote(gh_bin, args, cwd=cwd)

        with patch.object(SYNC["time"], "sleep") as sleep:
            result = self.sync(runner, no_release=True)
        self.assertEqual(attempts[:3], [["api", API]] * 3)
        self.assertEqual(sleep.call_args_list, [call(0.6), call(1.2)])
        self.assertTrue(result["treeChanged"])
        self.assertEqual(result["commitSha"], remote.head)
        self.assertEqual(result["uploadedBlobs"], result["fileCount"])

    def test_auth_errors_fail_without_retry(self):
        for error in ("HTTP 401", "HTTP 403"):
            with self.subTest(error=error), patch.object(SYNC["time"], "sleep") as sleep:
                runner = Mock(return_value=subprocess.CompletedProcess([], 1, "", error))
                with self.assertRaisesRegex(RuntimeError, error):
                    self.sync(runner, no_release=True)
                runner.assert_called_once()
                sleep.assert_not_called()

    def test_timeout_retries_stop_after_five_attempts(self):
        runner = Mock(side_effect=subprocess.TimeoutExpired("gh", 300))
        with patch.object(SYNC["time"], "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                self.sync(runner, no_release=True)
        self.assertEqual(runner.call_count, 5)
        self.assertEqual(sleep.call_args_list, [call(0.6), call(1.2), call(2.4), call(4.0)])

    def test_refuses_public_repository_unless_explicitly_allowed(self):
        remote = FakeGitHub(private=False)
        with self.assertRaises(ValueError):
            self.sync(remote, allow_public=False, no_release=True)
        self.assertIn(("GET", API, None), remote.calls)
        self.assertEqual([path for verb, path, _ in remote.calls if verb != "GET"], [])

    def test_dry_run_makes_zero_gh_invocations(self):
        runner = Mock(side_effect=AssertionError("must not call gh"))
        result = self.sync(runner, dry_run=True, no_release=True)
        runner.assert_not_called()
        self.assertIs(result["dryRun"], True)
        self.assertEqual(result["fileCount"], 80)


if __name__ == "__main__":
    unittest.main()
