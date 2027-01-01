#!/usr/bin/env python3
"""Convert PSF ASCII, ViVA/ADE CSV or ASCII print to an AW review CSV.

Uses only Python 3.9+ standard libraries. Never opens an input for writing.
Transient filter limits and timestamps use seconds. Other sweeps use Hz, V, A or °C.
"""
import argparse
from array import array
from bisect import bisect_left, bisect_right
from contextlib import ExitStack
import csv
from dataclasses import dataclass, field
from decimal import Context, Decimal, DecimalException
from hashlib import sha256
import heapq
from io import StringIO
from itertools import chain
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unicodedata


MAX_ROWS = 100_000
MAX_INPUT_POINTS = 5_000_000
MAX_BYTES = 8 * 1024 * 1024
DECIMAL = Context(prec=96)
EXP = {"s": 0, "ms": -3, "us": -6, "µs": -6, "μs": -6, "ns": -9, "ps": -12, "fs": -15, "as": -18}
TIME_UNITS = set(EXP) | {"sec", "second", "seconds"}
AXIS_BUFFER_BYTES = 64 * 1024
TIME = re.compile(r"(?i:time|t|时间)(?:\s*(?:\[|\(|/|_|\s)\s*(" + "|".join(EXP) + r")\s*[\])]?)?")
BAD = re.compile(r"[\x00-\x1f\x7f-\x9f\ufeff\u2028-\u202e\u2066-\u2069]")
NUMBER = re.compile(r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eEdD][+-]?[0-9]+)?)([a-zA-ZµμΩ°%/]*)")
PREFIX = {"a": -18, "f": -15, "p": -12, "n": -9, "u": -6, "µ": -6, "μ": -6, "m": -3,
          "k": 3, "meg": 6, "g": 9, "t": 12}
BASES = {base: (0, base, "") for base in ("s", "a", "w", "hz", "ohm", "f", "h", "degc", "k", "%",
                                         "ppm", "deg", "rad")}
BASES.update({name: (0, "v", name) for name in ("v", "vrms", "vpp")})
BASES.update({name: (0, "db", name) for name in ("db", "dbv", "dbm")})
BASES.update({"ohms": BASES["ohm"], "°c": BASES["degc"], "c": BASES["degc"], "°": BASES["deg"]})
BASES.update({f"{base}/{time}": (-EXP[time], f"{base}/s", "")
              for base in ("v", "a") for time in ("s", "ms", "us", "ns")})
UNIT = r"(?:[afpnumµμkKMGTP]|meg)?(?:V|A|W|s|Hz|F|H|Ω|C|K|(?i:vrms|vpp|ohms?|db[mv]?|degc)|%|ppm|deg|rad|°|°C)"
ATTACHED_UNIT = re.compile(rf"{UNIT}(?:/{UNIT})?")


def warn(message):
    print("警告: " + message, file=sys.stderr)


def unit_parts(text, dialect, *, cell=False):
    """Return decimal exponent, physical dimension and measurement convention."""
    lower = text.lower().replace("ω", "ohm").replace("µ", "u").replace("μ", "u")
    # In numeric cells a/f are scale factors, while A/F are physical units.
    if lower in BASES and not (cell and lower in PREFIX and text not in ("F", "A")):
        return BASES[lower]
    size = 3 if lower.startswith("meg") else 1
    prefix, base = lower[:size], lower[size:]
    if prefix not in PREFIX or (base not in BASES and not (cell and not base)):
        raise ValueError(f"未知数值后缀或列单位: {text}")
    exponent = 6 if text[:size] == "M" and dialect != "spice" else PREFIX[prefix]
    scale, dimension, convention = BASES.get(base, (0, "", ""))
    return exponent + scale, dimension, convention


def number(raw, dialect="spectre", unit="", *, time_exp=None, trace=None):
    """Return a float, or an exact decimal and a float for an axis in base units."""
    match = NUMBER.fullmatch(raw.strip())
    if not match or len(raw) > 96:
        raise ValueError(f"需要有限实数（不接受 NaN/Inf、复数或缺值）: {raw[:40]!r}")
    digits, suffix = match.groups()
    exponent = time_exp or 0
    if suffix:
        # Unsuffixed cells already use the header unit. Explicit suffixes
        # override it, so scale into that unit (always seconds for time).
        if trace is not None:
            unit = trace.unit
        target, dimension, convention = BASES[(unit or "s").lower()] if time_exp is not None else (
            unit_parts(unit, "spectre") if unit else (0, "", ""))
        # Uppercase K on a temperature axis denotes kelvin, not kilo.
        kelvin = suffix == "K" and (dimension in ("degc", "k") or
                                    (trace is not None and trace.dimension in ("temperature", "degc", "k")))
        source, base, measure = unit_parts(suffix, dialect, cell=not kelvin)
        if base and dimension and base != dimension:
            raise ValueError(f"数值 {raw} 与列单位 [{unit or 's'}] 量纲不符。")
        if measure and convention and measure != convention:
            raise ValueError(f"数值 {raw} 与列单位 [{unit}] 测量方式不符。")
        if base and trace is not None:
            trace.check_dimension(base, measure)
        if not base and dimension in ("v/s", "a/s"):
            # A bare SI prefix scales the numerator in the column's time
            # basis, e.g. 500m in V/us means 500 mV/us.
            target = unit_parts(unit.split("/")[0], "spectre")[0]
        exponent = source - target
    digits = digits.replace("D", "e").replace("d", "e")
    exact = Decimal(digits).scaleb(exponent, context=DECIMAL) if exponent or time_exp is not None else None
    value = float(exact if exact is not None else digits)
    if not math.isfinite(value) or abs(value) >= 2**53 or (
        value == 0 and re.search("[1-9]", digits.lower().split("e")[0])
    ):
        raise ValueError(f"数值超出工作台可表示范围: {raw[:40]}")
    value = value or 0.0
    return (exact, value) if time_exp is not None else value


# Resolve one physical quantity for the whole export. In particular, DC can
# be a voltage or a current, but the two must never share an output axis.
SWEEP_NAMES = {"Hz": ("freq", "frequency", "频率", "f"),
               "V": ("vdc", "vin_dc", "voltage", "potential"),
               "A": ("idc", "iout_dc", "current"),
               "°C": ("temp", "temperature", "温度")}
SWEEP_UNITS = {"ac": ("Hz",), "dc": ("V", "A"), "temp": ("°C",)}
AXIS_NAME = {name: unit for unit, names in SWEEP_NAMES.items() for name in names}
AXIS_BASE = {BASES[unit.lower()][1:]: unit for unit in SWEEP_NAMES}


