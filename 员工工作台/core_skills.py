"""Local, global-to-projects skill documents. Never execute or extract a package."""

import base64
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
from tempfile import TemporaryDirectory
import threading
import time
import unicodedata
import uuid
from zipfile import BadZipFile, ZipFile, ZIP_STORED, ZIP_DEFLATED
import zlib

import core_jobs
from core_store import Conflict, _dump, _need, _text
from core_sysread import _CREDENTIAL, _QUOTED, _checked, normalized_for_scan


MAX_BYTES = 2 * 1024 * 1024
MAX_INDEX = 16 * 1024 * 1024
MAX_REFS = 16
MAX_REF_CHARS = 64_000
MAX_BODY = 48_000
MAX_MARKDOWN = 50_000
_ROLES = core_jobs.RESEARCH | core_jobs.DESIGN | {"knowledge", "tech_challenge"}
_FIELDS = {
    "importSkill": {"fileName", "contentBase64", "enabled", "roles", "expectedRev"},
    "importLocalSkill": {"key", "enabled", "expectedRev"},
    "saveSkill": {"id", "name", "description", "body", "markdown", "enabled", "roles", "expectedRev"},
    "toggleSkill": {"id", "enabled", "expectedRev"},
    "deleteSkill": {"id", "expectedRev"},
}
_LOCK = threading.RLock()
_BAD_PACKAGE = "技能包只允许根目录或一个顶层目录中的 SKILL.md 和 references 下的 md、txt、json 文本。"
_CHANGED = "技能已变更或删除，请重新预览。"
_NAME_TAKEN = "该名称已由其他技能使用。"


def _check_revision(skill, expected, message=_CHANGED):
    if expected is not None and (type(expected) is not int or not skill or skill["rev"] != expected):
        raise Conflict(message)


def _retry_move(operation, target):
    """A Windows sharing violation may outlive a reader by a few milliseconds."""
    for delay in (0.02, 0.06, 0.15):
        try:
            return operation(target)
        except PermissionError:
            time.sleep(delay)
    return operation(target)


def _slug(name):
    key = unicodedata.normalize("NFKC", name).casefold()
    slug = re.sub(r"[\W_]+", "-", key).strip("-")
    _need(slug, "请填写包含文字或数字的技能名称。")
    return slug


def _roles(values):
    _need(type(values) is list and all(type(r) is str and r in _ROLES for r in values), "技能适用岗位无效。")
    return list(dict.fromkeys(values))


def _scalar(raw):
    """Read a plain, single-quoted or double-quoted YAML string without loading YAML objects."""
    raw = raw.strip()
    if raw.startswith('"'):
        value, end = json.JSONDecoder().raw_decode(raw)
        _need(not raw[end:].strip() or raw[end:].lstrip().startswith("#"), "技能字段引号错误。")
        return value
    if raw.startswith("'"):
        match = re.fullmatch(r"'((?:''|[^'])*)'\s*(?:#.*)?", raw)
        _need(match, "技能字段引号错误。")
        return match[1].replace("''", "'")
    return re.split(r"(?:^|\s)#", raw, maxsplit=1)[0].strip()


def _document(fields, markdown=None):
    name = _text(fields.get("name"), 64, "技能名称", required=True)
    _need("\n" not in name and "\r" not in name, "技能名称不能换行。")
    _slug(name)
    description = _text(fields.get("description"), 600, "技能说明", required=True)
    body = _text(fields.get("body"), MAX_BODY, "技能正文", required=True, keep=True)
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    roles = _roles(fields.get("roles", []))
    if markdown is None:
        markdown = f"---\nname: {_dump(name)}\ndescription: {_dump(description)}\nroles: {_dump(roles)}\n---\n{body}"
    _need(len(markdown) <= MAX_MARKDOWN, "技能文档不能超过 50000 字。")
    return dict(name=name, description=description, roles=roles, body=body, markdown=markdown)


