"""Engineer review: prepare a candidate, return feedback or preserve the exact approved material.
Nothing here opens, edits or publishes a native design library.
"""

from collections import OrderedDict
import hashlib
import html
import json
import logging
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time
import core_wave
import core_basis
import core_jobs
import uuid
import threading
import unicodedata

from design_gate import ReviewGate, Conflict, _check_geometry_params, _extract_geometry_source_meta, _fresh as fresh
import core_retention

LOG = logging.getLogger("staff")
ASSETS = Path(__file__).resolve().parent
PROJECT = re.compile(r"P-[0-9a-f]{32}")
JOB = re.compile(r"W-\d{1,16}")
ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _subject_key(subject):
    return unicodedata.normalize("NFKC", subject.strip()).casefold()


def _approved_baselines(items):
    """Only a unique approval in this project can serve as the comparison baseline."""
    baselines = {}
    for item in items:
        if item["state"] == "approved":
            pin = item["projectId"], item["sha"]
            baselines[pin] = None if pin in baselines else item
    return baselines


def canonical(data):
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def clean_dir(base, *parts, create=True):
    base = Path(base).absolute()
    root = base
    info = base.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400
        and base.resolve() == base,
        "请核对材料区实际目录。",
    )
    for name in parts:
        require(ID.fullmatch(name), "项目目录无效。")
        root /= name
        if create:
            root.mkdir(exist_ok=True, mode=0o700)
        info = root.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & 0x400
            and root.resolve() == root
            and root.resolve().is_relative_to(base.resolve()),
            "项目材料目录必须是受控本机目录。",
        )
    return root


class _ArchiveIssue(ValueError):
    """Controlled warnings only. Never echo a path or untrusted file content."""


def _retry_sharing(operation, *args, **kwargs):
    """Only Windows sharing violations are transient. Keep mismatches fatal."""
    for delay in (0.04, 0.12, None):
        try:
            return operation(*args, **kwargs)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 32 or delay is None:
                raise
            time.sleep(delay)


_NONCE = re.compile(rb"script-src 'nonce-([a-f0-9]{36})'")
_LEGACY_VIEWER_BUNDLES = frozenset({
    ("26f67f8d2048a839946196d2f1ac889e4cc86bc2c161e8c62b1012e917c4d1e5", "fadeb01d4e2e68a7131796760e9a67ec318dbaad9baada748bff9a13f2d9066a"),
    ("28d1681588f602f8720c2f6b000b7c038ba1c00c0bb0a9f744f190e455bbef00", "0713d09fa377b08f24f9178a057da0618df3cd5feccb8a6a273764bb5e4d542b"),
    ("28d1681588f602f8720c2f6b000b7c038ba1c00c0bb0a9f744f190e455bbef00", "1979b294f9ff94bfc664a55c222be15d8164d405ee02a6f2f291d46d53239d1a"),
    ("28d1681588f602f8720c2f6b000b7c038ba1c00c0bb0a9f744f190e455bbef00", "b48bb87e199ef2e922ad8f44b0b5de250a999d5cf7fda4aeb28e9442428c0c25"),
    ("3f052b5ef9203a923cb0513b04283795da0b75c7d3825ab92766ec7fa5b81539", "6a0207e6d2dbbd441b873842c2118085faef195494e278abd36d089857801ee1"),
    ("3f052b5ef9203a923cb0513b04283795da0b75c7d3825ab92766ec7fa5b81539", "8e39fee24186e93506fd59d2e1df28e5c45d747b779d071bebaa721f9c39a577"),
    ("5839197432d327c22ce20bac152f50a5e08310b31b16b8447fd3b52b95a9eaab", "f70d29ed3195649128f31847ee368d6b36e12d78f8600e0872a3ed4385c6503c"),
    ("5e16fb50edf033b4bfb52b797bec8a7d95a366d72684dfb28bd807ade4229615", "18ba8310209a9b3127d88af35324d9d2c63ad9d8d1503bb56fbb6cea4ff15c02"),
    ("69842b4374ae1ee2ad092e18e20da95444e6f233d43e14261901181cf2295f43", "b84edbea6d4e4104985274318ff751a2518e246259f620a1a488296aeb12d32a"),
    ("6f0a329147a8de07eaf2febf247dba124a5d846cf85c3d066a12ca7a96462b46", "36fc63b6c4eff761988620f02aaf6b15ea38d7c8eda72cd4da573e77919625de"),
    ("6f0a329147a8de07eaf2febf247dba124a5d846cf85c3d066a12ca7a96462b46", "f34e0689d8dd3c01b6202d52bfe95a33353d65e44205f1fc06c8f63fe0c8eb24"),
    ("6f7d800a82448b9a31ff34fbf85c60f29cc372cf30b4ab8b6632d0b1e824810b", "aa0624d8c2a07c9441c2cb71c217db445c0f8774a08cca4a95a20f8ba6a6ec98"),
    ("897a3a3af2bf24bd9cd9d96640ad06f20b54ca708e3139aeee698d1cce507d22", "5c4de4348cfb9f748ae19bfd31f9547f98c498558e1bd677274939b730eeb6d0"),
    ("897a3a3af2bf24bd9cd9d96640ad06f20b54ca708e3139aeee698d1cce507d22", "b5b773a1882b5d5a4af0a81a91f8f418ee9d3093f4677f2fa9a39e8a2d80f622"),
    ("8ad31a0ed73c4e250ae8618e81489104815b57955336d83b99fa76a3fb1d7306", "02f9f6882ae9b738dcb23edb2f0399a350ac5b1fa444508fc65c5b7b14d9958b"),
    ("8ad31a0ed73c4e250ae8618e81489104815b57955336d83b99fa76a3fb1d7306", "67dad1eff19734fb9db6861afd60f8cc06c7766050971f801b09054f1b9a6660"),
    ("8ad31a0ed73c4e250ae8618e81489104815b57955336d83b99fa76a3fb1d7306", "dc2bd1f992daeaf0178bd42dcf00d68af66d99cb22a703247d04f5ea59fee061"),
    ("8ad31a0ed73c4e250ae8618e81489104815b57955336d83b99fa76a3fb1d7306", "f44719cd374a984bc6ee5dbc8d7f9ca3ff7a439e4c704f54eae694b1e96f91d3"),
    ("946fcd609c862baeb49bf3f1787a0d6fe5d025fa7d860cabe7493402b416befb", "b7fc1e4ece437e0d017244eb4c0c5689ff4f4494ab08de4d3f89c6861092d422"),
    ("946fcd609c862baeb49bf3f1787a0d6fe5d025fa7d860cabe7493402b416befb", "bb855ff7fc757d59e9908ac03ffac0c7df995ec3b20ba03a89d2c8f8359009c1"),
    ("95b396f79bf3d8108e6421ea0649f9197d6d192216b4a8ea742c9c6756cf5c9e", "b84edbea6d4e4104985274318ff751a2518e246259f620a1a488296aeb12d32a"),
    ("ce5892368dd3967e3c51e15bae9eaa07d3f352ab3e6349afde1e5989252b25e7", "1c8658b63375510c2c84ff2676dcefb4af2b783ced886789df03ae776b572e22"),
    ("ce5892368dd3967e3c51e15bae9eaa07d3f352ab3e6349afde1e5989252b25e7", "465669795b37d57c1b982ee862217629c71d929ba951d81b6ea89004dec1ded7"),
    ("ce5892368dd3967e3c51e15bae9eaa07d3f352ab3e6349afde1e5989252b25e7", "8eb87d291ce69d34006508eb9735fb053d39c1adc8009c41c1648419f8ef2f12"),
    ("ce5892368dd3967e3c51e15bae9eaa07d3f352ab3e6349afde1e5989252b25e7", "a1923ec60113774ce67f7061f81dc706f9d35f83dac3f12c6cdd783977ca72c8"),
    ("d768fec19ba98163e0ef95da0e990ec68f011877c37d5ee6247a9cf72605b05d", "de14b51bdb54d180c71e409cb52b9e20a96ac721f07f974c4b0101ae81f08424"),
    ("e084259869b3853a88a9d002c894581666998046efe286c16e004e8dea36bb90", "c2eccbd3ed711a4c385e29918a035d9563b99dd48df3a492e01157940ffe5e47"),
})


