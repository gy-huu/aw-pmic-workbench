"""离线生成核心工作台轻量包，限定可信、静止的干净导出。不会执行导出目录中的业务代码。

py -I -B -X utf8 联调/生成核心包.py --source . --out ../AW-Core-1.3-Preview.zip
使用已审查的同目录 release_common.py、生成试用包.py。输出父目录必须存在，既有 ZIP 不会被覆盖。
"""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
import stat
from zipfile import BadZipFile


# -I excludes the script directory. Never search --source or sys.path for tooling.
_path = Path(__file__).resolve().with_name("release_common.py")
_info = _path.lstat()
if (not stat.S_ISREG(_info.st_mode) or _info.st_nlink != 1 or _path.resolve() != _path
        or getattr(_info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
    raise ValueError("请核对同目录 release_common.py")
_spec = spec_from_file_location("release_common", _path)
release = module_from_spec(_spec)
_spec.loader.exec_module(release)
require = release.require
verify_extract = release.verify_extract

PREFIX = "AW-Core-1.3-Preview/"
MARKER = b"aw.core.v1"
STAFF = "员工工作台/"
BACKEND = (
    "server.py desk_access.py jobs.py runner.py model_router.py team.py snapshots.py packets.py knowledge.py "
    "calc_verify.py core_store.py core_context.py core_capture.py core_intake.py core_export.py "
    "core_service.py core_jobs.py core_agent.py core_skills.py core_sysread.py design_gate.py core_review.py "
    "core_retention.py core_wave.py core_delta.py core_basis.py core_peer.py core_collab.py core_demand.py"
).split()
FRONTEND = (
    "core.html core.css core.js core_collab.js access.js entry.html teamdesk.css "
    "design_view.js design_view.css core_review.js core_review.css core_knowledge.js core_knowledge.css"
).split()
RUNTIME = tuple(BACKEND + FRONTEND)
GUIDES = ("核心工作台.md", "模型运行配置.md", "项目初衷.md")
CENTERS = {"产品中心": "product", "技术中心": "tech", "研发中心": "rd",
           "知识中心": "knowledge", "AI中心": "ai"}
FILES = tuple(
    sorted(
        ["launch.py", "打开核心工作台.cmd"]
        + [STAFF + f for f in RUNTIME]
        + ["docs/" + f for f in GUIDES]
        + [f"中心设计/{name}/组织.json" for name in CENTERS]
    )
)


def audit_organizations(entries):
    def text(value):
        return isinstance(value, str) and value.strip()

    def owners(value):
        return isinstance(value, list) and value and all(map(text, value))

    def unique_id(item, seen):
        key = item.get("id")
        return text(key) and re.fullmatch("[a-z][a-z0-9_]*", key) and key not in seen

    departments = set()
    workers = {"lead", "test", "review", "delivery"}  # Reserved by team.assemble().
    for center, center_id in CENTERS.items():
        doc = json.loads(entries[f"中心设计/{center}/组织.json"].decode("utf-8-sig"))
        require(
            isinstance(doc, dict) and doc.get("schema") == "staff.v1"
            and doc.get("id") == center_id and doc.get("name") == center
            and owners(doc.get("owners"))
            and isinstance(doc.get("departments"), list) and doc["departments"],
            f"{center} 的岗位文件缺失或不匹配。",
        )
        for department in doc["departments"]:
            require(
                isinstance(department, dict) and unique_id(department, departments)
                and text(department.get("name")) and owners(department.get("owners"))
                and isinstance(department.get("workers"), list) and department["workers"],
                f"{center} 的部门字段缺失、格式不正确或部门 ID 重复。",
            )
            departments.add(department["id"])
            for worker in department["workers"]:
                require(
                    isinstance(worker, dict) and unique_id(worker, workers)
                    and all(text(worker.get(k)) for k in ("name", "role", "brief", "instructions")),
                    f"{center} {department['name']} 的岗位字段缺失、格式不正确或岗位 ID 冲突。",
                )
                workers.add(worker["id"])


def audit(entries):
    require(set(entries) == set(FILES), "核心包文件与指定清单不一致")
    release.audit_runtime(entries, STAFF, BACKEND, FRONTEND, "打开核心工作台.cmd", "core")
    service = entries[STAFF + "server.py"]
    require(
        all(
            m in service for m in (b"CORE_ONLY", MARKER, b"/api/session", b"core.html")
        ),
        "服务端缺少核心包识别或登录入口。",
    )
    audit_organizations(entries)


def build(source, output):
    digest = release.build_package(source, output, FILES, audit, PREFIX, "CORE_ONLY", MARKER, verify_extract)
    print("仅使用新目录解压。保留旧程序和配套数据备份，避免两版同时写入。")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, required=True, help="可信的干净 Git 导出目录"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="全新 ZIP 路径，父目录须存在"
    )
    args = parser.parse_args()
    try:
        build(args.source, args.out)
    except (OSError, ValueError, SyntaxError, BadZipFile, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
