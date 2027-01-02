"""Local, global-to-projects skill documents. Never execute or extract a package."""

import base64
from contextlib import contextmanager, ExitStack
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

import core_export
import core_jobs
from core_store import Conflict, _dump, _need, _text, _visibility_markers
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


def _durable_write(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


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


def _external_preview(doc, refs, installed, path, root, synthesized):
    existing = installed.get(_slug(doc["name"]), {})
    return dict(bundleId=core_jobs.fingerprint([path, doc["markdown"], refs]), relativeRoot=root,
                name=doc["name"], description=doc["description"], roles=doc["roles"],
                chars=len(doc["body"]), refFiles=list(refs), markdown=doc["markdown"],
                references=refs, existingId=existing.get("id", ""), existingRev=existing.get("rev", 0),
                synthesizedMeta=synthesized)


def _parse(markdown, *, fallback_name=None):
    """The supported frontmatter subset is strings and one block/flow list of role names."""
    markdown = _text(markdown, MAX_MARKDOWN, "技能文档", required=True, keep=True)
    _need(len(markdown.encode("utf-8")) <= MAX_BYTES, "技能文件不能超过 2 MiB。")
    markdown = markdown.removeprefix("\ufeff")
    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    head = re.match(r"---[ \t]*\n(?:(.*?)\n)?---[ \t]*(?:\n|$)", text, re.S)
    _need(head or fallback_name is not None, "SKILL.md 须以 --- 包围的 name 和 description 开头。")
    header = (head[1] or "") if head else ""
    fields = {}
    for field in re.finditer(r"^(name|description|roles):[ \t]*(.*)((?:\n(?:[ \t#-].*)?)*)", header, re.M):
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
    body = fields["body"] = text[head.end():] if head else text
    if fallback_name is not None and not (fields.get("name") and fields.get("description")):
        heading = re.search(r"^[ \t]{0,3}#[ \t]+(.+)", body, re.M)
        title = heading[1].strip().rstrip("#").strip() if heading else ""
        if not fields.get("name"):
            choices = (fallback_name.strip()[:64], title[:64])
            fields["name"] = next((s for s in choices if re.search(r"[^\W_]", s)), "external-skill")
        if not fields.get("description"):
            paragraph = re.split(r"\n\s*\n", body.strip(), maxsplit=1)[0]
            fields["description"] = (title or " ".join(paragraph.split()).lstrip("# ") or fields["name"])[:240]
        return _document(fields)
    return _document(fields, markdown)


def parse_external_skill(markdown, fallback_name=""):
    """Only folder imports may fill absent metadata. Keep strict validation for supplied fields."""
    _need(type(fallback_name) is str, "技能目录名无效。")
    doc = _parse(markdown, fallback_name=fallback_name)
    return doc, doc["markdown"] != markdown.removeprefix("\ufeff")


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
    _need(type(files) is dict and all(type(k) is str and type(v) is str for k, v in files.items()), _BAD_PACKAGE)
    _need(len(files) <= MAX_REFS and len({k.casefold() for k in files}) == len(files),
          "技能最多允许 16 个不重名的参考文件。")
    _need(sum(len(v) for v in files.values()) <= MAX_REF_CHARS, "技能参考文件合计不能超过 64000 字。")
    return {_reference(k): _text(v, MAX_REF_CHARS, "技能参考文件", keep=True) for k, v in sorted(files.items())}


def _folder_references(entries):
    refs, chars, omitted = {}, 0, 0
    for path, data in entries:
        name = path.rsplit("/", 1)[-1]
        if name.startswith(".") or not name.lower().endswith((".md", ".txt", ".json")):
            continue
        key = _reference("references/" + name)
        _need(key not in refs, "技能参考文件重名。")
        if len(refs) == MAX_REFS or len(data) > MAX_REF_CHARS * 4 + 3:
            omitted += 1
            continue
        text = data.decode("utf-8-sig")
        if chars + len(text) > MAX_REF_CHARS:
            omitted += 1
            continue
        refs[key] = text
        chars += len(text)
    return refs, omitted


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


_SKILL_VISIBILITY_PREFIX_RE = re.compile(r"NDA:仅本机|(?<![A-Za-z0-9-])PDK:", re.IGNORECASE)
_CLEAN_SKILL_DIGESTS = set()
_LEGACY_SKILL_PROV = {}
_PROSE_PDK_HARD_STOPS = frozenset("\"`")
_PROSE_PDK_SEPARATORS = frozenset(",;!?|'")
_PDK_BRACKET_PAIRS = {")": "(", "]": "[", "}": "{", ">": "<"}


def _iter_json_strings(node, out):
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for val in node.values():
            if isinstance(val, (str, dict, list)):
                _iter_json_strings(val, out)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (str, dict, list)):
                _iter_json_strings(item, out)