def _archive_projections(variants):
    """Seat assignment and sharing can change after local approval."""
    for record in variants:
        yield {k: v for k, v in record.items() if k not in ("shared", "ownerId", "ownerName", "domain")}
        # Legacy pairs still have to match one complete pre/post-sharing snapshot.
        yield record
        yield dict(record, shared=not record["shared"])
        if record["ownerId"]:
            unassigned = dict(record, shared=False, ownerId="", ownerName="")
            yield unassigned
            if record["domain"]:
                yield dict(unassigned, domain="")


def _check_html_payload(content, expected, problem):
    """Accept a previously published offline page when its sealed JSON, CSP and viewer bundle match."""
    head_prefix, sep, rest = expected.partition(b"<style>")
    expected_css, mid_sep, after_style = rest.partition(b"</style>")
    script_marker = b"</script>\n<script nonce=\""
    mid_body, script_sep, after_open = after_style.partition(script_marker)
    nonce_end = after_open.find(b"\">")
    tail_idx = after_open.rfind(b"\nwindow.CoreReview.renderRecord(")
    if not (sep and mid_sep and script_sep and nonce_end > 0 and tail_idx > nonce_end):
        raise _ArchiveIssue(problem)
    expected_js = after_open[nonce_end + 2 : tail_idx]
    prefix = head_prefix + b"<style>"
    middle = b"</style>" + mid_body + script_marker + after_open[: nonce_end + 2]
    suffix = after_open[tail_idx:]
    if not (content.startswith(prefix) and content.endswith(suffix)):
        raise _ArchiveIssue(problem)
    mid_pos = content.find(middle, len(prefix))
    js_start = mid_pos + len(middle)
    js_end = len(content) - len(suffix)
    css_body = content[len(prefix) : mid_pos] if mid_pos >= 0 else b""
    js_body = content[js_start:js_end] if mid_pos >= 0 and js_start <= js_end else b""
    if mid_pos < 0 or js_start > js_end:
        raise _ArchiveIssue(problem)
    if not (
        (css_body == expected_css and js_body == expected_js)
        or (sha(css_body), sha(js_body)) in _LEGACY_VIEWER_BUNDLES
    ):
        raise _ArchiveIssue(problem)


