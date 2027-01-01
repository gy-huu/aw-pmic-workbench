"""Summarize CSV sweeps. Display samples always come from real input rows."""

from array import array
from bisect import bisect_left
import csv
from decimal import Context, Decimal, DecimalException
from hashlib import sha256
import heapq
from io import StringIO
from itertools import pairwise
import math
import re
import unicodedata


MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 100_000
MAX_POINTS = 600
_CELL_LIMIT = 96
_TIME_EXPONENT = {"s": 0, "ms": -3, "us": -6, "µs": -6, "μs": -6, "ns": -9, "ps": -12}
_TIME = re.compile(
    r"(?P<name>time|t|时间)"
    r"(?:\s*\(\s*([a-zµμ]+)\s*\)|\s*\[\s*([a-zµμ]+)\s*\]|"
    r"(?:\s*[/_]\s*|\s+)([a-zµμ]+))?",
    re.I,
)
_SWEEP_NAMES = {
    "freq": "Hz", "frequency": "Hz", "频率": "Hz", "f": "Hz",
    "temp": "°C", "temperature": "°C", "温度": "°C",
    "vdc": "V", "vin_dc": "V", "idc": "A", "iout_dc": "A",
}
_SWEEP = re.compile(
    rf"(?P<name>{'|'.join(_SWEEP_NAMES)})"
    r"(?:\s*\(\s*([a-zµμ°]+)\s*\)|\s*\[\s*([a-zµμ°]+)\s*\]|"
    r"(?:\s*[/_]\s*|\s+)([a-zµμ°]+))?"
)
_SWEEP_UNITS = {
    "s": _TIME_EXPONENT,
    "Hz": {"hz": 0, "khz": 3, "ghz": 9},
    "°C": {"°c": 0, "c": 0, "degc": 0},
    "V": {"v": 0},
    "A": {"a": 0, "ua": -6, "µa": -6, "μa": -6},
}
_RADIANS = ("rad", "radian", "radians")
_PHASE_UNITS = ("deg", "°", *_RADIANS)
_NUM = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_BAD = re.compile(r"[\x00-\x1f\x7f\ufeff\u202a-\u202e\u2066-\u2069]")
_UNIT = r"(?:[fpnumµμkKMGTP]|meg)?(?:V|A|W|s|Hz|F|H|Ω|Ohm|ohm|C|K|dB|dBm|%|ppm|deg|rad|°|°C)"
_ATTACHED_UNIT = re.compile(rf"{_UNIT}(?:/{_UNIT})?")


def _need(condition, message):
    if not condition:
        raise ValueError(message)


def _column(raw):
    text = raw.strip()
    _need(
        text and len(text) <= 120 and not _BAD.search(raw),
        "列名不能为空、过长或包含控制字符。",
    )
    normalized = unicodedata.normalize("NFKC", text)
    _need(normalized[0] not in "=+-@" and "=" not in normalized, "列名不能是公式。")
    return text


def _sweep(text, *, pmic_only=True):
    """Use the same strict axis grammar to detect a second sweep among signals."""
    parsed = _TIME.fullmatch(text) or _SWEEP.fullmatch(text.lower())
    if not parsed:
        return None
    name, a, b, c = parsed.groups()
    name = name.casefold()
    suffix = a or b or c
    if name == "f" and not suffix:
        return None
    axis = _SWEEP_NAMES.get(name, "s")
    units = _SWEEP_UNITS[axis]
    unit = (suffix or axis).lower()
    if not pmic_only:
        legacy = {"Hz": {"mhz": 6}, "V": {"mv": -3}, "A": {"ma": -3}}.get(axis, {})
        if unit in legacy:
            return name, axis, legacy[unit]
    # Preserve legacy time labels such as TIME [MS]. Only electrical axes distinguish m from M.
    elif axis in ("Hz", "V", "A"):
        if unit == "m" + axis.lower():
            suffix_pos = next((parsed.start(i) for i in (2, 3, 4) if parsed.group(i)), -1)
            raw_prefix = text[suffix_pos] if 0 <= suffix_pos < len(text) else ""
            return name, axis, -3 if raw_prefix == "m" else 6
        if unit == "meg" + axis.lower():
            return name, axis, 6
    if unit in units:
        return name, axis, units[unit]
    return None


