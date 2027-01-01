#!/usr/bin/env python3
"""只读提取单层网表，或按 AW 工作台约定检查、裁剪、标注几何 JSON。"""
import argparse
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from urllib.parse import quote

SCHEMA = "aw.design.geometry.v1"
MAX_PRIMITIVES = 30000
DEVICE_KEYS = ("w", "l", "m", "nf", "fingers", "r", "c", "res", "cap", "mult", "wf", "wt")
META = {"libCellView": 240, "designPath": 512, "geometryFile": 240,
        "wavePath": 512, "waveFile": 240, "simCondition": 240, "verifyHint": 500}
BAD_SINGLE_LINE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
BAD_GEOMETRY_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def warn(data, message):
    print("警告 (warning):", message, file=sys.stderr)
    if data is not None:
        data.setdefault("warnings", []).append(message)


def unique_keys(items):
    result = {}
    for k, v in items:
        require(k not in result, f"JSON 键重复：{k}")
        result[k] = v
    return result


def finite(x):
    return type(x) in (int, float) and math.isfinite(x)


def scalar(x):
    return x is None or isinstance(x, str) or finite(x)


def check_params(params):
    require(type(params) is dict and all(type(x) in (str, int) or (type(x) is float and math.isfinite(x))
                                         for x in params.values()), "params 需要文字或有限数值的参数字典")


def check_tree(obj, depth=0, is_params=False):
    """Also apply the limits in design_gate._geometry to opaque extra fields."""
    require(depth <= 24, "JSON 嵌套过深")
    if is_params:
        check_params(obj)
    if isinstance(obj, dict):
        for k in obj:
            require(k.strip() and len(k) <= 256 and not BAD_SINGLE_LINE.search(k), "几何字段名无效")
        return 1 + sum(check_tree(v, depth + 1, not is_params and k == "params") for k, v in obj.items())
    if isinstance(obj, list):
        return 1 + sum(check_tree(x, depth + 1) for x in obj)
    if isinstance(obj, str):
        require(len(obj) <= 65536 and not BAD_GEOMETRY_TEXT.search(obj), "几何文本过长或含非法字符")
    if type(obj) is int:
        require(abs(obj) < 2**53, "几何整数超出浏览器精确范围")
    return 1


def records(obj, key):
    rows = obj.get(key, [])
    require(isinstance(rows, list) and all(isinstance(x, dict) for x in rows),
            f"{key} 必须是对象数组")
    for row in rows:
        labels(row)
    return rows


def labels(obj):
    require(scalar(obj.get("name")) and scalar(obj.get("net")) and scalar(obj.get("unit")),
            "name/net/unit 仅接受文字或有限数值")


def point(p, n=2):
    return isinstance(p, list) and len(p) == n and all(finite(x) and abs(x) <= 1e12 for x in p)


def box(obj):
    b = obj.get("bbox")
    require(point(b, 4) and b[0] <= b[2] and b[1] <= b[3], "bbox 需要 [左, 下, 右, 上]")
    return b


def check_shape(obj):
    typ = obj.get("type")
    if typ in ("rect", "ellipse"):
        box(obj)
    elif typ == "label":
        require(point(obj.get("at")) and isinstance(obj.get("text"), str), "文字缺少 at 或 text")
    elif typ in ("polygon", "line", "path"):
        pts = obj.get("points")
        require(isinstance(pts, list) and len(pts) >= (3 if typ == "polygon" else 2)
                and all(point(p) for p in pts), "线段或多边形坐标不完整")
    else:
        raise ValueError(f"不支持的图元：{typ}")
    require(scalar(obj.get("layer")) and scalar(obj.get("purpose")), "图层和用途须为标量")


def check_wave(w):
    """Keep an existing AW wave summary intact only if its samples verify the stated extrema."""
    require(isinstance(w, dict) and w.get("schema") == "aw.core.wave.v1" and w.get("unit") == "s"
            and isinstance(w.get("digest"), str) and re.fullmatch("[a-f0-9]{64}", w["digest"]),
            "内嵌波形摘要格式错误，请单独导入 CSV")
    t = w.get("t")
    require(isinstance(t, list) and type(w.get("count")) is int
            and 2 <= len(t) <= min(w["count"], 600) and w["count"] <= 100000
            and all(finite(x) for x in t) and all(a < b for a, b in zip(t, t[1:])), "波形时间无效")
    series = records(w, "series")
    require(1 <= len(series) <= 8, "波形需要 1 至 8 个通道")
    names = set()
    for s in series:
        require(isinstance(s.get("name"), str), "波形通道缺少名称")
        key = unicodedata.normalize("NFKC", s["name"].strip()).casefold()
        require(key and key not in names, "波形通道名称为空或重复")
        names.add(key)
        v = s.get("values")
        require(isinstance(v, list) and len(v) == len(t) and all(finite(x) for x in v)
                and all(finite(s.get(k)) for k in ("atMin", "atMax", "min", "max", "final"))
                and s["final"] == v[-1] and s["atMin"] in t and s["atMax"] in t
                and s["min"] == min(v) == v[t.index(s["atMin"])]
                and s["max"] == max(v) == v[t.index(s["atMax"])], "波形摘要与采样点不符")


def fill_ids(view, devices):
    """Give unnumbered OA objects viewer anchors stable across layer filtering."""
    objects = devices + [s for owner in (view, *devices) for s in records(owner, "shapes")]
    used = set()
    for obj in objects:
        ident = obj.get("id")
        if ident is None:
            continue
        require(isinstance(ident, str) or type(ident) is int, "图元或实例 id 须为文本或整数")
        key = str(ident).strip()
        if key:
            require(key not in used, f"同一视图内图元或实例 id 重复：{key}")
            used.add(key)
    sequence = {}
    for obj in objects:
        if obj.get("id") is not None and str(obj["id"]).strip():
            continue
        key = str(obj.get("name") or "").strip()
        if not key:
            raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
            key = "aw-" + hashlib.sha256(raw).hexdigest()[:16]
        candidate = key
        while candidate in used:
            sequence[key] = sequence.get(key, 1) + 1
            candidate = f"{key}-{sequence[key]}"
        obj["id"] = candidate
        used.add(candidate)


def normalize(data, layers, limit):
    require(isinstance(data, dict) and data.get("schema") == SCHEMA, f"需要 {SCHEMA}")
    require(isinstance(data.get("warnings", []), list), "warnings 应为数组")
    labels(data)
    if "wave" in data:
        check_wave(data["wave"])

    # Preserve devices (and therefore pin connectivity) ahead of decorative shapes.
    remaining = limit
    total = filtered = 0
    groups = []
    for name in ("schematic", "layout"):
        if name not in data:
            continue
        v = data[name]
        require(isinstance(v, dict), f"{name} 需要视图对象")
        labels(v)
        b = box(v)
        require(b[0] < b[2] and b[1] < b[3], f"{name} 视图边界面积须为正")
        records(v, "terminals")
        devices = records(v, "instances")
        # Check even objects that will be clipped or filtered out.
        for inst in devices:
            check_params(inst.get("params", {}))
            for key in DEVICE_KEYS:
                require(scalar(inst.get(key)), f"实例参数 {key} 须为标量")
        fill_ids(v, devices)
        total += len(devices)
        v["instances"] = devices[:remaining]
        remaining -= len(v["instances"])
        for inst in v["instances"]:
            box(inst)
            inst.setdefault("params", {})
            for pin in records(inst, "pins"):
                xy = [pin.get("x"), pin.get("y")]
                require(xy == [None, None] or point(xy), "引脚必须同时提供 x、y 或均留空")
        for owner in [v, *v["instances"]]:
            if "shapes" not in owner:
                continue
            shapes = owner["shapes"]
            if layers and name == "layout":
                before = len(shapes)
                shapes = [s for s in shapes if str(s.get("layer", "")).casefold() in layers]
                filtered += before - len(shapes)
            total += len(shapes)
            groups.append((owner, shapes))
    for owner, shapes in groups:
        owner["shapes"] = shapes[:remaining]
        for s in owner["shapes"]:
            check_shape(s)
        remaining -= len(owner["shapes"])
    if filtered:
        warn(data, f"图层过滤已排除 {filtered} 个版图图元，请核对未展示的连接。")
    if total > limit:
        warn(data, f"已按上限裁剪至 {limit} 个图元及实例，范围不完整。请分层或分单元导出。")
    require(remaining < limit or "wave" in data, "没有可审阅图元，请核对图层及输入")


