"""Deterministic field-level comparison of two gate.detail snapshots. No I/O.
Only the accepted base named by the current record may be compared. Geometry
is compared as supplied, never inferred from a drawing, ordering or proximity.
"""

from collections import Counter
import hashlib
import json
import re
import unicodedata

from core_basis import DEVICE_KEYS, instance_parameters, number as _number, parameter_rows


_LIMIT = 120
_ABSENT = object()
_NOTICE = "仅对照可识别的材料字段。无差异不表示工程验证通过，核验状态沿用提交记录。"
_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029\u202a-\u202e\u2066-\u2069]")
_VIEWS = (("schematic", "原理图"), ("layout", "版图"))


def _clean(value, limit):
    text = _UNSAFE.sub(lambda m: f"\\u{ord(m[0]):04x}", value)
    if len(text) <= limit:
        return text
    suffix = "…[" + hashlib.sha256(text.encode("utf8")).hexdigest()[:10] + "]"
    return text[: limit - len(suffix)] + suffix


def _text(value):
    if value is _ABSENT:
        return "未提供"
    if value is None:
        return "无值"
    if value == "":
        return "空白"
    if type(value) is str:
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _named(v):
    return type(v) is str and bool(v.strip()) and not _UNSAFE.search(v)


def _same_value(left, right):
    """JSON booleans are distinct from numbers, including inside parameter arrays and objects."""
    if type(left) is not type(right):
        return _number(left) and _number(right) and left == right
    if type(left) is list:
        return len(left) == len(right) and all(_same_value(a, b) for a, b in zip(left, right))
    if type(left) is dict:
        return left.keys() == right.keys() and all(_same_value(left[k], right[k]) for k in left)
    return left == right


def _validate(previous, current):
    if type(previous) is not dict or type(current) is not dict:
        raise ValueError("需要已接收基线和本版完整材料。")
    if (
        previous.get("state") != "approved"
        or type(previous.get("major")) is not int
        or previous["major"] <= 0
        or not _named(previous.get("id"))
        or len(previous["id"]) > 80
    ):
        raise ValueError("基线必须是已接收且有明确编号和主版本的材料。")
    if not _named(previous.get("projectId")) or previous["projectId"] != current.get("projectId"):
        raise ValueError("两份材料必须来自同一项目。")

    def subject(record):
        value = record.get("subject")
        if not _named(value):
            raise ValueError("设计对象缺失。")
        return unicodedata.normalize("NFKC", value.strip()).casefold()

    if subject(previous) != subject(current):
        raise ValueError("设计对象不一致。")
    signature = previous.get("sha")
    if (
        not _named(signature)
        or not re.fullmatch("[a-f0-9]{64}", signature)
        or signature != current.get("baseHash")
    ):
        raise ValueError("基线摘要与当前材料不匹配，请核对已接收版本。")


class _Changes:
    def __init__(self):
        self.rows = {}
        self.total = 0
        self.skipped = Counter()

    def warn(self, reason, count=1):
        self.skipped[reason] += count

    def add(self, group, name, left, right, unit=""):
        try:
            if _same_value(left, right):
                return
            before, after = _text(left), _text(right)
        except (TypeError, ValueError, RecursionError):
            self.warn(group + " 有格式异常的值，未比较")
            return
        bucket = self.rows.setdefault(group, [])
        if before == after:
            # Numeric and textual values can look identical after conversion.
            before = f"{before} ({type(left).__name__})"
            after = f"{after} ({type(right).__name__})"
        self.total += 1
        if len(bucket) < _LIMIT:
            bucket.append(
                dict(
                    group=_clean(group, 32),
                    name=_clean(name, 100),
                    before=_clean(before, 160),
                    after=_clean(after, 160),
                    unit=_clean(unit, 24),
                )
            )

    def finish(self, base):
        # Fairly reserve space for each category before filling the remaining lines.
        buckets = list(self.rows.values())
        sizes = [0] * len(buckets)
        remaining = min(self.total, _LIMIT)
        while remaining:
            for i, group in enumerate(buckets):
                if sizes[i] < len(group):
                    sizes[i] += 1
                    remaining -= 1
                    if not remaining:
                        break
        rows = [r for group, n in zip(buckets, sizes, strict=True) for r in group[:n]]
        omitted = self.total - len(rows)
        warnings = [_NOTICE]
        if omitted:
            warnings.append(f"变化共 {self.total} 项，列出 {len(rows)} 项。其余 {omitted} 项请查两版原件。")
        for text, n in sorted(self.skipped.items()):
            if len(warnings) >= 30:
                warnings.append("另有未比较字段，请查两版原件。")
                break
            warnings.append(_clean(text + (f"（{n} 处）" if n > 1 else "") + "。", 180))
        return dict(
            baseMajor=base["major"],
            baseSha=base["sha"],
            baseId=base["id"],
            changed=self.total,
            omitted=omitted,
            warnings=warnings,
            rows=rows,
        )