def _signal(raw, *, ac=False, pmic_only=True):
    name, unit = _column(raw), ""
    square = re.fullmatch(r"(.*?)\s*\[([^\[\]]*)\]", name)
    parens = re.fullmatch(r"(.*?)\(([^()]*)\)", name)
    if square and not re.fullmatch(r"[0-9]+(?::[0-9]+)?", square[2]):
        name, unit = square.groups()
        _need(unit.strip(), "信号单位不能为空。")
    elif parens:
        # Spaced suffixes are explicit. Keep attached probe arguments such as ID(M_HS).
        stem, inner = parens.groups()
        ac_units = ("db", *_PHASE_UNITS) if pmic_only else ("db", "deg")
        if stem[-1:].isspace() or (
            stem.strip().upper() not in ("V", "I", "P", "VT", "IT")
            and (_ATTACHED_UNIT.fullmatch(inner.strip()) or (ac and inner.strip().lower() in ac_units))
        ):
            name, unit = stem, inner
            _need(unit.strip(), "信号单位不能为空。")
    name, unit = name.strip(), unit.strip()
    _need(name and len(name) <= 96, "信号列缺少名称或名称超过 96 字。")
    _need(
        not unit
        or (len(unit) <= 24 and unit[0] not in "=+-@" and re.fullmatch(r"[\w/°%Ω·.^*−+\- ]+", unit)),
        "信号单位包含无效字符或超过 24 字。",
    )
    return name, unit


def _value(cell, line, column, *, exponent=0, context=None):
    raw = cell.strip()
    if not raw or len(cell) > _CELL_LIMIT or _BAD.search(cell) or not _NUM.fullmatch(raw):
        raise ValueError(f"第 {line} 行第 {column} 列需要普通数值，不接受空白、公式或文本。")
    try:
        # Round only once, in base units. Multiplying two floats can collapse adjacent samples.
        if exponent:
            value = float(Decimal(raw, context=context).scaleb(exponent, context=context))
        else:
            value = float(raw)
    except DecimalException:
        raise ValueError(f"第 {line} 行第 {column} 列的数值超出单位换算范围。") from None
    if not math.isfinite(value) or (value == 0 and re.search("[1-9]", raw.lower().partition("e")[0])):
        raise ValueError(f"第 {line} 行第 {column} 列的数值超出可表示的有限范围。")
    # A JSON round trip through the browser can turn integer-valued floats into geometry ints.
    if abs(value) >= 2**53:
        raise ValueError(f"第 {line} 行第 {column} 列的数值超出图纸安全整数范围。")
    return 0.0 if value == 0 else value


def _runs(values):
    """Yield each monotonic run's full excursion and the edges of its final plateau."""
    direction = run_start = edge = 0
    for i in range(1, len(values)):
        before, after = values[i - 1], values[i]
        if before == after:
            continue
        change = 1 if after > before else -1
        if direction and change != direction:
            yield abs(before - values[run_start]), edge, i - 1
            run_start = i - 1
        direction, edge = change, i
    if direction:
        yield abs(values[-1] - values[run_start]), edge, len(values) - 1


def _turns(values):
    """Rank each turn by the smaller full excursion on either side."""
    for (left, start, end), (right, _, _) in pairwise(_runs(values)):
        magnitude = min(left, right)
        yield magnitude, start
        if end != start:
            yield magnitude, end