def reject_nested_sources(value, depth=0):
    if isinstance(value, dict):
        require("expectedLocalSource" not in value, "几何输入不允许包含 expectedLocalSource")
        require(not depth or not {"localSource", "sourceMeta"}.intersection(value),
                "不允许嵌套的 localSource / sourceMeta，请将本机定位信息移至顶层")
        value = value.values()
    elif not isinstance(value, list):
        return
    for child in value:
        reject_nested_sources(child, depth + 1)


def source_field(key, value):
    require(isinstance(value, str) and len(value.strip()) <= META[key] and not BAD_SINGLE_LINE.search(value),
            f"{key} 须为不含控制字符且不超过 {META[key]} 字的文本")
    return value.strip()


def metadata(data, args):
    meta = {}
    for field in ("sourceMeta", "localSource"):
        source = data.pop(field, {})
        require(isinstance(source, dict), f"{field} 需要字段字典")
        meta.update({k: source_field(k, v) for k, v in source.items() if k in META})
    meta["geometryFile"] = source_field("geometryFile", args.out.name)
    meta.update({k: source_field(k, getattr(args, k)) for k in META if getattr(args, k, None) is not None})
    return {k: v for k, v in meta.items() if v}


# Single-level text parser. Never evaluate parameter expressions, follow includes,
# read model files, expand subcircuits or invent port directions.
ASSIGN = re.compile(r"(?P<key>[\w.$:]+)\s*=(?!=)|\$\[(?P<model>[^\]]+)\]")
LANGUAGE = re.compile(r"simulator\s+lang\s*=\s*(spectre|spice)\b", re.I)
SUBCKT = re.compile(r"(?:inline\s+)?subckt\b", re.I)
SPICE_VALUE = re.compile(r"[+\-.\d{'\"$]|(?:dc|ac|pwl|pulse|sin|exp|sffm)\b|[rcl]=", re.I)
TRANSIENT_SOURCE = re.compile(r"(?:pulse|pwl|sin|exp|sffm)\s*\(", re.I)
SPICE_AREA = re.compile(r"""[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?(?:meg|mil|[tgkmunpfaµμ])?
                         | \{.*\} | '.*' | ".*" | \(.*\)""", re.I | re.X)
PASSIVE = {"r": "resistor", "c": "capacitor", "l": "inductor"}
TWO_PIN = {**PASSIVE, "v": "vsource", "i": "isource", "d": "diode"}
MOS_PREFIXES = ("nmos", "pmos", "mos", "nch", "pch")
SPECTRE_MOS_PREFIXES = MOS_PREFIXES + ("mn", "mp", "fet", "nfet", "pfet")
JFET_PREFIXES = ("jfet", "njf", "pjf")
SPECTRE_BLOCK = re.compile(r"[_.-](?:ldo|core|driver|switch|bandgap|amp|buf|cell|block|top)")
DIRECTIVES = set("simulator include ahdl_include parameters parameter global save saveoptions "
                 "model section endsection library endl real alter export nodeset ic info "
                 "statistics process mismatch correlate functions assert tran ac dc".split())
SPECTRE_CONTROLS = DIRECTIVES | set(
    "noise xf pz pss pac pnoise pxf psp stb dcmatch sp envlp hb hbnoise hbsp tdr sens "
    "check paramset qpss qpac qpnoise qpxf qpsp "
    "montecarlo sweep altergroup checklimit reliability realtimetuning options".split())


def outer_indices(text, stack=None, *, comments=False):
    """Yield outer delimiters. Comments also delimit inside unquoted pin lists."""
    stack = [] if stack is None else stack
    closing = {"(": ")", "{": "}", "[": "]", '"': '"', "'": "'"}
    escaped = False
    for i, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif stack and char == stack[-1]:
            stack.pop()
            if not stack and char == ")":
                yield i
        elif stack and stack[-1] in ("'", '"'):
            continue
        elif char in closing:
            stack.append(closing[char])
        elif not stack or (comments and char in ";/"):
            yield i


def dollar_comment(line, i=0):
    # Let even an incomplete $[MODEL] reach the delimiter check.
    return (line[i] == "$" and (not i or line[i - 1].isspace())
            and not line.startswith("$[", i) and not ASSIGN.match(line, i))


def statements(text, dialect, start_line=1, *, check=None):
    """A leading + continues SPICE lines but is an operator after a Spectre backslash."""
    pending, stack = [], []
    backslash = False
    continuation_line = delimiter_line = statement_line = 0
    for number, raw in enumerate(text.splitlines(), start_line):
        if check and number % 1024 == 0:
            check()  # Also bound long comments and multi-line continuations.
        line = raw.strip()
        if not line:
            continue
        if not (stack and stack[-1] in ("'", '"')):
            if line.upper().startswith("*.PININFO"):
                line = line[1:]  # CDL encodes explicit port directions in a special comment.
            if line.startswith("*") and not (backslash and dialect == "spectre"):
                continue
            if line.startswith(("//", ";")) or dollar_comment(line):
                continue
        # Scan for comments before deciding whether this line is a standalone
        # subckt opening brace. The scan mutates the delimiter stack.
        starts_new = bool(pending) and not backslash and not stack and not line.startswith("+")
        leading_plus = line.startswith("+") and (not backslash or dialect == "spice")
        if leading_plus:
            line = line[1:].lstrip()
        if not stack:
            delimiter_line = number
        for i in outer_indices(line, stack, comments=True):
            if line.startswith((";", "//"), i) or dollar_comment(line, i):
                line = line[:i].rstrip()
                break
        if not line:
            if leading_plus:
                continuation_line = number
            continue
        if starts_new:
            statement = " ".join(pending)
            lang = LANGUAGE.match(statement)
            if lang:
                dialect = lang[1].lower()
            elif dialect == "spectre" and SUBCKT.match(statement) and line == "{":
                stack.clear()
                continue  # Keep the subckt header pending until its first device.
            if check:
                check(1)  # Language switches also consume a logical statement.
            if not lang:
                yield dialect, statement, statement_line
            pending = []
        if not pending:
            statement_line = number
        # Group a braced Spectre control as a single statement. A subckt
        # definition has its own body, whose devices must stay separate.
        if (dialect == "spectre" and stack == ["}"] and line.endswith("{")
                and SUBCKT.match(pending[0] if pending else line)):
            stack.clear()
            line = line[:-1].rstrip()
        backslash = line.endswith("\\")
        continuation_line = number if backslash or line.endswith("+") else 0
        pending.append(line[:-1].rstrip() if backslash else line)
    if continuation_line:
        raise ValueError(f"网表第 {continuation_line} 行的续行符后缺少内容")
    if stack:
        raise ValueError(f"网表第 {delimiter_line} 行起的分隔符未闭合，缺少 {stack[-1]}")
    if pending:
        statement = " ".join(pending)
        if check:
            check(1)
        if not LANGUAGE.match(statement):
            yield dialect, statement, statement_line