def _check_archive(path, expected):
    """Compare the entire regular file. Only the three generated nonce slots may vary."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    problem = f"{path.name} 已存在但与获审内容不符或路径异常。已保留原文件，未覆盖。"
    html = path.name == "index.html"
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or (info.st_size != len(expected) and not (html and 0 < info.st_size <= len(expected) + 1048576))
        or getattr(info, "st_file_attributes", 0) & 0x400
    ):
        raise _ArchiveIssue(problem)
    with path.open("rb") as saved:
        if not os.path.samestat(info, os.fstat(saved.fileno())):
            raise _ArchiveIssue(problem)
        if html:
            # Use the nonce from the previously issued CSP to construct the expected
            # bytes, never remove arbitrary content from a potentially modified page.
            prior = _NONCE.search(saved.read(2048))
            issued = _NONCE.search(expected[:2048])
            if not prior or not issued:
                raise _ArchiveIssue(problem)
            expected = expected.replace(issued[0], prior[0], 1).replace(
                b' nonce="' + issued[1] + b'"', b' nonce="' + prior[1] + b'"', 2
            )
            saved.seek(0)
        if info.st_size == len(expected):
            for offset in range(0, len(expected), 131072):
                if saved.read(131072) != expected[offset : offset + 131072]:
                    raise _ArchiveIssue(problem)
            if saved.read(1):
                raise _ArchiveIssue(problem)
        else:
            content = saved.read(info.st_size + 1)
            if len(content) != info.st_size:
                raise _ArchiveIssue(problem)
            _check_html_payload(content, expected, problem)
    after = path.lstat()
    if not os.path.samestat(info, after) or after.st_nlink != 1 or info.st_mtime_ns != after.st_mtime_ns:
        raise _ArchiveIssue(problem)
    return True


def _publish_new(path, data):
    staged = tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False)
    temporary = Path(staged.name)
    try:
        with staged:
            require(staged.write(data) == len(data), "材料写入不完整。")
            staged.flush()
            os.fsync(staged.fileno())
        try:
            if os.name == "nt":
                temporary.rename(path)  # Windows rename never replaces a destination.
            else:
                os.link(temporary, path)
        except FileExistsError:
            # Verify a concurrent winner before creating its companion.
            require(_check_archive(path, data), "关键版本回读未通过。")
    finally:
        _retry_sharing(temporary.unlink, missing_ok=True)


def geometry_check(data):
    require(
        type(data) is dict and data.get("schema") == "aw.design.geometry.v1",
        "请导入 aw.design.geometry.v1 格式。",
    )
    count = 0

    def check_labels(item):
        for key in ("net", "unit"):
            core_basis.scalar(item.get(key))

    def point(p, size):
        return (
            isinstance(p, list)
            and len(p) == size
            and all(core_basis.number(x) and abs(x) <= 1e12 for x in p)
        )

    check_labels(data)
    for name in ("schematic", "layout"):
        v = data.get(name)
        if v is None:
            continue
        require(type(v) is dict and point(v.get("bbox"), 4), "图纸需要原生视图边界。")
        check_labels(v)
        bb = v["bbox"]
        require(bb[2] > bb[0] and bb[3] > bb[1], "视图边界顺序错误。")
        for k in ("instances", "shapes", "terminals"):
            require(
                type(v.get(k, [])) is list and all(type(o) is dict for o in v.get(k, [])), "图元列表无效。"
            )
        for terminal in v.get("terminals", []):
            check_labels(terminal)
        shapes = list(v.get("shapes", []))
        for i in v.get("instances", []):
            check_labels(i)
            require(point(i.get("bbox"), 4), "请补齐实例边界及参数字段。")
            _check_geometry_params(i.get("params", {}))
            pins = i.get("pins", [])
            require(type(pins) is list and all(isinstance(p, dict) for p in pins), "端口记录不是列表。")
            for p in pins:
                check_labels(p)
                require(
                    (p.get("x") is None and p.get("y") is None) or point([p.get("x"), p.get("y")], 2),
                    "实例引脚坐标无效。未知位置须留空。",
                )
            nested = i.get("shapes", [])
            require(type(nested) is list and all(type(x) is dict for x in nested), "实例图形格式错误。")
            shapes.extend(nested)
        count += len(shapes) + len(v.get("instances", []))
        for s in shapes:
            check_labels(s)
            typ = s.get("type")
            require(
                typ in ("line", "path", "polygon", "label", "rect", "ellipse"),
                "存在不支持的图元，请标明未展开范围。",
            )
            if typ in ("line", "path", "polygon"):
                pts = s.get("points")
                require(
                    type(pts) is list
                    and len(pts) >= (3 if typ == "polygon" else 2)
                    and all(point(p, 2) for p in pts),
                    "几何顶点不足或坐标不完整。",
                )
            elif typ == "label":
                require(point(s.get("at"), 2) and isinstance(s.get("text"), str), "标注缺少位置或文字。")
            else:
                require(point(s.get("bbox"), 4), "矩形或椭圆缺少完整边界。")
        require(count <= 30000, "单次审阅最多 30,000 个图元及实例，请分层提交。")
    if "wave" in data:
        wave = data["wave"]

        require(
            type(wave) is dict
            and wave.get("schema") == "aw.core.wave.v1"
            and wave.get("unit") in ("s", "Hz", "°C", "V", "A")
            and type(wave.get("t")) is list
            and 2 <= len(wave["t"]) <= 600
            and type(wave.get("count")) is int
            and len(wave["t"]) <= wave["count"] <= 100000
            and type(wave.get("digest")) is str
            and re.fullmatch("[0-9a-f]{64}", wave["digest"]),
            "波形摘要或通道不完整。",
        )
        ts = wave["t"]
        require(
            all(core_basis.number(t) for t in ts) and all(ts[i] > ts[i - 1] for i in range(1, len(ts))),
            "波形时间必须严格递增。" if wave["unit"] == "s" else "波形横轴必须严格递增。",
        )
        if wave["unit"] == "Hz":
            require(ts[0] > 0, "频率必须大于零。")
        if "acSummary" in wave:
            require(wave["unit"] == "Hz", "AC 环路摘要仅适用于频率轴（Hz）。")
            summary = wave["acSummary"]
            require(
                type(summary) is dict
                and set(summary) <= {"dcGainDb", "ugbHz", "phaseMarginDeg", "gainMarginDb"}
                and all(core_basis.number(v) for v in summary.values()),
                "AC 环路摘要仅接受指定指标的有限数值。",
            )
        for channel in core_basis.wave_channels(wave):
            for key in ("steadyMean", "steadyRipplePp", "settlingTime", "bandwidth3dBHz"):
                if key in channel:
                    require(core_basis.number(channel[key]), "波形统计量须为有限数值。")
            require(
                type(channel.get("values")) is list
                and len(channel["values"]) == len(ts)
                and all(core_basis.number(x) for x in channel["values"]),
                "通道长度或数值异常。",
            )
            vals = channel["values"]
            require(
                channel.get("min") == min(vals)
                and channel.get("max") == max(vals)
                and channel.get("final") == vals[-1]
                and channel.get("atMin") in ts
                and channel.get("atMax") in ts
                and vals[ts.index(channel["atMin"])] == channel["min"]
                and vals[ts.index(channel["atMax"])] == channel["max"],
                "极值、原时间和采样点不一致。",
            )
    require(count or data.get("wave"), "没有可核对的图形，不能作为图纸提交。")
    return data


def _trial_path():
    return (
        Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share"))
        / "AW-Engineering"
        / "TEST-IC261"
        / "review-export"
    )


def has_trial():
    p = _trial_path()
    return all(
        (p / (part + "-" + suffix + ".json")).is_file()
        for part in ("layout", "circuit")
        for suffix in ("view", "check")
    )


def trial():
    """Operator's existing, fixed TEST copy only. No parameter selects a host, file or cell."""
    p = _trial_path()
    require(has_trial() and p.is_dir() and p.resolve() == p.absolute(), "此电脑没有配套的隔离审阅资料。")
    shape = dict(
        schema="aw.design.geometry.v1", title="隔离单元 · 原生视图", unit="µm", warnings=[], digests={}
    )
    checks = []
    for key, part, title in (("schematic", "circuit", "原理图"), ("layout", "layout", "版图")):
        fp = p / (part + "-view.json")
        log = p / (part + "-check.json")
        for f in (fp, log):
            require(
                f.resolve() == f and f.stat().st_size <= 8 * 1024 * 1024 and f.stat().st_nlink == 1,
                "视图资料路径或文件异常。",
            )
        raw = fp.read_bytes()
        proof = json.loads(log.read_bytes())
        require(
            proof.get("copy_hash_match") is True and proof.get("sha256", {}).get("view.json") == sha(raw),
            "隔离视图与原生提取回执不符。",
        )
        shape["digests"][key] = sha(raw)
        shape[key] = json.loads(raw)
        shape["warnings"] += [title + " · " + x for x in shape[key].get("warnings", [])]
        for item in shape[key].get("shapes", []):
            for k in ("layer", "purpose"):
                if isinstance(item.get(k), int):
                    item[k] = str(item[k])
        checks.append(
            dict(
                name=title + "导出一致性",
                status="passed",
                detail="提取前后副本摘要相同，原生视图 JSON 经 SHA-256 复读一致。",
            )
        )
    sch, lay = shape["schematic"], shape["layout"]
    shape["schematic"]["unit"] = "图面单位"
    x, y, x1, y1 = lay["bbox"]
    pts = lay["terminals"]
    names = [i.get("name", "未命名端子") for i in pts if i.get("pins") == 0]
    n = sum(i.get("pins", 0) for i in pts)
    changes = [
        dict(name=k, before="基线只读", after=a, unit=u, why=w)
        for k, a, u, w in [
            ("版图宽度", round(x1 - x, 9), "µm", "按本层边界 X 最大值减最小值"),
            ("版图高度", round(y1 - y, 9), "µm", "按本层边界 Y 最大值减最小值"),
            ("版图逻辑端子", len(pts), "个", "按视图终端计数"),
            ("实际 pin 对象", n, "个", "逐端累计，不以端口数量替代"),
            ("原理图实例", len(sch["instances"]), "个", "包含接口实例"),
            ("本层版图图形", len(lay["shapes"]), "个", "包含标签和引脚图形"),
        ]
    ]
    if names:
        checks.append(
            dict(
                name="端子与物理引脚",
                status="unverified",
                detail="、".join(names) + " 有逻辑端子但无直接 pin。连接语义需核实，不凭此判定开路或签核。",
            )
        )
    count = sum(
        1 for i in sch["instances"] for v in i.get("pins", []) if v.get("x") is None or v.get("y") is None
    )
    if count:
        checks.append(
            dict(
                name="实例引脚几何",
                status="unverified",
                detail=f"{count} 个实例连接未提供坐标。拓扑只显示原生连接关系，不推算原生图纸位置。",
            )
        )
    geometry_check(shape)
    return dict(
        id="TEST",
        rev=1,
        title="IC261 · 隔离单元图纸复核",
        subject="同一单元的原理图与版图",
        state="reference",
        materialOnly=True,
        engineeringApproved=False,
        summary="本机隔离副本的只读提取。可用于查看对象、核对网络和定位问题。没有改动源单元。本页面不提供工程签核。",
        geometry=shape,
        sha=sha(canonical(shape)),
        changes=changes,
        checks=checks,
        feedback=[],
        hasGeometry=True,
    )


