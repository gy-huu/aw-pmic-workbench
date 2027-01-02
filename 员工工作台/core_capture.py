"""Turn selected Desk.detail results and uploaded specifications into draft fields.

Result capture stays pure. Document parsing uses in-memory data and an optional
isolated PDF reader. Callers recheck project, revision and live dependencies.
"""

import base64
from collections import Counter, OrderedDict
from copy import copy
import csv
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
import io
from itertools import zip_longest
import json
import lzma
import posixpath
import re
import subprocess
import sys
import threading
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib


_ID = re.compile(r"W-[0-9]{1,16}")
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_REVOKED = {"invalidate", "supersede", "revoke", "revokeAuthorization"}
_RESTRICTED = ("packet", "packetRoot", "packetBoundary", "collaborationScope", "packetSHA")
_HOLDS = (
    "open_findings",
    "openFindings",
    "pendingFixes",
    "summaryPaused",
    "mathPending",
    "needs_decision",
    "needsDecision",
    "unconfirmed",
    "riskPending",
    "unresolved",
    "unresolvedRisks",
    "decisionPending",
    "requiresDecision",
    "pendingDecision",
)
_REFRESH = ("supersededBy", "staleSource", "stale", "revoked", "staleReasons", "coreStale")
# Test the entire current result before slicing, so a selection cannot omit a
# decision gate, resurrect a rejected calculation, or isolate a bare secret.
_GATE = re.compile(
    r"保留以下待核销项|未决缺陷|带风险的汇总草稿|未决风险|尚有未决|差异未修复|复核未通过|复算未通过|"
    r"请你决定|需(?:要)?(?:人|人工|负责人)(?:决定|裁决|确认)|待(?:人|人工|负责人)(?:决定|裁决|确认)|"
    r"仍需(?:验证|复核|实测|决策)|待(?:裁决|决策)|(?:尚未|还未|未经)(?:确认|核准|证实|复核)|"
    r"待确认|未经确认|未确认|未核实|未经重新核验|尚未(?:完成)?(?:验证|核验|实测|复验|仿真)|"
    r"(?:未|待)(?:验证|实测|核验|复验)(?:[，。；：、\s]|$)|"
    r"\b(?:unverified|decision required|pending review|not (?:yet )?verified)\b",
    re.I,
)
_SECRET = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_|sk-)[a-z0-9_-]{8,}|"
    r"\bBearer\s+\S+|(?:https?|ssh)://[^/:\s@]+:[^/@\s]+@|"
    r"(?:password|passwd|secret|token|api[ _-]?key|authorization|cookie|密码|口令|令牌|私钥|凭据|密钥)"
    r"""["']?\s*[:=：]\s*\S|aw\.department\.(?:task|result)\.v[0-9]+""",
    re.I,
)


def _need(ok, reason):
    if not ok:
        raise ValueError(reason)


def _version(n):
    return type(n) is int and 0 < n < 2**53


def _digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def _flags(data):
    _need(
        not any(data.get(k) for k in _REFRESH)
        and data.get("validity") in (None, "delivered", "accepted", "valid"),
        "该交付的有效性未确认，或已失效、撤销或被替换。",
    )
    _need(
        not any(data.get(k) for k in _HOLDS) and data.get("confirmed", True) is True,
        "仍有未决事项、未确认内容或复算差异，请先完成修订和复核。",
    )
    _need(
        not data.get("collaborate")
        and not data.get("restricted")
        and not any(k in data and data[k] is not None for k in _RESTRICTED),
        "部门任务包或受限材料不能直接转入项目知识库。",
    )


def _checks(results):
    """A previously failed row must reappear with the same label and unit."""
    missing = Counter()
    for event in results:
        rows = event.get("checks", [])
        _need(type(rows) is list and all(type(row) is dict for row in rows), "复算记录格式异常。")
        failed, passed = Counter(), Counter()
        for row in rows:
            key = (row.get("label", ""), row.get("unit", ""))
            _need(all(type(s) is str for s in key), "复算行标识异常。")
            if row.get("status") == "pass" and not row.get("formatError"):
                passed[key] += 1
            else:
                failed[None if row.get("formatError") else key] += 1
        if passed:
            missing.pop(None, None)  # A valid replacement table repairs an earlier format error.
        missing = (missing - passed) | failed
    _need(not missing, "存在未修复或被省略的复算差异，请先补交同一指标的正确结果。")


def _selected(task, version):
    _need(
        type(task) is dict and type(task.get("id")) is str and _ID.fullmatch(task["id"]),
        "请选择一张有效的工作卡。",
    )
    _need(task.get("state") in ("done", "approved"), "只可摘取已交付或已接收的当前成果。")
    _flags(task)
    phase = task.get("phase", "manual")
    _need(phase in ("manual", "work", "summary"), "拆解、复核和其他中间状态不能作为经验结论。")
    if task.get("coreRun") or task.get("coreFlow") or task.get("coreProject"):
        flow = task.get("coreFlow")
        final = (phase == "summary" and flow in (None, "technical", "design", "distill")) or (
            phase == "manual" and flow == "distill"
        )
        _need(task.get("worker") == "knowledge" and final, "核心流程仅可摘取知识岗位的最终交付。")
    if "checks" in task:
        _checks([task])
    history = task.get("history")
    _need(type(history) is list and history, "未找到成果历史。")
    results = []
    approved = False
    hold = False
    assigned = bound = None
    for event in history:
        _need(type(event) is dict and type(event.get("kind")) is str, "工作卡事件格式异常。")
        kind = event["kind"]
        _need(kind not in _REVOKED, "工作卡已失效或授权已撤销。")
        _need(kind != "authorize" and "packetSHA" not in event, "受限部门交付不可直接沉淀。")
        if kind == "assign":
            assigned = event.get("source_versions")
        elif kind == "result":
            bound = assigned
            n = event.get("version")
            _need(
                _version(n) and (not results or n == results[-1]["version"] + 1),
                "成果版本缺失、重复或不连续。",
            )
            results.append(event)
            approved = hold = False
        elif kind == "approve":
            approved = bool(
                results and _version(event.get("version")) and event["version"] == results[-1]["version"]
            )
        elif kind in ("feedback", "retry", "continueSummary", "pauseSummary", "summaryPaused"):
            hold = True
    _need(results and not hold, "未找到可用的最新交付，请先完成修订或复核。")
    event = results[-1]
    n = event["version"]
    for requested in (version, task.get("resultVersion")):
        _need(
            requested is None or (_version(requested) and requested == n),
            "仅可选择当前最新成果版，请刷新后重选。",
        )
    _need(task["state"] != "approved" or approved, "缺少当前成果版的接收记录。")
    if phase == "summary" and "reviewedVersions" in task:
        reviewed = task["reviewedVersions"]
        deps = task.get("deps", [])
        _need(
            type(reviewed) is dict
            and type(deps) is list
            and len(deps) == len(reviewed)
            and all(type(k) is str and _version(reviewed.get(k)) for k in deps)
            and (bound is None or bound == reviewed),
            "汇总引用与复核版本不一致。",
        )
    _flags(event)
    _checks(results)
    raw = event.get("text")
    _need(type(raw) is str and raw.strip() and not _BAD.search(raw), "交付正文为空或含无效字符。")
    normalized = unicodedata.normalize("NFKC", raw).translate(
        dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"))
    )
    _need(not _SECRET.search(normalized), "正文中含疑似凭据或任务包，需先提供脱敏版本。")
    gates = re.sub(
        r"(?:无|没有|不存在|无需)(?:未决(?:风险|缺陷)|保留以下待核销项)|"
        r"(?:无|不)需(?:要)?(?:人|人工|负责人)(?:决定|裁决|确认)",
        "",
        normalized,
    )
    _need(not _GATE.search(gates), "原文仍有待决定或未经核实的内容，请先完成核验。")
    for field in ("sha256", "resultSHA"):
        if field in event:
            _need(event[field] == _digest(raw), "成果原文与该版指纹不符。")
    return n, raw


# A heading can be inline, on its own line or formatted with Markdown emphasis.
_LABELS = {
    "结论": "结论 核心结论 主要结论 关键结论 结论摘要 经验 经验总结 经验教训 发现 观察 关键发现 结论与依据 conclusion findings",
    "适用条件": "条件 前提 适用条件 边界条件 前提条件 适用前提 适用范围 适用边界 适用场景 限制条件 依据版本 约束 限制 假设 边界 scope conditions assumptions",
    "反例": "反例 可能反例 反证 例外 失败条件 失效条件 失效边界 不适用 不适用场景 风险边界 失效场景 反例与边界 counterexample exceptions",
    "验证方法": "验证方法 验证方式 验证步骤 验证办法 验证方案 验证 核验 核验方法 复验 复验方法 复验步骤 待复验项 复查方法 复现步骤 复核方法 复算方法 验收方法 如何验证 verification validation",
    "": "建议下一步 下一步 待证内容 待测假设 待决定项 任务目标 原始目标 目标 用户输入 原始委派 原始输入 工作目标 输入材料 任务包 附件 附件原文 原始附件 运行日志 日志 执行回执 工具调用 凭证 任务背景",
}
_KIND = {word.casefold(): label for label, words in _LABELS.items() for word in words.split()}
_MARK = re.compile(
    r"(?:^|(?<=[。！？；;\s]))(?:[#>*+\-]{1,6}\s*|\d{1,3}[.、)]\s*){0,2}"
    r"(?:\*\*|__)?(?P<bracket>【)?(?P<word>"
    + "|".join(sorted(_KIND, key=len, reverse=True))
    + r")(?(bracket)】)(?:\*\*|__)?[ \t]*(?:[:：][ \t]*(?:\*\*|__)?|$|(?(bracket)(?=\S)|(?!)))",
    re.I,
)
_LIVE = re.compile(
    r"^(?:[-*#>\s0-9.、]*)(?:当前|目前|现在|本次|本轮|任务|模型|服务|作业|状态|进度|运行状态)*"
    r"[ ：:，,]*(?:正在|运行中|执行中|排队中|等待中|处理中|已启动|已派发|已连接|已断开|"
    r"待执行|待处理|未执行|未运行|待实测|未实测|未验证|待验证|未仿真|未完成|待核验|"
    r"已完成(?:执行|计算|运行|交付)|已结束|已停止|待审批|未启动|已提交|"
    r"进度[:：]|\d{1,3}%|running\b|pending\b|queued\b)",
    re.I,
)
_RUNTIME = re.compile(
    r"(?:当前|目前|现正|正在|仍在|尚在|作业|任务|进程|服务|仿真|系统|模型|队列|本台)"
    r"(?:仍|已|正|正在|处于|尚未|在)?(?:排队|处理中|执行中|运行|启动中|忙碌|等待|连接中|重试中|执行任务)"
)
_NEGATION = re.compile(
    r"(?:不能|不应|不可|没有|未|不|禁止|不允许|并非|不建议|不得|严禁|未能|并不|尚未)\s*$"
)
_BUDGET = 1000


def _fragments(raw, left, right):
    """Yield only literal spans inside the selection. Leaders outside it give context only."""
    section, fenced = "原文摘录", None
    for line in re.finditer(r"[^\r\n]+", raw):
        if line.start() >= right:
            break
        value = line.group()
        stripped = value.lstrip()
        if stripped.startswith(("~~~", chr(96) * 3)):
            marker = stripped[:3]
            if fenced is None:
                fenced = marker
            elif fenced == marker:
                fenced = None
            continue
        if fenced:
            continue
        marks = list(_MARK.finditer(value))
        if not marks and stripped.startswith("#"):
            section = "原文摘录" if section else ""
        cursor = 0
        for mark in [*marks, None]:
            end = mark.start() if mark else len(value)
            if section and end > cursor:
                start = line.start() + cursor
                stop = line.start() + end
                content = raw[max(start, left) : min(stop, right)].strip()
                if (
                    content
                    and not _LIVE.match(value[cursor:end])
                    and not _LIVE.match(content)
                    and not _RUNTIME.search(value[cursor:end])
                ):
                    # Mid-sentence slices cannot inherit a stronger heading from the full result.
                    boundary = "。！？；;.!?"
                    prefix = raw[start:left].rstrip()
                    cut_left = prefix and prefix[-1] not in boundary
                    cut_right = raw[right:stop].strip() and content[-1] not in boundary
                    yield ("原文摘录" if cut_left or cut_right else section), content
            if mark:
                # re.I also matches dotted and dotless Turkish forms of ASCII i.
                word = mark["word"].casefold().replace("i\u0307", "i").replace("ı", "i")
                section = _KIND.get(word, "原文摘录")
                cursor = mark.end()