def _extract_prose_pdk_codes(tail):
    import core_demand

    scanned = []
    depth = {"(": 0, "[": 0, "{": 0, "<": 0}
    raw_candidates = []
    for idx, ch in enumerate(tail):
        if len(scanned) >= 24:
            break
        if ch in _PROSE_PDK_HARD_STOPS or not (
            "\u3400" <= ch <= "\u9fff" or ("!" <= ch <= "~" and ch not in ":/\\")
        ):
            break
        if ch in _PROSE_PDK_SEPARATORS:
            if scanned:
                raw_candidates.append("".join(scanned))
        elif ch in _PDK_BRACKET_PAIRS:
            opener = _PDK_BRACKET_PAIRS[ch]
            if depth[opener] <= 0:
                if scanned:
                    raw_candidates.append("".join(scanned))
                break
            depth[opener] -= 1
        elif ch in depth:
            depth[ch] += 1
        elif ch == "." and scanned:
            nxt = tail[idx + 1] if idx + 1 < len(tail) else ""
            if (not nxt or nxt.isspace() or "\u3400" <= nxt <= "\u9fff"
                    or nxt in _PROSE_PDK_HARD_STOPS or nxt in _PROSE_PDK_SEPARATORS
                    or nxt in _PDK_BRACKET_PAIRS):
                raw_candidates.append("".join(scanned))
        scanned.append(ch)
    if scanned:
        full = "".join(scanned)
        raw_candidates.append(full)
        particle_match = re.match(r"^([\x21-\x7e]+)[的中下上内外里与和及或在为是]", full)
        if particle_match:
            raw_candidates.append(particle_match.group(1))
    results = []
    seen = set()
    for candidate in raw_candidates:
        cur = candidate
        while cur:
            if cur not in seen:
                seen.add(cur)
                try:
                    results.append("PDK:" + core_demand._pdk_code(cur))
                except ValueError:
                    pass
            stripped = cur.rstrip(".。,，;；!！?？'~|*_")
            if stripped != cur:
                cur = stripped
                continue
            last = cur[-1]
            if last in _PDK_BRACKET_PAIRS and cur.count(last) > cur.count(_PDK_BRACKET_PAIRS[last]):
                cur = cur[:-1]
                continue
            break
    return results


def _tolerant_json_markers(node, found):
    if isinstance(node, dict):
        if node.get("localOnly") is True:
            found.append("NDA:仅本机")
        for key in ("tags", "provenanceTags"):
            vals = node.get(key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str):
                        s = item.strip()
                        if s == "NDA:仅本机" or s[:4].casefold() == "pdk:":
                            found.append(s)
        for val in node.values():
            if isinstance(val, (dict, list)):
                _tolerant_json_markers(val, found)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                _tolerant_json_markers(item, found)