def assignments(line, *, dialect="spice", allow_off=False, subckt=False):
    hits = []
    for i in outer_indices(line):
        if i == 0 or line[i - 1].isspace() or line[i - 1] == ",":
            match = ASSIGN.match(line, i)
            if match:
                hits.append(match)
    prefix = line[:hits[0].start()] if hits else line
    params = {}
    cdl_model = None
    for i, hit in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(line)
        value = line[hit.end():end].strip().rstrip(",").rstrip()
        if hit["model"]:  # CDL $[MODEL] may occur before or after $KEY attributes.
            cdl_model = (len(words(prefix)), hit["model"])
            if not subckt:
                params["model"] = hit["model"]
            prefix += " " + value
        else:
            require(value, f"{hit['key']} 缺少参数值")
            if allow_off and i == len(hits) - 1:
                # A trailing OFF flag belongs to the device, not the value.
                fields = value.rsplit(None, 1)
                if (len(fields) == 2 and fields[1].lower() == "off"
                        and fields[0][-1] not in "+-*/%^=<>!&|?:~"):  # e.g. en ? ON : OFF
                    value, params["off"] = fields[0], "OFF"
            key = hit["key"]
            if subckt and key.lower().startswith("params:"):
                key = key[7:]
            if dialect == "spice" and not (subckt and key.lower() == "model"):
                key = key.lower()
            if dialect == "spectre":
                require(key not in params, f"重复参数赋值：{hit['key']}")
            params[key] = value
    return prefix.strip(), params, cdl_model


def words(s):
    parts, begin = [], 0
    for i in outer_indices(s):
        if s[i].isspace() or s[i] == ",":
            if i > begin:
                parts.append(s[begin:i])
            begin = i + 1
    if begin < len(s):
        parts.append(s[begin:])
    return [w for w in parts if w.lower() not in ("/", "params:")]


def pin_list(prefix, dialect):
    """Split name (pins) tail at the outer closing paren, preserving bus indices."""
    start = re.match(r"^([^\s(]+)(\s*)\(", prefix)
    if not start:
        return None
    end = next((i for i in outer_indices(prefix) if prefix[i] == ")"), None)
    if end is None:
        return None
    pins = words(prefix[start.end():end])
    tail = words(prefix[end + 1:])
    if not start[2] and len(pins) == 1:
        if tail and tail[0].startswith("(") and tail[0].endswith(")"):
            return prefix[:end + 1], words(tail[0][1:-1]), tail[1:]  # M_DRV(0) (d g s b) nch
        if dialect == "spice" and len(tail) > 1:
            return None  # M_DRV(0) d g s b nch
    return start[1], pins, tail


def name_key(name, dialect):
    return name.casefold() if dialect == "spice" else name


@dataclass
class Circuit:
    dialect: str
    name: str = ""
    ports: list = field(default_factory=list)
    directions: dict = field(default_factory=dict)
    body: list = field(default_factory=list)


def find_cell(cells, name, dialect):
    # Prefer a declaration in the caller's language, then try the other
    # section using that declaration's own name comparison rules.
    other = "spectre" if dialect == "spice" else "spice"
    return cells.get((dialect, name_key(name, dialect))) or cells.get((other, name_key(name, other)))


def spice_title(first):
    """Allow common titleless snippets, even if the engineer appended .END."""
    line = first.strip()
    if not line or line.startswith((".", "*", ";", "$", "//")) or LANGUAGE.match(line) or SUBCKT.match(line):
        return False
    parts = words(line)
    # A named diode or voltage-controlled switch can lack both a numeric
    # suffix and a numeric value, e.g. DC OUT VDD DCLAMP.
    if parts and line[0].lower() in "ds":
        model = 3 if line[0].lower() == "d" else 5
        if len(parts) > model and ("0" in parts[1:model] or parts[model].lower().startswith(line[0].lower())):
            return False
    if parts and line[0].lower() in "xmqrclvidj":
        if any(c.isdigit() for c in parts[0]):
            return False
        if line[0].lower() in "mq" and len(parts) >= 5:
            # Named devices such as Mpass often lack a numerical instance
            # suffix. Require a model, ground node or parameter, since prose
            # titles ("My first ...") can have the same number of words.
            return not ("0" in parts[1:5] or ASSIGN.search(line) or
                        any(re.match(r"(?i)(?:[np](?:mos|ch)|npn|pnp)", v) for v in parts[4:6]))
        if len(parts) >= 4 and SPICE_VALUE.match(parts[3]):
            if line[0].lower() in PASSIVE and re.fullmatch(r"[\d.]+[muµnk]?[VA]", parts[3], re.I):
                return True  # e.g. "RC filter test 1.2V"
            return False
    return True


def sections(text, dialect):
    top = current = Circuit(dialect)
    cells = {}
    subckt_line = 0
    control = skipped_title = False
    # A complete SPICE deck has a title on its first physical line.
    if dialect == "spice" and re.search(r"(?im)^\s*\.end\b", text):
        first, _, rest = text.partition("\n")
        if spice_title(first):
            text = rest
            skipped_title = True
    for dialect, line, number in statements(text, dialect, start_line=2 if skipped_title else 1):
        if dialect == "spectre":
            line = re.sub(r"^inline\s+subckt\s+", "subckt ", line, flags=re.I)
        head, *tail = line.split(maxsplit=1)
        if head.lower() in (".control", ".endc"):
            control = head.lower() == ".control"
            continue
        if control:
            continue
        # Bare SPICE names, even DC, IC and SAVE, denote instances.
        if dialect == "spice" and not head.startswith("."):
            current.body.append((dialect, line))
            continue
        tag = head.lower().lstrip(".")
        if tag == "subckt":
            header, _, _ = assignments(tail[0] if tail else "", dialect=dialect)
            group = pin_list(header, dialect)
            parts = [group[0], *group[1], *group[2]] if group else words(header)
            require(parts and current is top, "子电路头为空或含嵌套定义，请导出独立单元")
            name = parts[0]
            key = (dialect, name_key(name, dialect))
            require(key not in cells, f"子电路重复定义：{name}")
            current = cells[key] = Circuit(dialect, name, parts[1:])
            subckt_line = number
        elif tag == "pininfo" and tail:
            for item in words(tail[0]):
                pin, _, code = item.rpartition(":")
                direction = {"I": "input", "O": "output", "B": "inputOutput"}.get(code.upper())
                if pin and direction:
                    current.directions[pin] = direction
        elif tag == "ends" or (dialect == "spectre" and line == "}"):
            current = top
        elif tag == "end":
            break
        elif dialect == "spectre" and (tag in SPECTRE_CONTROLS or line.startswith("{")):
            continue
        elif not line.startswith("."):
            current.body.append((dialect, line))
    require(current is top, f"网表第 {subckt_line} 行的子电路 {current.name} 未闭合，缺少 ends 或 .ends")
    return top, cells, skipped_title


def transistor_tail(name, tokens, params, diagnostics):
    """Keep explicit named values when the same parameter is also positional."""
    key = "m" if name[0].lower() == "m" else "area"
    multiplier_seen = False
    for token in tokens:
        if token.lower() == "off":
            params["off"] = "OFF"
        elif not multiplier_seen and SPICE_AREA.fullmatch(token):
            params.setdefault(key, token)
            multiplier_seen = True
        else:
            warn(diagnostics, f"{name} 未识别的位置参数 {token}，请回原网表核对。")


def warn_ambiguous_bulk(name, bulk, master, diagnostics):
    if (bulk.lower().startswith(SPECTRE_MOS_PREFIXES)
            and not master.lower().startswith(SPECTRE_MOS_PREFIXES)):
        warn(diagnostics, f"{name} 的 {bulk} 可能是衬底或三脚模型，{master} 可能是位置参数。"
                          "请用括号标出引脚后重试。")