def as_html(data):
    """Self-contained, offline, inspectable delivery. Data is never interpreted as markup."""
    marker = secrets.token_hex(18)
    name = html.escape(data["title"])
    data = {
        k: v
        for k, v in data.items()
        if k
        not in (
            "context",
            "coreContext",
            "sourceKey",
            "history",
            "prompt",
            "token",
            "proof",
            "mission",
            "runkey",
        )
    }
    raw = (
        json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    css = "\n".join(
        (ASSETS / n).read_text(encoding="utf-8-sig") for n in ("design_view.css", "core_review.css")
    )
    js = "\n;\n".join(
        (ASSETS / n).read_text(encoding="utf-8-sig") for n in ("design_view.js", "core_review.js")
    )
    require("</script" not in js.lower() and "</style" not in css.lower(), "审阅渲染组件包含不兼容标记。")
    record = "JSON.parse(document.getElementById('aw-material').textContent)"
    policy = f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{marker}'; img-src data:; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
    document = f"""<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="{policy}"><title>{name} · 工程审阅</title>
<style>{css}</style></head><body class="cr-offline"><main id="aw-review"></main>
<script type="application/json" nonce="{marker}" id="aw-material">{raw}</script>
<script nonce="{marker}">{js}
window.CoreReview.renderRecord(document.getElementById('aw-review'),{record},{{offline:true}});
</script></body></html>"""
    return document.encode("utf-8")


def _wire_job(t):
    result = next((x for x in reversed(t.get("history", [])) if x.get("kind") == "result"), None)
    return (result, sha(result["text"].encode())) if result else (None, None)


def check_summaries(result):
    """Project the local verifier's bounded public fields only. Never copy a result row wholesale."""

    def valid(text, limit, optional=False):
        return (
            type(text) is str
            and len(text) <= limit
            and (optional or text.strip())
            and not re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028-\u202e\u2066-\u2069]", text)
        )

    rows = result.get("checks", [])
    invalid = dict(
        label="复算记录", status="invalid", message="复算摘要格式异常，需重新核对。", unit=""
    )
    if type(rows) is not list or len(rows) > 64:
        return [invalid]
    summaries = []
    for row in rows:
        if type(row) is not dict or row.get("status") not in ("pass", "mismatch", "invalid"):
            summaries.append(invalid.copy())
            continue
        fields = {k: row.get(k, "") for k in ("label", "message", "unit")}
        if not (
            valid(fields["label"], 80)
            and valid(fields["message"], 1900)
            and valid(fields["unit"], 32, optional=True)
        ):
            summaries.append(invalid.copy())
            continue
        summaries.append(dict(fields, status=row["status"]))
    return summaries


