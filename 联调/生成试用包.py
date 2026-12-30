"""从已审查、静止的本地代码树离线生成 AW-Desk 试用包，不导入或运行源程序。

py -I -B -X utf8 联调/生成试用包.py --source . --out ../AW-Desk-2.1.zip
输出父目录必须已存在。只收录下列文件，输入内容的保密审查由发布者负责。
"""

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from zipfile import BadZipFile, ZipFile, ZipInfo, ZIP_DEFLATED

PREFIX = "AW-Desk-2.1/"
MANIFEST = "SHA256SUMS.txt"
# 生成桌面包.py checks this historical 64-file inventory, then adds its own
# edition-specific files. Keep the shared contents() default compatible.
BASE_FILES = {
    "": "README.workbench.md launch.py 启动协同工作台.cmd 启动部门协作.cmd",
    "engine/": "office.js",
    "员工工作台/": (
        "server.py jobs.py team.py runner.py snapshots.py knowledge.py packets.py "
        "index.html office.js centers.js centers.css packets.js packets.css teamdesk.html "
        "teamdesk.css ui.js ui.css 打开协同工作台.cmd 使用手册.md 部门交接.md"
    ),
    "部门协作/": (
        "app.py assistant_bridge.py catalog.py department_staff.py intake.py lan.py "
        "pm_schema.py product.py reports.py requirements.py storage.py work.py "
        "product.css product.js ui.css ui.html ui.js team.html team.css team.js "
        "试用指南.html 双击体验.cmd 产品经理体验.cmd 首次初始化.cmd 内网启动.cmd "
        "内网开通.md 升级与公司接入.md 产品定义中心.md 部门权限.md 交接流程.md"
    ),
    "联调/": "环境自检.py 环境自检.md 备份员工台.py 备份员工台.md",
}
CENTERS = ("产品中心", "技术中心", "研发中心", "知识中心", "AI中心")
NAMES = sorted(
    [folder + name for folder, group in BASE_FILES.items() for name in group.split()]
    + [f"中心设计/{name}/组织.json" for name in CENTERS]
)
STAFF_FILES = (
    BASE_FILES["员工工作台/"] + " "
    "desk_access.py model_router.py calc_verify.py core_store.py core_context.py "
    "core_capture.py core_intake.py core_export.py core_service.py core_jobs.py core_agent.py core_skills.py "
    "core_sysread.py design_gate.py core_review.py core_retention.py core_wave.py core_delta.py "
    "core_basis.py core_peer.py core_collab.py core_demand.py eda_bridge.py eda_runs.py "
    "core.html core.css core.js core_collab.js access.js entry.html design_view.js design_view.css "
    "core_review.js core_review.css core_knowledge.js core_knowledge.css local_bridge.js "
    "long_report.js calc.js calc.css engineering.html engineering.js engineering.css"
)
FILES = {
    **BASE_FILES,
    "员工工作台/": STAFF_FILES,
    "部门协作/": BASE_FILES["部门协作/"] + " local_bridge.js",
    # Keep the trial guide and its relative links self-contained, including the
    # receipt checker linked from 跨部门升级说明. The desktop inventory stays fixed.
    "docs/": "核心工作台.md 模型运行配置.md 版本更新.md 计算复核.md 跨部门升级说明.md 项目初衷.md",
    "工程接口/": "guest_job.py oa_index.py rc_case.py calibre_report.py 接入手册.md Calibre结果判读.md",
    "审核/": "研发核心版复核.md",
    "联调/": BASE_FILES["联调/"] + " 核对回执升级.py",
}
TRIAL_NAMES = sorted(
    [folder + name for folder, group in FILES.items() for name in group.split()]
    + [f"中心设计/{name}/组织.json" for name in CENTERS]
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def local(path):
    path = path.absolute()
    if path.drive.startswith("\\\\") or any(":" in p for p in path.parts[1:]):
        raise ValueError("请使用本地文件路径")
    return path


def checked(path, directory=True):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"拒绝链接或重定向路径 {path}")
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        # Only OneDrive IO_REPARSE_TAG_CLOUD through CLOUD_F placeholders are allowed.
        if (getattr(info, "st_reparse_tag", 0) & 0xFFFF0FFF) != 0x9000001A:
            raise ValueError(f"拒绝链接或重定向路径 {path}")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"不是目录 {path}")
    elif (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or not 0 < info.st_size <= 8_000_000
    ):
        raise ValueError(f"文件为空、过大、存在硬链接或类型异常 {path}")
    return info


def directories(path):
    for parent in reversed(path.parents):
        checked(parent)
    checked(path)


def read_source(root, name):
    path = root / name
    directories(path.parent)
    info = checked(path, directory=False)
    with path.open("rb") as source:
        if not os.path.samestat(info, os.fstat(source.fileno())):
            raise ValueError(f"读取时文件发生变化 {name}")
        data = source.read(8_000_001)
    if len(data) != info.st_size:
        raise ValueError(f"读取时长度发生变化 {name}")
    if name.endswith(".cmd"):
        return (
            data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").replace(b"\n", b"\r\n")
        )
    if name.endswith(".py"):
        ast.parse(data.decode("utf-8-sig"), filename=name)
    if name.endswith(".json"):
        json.loads(data.decode("utf-8-sig"))
    return data


def contents(root, names=NAMES):
    entries = {name: read_source(root, name) for name in names}
    expected = re.search(
        rb"""digest\(b\)\s*==\s*["']([a-f0-9]{64})["']""", entries["部门协作/app.py"]
    )
    if not expected or sha(entries["engine/office.js"]) != expected[1].decode():
        raise ValueError(
            "engine/office.js 与部门服务要求的版本不符，请核对原始字节和换行"
        )
    entries[MANIFEST] = "".join(
        f"{sha(entries[name])}  {name}\n" for name in names
    ).encode()
    return entries


def write_verified(stream, entries):
    names = sorted(entries)
    with ZipFile(stream, "w") as archive:
        for name in names:
            info = ZipInfo(PREFIX + name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(
                info, entries[name], compress_type=ZIP_DEFLATED, compresslevel=9
            )
    stream.flush()
    os.fsync(stream.fileno())
    with ZipFile(stream) as archive:
        if (
            archive.namelist() != [PREFIX + name for name in names]
            or archive.testzip() is not None
        ):
            raise ValueError("ZIP 文件清单或 CRC 校验失败")
        for name in names:
            if archive.read(PREFIX + name) != entries[name]:
                raise ValueError(f"回读不一致 {name}")
    stream.seek(0)
    return sha(stream.read())


def build(source, output):
    source, output = local(source), local(output)
    if output.suffix.lower() != ".zip":
        raise ValueError("输出文件名必须以 .zip 结尾")
    directories(output.parent)
    if os.path.lexists(output):
        raise FileExistsError(f"目标已存在，拒绝覆盖 {output}")
    entries = contents(source, TRIAL_NAMES)
    # 在同一目录完成回读再发布。Windows rename 和 POSIX link 都不会替换已有目标。
    stream = tempfile.NamedTemporaryFile(dir=output.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            digest = write_verified(stream, entries)
        if os.name == "nt":
            temporary.rename(output)
        else:
            os.link(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"清单、CRC 和字节回读通过 · {output.name} · {len(entries)} 个文件（含清单）")
    print(f"SHA-256  {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="已审查的本地代码树")
    parser.add_argument("--out", required=True, type=Path, help="全新 ZIP 路径")
    args = parser.parse_args()
    try:
        build(args.source, args.out)
    except (OSError, SyntaxError, ValueError, BadZipFile) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