def _parse(markdown):
    """The supported frontmatter subset is strings and one block/flow list of role names."""
    markdown = _text(markdown, MAX_MARKDOWN, "技能文档", required=True, keep=True)
    _need(len(markdown.encode("utf-8")) <= MAX_BYTES, "技能文件不能超过 2 MiB。")
    markdown = markdown.removeprefix("\ufeff")
    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    head = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", text, re.S)
    _need(head, "SKILL.md 须以 --- 包围的 name 和 description 开头。")
    fields = {}
    for field in re.finditer(r"^(name|description|roles):[ \t]*(.*)((?:\n(?:[ \t#-].*)?)*)", head[1], re.M):
        key, raw, block = field.groups()
        _need(key not in fields, "技能字段不能重复。")
        lines = [s.strip() for s in block.splitlines() if s.strip() and not s.strip().startswith("#")]
        if key == "roles":
            raw = re.split(r"(?:^|\s)#", raw, maxsplit=1)[0].strip()
            if raw.startswith("["):
                raw = " ".join([raw, *lines]).strip()
                _need(raw.endswith("]"), "技能适用岗位列表格式错误。")
                values = [_scalar(s) for s in raw[1:-1].split(",") if s.strip()]
            elif raw:
                values = [s.strip() for s in _scalar(raw).split(",") if s.strip()]
            else:
                _need(all(s.startswith("- ") for s in lines), "技能适用岗位列表格式错误。")
                values = [_scalar(s[2:]) for s in lines]
            fields[key] = values
        elif raw.strip() in ("|", "|-", "|+", ">", ">-", ">+"):
            fields[key] = ("\n" if raw.startswith("|") else " ").join(lines)
        else:
            fields[key] = " ".join([_scalar(raw), *lines]).strip()
    fields["body"] = text[head.end():]
    return _document(fields, markdown)


def _part(value):
    _need(value and not value.endswith((" ", ".")) and not re.search(r'[\x00-\x1f<>:"/\\|?*]', value)
          and not PureWindowsPath(value).is_reserved(), _BAD_PACKAGE)


def _reference(path):
    _text(path, 255, "技能参考文件名", required=True)
    _need(re.fullmatch(r"references/[^/]+\.(?:md|txt|json)", path, re.I) and path.startswith("references/"),
          _BAD_PACKAGE)
    _part(path.split("/")[1])
    return path


def _references(files):
    _need(len(files) <= MAX_REFS and len({k.casefold() for k in files}) == len(files),
          "技能最多允许 16 个不重名的参考文件。")
    _need(sum(len(v) for v in files.values()) <= MAX_REF_CHARS, "技能参考文件合计不能超过 64000 字。")
    return {_reference(k): _text(v, MAX_REF_CHARS, "技能参考文件", keep=True) for k, v in sorted(files.items())}