def _identify(obj, *, names, ids):
    if not isinstance(obj, dict):
        return None
    if ids:
        ident = obj.get("id")
        if _named(ident) or type(ident) is int:
            return ("id", type(ident).__name__, str(ident))
        if ident is not None and ident != "":
            return None
    label = obj.get("name")
    if names and _named(label):
        return ("name", "str", label)
    return None


def _index(records, counter, group, names, ids):
    result = {}
    absent = 0
    for record in records:
        ident = _identify(record, names=names, ids=ids)
        if not ident:
            absent += 1
        else:
            result[ident] = record if ident not in result else None
    if absent:
        counter.warn(group + " 缺少可用的唯一标识，未比较", absent)
    return result, absent


def _pairs(out, group, a, b, *, names=True, ids=True, parent=""):
    """Never pair duplicates by ordinal. Pin/terminal names are local to their parent."""
    if a is None and b is None:
        return
    if type(a) is not list or type(b) is not list:
        out.warn(group + " 缺少完整的两版列表，未比较")
        return
    left, old_missing = _index(a, out, group, names, ids)
    right, new_missing = _index(b, out, group, names, ids)
    ambiguous = {k for k, v in left.items() if v is None} | {k for k, v in right.items() if v is None}
    if ambiguous:
        out.warn(group + " 存在重复标识，未比较这些对象", len(ambiguous))
        old_missing = old_missing or any(v is None for v in left.values())
        new_missing = new_missing or any(v is None for v in right.values())
    only_old, only_new = left.keys() - right.keys(), right.keys() - left.keys()
    incompatible = bool(only_old and only_new and len({k[:2] for k in only_old | only_new}) > 1)
    candidates = (left.keys() | right.keys()) - ambiguous
    labels = Counter(k[2] for k in candidates)
    for ident in sorted(candidates):
        qualifier = "" if labels[ident[2]] == 1 else f"{ident[0]}({ident[1]}) "
        label = parent + qualifier + ident[2]
        if ident in left and ident in right:
            yield label, left[ident], right[ident]
        elif incompatible or (new_missing if ident in left else old_missing):
            out.warn(group + " 两版标识不完整或不一致，未推断新增或移除")
        elif ident in left:
            out.add(group, label, "存在", "已移除")
        else:
            out.add(group, label, "无此项", "已新增")


def _fields(out, group, prefix, a, b, fields, unit=""):
    for key, label in fields:
        old, new = a.get(key, _ABSENT), b.get(key, _ABSENT)
        if old is _ABSENT and new is _ABSENT:
            continue
        if old is _ABSENT or new is _ABSENT or old is None or new is None:
            out.warn(group + " 部分属性记录不完整，未比较缺失字段")
            continue
        out.add(group, prefix + label, old, new, unit)


def _same_unit(out, group, prefix, old, new):
    old = old if _named(old) else ""
    new = new if _named(new) else ""
    if old != new:
        out.add(group, prefix + "单位", old or _ABSENT, new or _ABSENT)
        out.warn(group + " 单位改变，仅列原始读数，不换算或判断物理等价")
    elif not old:
        out.warn(group + " 未注明单位，仅核对原数值")
    return old if old == new else (old or "未注明") + " → " + (new or "未注明")


def _box(out, group, prefix, a, b, unit):
    def valid(box):
        return type(box) is list and len(box) == 4 and all(_number(v) for v in box)

    left, right = a.get("bbox"), b.get("bbox")
    if valid(left) and valid(right):
        out.add(group, prefix + "边界 bbox", left, right, unit)
    else:
        out.warn(group + " 边界数据不全，未比较 bbox")


