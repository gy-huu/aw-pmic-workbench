"""Summarize user-supplied transient CSV text. Pure parsing and selection of real rows only."""

from array import array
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


def _time(raw):
    parsed = _TIME.fullmatch(_column(raw))
    _need(parsed, "第一列应为 t、time 或明确标注时间单位的列，例如 time [us]。")
    name, a, b, c = parsed.groups()
    unit = (a or b or c or "s").lower()
    _need(unit in _TIME_EXPONENT, "时间单位仅支持 s、ms、us、µs、ns、ps。")
    return name.casefold(), _TIME_EXPONENT[unit]


def _is_time_column(raw):
    text = raw.strip()
    parsed = _TIME.fullmatch(text)
    if not parsed:
        return False
    name, a, b, c = parsed.groups()
    if name.casefold() == "t" and c is not None and "_" in text:
        return False
    return (a or b or c or "s").lower() in _TIME_EXPONENT


def _signal(raw):
    name, unit = _column(raw), ""
    square = re.fullmatch(r"(.*?)\s*\[([^\[\]]*)\]", name)
    parens = re.fullmatch(r"(.*?)\(([^()]*)\)", name)
    if square and not re.fullmatch(r"[0-9]+(?::[0-9]+)?", square[2]):
        name, unit = square.groups()
        _need(unit.strip(), "信号单位不能为空。")
    elif parens:
        # Spaced suffixes are explicit. Keep attached probe arguments such as ID(M_HS).
        stem, inner = parens.groups()
        if stem[-1:].isspace() or (
            stem.strip().upper() not in ("V", "I", "P", "VT", "IT")
            and _ATTACHED_UNIT.fullmatch(inner.strip())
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
        # Round only once, in seconds. Multiplying two floats can collapse adjacent samples.
        if exponent:
            value = float(Decimal(raw, context=context).scaleb(exponent, context=context))
        else:
            value = float(raw)
    except DecimalException:
        raise ValueError(f"第 {line} 行第 {column} 列的时间超出秒值范围。") from None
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


def _parse(text):
    rows = csv.reader(StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    header = next(rows, [])
    _need(2 <= len(header) <= 9, "需要时间列和 1 至 8 个具名信号列。")
    time_name, exponent = _time(header[0])
    # Retain every possible input digit, independently of the caller's decimal precision.
    context = Context(prec=_CELL_LIMIT)
    seen = {time_name}
    labels = []
    for raw in header[1:]:
        name, unit = _signal(raw)
        key = unicodedata.normalize("NFKC", name).casefold()
        _need(
            key not in seen and not _is_time_column(raw),
            "信号列名重复或出现第二个时间列。",
        )
        seen.add(key)
        labels.append((name, unit))
    times = array("d")
    channels = [array("d") for _ in labels]
    for row in rows:
        line = rows.line_num
        _need(len(times) < MAX_ROWS, f"数据超过 {MAX_ROWS} 行，请先选取时间窗口。")
        _need(len(row) == len(header), f"第 {line} 行列数不匹配，不能跳过缺行或空行。")
        seconds = _value(row[0], line, 1, exponent=exponent, context=context)
        _need(
            not times or seconds > times[-1],
            f"第 {line} 行时间必须严格递增，不能重复或倒序。",
        )
        times.append(seconds)
        for i, values in enumerate(channels):
            values.append(_value(row[i + 1], line, i + 2))
    _need(len(times) >= 2, "瞬态数据至少需要两个有效时间点。")
    return times, labels, channels


def summarize(text: str) -> dict:
    """Parse only a CSV string. Times in all fields are seconds, other values retain their units."""
    _need(
        type(text) is str and 0 < len(text) <= MAX_BYTES,
        "请提供不超过 8 MiB 的瞬态 CSV 文本。",
    )
    try:
        raw = text.encode("utf-8")
    except UnicodeError:
        raise ValueError("请提供有效的 UTF-8 CSV 文本。") from None
    _need(len(raw) <= MAX_BYTES, "瞬态 CSV 超过 8 MiB，请先选取时间窗口。")
    try:
        times, labels, channels = _parse(text)
    except csv.Error:
        raise ValueError("CSV 引号、换行或单元格长度异常，请检查原文。") from None
    extrema = [(values.index(min(values)), values.index(max(values))) for values in channels]
    chosen = _select(len(times), channels, extrema)
    series = []
    for i, values in enumerate(channels):
        low, high = extrema[i]
        name, unit = labels[i]
        series.append(
            dict(
                name=name,
                unit=unit,
                values=[values[j] for j in chosen],
                min=values[low],
                max=values[high],
                atMin=times[low],
                atMax=times[high],
                final=values[-1],
            )
        )
    return dict(
        schema="aw.core.wave.v1",
        count=len(times),
        unit="s",
        t=[times[i] for i in chosen],
        series=series,
        digest=sha256(raw).hexdigest(),
    )