def _select(size, channels, extrema):
    """Protect extrema for every channel before filling shared envelope and coverage gaps."""
    if size <= MAX_POINTS:
        return range(size)
    keep = {0, size - 1}
    for low, high in extrema:
        keep.update((low, high))
    # Reserve a separate quota for each trace: large voltages must not crowd out tiny currents.
    quota = (MAX_POINTS - len(keep)) // (3 * len(channels))
    for values in channels:
        for _, index in heapq.nlargest(quota, _turns(values), key=lambda item: item[0]):
            keep.add(index)
    blocks = (MAX_POINTS - len(keep)) // (2 * len(channels))
    for i in range(blocks):
        indexes = range(i * size // blocks, (i + 1) * size // blocks)
        for values in channels:
            keep.add(min(indexes, key=values.__getitem__))
            keep.add(max(indexes, key=values.__getitem__))
    # Flat or aligned traces often leave spare slots. Split the largest remaining index gaps.
    ordered = sorted(keep)
    gaps = [(ordered[i - 1] - ordered[i], ordered[i - 1], ordered[i]) for i in range(1, len(ordered))]
    heapq.heapify(gaps)
    while len(keep) < MAX_POINTS:
        _, left, right = heapq.heappop(gaps)
        mid = (left + right) // 2
        keep.add(mid)
        heapq.heappush(gaps, (left - mid, left, mid))
        heapq.heappush(gaps, (mid - right, mid, right))
    return sorted(keep)


def _parse(text, *, pmic_only=True):
    rows = csv.reader(StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    header = next(rows, [])
    _need(2 <= len(header) <= 9, "需要横轴列和 1 至 8 个具名信号列。")
    first = _column(header[0])
    sweep = _sweep(first, pmic_only=pmic_only)
    if not sweep and _TIME.fullmatch(first):
        raise ValueError("时间单位仅支持 s、ms、us、µs、ns、ps。")
    _need(sweep, "第一列应为时间、频率、温度或直流电压、电流扫描列，请检查名称和单位。")
    axis_name, axis, exponent = sweep
    # Retain every possible input digit, independently of the caller's decimal precision.
    context = Context(prec=_CELL_LIMIT)
    seen = {axis_name}
    labels = []
    for raw in header[1:]:
        name, unit = _signal(raw, ac=axis == "Hz", pmic_only=pmic_only)
        key = unicodedata.normalize("NFKC", name).casefold()
        _need(
            key not in seen and not _sweep(raw.strip(), pmic_only=pmic_only),
            "信号列名重复，或出现第二个时间列或第二个扫描列。",
        )
        seen.add(key)
        labels.append((name, unit))
    times = array("d")
    channels = [array("d") for _ in labels]
    for row in rows:
        line = rows.line_num
        _need(len(times) < MAX_ROWS, f"数据超过 {MAX_ROWS} 行，请先缩小数据范围。")
        _need(len(row) == len(header), f"第 {line} 行列数不匹配，不能跳过缺行或空行。")
        x = _value(row[0], line, 1, exponent=exponent, context=context)
        if axis == "Hz":
            _need(x > 0 and (not times or x > times[-1]), f"第 {line} 行频率必须大于零且严格递增。")
        elif times and x <= times[-1]:
            label = "时间" if axis == "s" else "扫描值"
            raise ValueError(f"第 {line} 行{label}必须严格递增，不能重复或倒序。")
        times.append(x)
        for i, values in enumerate(channels):
            values.append(_value(row[i + 1], line, i + 2))
    _need(len(times) >= 2, "波形数据至少需要两个有效采样点。")
    return axis, times, labels, channels


def _metric(value):
    _need(math.isfinite(value) and abs(value) < 2**53, "波形统计量超出图纸安全数值范围。")
    return 0.0 if value == 0 else float(value)


def _steady(times, values):
    # Strict ordering makes the last 20% of elapsed time a contiguous slice.
    cutoff = float((Decimal(str(times[0])) + 4 * Decimal(str(times[-1]))) / 5)
    start = bisect_left(times, cutoff)
    if len(times) - start < 2:
        start = len(times) - max(2, len(times) // 5)
    tail = values[start:]
    mean = _metric(math.fsum(tail) / len(tail))
    ripple = _metric(max(tail) - min(tail))
    band = max(0.01 * abs(mean), 0.5 * ripple, 1e-12)
    lower, upper = mean - band, mean + band
    settled = times[0]
    for j in range(len(values) - 1, -1, -1):
        if not lower <= values[j] <= upper:
            if j == len(values) - 1 or abs(values[-1] - mean) > band:
                settled = times[-1]
            else:
                settled = times[j + 1]
            break
    return dict(steadyMean=mean, steadyRipplePp=ripple, settlingTime=settled)


def _crossing(values, target):
    """First descending segment and the fraction from its left sample to the crossing."""
    for j in range(1, len(values)):
        left, right = values[j - 1], values[j]
        if left >= target >= right and left > right:
            return j, (left - target) / (left - right)
    return None


def _interpolate(values, j, fraction):
    if fraction == 1:
        return values[j]
    return values[j - 1] + fraction * (values[j] - values[j - 1])


def _frequency_at(times, j, fraction):
    """The crossing fraction is shared by log frequency, dB gain and unwrapped phase."""
    left, right = times[j - 1], times[j]
    if fraction in (0, 1) or left <= 0 or right <= 0:
        return _interpolate(times, j, fraction)
    low, high = math.log10(left), math.log10(right)
    # log10 can round adjacent positive floats to the same value.
    return min(right, max(left, 10.0 ** (low + fraction * (high - low))))


def _phase_degrees(values, unit):
    """Unwrap only the analysis copy, preserving the original samples and their extrema."""
    radians = unit.strip().lower() in _RADIANS
    phase = array("d")
    previous = None
    offset = 0.0
    for sample in values:
        angle = math.degrees(sample) if radians else sample
        if previous is not None:
            delta = angle - previous
            if abs(delta) > 180.0:
                # Compare adjacent raw angles so exact +/-180° steps keep their sign after a wrap.
                turns = math.ceil((abs(delta) - 180.0) / 360.0)
                offset -= math.copysign(360.0 * turns, delta)
        phase.append(angle + offset)
        previous = angle
    return phase


def _ac_summary(times, gain, phase):
    summary = dict(dcGainDb=gain[0])
    unity = _crossing(gain, 0.0)
    if unity:
        summary["ugbHz"] = _metric(_frequency_at(times, *unity))
    if phase is None:
        return summary

    # Spectre stb starts near +180° and reaches its stability boundary at 0°.
    target = 0.0 if phase[0] > 45.0 else -180.0
    if unity:
        summary["phaseMarginDeg"] = _metric(_interpolate(phase, *unity) - target)
    boundary = _crossing(phase, target)
    if boundary:
        summary["gainMarginDb"] = _metric(-_interpolate(gain, *boundary))
    return summary


def _legacy_ac_summary(times, gain, phase):
    summary = dict(dcGainDb=gain[0])
    unity = _crossing(gain, 0.0)
    if unity:
        summary["ugbHz"] = _metric(_interpolate(times, *unity))
    if phase is None:
        return summary
    positive_loop = phase[0] > 45 and min(phase) > -180
    target = 0.0 if positive_loop else -180.0
    for j in range(1, len(phase)):
        left, right = phase[j - 1], phase[j]
        if positive_loop and 0 <= left and right <= 360 and right - left > 180:
            right -= 360.0
        if unity and j == unity[0]:
            ph = left + unity[1] * (right - left)
            pm = (ph - 360.0 if ph > 180 else ph) if positive_loop else ph + 180.0
            summary["phaseMarginDeg"] = _metric(pm)
        if left > target >= right and "gainMarginDb" not in summary:
            at_boundary = _interpolate(gain, j, (left - target) / (left - right))
            if at_boundary < 0:
                summary["gainMarginDb"] = _metric(-at_boundary)
    return summary


def summarize(text: str, *, pmic_only: bool = True) -> dict:
    """Normalize only the sweep axis. Signal values retain their original units."""
    _need(
        type(text) is str and 0 < len(text) <= MAX_BYTES,
        "请提供不超过 8 MiB 的波形 CSV 文本。",
    )
    try:
        raw = text.encode("utf-8")
    except UnicodeError:
        raise ValueError("请提供有效的 UTF-8 CSV 文本。") from None
    _need(len(raw) <= MAX_BYTES, "波形 CSV 超过 8 MiB，请先缩小数据范围。")
    try:
        axis, times, labels, channels = _parse(text, pmic_only=pmic_only)
    except csv.Error:
        raise ValueError("CSV 引号、换行或单元格长度异常，请检查原文。") from None
    extrema = [(values.index(min(values)), values.index(max(values))) for values in channels]
    chosen = _select(len(times), channels, extrema)
    series = []
    gain = phase = None
    for i, values in enumerate(channels):
        low, high = extrema[i]
        name, unit = labels[i]
        channel = dict(
            name=name,
            unit=unit,
            values=[values[j] for j in chosen],
            min=values[low],
            max=values[high],
            atMin=times[low],
            atMax=times[high],
            final=values[-1],
        )
        if axis == "s" and len(times) >= 5:
            channel.update(_steady(times, values))
        elif axis == "Hz":
            if pmic_only:
                angle_unit = unit.lower() in _PHASE_UNITS
                if unit.lower() == "db" or (not angle_unit and "db" in name.lower()):
                    if gain is None:
                        gain = values
                    crossing = _crossing(values, values[0] - 3.0)
                    if crossing:
                        channel["bandwidth3dBHz"] = _metric(_frequency_at(times, *crossing))
                elif phase is None and (angle_unit or re.search(r"phase|相位", name, re.I)):
                    phase = _phase_degrees(values, unit)
            else:
                if unit.lower() == "db" or "db" in name.lower():
                    if gain is None:
                        gain = values
                    crossing = _crossing(values, values[0] - 3.0)
                    if crossing:
                        channel["bandwidth3dBHz"] = _metric(_interpolate(times, *crossing))
                elif phase is None and (unit.lower() in ("deg", "°") or re.search(r"phase|相位", name, re.I)):
                    phase = values
        series.append(channel)
    wave = dict(
        schema="aw.core.wave.v1",
        count=len(times),
        unit=axis,
        t=[times[i] for i in chosen],
        series=series,
        digest=sha256(raw).hexdigest(),
    )
    if gain is not None:
        wave["acSummary"] = (_ac_summary if pmic_only else _legacy_ac_summary)(times, gain, phase)
    return wave


# EDA importers use the same validation and summary contract as the review service.
parse_csv = summarize