def _parameters(out, group, prefix, old, new):
    try:
        a, _ = instance_parameters(old)
        b, _ = instance_parameters(new)
        # Compare overlapping fields before Python equality can hide true == 1.
        # If either side conflicts, show the actual direct value on both sides.
        conflicts = set()
        for inst in (old, new):
            nested = {k.casefold(): v for k, v in inst.get("params", {}).items() if type(k) is str}
            for name, value in inst.items():
                key = name.casefold()
                if key in DEVICE_KEYS and key in nested and not _same_value(value, nested[key]):
                    conflicts.add(key)
    except (ValueError, RecursionError):
        out.warn(group + " 缺少完整的两版参数表，未比较")
        return
    if conflicts:
        def direct(inst):
            return {k: v for k, v in inst.items() if k.casefold() in conflicts}

        out.warn(group + " 实例字段与参数表不一致，已单列冲突值")
        _parameter_values(out, group, prefix + "实例字段 ", direct(old), direct(new))
    _parameter_values(out, group, prefix, a, b)


def _parameter_values(out, group, prefix, a, b):
    def labels(params):
        keymap = {}
        for k in params:
            if not _named(k):
                out.warn(group + " 缺失参数名，未比较")
                continue
            name = k.casefold() if k.casefold() in DEVICE_KEYS else k
            if name in ("w", "l"):
                name = name.upper()
            keymap[name] = k if name not in keymap else None
        return keymap

    left, right = labels(a), labels(b)
    for name in sorted(left.keys() | right.keys(), key=lambda k: (k not in ("W", "L"), k)):
        if left.get(name, "") is None or right.get(name, "") is None:
            out.warn(group + " 大小写重名，未比较该参数")
            continue
        out.add(
            group,
            prefix + name,
            a[left[name]] if name in left else _ABSENT,
            b[right[name]] if name in right else _ABSENT,
        )


def _shapes(out, view, prefix, a, b, unit):
    group = view + "图形"
    for name, old, new in _pairs(out, group, a, b, names=False, parent=prefix):
        name += " · "
        _fields(
            out,
            group,
            name,
            old,
            new,
            (
                ("type", "类型"),
                ("layer", "图层"),
                ("purpose", "用途"),
                ("net", "网络"),
                ("owner", "所属对象"),
                ("text", "标注"),
            ),
        )
        if "bbox" in old or "bbox" in new:
            _box(out, group, name, old, new, unit)
        _fields(out, group, name, old, new, (("points", "顶点"), ("at", "位置"), ("width", "线宽")), unit)


def _pins(out, group, parent, a, b, unit):
    for name, old, new in _pairs(out, group, a, b, parent=parent):
        if "net" not in old or "net" not in new:
            out.warn(group + " 网名记录不全，未推断连接关系")
        _fields(out, group, name + " · ", old, new, (("name", "名称"), ("net", "网络"), ("layer", "图层")))
        xy = [[p.get("x"), p.get("y")] for p in (old, new)]
        if all(_number(n) for pts in xy for n in pts):
            out.add(group, name + " · 位置", xy[0], xy[1], unit)
        elif any(n is not None for pts in xy for n in pts):
            out.warn(group + " 坐标不全，未比较引脚位置")


def _pin_count(port):
    count = port.get("pins")
    if type(count) is list:
        return len(count)
    return count if type(count) is int and count >= 0 else None


def _view(out, view, a, b, left_unit, right_unit):
    if a is None and b is None:
        return
    if type(a) is not dict or type(b) is not dict:
        out.warn(view + " 未同时提供两个版本，未比较")
        return
    unit = _same_unit(out, view, "坐标", a.get("unit", left_unit), b.get("unit", right_unit))
    _box(out, view, "", a, b, unit)
    for name, old, new in _pairs(out, view + "实例", a.get("instances"), b.get("instances")):
        prefix = name + " · "
        _fields(
            out,
            view + "实例",
            prefix,
            old,
            new,
            (
                ("name", "名称"),
                ("master", "主单元"),
                ("orient", "朝向"),
                ("library", "库"),
                ("cell", "单元"),
                ("view", "视图"),
            ),
        )
        _box(out, view + "实例", prefix, old, new, unit)
        _parameters(out, view + "参数", prefix, old, new)
        _pins(out, view + "引脚", name + "/", old.get("pins"), new.get("pins"), unit)
        _shapes(out, view, name + "/", old.get("shapes"), new.get("shapes"), unit)
    _shapes(out, view, "", a.get("shapes"), b.get("shapes"), unit)
    group = view + "端口"
    for name, old, new in _pairs(out, group, a.get("terminals"), b.get("terminals")):
        _fields(out, group, name + " · ", old, new, (("name", "名称"), ("dir", "方向"), ("net", "网络")))
        count0, count1 = _pin_count(old), _pin_count(new)
        if count0 is None or count1 is None:
            out.warn(group + " 缺少有效 pin 数，未比较数量")
        else:
            out.add(group, name + " · pin 数", count0, count1, "个")
        if type(old.get("pins")) is list or type(new.get("pins")) is list:
            _pins(out, group + "引脚", name + "/", old.get("pins"), new.get("pins"), unit)