def _bundle_visibility(doc, refs, extra=(), *, tolerant=False):
    import unicodedata
    import core_capture
    import core_demand

    raw_found = list(extra or ())
    if refs:
        try:
            raw_found.extend(core_capture._external_skill_visibility({"references": refs}))
        except ValueError:
            if not tolerant:
                raise
            for name, content in refs.items():
                if isinstance(name, str) and name.casefold().endswith(".json") and isinstance(content, str):
                    try:
                        _tolerant_json_markers(json.loads(content.lstrip("\ufeff")), raw_found)
                    except (json.JSONDecodeError, RecursionError):
                        pass
    normalized_found = []
    for item in raw_found:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if s == "NDA:仅本机":
            normalized_found.append(s)
        elif s[:4].casefold() == "pdk:":
            try:
                normalized_found.append("PDK:" + core_demand._pdk_code(s[4:]))
            except ValueError:
                if not tolerant:
                    raise
    ref_texts = []
    for name, val in (refs or {}).items():
        if isinstance(name, str) and name.casefold().endswith(".json") and isinstance(val, str):
            try:
                _iter_json_strings(json.loads(val.lstrip("\ufeff")), ref_texts)
                continue
            except (json.JSONDecodeError, RecursionError):
                pass
        ref_texts.append(str(val))
    text = unicodedata.normalize("NFKC", "\n".join([
        str((doc or {}).get("name", "")),
        str((doc or {}).get("description", "")),
        str((doc or {}).get("markdown", "")),
        *ref_texts,
    ]))
    for match in _SKILL_VISIBILITY_PREFIX_RE.finditer(text):
        raw = match.group(0)
        if raw == "NDA:仅本机":
            normalized_found.append(raw)
        else:
            start = match.start()
            if start > 0 and text[start - 1] == "_":
                u = start - 1
                while u > 0 and text[u - 1] == "_":
                    u -= 1
                if u > 0 and (text[u - 1].isalnum() or "\u3400" <= text[u - 1] <= "\u9fff"):
                    continue
            normalized_found.extend(_extract_prose_pdk_codes(text[match.end():match.end() + 32]))
    return _visibility_markers(normalized_found)