class Reviews:
    def __init__(self, core, *, recover=True):
        self.core = core
        self.root = core.store.root
        self.gate = ReviewGate(self.root)
        self.scratch = core_retention.Scratch(self.root / "scratch")
        self._seal_lock = threading.Lock()
        self._publish_lock = threading.Lock()
        self._comparison_lock = threading.Lock()
        self._comparisons = OrderedDict()
        self.archive_warnings = []
        if recover:
            self.recover_archives()

    def recover_archives(self):
        """Complete interrupted local archive pairs without replaying any decisions."""
        warnings = []
        try:
            pins = self.gate.accepted_pins()
            if pins:
                # The project transaction can commit before the review database is purged.
                projects = self.core.store.view("").get("projects")
                if projects is None:
                    # Standalone review hosts may only expose single-project lookups.
                    active = {pid for pid in {p["projectId"] for p in pins} if self.project(pid)["id"] == pid}
                else:
                    active = {p["id"] for p in projects}
                pins = [pin for pin in pins if pin["projectId"] in active]
        except (OSError, ValueError):
            warnings.append("未能读取已接收记录，请核对本机材料库后重试。")
        else:
            baselines = {(pin["projectId"], pin["sha"]): pin for pin in pins}
            for pin in pins:
                try:
                    self._publish(pin, recovery=baselines)
                except (OSError, ValueError, KeyError, IndexError, TypeError, ArithmeticError, RecursionError):
                    # A broken receipt must not prevent recovery in unrelated projects.
                    warnings.append(f"{pin['projectId']} / {pin['id']} 的归档未通过复核，已保留原文件。")
        self.archive_warnings = warnings
        return warnings

    def project(self, pid, *, write=False):
        require(isinstance(pid, str) and PROJECT.fullmatch(pid), "请选择本机项目。")
        if write:
            if ensure_open := getattr(self.core, "_ensure_open", None):
                ensure_open(pid)
            # Standalone review hosts may have no collaboration roster.
            if hasattr(getattr(self.core, "collab", None), "is_removed_member"):
                fresh(not self.core.collab.is_removed_member(pid), "已退出协同项目，本机副本只读。")
        p = self.core.store.view(pid)["project"]
        require(p, "项目不存在。")
        return p

    def delete_project(self, project_id):
        return self.delete_projects([project_id])

    def delete_projects(self, project_ids):
        removed = set()
        failure = None
        with self._seal_lock, self._publish_lock:
            for pid in dict.fromkeys(project_ids):
                try:
                    self.gate.delete_project(pid)
                except (ValueError, OSError) as exc:
                    # Keep this project's static and scratch evidence for the next retry.
                    failure = failure or exc
                    continue
                removed.add(pid)
                self._remove_published(pid)
            with self._comparison_lock:
                for key in list(self._comparisons):
                    if key[0] in removed:
                        del self._comparisons[key]
            if removed:
                try:
                    self.scratch.purge_archived_projects(removed)
                except Exception:
                    LOG.warning("未能清退结项项目的孤立波形摘要，将在下次启动时重试。")
        if failure:
            raise failure

    def _remove_published(self, pid):
        # Only the two files produced by _publish belong to this operation.
        try:
            project = clean_dir(self.root, "projects", pid, create=False)
            entries = list(project.iterdir())
        except (FileNotFoundError, ValueError):
            return
        except OSError:
            LOG.warning("未能读取结项项目的静态图纸目录")
            return
        for entry in entries:
            if not re.fullmatch("D-[0-9a-f]{32}", entry.name):
                continue
            try:
                folder = clean_dir(self.root, "projects", pid, entry.name, create=False)
            except (FileNotFoundError, ValueError):
                continue
            except OSError:
                LOG.warning("未能核验一份结项图纸的发布目录")
                continue
            for name in ("index.html", "material.json"):
                path = folder / name
                try:
                    info = path.lstat()
                    if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                            and not getattr(info, "st_file_attributes", 0) & 0x400
                            and path.resolve() == path):
                        _retry_sharing(path.unlink, missing_ok=True)
                except FileNotFoundError:
                    continue
                except OSError:
                    LOG.warning("未能清除一份结项图纸的静态文件，继续清理其余文件")
            self._remove_empty_dir(folder)
        self._remove_empty_dir(project)

    @staticmethod
    def _remove_empty_dir(folder):
        try:
            if not any(folder.iterdir()):
                _retry_sharing(folder.rmdir)
        except FileNotFoundError:
            pass
        except OSError:
            LOG.warning("未能清除结项图纸的空目录")

    def listing(self, pid):
        has_project = getattr(self.core.store, "has_project", None)
        if has_project is None:
            self.project(pid)
        else:
            require(isinstance(pid, str) and PROJECT.fullmatch(pid), "请选择本机项目。")
            require(has_project(pid), "项目不存在。")
        with self.gate.shared_sources(pid):
            items = self.gate.view(pid)
            for item in items:
                # Match the gate's full Unicode casefold, including cases beyond JS lowercasing.
                item["subjectKey"] = _subject_key(item["subject"])
            baselines = _approved_baselines(items)
            sandboxes = [
                self._enrich(item, baselines=baselines) for item in self.gate.list_sandboxes(pid)
            ]
        for item in [*items, *sandboxes]:
            source = item.get("localSource")
            item["localSourceDigest"] = sha(canonical(source))[:16] if source else ""
        # This count is a preview. Cleanup always recomputes both the references and
        # ledger snapshot under their locks, never trusting a browser-provided list.
        if any(item["hasGeometry"] for item in [*items, *sandboxes]):
            with self.gate.wave_references(pid) as referenced:
                scratch = self.scratch.status(pid, referenced=referenced)
        else:
            scratch = self.scratch.status(pid, referenced=set())
        return dict(
            items=items,
            scratch=scratch,
            sandboxes=sandboxes,
        )

    def _cleanup(self, pid, data):
        require(
            set(data) == {"action", "projectId", "requestId", "confirmed", "snapshot"}
            and data.get("confirmed") is True
            and type(data["requestId"]) is str
            and type(data["snapshot"]) is str
            and re.fullmatch("[0-9a-f]{64}", data["snapshot"]),
            "请核对本项目的孤立缓存清单并确认清理。",
        )
        request = uuid.UUID(data["requestId"]).hex
        try:
            with self._seal_lock, self.gate.wave_references(pid, reserve=True) as referenced:
                return self.scratch.cleanup_orphans(
                    pid, referenced=referenced, snapshot=data["snapshot"], request=request
                )
        except core_retention.PlanChanged as exc:
            raise Conflict(str(exc)) from None

    def _valid(self, pid, data, *, delivery=None, runs_by_id=None):
        # Walk the pinned inputs once, including the jobs behind referenced drawings.
        seen = set()
        while True:
            if data.get("origin") == "peer":
                return data.get("state") == "approved" and data.get("shared") is True
            job = data.get("sourceJob")
            if not job:
                return True
            if type(job) is not str or job in seen:
                return False
            seen.add(job)
            t = self.core.desk.rows.get(job)
            if not t or t.get("coreProject") != pid or t.get("staleSource") or t.get("supersededBy"):
                return False
            if t["state"] not in ("done", "approved") or t.get("open_findings") or t.get("mathPending"):
                return False
            r, digest = delivery or _wire_job(t)
            delivery = None  # The exported result belongs only to the first job.
            if not r or r["version"] != data.get("sourceRev") or digest != data.get("sourceHash"):
                return False
            if runs_by_id is None:
                runs_by_id = {
                    run["id"]: run for run in self.core._runs(self.core.view(pid)) if not run["stale"]
                }
            run = runs_by_id.get(t.get("coreRun"))
            if run is None:
                return False
            if run["state"] not in ("done", "approved"):
                if run["state"] != "review" or t.get("phase") != "work":
                    return False
                # A finding on an eliminated scheme can keep the whole run in review.
                checks = [s for s in run.get("steps", ()) if s.get("phase") == "check"]
                if not any(s.get("state") in ("done", "approved", "review") for s in checks):
                    return False
                if any(
                    t["id"] in (self.core.desk.rows.get(s["id"], {}).get("pendingFixes") or {})
                    for s in checks
                ):
                    return False
            basis = t.get("coreBasis")
            if not basis:
                return True
            try:
                key, rev, basis_hash, state = core_basis.validate(basis).split("|")
                # Only a stored revision with the same attached source can have
                # overwritten its own candidate input. New attachments must resolve.
                if (
                    state != "approved"
                    and data.get("origin") == "local"
                    and data["projectId"] == pid
                    and data["id"] == key
                    and data["rev"] > int(rev)
                ):
                    return True
                replaced = data.get("state") == "approved" and data.get("baseHash") == basis_hash
                prior = core_basis.resolve(self.gate, pid, basis, historical=replaced)
                if replaced and _subject_key(prior["subject"]) != _subject_key(data["subject"]):
                    return False
            except (ValueError, KeyError, TypeError, OSError):
                return False
            data = prior

    def _job(self, pid, tid):
        self.project(pid)
        task = self.core.desk.rows.get(tid)
        require(task and task.get("coreProject") == pid and task.get("coreRun"), "未找到当前项目的工作卡。")
        r, digest = _wire_job(task)
        require(r, "还没有可审阅的交付。")
        checks = []
        for c in check_summaries(r):
            checks.append(
                dict(
                    name=c["label"],
                    status="passed" if c["status"] == "pass" else "failed",
                    detail=c["message"] + (" · " + c["unit"] if c["unit"] else ""),
                )
            )
        checks.append(
            dict(
                name="验证边界", status="unverified",
                detail=("当前为理论推导与算式复核，待补充仿真或实测波形核对。"
                        if getattr(self.core, "pmic_only", False) is True else "AI 文字结果不代表实际工程验证，需独立证据。"),
            )
        )
        result = dict(
            state="delivery",
            id=tid,
            rev=r["version"],
            title=task["title"],
            subject=task["project"],
            summary=r["text"],
            changes=[],
            checks=checks,
            geometry=None,
            feedback=[],
            sourceJob=tid,
            sourceHash=digest,
            sourceRev=r["version"],
            sha=digest,
            contextHash=task.get("coreDigest", ""),
            hasGeometry=False,
            materialOnly=True,
            engineeringApproved=False,
        )
        result["sourceCurrent"] = self._valid(pid, result, delivery=(r, digest))
        return core_basis.include_reference(result, task, self.gate, pid)

    def detail(self, pid, key):
        with self.core.desk.lock:
            self.project(pid)
            sandbox = type(key) is str and key.startswith("S-")
            d = self.gate.sandbox_detail(pid, key) if sandbox else self.gate.detail(pid, key)
            d["sourceCurrent"] = self._valid(pid, d)
        return self._enrich(d)

    def _enrich(self, data, *, baselines=None):
        """A derived comparison cannot change the material hash or turn a candidate into a baseline."""
        base_sha = data.get("baseHash") or data.get("basisSha")
        if not base_sha:
            return data
        try:
            from core_delta import compare

            pid = data["projectId"]
            sandbox = data.get("sandbox")
            if baselines is None:
                baselines = _approved_baselines(self.gate.view(pid))
            pin = pid, base_sha
            old = baselines.get(pin)
            if sandbox and not old:
                return data
            require(old, "缺少唯一基线。")
            # Archive recovery supplies minimal accepted_pins, without subject or major.
            if not sandbox and "subject" not in old:
                old = self.gate.detail(pid, old["id"], old["rev"])
            require(
                old["state"] == "approved"
                and old["projectId"] == pid
                and old["sha"] == base_sha
                and type(old["major"]) is int and old["major"] > 0
                and (sandbox or old["major"] + 1 == data["major"])
                and _subject_key(old["subject"]) == _subject_key(data["subject"]),
                "基线对象不符。",
            )
            # The gate verifies both listing hashes without loading geometry.
            key = pid, base_sha, data["sha"]
            with self._comparison_lock:
                cached = self._comparisons.get(key)
                if cached is not None:
                    self._comparisons.move_to_end(key)
            if cached is not None:
                report = json.loads(cached)
                require(report["baseId"] == old["id"] and report["baseMajor"] == old["major"], "基线版本不符。")
                return dict(data, comparison=report)
            prior = old
            if "geometry" not in old:
                prior = self.gate.detail(pid, old["id"], old["rev"])
                require(all(prior[k] == old[k] for k in (
                    "projectId", "id", "rev", "state", "sha", "major", "subject"
                )), "基线对象不符。")
                if sandbox:
                    # Share this detail only within the current listing, never across polls.
                    baselines[pin] = prior
            current = data
            if sandbox:
                # List rows omit geometry. Compare the same revision without returning the drawing.
                if data.get("hasGeometry") and "geometry" not in data:
                    current = self.gate.sandbox_detail(pid, data["id"])
                    require(current["sha"] == data["sha"] and current["rev"] == data["rev"], "沙盒稿已更新。")
                current = dict(current, baseHash=base_sha)
            comparison = compare(prior, current)
            require(type(comparison) is dict, "比较结果无效。")
            # HTML recovery checks the original insertion order as well as content.
            encoded = json.dumps(comparison, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            with self._comparison_lock:
                self._comparisons[key] = encoded
                self._comparisons.move_to_end(key)
                if len(self._comparisons) > 64:
                    self._comparisons.popitem(last=False)
            return dict(data, comparison=comparison)
        except (ImportError, ValueError, OSError, TypeError, KeyError, ArithmeticError, RecursionError):
            return dict(data, comparison=None, comparisonWarning="上一版依据未核实，已停止比较。")

    def export(self, pid, key, *, sha="", rev=""):
        if key == "TEST":
            if pid:
                self.project(pid)
            d = trial()
        elif JOB.fullmatch(key):
            with self.core.desk.lock:
                d = self._job(pid, key)
                task = self.core.desk.rows[key]
                records = []
                for member in self.core.desk.rows.values():
                    if member.get("coreProject") == pid and member.get("coreRun") == task["coreRun"]:
                        records.extend(dict(row, job=member["id"]) for row in core_jobs.read_receipts(member))
                if records:
                    d["sysReadAudit"] = records
        else:
            # A downloaded page reflects the latest local annotations, even when
            # the approved revision and its immutable archive pair are unchanged.
            d = self.detail(pid, key)
        if (sha, rev) != ("", "") and (sha != d["sha"] or rev != str(d["rev"])):
            raise Conflict("审阅版号或摘要已变化，请刷新后重新下载。")
        return as_html(d), f"AW-Review-{key}-r{d['rev']}.html"

    def _publish(self, d, *, recovery=None, verify_history=False):
        with self._publish_lock:
            record = self.gate.detail(d["projectId"], d["id"], d["rev"])
            require(
                d["state"] == record["state"] == "approved" and record["sha"] == d["sha"],
                "只有已接收的关键版本才可留档。",
            )
            # Only the recovery scan may complete an interrupted historical pair.
            publishable = record["isCurrent"] or recovery is not None
            # These two fields in existing files describe the time of approval. Never
            # rewrite old archives just because a later revision is now current.
            frozen = dict(record, currentHash=record["sha"], isCurrent=True)
            folder = _retry_sharing(
                clean_dir, self.root, "projects", record["projectId"], record["id"], create=publishable
            )
            # Old receipts predate comparison and major labels. Only accept a complete
            # matching pair from a single format. Never mix versions or overwrite one.
            enriched = self._enrich(frozen, baselines=recovery)
            variants = [enriched]
            if enriched is not frozen:
                variants.append(frozen)
            variants.append({k: v for k, v in frozen.items() if k != "major"})
            if "localSource" in frozen:
                # Paths can change without approval. Omit them from both static
                # files, but also recognize a complete pair saved with an empty map.
                variants = [
                    {k: v for k, v in item.items() if k != "localSource"} for item in variants
                ] + [dict(item, localSource={}) for item in variants]
            issue = None
            for projection in _archive_projections(variants):
                try:
                    files, missing = [], []
                    for name, encode in (("material.json", canonical), ("index.html", as_html)):
                        path, raw = folder / name, encode(projection)
                        files.append((path, raw))
                        if not _retry_sharing(_check_archive, path, raw):
                            missing.append((path, raw))
                except _ArchiveIssue as exc:
                    if issue is None or path.name == "index.html":
                        issue = exc
                else:
                    break
            else:
                raise issue
            if not publishable:
                if verify_history and not missing:
                    return
                raise _ArchiveIssue("此版已经转为历史，仅保留原有材料，不再重新发布。")
            for path, raw in missing:
                _retry_sharing(_publish_new, path, raw)
            if missing:
                for path, raw in files:
                    require(_retry_sharing(_check_archive, path, raw), "关键版本回读未通过。")
            return f"projects/{record['projectId']}/{record['id']}/index.html"

    def _has_sealed_wave_receipt(self, pid, rid, digest):
        try:
            req = uuid.UUID(rid).hex if isinstance(rid, str) else digest[:32]
        except ValueError:
            return False
        label = f"波形归纳 {req} {digest}"
        with self.core.desk.lock, self._seal_lock:
            return any(
                u.get("key") == label and u.get("state") == "sealed"
                for u in self.scratch.status(pid).get("units", ())
            )

    def validation(self, pid, text, rid):
        self.project(pid)
        require(type(text) is str and 0 < len(text) <= 8 * 1024 * 1024, "请选择 8 MiB 以内的可读 CSV。")
        raw = text.encode("utf-8")
        require(len(raw) <= 8 * 1024 * 1024, "材料超过 8 MiB。")
        pmic = getattr(self.core, "pmic_only", False) is True
        digest = sha(raw)
        # Only the upload copy is our temporary cache. The user's original path is never provided.
        try:
            wave = core_wave.summarize(text, pmic_only=pmic)
        except ValueError:
            if not (pmic and self._has_sealed_wave_receipt(pid, rid, digest)):
                raise
            wave = core_wave.summarize(text, pmic_only=False)
        require(wave["digest"] == digest, "原始 CSV 摘要不一致。")
        with self.core.desk.lock, self._seal_lock:
            self.project(pid, write=True)
            return self._seal_wave(pid, rid, raw, wave, text=text if pmic else None)

    def _seal_wave(self, pid, rid, raw, wave, *, text=None):
        req = uuid.UUID(rid).hex if isinstance(rid, str) else wave["digest"][:32]
        prefix = "波形归纳 " + req + " "
        label = prefix + wave["digest"]
        for prior in self.scratch.status(pid)["units"]:
            if prior["key"].startswith(prefix):
                if prior["key"] == label and (
                    prior["state"] in ("failed", "aborted")
                    or (prior["state"] == "retained" and prior.get("outcome") in ("failed", "aborted"))
                ):
                    continue
                if prior["key"] != label or prior["state"] != "sealed":
                    raise Conflict("同一请求的内容有变或原检查尚未完成，请先核实。")
                mark = sha(canonical(wave))
                if not any(x["name"] == "waveform.json" and x["sha256"] == mark for x in prior["kept"]) and text:
                    legacy = core_wave.summarize(text, pmic_only=False)
                    legacy_mark = sha(canonical(legacy))
                    if any(x["name"] == "waveform.json" and x["sha256"] == legacy_mark for x in prior["kept"]):
                        wave, mark = legacy, legacy_mark
                require(
                    any(x["name"] == "waveform.json" and x["sha256"] == mark for x in prior["kept"]),
                    "前次检查回执不匹配。",
                )
                return dict(
                    wave=wave,
                    receipt=dict(
                        id=prior["id"],
                        state=prior["state"],
                        releasedBytes=prior["releasedBytes"],
                        summarySHA=mark,
                    ),
                )
        summary = canonical(wave)
        memo = dict(
            summary="核对 CSV 列、时间序与极值，保留共同采样点。归纳成功不表示电路通过验证。",
            metrics=[
                dict(label="原始点数", value=wave["count"], unit="点"),
                dict(label="保留点数", value=len(wave["t"]), unit="点"),
            ],
        )
        key = self.scratch.begin(pid, label)
        try:
            self.scratch.write(key, "cache-trace.tmp", raw, regenerable=True)
            kept = self.scratch.write(key, "waveform.json", summary)
            seal = self.scratch.seal(key, outcome="succeeded", evidence=memo, keep=[kept])
        except Exception:
            try:
                self.scratch.seal(key, outcome="failed", evidence=dict(summary="波形归纳未能封存。"), keep=[])
            except Exception:
                try:
                    self.scratch.abort(key)
                except Exception:
                    LOG.warning("波形归纳失败，未能记录终止状态，请核对缓存账本。")
            raise
        return dict(
            wave=wave,
            receipt=dict(
                id=key,
                state=seal["state"],
                releasedBytes=seal.get("releasedBytes", 0),
                summarySHA=sha(summary),
            ),
        )

    def change(self, d):
        pid = d.get("projectId")
        act = d.get("action")
        if act == "cleanupOrphans":
            with self.core.desk.lock:
                self.project(pid, write=True)
                return self._cleanup(pid, d)
        if act == "wave":
            return self.validation(pid, d.get("text"), d.get("requestId"))
        if act == "updateLocalSource":
            require(
                set(d) <= {"action", "projectId", "id", "rev", "localSource", "expectedLocalSource", "requestId"}
                and ("expectedLocalSource" not in d or d["expectedLocalSource"] is not None),
                "请核对本机原始文件位置参数。",
            )
            item_id, rev = d.get("id"), d.get("rev")
            with self.core.desk.lock:
                self.project(pid, write=True)
                result = self.gate.update_local_source(
                    pid, item_id, rev, d.get("localSource"), d.get("requestId"),
                    expected_local_source=d.get("expectedLocalSource"),
                )
            if item_id.startswith("D-"):
                try:
                    # A retried receipt may refer to a candidate already superseded.
                    saved = self.gate.detail(pid, item_id)
                    if saved["rev"] == rev and saved["state"] == "approved":
                        self._publish(saved, verify_history=True)
                except (OSError, ValueError):
                    result["warning"] = "本机位置已保存，归档复核未通过。请核对原文件并重新下载审阅页。"
            return result
        if act == "stage":
            prop = d.get("proposal")
            require(type(prop) is dict, "缺少提案。")
            require("expectedLocalSource" not in d, "请在提案内提交本机原始文件位置快照。")

            def validate_stage():
                if prop.get("geometry") is not None:
                    geometry, _ = _extract_geometry_source_meta(prop["geometry"])
                    geometry_check(geometry)
                source = prop
                if prop.get("id"):
                    existing = self.gate.detail(pid, prop["id"])
                    # An omitted pin inherits the existing job. Only an unchanged
                    # pin can use a previously verified self-replacement.
                    if not prop.get("sourceJob") or all(
                        existing[k] == prop.get(k) for k in ("sourceJob", "sourceRev", "sourceHash")
                    ):
                        source = existing
                require(not source.get("sourceJob") or type(source["sourceJob"]) is str, "来源工作号无效。")
                if not self._valid(pid, source):
                    raise Conflict("来源工作已过期，请核对后显式换入新的同项目成果。")

            with self.core.desk.lock:
                self.project(pid, write=True)
                return self.gate.stage(pid, prop, d.get("requestId"), validate=validate_stage)
        if act == "decide":
            require(d.get("confirmed") is True, "请明确审阅本版材料。")
            shared = d.get("shared", False)
            require(type(shared) is bool and (not shared or d.get("decision") == "approve"), "仅协同批准时可交接。")
            prepared = share_error = None

            def validate_decision():
                nonlocal prepared
                data = self.gate.detail(pid, d["id"])
                require(data["origin"] == "local", "同事的交接版为只读，请在审阅页发起协同需求。")
                if shared:
                    prepared = self.core.collab.check_material(pid, d["id"], d["rev"], d["sha"], record=data)
                if d["decision"] == "approve":
                    require(self._valid(pid, data), "工作依据已失效。请先退回并重审。")
                    require(
                        not any(c["status"] == "failed" for c in data["checks"]),
                        "仍有未通过的验证，请先退回。",
                    )
                    if not data.get("checks") or any(c["status"] != "passed" for c in data["checks"]):
                        require(d.get("ackUnknown") is True, "请明确知悉未验证范围。")
                        require(
                            "沙盒验证通过" not in str(d.get("note", "")),
                            "存在未验证项或尚无验证记录，禁止写入“沙盒验证通过”结论。",
                        )

            with self.core.desk.lock:
                self.project(pid, write=True)
                result = self.gate.decide(
                    pid,
                    d["id"],
                    d["rev"],
                    d["sha"],
                    d["decision"],
                    d["note"],
                    d["requestId"],
                    shared=shared,
                    validate=validate_decision,
                )
                try:
                    saved = self.gate.detail(pid, d["id"])
                except (OSError, ValueError):
                    return dict(result, warning="审批已保存，材料暂时无法复核，请稍后重试原请求。")
                approved = (
                    saved["state"] == "approved" and d["decision"] == "approve"
                    and saved["rev"] == d["rev"] and saved["sha"] == d["sha"]
                )
                if shared and approved:
                    try:
                        # Receipt replay skips validate_decision. A missing prepared
                        # envelope is rebuilt from the immutable local approval.
                        self.core.collab.share_approved(pid, d["id"], d["rev"], d["sha"], prepared=prepared)
                    except Exception as exc:
                        # Approval is already durable. Finish local receipts outside
                        # the desk lock, then report the original delivery failure.
                        share_error = exc
            if approved:
                try:
                    result["artifact"] = self._publish(saved)
                except _ArchiveIssue as exc:
                    result["warning"] = "接收记录已保存。" + str(exc)
                except (OSError, ValueError):
                    result["warning"] = (
                        "接收记录已保存，材料或网页落档未通过复核。现有文件不会被覆盖，请核对后重新下载。"
                    )
            if saved["rev"] == d["rev"] and saved["sha"] == d["sha"]:
                try:
                    feedback = saved["feedback"][-1]
                    require(
                        feedback["sha"] == d["sha"]
                        and feedback["rev"] == d["rev"]
                        and feedback["decision"] == d["decision"],
                        "审阅回执不匹配。",
                    )
                    # PMIC keeps the note on the drawing until an engineer explicitly extracts it.
                    if getattr(self.core, "pmic_only", False) is not True:
                        self.core.record_decision(pid, saved, d["decision"], feedback["note"])
                except (ValueError, TypeError, KeyError, OSError):
                    result["noteWarning"] = "审阅意见已留在版本记录，未生成知识草稿。"
            if share_error is not None:
                raise share_error
            return result
        raise ValueError("不支持的审阅操作。")