def spice_model_name(token):
    # A model may start with a process voltage (e.g. 5vpoly), but a pure
    # multiplier or the '+' in a spaced expression cannot be a model.
    return bool(re.fullmatch(r"[\w$][\w.$:+-]*", token)) and not SPICE_AREA.fullmatch(token)


def five_pin_mos(args, model):
    """Recognize D G S B SUB without consuming a multiplier or OFF as a pin."""
    if model:
        if len(args) < 5 or any(t.lower() == "off" or SPICE_AREA.fullmatch(t) for t in args[:5]):
            return False
        tail = args[5:]
    else:
        if len(args) < 6 or args[5].lower() == "off" or not spice_model_name(args[5]):
            return False
        tail = args[6:]
    values = [t for t in tail if t.lower() != "off"]
    return not values or (len(values) == 1 and SPICE_AREA.fullmatch(values[0]) is not None)


def spice_device(name, args, params, *, pin_count=None, diagnostics=None):
    k = name[0].lower()
    model = params.get("model")
    if k in "qd" and len(args) > (pin_count or 0) and args[-1].lower() == "off":
        args.pop()
        params["off"] = "OFF"
    if k == "s" and len(args) >= (4 if model else 5):
        # Sname n+ n- nc+ nc- model [ON|OFF]
        rest = args[4:] if model else args[5:]
        if rest:
            if len(rest) != 1 or rest[0].lower() not in ("on", "off"):
                return None, []
            params[rest[0].lower()] = rest[0].upper()
        return model or args[4], args[:4]
    if k in ("q", "d"):
        # Both devices accept model [area] [OFF]. A parenthesized pin list
        # settles the BJT substrate ambiguity, even for numeric model names.
        count = pin_count or (3 if k == "q" else 2)
        if k == "q" and len(args) >= 4:
            bracketed = args[3].startswith("[") and args[3].endswith("]")
            has_sub = len(args) >= 5 and (bracketed or not SPICE_AREA.fullmatch(args[4]))
            if pin_count is None and (model or has_sub):
                count = 4  # C B E SUB model [area]
            if count == 4 and bracketed:
                args[3] = args[3][1:-1]
        if len(args) < count:
            return None, []
        rest = args[count:]
        master = model or (rest.pop(0) if rest else TWO_PIN.get(k))
        if rest:
            params.setdefault("area", rest[0])
        return master, args[:count]
    if k in ("m", "j"):
        count = pin_count or 3
        if not pin_count and k == "m" and len(args) >= (4 if model else 5):
            # An explicit pin list disambiguates numeric model and bulk names.
            if model:
                three_pin = args[3].lower() == "off"
            else:
                three_pin = args[4].lower() == "off" or (
                    args[3].lower().startswith(SPECTRE_MOS_PREFIXES) and SPICE_AREA.fullmatch(args[4]))
            if not three_pin:
                count = 5 if five_pin_mos(args, model) else 4
                if count == 4 and not model:
                    warn_ambiguous_bulk(name, args[3], args[4], diagnostics)
        rest = args[count:]
        master = model or (rest.pop(0) if rest else None)
        if master and len(args) >= count:
            transistor_tail(name, rest, params, diagnostics)
            return master, args[:count]
    if k in TWO_PIN and len(args) >= 2:
        master = model or TWO_PIN[k]
        count = pin_count or 2
        if k in PASSIVE and len(args) >= 3:
            bracketed = args[2].startswith("[") and args[2].endswith("]")
            # A bare MODEL VAL pair after two pins is still a two-pin device.
            # A separate CDL model or a fifth field disambiguates the substrate.
            if pin_count is None and (
                    bracketed
                    or (model and len(args) == 4 and not SPICE_AREA.fullmatch(args[2])
                        and SPICE_AREA.fullmatch(args[3]))
                    or (not model and len(args) == 5 and spice_model_name(args[3])
                        and SPICE_AREA.fullmatch(args[4]))):
                count = 3
            if count == 3 and bracketed:
                args[2] = args[2][1:-1]
        rest = args[count:]
        if k in PASSIVE and not rest and k not in params and not model:
            return None, []
        if rest and k in PASSIVE:
            if k not in params:
                if (not model and len(rest) == 2
                        and (spice_model_name(rest[0]) if count == 3 else not SPICE_VALUE.match(rest[0]))
                        and SPICE_AREA.fullmatch(rest[1])):
                    master = rest.pop(0)  # R1 (A B) rppoly 10k
                params[k] = " ".join(rest)
            elif not model:
                master = rest[0]
        elif rest and k in ("v", "i"):
            if rest[0].lower() == "dc":
                rest.pop(0)
            if rest:
                value = " ".join(rest)
                dc = len(rest) == 1 and not TRANSIENT_SOURCE.match(value)
                params[k + "dc" if dc else "source"] = value
        return master, args[:count]
    return None, []