@dataclass
class Sweep:
    mode: str
    unit: str = ""

    @property
    def name(self):
        return SWEEP_NAMES[self.unit][0]

    def scale(self, name, unit):
        """Validate names and units together, including paired ViVA axes."""
        name, unit = name.strip().casefold(), unit.strip()
        expected = AXIS_NAME.get(name)
        # DC parameters are often named by the source, e.g. VDD or ILOAD.
        if name and not expected and (self.mode != "dc" or TIME.fullmatch(name)):
            raise ValueError(f"扫描轴 {name} 与 --sweep {self.mode} 不符。")
        if not unit and not expected:
            raise ValueError(f"扫描轴 {name} 缺少单位。")
        exponent, dimension, convention = unit_parts(unit or expected, "spectre")
        base = AXIS_BASE.get((dimension, convention))
        if (base not in SWEEP_UNITS[self.mode] or (expected and base != expected)
                or (self.unit and base != self.unit)):
            raise ValueError(f"扫描轴 {name} [{unit}] 的单位与 --sweep {self.mode} 或其他列组不符。")
        self.unit = base
        return exponent


def axis_number(raw, dialect, exp, sweep):
    stamp = number(raw, dialect, sweep.unit if sweep else "s", time_exp=exp)
    if sweep and sweep.mode == "ac" and stamp[1] <= 0:
        raise ValueError("频率必须大于零。")
    return stamp


@dataclass
class InputBudget:
    remaining: int

    def consume(self, count=1):
        self.remaining -= count
        if self.remaining < 0:
            raise ValueError("输入总采样点超过 --max-input-points 上限，请先缩小原始导出范围。")


@dataclass
class Trace:
    name: str
    unit: str
    t: array = field(default_factory=lambda: array("d"))
    y: array = field(default_factory=lambda: array("d"))
    duplicates: int = 0
    last_decimal: Decimal = None
    dimension: str = ""
    convention: str = ""

    def check_dimension(self, base, convention=""):
        # Never infer a scale from one cell. Bare numbers keep their original
        # meaning, and bare SI prefixes do not declare a physical quantity.
        if base == "temperature" and self.dimension in ("degc", "k"):
            return
        if self.dimension and base != self.dimension and not (
                self.dimension == "temperature" and base in ("degc", "k")):
            raise ValueError(f"通道 {self.name} 量纲不符：{base} 与 {self.dimension}。")
        if self.convention and convention and self.convention != convention:
            raise ValueError(f"通道 {self.name} 测量方式不符：{convention} 与 {self.convention}。")
        self.dimension = base
        self.convention = convention or self.convention

    @property
    def header(self):
        return f"{self.name} [{self.unit}]" if self.unit else self.name

    def add(self, timestamp, value, sweep=None):
        exact, stamp = timestamp
        if sweep and self.t and stamp <= self.t[-1]:
            raise ValueError(f"{self.name} 扫描值须严格递增，不能重复、倒序或超出双精度分辨率。")
        if self.t and exact < self.last_decimal:
            raise ValueError(f"{self.name} 时间倒序，不能拼接不同扫描。")
        if self.t and self.t[-1] == stamp:
            if exact != self.last_decimal:
                raise ValueError(f"{self.name} 时间步长超出双精度相对分辨率，请平移时间起点或改用更小单位。")
            self.duplicates += 1
            self.y[-1] = value
        else:
            self.t.append(stamp)
            self.y.append(value)
        self.last_decimal = exact


def label(raw, unit="", sweep=None):
    raw = raw.strip()
    ac = sweep and sweep.mode == "ac"
    if unit:
        # A unit identified by TRACE or ViVA is separate from the actual net
        # name (which itself may end in escaped brackets or parentheses).
        bracket = parens = None
    else:
        bracket = re.fullmatch(r"(.*?)\s*\[([^\[\]]*)\]", raw)
        parens = re.fullmatch(r"(.*?)\(([^()]*)\)", raw)
    if bracket and not re.fullmatch(r"[0-9]+(?::[0-9]+)?", bracket[2]):
        raw, unit = bracket.groups()
    elif parens:
        stem, inner = parens.groups()
        ac_unit = ac and inner.strip().lower() in ("deg", "rad", "radian", "radians")
        if stem[-1:].isspace() or (stem.strip().upper() not in ("V", "I", "P", "VT", "IT")
                                  and (ac_unit or ATTACHED_UNIT.fullmatch(inner.strip()))):
            raw, unit = stem, inner
    if ac and unit.strip().lower() in ("radian", "radians"):
        unit = "rad"
    return Trace(raw.strip(), unit.strip())


def key(name):
    return unicodedata.normalize("NFKC", name).casefold()


def select(traces, wanted):
    """Keep selection order. A missing or ambiguous shorthand must never silently bind."""
    if wanted:
        picked = []
        for name in wanted:
            exact = [i for i, tr in enumerate(traces) if tr.name == name]
            matches = exact or [i for i, tr in enumerate(traces)
                                if key(tr.name).lstrip("/") == key(name).lstrip("/")]
            if len(matches) != 1:
                raise ValueError(f"信号缺失或不唯一: {name!r}，请使用原始完整信号名。")
            picked.append(matches[0])
    else:
        picked = list(range(len(traces)))
    if not 1 <= len(picked) <= 8:
        raise ValueError("请用 --signals 指定 1 至 8 个信号。")
    seen = set()
    for i in picked:
        tr = traces[i]
        name, unit = key(tr.name), tr.unit
        time_column = TIME.fullmatch(tr.name) and (not unit or unit.lower() in TIME_UNITS)
        if (not name or len(tr.name) > 96 or len(tr.header) > 120
                or BAD.search(tr.header) or name[0] in "=+-@" or "=" in key(tr.header)
                or time_column or name in seen
                or (unit and (len(unit) > 24 or unit[0] in "=+-@"
                              or not re.fullmatch(r"[\w/°%Ω·.^*−+\- ]+", unit)))):
            raise ValueError(f"通道名重复、过长或不安全: {tr.header!r}")
        seen.add(name)
    return picked


