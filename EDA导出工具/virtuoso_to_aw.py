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


def statements(text, dialect, start_line=1):
    """A leading + continues SPICE lines but is an operator after a Spectre backslash."""
    pending, stack = [], []
    backslash = False
    continuation_line = delimiter_line = statement_line = 0
    for number, raw in enumerate(text.splitlines(), start_line):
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
            else:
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