def device(line, cells, dialect, diagnostics=None, *, numeric_substrates=None):
    kind = line[0].lower()
    subckt = dialect == "spice" and kind == "x"
    prefix, params, cdl_model = assignments(
        line, dialect=dialect, subckt=subckt, allow_off=kind in "mj" or (dialect == "spice" and kind in "qd"))
    match = pin_list(prefix, dialect)
    if subckt:
        # MODEL= is an ordinary X instance parameter. Only $[master] marks
        # a CDL master, otherwise the positional master follows the pins.
        if match:
            name, nets, tail = match
            master = cdl_model[1] if cdl_model else (tail[0] if tail else None)
        else:
            parts = words(prefix)
            if not parts:
                return None
            name = parts[0]
            boundary, master = cdl_model or (-1, parts[-1])
            nets = parts[1:boundary]
    elif match:
        name, nets, parts = match
        if dialect == "spice" and ((kind in TWO_PIN and len(nets) == 2)
                                   or (kind in PASSIVE and len(nets) == 3)
                                   or (kind == "s" and len(nets) == 4)
                                   or (kind in "qm" and len(nets) in (3, 4))
                                   or (kind == "m" and len(nets) == 5)
                                   or (kind == "j" and len(nets) == 3)):
            master, nets = spice_device(name, nets + parts, params, pin_count=len(nets),
                                        diagnostics=diagnostics)
        elif parts:
            master = parts[0]
            if kind in "mj":
                transistor_tail(name, parts[1:], params, diagnostics)
        elif dialect == "spice":
            master = params.get("model")  # CDL $[MODEL] was consumed by assignments().
        else:
            return None
    else:
        parts = words(prefix)
        if not parts:
            return None
        name = parts[0]
        if dialect == "spectre":
            if len(parts) > 1 and parts[-1].startswith("{"):
                parts.pop()  # Named sweep/control with an inline block.
            # Spectre instance prefixes are arbitrary. A transistor-like net
            # name alone cannot disambiguate an external subcircuit.
            master, nets = parts[-1], parts[1:-1]
            if (kind in "mj" and not find_cell(cells, master, dialect)
                    and not SPECTRE_BLOCK.search(master.lower())
                    and master.lower() not in TWO_PIN.values() and master.lower() not in SPECTRE_CONTROLS):
                prefixes = SPECTRE_MOS_PREFIXES if kind == "m" else JFET_PREFIXES
                for count in ((4, 3) if kind == "m" else (3,)):
                    if len(parts) <= count + 2:
                        continue
                    candidate = parts[count + 1].casefold()
                    tail = parts[count + 2:]
                    if SPECTRE_BLOCK.search(candidate) or candidate == "off" or SPICE_AREA.fullmatch(candidate):
                        continue
                    flags = [t.lower() == "off" or bool(SPICE_AREA.fullmatch(t)) for t in tail]
                    if not all(flags):
                        if not candidate.startswith(prefixes):
                            continue
                        warn(diagnostics, f"{name} 的 {' '.join(tail)} 有歧义，暂以 {master} 为模型，请用括号标出引脚。")
                        break
                    master, nets = parts[count + 1], parts[1:count + 1]
                    if count == 4:
                        warn_ambiguous_bulk(name, nets[-1], master, diagnostics)
                    transistor_tail(name, tail, params, diagnostics)
                    break
        else:
            pin_count = None
            if cdl_model:
                model_index = cdl_model[0]
                # Everything before $[MODEL] after the instance name is a node,
                # except a passive's optional value (A B [SUB] value $[MODEL]).
                pin_count = model_index - 1
                if kind in PASSIVE:
                    if (model_index == len(parts) >= 4 and parts[3] != "0"
                            and SPICE_AREA.fullmatch(parts[3]) and kind not in params):
                        pin_count = 2
                        if (numeric_substrates is not None and len(parts) == 5
                                and parts[3].isdecimal() and SPICE_AREA.fullmatch(parts[4])):
                            numeric_substrates.append((name, parts[3], parts[4]))
                    else:
                        pin_count = min(pin_count, 3)
            master, nets = spice_device(name, parts[1:], params, pin_count=pin_count, diagnostics=diagnostics)
    if not master or not nets:
        return None
    if dialect == "spectre" and kind in "vi" and len(nets) == 2 and TRANSIENT_SOURCE.match(master):
        params["source"] = master
        master = TWO_PIN[kind]
    model = master.casefold()
    # Spectre instance initials have no device semantics, including X.
    spice_kind = name[0].lower() if dialect == "spice" else None
    mos_prefixes = SPECTRE_MOS_PREFIXES if dialect == "spectre" else MOS_PREFIXES
    # External Spectre blocks can share a transistor model prefix. Preserve
    # positional pins unless the port count and master both fit a transistor.
    infer_transistor = (len(nets) in (3, 4) and not SPECTRE_BLOCK.search(model)
                        if dialect == "spectre" else spice_kind != "x")
    pins = []
    if dialect == "spectre" and model in TWO_PIN.values():
        # A different language's subckt must not shadow a native primitive.
        cell = cells.get(("spectre", master))
    elif dialect == "spectre" or spice_kind == "x":
        cell = find_cell(cells, master, dialect)
    else:
        cell = None
    if cell:
        master, pins = cell.name, cell.ports
        require(len(pins) == len(nets), f"{name} 的接线数和 {master} 端口数不同")
    elif dialect == "spectre" and model in SPECTRE_CONTROLS:
        return None
    elif spice_kind == "s" and len(nets) == 4:
        pins = ["P", "N", "CP", "CN"]
    elif spice_kind in PASSIVE and len(nets) == 3:
        pins = ["P", "N", "SUB"]
    elif model in TWO_PIN.values() or (spice_kind in TWO_PIN and len(nets) == 2):
        pins = ["P", "N"]
    elif spice_kind == "j" or (dialect == "spectre" and infer_transistor and len(nets) == 3
                               and model.startswith(JFET_PREFIXES)):
        pins = ["D", "G", "S"]
    elif spice_kind == "m" or (infer_transistor and model.startswith(mos_prefixes)):
        pins = ["D", "G", "S", "B", "SUB"]
    elif spice_kind == "q" or (infer_transistor and model.startswith(("bjt", "npn", "pnp"))):
        pins = ["C", "B", "E", "SUB"]
    if (cell or model not in TWO_PIN.values()) and not (subckt and any(k.lower() == "model" for k in params)):
        params.setdefault("model", master)
    channels = [{"name": pins[i] if i < len(pins) else f"P{i+1}", "net": net}
                for i, net in enumerate(nets)]
    return {"id": name, "name": name, "master": master, "params": params, "pins": channels}