# Use a quoted token rather than Python string escapes: hierarchy and bus
# separators, including literal backslashes, are part of the saved signal name.
QUOTED = r'"((?:[^"\\]|\\.)*)"'
PSF_NAME = re.compile(QUOTED)
PSF_VALUE = re.compile(QUOTED + r"\s+([^\s]+)\s*")
PSF_AC_VALUE = re.compile(QUOTED + r"\s+(\(\s*[^\s()]+\s+[^\s()]+\s*\)|[^\s()]+)\s*")
PSF_TRACE = re.compile(QUOTED + r"\s+" + QUOTED + r"\s*")
PSF_SCALAR = re.compile(QUOTED + r"\s+(FLOAT(?:\s+DOUBLE)?|DOUBLE)\b\s*", re.I)
PSF_AC_TYPE = re.compile(QUOTED + r"\s+((?:FLOAT|COMPLEX)(?:\s+DOUBLE)?|DOUBLE)\b\s*", re.I)
PSF_PROP = re.compile(r"PROP\s*\(", re.I)
PSF_PROPERTY_TOKEN = re.compile(QUOTED + r'|[^"()\s]+|[()]')
PSF_UNITS = {"potential": "V", "voltage": "V", "current": "A", "v": "V", "i": "A", "a": "A"}


def psf(lines, wanted, dialect, budget, sweep=None):
    ac = sweep is not None and sweep.mode == "ac"
    value_pattern = PSF_AC_VALUE if ac else PSF_VALUE
    type_pattern = PSF_AC_TYPE if ac else PSF_SCALAR
    section = None
    pending_name = None
    axis = None
    units = {}
    type_units = {}
    type_kinds, trace_kinds = {}, {}
    has_trace = False
    type_sweep_unit = None
    seen = set()
    prop_depth, prop_key, axis_exp = 0, None, 0
    stamp, frame, selected = None, {}, {}
    outputs = {}

    def declare_unit(table, name, unit):
        expected = table.get(name)
        if (expected and unit and expected != unit and
                unit_parts(expected, "spectre") != unit_parts(unit, "spectre")):
            raise ValueError(f"PSF {section} {name} 的单位 {unit} 与 {expected} 量纲、测量方式或倍率冲突。")
        table[name] = unit or expected or ""

    def resolve(names):
        choices = [label(name, units.get(name, ""), sweep) for name in names]
        for i in select(choices, wanted):
            selected[names[i]] = choices[i]

    def position():
        return f"{axis} {stamp[0]} {sweep.unit}" if sweep else f"时间 {stamp[0]} s"

    def commit():
        if stamp is None:
            return
        if not selected:
            resolve(list(frame))  # Minimal PSF without a TRACE section.
        if not wanted and frame.keys() != selected.keys():
            raise ValueError(f"PSF 信号集合发生变化，{position()}。")
        first = not outputs
        for name, trace in selected.items():
            if name not in frame:
                raise ValueError(f"PSF 缺少 {name}，{position()}。")
            raw = frame[name]
            if not ac:
                trace.add(stamp, number(raw, dialect, trace=trace), sweep)
                continue
            paired = raw.startswith("(")
            if first:
                if type_kinds.get(trace_kinds.get(name), "").startswith("COMPLEX") and not paired:
                    raise ValueError(f"PSF {name} 已声明为复数，需要 (实部 虚部)。")
                outputs[name] = ((Trace(trace.name + "_dB", "dB"), Trace(trace.name + "_deg", "deg"))
                                 if paired else (trace,))
            if paired != (len(outputs[name]) == 2):
                raise ValueError(f"PSF {name} 在扫描中混用了实数和复数。")
            if paired:
                real, imag = (number(v, dialect, trace=trace) for v in raw[1:-1].split())
                magnitude = math.hypot(real, imag)
                if not magnitude:
                    raise ValueError(f"PSF {name} 在 {position()} 的复数幅值为零，无法输出有限 dB。")
                gain, phase = outputs[name]
                gain.add(stamp, 20 * math.log10(magnitude), sweep)
                phase.add(stamp, math.degrees(math.atan2(imag, real)), sweep)
            else:
                trace.add(stamp, number(raw, dialect, trace=trace), sweep)
        if ac and first:
            # The 8-channel limit and names apply after complex expansion.
            select([tr for group in outputs.values() for tr in group], [])

    for line_no, line in lines:
        # libpsf can wrap after a long quoted name. Only join a matching
        # continuation, never a fresh section, PROP block or another sample.
        if pending_name is not None:
            origin, quoted = pending_name
            line = quoted + " " + line
            if section == "VALUE":
                pair = value_pattern.match(line)
                paired = pair and (NUMBER.fullmatch(pair[2]) or (ac and pair[2].startswith("(")))
            else:
                paired = (type_pattern if section == "TYPE" else PSF_TRACE).match(line)
            if not paired:
                raise ValueError(f"PSF {section} 第 {origin} 行的名称 {quoted} 缺少配对的类型或标量值。")
            pending_name = None
        if line.upper() in {"HEADER", "TYPE", "SWEEP", "TRACE", "VALUE", "END"}:
            if prop_depth:
                raise ValueError(f"PSF 第 {line_no} 行 PROP 属性未闭合。")
            if section == "END" or (section == "VALUE" and line.upper() != "END"):
                raise ValueError("PSF 含多个扫描，请先导出单次扫描。" if sweep else "PSF 含多个扫描，请先导出单次瞬态。")
            section = line.upper()
            declaration = None
            if section == "TRACE":
                has_trace = True
            if section == "VALUE":
                if not axis:
                    raise ValueError("PSF 缺少单一 SWEEP 声明。" if sweep else "PSF 缺少单一时间轴 SWEEP 声明。")
                if sweep:
                    axis_exp = sweep.scale(axis, type_sweep_unit or "")
                if has_trace:
                    if not units:
                        raise ValueError("PSF TRACE 缺少通道声明。")
                    # Bind once, before a sparse first frame can mask an exact
                    # match or make an ambiguous shorthand look unique.
                    resolve(list(units))
            if section == "END":
                commit()
            continue
        if section in ("TYPE", "SWEEP", "TRACE"):
            # PROP may span lines and another declaration can follow its
            # closing parenthesis on the same line. Quoted parentheses are data.
            pos = 0
            while pos < len(line):
                if line[pos].isspace():
                    pos += 1
                    continue
                if prop_depth:
                    token = PSF_PROPERTY_TOKEN.match(line, pos)
                    if not token:
                        raise ValueError(f"PSF 第 {line_no} 行 PROP 属性无效。")
                    pos = token.end()
                    # Only a top-level key can introduce a unit. A nested
                    # property value consumes one slot regardless of its size.
                    if token[0] == "(":
                        if prop_depth == 1 and prop_key in ("unit", "units"):
                            raise ValueError(f"PSF 第 {line_no} 行 PROP 单位须为标量。")
                        prop_depth += 1
                        continue
                    if token[0] == ")":
                        if prop_depth == 1 and prop_key is not None:
                            raise ValueError(f"PSF 第 {line_no} 行 PROP 属性缺少值。")
                        prop_depth -= 1
                        if prop_depth == 1:
                            prop_key = None
                        continue
                    if prop_depth != 1:
                        continue
                    value = token[1] if token[1] is not None else token[0]
                    if prop_key is None:
                        prop_key = value.casefold()
                        continue
                    if prop_key in ("unit", "units"):
                        unit = value
                        if section == "TYPE":
                            if declaration is not None:
                                declare_unit(type_units, declaration, unit)
                        elif section == "SWEEP" and sweep:
                            if type_sweep_unit and unit_parts(unit, "spectre") != unit_parts(type_sweep_unit, "spectre"):
                                raise ValueError("PSF TYPE 与 SWEEP 扫描单位冲突。")
                            type_sweep_unit = unit
                        elif section == "SWEEP":
                            if unit not in EXP:
                                raise ValueError(f"PSF SWEEP 时间单位无效：{unit}")
                            if type_sweep_unit is not None and EXP[unit] != EXP[type_sweep_unit]:
                                raise ValueError(f"PSF TYPE 或 SWEEP 声明的时间单位 {type_sweep_unit} 与 SWEEP 单位 {unit} 冲突。")
                            type_sweep_unit = unit
                            axis_exp = EXP[unit]
                        elif declaration in units and unit:
                            declare_unit(units, declaration, unit)
                    prop_key = None
                    continue
                prop = PSF_PROP.match(line, pos)
                if prop:
                    prop_depth, prop_key, pos = 1, None, prop.end()
                    continue
                match = (type_pattern if section == "TYPE" else PSF_TRACE).match(line, pos)
                if not match:
                    if PSF_NAME.fullmatch(line, pos):
                        pending_name = line_no, line[pos:]
                    elif section == "TYPE":
                        declaration = None
                    elif section == "SWEEP":
                        raise ValueError(f"无法解析 PSF SWEEP 声明，第 {line_no} 行。")
                    break
                if section == "TYPE":
                    declaration, pos = match[1], match.end()
                    scalar = " ".join(match[2].upper().split())
                    if type_kinds.setdefault(declaration, scalar) != scalar:
                        raise ValueError(f"PSF TYPE {declaration} 重复声明的标量类型冲突，第 {line_no} 行。")
                    continue
                name, kind = match.groups()
                declaration = name
                if section == "SWEEP" and sweep:
                    if axis or type_kinds.get(kind, "").startswith("COMPLEX"):
                        raise ValueError(f"PSF SWEEP 须为单一实数扫描轴，第 {line_no} 行。")
                    axis = name.casefold()
                    if kind in type_units:
                        type_sweep_unit = type_units[kind]
                    elif kind not in type_kinds and kind.casefold() not in ("sweep", "real", "double", axis):
                        type_sweep_unit = AXIS_NAME.get(kind.casefold(), kind)
                elif section == "SWEEP":
                    if (axis or name.casefold() not in ("time", "t") or
                            (kind not in type_units and kind not in EXP and
                             kind.casefold() not in ("sweep", "time", "real", "double"))):
                        raise ValueError(f"PSF SWEEP 仅支持单一时间轴，拒绝多维或非时间扫描，第 {line_no} 行。")
                    axis = name.casefold()
                    if kind in type_units:
                        type_sweep_unit = type_units[kind]
                        if type_sweep_unit not in EXP:
                            raise ValueError(f"PSF SWEEP 引用的 TYPE {kind} 时间单位无效：{type_sweep_unit}")
                        axis_exp = EXP[type_sweep_unit]
                    elif kind in EXP:
                        type_sweep_unit = kind
                        axis_exp = EXP[kind]
                else:
                    if trace_kinds.setdefault(name, kind) != kind:
                        raise ValueError(f"PSF TRACE {name} 重复声明的类型冲突，第 {line_no} 行。")
                    default_unit = PSF_UNITS.get(kind.lower(), "")
                    if ac and kind.lower() in ("db", "deg", "rad", "radian", "radians", "°"):
                        default_unit = kind
                    declare_unit(units, name, type_units.get(kind, default_unit))
                pos = match.end()
        elif section == "VALUE":
            pos = 0
            while pos < len(line):
                match = value_pattern.match(line, pos)
                if not match:
                    if PSF_NAME.fullmatch(line, pos):
                        pending_name = line_no, line[pos:]
                        break
                    raise ValueError(f"PSF 第 {line_no} 行不是带引号的信号名和标量值。")
                name, raw = match.groups()
                pos = match.end()
                if name.casefold() == axis:
                    commit()
                    stamp, frame = axis_number(raw, dialect, axis_exp, sweep), {}
                elif stamp is None or name in frame:
                    raise ValueError(f"PSF 第 {line_no} 行缺少{'扫描值' if sweep else '时间'}或通道重复。")
                else:
                    budget.consume()
                    if name in units:
                        seen.add(name)
                    if not wanted or not selected or name in selected:
                        frame[name] = raw
    if pending_name is not None:
        origin, quoted = pending_name
        raise ValueError(f"PSF {section} 第 {origin} 行的名称 {quoted} 缺少配对的类型或标量值。")
    if section != "END" or not selected:
        raise ValueError(f"请使用含完整 VALUE 与 END 的{'' if sweep else '瞬态'} PSF ASCII。")
    missing = [name for name in units if name not in seen]
    if missing:
        raise ValueError("PSF TRACE 已声明但 VALUE 全程缺少通道: " + ", ".join(missing[:8]))
    return [tr for group in outputs.values() for tr in group] if ac else list(selected.values())