def _condense(raw, start, end):
    """Keep first distinct spans in source order per category, with explicit omissions."""
    sections = {key: [] for key in ("结论", "适用条件", "反例", "验证方法", "原文摘录")}
    remaining = dict.fromkeys(sections, _BUDGET)
    partial = set()
    for label, literal in _fragments(raw, start, end):
        if label in partial or literal in sections[label]:
            continue
        available = remaining[label]
        if len(literal) > available:
            partial.add(label)
            # Never present a clipped, unpunctuated fragment as a whole conclusion.
            ends = list(re.finditer(r"[。！？]|[.!?](?=\s)", literal[: max(available, 0)]))
            if not ends:
                if not sections[label] and not sections["原文摘录"]:
                    sections["原文摘录"].append(literal[:_BUDGET])
                    partial.add("原文摘录")
                continue
            literal = literal[: ends[-1].end()]
        sections[label].append(literal)
        remaining[label] -= len(literal) + 1

    found = [name for name, items in sections.items() if items]
    _need(found, "选区没有可摘取的成果文字，请选取结论、条件、反例或验证方法。")
    blocks = []
    for label in found:
        content = "\n".join(sections[label])
        if label in partial:
            content += "\n（仅摘录部分原文，请回查完整限定条件。）"
        blocks.append("【" + label + "】\n" + content)
    first = sections[found[0]][0]
    headline = re.split(r"(?<=[。！？])", first, maxsplit=1)[0]
    if len(headline) > 76:
        headline = "交付原文摘录（请核对完整限定条件）"
    scope = "\n".join(sections["适用条件"])
    if "适用条件" in partial:
        scope += "\n（适用条件有省略，须核对原文。）"
    return {
        "title": headline,
        "body": "\n\n".join(blocks),
        "kind": "lesson",
        "scope": scope or "选区未明确列出适用条件，复用前须回查原交付。",
        "tags": ["AI 交付摘录", *found],
    }


def extract_candidate(task, *, version=None, excerpt=None):
    """Extract fields for CoreStore.candidate; reject invalid or restricted input with ValueError.

    version refers to the last result's version, never the work card revision.
    Hash unedited UTF-8, including whitespace and CRLF. An omitted/empty excerpt
    selects all. For a repeated literal the locator records its first match.
    """
    n, raw = _selected(task, version)
    _need(excerpt is None or type(excerpt) is str, "原文片段必须是文字。")
    selected = raw if excerpt is None or excerpt == "" else excerpt
    _need(selected.strip(), "请选取非空的原文片段。")
    start = raw.find(selected)
    _need(start >= 0, "片段须逐字匹配最新成果，包括空格与换行。")
    end = start + len(selected)
    _need(
        not _NEGATION.search(raw[max(0, start - 12) : start].split("\n")[-1]),
        "片段可能缺少原文否定词，请扩大选区。",
    )
    result = _condense(raw, start, end)
    whole = _digest(raw)
    part = whole if selected == raw else _digest(selected)
    locator = "全文" if selected == raw else f"原文第 {start + 1}–{end} 字符（首次匹配）"
    ident = task["id"]
    result["source"] = (
        f"工作卡 {ident} · 成果 V{n} · {locator}\n"
        f"完整结果 SHA-256 {whole}\n片段 SHA-256 {part}\n"
        "摘录仅供复核。验证方法包含待复验项，不代表已经执行、实测或签核。"
    )
    result["sourceKey"] = f"job|{ident}|{n}|{whole}|{part}"
    return result


MAX_SPEC_BYTES = 8 * 1024 * 1024
SUPPORTED_SPEC_EXTS = (".docx", ".pdf", ".xlsx", ".csv", ".md", ".txt", ".json")
_SPEC_CHARS = 24000
_EXPANDED_BYTES = 24 * 1024 * 1024
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))