def _wave(out, left, right):
    if left is None and right is None:
        return
    if (
        type(left) is not dict
        or type(right) is not dict
        or any(w.get("schema", "aw.core.wave.v1") != "aw.core.wave.v1" for w in (left, right))
    ):
        out.warn("两版波形摘要缺失或格式未知，未比较")
        return
    time_unit = _same_unit(out, "波形", "时间", left.get("unit"), right.get("unit"))
    _fields(out, "波形", "", left, right, (("digest", "原始 CSV SHA-256"),))
    times = (left.get("t"), right.get("t"))
    if all(type(t) is list and len(t) >= 2 and all(_number(v) for v in t) for t in times):
        a, b = times
        out.add("波形", "起始时刻", a[0], b[0], time_unit)
        out.add("波形", "结束时刻", a[-1], b[-1], time_unit)
        out.add("波形", "窗口内采样时刻", a[1:-1], b[1:-1], time_unit)
    else:
        out.warn("波形时间窗不完整，未比较采样时刻")
    if all(type(w.get("count")) is int for w in (left, right)):
        out.add("波形", "原始采样点数", left["count"], right["count"], "点")
    if not left.get("series") or not right.get("series"):
        out.warn("两版通道列表不完整，未比较波形极值")
        return
    for label, a, b in _pairs(out, "波形", left["series"], right["series"], ids=False):
        prefix = label + " · "
        unit = _same_unit(out, "波形", prefix, a.get("unit"), b.get("unit"))
        _fields(out, "波形", prefix, a, b, (("values", "采样值"),), unit)
        for key, name in (
            ("min", "最小值"),
            ("max", "最大值"),
            ("atMin", "最小值时刻"),
            ("atMax", "最大值时刻"),
            ("final", "末值"),
        ):
            if _number(a.get(key)) and _number(b.get(key)):
                out.add("波形", prefix + name, a[key], b[key], time_unit if key.startswith("at") else unit)
            else:
                out.warn("波形部分统计量缺失，未比较相应读数")


def compare(previous, d):
    """Compare identifiable fields only and retain the exact accepted baseline identity."""
    _validate(previous, d)
    out = _Changes()
    try:
        params = [parameter_rows(r.get("parameters", [])) for r in (previous, d)]
    except ValueError:
        out.warn("设计参数格式异常，未比较")
    else:
        for name, a, b in _pairs(out, "设计参数", *params, ids=False):
            unit = _same_unit(out, "设计参数", name + " · ", a["unit"], b["unit"])
            _fields(out, "设计参数", "", a, b, (("after", name),), unit)
    for name, a, b in _pairs(out, "申报参数", previous.get("changes"), d.get("changes"), ids=False):
        # Compare the two submitted end values. A declared "before" is not the accepted baseline.
        unit = _same_unit(out, "申报参数", name + " · ", a.get("unit"), b.get("unit"))
        if all(_number(row.get("after")) or _named(row.get("after")) for row in (a, b)):
            out.add("申报参数", name, a["after"], b["after"], unit)
        else:
            out.warn("申报参数 缺少有效本版值，未比较相应读数")
    if not previous.get("checks") and not d.get("checks"):
        out.warn("两版都未记录核验项目，无法比较核验结果")
    for label, a, b in _pairs(out, "核验记录", previous.get("checks"), d.get("checks"), ids=False):
        _fields(out, "核验记录", label + " · ", a, b, (("status", "状态"), ("detail", "说明")))
    left, right = previous.get("geometry"), d.get("geometry")
    if (
        type(left) is not dict
        or type(right) is not dict
        or any(x.get("schema", "aw.design.geometry.v1") != "aw.design.geometry.v1" for x in (left, right))
    ):
        out.warn("缺少可配对的两版图纸或波形材料，未比较几何与波形")
    else:
        for key, view in _VIEWS:
            _view(out, view, left.get(key), right.get(key), left.get("unit"), right.get("unit"))
        _wave(out, left.get("wave"), right.get("wave"))
        if not any(k in left or k in right for k in ("layout", "schematic", "wave")):
            out.warn("无可识别的图纸或波形字段，未比较材料内容")
    return out.finish(previous)