def _upload(data):
    name = _text(data.get("fileName"), 255, "技能文件名", required=True)
    raw = data.get("contentBase64")
    _need(type(raw) is str and len(raw) <= 4 * ((MAX_BYTES + 2) // 3), "技能文件不能超过 2 MiB。")
    try:
        content = base64.b64decode(raw, validate=True)
    except ValueError:
        raise ValueError("技能文件 Base64 编码无效。") from None
    _need(len(content) <= MAX_BYTES, "技能文件不能超过 2 MiB。")
    if name.lower().endswith(".md"):
        return content.decode("utf-8-sig"), {}
    _need(name.lower().endswith(".zip"), _BAD_PACKAGE)
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            _need(len(entries) <= MAX_REFS + 3 and sum(i.file_size for i in entries) <= MAX_BYTES, _BAD_PACKAGE)
            roots = [i.filename for i in entries if i.filename.split("/")[-1] == "SKILL.md"]
            _need(len(roots) == 1 and roots[0].count("/") <= 1, _BAD_PACKAGE)
            prefix = roots[0][:-len("SKILL.md")]
            if prefix:
                _part(prefix[:-1])
            files = {}
            seen = set()
            remaining = MAX_BYTES
            for entry in entries:
                path = entry.filename
                mode = entry.external_attr >> 16
                _need(entry.orig_filename == path and path.startswith(prefix) and path.casefold() not in seen
                      and not entry.flag_bits & 1 and not entry.external_attr & 0x400
                      and entry.compress_type in (ZIP_STORED, ZIP_DEFLATED), _BAD_PACKAGE)
                seen.add(path.casefold())
                rel = path[len(prefix):]
                if entry.is_dir():
                    _need(rel in ("", "references/") and stat.S_IFMT(mode) in (0, stat.S_IFDIR), _BAD_PACKAGE)
                    continue
                _need(stat.S_IFMT(mode) in (0, stat.S_IFREG) and not mode & 0o111, _BAD_PACKAGE)
                if rel != "SKILL.md":
                    _reference(rel)
                with archive.open(entry) as stream:
                    raw_bytes = stream.read(remaining + 1)
                _need(len(raw_bytes) <= remaining, _BAD_PACKAGE)
                remaining -= len(raw_bytes)
                files[rel] = raw_bytes.decode("utf-8-sig")
            return files.pop("SKILL.md"), _references(files)
    except (BadZipFile, RuntimeError, OSError, EOFError, zlib.error):
        raise ValueError("技能 ZIP 文件损坏或不支持。") from None


def _read(path, limit=MAX_BYTES):
    info = _checked(path, file=True)
    _need(info.st_nlink == 1 and info.st_size <= limit, "技能文件过大或存在链接。")
    with path.open("rb") as stream:
        _need(os.path.samestat(info, os.fstat(stream.fileno())) and os.path.samestat(info, _checked(path, file=True)),
              _CHANGED)
        content = stream.read(info.st_size + 1)
    _need(len(content) == info.st_size, _CHANGED)
    return content.decode("utf-8-sig")


def _local():
    roots = [(client, Path.home() / ("." + client) / "skills") for client in ("codex", "claude", "gemini", "agents")]
    workspace = Path.cwd() / ".agents" / "skills"
    if workspace != roots[-1][1]:
        roots.append(("workspace", workspace))
    for label, root in roots:
        try:
            if str(root).startswith(("//", "\\\\")):
                continue
            _checked(root)
            folders = sorted(root.iterdir())
        except (ValueError, OSError):
            continue
        for folder in folders:
            if folder.name.casefold() == "pmic-workbench" or folder.name.startswith("."):
                continue
            try:
                doc = _parse(_read(folder / "SKILL.md"))
                if _slug(doc["name"]) == "pmic-workbench":
                    continue
                refs = {}
                try:
                    _checked(folder / "references")
                except FileNotFoundError:
                    pass
                else:
                    for file in (folder / "references").iterdir():
                        if file.suffix.lower() in (".md", ".json", ".txt"):
                            _need(len(refs) < MAX_REFS, _BAD_PACKAGE)
                            refs["references/" + file.name] = _read(file, MAX_REF_CHARS * 4 + 3)
                refs = _references(refs)
                key = core_jobs.fingerprint([label, folder.name, doc["markdown"], refs])
                yield key, label, doc, refs
            except (OSError, ValueError):
                continue


class SkillLibrary:
    def __init__(self, root, protect):
        self.root = Path(os.path.abspath(root))
        _need(not self.root.drive.startswith("\\\\"), "技能库需要本机目录。")
        self.registry = self.root / "registry.json"
        self.protect = protect

    def _index(self):
        try:
            index = json.loads(_read(self.registry, MAX_INDEX))
        except FileNotFoundError:
            return dict(stamp=0, skills={}, digests={}, requests={})
        _need(type(index) is dict and type(index.get("stamp")) is int
              and all(type(index.get(k)) is dict for k in ("skills", "digests", "requests"))
              and all(core_jobs.match(core_jobs.SKILL, sid) and type(s) is dict and sid == s.get("id")
                      for sid, s in index["skills"].items()), "技能索引无效。")
        return index

    @property
    def stamp(self):
        with _LOCK:
            return self._index()["stamp"]

    def summaries(self):
        with _LOCK:
            return sorted(self._index()["skills"].values(), key=lambda s: s["name"].casefold())

    @staticmethod
    def _summary(index, sid, expected=None):
        skill = index["skills"].get(sid) if type(sid) is str else None
        _check_revision(skill, expected)
        _need(skill, _CHANGED)
        return skill

    def _contents(self, index, sid):
        skill = self._summary(index, sid)
        folder = self.root / sid
        try:
            doc = _parse(_read(folder / "SKILL.md"))
            refs = _references({p: _read(folder / _reference(p)) for p in skill["refFiles"]})
        except OSError:
            raise ValueError(_CHANGED) from None
        _need(core_jobs.fingerprint([skill, doc["markdown"], refs]) == index["digests"][sid], _CHANGED)
        return doc, refs

    def get(self, sid):
        with _LOCK:
            index = self._index()
            doc, refs = self._contents(index, sid)
            return dict(index["skills"][sid], body=doc["body"], markdown=doc["markdown"],
                        references=[dict(path=k, chars=len(v)) for k, v in refs.items()])

    def load(self, sid, rev, ref=""):
        with _LOCK:
            index = self._index()
            skill = self._summary(index, sid)
            _need(skill["enabled"] and type(rev) is int and skill["rev"] == rev, _CHANGED)
            doc, refs = self._contents(index, sid)
            _need(type(ref) is str, "技能参考路径无效。")
            if not ref:
                return doc["body"]
            path = ref if ref.startswith("references/") else "references/" + ref
            _need(path in refs, "本版技能没有该参考文件。")
            return refs[path]

    def _protect(self, doc, refs):
        combined = "\n".join([doc["name"], doc["description"], doc["markdown"], *refs, *refs.values()])
        self.protect(combined)
        scan = normalized_for_scan(combined)
        _need(not (_CREDENTIAL.search(scan) or _QUOTED.search(scan)), "技能包含疑似密钥或访问凭据，请先脱敏。")

    def discover(self):
        installed = {_slug(s["name"]): s["id"] for s in self.summaries()}
        items = []
        for key, label, doc, refs in _local():
            try:
                self._protect(doc, refs)
            except ValueError:
                continue
            items.append(dict(key=key, label=label, name=doc["name"], description=doc["description"],
                              refCount=len(refs), installedId=installed.get(_slug(doc["name"]), "")))
        return items

    def _prepare(self, index, action, d, previous):
        if action == "importSkill":
            markdown, refs = _upload(d)
            doc = _parse(markdown)
            origin = "upload"
        elif action == "importLocalSkill":
            candidate = next(((doc, refs) for key, _, doc, refs in _local() if key == d.get("key")), None)
            _need(candidate, "本机技能不可用或内容有变，请重新发现。")
            doc, refs = candidate
            origin = "local"
        else:
            doc = _parse(d["markdown"]) if "markdown" in d else {}
            refs, origin = {}, "manual"
        name = d.get("name", doc.get("name", previous.get("name")))
        slug = _slug(_text(name, 64, "技能名称", required=True))
        existing = next((s for s in index["skills"].values() if _slug(s["name"]) == slug), {})
        _need(not previous or not existing or previous["id"] == existing["id"], _NAME_TAKEN)
        if not previous:
            duplicate = action == "saveSkill" and bool(existing)
            _need(not duplicate or d.get("expectedRev") is not None, _NAME_TAKEN)
            _check_revision(existing, d.get("expectedRev"), _NAME_TAKEN if duplicate else _CHANGED)
        previous = previous or existing
        if previous and action in ("saveSkill", "toggleSkill"):
            saved, refs = self._contents(index, previous["id"])
            doc = doc or saved
        if action == "toggleSkill":
            _need(previous and "enabled" in d, "请选择技能及启用状态。")
            origin = previous["origin"]
        edits = {k: d[k] for k in ("name", "description", "body", "roles")
                 if k in d and (k not in doc or d[k] != doc[k])}
        if not doc or edits:
            if doc and ("markdown" in d or action == "importSkill"):
                self._protect(doc, refs)
            doc = _document({**doc, **edits})
        self._protect(doc, refs)
        enabled = d.get("enabled", previous.get("enabled", True))
        _need(type(enabled) is bool, "技能启用状态必须是布尔值。")
        skill = dict(id=previous.get("id") or "S-" + uuid.uuid4().hex, name=doc["name"],
                     description=doc["description"], roles=doc["roles"], chars=len(doc["body"]),
                     refFiles=list(refs), enabled=enabled, origin=origin, rev=previous.get("rev", 0) + 1,
                     updatedAt=int(time.time() * 1000))
        return skill, {"SKILL.md": doc["markdown"], **refs}

    def _commit(self, index, sid, files, replace):
        # Stage an entire directory to avoid mixing revisions across a multi-file update.
        for path in (*reversed(self.root.parents), self.root):
            try:
                _checked(path)
            except FileNotFoundError:
                path.mkdir(mode=0o700)
                _checked(path)
        folder = self.root / sid
        with TemporaryDirectory(dir=self.root, prefix=".stage-") as tmp:
            stage = Path(tmp)
            new = stage / "new"
            for name, content in files.items():
                target = new / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content.encode("utf-8"))
            payload = _dump(index).encode("utf-8")
            _need(len(payload) <= MAX_INDEX, "技能库索引过大。")
            (stage / "registry").write_bytes(payload)
            if replace:
                _checked(folder)
                # A blocked rollback must survive automatic cleanup of the staging area.
                backup = self.root / f".backup-{sid}-{uuid.uuid4().hex[:8]}"
                _retry_move(folder.rename, backup)
            moved = False
            try:
                if files:
                    _retry_move(new.rename, folder)
                    moved = True
                _retry_move((stage / "registry").replace, self.registry)
            except BaseException:
                if moved:
                    _retry_move(folder.rename, new)
                if replace:
                    _retry_move(backup.rename, folder)
                raise
            if replace:
                shutil.rmtree(backup, ignore_errors=True)

    def mutate(self, action, d):
        _need(action in _FIELDS and set(d) <= _FIELDS[action] | {"action", "requestId"}, "技能操作字段无效。")
        with _LOCK:
            index = self._index()
            if "requestId" in d:
                req = _text(d["requestId"], 128, "请求编号", required=True)
                key = sha256(req.encode()).hexdigest()
                signature = core_jobs.fingerprint([action, d])
                if key in index["requests"]:
                    digest, sid, rev = index["requests"][key]
                    if digest != signature:
                        raise Conflict("同一请求编号不可用于不同操作。")
                    if not rev:
                        return dict(id=sid)
                    _need(self._summary(index, sid)["rev"] == rev, _CHANGED)
                    return dict(skill=index["skills"][sid])
            previous = {}
            if "id" in d or action in ("toggleSkill", "deleteSkill"):
                previous = self._summary(index, d.get("id"), d.get("expectedRev"))
            if action == "deleteSkill":
                sid = previous["id"]
                del index["skills"][sid], index["digests"][sid]
                files, replace, rev = {}, True, 0
            else:
                skill, files = self._prepare(index, action, d, previous)
                sid, rev = skill["id"], skill["rev"]
                replace = sid in index["skills"]
                index["skills"][sid] = skill
                refs = {k: v for k, v in files.items() if k != "SKILL.md"}
                index["digests"][sid] = core_jobs.fingerprint([skill, files["SKILL.md"], refs])
            index["stamp"] += 1
            if "requestId" in d:
                index["requests"][key] = [signature, sid, rev]
            self._commit(index, sid, files, replace)
            return dict(skill=skill) if rev else dict(id=sid)