def split_csv(line, *, delimiter=","):
    fields = next(csv.reader([line], delimiter=delimiter, skipinitialspace=True, strict=True))
    return [item.strip() for item in fields]


def split_groups(line, *, delimiter=","):
    # ViVA separates groups with ";" or ",;". Preserve quoted punctuation,
    # and keep literal commas in semicolon-delimited names like V(out,ref).
    if ";" in line:
        line = re.sub(r'"(?:[^"]|"")*"|(?:,\s*)?;', lambda m: delimiter if m[0].endswith(";") else m[0], line)
    return split_csv(line, delimiter=delimiter)


def time_unit(unit):
    unit = (unit or "s").strip()
    if unit not in EXP:
        raise ValueError(f"不支持的时间单位: {unit}")
    return EXP[unit]


VIVA_DIMENSIONS = {**{k: v.lower() for k, v in PSF_UNITS.items()}, "ω": "ohm",
                   "temperature": "temperature",
                   "time": "s", "frequency": "hz", "resistance": "ohm",
                   "capacitance": "f", "inductance": "h", "power": "w"}
X_PLACEHOLDERS = {"", "x", "x0", "x1", "time", "t", "时间"}
Y_PLACEHOLDERS = {"", "y", "y0", "y1", "val", "value"}


def paired_name(x, y):
    x_key, y_key = key(x or ""), key(y or "")
    if x_key not in X_PLACEHOLDERS:
        if y_key not in Y_PLACEHOLDERS and x_key != y_key:
            raise ValueError(f"ViVA X/Y 表头通道 {x} 与 {y} 不一致。")
        if y_key in Y_PLACEHOLDERS:
            return x
    return y or x or ""