def _spec_bytes(content):
    if isinstance(content, str):
        encoded = re.sub(r"^data:[^,]*;base64,", "", content.strip(), count=1, flags=re.I)
        encoded = re.sub(r"\s+", "", encoded)
        _need(len(encoded) <= 4 * ((MAX_SPEC_BYTES + 2) // 3), "文档大小不能超过 8 MiB。")
        try:
            content = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("文档的 Base64 编码无效，请重新上传。") from None
    _need(isinstance(content, bytes) and content, "文档内容为空或格式无效，请重新上传。")
    _need(len(content) <= MAX_SPEC_BYTES, "文档大小不能超过 8 MiB。")
    return content


def check_spec_text(text, field="文档内容"):
    """Reject unsafe input and composed drafts without echoing their contents."""
    _need(isinstance(text, str), f"{field}必须为文本。")
    label = "文档" if field == "文档内容" else field
    _need(not _BAD.search(text), f"{label}含无效控制字符，请清理后重新上传。")
    normalized = unicodedata.normalize("NFKC", text).translate(_INVISIBLE)
    # Keep whitespace for "Bearer <value>", then check tokens split by a
    # paragraph break or an inserted table separator, e.g. "pass | word=x".
    joined = normalized.replace(" | ", "").replace("\r", "").replace("\n", "")
    secret = _SECRET.search(normalized) or (joined != normalized and _SECRET.search(joined))
    # A missing glyph can also split a credential. Keep the original checks above.
    if not secret and "\ufffd" in normalized:
        secret = _SECRET.search(normalized.replace("\ufffd", "")) or (
            joined != normalized and _SECRET.search(joined.replace("\ufffd", ""))
        )
    _need(not secret, f"{label}含疑似密钥、口令或受限凭据，请先脱敏后再上传。")


class _SpecText:
    """Bound the preview and its source blocks together. Check even omitted text."""

    def __init__(self):
        self.blocks = []
        self.warnings = []
        self.truncated = False
        self.remaining = _SPEC_CHARS

    def truncate(self, reason):
        self.truncated = True
        if reason not in self.warnings:
            self.warnings.append(reason)

    def row(self, loc, cells):
        if any(cells):
            self.add(loc, "table_row", " | ".join(cells), cells=cells)

    def add(self, loc, kind, text, *, cells=None):
        check_spec_text(text)
        text = text.strip()
        if not text:
            return
        overhead = len(loc) + 1 + bool(self.blocks)
        space = self.remaining - overhead
        if len(text) > space:
            self.truncate("提取文本超过 24000 字，已截断，请核对原件中省略的内容。")
            if space < 2:
                self.remaining = 0
                return
            text = text[:space - 1] + "…"
            if cells is not None:
                # Match the displayed prefix, including a stripped leading separator space.
                room = space - 1 + (not cells[0])
                clipped = []
                for cell in cells:
                    clipped.append(cell[:room])
                    room -= len(cell) + len(" | ")
                    if room < 0:
                        break
                clipped[-1] += "…"
                cells = clipped
        block = dict(loc=loc, kind=kind, text=text)
        if cells is not None:
            block["cells"] = cells
        self.blocks.append(block)
        self.remaining -= overhead + len(text)

    def result(self, page_count=0):
        text = "\n".join(f"{b['loc']} {b['text']}" for b in self.blocks)
        return dict(pageCount=page_count, blocks=self.blocks, text=text,
                    truncated=self.truncated, warnings=self.warnings)


def _plain_spec_text(raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError:
            raise ValueError("文档编码无法识别，请使用 UTF-8 或 GB18030。") from None
    check_spec_text(text)
    return text


def _plain_spec(raw, ext):
    text = _plain_spec_text(raw)
    out = _SpecText()
    lines = io.StringIO(text, newline=None)
    if ext == ".csv":
        try:
            for n, row in enumerate(csv.reader(lines), 1):
                out.row(f"[CSV·行{n}]", [cell.strip() for cell in row])
        except csv.Error:
            raise ValueError("CSV 行或字段过长或格式无效，请检查原表。") from None
    else:
        for n, line in enumerate(lines, 1):
            heading = re.match(r"^\s*#{1,6}\s+\S", line)
            out.add(f"[行{n}]", "heading" if heading else "paragraph", line)
            if out.truncated:  # Full raw text was checked above.
                break
    return out.result()


def _office_spec(raw, ext):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            _need(len(entries) <= 256, "文档 ZIP 条目超过 256 个，请精简后上传。")
            _need(sum(e.file_size for e in entries) <= _EXPANDED_BYTES, "文档解压大小超过 24 MiB。")
            parts = {}
            remaining = _EXPANDED_BYTES
            for entry in entries:
                name = entry.filename.replace("\\", "/")
                _need(name.rsplit("/", 1)[-1].lower() != "vbaproject.bin", "文档含宏，请移除宏后上传。")
                _need(not entry.flag_bits & 1, "文档已加密，请解除保护后上传。")
                xml = bytearray() if name.lower().endswith((".xml", ".rels")) else None
                # ZipExtFile normally stops at the advertised size, even if a
                # forged header hides part of the stream. Read to our own cap.
                bounded = copy(entry)
                bounded.file_size = remaining + 1
                actual = 0
                # zipfile's BZIP2/LZMA readers may buffer more than requested.
                chunk_size = 4096 if entry.compress_type in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA) else 65536
                with archive.open(bounded) as stream:
                    while chunk := stream.read(min(chunk_size, remaining + 1)):
                        actual += len(chunk)
                        remaining -= len(chunk)
                        _need(remaining >= 0, "文档解压大小超过 24 MiB。")
                        if xml is not None:
                            xml.extend(chunk)
                _need(actual == entry.file_size, "文档 ZIP 条目解压大小不符，请重新导出。")
                if xml is not None:
                    # Include UTF-16/32 declarations in the DTD/entity check.
                    _need(not re.search(br"<!\s*(?:DOCTYPE|ENTITY)", xml.replace(b"\0", b""), re.I),
                          "文档 XML 含不安全的 DOCTYPE 或 ENTITY 声明，请清理后上传。")
                    _need(name not in parts, "文档 XML 条目重复，请重新导出。")
                    parts[name] = xml
            if ext == ".docx":
                media = any(e.filename.startswith("word/media/") and not e.is_dir() for e in entries)
                return _word_spec(ET.fromstring(parts["word/document.xml"]), media)
            return _sheet_spec(parts)
    except (zipfile.BadZipFile, ET.ParseError, LookupError, RuntimeError,
            EOFError, OSError, zlib.error, lzma.LZMAError, UnicodeError):
        raise ValueError("无法读取文档的 ZIP 或 XML 结构，请核对格式并重新导出。") from None


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _word_hidden(node):
    if _local(node.tag) == "moveFrom":
        return True
    if _local(node.tag) == "r":
        for vanish in node.iterfind("{*}rPr/{*}vanish"):
            value = next((v for k, v in vanish.items() if _local(k) == "val"), "")
            if value.lower() not in ("0", "false"):
                return True
    return False


def _word_text(node, hidden):
    pieces = []
    stack = [node]
    while stack:
        child = stack.pop()
        tag = _local(child.tag)
        if child in hidden or tag in ("del", "drawing", "pict"):
            continue
        if tag == "t":
            pieces.append(child.text or "")
        elif tag in ("br", "cr", "tab"):
            pieces.append("\t" if tag == "tab" else "\n")
        else:
            if tag == "p" and pieces:
                pieces.append(" ")
            stack.extend(reversed(child))
    return "".join(pieces).strip()


def _word_grid(node, path, minimum):
    prop = node.find(path)
    if prop is None:
        return minimum
    value = next((v for k, v in prop.items() if _local(k) == "val"), "")
    try:
        return min(32, max(minimum, int(value)))
    except ValueError:
        return minimum


def _word_children(parent, kinds):
    """Unwrap visible Word containers without descending into nested tables or control properties."""
    for child in parent:
        tag = _local(child.tag)
        if tag in kinds:
            yield child
        elif tag == "sdt":
            for content in child.iterfind("{*}sdtContent"):
                yield from _word_children(content, kinds)
        elif tag in ("sdtContent", "customXml", "smartTag", "ins", "moveTo"):
            yield from _word_children(child, kinds)


def _word_blocks(parent):
    return _word_children(parent, ("p", "tbl"))


def _word_rows(tbl):
    return _word_children(tbl, ("tr",))


def _word_cells(tr):
    return _word_children(tr, ("tc",))


def _word_spec(root, media):
    body = root.find("{*}body")
    _need(body is not None, "Word 文档缺少正文，请检查原件。")
    out = _SpecText()
    tags = {_local(node.tag) for node in root.iter()}
    hidden = {node for node in body.iter() if _word_hidden(node)}
    if hidden:
        out.warnings.append("文档含隐藏文字或移动修订旧稿，已默认跳过隐藏内容，请人工核对原件。")
    if tags & {"ins", "del", "moveTo"}:
        out.warnings.append("文档含 Word 修订痕迹，已仅提取当前可见正文，请核对是否为定稿版本。")
    if media or tags & {"drawing", "imagedata"}:
        out.warnings.append("文档含内嵌图片或图表，图中曲线与参数无法自动读取，请人工补核。")
    paragraph = table = 0
    merge_budget = _EXPANDED_BYTES
    for child in _word_blocks(body):
        if _local(child.tag) == "p":
            paragraph += 1
            heading = any(
                (_local(prop.tag) == "pStyle" and re.match(r"Heading|标题", value, re.I))
                or (_local(prop.tag) == "outlineLvl" and re.fullmatch("[0-8]", value))
                for prop in child.findall("{*}pPr/*")
                for key, value in prop.items() if _local(key) == "val"
            )
            out.add(f"[段落 {paragraph}]", "heading" if heading else "paragraph", _word_text(child, hidden))
        elif _local(child.tag) == "tbl":
            table += 1
            anchor = ""
            for n, row in enumerate(_word_rows(child), 1):
                cells = [""] * _word_grid(row, "{*}trPr/{*}gridBefore", 0)
                merge = None
                for cell in _word_cells(row):
                    if not cells:
                        prop = cell.find("{*}tcPr/{*}vMerge")
                        if prop is not None:
                            merge = next((v for k, v in prop.items() if _local(k) == "val"), "continue")
                    cells.append(_word_text(cell, hidden))
                    span = _word_grid(cell, "{*}tcPr/{*}gridSpan", 1)
                    cells.extend([""] * (span - 1))
                if merge != "continue":
                    anchor = cells[0] if merge == "restart" else ""
                elif anchor and not cells[0] and any(cells):
                    merge_budget -= len(anchor)
                    _need(merge_budget >= 0, "Word 合并单元格展开内容超限，请拆分文档。")
                    cells[0] = anchor
                out.row(f"[表{table}·行{n}]", cells)
    return out.result()


def _sheet_paths(parts, warnings):
    files = sorted((p for p in parts if re.fullmatch(r"xl/worksheets/sheet[^/]*\.xml", p)),
                   key=lambda p: (len(p), p))
    _need(files, "Excel 文档未找到工作表，请检查原件。")
    workbook = ET.fromstring(parts.get("xl/workbook.xml", b"<workbook/>"))
    rels = ET.fromstring(parts.get("xl/_rels/workbook.xml.rels", b"<Relationships/>"))
    paths = {rel.get("Id"): posixpath.normpath(posixpath.join("xl", rel.get("Target", ""))).lstrip("/")
             for rel in rels if rel.get("Id") and rel.get("TargetMode") != "External"}
    sheets = workbook.findall("{*}sheets/{*}sheet")
    if not sheets:
        return [(posixpath.basename(p)[:-4], p) for p in files]
    result = []
    hidden = False
    for i, sheet in enumerate(sheets):
        if sheet.get("state") in ("hidden", "veryHidden"):
            hidden = True
            continue
        rid = next((v for k, v in sheet.items() if _local(k) == "id"), None)
        path = paths.get(rid) if paths else (files[i] if i < len(files) else None)
        if path in files:
            result.append((sheet.get("name") or posixpath.basename(path)[:-4], path))
    if hidden:
        warnings.append("表格含隐藏工作表，已默认跳过，请人工核对原件。")
    _need(result, "无法匹配可见的 Excel 工作表，请检查原件。")
    return result


def _rich_text(node):
    return "".join(t.text or "" for t in node.findall("{*}t") + node.findall("{*}r/{*}t"))


def _sheet_column(letters):
    col = 0
    for letter in letters:
        col = col * 26 + ord(letter) - 64
    return col


def _percent_styles(parts):
    styles = ET.fromstring(parts.get("xl/styles.xml", b"<styleSheet/>"))
    formats = {"9", "10"}  # Built-in 0% and 0.00%.
    for fmt in styles.iterfind("{*}numFmts/{*}numFmt"):
        # Quotes, escapes, padding and fill directives display literal characters.
        code = re.sub(r'"[^"]*"|[\\_*].', "", fmt.get("formatCode", ""))
        # Positive, negative and zero sections must agree. The fourth is for text.
        if fmt.get("numFmtId") and all("%" in section for section in code.split(";", 3)[:3]):
            formats.add(fmt.get("numFmtId"))
    return {str(i) for i, xf in enumerate(styles.iterfind("{*}cellXfs/{*}xf"))
            if xf.get("numFmtId") in formats and xf.get("applyNumberFormat", "").lower() not in ("0", "false")}


def _sheet_percent(value):
    # Bound decimal expansion before fixed-point formatting, including scientific notation.
    error = "Excel 百分比数值超出范围，请检查原件。"
    _need(len(value) <= 64, error)
    try:
        number = Decimal(value.replace("−", "-"))
    except InvalidOperation:
        raise ValueError(error) from None
    _need(abs(number.adjusted()) <= 324, error)
    with localcontext() as ctx:
        ctx.prec = len(value) + 2
        text = format(number * Decimal(100), "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) + "%"


def _sheet_spec(parts):
    out = _SpecText()
    percent_styles = _percent_styles(parts)
    shared = ET.fromstring(parts.get("xl/sharedStrings.xml", b"<sst/>"))
    strings = [_rich_text(si) for si in shared.findall("{*}si")]
    sheets = _sheet_paths(parts, out.warnings)
    if len(sheets) > 12:
        out.truncate("工作表超过 12 张，已截断，请人工核对其余工作表。")
    formula = hidden_rows = skipped_columns = False
    locations = Counter()
    available = _EXPANDED_BYTES
    for title, path in sheets[:12]:
        sheet_loc = " ".join(title.split()) or posixpath.basename(path)[:-4]
        for name in (title, sheet_loc):
            check_spec_text(name)
            _need(len(name) <= 255 and not re.search(r"[\r\n\[\]]", name), "Excel 工作表名称无效。")
        sheet_loc = sheet_loc[:120]
        root = ET.fromstring(parts[path])
        hidden_columns = set()
        for column in root.iterfind("{*}cols/{*}col"):
            if column.get("hidden", "").strip().lower() in ("1", "true"):
                bounds = [column.get(key, "").strip() for key in ("min", "max")]
                _need(all(re.fullmatch(r"[0-9]{1,10}", b) for b in bounds), "Excel 隐藏列范围无效，请检查原件。")
                first, last = map(int, bounds)
                _need(1 <= first <= last, "Excel 隐藏列范围无效，请检查原件。")
                hidden_columns.update(range(first, min(last, 32) + 1))
        if hidden_columns:
            # Never fill visible cells from a merged range's hidden anchor.
            for merge in root.iterfind("{*}mergeCells/{*}mergeCell"):
                match = re.fullmatch(r"([A-Z]{1,3})\d+:([A-Z]{1,3})\d+", merge.get("ref", "").upper())
                if match:
                    first, last = sorted(map(_sheet_column, match.groups()))
                    hidden = sum(first <= col <= last for col in hidden_columns)
                    if 0 < hidden < last - first + 1:
                        out.warnings.append(f"{title} 含跨隐藏列的合并单元格，已跳过隐藏列锚点内容，请人工核对列对齐")
                        break
        # Index only vertical ranges in column A, without expanding arbitrary row spans.
        merges = {}
        if 1 not in hidden_columns:
            for merge in root.iterfind("{*}mergeCells/{*}mergeCell"):
                match = re.fullmatch(r"A([1-9]\d{0,2}):A([1-9]\d{0,6})", merge.get("ref", ""), re.I)
                if match:
                    merges[int(match[1])] = int(match[2])
        anchor = ""
        start = end = 0
        for i, row in enumerate(root.iterfind("{*}sheetData/{*}row"), 1):
            if row.get("hidden", "").lower() in ("1", "true"):
                hidden_rows = True
                continue
            number = row.get("r", str(i))
            _need(re.fullmatch(r"[1-9]\d{0,6}", number), "Excel 行号无效，请检查原件。")
            if i > 400 or int(number) > 400:
                out.truncate("每表最多提取前 400 行，已截断，请核对原表。")
                break
            cells = [""] * 32
            col = width = 0
            for cell in row.iterfind("{*}c"):
                ref = cell.get("r")
                if ref:
                    match = re.fullmatch(r"([A-Z]{1,3})\d+", ref.upper())
                    _need(match, "Excel 单元格定位无效，请检查原件。")
                    col = _sheet_column(match[1])
                else:
                    col += 1
                if col > 32:
                    out.truncate("每表最多提取前 32 列，已截断，请核对原表。")
                    continue
                value = cell.findtext("{*}v", "").strip()
                if cell.get("t") == "s" and value:
                    _need(re.fullmatch(r"\d{1,8}", value) and int(value) < len(strings),
                          "Excel 共享字符串索引无效。")
                    value = strings[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = "".join(_rich_text(x) for x in cell.findall("{*}is"))
                elif (cell.get("t", "n") == "n" and cell.get("s", "0") in percent_styles
                      and _NUMBER.fullmatch(value)):
                    value = _sheet_percent(value)
                # Reusing one very large shared string must not amplify the ZIP budget.
                available -= len(value)
                _need(available >= 0, "Excel 单元格展开内容超限，请拆分文档。")
                has_formula = cell.find("{*}f") is not None
                if not value.strip() and not has_formula:
                    continue
                width = max(width, col)
                if col in hidden_columns:
                    skipped_columns = True
                    continue
                if has_formula:
                    formula = True
                    value += " [公式待核]"
                cells[col - 1] = value.strip()
            row_num = int(number)
            if row_num in merges:
                start, end, anchor = row_num, merges[row_num], cells[0]
            elif start < row_num <= end and anchor and not cells[0] and any(cells):
                available -= len(anchor)
                _need(available >= 0, "Excel 单元格展开内容超限，请拆分文档。")
                cells[0] = anchor
            if any(cells):
                locations[sheet_loc, number] += 1
                count = locations[sheet_loc, number]
                suffix = f"#{count}" if count > 1 else ""
                out.row(f"[{sheet_loc}·行{number}{suffix}]", cells[:width])
    if hidden_rows:
        out.warnings.append("表格含隐藏行，已默认跳过，请人工核对原件。")
    if skipped_columns:
        out.warnings.append("已跳过 Excel 隐藏列中的非空单元格，保留空列占位，请人工核对原件。")
    if formula:
        out.warnings.append("表格含公式单元格，已按缓存值读取并标注[公式待核]，请人工核对计算结果。")
    return out.result()


# Keep optional readers and their dependencies out of the workbench process.
# Only raw bytes go into this fixed program. No document path or shell is used.
_PDF_READER = r"""
import sys
sys.dont_write_bytecode = True
import io, json
raw = sys.stdin.buffer.read()
for reader in ("pypdf", "fitz", "pdfplumber"):
    try:
        if reader == "pypdf":
            import pypdf
            pages = pypdf.PdfReader(io.BytesIO(raw)).pages
        elif reader == "fitz":
            import fitz
            pages = fitz.open(stream=raw, filetype="pdf")
        else:
            import pdfplumber
            pages = pdfplumber.open(io.BytesIO(raw)).pages
        count = len(pages)
        values = []
        size = 0
        for i in range(min(count, 80)):
            page = pages[i]
            text = (page.get_text() if reader == "fitz" else page.extract_text()) or ""
            size += len(text)
            if size > 24 * 1024 * 1024:
                raise ValueError()
            values.append(text)
        if any(t.strip() for t in values):
            sys.stdout.buffer.write(json.dumps([count, values], ensure_ascii=False).encode("utf-8"))
            break
    except Exception:
        continue
"""


def _check_pdf(raw):
    _need(not re.search(rb"/Encrypt(?![A-Za-z0-9])", raw),
          "PDF 已加密或受密码保护，请解除保护或导出未加密副本后上传。")


# Subset fonts without a Unicode map can expose glyph IDs as C0 or DEL.
_PDF_GLYPH_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PDF_PAGE_CACHE = OrderedDict()
_PDF_PAGE_LOCK = threading.Lock()


def _cached_pdf_pages(parsed):
    if parsed.get("ext") != ".pdf":
        return ()
    with _PDF_PAGE_LOCK:
        return _PDF_PAGE_CACHE.get(parsed.get("sha256"), ())


def _pdf_result(pages, page_count, *, undecoded=False, raw=None):
    out = _SpecText()
    pages = [_PDF_GLYPH_CTRL.sub("\ufffd", text) for text in pages[:80]]
    if undecoded:
        out.warnings.append("PDF 含未解码过滤流或内嵌图像，部分内容需人工核对原件。")
    if any("\ufffd" in text for text in pages):
        out.warnings.append("PDF 文字含编码替换符，部分文字可能残缺，请人工核对原件。")
    if page_count > 80:
        out.truncate("PDF 超过 80 页，已截断至前 80 页，请人工核对后续页面。")
    for page, text in enumerate(pages, 1):
        check_spec_text(text)
        if not text.strip():
            out.warnings.append(f"第 {page} 页未检出可选中文本（可能为扫描件或纯图页），请人工核对原件。")
        for n, line in enumerate(io.StringIO(text, newline=None), 1):
            out.add(f"[p.{page} 行{n}]", "paragraph", line)
            if out.remaining == 0 and out.truncated:
                break
    _need(out.blocks, "未从 PDF 检出可提取文字（可能为纯扫描图像），请人工核对或使用带文字层的文档。")
    # Publish only after every page has passed validation, even beyond the preview.
    if raw is not None:
        check_spec_text("\n".join(b["text"] for b in out.blocks))
        check_spec_text("\n".join(p.strip() for p in pages if p.strip()))
        digest = sha256(raw).hexdigest()
        with _PDF_PAGE_LOCK:
            _PDF_PAGE_CACHE[digest] = tuple(pages)
            _PDF_PAGE_CACHE.move_to_end(digest)
            if len(_PDF_PAGE_CACHE) > 32:
                _PDF_PAGE_CACHE.popitem(last=False)
    return out.result(page_count)


# This fallback reads text-showing operators only. It never executes PDF
# actions, renders images, opens attachments or accesses external resources.
_PDF_LIMIT_ERROR = "PDF 流解压或展开大小超限（单流 8 MiB，合计 24 MiB），请拆分文档。"
_PDF_REF = rb"(\d{1,10})\s+\d{1,5}\s+R\b"
_PDF_OBJECT = re.compile(rb"(?<!\w)(?:(\d{1,10})\s+\d{1,5}\s+obj\b|endobj\b|stream[ \t]*(?:\r\n?|\n))")


def _pdf_objects(raw):
    """Scan forward, skipping the stream payload before looking for the next object."""
    objects, streams = {}, {}
    undecoded = False
    pos = total = 0
    obj = None
    while match := _PDF_OBJECT.search(raw, pos):
        header = raw[pos:match.start()]
        pos = match.end()
        if match[1]:
            obj = int(match[1])
            continue
        if obj is not None:
            objects[obj] = header
            streams.pop(obj, None)
        if match[0] != b"endobj":
            # A declared direct length avoids mistaking bytes inside a stream for its end.
            length = re.search(rb"/Length\s+(\d{1,10})\b(?!\s+\d+\s+R)", header)
            stop = pos + int(length[1]) if length else pos
            if length and re.match(rb"\s*endstream\b", raw[stop:stop + 16]):
                end = raw.find(b"endstream", stop)
            else:
                end = raw.find(b"endstream", pos)
                _need(end >= 0, "PDF 流不完整，请重新导出文档。")
                stop = end
            start, pos = pos, end + len(b"endstream")
            # Skip binary payloads before spending the expansion budget on text and CMaps.
            is_image = bool(re.search(rb"/Subtype\s*/Image\b", header))
            is_non_text = bool(re.search(
                rb"/Type\s*/(?:Metadata|EmbeddedFile|ObjStm|XRef)\b|/Length1\b|"
                rb"/Subtype\s*/(?:Type1C|CIDFontType0C|OpenType)\b", header
            ))
            if is_image:
                undecoded = True
            elif not is_non_text:
                data = raw[start:stop]
                limit = min(MAX_SPEC_BYTES, _EXPANDED_BYTES - total)
                if re.search(rb"/Filter\s*(?:/(?:FlateDecode|Fl)\b|\[\s*/(?:FlateDecode|Fl)\s*\])", header):
                    try:
                        decoder = zlib.decompressobj()
                        data = decoder.decompress(data, limit + 1)
                        _need(len(data) <= limit, _PDF_LIMIT_ERROR)
                        _need(decoder.eof, "PDF 压缩流不完整，请重新导出文档。")
                    except zlib.error:
                        raise ValueError("PDF 压缩流损坏，请重新导出文档。") from None
                elif b"/Filter" in header:
                    undecoded = True
                    data = b""
                _need(len(data) <= limit, _PDF_LIMIT_ERROR)
                total += len(data)
                streams[obj if obj is not None else -pos] = data
        obj = None
        _need(len(objects) + len(streams) <= 100000, "PDF 对象数量过多，请拆分文档。")
    return objects, streams, undecoded


def _pdf_hex(token):
    digits = token[1:-1].translate(None, b" \t\r\n\f\v")
    return bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode("ascii"))


def _pdf_cmap(data, budget):
    """Map variable-width character codes to UTF-16BE strings, limiting range expansion."""
    codes = {}
    tokens = re.finditer(rb"(?:begin|end)bf(?:char|range)|<[a-fA-F0-9\s]+>|\[|\]", data)
    mode = None
    for match in tokens:
        token = match[0]
        if token.startswith((b"begin", b"end")):
            mode = token if token.startswith(b"begin") else None
        elif mode and token.startswith(b"<"):
            first = _pdf_hex(token)
            last = _pdf_hex(next(tokens)[0]) if mode == b"beginbfrange" else first
            dest = next(tokens)[0]
            _need(0 < len(first) == len(last) <= 4, "PDF 字符映射长度异常。")
            start = int.from_bytes(first, "big")
            count = int.from_bytes(last, "big") - start + 1
            _need(0 < count <= budget, "PDF 字符映射异常或超限。")
            budget -= count
            if dest != b"[":
                base = _pdf_hex(dest)
                _need(0 < len(base) <= 128, "PDF 字符映射长度异常。")
            for offset in range(count):
                if dest == b"[":
                    value = _pdf_hex(next(tokens)[0])
                    _need(0 < len(value) <= 128, "PDF 字符映射长度异常。")
                else:
                    value = (int.from_bytes(base, "big") + offset).to_bytes(len(base), "big")
                codes[(start + offset).to_bytes(len(first), "big")] = value.decode("utf-16-be", "replace")
    return (codes, sorted({len(key) for key in codes}, reverse=True)), budget


_PDF_ESCAPE = re.compile(rb"\\(?:[0-7]{1,3}|\r\n|.)|[()]", re.S)
_PDF_ESC = {ord(c): ord(v) for c, v in zip("nrtbf", "\n\r\t\b\f")}
_PDF_DOC = str.maketrans(
    "".join(map(chr, [*range(24, 32), *range(128, 159), 160])),
    "˘ˇˆ˙˝˛˚˜•†‡…—–ƒ⁄‹›−‰„“”‘’‚™ﬁﬂŁŒŠŸŽıłœšž€",
)


def _pdf_literal(data, start):
    depth, value = 1, bytearray()
    for match in _PDF_ESCAPE.finditer(data, start):
        value.extend(data[start:match.start()])
        token, start = match[0], match.end()
        if token.startswith(b"\\"):
            if token[1] in b"01234567":
                value.append(int(token[1:], 8) & 255)
            elif token[1] not in b"\r\n":
                value.append(_PDF_ESC.get(token[1], token[1]))
        else:
            depth += 1 if token == b"(" else -1
            if not depth:
                return bytes(value), start
            value.extend(token)
    raise ValueError("PDF 文字串不完整，请重新导出文档。")


def _pdf_decode(value, cmap):
    if value.startswith(b"\xfe\xff"):
        return value[2:].decode("utf-16-be", "replace")
    if not cmap:
        return value.decode("latin-1").translate(_PDF_DOC)
    codes, widths = cmap
    result = io.StringIO()
    pos = 0
    while pos < len(value):
        for width in widths:
            key = value[pos:pos + width]
            if key in codes:
                result.write(codes[key])
                pos += len(key)
                break
        else:
            result.write(chr(value[pos]).translate(_PDF_DOC))
            pos += 1
        _need(result.tell() <= _EXPANDED_BYTES, _PDF_LIMIT_ERROR)
    return result.getvalue()


_PDF_TOKEN = re.compile(rb"""%[^\r\n]*|\(|<[a-fA-F0-9\s]*>|/[^\s/<>\[\]()]+|[a-zA-Z*]+|[\[\]'"]""")


def _pdf_text(data, fonts):
    pos, active, font, name = 0, False, None, None
    output, operand = io.StringIO(), io.StringIO()
    new_line = False
    while match := _PDF_TOKEN.search(data, pos):
        token, pos = match[0], match.end()
        if token == b"(":
            value, pos = _pdf_literal(data, pos)
        elif token.startswith(b"<"):
            value = _pdf_hex(token)
        elif token.startswith(b"%") or token == b"]":
            continue
        elif token.startswith(b"/"):
            name = token[1:]
            continue
        else:
            if active and token in (b"Td", b"TD", b"Tm", b"T*", b"ET", b"'", b'"'):
                new_line = bool(output.tell())
            if token == b"Tf":
                font = name
            elif token in (b"BT", b"ET"):
                active = token == b"BT"
            elif active and token in (b"Tj", b"TJ", b"'", b'"') and operand.tell():
                if new_line:
                    output.write("\n")
                    new_line = False
                output.write(operand.getvalue())
            # Discard operands belonging to other operators, e.g. /ActualText
            # metadata in BDC, instead of appending them to the next Tj string.
            if operand.tell():
                operand = io.StringIO()
            continue
        if active:
            operand.write(_pdf_decode(value, fonts.get(font, fonts.get(None))))
            _need(output.tell() + operand.tell() <= _EXPANDED_BYTES, _PDF_LIMIT_ERROR)
    return output.getvalue()


def _pdf_refs(header, key, objects):
    match = re.search(key + rb"\s*(\[[^\]]*\]|" + _PDF_REF + rb")", header)
    if not match:
        return []
    array = match[1]
    if match[2]:
        target = objects.get(int(match[2]), b"").strip()
        if target.startswith(b"["):
            array = target
    refs = []
    for ref in re.finditer(_PDF_REF, array):
        _need(len(refs) < 100000, "PDF 对象引用过多，请拆分文档。")
        refs.append(int(ref[1]))
    return refs


def _pdf_pages(objects):
    """Follow /Kids order and inherited resources. A malformed tree cannot loop."""
    pages = {key: obj for key, obj in objects.items() if re.search(rb"/Type\s*/Page\b", obj)}
    catalog = next((obj for obj in objects.values() if re.search(rb"/Type\s*/Catalog\b", obj)), b"")
    roots = _pdf_refs(catalog, b"/Pages", objects) or [
        key for key, obj in objects.items() if re.search(rb"/Type\s*/Pages\b", obj) and b"/Parent" not in obj
    ]
    stack = [(key, b"") for key in reversed(roots)]
    seen, ordered, remaining = set(), [], 100000
    while stack:
        key, resources = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        node = objects.get(key, b"")
        if b"/Resources" in node:
            resources = node
        if key in pages:
            ordered.append((node, resources))
        else:
            children = _pdf_refs(node, b"/Kids", objects)
            remaining -= len(children)
            _need(remaining >= 0, "PDF 页面树过大，请拆分文档。")
            stack.extend((child, resources) for child in reversed(children))
    return ordered or [(page, page) for page in pages.values()]


def _pdf_fonts(resources, objects, cmaps, links):
    for key in (b"/Resources", b"/Font"):
        ref = re.search(key + rb"\s+" + _PDF_REF, resources)
        if ref:
            resources = objects.get(int(ref[1]), b"")
    fonts = {None: next(iter(cmaps.values())) if len(cmaps) == 1 else None}
    for name, obj in re.findall(rb"/([^\s/<>]+)\s+" + _PDF_REF, resources):
        fonts[name] = cmaps.get(links.get(int(obj)))
    return fonts


def _parse_pdf_stdlib(raw):
    """Best effort for PDFs with ordinary indirect objects and plain or Flate streams."""
    _need(b"%PDF-" in raw[:1024], "PDF 文件头无效，请核对文档格式并重新导出。")
    _check_pdf(raw)
    objects, streams, undecoded = _pdf_objects(raw)
    cmaps, budget = {}, 131072
    for key, data in streams.items():
        if b"beginbfchar" in data or b"beginbfrange" in data:
            try:
                cmaps[key], budget = _pdf_cmap(data, budget)
            except (StopIteration, OverflowError, ValueError):
                raise ValueError("PDF 字符映射异常或超限，请重新导出文档。") from None
    links = {
        key: int(match[1]) for key, obj in objects.items()
        if (match := re.search(rb"/ToUnicode\s+" + _PDF_REF, obj))
    }
    pages = _pdf_pages(objects)
    if pages:
        ordered = ((_pdf_refs(page, b"/Contents", objects), resources) for page, resources in pages[:80])
    else:
        # Simple stream-only exports have no page tree. Use encounter order.
        pages = [key for key in streams if key not in cmaps]
        ordered = [([key], b"") for key in pages[:80]]
    texts, available = [], _EXPANDED_BYTES
    for refs, resources in ordered:
        # Repeated references must not defeat the decompression bound.
        parts = [streams[ref] for ref in refs if ref in streams]
        available -= sum(map(len, parts))
        _need(available >= 0, _PDF_LIMIT_ERROR)
        fonts = _pdf_fonts(resources, objects, cmaps, links)
        texts.append(_pdf_text(b"\n".join(parts), fonts))
        _need(sum(map(len, texts)) <= _EXPANDED_BYTES, _PDF_LIMIT_ERROR)
    return _pdf_result(texts, len(pages), undecoded=undecoded, raw=raw)


def _parse_pdf(raw):
    _check_pdf(raw)
    try:
        run = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-c", _PDF_READER], input=raw,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        count, pages = json.loads(run.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return _parse_pdf_stdlib(raw)
    # Reject suspect material outside the reader failure handler. A security
    # rejection must never trigger a second reader that may omit the evidence.
    return _pdf_result(pages, count, raw=raw)


def parse_spec_document(file_name, content) -> dict:
    """Read an in-memory specification into bounded, source-located text."""
    _need(isinstance(file_name, str), "请提供有效的文档文件名。")
    name = posixpath.basename(file_name.replace("\\", "/"))
    name = re.sub(r"[\r\n\t\x80-\x9f]", "", _BAD.sub("", name)).strip()
    check_spec_text(name)
    name = re.sub(r"^[A-Za-z]:", "", name).replace(":", "_")
    stem, suffix = posixpath.splitext(name)
    ext = suffix.lower()
    _need(ext != ".doc", "暂不支持旧版 .doc 文档，请另存为 .docx 或 .pdf 后上传。")
    _need(ext != ".xls", "暂不支持旧版 .xls 表格，请另存为 .xlsx 或 .csv 后上传。")
    _need(ext in SUPPORTED_SPEC_EXTS, "不支持此文档格式，请上传 " + "、".join(SUPPORTED_SPEC_EXTS) + "。")
    raw = _spec_bytes(content)
    if ext == ".pdf":
        result = _parse_pdf(raw)
    elif ext in (".docx", ".xlsx"):
        result = _office_spec(raw, ext)
    else:
        result = _plain_spec(raw, ext)
    _need(result["blocks"], "未从文档检出可提取文字，请检查内容是否为空。")
    # Check across paragraphs without locators. PDF does this before caching.
    if ext != ".pdf":
        check_spec_text("\n".join(b["text"] for b in result["blocks"]))
    return dict(fileName=stem[:240] + suffix, ext=ext, byteLength=len(raw),
                sha256=sha256(raw).hexdigest(), **result)


_TOC_LEADER = re.compile(r"(?<!\.)\.{5,}\s*\d+\s*$")
_BOILERPLATE = re.compile(
    r"Copyright\s*©|All\s+rights\s+reserved|提交文档反馈|Submit\s+Document\s+Feedback|"
    r"^(?:\d+(?:\.\d+)*\s+)?(?:重要声明和免责声明|第三方产品免责声明|IMPORTANT\s+NOTICE\s+AND\s+DISCLAIMER)\b",
    re.I,
)
_SKIP_PAGE = re.compile(
    r"^(?:\d+(?:\.\d+)*\s+)?(?:Table\s+of\s+Contents|目录|Device\s+and\s+Documentation\s+Support|器件和文档支持|"
    r"PACKAGE\s+OPTION\s+ADDENDUM|PACKAGING\s+INFORMATION|"
    r"PACKAGE\s+OUTLINE|EXAMPLE\s+BOARD\s+LAYOUT|EXAMPLE\s+STENCIL\s+DESIGN|重要声明和免责声明|"
    r"IMPORTANT\s+NOTICE\s+AND\s+DISCLAIMER)(?=$|\s*[:：\-–—|（(])", re.I,
)
_URL_LINE = re.compile(
    r"(?:https?://|www\.)\S+|(?:[\w-]+\.)+(?:com|cn|net|org|io|gov|edu|jp|de|uk|tw|hk|co)(?:/\S*)?",
    re.I,
)
_AXIS_TICK = re.compile(r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)")
_TABLE_LABEL = re.compile(
    r"参数|单位|工况|条件|最小|最大|典型|标称|表格|表\s*\d+|deg\s*C\b|"
    r"\b(?:table|parameters?|symbols?|metrics?|units?|conditions?|voltage|current|"
    r"min(?:imum)?|typ(?:ical)?|max(?:imum)?|nom(?:inal)?)\b",
    re.I,
)
_RATINGS = re.compile(
    r"Device\s+(?:Options|Comparison)|Comparison\s+Table|Absolute\s+Maximum\s+Ratings|绝对最大额定值|ESD\s+Ratings|"
    r"Recommended\s+Operating\s+Conditions|推荐工作条件|Thermal\s+(?:Metric|Information)|热性能|"
    r"Electrical\s+Characteristics|电气特性|Matrix\s+of\s+Output\s+Capacitor|设计指标|技术要求", re.I,
)
_DESIGN = re.compile(
    r"Inductor\s+Selection|Output\s+Capacitor\s+Selection|"
    r"Layout\s+Guidelines|版图|布局|Current\s+Limit|100\s*%\s*Duty|Undervoltage\s+Lockout|"
    r"Thermal\s+Shutdown|Power\s+Good|Hiccup|Latch|UVLO|OCP|OVP|OTP|电感|输出电容|稳定",
    re.I,
)
_OVERVIEW = re.compile(
    r"Detailed\s+Description|Functional\s+Block|Overview|PWM|PFM|DCS[- ]Control|dropout|Soft[- ]Start",
    re.I,
)


def _is_boilerplate_line(text):
    return bool(_BOILERPLATE.search(text) or _TOC_LEADER.search(text))


def _pdf_table_label(line):
    return ("|" in line or _TABLE_LABEL.search(line) or _RATINGS.search(line)
            or _METRIC_NAME.search(line) or _UNIT.search(line) or _CONDITION.search(line)
            or _COMPARE.fullmatch(line) or re.fullmatch(r"[A-Z][A-Z0-9_]{1,15}", line))


def _axis_ticks(line):
    if "|" in line or line[0] not in "0123456789+−-.":
        return False
    # PDF readers can flatten a whole page into a single line.
    previous = rising = None
    count = 0
    for tick in re.finditer(r"\S+", line):
        if not _AXIS_TICK.fullmatch(tick[0]):
            return False
        value = Decimal(tick[0].replace("−", "-"))
        if previous is not None:
            if previous == value or (rising is not None and rising != (previous < value)):
                return False
            rising = previous < value
        previous = value
        count += 1
    return count >= 5


def _clean_spec_page(page, page_number=None):
    lines = []
    leaders = 0
    footer = None
    for raw in io.StringIO(page, newline=None):
        line = raw.strip()
        if not line:
            continue
        if _SKIP_PAGE.match(line):
            if len(lines) >= 3:
                break
            return ""
        if _URL_LINE.fullmatch(line) or _is_boilerplate_line(line):
            footer = len(lines)
            if _TOC_LEADER.search(line):
                leaders += 1
                if leaders >= 5 and len(lines) < 4:
                    return ""
            continue
        if _axis_ticks(line) and not any(_pdf_table_label(prev) for prev in lines[-3:]):
            continue
        lines.append(line)
    # Even a matching page number can be a value in a vertical table.
    for i in {0, 1, len(lines) - 2, len(lines) - 1}:
        if not 0 <= i < len(lines):
            continue
        digits = lines[i].lstrip("0")
        if not (digits.isdecimal() and len(digits) <= 4 and 1 <= int(digits) <= 9999):
            continue
        if page_number is not None and int(digits) != page_number:
            continue
        before = lines[i - 1] if i and i != footer else ""
        after = lines[i + 1] if i + 1 < len(lines) else ""
        if _AXIS_TICK.fullmatch(before) or _AXIS_TICK.fullmatch(after) or _UNIT.fullmatch(after):
            continue
        # A lone unit following an earlier number closes the previous quantity.
        closed = _UNIT.fullmatch(before) and i >= 2 and _AXIS_TICK.fullmatch(lines[i - 2])
        if not closed and _pdf_table_label(before):
            continue
        lines[i] = ""
    return "\n".join(filter(None, lines))


def build_ai_spec_context(parsed, *, budget=18000, pages=None) -> dict:
    """Select located evidence from the validated reader output without reopening the PDF."""
    if pages is None:
        pages = _cached_pdf_pages(parsed)
    blocks = parsed.get("blocks", [])
    locs = dict.fromkeys(f"p.{n}" for n in range(1, len(pages) + 1))
    for block in blocks:
        if loc := block.get("loc", "").strip("[]"):
            locs[loc] = None
    sections = []
    omitted = False
    if pages:
        ranked = []
        for n, page in enumerate(pages, 1):
            text = _clean_spec_page(page, n)
            if text:
                priority = (
                    0 if n == 1 or _RATINGS.search(text)
                    else 1 if _DESIGN.search(text)
                    else 2 if _OVERVIEW.search(text)
                    else 3
                )
                ranked.append((priority, n, text))
        selected = {}
        for _, n, text in sorted(ranked):
            if len(text) > budget:
                omitted = True
                if budget <= 0:
                    break
                end = text.rfind("\n", 0, budget + 1)
                if end < 0:  # No complete line fits. Try the next page.
                    continue
                selected[n] = text[:end]
                break
            selected[n] = text
            budget -= len(text)
        for n, text in sorted(selected.items()):
            sections.append(dict(loc=f"p.{n}", title=text.split("\n", 1)[0][:120], text=text))
    else:
        for block in blocks:
            loc = block.get("loc", "").strip("[]")
            text = block.get("text", "")
            if loc and text.strip() and not _is_boilerplate_line(text):
                oversized = len(text) > budget
                if oversized:
                    omitted = True
                    if budget <= 0:
                        break
                    end = text.rfind("\n", 0, budget + 1)
                    if end <= 0 and not sections:
                        # A single long paragraph may have no line breaks. Avoid
                        # separating a number from its unit or splitting 1,000.
                        breaks = re.finditer(r"(?<=[^\d\s])[\s,]|[。；;，！？]", text[:budget + 1])
                        end = max((m.start() for m in breaks), default=0)
                    if end <= 0 or not text[:end].strip():
                        break
                    text = text[:end]
                title = text[:120] if block.get("kind") == "heading" else ""
                sections.append(dict(loc=loc, title=title, text=text))
                if oversized:
                    break
                budget -= len(text)
    return dict(sections=sections, validLocs=list(locs), omitted=omitted)


# Document review is deliberately extractive. Source lines remain available
# verbatim, including qualifiers, unit spelling, comparisons and uncertain values.
_NUM = r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+−-]?\d+)?"
_NUMBER = re.compile(_NUM)
_UNIT = re.compile(
    r"(?<![a-z])(?:°\s*C/W|℃/W|K/W|ppm/(?:°\s*C|℃|K)|[pnumμkMG]?[VA]/(?:[μu]s|ms|ns|s)|"
    r"[pnumμkMG]?(?:V/√Hz|V/V|V|A|W|Hz|Ω|ohms?|s|F|H|m(?:²|2)?)|"
    r"dBc?|ppm|%|°\s*C|℃|K|LSB|bits?)(?![a-z])", re.I,
)
_COMPARE = re.compile(
    r"[<>]=|[≥≤=><±≈~～]|(?<![a-z])(?:min(?:imum)?|typ(?:ical)?|max(?:imum)?)(?![a-z])|"
    r"最小|典型|最大|不大于|不小于|不低于|不高于|不超过|至少|至多|优于|范围", re.I,
)
_PENDING = re.compile(r"TBD|待定|待确认|[?？]|暂定|\[公式待核\]", re.I)
_METRIC_NAME = re.compile(
    r"指标|电压|电流|功耗|功率|带宽|温度|频率|纹波|噪声|增益|效率|精度|误差|容差|裕度|"
    r"延时|延迟|时间|电容|面积|阻抗|电阻|速率|分辨率|PSRR|CMRR|SNR|GBW|VIN|VDD|VOUT|IQ", re.I,
)
_RATIO = re.compile(r"比率|比例|占空比|比值|电流比|电压比|倍率|倍|位数|\d\s*(?:位|[x×])|ratio|gain factor|bits?", re.I)
_CORNER = r"(?<![a-z])(?:TT|SS|FF|SF|FS|PVT)(?![a-z])"
_ENV_VALUE = rf"{_NUM}(?:\s*(?:[μumnpkMG]?(?:[VAF]|Hz)|°\s*C|℃))?"
_RANGE_SEPARATOR = r"(?:[-~～至到–—]|to)"
_CONDITION = re.compile(
    rf"{_CORNER}|(?:(?<![a-z])(?:VIN|VDD|Iload|Cload|VCC|TA|TJ)(?![a-z])"
    rf"|(?:负载(?:电流|电容)?|供电(?:电压)?|频段|温度|工艺角)(?![\u4e00-\u9fff]))"
    rf"(?:\s*(?:[=:：≥≤<>]{{1,2}}\s*)?{_ENV_VALUE}(?:\s*{_RANGE_SEPARATOR}\s*{_ENV_VALUE})?)?"
    rf"|(?<![\d.])(?:{_NUM}\s*(?:°\s*C|℃)?\s*{_RANGE_SEPARATOR}\s*)?{_NUM}\s*(?:°\s*C|℃)"
    r"|(?<![\d.])(?:-40|85|125)(?=$|[，,、/）)])", re.I,
)
_DELIVERY = re.compile(r"交付|提交|输出(?!电压|电流|阻抗|功率|纹波|噪声)|验收|报告|网表|版图|GDS|原理图|"
                       r"datasheet|文档|里程碑|testbench|后仿|前仿|签核", re.I)
_CONSTRAINT = re.compile(r"严禁|禁止|不得|必须|约束|边界|工艺|封装|面积|层数|ESD|Latch[- ]?up|DRC|LVS|"
                        r"可靠性|耐压|寿命|功耗上限|不可越过", re.I)
_NAME_COL = re.compile(r"^(?:参数|指标|项目|规格|名称|符号|电气参数|parameter|symbol|item|metric)(?:名称|名)?$", re.I)
_COND_COL = re.compile(r"工况|条件|condition", re.I)
_VALUE_COL = re.compile(r"限值|目标|要求|最小|最大|典型|单位|数值|规格|值|target|unit|value|min|typ|max", re.I)
_MISSING_CONDITION = "原文未注明明确工况（温度/供电/负载/工艺角），请人工核对适用条件"
_MISSING_SCOPE = "原文未注明完整工况，复用或转现行前须人工核对原文档。"
_MISSING_UNIT = "数值未注明明确单位，请人工核对单位"
_METRIC_CONFLICT = "同指标存在不同数值描述，请人工核对原件"


def _review_reasons(text):
    reasons = []
    if text.endswith("…"):
        reasons.append("原文可能已截断，请回查完整限定条件")
    if "[公式待核]" in text:
        reasons.append("公式待核，请核对原表缓存值与计算结果")
    if _PENDING.search(text.replace("[公式待核]", "")):
        reasons.append("原文含 TBD、待定或疑问标记，请确认定稿要求")
    return reasons


def _conditions(text):
    return "、".join(m[0].strip() for m in _CONDITION.finditer(text))


def _split_condition(text):
    """Separate explicit context only when an independent target remains."""
    main, _, suffix = text.partition("@")
    matches = list(_CONDITION.finditer(main))
    if not matches:
        return main.strip(), suffix.strip()
    stripped = _CONDITION.sub(" ", main).strip(" ，,、()（）;；")
    if (not (_NUMBER.search(stripped) or _PENDING.search(stripped))
            or re.match(r"^[=><≥≤±~～]", stripped)):
        # A voltage or temperature may itself be the target. Retain the
        # primary quantity, even if all that would remain is its tolerance.
        values = [m for m in matches if _NUMBER.search(m[0])]
        labels = [m for m in matches if not re.fullmatch(_CORNER, m[0], re.I)
                  and re.match(r"[a-zA-Z\u4e00-\u9fff]", m[0])]
        if main.startswith(("温度", "工作温度")) and values:
            primary = values[0]
        else:
            primary = next((m for m in labels if _NUMBER.search(m[0])), next(iter(labels or values), None))
        if primary:
            matches.remove(primary)
    # A label without a value, e.g. VIN in "VIN 纹波", belongs to the
    # metric name. Only the remaining, explicit settings describe context.
    matches = [m for m in matches if _NUMBER.search(m[0]) or re.fullmatch(_CORNER, m[0], re.I)]
    positions = {m.start() for m in matches}
    stripped = _CONDITION.sub(
        lambda m: " " if m.start() in positions else m[0], main
    ).strip(" ，,、()（）;；")
    context = [m[0] for m in matches]
    if suffix.strip():
        context.append(suffix.strip())
    return stripped, "、".join(context)


def _missing_condition(value):
    return (not value or _PENDING.search(value)
            or re.fullmatch(r"[-—－/\\\s]+|未知|未注明|未提供|无|N/?A", value, re.I))


def _metric(text, loc, cells, header):
    """Use explicit table headers where available. Never infer missing columns."""
    first_number = _NUMBER.search(text)
    if not (header or _COMPARE.search(text)
            or (first_number and _UNIT.search(text, first_number.end()))
            or (_METRIC_NAME.search(text) and (_PENDING.search(text) or first_number))):
        return
    condition = ""
    if cells:
        index = next((i for i, h in enumerate(header) if _NAME_COL.match(h)), 0)
        if index >= len(cells):
            return
        name = cells[index]
        targets = []
        for i, value in enumerate(cells):
            if i == index or not value:
                continue
            label = header[i] if i < len(header) else ""
            if re.fullmatch(r"序号|编号|No\.?|ID|备注", label, re.I):
                continue
            if _COND_COL.search(label) or (not header and targets and _CONDITION.fullmatch(value)):
                condition = (condition + " " + value).strip()
            else:
                value, context = _split_condition(value)
                if context:
                    condition = (condition + " " + context).strip()
                targets.append(f"{label} {value}" if label else value)
        target = " | ".join(targets)
    else:
        # Separate the condition from the quantity before comparing values,
        # so a VIN or load number cannot stand in for a missing target unit.
        main = re.sub(r"^(?:[#*•>\s]+|[-+]\s+|\d{1,3}[、)]\s*|\d{1,3}\.\s+)", "", text)
        main, condition = _split_condition(main)
        # A channel index or model suffix belongs to the name. A range or
        # tolerance belongs with the first value, including its units.
        number = re.search(r"(?<![a-zA-Z0-9_.])" + _NUM, main)
        comparison = _COMPARE.search(main)
        if (comparison and number and comparison.start() > number.start()
                and comparison[0] not in ("~", "～", "±")
                and not _UNIT.search(main[number.end():comparison.start()])):
            number = None
        markers = [m.start() for m in (comparison, _PENDING.search(main), number) if m]
        cut = min(markers) if markers else len(main)
        name, target = main[:cut], main[cut:]
        if not name.strip() or not target.strip():
            # "最大静态电流 5 uA" starts with a qualifier; keep it in the value.
            number = _NUMBER.search(main) or _PENDING.search(main)
            name = main[:number.start()] if number else main
            target = main
    name = name.strip(" \t*：:，,。;；")
    name = re.sub(r"^(?:最大|最小|典型)(?!值)", "", name).strip()
    target = target.strip(" \t：:，,。;；")
    if not target and not _PENDING.search(text):
        return
    if not name:
        name = text
    reasons = _review_reasons(text)
    if _missing_condition(condition):
        reasons.append(_MISSING_CONDITION)
    if not _NUMBER.search(target):
        reasons.append("原文未给出明确数值，请核对指标目标")
    elif not (_UNIT.search(target) or _UNIT.search(name) or _RATIO.search(name + " " + target)):
        reasons.append(_MISSING_UNIT)
    return dict(name=name, target=target, condition=condition, loc=loc,
                needsCheck=bool(reasons), checkReason="。".join(reasons))


def _pipe_cells(text, *, markdown):
    def mask(match):
        # A compact row such as |VOUT|1 mV|TT| starts with a column.
        if markdown and not match.start() and text.endswith("|") and re.match(r"[\w:-]", text[match.end():]):
            return match[0]
        # NUL is forbidden in source text, so this mask is reversible.
        return match[0].replace("|", "\0")

    # Keep Markdown dividers (|---|---|) intact.
    if not re.fullmatch(r"[\s:|-]+", text):
        text = re.sub(r"(?<!\S)\|[A-Za-z0-9_Δ±/-]{1,24}\|(?!\|)", mask, text)
    if markdown:
        if text.count("|") < 2:
            return []
        text = text.strip().removeprefix("|").removesuffix("|")
    return [cell.strip().replace("\0", "|") for cell in text.split("|")]


def _collect_specs(blocks, originals, *, conflict_notes=None):
    metrics, deliveries, constraints, pending = [], [], [], []
    header, last_table, header_line = [], None, ""
    prev_line_no = 0
    for block in blocks:
        text, loc = block["text"], block["loc"]
        if _is_boilerplate_line(text):
            header = []
            continue
        line = re.fullmatch(r"\[(?:p\.(\d+) )?行(\d+)\]", loc)
        line_no = int(line[2]) if line else 0
        table = line[1] if line else loc.split("·行")[0]
        if block["kind"] == "table_row":
            cells = block.get("cells")
            if cells is None:  # Older structured blocks store only the rendered row.
                cells = _pipe_cells(text, markdown=False)
        else:
            cells = _pipe_cells(text, markdown=True) if line else []
        if not cells or table != last_table or (line and line_no != prev_line_no + 1):
            header = []
        last_table, prev_line_no = table, line_no
        if cells and any(_NAME_COL.match(c) for c in cells) and any(_VALUE_COL.search(c) for c in cells):
            header = cells
            header_line = f"{loc} 表头 {text}"
            continue
        if cells and all(re.fullmatch(r":?-+:?", c) for c in cells):
            continue
        reasons = _review_reasons(text)
        item = dict(item=text, loc=loc, needsCheck=bool(reasons), checkReason="。".join(reasons))
        if reasons:
            pending.append(item)
        if _DELIVERY.search(text) and len(deliveries) < 20:
            deliveries.append(item.copy())
        if _CONSTRAINT.search(text) and len(constraints) < 20:
            constraints.append(item.copy())
        if len(metrics) < 256:
            row = _metric(text, loc, cells, header)
            if row:
                metrics.append(row)
                if header:
                    # Keep min/typ/max and any units supplied only in the column label.
                    originals[loc] = f"{text}\n{header_line}"
    conflicts = _metric_conflicts(metrics)
    if conflict_notes is not None:
        conflict_notes.extend(conflicts)
    if len(metrics) > 32:
        # Reserve both sides of conflicts before other rows, then restore document order.
        ranked = sorted(range(len(metrics)), key=lambda i: _METRIC_CONFLICT not in metrics[i]["checkReason"])
        metrics = [metrics[i] for i in sorted(ranked[:32])]
    return metrics, deliveries, constraints, pending


_VALUE_TOKEN = re.compile(
    rf"(?P<unit>{_UNIT.pattern})|(?P<op>{_COMPARE.pattern})|(?P<number>{_NUM})|(?P<pipe>\|)", re.I,
)
_SI_POWER = {"p": -12, "n": -9, "μ": -6, "u": -6, "m": -3, "k": 3, "K": 3, "M": 6, "G": 9}
_DIRECTIONS = {
    **dict.fromkeys((">=", "不小于", "不低于", "至少", "最小", "min", "minimum"), "≥"),
    **dict.fromkeys(("<=", "不大于", "不高于", "不超过", "至多", "最大", "max", "maximum"), "≤"),
    "typical": "典型", "typ": "典型", "～": "~",
}


def _quantity(number, unit, direction):
    unit = unicodedata.normalize("NFKC", unit).replace(" ", "")
    power = 0
    if len(unit) > 1 and unit[0] in _SI_POWER and unit[1:].casefold() in {
        "v", "v/v", "v/√hz", "v/us", "v/μs", "a", "w", "hz", "ω", "ohm", "ohms", "s", "f", "h", "m", "m2",
    }:
        power, unit = _SI_POWER[unit[0]], unit[1:]
        if unit.casefold() == "m2":
            power *= 2
    unit = unit.casefold()
    unit = {"ohm": "ω", "ohms": "ω", "bits": "bit", "v/us": "v/μs"}.get(unit, unit)
    try:
        # Adjust the decimal exponent directly to preserve every source digit.
        sign, digits, exponent = Decimal(number.replace("−", "-")).as_tuple()
        value = Decimal((sign, digits, exponent + power))
    except (InvalidOperation, OverflowError):
        value = (number, power)
    return value, unit, _DIRECTIONS.get(direction, direction)


def _metric_values(target):
    tokens = list(_VALUE_TOKEN.finditer(target))
    # A single unit can appear after the range or in a table column heading.
    unit = next((m[0] for m in tokens if m.lastgroup == "unit"), "")
    direction = "="
    values = []
    for i, token in enumerate(tokens):
        if token.lastgroup == "unit":
            unit = token[0]
        elif token.lastgroup == "op":
            direction = token[0].casefold()
        elif token.lastgroup == "pipe":
            direction = "="
        else:
            if i + 1 < len(tokens) and tokens[i + 1].lastgroup == "unit":
                unit = tokens[i + 1][0]
            values.append(_quantity(token[0], unit, direction))
    return values


def _metric_conflicts(metrics):
    seen, conflicts = {}, []
    for metric in metrics:
        name = metric["name"]
        cleaned = re.sub(r"[\s：:_*]+", "", unicodedata.normalize("NFKC", name)).casefold()
        condition = "" if _missing_condition(metric["condition"]) else metric["condition"]
        parts = re.split(r"[,，、;；]+", unicodedata.normalize("NFKC", condition))
        key = cleaned, tuple(sorted(re.sub(r"\s+", "", p).casefold() for p in parts if p.strip()))
        values = _metric_values(metric["target"])
        if not values:
            continue
        previous = seen.setdefault(key, [])
        for other, numbers in previous:
            if numbers == values:
                continue
            for row in (other, metric):
                row["needsCheck"] = True
                if _METRIC_CONFLICT not in row["checkReason"]:
                    row["checkReason"] = (row["checkReason"] + "。" + _METRIC_CONFLICT).lstrip("。")
            # Keep marking every pair, but only retain the review budget plus one overflow note.
            if len(conflicts) < 25:
                conflicts.append(f"指标「{name}」在 {other['loc']} 与 {metric['loc']} 存在不同数值描述，请人工核对原件以哪处为准。")
        previous.append((metric, values))
    return conflicts


def _review_notes(warnings, conflicts, metrics, pending):
    notes = []
    if not any(_NUMBER.search(m["target"]) for m in metrics):
        notes.append("文档中未检出明确量化指标，已按原文段落整理待核要点，请人工核对。")
    if pending:
        notes.append(f"原文有 {len(pending)} 处 TBD、待定、疑问、公式或截断待核项，请逐一核对。")
    for reason in (_MISSING_CONDITION, _MISSING_UNIT):
        locations = [m["loc"] for m in metrics if reason in m["checkReason"]]
        if locations:
            notes.append("、".join(locations) + " " + reason + "。")
    if len(metrics) == 32:
        notes.append("指标已达整理上限，请回查原文是否还有其他要求。")
    # Keep space for conflicts even when many PDF pages were blank.
    room = 24 - len(notes)
    if len(warnings) + len(conflicts) <= room:
        return list(warnings) + conflicts + notes
    keep = min(len(warnings), room - min(len(conflicts), room // 2) - 1)
    return [*warnings[:keep], *conflicts[:room - keep - 1], *notes,
            "核对项超过 24 条，部分告警或冲突未列出，请逐项回查原件。"]


def _draft_cards(parsed, tags, originals, metrics, deliveries, constraints, pending):
    conflicts = [m for m in metrics if _METRIC_CONFLICT in m["checkReason"]]
    scopes = {m["loc"]: m["condition"] for m in metrics}
    groups = (metrics, constraints, conflicts + pending, deliveries)
    cards = []
    # Interleave categories so that a large parameter table cannot crowd out
    # every constraint, question or deliverable.
    for rows in zip_longest(*groups):
        for kind, row in zip(("target", "rule", "question", "note"), rows):
            if row is None:
                continue
            loc = row["loc"]
            body = originals[loc]
            title = " ".join(row.get("name", body).split())[:80]
            condition = scopes[loc] if loc in scopes else _conditions(body)
            if _missing_condition(condition) or len(condition) > 1900:
                condition = _MISSING_SCOPE
            if kind == "question":
                title = "待核对 · " + title
                body = body + "\n" + row["checkReason"]
            cards.append(dict(
                kind=kind, title=title, body=body, scope=condition,
                source=f"{parsed['fileName']} · {loc} · SHA-256 {parsed['sha256'][:12]}",
                tags=tags.copy(), state="draft", needsCheck=row["needsCheck"], checkReason=row["checkReason"],
            ))
            if len(cards) == 24:
                return cards
    return cards


def _section(title, lines, budget):
    """Omit a whole item rather than silently cutting a number or its qualifiers."""
    if not lines:
        return title + "\n[文档] 未检出明确条目，请人工核对原文。"
    text = title
    for line in lines:
        if len(text) + len(line) + 1 > budget - 35:
            return text + "\n[文档] 部分条目过长或数量较多，请回查原件。"
        text += "\n" + line
    return text


def _spec_drafts(parsed, existing, originals, metrics, deliveries, constraints, pending, notes):
    name = parsed["fileName"]
    targets = []
    for m in metrics:
        marks = ""
        if _MISSING_CONDITION in m["checkReason"]:
            marks += "[工况待核]"
        if _MISSING_UNIT in m["checkReason"]:
            marks += "[单位待核]"
        if m["needsCheck"] and not marks:
            marks = "[待核]"
        targets.append(f"{m['loc']}{marks} {originals[m['loc']]}")
    rules = [f"{r['loc']} {r['item']}" for r in constraints]
    items = [f"{d['loc']} {d['item']}" for d in deliveries]
    checks = [note if "[" in note else "[文档] " + note for note in notes]
    checks.extend(f"{p['loc']} {p['item']}" for p in pending)
    if not checks:
        checks.append("[文档] 请逐项核实原文版本、指标单位和适用工况。")
    key_points = targets or [f"{loc} {value}" for loc, value in originals.items()]
    heading = f"【设计指标（源自 {name} · 待核对）】"
    goal = "\n\n".join((
        _section(heading, key_points, 5250),
        _section("【交付需求与边界约束】", list(dict.fromkeys(items + rules)), 3100),
        _section("【待人工核对项】", checks, 2600),
    ))
    if existing.strip():
        prefix = f"{existing}\n\n【文档导入补充（{name} · 待人工核对）】"
        _need(len(prefix) + 40 <= 11000, "原目标过长，无法保留原文并附加文档补充，请先精简目标。")
        goal = _section(prefix, goal.splitlines(), 11000)
    task = "\n\n".join((
        f"【文档来源 · 待核对】\n{name} · SHA-256 {parsed['sha256']}",
        _section("【核心指标与要点】", key_points, 1340),
        _section("【边界约束】", rules, 615),
        _section("【交付物】", items, 615),
        _section("【待核对前提】", checks, 650),
    ))
    acceptance = _section("【按原文逐项核对】", targets or items, 1240)
    acceptance += "\n[文档] 核实极端工况下的温度、供电、负载及工艺角是否适用，原文未明确或存在冲突的判据须先确认。"
    return dict(goalDraft=goal, taskDraft=task, acceptDraft=acceptance)


def organize_spec_document(parsed, *, mode="project_spec", existing_goal="") -> dict:
    """Prepare editable drafts in any import mode. Never approve a source or a card."""
    _need(mode in ("project_spec", "task_spec", "cards_only"), "不支持此文档整理模式。")
    check_spec_text(existing_goal, "已有目标")
    blocks = parsed["blocks"]
    # The no-metrics draft falls back to originals, so filter it as well.
    originals = {b["loc"]: b["text"] for b in blocks if not _is_boilerplate_line(b["text"])}
    text = "\n".join(originals.values())
    heading = next((b["text"] for b in blocks if b["kind"] == "heading" and b["loc"] in originals), "")
    project = " ".join(heading.split()).strip(" #*_-【】") or posixpath.splitext(parsed["fileName"])[0]
    research = re.compile(r"调研|路线对比|路线比较|方案对比|路线调查|竞品分析|文献综述")
    conflicts = []
    metrics, deliveries, constraints, pending = _collect_specs(blocks, originals, conflict_notes=conflicts)
    notes = _review_notes(parsed["warnings"], conflicts, metrics, pending)
    technical = research.search(project) or len(research.findall(text)) > len(metrics)
    topics = re.findall(r"低功耗|高精度|增益|带宽|电压|电流|温度|纹波|噪声|可靠性|版图|后仿|前仿|"
                        r"调研|路线对比|PSRR|LDO|PWM|ADC|DAC|DRC|LVS|ESD|PVT|GDS|PLL", text, re.I)
    tags = ["文档导入", *list(dict.fromkeys(topics))[:7]]
    cards = _draft_cards(parsed, tags, originals, metrics, deliveries, constraints, pending)
    drafts = _spec_drafts(parsed, existing_goal, originals, metrics, deliveries, constraints, pending, notes)
    for key, field in (("goalDraft", "目标草稿"), ("taskDraft", "任务草稿"), ("acceptDraft", "验收草稿")):
        check_spec_text(drafts[key], field)
    metadata = {key: parsed[key] for key in ("fileName", "ext", "sha256", "pageCount", "truncated")}
    return dict(**metadata, **drafts, suggestedProjectName=project[:60],
                suggestedFlow="technical" if technical else "design", suggestedTags=tags,
                metrics=metrics, deliverables=deliveries, constraints=constraints,
                checkNotes=notes, candidateCards=cards)


_EXTERNAL_CARD_LIMIT = 120
EXTERNAL_DOC_LIMIT = 24
EXTERNAL_EXCERPT_CHARS = 4000
EXTERNAL_TOTAL_CHARS = 48000
_RETIRED_SCOPE = "[原存档状态：已撤回留痕 · 复用前须重新核验]"
_CLAIM_UNIT = rf"(?:{_UNIT.pattern}|°)"
_CLAIM_VALUE = re.compile(
    rf"(?P<first>{_NUM})(?:[ \t]*(?P<unit>{_CLAIM_UNIT}))?"
    rf"(?:[ \t]*(?P<pair>{_RANGE_SEPARATOR}|±|\+/-)[ \t]*(?P<last>{_NUM})"
    rf"(?:[ \t]*(?P<last_unit>{_CLAIM_UNIT}))?)?", re.I,
)
_CLAIM_PREFIX = re.compile(r"(?:[a-z][a-z0-9_]{0,31})?[ \t]*[=:：<>≤≥±~～]{1,2}[ \t]*$", re.I)


def _external_json_cards(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("cards", "candidateCards"):
            if isinstance(data.get(key), list):
                return data[key]
        # The native continuation export puts only a directory in index.json.
        # Use the final revision of each card in knowledge.json, preserving any
        # portable visibility markers recorded across its revision history.
        if data.get("schema") == "aw.core.export.v1" and isinstance(data.get("history"), dict):
            result = []
            for rows in data["history"].values():
                if not isinstance(rows, list) or not rows:
                    continue
                last = rows[-1]
                if isinstance(last, dict):
                    markers = sorted({m for r in rows if isinstance(r, dict) for m in _external_visibility(r)})
                    if markers:
                        last = dict(last, provenanceTags=markers)
                result.append(last)
            return result
        if isinstance(data.get("title"), str) and isinstance(data.get("body"), str):
            return [data]
    return []


def _external_chunks(text, limit, *, budget=None):
    """Prefer whole lines, then words. Do not cut a value at either excerpt limit."""
    remaining = len(text) if budget is None else budget
    start = 0
    while start < len(text) and remaining:
        end = min(start + limit, start + remaining, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + 1, end + 1)
            if boundary > start:
                end = boundary
            else:
                # A space can itself be inside a quantity ("12.34 uA"). Also check
                # uninterrupted prose, where there may be no word boundary at all.
                cut = max((m.start() + start for m in re.finditer(r"\s+", text[start:end + 1])
                           if m.start()), default=end)
                for match in _CLAIM_VALUE.finditer(text, start, end + 64):
                    if cut < match.end():
                        prefix = _CLAIM_PREFIX.search(text, max(start, match.start() - 64), match.start())
                        left = prefix.start() if prefix else match.start()
                        if left <= cut:
                            cut = match.end() if match.end() <= end else left
                        break
                if cut <= start:
                    return  # A single quantity cannot fit. Never emit a misleading prefix.
                end = cut
        if chunk := text[start:end].strip():
            yield chunk
            remaining -= len(chunk)
        start = end + (text[end:end + 1] == "\n")


def _external_visibility(row):
    """Accept only portable policy markers, never history bodies or local identifiers."""
    import core_demand
    import core_store

    if not isinstance(row, dict):
        return []
    history = row.get("history")
    entries = [row]
    if isinstance(history, list):
        entries.extend(item for item in history if isinstance(item, dict))
    elif isinstance(history, dict):
        entries.extend(
            item for rows in history.values() if isinstance(rows, list)
            for item in rows if isinstance(item, dict)
        )
    markers = set()
    for item in entries:
        inherited = item.get("provenanceTags", [])
        _need(type(inherited) is list, "存档的保密标记应为列表。")
        direct = item.get("tags", [])
        if item.get("localOnly") is True:
            markers.add("NDA:仅本机")
        labels = [*inherited, *(direct if isinstance(direct, list) else ())]
        for marker in core_store._visibility_markers(t.strip() for t in labels if isinstance(t, str)):
            if marker == "NDA:仅本机":
                markers.add(marker)
            else:
                markers.add("PDK:" + core_demand._pdk_code(marker[4:]))
    return sorted(markers)


def _external_skill_visibility(skill):
    """Native bundles claim their own references before the standalone card parser runs."""
    markers = set(_external_visibility(skill))
    refs = skill.get("references") if isinstance(skill, dict) else None
    if isinstance(refs, dict):
        for name, text in refs.items():
            if not isinstance(name, str) or not name.casefold().endswith(".json") or not isinstance(text, str):
                continue
            try:
                data = json.loads(text.lstrip("\ufeff"))
            except json.JSONDecodeError:
                continue  # Free-form reference text is also allowed.
            except RecursionError:
                raise ValueError("技能参考文件层次过深。") from None
            markers.update(_external_visibility(data))
            for row in _external_json_cards(data):
                markers.update(_external_visibility(row))
    return sorted(markers)


def _external_json_documents(data, rows, local_only_codes):
    """Group only policy-compatible excerpts. One archive can mix public and private cards."""
    import core_context

    groups = {}
    for row in rows or [data]:
        markers = _external_visibility(row)
        if not core_context.is_local_only_card(dict(provenanceTags=markers), local_only_codes):
            groups.setdefault(tuple(markers), []).append(row)
    return [(_external_json_text(group), list(markers)) for markers, group in groups.items()]


def _external_json_text(rows):
    """Never serialize sidecars, references, history, local metadata or withdrawn material."""
    blocks = []
    for row in rows:
        if isinstance(row, str):
            blocks.append(row)
            continue
        if (not isinstance(row, dict) or row.get("bodyOmitted") or row.get("tier") == "retired_trace"
                or row.get("state") == "retired" or row.get("library") == "personal"):
            continue
        content = [row[k] for k in ("description", "body", "text", "markdown", "scope")
                   if isinstance(row.get(k), str)]
        for key, label in (("steps", "步骤"), ("checklist", "核查清单")):
            items = row.get(key)
            if isinstance(items, list):
                lines = ["- " + item for item in items if isinstance(item, str) and item.strip()]
                if lines:
                    content.extend([label, *lines])
        if content:
            if isinstance(row.get("title"), str):
                blocks.append("# " + row["title"])
            blocks.extend(content)
    return "\n".join(blocks)


def _external_note_cards(parsed, text=None):
    """Split plain notes into complete sections and bounded paragraph groups."""
    if text is None:
        text = "\n".join(block["text"] for block in parsed["blocks"])
    heading = re.search(r"(?m)^#[ \t]+(.+)$", text)
    title = heading[1].strip() if heading else posixpath.splitext(parsed["fileName"])[0]
    sections = re.split(r"(?m)^##[ \t]+(.+)$", text)
    if len(sections) == 1 and len(text) < 20:
        return []
    sections[0] = re.sub(r"(?m)^#[ \t]+.+$", "", sections[0], count=1)
    cards = []
    for name, body in zip([title, *sections[1::2]], sections[::2]):
        body = body.strip()
        kind = "decision" if re.search(r"决策|决定|选型|\bdecision\b", name, re.I) else "lesson"
        for number, chunk in enumerate(_external_chunks(body, 6000), 1):
            label = f"{name[:140]} · 第 {number} 段" if len(body) > 6000 else name
            cards.append(dict(kind=kind, title=label, body=chunk))
            if len(cards) > _EXTERNAL_CARD_LIMIT:
                return cards
    return cards


def _external_needs_check(row):
    """Retain review markers even if the user selected a different import partition."""
    import core_intake
    import core_store

    if row.get("needsCheck") or row.get("checkReason") or row.get("reason") == core_store.SPEC_CHECK_REASON:
        return True
    if row.get("kind") != "target":
        return False
    body, scope = row.get("body", ""), row.get("scope", "")
    # Recompute from the target itself. A voltage in the test condition cannot supply its unit.
    target, condition = _split_condition(body)
    return bool(_review_reasons(body) or _missing_condition(scope or condition)
                or core_intake.incomplete_quantity(body, row.get("title", ""))
                or not _NUMBER.search(target)
                or not (_UNIT.search(target) or _RATIO.search(target)))


def _external_card(row, origin, clean):
    import core_store

    # A field allowlist deliberately drops references, state, approvals and local metadata.
    if not isinstance(row, dict) or row.get("bodyOmitted"):
        return
    title, body = clean(row.get("title")), clean(row.get("body"))
    if not title or not body or len(body) > 32000:
        return
    kind = row.get("kind")
    if not isinstance(kind, str) or kind not in core_store._KINDS:
        kind = "lesson"
    scope = clean(row.get("scope"))
    if row.get("tier") == "retired_trace" or row.get("state") == "retired":
        if not scope.startswith(_RETIRED_SCOPE):
            scope = (_RETIRED_SCOPE + " " + scope).strip()
    source = "" if row.get("sourceOmitted") else clean(row.get("source"))
    if not source or "〔已隐去〕" in source or source.startswith(("/", "\\")):
        source = "外部库导入 · " + posixpath.basename(origin)
    tags = row.get("tags")
    tags = [clean(t) for t in tags[:24]] if isinstance(tags, list) else []
    card = dict(kind=kind, title=title[:160], body=body, scope=scope[:2000], source=source[:2000],
                tags=list(dict.fromkeys(t[:40] for t in tags if t)), originFile=origin)
    if markers := _external_visibility(row):
        card["provenanceTags"] = markers
    if _external_needs_check(dict(row, **card)):
        card.update(needsCheck=True, reason=core_store.SPEC_CHECK_REASON)
    if row.get("aiGenerated") is True or row.get("origin") == "worker" or row.get("unverifiedWorkerDraft"):
        card["aiGenerated"] = True
    return card


def inspect_knowledge_entries(raw_entries, *, claimed_paths=(), public_cleaner=None, local_only_codes=()):
    """Return (cards, skipped, source_docs) for an offline preview. No model or store writes."""
    import core_demand
    import core_export
    import core_store
    import core_sysread

    def check(text):
        check_spec_text(text)
        _need(not core_sysread._CREDENTIAL.search(core_sysread.normalized_for_scan(text)), "疑似凭据")

    def clean(value):
        if not isinstance(value, str) or not value.strip():
            return ""
        check(value)
        text = (public_cleaner or core_demand.public_text)(value).strip()
        check(text)
        _need(not core_export._private_material(text), "疑似私有资料")
        return text

    claimed = {path.replace("\\", "/").casefold() for path in claimed_paths}
    entries = [(name.replace("\\", "/"), raw) for name, raw in raw_entries]
    paths = {name.casefold() for name, _ in entries} - claimed
    archive_files = {"readme_知识存档总览.md", core_store.ARCHITECTURE_FILE}
    archive_files.update(f"{i:02d}_{label}.md" for i, (_, label) in enumerate(core_store.ARCHIVE_CATEGORIES, 1))
    cards, skipped, source_docs = [], [], []
    remaining = EXTERNAL_TOTAL_CHARS
    card_limit_reported = False
    for name, raw in entries:
        path = name.casefold()
        folder, base = posixpath.split(path)
        ext = posixpath.splitext(base)[1]
        if (path in claimed or ext not in SUPPORTED_SPEC_EXTS or ":" in path
                or any(not p or p.startswith(".") or p in ("node_modules", "__pycache__") for p in path.split("/"))
                or base in ("thumbs.db", "desktop.ini", "sha256sums.txt", "skill.md")
                or base.endswith(".source.json")):
            continue
        if (base in archive_files and posixpath.join(folder, "archive_manifest.json") in paths
                or base in ("从这里继续.md", "版本与复验.md", "index.json", "architectures.json", core_store.ARCHITECTURE_FILE)
                and posixpath.join(folder, "knowledge.json") in paths):
            continue
        if len(cards) >= _EXTERNAL_CARD_LIMIT:
            if not card_limit_reported:
                skipped.append(dict(file="", reason="已达到 120 张候选卡上限，请分批导入。"))
                card_limit_reported = True
            if not remaining or len(source_docs) == EXTERNAL_DOC_LIMIT:
                break
        origin = "〔已隐去〕"
        try:
            # Check components separately so a relative path after a Chinese
            # directory name is not mistaken for an absolute path in prose.
            origin = "/".join(clean(part) for part in name.split("/"))
            _need(not core_export._private_material(origin), "疑似私有资料")
            if ext == ".json":
                data = json.loads(_spec_bytes(raw))
                if isinstance(data, dict) and data.get("schema") == "aw.design.geometry.v1":
                    skipped.append(dict(file=origin, reason="图纸 JSON 请在「图纸与验证」导入"))
                    continue
                # Check decoded escapes and even omitted rows before previewing any part of the file.
                check(json.dumps(data, ensure_ascii=False))
                rows = _external_json_cards(data)
                # A bundle may declare an additional policy for every entry.
                # Keep it on both the inspected cards and the model excerpts.
                if rows and isinstance(data, dict) and "provenanceTags" in data:
                    markers = _external_visibility(dict(provenanceTags=data["provenanceTags"]))
                    if markers:
                        rows = [dict(row, provenanceTags=sorted(set(markers).union(_external_visibility(row))))
                                if isinstance(row, dict) else dict(text=row, provenanceTags=markers) for row in rows]
                documents = _external_json_documents(data, rows, local_only_codes)
            else:
                parsed = parse_spec_document(name, raw)
                check(parsed["text"])
                # Sanitize before splitting, so a path or credential cannot straddle a chunk boundary.
                if parsed["truncated"] and ext in (".md", ".txt"):
                    text = clean(_plain_spec_text(_spec_bytes(raw)))
                else:
                    text = clean("\n".join(block["text"] for block in parsed["blocks"]))
                documents = [(text, [])]
            for document, markers in documents:
                if not remaining or len(source_docs) == EXTERNAL_DOC_LIMIT:
                    break
                if ext == ".json":
                    document = clean(document)
                if not document:
                    continue
                heading = re.search(r"(?m)^#{1,6}[ \t]+(.+)$", document)
                title = (heading[1].strip() if heading else "") or posixpath.splitext(posixpath.basename(origin))[0]
                title = clean(title[:160])[:160] or "外部文档"
                for excerpt in _external_chunks(document, EXTERNAL_EXCERPT_CHARS, budget=remaining):
                    excerpt = clean(excerpt)
                    if not excerpt:
                        continue
                    source_docs.append(dict(docId=f"DOC-{len(source_docs) + 1:02d}", title=title,
                                            originFile=origin, chars=len(excerpt), excerpt=excerpt,
                                            **({"provenanceTags": markers} if markers else {})))
                    remaining -= len(excerpt)
                    if not remaining or len(source_docs) == EXTERNAL_DOC_LIMIT:
                        break
            if len(cards) == _EXTERNAL_CARD_LIMIT:
                continue
            if ext != ".json":
                organized = organize_spec_document(parsed, mode="cards_only")
                rows = organized["candidateCards"]
                if len(organized["metrics"]) > sum(row["kind"] == "target" for row in rows):
                    skipped.append(dict(file=origin, reason="单份文档最多生成 24 张候选卡，部分指标未列出，请分批导入。"))
                # The parser's own truncation marker can create a question even for a plain note.
                if ext in (".md", ".txt") and (
                    not rows or any(len(row["body"]) > 6000 for row in rows)
                    or parsed["truncated"] and all(row["kind"] == "question" for row in rows)
                ):
                    rows = _external_note_cards(parsed, text)
            staged = []
            for row in rows:
                if card := _external_card(row, origin, clean):
                    if len(cards) + len(staged) == _EXTERNAL_CARD_LIMIT:
                        skipped.append(dict(file=origin, reason="部分条目超过 120 张候选卡上限，请分批导入。"))
                        card_limit_reported = True
                        break
                    staged.append(dict(index=len(cards) + len(staged), **card))
            if not staged:
                skipped.append(dict(file=origin, reason="未识别到可导入的知识卡或规格条目。"))
            cards.extend(staged)
        except (ValueError, RecursionError, ArithmeticError, LookupError) as exc:
            # Never echo parser messages, which can include rejected source data.
            reason = ("疑似含密钥或私有资料，请先脱敏。" if re.search(r"密钥|凭据|口令|私有", str(exc))
                      else "文件内容或格式无效，请核对原件。")
            skipped.append(dict(file=origin, reason=reason))
    return cards, skipped, source_docs