def arrange(devices, terminals, limit):
    # Each pin has its own labelled net stub. The viewer joins *only* equal net names.
    # No arbitrary routing or crossings between blocks imply physical connections.
    # Build at most one extra pair of stubs; normalize() reports the clipping.
    shown = devices[:limit]
    cols = max(1, math.ceil(math.sqrt(len(shown) / 1.5)))
    rows = math.ceil(len(shown) / cols)
    height = max(112, 40 + 26 * max((len(d["pins"]) + 1) // 2 for d in shown))
    shapes = []
    for i, inst in enumerate(shown):
        x = i % cols * 400 + 122
        y = (rows - 1 - i // cols) * (height + 52) + 26
        inst["bbox"] = [x, y, x + 156, y + height]
        pins = inst["pins"]
        split = (len(pins) + 1) // 2
        seen_pins = set()
        for j, pin in enumerate(pins):
            left = j < split
            count = split if left else len(pins) - split
            px = x if left else x + 156
            py = y + height - (j % split + 1) * height // (count + 1)
            pin.update(x=px, y=py)
            if len(devices) + len(shapes) > limit:
                continue
            end = px + (-30 if left else 30)
            net = pin["net"]
            anchor = quote(inst["id"], safe="") + ":" + quote(pin["name"], safe="")
            if pin["name"] in seen_pins:
                anchor += f"#{j}"
            seen_pins.add(pin["name"])
            shapes.append(dict(id=f"wire:{anchor}", type="line", layer="wire", purpose="drawing",
                               net=net, points=[[px, py], [end, py]]))
            shapes.append(dict(id=f"label:{anchor}", type="label", layer="pin", purpose="label",
                               net=net, at=[end - 72 if left else end + 6, py + 4], text=net))
    return dict(unit="示意格", bbox=[0, 0, cols * 400, rows * (height + 52)],
                instances=devices, shapes=shapes, terminals=terminals)


def connectivity(circuit, cells, diagnostics=None):
    # A SPICE electrical net must have one spelling for the viewer's exact
    # string comparison. Prefer the declared port, then the first mention.
    hints = {name_key(p, circuit.dialect): d for p, d in circuit.directions.items()}
    terminals = [{"name": p, "net": p, "dir": hints.get(name_key(p, circuit.dialect), "")}
                 for p in (circuit.ports or circuit.directions)]
    nets = {t["net"].casefold(): t["net"] for t in terminals}
    devices = {}
    numeric_substrates = []
    for dialect, line in circuit.body:
        inst = device(line, cells, dialect, diagnostics, numeric_substrates=numeric_substrates)
        if not inst:
            continue
        key = name_key(inst["id"], dialect)
        require(key not in devices, f"实例名重复，请核对网表层级：{inst['id']}")
        devices[key] = inst
        if dialect == "spice":
            for pin in inst["pins"]:
                pin["net"] = nets.setdefault(pin["net"].casefold(), pin["net"])
    # Distinguish SUB value from a two-pin value and multiplier using actual
    # circuit nets, including ports and pins on devices later in the deck.
    for name, candidate, value in numeric_substrates:
        if candidate in nets:
            inst = devices[name.casefold()]
            inst["pins"].append({"name": "SUB", "net": nets[candidate]})
            inst["params"][name[0].lower()] = value
    return list(devices.values()), terminals


def netlist(path, raw, selected, limit):
    dialect = "spectre" if path.suffix.lower() == ".scs" else "spice"
    circuit, cells, skipped_title = sections(raw.decode("utf-8-sig"), dialect)
    if selected:
        circuit = find_cell(cells, selected, dialect)
        require(circuit, f"找不到子电路：{selected}")
    data = dict(warnings=["网表自动排布，仅供连接和参数复核，不可用作物理测距。未展开外部引用或子电路。"])
    devices, terminals = connectivity(circuit, cells, data)
    if not selected and not devices and cells:
        if len(cells) > 1:
            raise ValueError("顶层无实例且存在多个子电路，请用 --subckt 指定")
        circuit = next(iter(cells.values()))
        devices, terminals = connectivity(circuit, cells, data)
    require(devices, "所选范围未识别到器件，请检查网表格式或 --subckt")
    selected = circuit.name
    digest = hashlib.sha256(raw).hexdigest()
    data.update(schema=SCHEMA, title=f"{selected or 'TOP'} · 网表连接示意",
                schematic=arrange(devices, terminals, limit), digests={"netlist": digest},
                sourceMeta={"designPath": f"{path.resolve()} [SHA-256: {digest[:12]}]",
                            "verifyHint": f"打开原始网表，核对 {selected or 'TOP'} 的引脚顺序、模型和工况。"})
    if skipped_title:
        warn(data, "含 .END 的 SPICE 网表首行按标题跳过，请核对首个实例。")
    if len(circuit.body) > len(devices):
        warn(data, f"{len(circuit.body) - len(devices)} 行未识别为器件，须回原网表核对。")
    if not terminals:
        warn(data, "无显式端口声明，保留实例连接，不推断顶层端口。")
    return data


# Hierarchy previews share the lexer, but tolerate incomplete interfaces and
# repeated definitions that the single-level geometry converter must reject.
_RAIL = re.compile(r"(?:0|gnd!?|vss!?|vdd!?|avdd!?|avss!?|dvdd!?|dvss!?|pvdd!?|pvss!?|"
                   r"pgnd!?|agnd!?|dgnd!?|vin|vbat|sub!?)", re.I)
_ARRAY = re.compile(r"(?:<|\[)(\d{1,9}):(\d{1,9})(?:>|\])$")
_WRAPPER = re.compile(r"(?:^|[_.-])(?:(?:analog|digital|ana|dig)?_?core|wrapper|shell|top)(?:$|[_.-])", re.I)
_PRIMITIVES = set(TWO_PIN.values()) | set(
    "analoglib basic iprobe port vdc idc vpulse ipulse vsin isin vpwl ipwl vcvs vccs cccs ccvs "
    "bsource relay mutual_inductor isw vsw gnd vdd vss res cap ind".split())
_DEVICE_MODEL = re.compile(
    r"(?:[np]?mos|[np]fet|[np]ch|[np]jf|jfet|bjt|npn|pnp|diode|rpoly|rppoly|rnpoly|"
    r"rhigh|rdiff|rmetal|mim_?cap|cap_?mim|momcap|moscap|m[np]\d)"
    r"(?:[_.-]?(?:\d|[hls]v|[hl]vt|vth|rf|native|iso|mac|[hl]p)[\w.-]*)?")
_SMALL_CELL = re.compile(r"(?:inv|nand|nor|buf|dff[rsqn]*)\d*(?:(?:[_-]x?|x)\d+)?|tie.*")


def _primitive(name):
    model = name.casefold()
    return (model in _PRIMITIVES or _SMALL_CELL.fullmatch(model)
            or re.match(r"(?:analoglib|basic)[./:]", model)
            or (_DEVICE_MODEL.fullmatch(model) and not SPECTRE_BLOCK.search(model)))


def _hierarchy_dialect(text, dialect, filename):
    dialect = dialect.lower()
    if dialect != "auto":
        require(dialect in ("spectre", "spice", "cdl"), "网表格式须为 auto、spectre、spice 或 cdl。")
        return "spice" if dialect == "cdl" else dialect
    if filename.endswith(".scs"):
        return "spectre"
    balance = 0
    for match in re.finditer(r"(?im)^[ \t]*(?:simulator[ \t]+lang[ \t]*=[ \t]*spectre\b|"
                             r"(?:inline[ \t]+)?(\.?)subckt\b)", text):
        if match[1] is None:
            return "spectre"
        balance += -1 if match[1] else 1
    return "spectre" if balance > 0 else "spice"


@dataclass
class _Call:
    master: str
    nets: list
    width: int
    count: int
    dialect: str


def _hierarchy_fields(line, dialect):
    if "=" not in line and "$[" not in line:
        return line, {}, None
    # A CDL call has one model boundary. Re-tokenizing every prefix for a
    # sequence of malformed boundaries would make assignments quadratic.
    require(line.count("$[") <= 1, "单条网表语句包含多个 CDL 模型标记。")
    return assignments(line, dialect=dialect, subckt=True)


def _hierarchy_call(line, dialect, issue):
    # Only the multiplier is needed. Do not evaluate model parameters or
    # interpret Spectre instance initials as primitive device types.
    prefix, params, model = _hierarchy_fields(line, dialect)
    group = pin_list(prefix, dialect)
    if group:
        name, nets, tail = group
        master = model[1] if model else (tail[0] if tail else "")
    else:
        parts = words(prefix)
        if not parts:
            return None
        if parts[-1].startswith("{"):
            parts.pop()  # Named Spectre sweep/control.
        if len(parts) < 2 and not model:
            return None
        boundary, master = model or (-1, parts[-1])
        name, nets = parts[0], parts[1:boundary]
    master = master.lstrip("/")
    if not master or SPICE_AREA.fullmatch(master) or TRANSIENT_SOURCE.match(master) or _primitive(master):
        return None
    span = _ARRAY.search(name.replace("\\", ""))
    width = abs(int(span[1]) - int(span[2])) + 1 if span else 1
    multiplier = params.get("m", params.get("mult", "1"))
    if re.fullmatch(r"[1-9]\d{0,8}(?:\.0+)?", multiplier):
        count = width * int(multiplier.partition(".")[0])
    else:
        count = width
        issue("实例倍数不是可直接读取的正整数，暂按 1 计入待核。")
    return _Call(master, nets, width, count, dialect)


def _hierarchy_index(text, dialect, issue, check):
    deck = Circuit(dialect)
    cells, folded, models = {}, {}, set()
    subckt_stack = []
    control = ended = False
    for lang, line, number in statements(text, dialect, check=check):
        if ended:
            continue  # Still count the rest of the input against the budget.
        head, *tail = line.split(maxsplit=1)
        tag = head.casefold()
        if tag in (".control", ".endc"):
            control = tag == ".control"
            continue
        if control:
            continue
        if tag == ".end":
            ended = True
            continue
        if tag in ("model", ".model") and tail:
            models.add(name_key(tail[0].split(None, 1)[0], lang))
            continue
        declaration = SUBCKT.match(line)
        if tag == ".subckt" or declaration:
            header = line[declaration.end() if declaration else len(head):]
            header, _, _ = _hierarchy_fields(header.strip(), lang)
            group = pin_list(header, lang)
            parts = [group[0], *group[1], *group[2]] if group else words(header)
            require(parts, f"网表第 {number} 行缺少子电路名。")
            name = parts[0]
            cell = Circuit(lang, name, parts[1:])
            if name in cells or (lang == "spice" and name.casefold() in folded):
                issue("存在重复子电路定义，已保留首份定义待核")
            else:
                cells[name] = cell
                folded.setdefault(name.casefold(), name)
            # A duplicate gets a separate, discarded body, never the first one's.
            subckt_stack.append(cell)
        elif tag in ("ends", ".ends", "}"):
            closing = tail[0].split(None, 1)[0] if tail else ""
            current = subckt_stack.pop() if subckt_stack else None
            if not current or (closing and name_key(closing, current.dialect)
                               != name_key(current.name, current.dialect)):
                issue("子电路结束标记与定义不匹配，已按嵌套顺序结束待核。")
        elif ((lang == "spice" and tag.startswith("x")) or
              (lang == "spectre" and not tag.startswith((".", "{")) and tag not in SPECTRE_CONTROLS)):
            try:
                call = _hierarchy_call(line, lang, issue)
            except ValueError:
                issue("存在参数格式异常的实例，已跳过待核。")
                continue
            if call:
                (subckt_stack[-1] if subckt_stack else deck).body.append(call)
    if subckt_stack:
        issue("网表末尾有未闭合的子电路，层次关系待核。")

    # Resolve forward references after all definitions have been indexed.
    referenced, unresolved = set(), {}
    for cell in (deck, *cells.values()):
        calls = []
        for call in cell.body:
            check()
            master = call.master
            if master not in cells:
                candidate = folded.get(master.casefold())
                if candidate is not None and (call.dialect == "spice" or cells[candidate].dialect == "spice"):
                    master = candidate
            if master in cells:
                referenced.add(master)
                if len(cells[master].ports) != len(call.nets):
                    issue("实例接线数与子电路端口数不一致，请核对隐式电源或继承连接。")
            else:
                key = name_key(master, call.dialect)
                if (key in models or master.casefold() in SPECTRE_CONTROLS or master.lower() == "switch"
                        or (len(key) == 1 and key.lower() in "rclmqdviegfh")):
                    continue
                master = unresolved.setdefault(key, master)
            call.master = master
            calls.append(call)
        cell.body = calls
    if unresolved:
        issue("存在网表内未定义的子电路，未读取外部引用，请核对模块边界。")
    return deck, cells, folded, referenced, list(unresolved.values())[:200]


def _hierarchy_top(requested, deck, cells, folded, referenced, issue):
    if requested:
        name = requested if requested in cells else folded.get(requested.casefold())
        if name is None and requested.casefold() == "top" and deck.body:
            return deck
        require(name in cells, "找不到指定的顶层子电路，请核对 top_cell。")
        return cells[name]
    if deck.body:
        # An ADE testbench can wrap one DUT. Keep the deck if any other module is unresolved.
        dut = {call.master for call in deck.body if call.master in cells}
        if len(dut) == 1 and all(call.master in dut or _primitive(call.master) for call in deck.body):
            return cells[next(iter(dut))]
        return deck
    candidates = [cell for cell in cells.values() if not _primitive(cell.name)]
    parents = [cell for cell in candidates if cell.body]
    roots = [cell for cell in parents if cell.name not in referenced]
    if len(roots or parents or candidates) > 1:
        issue("无法唯一确定顶层，已按子电路扇出选择，请核对顶层。")
    # A closed cycle can leave no roots. Start inside the graph in that case.
    return max(roots or parents or candidates, default=deck,
               key=lambda cell: (len({call.master for call in cell.body}), len(cell.body)))


def _hierarchy_walk(top, cells, issue, check):
    """Memoize completed subgraphs independently of the two-level display."""
    visiting, done = {top.name}, set()
    stack = [(top.name, iter(top.body))]
    while stack:
        check()
        name, calls = stack[-1]
        call = next(calls, None)
        if call is None:
            stack.pop()
            visiting.remove(name)
            done.add(name)
        elif call.master in visiting:
            issue("检测到子电路层次循环引用，已自动截断待核")
        elif call.master in cells and call.master not in done:
            visiting.add(call.master)
            stack.append((call.master, iter(cells[call.master].body)))
    return done


def _block_group(name):
    name = name.casefold()
    if re.search("uvlo|ovp|ocp|otp|tsd|scp|por|clamp|esd|prot", name):
        return "protect"
    if re.search("drv|sw|power|hs|ls|ldmos|charge|rect|fet", name):
        return "power"
    if re.search("ctrl|pwm|pfm|logic|clk|osc|fsm|mod|comp|loop", name):
        return "control"
    if re.search("bgr|bandgap|ref|bias|ldo|amp|adc|dac|trim|sense", name):
        return "analog"
    return "control" if "ea" in name else "analog"


def _hierarchy_flows(owners, issue, check):
    """Reserve point-to-point nets and one link per shared net before fanout."""
    limit = 96
    pairs, shared, fanout = [], [], []
    total = 0
    for label, peers in owners.values():
        check()
        if len(peers) < 2:
            continue
        total += len(peers) - 1
        # No direction data here. Use the first distinct block as the hub.
        endpoints = iter(peers.values())
        hub = next(endpoints)
        bucket = pairs if len(peers) == 2 else shared
        for other in endpoints:
            if len(bucket) == limit:
                break
            bucket.append({"from": hub["id"], "to": other["id"],
                           "label": label, "kind": hub["group"]})
            bucket = fanout
    if total > limit:
        issue(f"模块连线共 {total} 条，已截断至 {limit} 条，请核对原网表中的完整连接。")
    return (pairs + shared + fanout)[:limit]


def _hierarchy_signals(top, parents, rows, blocks, expanded, issue, check):
    """Join nets by electrical scope, before limiting each display to 8 signals."""
    owners = {}

    def signal(master, scope, net, lang, draw):
        if _RAIL.fullmatch(net):
            return
        if draw and master in blocks:
            key = (scope, name_key(net, lang))
            label, peers = owners.setdefault(key, (net, {}))
            peers[master] = blocks[master]
            net = label
        signals = rows[master]["signals"]
        if len(signals) < 8 and net not in signals:
            signals.append(net)

    # Each wrapper's formal pins may have several actuals across its instances.
    # Keep bindings by pin, without enumerating the Cartesian product of paths.
    bindings = {name: {} for name in parents}
    for call in top.body:
        if call.master == top.name:
            continue
        parent = parents.get(call.master)
        for i, net in enumerate(call.nets):
            check()
            signal(call.master, None, net, call.dialect, call.master not in expanded)
            # Missing inherited pins can shift every position. Do not guess
            # which actual a formal refers to on a mismatched interface.
            if parent and len(call.nets) == len(parent.ports):
                pin = name_key(parent.ports[i], parent.dialect)
                actuals = bindings[call.master].setdefault(pin, {})
                if not _RAIL.fullmatch(net):
                    actuals[net, call.dialect] = None
    for name, parent in parents.items():
        seen = set()
        for call in parent.body:
            if call.master in (name, top.name):
                continue
            for net in call.nets:
                check()
                key = name_key(net, call.dialect)
                if (call.master, key) in seen:
                    continue
                seen.add((call.master, key))
                actuals = bindings[name].get(name_key(net, parent.dialect))
                if actuals is not None:
                    for actual, lang in actuals:
                        if len(rows[call.master]["signals"]) == 8 and name not in expanded:
                            break
                        check()
                        signal(call.master, None, actual, lang, name in expanded)
                else:
                    scope = None if net.endswith("!") else name
                    signal(call.master, scope, net, call.dialect, name in expanded)
    return _hierarchy_flows(owners, issue, check)


def _hierarchy_projection(top, cells, max_blocks, issue, check):
    rows = {}

    def record(call, depth, width=1, count=1):
        check()
        name = call.master
        if name not in rows:
            rows[name] = dict(name=name, depth=depth, ports=cells[name].ports if name in cells else [],
                              instanceCount=0, busWidth=0, signals=[])
        rows[name]["busWidth"] += width * call.width
        rows[name]["instanceCount"] += count * call.count

    for call in top.body:
        if call.master != top.name:
            record(call, 1)
    # Snapshot direct multiplicities first: a shared child can also be a parent.
    direct = list(rows)
    parents = {name: cells[name] for name in direct if name in cells and cells[name].body}
    weights = {name: (rows[name]["busWidth"], rows[name]["instanceCount"]) for name in parents}
    expanded, selected = set(), {}
    for name in direct:
        children = {}
        if name in parents:
            for call in parents[name].body:
                if call.master not in (name, top.name):
                    record(call, 2, *weights[name])
                    children[call.master] = None
        if children and (_WRAPPER.search(name) or (not top.name and len(direct) == 1)):
            expanded.add(name)
            selected.update(children)
        else:
            selected[name] = None
    if len(selected) > max_blocks:
        expanded.clear()
        selected = direct[:max_blocks]
        issue("模块数超过显示上限，已保留顶层范围，请核对完整层次。")
    blocks = {}
    for i, name in enumerate(selected, 1):
        row = rows[name]
        blocks[name] = dict(id=f"m{i}", name=name, group=_block_group(name), signals=row["signals"],
                            summary=f"第 {row['depth']} 层，合计 {row['instanceCount']} 个实例。")
    flows = _hierarchy_signals(top, parents, rows, blocks, expanded, issue, check)
    return list(rows.values()), list(blocks.values()), flows


def extract_netlist_hierarchy(raw_text, *, dialect="auto", top_cell="", filename="", max_blocks=24):
    """Index an in-memory pre-layout deck and preview up to two levels of modules.

    A cell's busWidth sums array elements. instanceCount also includes literal
    multipliers. No files are opened and no parameter expressions are executed.
    """
    deadline = time.monotonic() + 10.0
    statement_count = 0
    warnings = []

    def check(increment=0):
        nonlocal statement_count
        statement_count += increment
        if statement_count > 250_000:
            raise ValueError("网表超过 250000 条逻辑语句，请缩小导出范围。")
        if time.monotonic() >= deadline:
            raise ValueError("网表解析超过 10 秒，请缩小导出范围。")

    def issue(message):
        if len(warnings) < 24 and message not in warnings:
            warnings.append(message)

    filename = str(filename).lower()
    if filename.endswith((".spf", ".dspf", ".pex", ".spef")):
        raise ValueError("不支持直接解析寄生提取后仿大网表（.spf/.dspf/.pex），请导出前仿顶层 CDL 或 Spectre 网表。")
    require(isinstance(raw_text, (str, bytes)), "网表内容须为文本或字节。")
    limit = 16 * 1024 * 1024
    require(len(raw_text) <= limit and (isinstance(raw_text, bytes) or len(raw_text.encode("utf-8")) <= limit),
            "网表超过 16 MiB，请导出较小的前仿网表。")
    require(type(max_blocks) is int and max_blocks >= 0, "max_blocks 须为非负整数。")
    text = raw_text.decode("utf-8-sig", errors="replace") if isinstance(raw_text, bytes) else raw_text.lstrip("\ufeff")
    dialect = _hierarchy_dialect(text, dialect, filename)
    check()
    deck, cells, folded, referenced, unresolved = _hierarchy_index(text, dialect, issue, check)
    top = _hierarchy_top(top_cell.strip(), deck, cells, folded, referenced, issue)
    done = _hierarchy_walk(top, cells, issue, check)
    unused = [name for name in cells if name not in done and not _primitive(name)][:200]
    rows, blocks, flows = _hierarchy_projection(top, cells, max_blocks, issue, check)
    if not cells and not rows:
        issue("网表未识别到子电路或模块实例，层次待核。")
    check()
    return dict(ok=True, dialect=dialect, topCell=top.name or "TOP", subcktCount=len(cells),
                reachableCells=rows, projectedBlocks=blocks, projectedFlows=flows,
                unreferencedCells=unused, unresolvedMasters=unresolved,
                needsVerify=bool(warnings), warnings=warnings[:24])


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def _unlink_if_ours(path, identity):
    try:
        if os.path.samestat(identity, path.lstat()):
            path.unlink()
    except FileNotFoundError:
        pass


def _publish_file(temp, dest):
    """Return the identity created at dest, including on mounts without hard links."""
    identity = temp.stat()
    if os.name == "nt":
        os.rename(temp, dest)  # On Windows this never replaces an existing entry.
        return identity
    try:
        os.link(temp, dest)
    except OSError as error:
        if isinstance(error, FileExistsError) or os.path.lexists(dest):
            raise
        # Shared folders may report several different errors for unsupported
        # links. O_EXCL still protects a concurrent writer or a dangling link.
        with temp.open("rb") as source:
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            try:
                try:
                    identity = os.fstat(fd)
                    with os.fdopen(fd, "wb", closefd=False) as target:
                        shutil.copyfileobj(source, target)
                finally:
                    os.close(fd)
            except BaseException:
                _unlink_if_ours(dest, identity)
                raise
    return identity


def publish_new(output, result, side, metadata_bytes):
    """Stage on the destination filesystem and publish geometry last, without overwriting."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        geometry = Path(folder) / "geometry.json"
        geometry.write_bytes(result)
        if metadata_bytes is None:
            _publish_file(geometry, output)
            return
        source = Path(folder) / "source.json"
        source.write_bytes(metadata_bytes)
        identity = _publish_file(source, side)
        published = None
        try:
            published = _publish_file(geometry, output)
            if not os.path.samestat(identity, side.lstat()):
                raise FileExistsError(f"发布过程中旁路已被替换：{side}")
        except BaseException:
            if published is not None:
                _unlink_if_ours(output, published)
            _unlink_if_ours(side, identity)
            raise


def convert(args):
    require(1 <= args.max_primitives <= MAX_PRIMITIVES, "--max-primitives 取值为 1 至 30000")
    require(args.out.suffix.lower() == ".json", "请指定新的 .json 输出文件")
    layers = {s.strip().casefold() for s in args.layers.split(",") if s.strip()}
    if args.in_json:
        require(args.subckt is None, "--subckt 仅适用于 --from-netlist")
        data = json.loads(args.in_json.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
        reject_nested_sources(data)
    else:
        data = netlist(args.from_netlist, args.from_netlist.read_bytes(), args.subckt, args.max_primitives)
    normalize(data, layers, args.max_primitives)
    meta = metadata(data, args)
    if not args.strip_source_meta:
        data["sourceMeta"] = meta
    require(check_tree(data) <= 600000, "几何元素超过工作台限制，请缩小范围")
    result = encode(data)
    require(len(result) <= 8 * 1024 * 1024, "JSON 超过 8 MiB，请过滤版图层或减少 --max-primitives")
    side = Path(str(args.out) + ".source.json")
    outputs = [args.out, side] if args.strip_source_meta else [args.out]
    for output in outputs:
        require(not output.exists() and not output.is_symlink(), f"拒绝覆盖已有文件：{output}")
    publish_new(args.out, result, side, encode(meta) if args.strip_source_meta else None)
    print("已生成", *outputs)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--in-json", type=Path, help="输入 aw.design.geometry.v1")
    mode.add_argument("--from-netlist", type=Path, help="输入 Spectre / SPICE / CDL 文本网表")
    parser.add_argument("--subckt", help="只提取此子电路的一层，默认顶层或唯一子电路")
    parser.add_argument("--out", type=Path, required=True, help="新建的 .json 文件")
    parser.add_argument("--layers", default="", help="筛选版图图层，例如 M1,M2,POLY")
    parser.add_argument("--max-primitives", type=int, default=MAX_PRIMITIVES, help="全局图元与实例上限")
    parser.add_argument("--lib-cell-view", dest="libCellView")
    parser.add_argument("--design-path", dest="designPath")
    parser.add_argument("--wave-path", dest="wavePath")
    parser.add_argument("--sim-condition", dest="simCondition")
    parser.add_argument("--verify-hint", dest="verifyHint")
    parser.add_argument("--strip-source-meta", action="store_true", help="单独写入 <out.json>.source.json")
    args = parser.parse_args()
    try:
        convert(args)
    except (OSError, ValueError, OverflowError, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