class SkillLibrary:
    def __init__(self, root, protect, *, committed=None):
        self.root = Path(os.path.abspath(root))
        _need(not self.root.drive.startswith("\\\\"), "技能库需要本机目录。")
        self.registry = self.root / "registry.json"
        self.protect = protect
        self._pending = self.root / ".pending-import"
        self._committed = committed
        self._importing = False

    def _index(self):
        if not self._importing and self._pending.exists():
            self.recover()
        return self._read_index()

    def _read_index(self):
        try:
            index = json.loads(_read(self.registry, MAX_INDEX))
        except FileNotFoundError:
            return dict(stamp=0, skills={}, digests={}, requests={})
        retired = index.get("retiredProvenance", {})
        _need(type(index) is dict and type(index.get("stamp")) is int
              and all(type(index.get(k)) is dict for k in ("skills", "digests", "requests"))
              and type(retired) is dict
              and all(core_jobs.match(core_jobs.SKILL, sid) and type(tags) is list
                      and all(type(t) is str for t in tags) for sid, tags in retired.items())
              and all(core_jobs.match(core_jobs.SKILL, sid) and type(s) is dict and sid == s.get("id")
                      for sid, s in index["skills"].items()), "技能索引无效。")
        return index

    def _annotated_skill(self, index, skill):
        if "provenanceTags" in skill:
            return skill
        sid = skill["id"]
        digest = index["digests"].get(sid, "")
        if digest and digest in _CLEAN_SKILL_DIGESTS:
            return skill
        markers = _LEGACY_SKILL_PROV.get(digest) if digest else None
        if markers is None:
            doc, refs = self._contents(index, sid)
            markers = _bundle_visibility(doc, refs, tolerant=True)
            if digest:
                if markers:
                    _LEGACY_SKILL_PROV[digest] = markers
                else:
                    _CLEAN_SKILL_DIGESTS.add(digest)
        return dict(skill, provenanceTags=markers) if markers else skill

    @property
    def stamp(self):
        with _LOCK:
            return self._index()["stamp"]

    def summaries(self):
        with _LOCK:
            index = self._index()
            return sorted((self._annotated_skill(index, s) for s in index["skills"].values()),
                          key=lambda s: s["name"].casefold())

    def retired_provenance(self):
        with _LOCK:
            return {sid: _visibility_markers(tags)
                    for sid, tags in self._index().get("retiredProvenance", {}).items()}

    def has_unresolved_ids(self, sids):
        targets = {sid for sid in (sids or ()) if type(sid) is str}
        if not targets:
            return False
        with _LOCK:
            index = self._index()
            retired = index.get("retiredProvenance", {})
            return any(sid not in index["skills"] and sid not in retired for sid in targets)

    def provenance_for_ids(self, sids):
        targets = {sid for sid in (sids or ()) if type(sid) is str}
        if not targets:
            return []
        with _LOCK:
            index = self._index()
            retired = index.get("retiredProvenance", {})
            found = []
            for sid in targets:
                if sid in index["skills"]:
                    found.extend(self._annotated_skill(index, index["skills"][sid]).get("provenanceTags", ()))
                elif sid in retired:
                    found.extend(retired[sid])
                else:
                    found.append("NDA:仅本机")
            return _visibility_markers(found)

    def preload_snapshot(self, ids, roles, excluded=(), *, reject=None):
        """Bind role grants and preloaded bodies to one locked registry snapshot."""
        with _LOCK:
            index = self._index()
            enabled = {}
            for sid, raw_skill in index["skills"].items():
                if not raw_skill["enabled"] or sid in excluded:
                    continue
                skill = self._annotated_skill(index, raw_skill)
                if reject and reject(skill):
                    continue
                enabled[sid] = skill
            remaining = dict.fromkeys(roles, core_jobs.PRELOAD_BUDGET)
            preloads = {role: [] for role in remaining}
            bodies = {}
            for sid in ids:
                skill = enabled.get(sid)
                if not skill:
                    continue
                for role, budget in remaining.items():
                    if budget <= 0 or (skill["roles"] and role not in skill["roles"]):
                        continue
                    if sid not in bodies:
                        bodies[sid] = self._contents(index, sid)[0]["body"]
                    body = bodies[sid][:budget]
                    preloads[role].append(dict(name=skill["name"], body=body))
                    remaining[role] -= len(body)
            return sorted(enabled.values(), key=lambda s: s["name"].casefold()), preloads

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
        _need(core_jobs.fingerprint([skill, doc["markdown"], refs]) == index["digests"].get(sid), _CHANGED)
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

    def _external_bundle(self, markdown, references, fallback_name=""):
        doc, synthesized = parse_external_skill(markdown, fallback_name)
        _need(_slug(doc["name"]) != "pmic-workbench", "已跳过工作台自身技能。")
        refs = _references(references)
        self._protect(doc, refs)
        if synthesized:
            # Partial frontmatter may contain fields discarded by normalization.
            self._protect(dict(doc, markdown=markdown), {})
        _need(not core_export._private_material([markdown, doc, list(refs), refs]),
              "技能含私有路径或敏感资料，请先脱敏。")
        return doc, refs, synthesized

    def synthesize_bundle(self, spec, *, installed_by_slug=None, protector=None):
        """Render only structured fields. Generated previews never install or enable a skill."""
        import core_capture
        import core_demand

        _need(type(spec) is dict, "技能归纳字段无效。")
        origin = _text(spec.get("originFile"), 1024, "技能来源", required=True)
        parts = origin.split("/")
        for part in parts:
            _part(part)
            _need(not part.startswith("."), "技能来源路径无效。")
        self.protect(origin)
        _need(not core_export._private_material(origin) and not _CREDENTIAL.search(normalized_for_scan(origin)),
              "技能来源路径含敏感信息。")
        doc = _document(spec)
        for text in (doc["name"], doc["description"], doc["body"], *parts):
            core_capture.check_spec_text(text, "归纳技能")
            if protector is not None:
                protector(text)
            _need(core_demand.public_text(text) == text and not core_export._private_material(text)
                  and not _CREDENTIAL.search(normalized_for_scan(text)), "技能含私有路径或敏感资料，请先脱敏。")
        doc, refs, _ = self._external_bundle(doc["markdown"], {})
        if installed_by_slug is None:
            installed_by_slug = {_slug(s["name"]): s for s in self.summaries()}
        return dict(_external_preview(doc, refs, installed_by_slug, origin, origin, True), aiGenerated=True)

    def inspect_skill_entries(self, raw_entries, *, root_name="", incomplete_roots=()):
        """Reserve bundle paths before decoding so rejected bundles never become knowledge cards."""
        entries = list(raw_entries)
        roots = {}
        for path, data in entries:
            root, _, name = path.rpartition("/")
            if name.casefold() == "skill.md":
                roots.setdefault(root.casefold(), []).append((path, data))
        claimed = set()
        incomplete = set(incomplete_roots)
        by_root = {}
        for path, data in entries:
            parts = path.split("/")
            for i, part in enumerate(parts[:-1]):
                if part.casefold() == "references":
                    root = "/".join(parts[:i]).casefold()
                    if root in roots:
                        claimed.add(path)
                        if i == len(parts) - 2:
                            by_root.setdefault(root, []).append((path, data))
                        else:
                            incomplete.add(root)
                        break

        installed = {_slug(s["name"]): s for s in self.summaries()}
        skills, skipped = [], []
        for key, docs in roots.items():
            path, data = docs[0]
            if path in claimed:
                continue
            claimed.update(p for p, _ in docs)
            root = path.rpartition("/")[0]
            label = "SKILL.md"
            try:
                _text(path, 1024, "技能相对路径", required=True)
                for part in path.split("/"):
                    _part(part)
                    _need(not part.startswith("."), "已跳过隐藏目录。")
                self.protect(path)
                _need(not core_export._private_material(path)
                      and not _CREDENTIAL.search(normalized_for_scan(path)), "技能路径含敏感信息。")
                label = path
                _need(path.count("/") <= 5 and len(docs) == 1, "技能目录过深或 SKILL.md 重名。")
                _need(len(data) <= MAX_BYTES, "技能文件不能超过 2 MiB。")
                refs, omitted = _folder_references(by_root.get(key, []))
                fallback = root.rsplit("/", 1)[-1] or ("" if root_name.casefold() == "skill.md" else root_name)
                doc, refs, synthesized = self._external_bundle(data.decode("utf-8-sig"), refs, fallback)
            except UnicodeError:
                skipped.append(dict(file=label, reason="技能和参考文件须使用 UTF-8。"))
                continue
            except ValueError as exc:
                skipped.append(dict(file=label, reason=str(exc)))
                continue
            if omitted:
                skipped.append(dict(file=path, reason=f"已略过 {omitted} 个超出数量或字数上限的参考文件。"))
            preview = _external_preview(doc, refs, installed, path, root, synthesized)
            if omitted or key in incomplete:
                preview["incomplete"] = True
                if not omitted:
                    skipped.append(dict(file=path, reason="参考目录超过扫描深度或未完整读取，技能包不完整，无法覆盖已装技能。"))
            skills.append(preview)
        return skills, claimed, skipped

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
            direct_heading = (d["fileName"].casefold() == "skill.md" and not markdown.startswith("---")
                              and re.search(r"^[ \t]{0,3}#[ \t]+\S", markdown, re.M))
            doc = _parse(markdown, fallback_name="" if direct_heading else None)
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
        visibility = _bundle_visibility(doc, refs, tolerant=True)
        enabled = d.get("enabled", previous.get("enabled", True))
        prev_annotated = self._annotated_skill(index, previous) if previous.get("id") in index.get("skills", {}) else previous
        return self._record(index, prev_annotated, doc, refs, enabled, origin, visibility=visibility)

    @staticmethod
    def _record(index, previous, doc, refs, enabled, origin, *, visibility=()):
        _need(type(enabled) is bool, "技能启用状态必须是布尔值。")
        skill = dict(id=previous.get("id") or "S-" + uuid.uuid4().hex, name=doc["name"],
                     description=doc["description"], roles=doc["roles"], chars=len(doc["body"]),
                     refFiles=list(refs), enabled=enabled, origin=origin, rev=previous.get("rev", 0) + 1,
                     updatedAt=int(time.time() * 1000))
        # Keep the policy with the locally hashed record across edits and
        # toggles. It is never copied into the model-facing Markdown.
        if markers := _visibility_markers(previous.get("provenanceTags"), visibility):
            skill["provenanceTags"] = markers
        sid = skill["id"]
        index["skills"][sid] = skill
        digest = core_jobs.fingerprint([skill, doc["markdown"], refs])
        index["digests"][sid] = digest
        if "provenanceTags" not in skill:
            _CLEAN_SKILL_DIGESTS.add(digest)
        return skill, (sid, {"SKILL.md": doc["markdown"], **refs}, bool(previous))

    def _replay_import(self, index, request, signature, count):
        key = sha256(request.encode()).hexdigest()
        receipt = index["requests"].get(key)
        if type(receipt) is not list or len(receipt) != 3 or receipt[0] != signature:
            raise Conflict("同一请求编号不可用于不同操作，或技能回执已变化。")
        _, ids, revs = receipt
        _need(type(ids) is list and type(revs) is list and len(ids) == len(revs) == count
              and all(core_jobs.match(core_jobs.SKILL, sid) for sid in ids) and len(set(ids)) == count
              and all(type(rev) is int for rev in revs), _CHANGED)
        saved = []
        for sid, rev in zip(ids, revs):
            saved.append(self._summary(index, sid, rev))
            self._contents(index, sid)  # Recompute the installed document and reference digest.
        return saved

    def verify_import(self, request, signature, saved):
        with _LOCK:
            if self._replay_import(self._index(), request, signature, len(saved)) != saved:
                raise Conflict(_CHANGED)

    def _registry_bytes(self):
        try:
            return _read(self.registry, MAX_INDEX).encode("utf-8")
        except FileNotFoundError:
            return b""

    def _finish_import(self):
        # Retire the journal atomically before best-effort cleanup of its contents.
        retired = self.root / (".retired-" + uuid.uuid4().hex)
        _retry_move(self._pending.rename, retired)
        shutil.rmtree(retired, ignore_errors=True)

    def recover(self):
        """Resolve an interrupted import by the same request and fingerprint in SQLite."""
        with _LOCK:
            if self._importing or not self._pending.exists():
                return
            _need(self._committed is not None, "技能导入待恢复，请重新打开工作台。")
            plan = json.loads(_read(self._pending / "plan.json"))
            self._settle_import(plan, self._committed(plan["request"], plan["signature"]))

    def _settle_import(self, plan, committed):
        # A missing backup means the original was never moved or was already restored.
        changes = plan["changes"]
        _need(type(changes) is dict and 0 < len(changes) <= 120
              and all(core_jobs.match(core_jobs.SKILL, sid) and type(replace) is bool
                      for sid, replace in changes.items()), "技能恢复记录无效。")
        current = sha256(self._registry_bytes()).hexdigest()
        if committed:
            _need(current == plan["after"], _CHANGED)
            self._replay_import(self._read_index(), plan["request"], plan["signature"], len(changes))
        else:
            _need(current in (plan["before"], plan["after"]), _CHANGED)
            for sid, replace in changes.items():
                folder, backup = self.root / sid, self._pending / (".backup-" + sid)
                if replace and not backup.exists():
                    continue
                if folder.exists():
                    _checked(folder)
                    _retry_move(folder.rename, self._pending / (".discard-" + sid))
                if replace:
                    _checked(backup)
                    _retry_move(backup.rename, folder)
            if current != plan["before"]:
                if plan["before"] == sha256(b"").hexdigest():
                    _retry_move(Path.unlink, self.registry)
                else:
                    prior = self._pending / "prior"
                    _need(sha256(_read(prior, MAX_INDEX).encode()).hexdigest() == plan["before"], _CHANGED)
                    _retry_move(prior.replace, self.registry)
        self._finish_import()

    @contextmanager
    def _publish_import(self, stage, updates, request, signature, payload):
        """Publish the journal before any swap. Keep it separate from staging until DB commit."""
        prior = self._registry_bytes()
        plan = dict(request=request, signature=signature, before=sha256(prior).hexdigest(),
                    after=sha256(payload).hexdigest(), changes={sid: replace for sid, _, replace in updates})
        if prior:
            _durable_write(stage / "prior", prior)
        _durable_write(stage / "plan.json", _dump(plan).encode())
        _retry_move(stage.rename, self._pending)
        self._importing = True
        published = False
        try:
            for sid, _, replace in updates:
                folder = self.root / sid
                if replace:
                    _checked(folder)
                    _retry_move(folder.rename, self._pending / (".backup-" + sid))
                _retry_move((self._pending / sid).rename, folder)
            _retry_move((self._pending / "registry").replace, self.registry)
            published = True
            yield
        except BaseException:
            # An exception while closing the DB can follow an already successful commit.
            committed = published and self._committed is not None and self._committed(request, signature)
            self._settle_import(plan, committed)
            raise
        else:
            self._finish_import()
        finally:
            self._importing = False

    @contextmanager
    def _commit(self, index, updates, *, transaction=None):
        # Stage all directories before swapping any of them, then publish a single index.
        for path in (*reversed(self.root.parents), self.root):
            try:
                _checked(path)
            except FileNotFoundError:
                path.mkdir(mode=0o700)
                _checked(path)
        with TemporaryDirectory(dir=self.root, prefix=".stage-") as tmp:
            stage = Path(tmp)
            for sid, files, _ in updates:
                for name, content in files.items():
                    target = stage / sid / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _durable_write(target, content.encode("utf-8"))
            payload = _dump(index).encode("utf-8")
            _need(len(payload) <= MAX_INDEX, "技能库索引过大。")
            _durable_write(stage / "registry", payload)
            if transaction is not None:
                with self._publish_import(stage, updates, *transaction, payload):
                    yield
                return
            backups = []
            with ExitStack() as undo:
                for sid, files, replace in updates:
                    folder, new = self.root / sid, stage / sid
                    if replace:
                        _checked(folder)
                        # A blocked rollback must survive automatic cleanup of the staging area.
                        backup = self.root / f".backup-{sid}-{uuid.uuid4().hex[:8]}"
                        _retry_move(folder.rename, backup)
                        backups.append(backup)
                        undo.callback(_retry_move, backup.rename, folder)
                    if files:
                        _retry_move(new.rename, folder)
                        undo.callback(_retry_move, folder.rename, new)
                _retry_move((stage / "registry").replace, self.registry)
                yield
                undo.pop_all()
            for backup in backups:
                shutil.rmtree(backup, ignore_errors=True)

    def import_bundles(self, items, *, enabled=True, request_id=None, request_fingerprint=None, rollback=None,
                       visibility=None):
        """Pass an outer ExitStack to hold the lock and backups until the card transaction commits."""
        _need(type(items) is list and 0 < len(items) <= 120 and all(type(d) is dict for d in items),
              "请选择 1 至 120 个技能包。")
        _need(type(enabled) is bool, "技能启用状态必须是布尔值。")
        with ExitStack() as local:
            stack = local if rollback is None else rollback
            stack.enter_context(_LOCK)
            index = self._index()
            signature = request_fingerprint or core_jobs.fingerprint(["importExternalLibrary", enabled, items])
            req = ""
            if request_id is not None:
                req = _text(request_id, 128, "请求编号", required=True)
                key = sha256(req.encode()).hexdigest()
                if key in index["requests"]:
                    return self._replay_import(index, req, signature, len(items))
            installed = {_slug(s["name"]): s for s in index["skills"].values()}
            saved, updates, seen = [], [], set()
            for i, item in enumerate(items):
                doc, refs, _ = self._external_bundle(item.get("markdown"), item.get("references", {}))
                slug = _slug(doc["name"])
                _need(slug not in seen, "同批技能重名，请只选择其中一个。")
                seen.add(slug)
                previous = installed.get(slug, {})
                expected = item.get("expectedRev", item.get("existingRev"))
                if "existingId" in item and item["existingId"] != previous.get("id", ""):
                    raise Conflict(_CHANGED)
                if previous:
                    _need(item.get("incomplete", False) is False, "技能包不完整，无法覆盖已装技能。")
                    if expected is None:
                        raise Conflict(_CHANGED)
                    _check_revision(previous, expected)
                elif expected is not None and (type(expected) is not int or expected != 0):
                    raise Conflict(_CHANGED)
                prev_annotated = self._annotated_skill(index, previous) if previous.get("id") in index["skills"] else previous
                bundle_vis = _bundle_visibility(doc, refs, visibility[i] if visibility is not None else ())
                skill, update = self._record(index, prev_annotated, doc, refs, enabled, "folder",
                                             visibility=bundle_vis)
                saved.append(skill)
                updates.append(update)
            index["stamp"] += 1
            if request_id is not None:
                index["requests"][key] = [signature, [s["id"] for s in saved], [s["rev"] for s in saved]]
            tx = (req, signature) if rollback is not None else None
            stack.enter_context(self._commit(index, updates, transaction=tx))
            return saved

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
                    self._contents(index, sid)
                    return dict(skill=index["skills"][sid])
            previous = {}
            if "id" in d or action in ("toggleSkill", "deleteSkill"):
                previous = self._summary(index, d.get("id"), d.get("expectedRev"))
            if action == "deleteSkill":
                sid = previous["id"]
                annotated = self._annotated_skill(index, previous)
                tomb_markers = _visibility_markers(annotated.get("provenanceTags"))
                index.setdefault("retiredProvenance", {})[sid] = tomb_markers
                del index["skills"][sid], index["digests"][sid]
                update, rev = (sid, {}, True), 0
            else:
                skill, update = self._prepare(index, action, d, previous)
                sid, rev = skill["id"], skill["rev"]
            index["stamp"] += 1
            if "requestId" in d:
                index["requests"][key] = [signature, sid, rev]
            with self._commit(index, [update]):
                return dict(skill=skill) if rev else dict(id=sid)