def viva(comments, sweep=None):
    """Read ViVA ;names, ;X,Y, ;Re,Re, ;time,Voltage and ;s,V records."""
    for i, line in enumerate(comments):
        axes = split_groups(line)
        n = len(axes) // 2
        if not i or not n or [a.upper() for a in axes] != ["X", "Y"] * n:
            continue
        previous = comments[i - 1]
        # A semicolon-delimited name list can contain literal commas in
        # expressions such as V(out,ref). In a CSV name list they are quoted.
        try:
            if ";" in previous:
                names = split_groups(previous.removesuffix(","), delimiter=";")
            else:
                names = split_csv(previous)
        except csv.Error:
            names = split_csv(previous)
        if n == 1 and len(names) > 1 and re.fullmatch(r"\w+\([^()]+\)", previous):
            names = [previous]
        if len(names) == 2 * n:
            names = [paired_name(names[j], names[j+1]) for j in range(0, len(names), 2)]
        if len(names) != n:
            raise ValueError("ViVA 信号名与 X,Y 列组数量不符。")
        quantities, scales, units = [], None, None
        axis_names, axis_units = None, None
        for info in comments[i+1:]:
            fields = split_groups(info)
            if len(fields) < n * 2 and ";" in info:
                # In "s,;s,A" the first Y unit is empty, not a ",;" separator.
                fields = split_csv(info.replace(";", ","))
            if len(fields) != n * 2:
                raise ValueError("ViVA X,Y 元数据列组数量不符。")
            x_axes = fields[::2]
            if all(x.casefold() in ("re", "real") for x in fields):
                continue
            if sweep:
                if all(x.casefold() in AXIS_NAME or x.casefold() == "dc" for x in x_axes):
                    if axis_names and axis_names != x_axes:
                        raise ValueError("ViVA 元数据扫描轴不一致。")
                    axis_names = x_axes
                    quantities.append(fields[1::2])
                elif axis_units is None:
                    axis_units, units = x_axes, fields[1::2]
                else:
                    raise ValueError("ViVA 扫描轴量纲或单位无效。")
            elif all(x.casefold() in ("time", "t", "时间") for x in x_axes):
                quantities.append(fields[1::2])
            elif all(x in EXP for x in x_axes) and scales is None:
                scales = [time_unit(x) for x in x_axes]
                units = fields[1::2]
            else:
                raise ValueError("ViVA 只支持实数瞬态，每组 X 轴均须为时间轴并声明合法时间单位。")
        if sweep:
            if not axis_names or not axis_units or not all(axis_units):
                raise ValueError("ViVA 每组 X 轴均须声明扫描量及单位。")
            scales = [sweep.scale(name, unit) for name, unit in zip(axis_names, axis_units)]
        elif not quantities or scales is None:
            raise ValueError("ViVA 每组 X 轴均须明确声明 time 和时间单位。")
        traces = [label(name, unit, sweep) for name, unit in zip(names, units)]
        for row in quantities:
            for tr, quantity in zip(traces, row):
                # Voltage states a dimension, Vrms also states a convention.
                kind = quantity.casefold()
                if kind == "db" and tr.unit:
                    tr.check_dimension(kind)  # The unit row specifies dB, dBV or dBm.
                elif kind in BASES:
                    tr.check_dimension(*BASES[kind][1:])
                elif kind in VIVA_DIMENSIONS:
                    tr.check_dimension(VIVA_DIMENSIONS[kind])
        return [(2*j, 2*j+1, scales[j], tr) for j, tr in enumerate(traces)]
    return None


def split_table(line):
    # Preserve the space before the unit to distinguish V (V) from V(V).
    return re.findall(r"\S+(?:\s+(?:\[[^]]+\]|\([^()]+\)))?", line)


def has_column_separator(text):
    """Commas inside a quoted field or a print expression like V(out,ref) are data."""
    depth, quoted = 0, False
    for char in text:
        if char == '"':
            quoted = not quoted
        elif not quoted:
            if char == "(":
                depth += 1
            elif char == ")" and depth:
                depth -= 1
            elif not depth and char in ",;":
                return True
    return False


AXIS = re.compile(r"(?:(.*?)\s+)?([XY])(?:\s*[\[(]([^\])]+)[\])])?", re.I)
INDEX = {"index", "idx", "no.", "#"}


def header(fields, comments, require_units=False, declared=None, sweep=None):
    """Map selected channels to (x index, y index, input axis exponent, label)."""
    if not fields:
        return None
    start = int(fields[0].lower() in INDEX)
    h = fields[start:]
    if len(h) < 2:
        return None

    def direct_axis(text):
        if not sweep:
            match = TIME.fullmatch(text)
            return match and ("time", match[1])
        column = label(text)
        name = column.name.casefold()
        if AXIS_NAME.get(name) in SWEEP_UNITS[sweep.mode] or name == "dc":
            return column.name, column.unit
        return None

    def scale(axis):
        name, unit = axis
        if require_units and not unit:
            raise ValueError("ViVA 每组扫描列均须标明单位。" if sweep else "ViVA 每组时间列均须标明时间单位。")
        return sweep.scale(name, unit) if sweep else time_unit(unit)

    axes = [direct_axis(text) for text in h]
    if axes[0] and not any(axes[2::2] if sweep else axes[1:]):
        # X [V] and X(V) can label a signal. A named ViVA X axis (e.g.
        # DC X [V]) or X with a time unit still denotes a second sweep.
        if any((axis := AXIS.fullmatch(col)) and axis[2].upper() == "X"
               and (axis[1] or (axis[3] or "").strip().lower() in TIME_UNITS)
               for col in h[1:]):
            raise ValueError("ViVA 不能混用共享时间轴和其他 X 轴。")
        if not sweep and require_units and not axes[0][1]:
            raise ValueError("ViVA 时间列须标明时间单位。")
        exp = scale(axes[0])
        return [(start, j, exp, label(name, sweep=sweep)) for j, name in enumerate(h[1:], start + 1)]
    if len(h) % 2:
        return None
    # Repeated time columns or e.g. "/out X,/out Y,/gate X,/gate Y".
    result = []
    for j in range(0, len(h), 2):
        if axes[j]:
            exp, tr = scale(axes[j]), label(h[j+1], sweep=sweep)
        else:
            x, y = AXIS.fullmatch(h[j]), AXIS.fullmatch(h[j+1])
            if not x or x[2].upper() != "X":
                return None
            if y and y[2].upper() == "Y":
                name = paired_name(x[1], y[1])
                if not name and not declared:
                    if sweep and x[3]:
                        raise ValueError("ViVA X,Y 列缺少信号名。")
                    return viva(comments + [";".join(["X,Y"] * (len(h)//2))], sweep)
                tr = label(name or "Y", y[3] or "", sweep)
            else:
                tr = label(h[j+1], sweep=sweep)
                name = tr.name = paired_name(x[1], tr.name)
            if x[3]:
                exp = sweep.scale("", x[3]) if sweep else time_unit(x[3])
            elif not name and declared and len(declared) == len(h) // 2:
                # Bare X,Y placeholders may inherit the declared time scale.
                exp = declared[j // 2][2]
            else:
                if sweep:
                    raise ValueError("ViVA 每组 X 轴均须明确标明扫描单位。")
                raise ValueError("ViVA 每组 X 轴均须明确标明时间单位，例如 X [s]。")
        result.append((start + j, start + j + 1, exp, tr))
    return result


def tabular(lines, wanted, fmt, dialect, budget, sweep=None):
    """Merge monotone decimal time streams without buffering the slowest axis's entire lag."""
    def timestamps(stream):
        stream.seek(0)
        for raw in stream:
            exact = Decimal(raw.decode("ascii"))
            yield float(exact), exact

    with ExitStack() as files:
        pending = {}
        traces = _table_rows(lines, wanted, fmt, dialect, budget, files, pending, sweep)
        previous = previous_exact = None
        for stamp, exact in heapq.merge(*(timestamps(stream) for stream in pending.values())):
            if stamp == previous and previous_exact != exact:
                unit = sweep.unit if sweep else "s"
                raise ValueError(f"ViVA 跨通道{'扫描值' if sweep else '时间'} {previous_exact} 与 {exact} {unit} 超出双精度相对分辨率。")
            previous, previous_exact = stamp, exact
        return traces


def _table_rows(lines, wanted, fmt, dialect, budget, files, pending, sweep):
    comments, groups, chosen = [], None, []
    split, expected, headings = None, 0, None
    for line_no, line in lines:
        if line.startswith(";"):
            if groups is not None:
                raise ValueError(f"第 {line_no} 行出现新的 ViVA 元数据头，拒绝拼接多块波形。")
            comments.append(line[1:].strip().rstrip(";"))
            continue
        if line.startswith(("*", "//")) or re.fullmatch(r"[-=+\s]+", line) or line.lower() in ("x", "y", "end"):
            continue
        if groups is None:
            text = line.lstrip("#").strip()
            split = split_groups if fmt == "vcsv" or has_column_separator(text) else split_table
            fields = split(text)
            if not fields:
                continue
            is_data = bool(NUMBER.fullmatch(fields[0]))
            declared = viva(comments, sweep) if comments else None
            if is_data:
                groups = declared
                if not groups:
                    # Some exports place the shared time header in a comment.
                    for entry in reversed(comments):
                        groups = header(split(entry), [], fmt == "vcsv", sweep=sweep)
                        if groups:
                            break
            else:
                groups = header(fields, comments, fmt == "vcsv", declared, sweep)
                if declared is not None:
                    if groups is None:
                        raise ValueError("ViVA 表头与注释元数据不一致。")
                    if [g[:3] for g in groups] != [g[:3] for g in declared]:
                        raise ValueError("ViVA 表头与元数据扫描轴不一致。" if sweep else "ViVA 表头与元数据时间轴不一致。")
                    for group, declaration in zip(groups, declared):
                        column, meta = group[3], declaration[3]
                        name = column.name.strip().casefold()
                        if (name not in Y_PLACEHOLDERS and
                                name != meta.name.strip().casefold()):
                            raise ValueError(f"ViVA 表头通道 {column.name} 与元数据通道 {meta.name} 不一致。")
                        if column.unit and meta.unit and column.unit != meta.unit:
                            c_exp, c_dim, c_conv = unit_parts(column.unit, "spectre")
                            m_exp, m_dim, m_conv = unit_parts(meta.unit, "spectre")
                            if (c_exp, c_dim) != (m_exp, m_dim) or (c_conv != m_conv and c_conv != c_dim):
                                raise ValueError(f"ViVA 通道 {meta.name} 表头单位 {column.unit} 与元数据单位 {meta.unit} 不一致。")
                        if not meta.unit and column.unit:
                            meta.unit = column.unit  # number() converts suffixed cells into this unit.
                    groups = declared
            if not groups:
                continue
            for _, _, _, tr in groups:
                if tr.dimension and tr.unit:
                    tr.check_dimension(*unit_parts(tr.unit, "spectre")[1:])
            expected = groups[-1][1] + 1
            chosen = [groups[i] for i in select([group[3] for group in groups], wanted)]
            if not is_data:
                headings = fields
                continue
        elif line.startswith("#"):
            continue
        else:
            fields = split(line)
            if fields == headings:
                continue
        if len(fields) != expected:
            raise ValueError(f"第 {line_no} 行需要 {expected} 列，实际 {len(fields)} 列。")
        paired = len(groups) > 1 and groups[0][0] != groups[1][0]
        budget.consume(sum(bool(fields[x] or fields[y]) for x, y, _, _ in groups) if paired else len(groups))
        stamps = {}
        for x, y, exp, tr in chosen:
            if not fields[x] and not fields[y] and paired:
                continue  # ragged ViVA pairs have trailing empty cells
            if x not in stamps:
                stamps[x] = axis_number(fields[x], dialect, exp, sweep)
            tr.add(stamps[x], number(fields[y], dialect, trace=tr), sweep)
        if paired and len(chosen) > 1:
            # A timestamp shared by all axes is already protected against
            # rounding collisions by Trace.add on each individual channel.
            if len(stamps) == len(chosen) and len(set(stamps.values())) == 1:
                continue
            for x, (exact, _) in stamps.items():
                if x not in pending:
                    pending[x] = files.enter_context(tempfile.SpooledTemporaryFile(max_size=AXIS_BUFFER_BYTES))
                pending[x].write(f"{exact}\n".encode("ascii"))
    if not chosen:
        if sweep:
            raise ValueError(f"未识别 --sweep {sweep.mode} 扫描表头，请核对轴名和单位。")
        raise ValueError("未识别瞬态表头，需 time、time [us] 或 ViVA X,Y 列。")
    return [group[3] for group in chosen]


def read_wave(path, fmt, wanted, dialect="auto", max_input_points=MAX_INPUT_POINTS, sweep=None):
    digest = sha256()
    budget = InputBudget(max_input_points)

    def records(handle):
        for n, raw in enumerate(handle, 1):
            digest.update(raw)
            if b"\0" in raw:
                raise ValueError("不支持二进制 PSF，请导出 PSF ASCII 或 ViVA CSV。")
            line = raw.decode("utf-8-sig" if n == 1 else "utf-8").strip()
            if line:
                yield n, line

    with path.open("rb") as data:
        lines = records(data)
        first = next(lines, None)
        if first is None:
            raise ValueError("输入文件为空。")
        if fmt == "auto" and first[1].upper() in {"HEADER", "TYPE", "SWEEP", "TRACE", "VALUE"}:
            fmt = "psfascii"
        if fmt == "auto" and path.suffix.lower() == ".vcsv":
            fmt = "vcsv"
        rows = chain([first], lines)
        traces = (psf(rows, wanted, dialect, budget, sweep) if fmt == "psfascii"
                  else tabular(rows, wanted, fmt, dialect, budget, sweep))
    for tr in traces:
        if tr.duplicates:
            warn(f"{tr.name} 合并 {tr.duplicates} 个重复时间戳，采用最后值。")
        if len(tr.t) < 2:
            raise ValueError(f"{tr.name} 有效采样点不足两个。")
    return traces, digest.hexdigest()


def align(traces, start, stop, sweep=None):
    """Union of sample coordinates in the common domain. Never extrapolate."""
    lo = max(start, max(tr.t[0] for tr in traces))
    hi = min(stop, min(tr.t[-1] for tr in traces))
    if lo >= hi:
        raise ValueError("各信号无共同扫描区间。" if sweep else "各信号与指定时间窗无共同可用区间。")
    base = traces[0].t
    if all(tr.t == base for tr in traces):
        left, right = bisect_left(base, lo), bisect_right(base, hi)
        times = base[left:right]
        for tr in traces:
            tr.t, tr.y = times, tr.y[left:right]
    else:
        logarithmic = sweep and sweep.mode == "ac"
        if sweep:
            method = "对数频率" if logarithmic else "扫描值"
            warn(f"ViVA 扫描点不同，在公共区间 [{lo}, {hi}] {sweep.unit} 内按{method}插值。")
        else:
            warn(f"ViVA 时间轴不同，在公共区间 [{lo}, {hi}] s 内按时间并集线性插值。")
        times = array("d")
        for stamp in heapq.merge(*(tr.t for tr in traces)):
            if lo <= stamp <= hi and (not times or stamp != times[-1]):
                times.append(stamp)
        for tr in traces:
            out = array("d")
            j = 0
            period = {"deg": 360, "°": 360, "rad": math.tau,
                      "radian": math.tau, "radians": math.tau}.get(tr.unit.lower())
            for stamp in times:
                while tr.t[j] < stamp:
                    j += 1
                if tr.t[j] == stamp:
                    out.append(tr.y[j])
                else:
                    a, b = tr.y[j-1], tr.y[j]
                    x0, x1 = tr.t[j-1], tr.t[j]
                    f = (stamp - x0) / (x1 - x0)
                    if logarithmic:
                        low, high = math.log10(x0), math.log10(x1)
                        if low != high:
                            f = (math.log10(stamp) - low) / (high - low)
                        # Interpolate a wrapped phase via its shortest arc.
                        if period and abs(b - a) > period / 2:
                            b = a + math.remainder(b - a, period)
                    out.append(min(max(a, b), max(min(a, b), a + (b - a) * f)))
            tr.t, tr.y = times, out
    if len(times) < 2:
        raise ValueError("公共区间内至少需要两个扫描点。" if sweep else "时间窗内至少需要两个不同采样时刻。")
    return times


def extrema(times, traces):
    protected = {0, len(times) - 1}
    series = []
    for tr in traces:
        low, high = tr.y.index(min(tr.y)), tr.y.index(max(tr.y))
        protected.update((low, high))
        series.append(dict(name=tr.name, unit=tr.unit, min=tr.y[low], max=tr.y[high],
                           atMin=times[low], atMax=times[high]))
    return protected, series


def sample(size, traces, protected, limit):
    if size <= limit:
        return range(size)
    if limit < len(protected):
        raise ValueError(f"保留首末点及所有通道极值至少需要 --max-rows {len(protected)}。")
    keep = set(protected)
    bins = (limit - len(keep)) // (2 * len(traces))
    for b in range(bins):
        indexes = range(b * size // bins, (b + 1) * size // bins)
        for tr in traces:
            keep.add(min(indexes, key=tr.y.__getitem__))
            keep.add(max(indexes, key=tr.y.__getitem__))
    # Flat traces leave room. Choose equally spaced ranks among unselected rows.
    remaining = limit - len(keep)
    if remaining:
        free = size - len(keep)
        ranks = {(2*j+1) * free // (2 * remaining) for j in range(remaining)}
        extras = (i for i in range(size) if i not in keep)
        keep |= {i for r, i in enumerate(extras) if r in ranks}
    return sorted(keep)


# Match AW's additional sweep columns after normalizing Unicode, including
# aliases such as "frequency / MHz" that a plain name comparison would miss.
AW_SWEEP = re.compile(r"(freq|frequency|频率|f|temp|temperature|温度|vdc|vin_dc|idc|iout_dc)"
                      r"(?:(?:\s*[\[(/_]\s*|\s+)([a-zμ°]+)\s*[\])]?)?")


def check_sweep_headers(traces, sweep):
    for tr in traces:
        header = key(tr.header)
        match = AW_SWEEP.fullmatch(header)
        collision = key(tr.name) == sweep.name or TIME.fullmatch(header)
        if match and (match[1] != "f" or match[2]):
            base = AXIS_NAME[match[1]]
            try:
                collision = collision or unit_parts(match[2] or base, "spectre")[1:] == BASES[base.lower()][1:]
            except ValueError:
                pass  # A signal such as F_REF has no sweep unit.
        if collision:
            raise ValueError(f"信号列与扫描轴名称冲突：{tr.header}")


def encode(times, traces, protected, limit, unit, sweep=None):
    limit = min(limit, MAX_ROWS)
    head = StringIO(newline="")
    # core_wave also checks name uniqueness independently of the column units.
    if sweep:
        check_sweep_headers(traces, sweep)
        axis, unit = sweep.name, sweep.unit
    else:
        names = {key(tr.name) for tr in traces}
        axis = next((name for name in ("time", "t", "时间") if name not in names), None)
        if axis is None:
            raise ValueError("通道已占用全部时间轴名称，请用 --signals 分批导出 time、t 和 时间。")
    csv.writer(head, lineterminator="\n").writerow([f"{axis} [{unit}]", *(t.header for t in traces)])
    while True:
        chosen = sample(len(times), traces, protected, limit)
        data = bytearray(head.getvalue().encode("utf-8"))
        for j in chosen:
            # Keep the exact shortest round-trip decimal when changing the time scale.
            stamp = repr(times[j])
            if not sweep and EXP[unit]:
                scaled = Decimal(stamp).scaleb(-EXP[unit])
                stamp = format(scaled, "f") if -6 <= scaled.adjusted() <= 18 else str(scaled)
            row = ",".join([stamp, *(repr(tr.y[j]) for tr in traces)])
            data.extend((row + "\n").encode("ascii"))
        if len(data) <= MAX_BYTES:
            if len(times) > len(chosen):
                warn(f"降采样 {len(times)} → {len(chosen)} 行，保留首末点及各通道全局极值。")
            return data, len(chosen)
        warn("CSV 超过 8 MiB，进一步减少采样行数。")
        limit = max(len(protected), int(len(chosen) * MAX_BYTES / len(data) * 0.97))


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


def publish_new(output, data, sidecar, payload):
    """Stage both files, then publish without replacing concurrent exports."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        csv_tmp = Path(folder) / "wave.csv"
        csv_tmp.write_bytes(data)
        if payload is None:
            _publish_file(csv_tmp, output)
            return
        meta_tmp = Path(folder) / "source.json"
        meta_tmp.write_bytes(payload.encode("utf-8"))
        identity = _publish_file(meta_tmp, sidecar)
        published = None
        try:
            published = _publish_file(csv_tmp, output)  # Make the review CSV visible last.
            if not os.path.samestat(identity, sidecar.lstat()):
                raise FileExistsError(f"发布过程中旁路已被替换：{sidecar}")
        except BaseException:
            if published is not None:
                _unlink_if_ours(output, published)
            _unlink_if_ours(sidecar, identity)
            raise


def convert(args):
    sweep = None if args.sweep == "tran" else Sweep(args.sweep)
    if sweep and (args.tstart is not None or args.tstop is not None or args.time_unit != "s"):
        raise ValueError("--tstart、--tstop 和 --time-unit 仅适用于瞬态。")
    if args.max_input_points < 1:
        raise ValueError("--max-input-points 必须为正整数。")
    if args.max_rows < 2:
        raise ValueError("--max-rows 至少为 2。")
    if args.max_rows > MAX_ROWS:
        warn("工作台最多接收 100000 行，已限制 --max-rows。")
    wanted = split_csv(args.signals) if args.signals is not None else []
    if args.signals is not None and (not wanted or any(not name for name in wanted)):
        raise ValueError("--signals 不能为空。")
    start = number(args.tstart, args.dialect, "s") if args.tstart is not None else -math.inf
    stop = number(args.tstop, args.dialect, "s") if args.tstop is not None else math.inf
    output = args.output
    sidecar = Path(str(output) + ".source.json")
    targets = [output, sidecar] if args.write_source_meta else [output]
    for path in targets:
        if path.exists() or path.is_symlink():
            raise ValueError(f"为保护原件，请使用新的输出文件名: {path}")

    traces, digest = read_wave(args.input, args.format, wanted, args.dialect, args.max_input_points, sweep)
    times = align(traces, start, stop, sweep)
    protected, series = extrema(times, traces)
    data, count = encode(times, traces, protected, args.max_rows, args.time_unit, sweep)
    payload = None
    if args.write_source_meta:
        fields = dict(wavePath=str(args.input.resolve()), waveFile=output.name,
                      simCondition=args.sim_condition)
        for k, v in fields.items():
            if BAD.search(v) or len(v.strip()) > (512 if k == "wavePath" else 240):
                raise ValueError(f"{k} 含控制字符或超过工作台长度限制。")
        fields["simCondition"] = args.sim_condition.strip()
        axis = dict(sweep=sweep.mode, axisName=sweep.name, axisUnit=sweep.unit) if sweep else dict(timeUnit="s")
        meta = dict(**fields, sha256=digest, csvSha256=sha256(data).hexdigest(),
                    series=series, **axis, inputRows=len(times), outputRows=count)
        payload = json.dumps(meta, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    publish_new(output, data, sidecar, payload)
    print(f"{output}: {count} 行，{len(traces)} 通道，{len(data)} 字节。")


def main():
    parser = argparse.ArgumentParser(description="将 PSF ASCII、ViVA CSV 或 print 表转成工作台 CSV（仅新建）。")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--format", choices=("auto", "psfascii", "vcsv", "table"), default="auto")
    parser.add_argument("--sweep", choices=("tran", "ac", "dc", "temp"), default="tran",
                        help="默认瞬态。ac 为正频率，dc 为电压/电流，temp 为摄氏温度，扫描值须严格递增")
    parser.add_argument("--dialect", choices=("auto", "spectre", "spice"), default="auto",
                        help="auto 按 Spectre 处理 M=1e6，spice 按 M=1e-3，二者均支持 meg=1e6")
    parser.add_argument("--signals", help="逗号分隔、按指定顺序输出，如 VOUT,VIN,ILOAD")
    parser.add_argument("--time-unit", choices=("s", "ms", "us", "ns"), default="s",
                        help="输出时间单位，默认 s")
    parser.add_argument("--tstart", help="时间窗起点（秒，含）")
    parser.add_argument("--tstop", help="时间窗终点（秒，含）")
    parser.add_argument("--max-rows", type=int, default=50_000)
    parser.add_argument("--max-input-points", type=int, default=MAX_INPUT_POINTS,
                        help="输入总采样点上限，按通道累计（含未选通道和重复点），默认 5000000")
    parser.add_argument("--sim-condition", default="", help="写入侧车的工况")
    parser.add_argument("--write-source-meta", action="store_true", help="另写 <output>.source.json")
    args = parser.parse_args()
    try:
        convert(args)
    except (OSError, ValueError, csv.Error, DecimalException) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
