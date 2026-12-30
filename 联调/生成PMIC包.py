"""从可信、静止的本地代码树离线生成 PMIC 辅助工作台，不执行输入目录中的程序。

py -I -B -X utf8 联调/生成PMIC包.py --source . --out ../AW-PMIC-Workbench-1.0.zip
打包器须与已审查的 release_common.py、生成核心包.py、生成试用包.py 同目录。输出目录须存在，拒绝覆盖。
"""

import argparse
from html.parser import HTMLParser
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import stat
from urllib.parse import urlsplit
from zipfile import BadZipFile


def require(ok, message):
    if not ok:
        raise ValueError(message)


def helper(filename):
    # Only the reviewed tools beside this script are trusted, never --source.
    path = Path(__file__).resolve().with_name(filename)
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve() == path
        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
        f"打包工具必须是同目录普通文件 {filename}",
    )
    spec = spec_from_file_location("aw_pmic_" + path.stem, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PREFIX = "AW-PMIC-Workbench-1.0/"
MARKER = b"aw.pmic.v1"
CORE = helper("生成核心包.py")
release = CORE.release
verify_extract = release.verify_extract
STAFF, BACKEND, FRONTEND = CORE.STAFF, CORE.BACKEND, CORE.FRONTEND
RUNTIME, CENTERS = CORE.RUNTIME, CORE.CENTERS
GUIDES = ("PMIC工程师使用指南.md", *CORE.GUIDES)
COMMAND = "打开PMIC辅助工作台.cmd"
MANUAL = "工程师使用指南.html"
SKILL = "ai-skills/pmic-workbench/SKILL.md"
GEOMETRY = "EDA导出工具/模板/原理图与版图标准模板.geometry.json"
WAVEFORM = "EDA导出工具/模板/仿真波形标准模板.csv"
DOWNLOADS = ("EDA导出工具/virtuoso_export.il", "EDA导出工具/virtuoso_to_aw.py",
             "EDA导出工具/spectre_to_aw_csv.py", GEOMETRY, WAVEFORM)
FILES = tuple(sorted(
    ["launch.py", COMMAND, MANUAL, "AGENTS.md", "AI接入与协作指南.md", "安装AI技能.cmd", "安装AI技能.py",
     SKILL, "ai-skills/pmic-workbench/references/data_contracts.md", "EDA导出工具/README.md", *DOWNLOADS]
    + ["docs/" + f for f in GUIDES]
    + [f"中心设计/{name}/组织.json" for name in CENTERS]
    + [STAFF + f for f in RUNTIME]
))


class GuidePage(HTMLParser):
    VOID = set("area base br col embed hr img input link meta param source track wbr".split())
    OPTIONAL_END = set("head body li dt dd p rt rp optgroup option colgroup thead tbody tfoot tr td th".split())

    def __init__(self):
        super().__init__()
        self.stack = []
        self.root = False

    def handle_starttag(self, tag, attrs):
        if not self.stack or tag == "html":
            require(tag == "html" and not self.root, f"{MANUAL} 需要唯一的 html 根元素")
            self.root = True
        if tag == "script":
            require(not attrs, f"{MANUAL} 只允许无属性的内联 <script>，禁止外链")
        if tag in ("link", "base"):
            for key, value in attrs:
                if key in ("src", "href", "xlink:href") and value:
                    value = value.strip().replace("\\", "/")
                    url = urlsplit(value)
                    require(url.scheme not in ("http", "https") and not url.netloc and not value.startswith("//"),
                            f"{MANUAL} 不允许引用外部脚本或链接资源")
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        require(tag != "script", f"{MANUAL} 的 <script> 必须显式闭合")
        require(tag in self.VOID or tag in ("svg", "math") or "svg" in self.stack or "math" in self.stack,
                f"{MANUAL} 的 <{tag}> 不能自闭合")
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        while self.stack and self.stack[-1] != tag and self.stack[-1] in self.OPTIONAL_END:
            self.stack.pop()
        require(self.stack and self.stack[-1] == tag, f"{MANUAL} 的 </{tag}> 标签不匹配")
        self.stack.pop()

    def handle_data(self, data):
        require(self.stack or not data.strip(), f"{MANUAL} 含有 HTML 文档之外的内容")

    def close(self):
        super().close()
        require(self.root and not self.stack, f"{MANUAL} 的 HTML 结构不完整")


def reject_constant(token):
    raise ValueError(f"{GEOMETRY} 含有无效的 JSON 数值 {token}")


def audit(entries):
    require(set(entries) == set(FILES), "PMIC 包文件与指定清单不一致")
    for name in (MANUAL, *DOWNLOADS):
        require(0 < len(entries[name]) <= 4 * 1024 * 1024, f"{name} 为空或超过服务端 4 MiB 上限")
    release.audit_runtime(entries, STAFF, BACKEND, FRONTEND, COMMAND, "pmic")
    service = entries[STAFF + "server.py"]
    require(all(m in service for m in (b"PMIC_ONLY", MARKER, b"18746", b"AW-PMIC-Workbench")),
            "服务端缺少 PMIC 标识、端口或数据目录")
    require(b"appHash" in service and b"appHash" in entries["launch.py"],
            "服务端和 launch.py 均须支持工作台目录标识 appHash")
    page = GuidePage()
    page.feed(entries[MANUAL].decode("utf-8-sig"))
    page.close()
    lines = entries[SKILL].decode("utf-8-sig").splitlines()
    require(lines and lines[0] == "---" and "---" in lines[1:], f"{SKILL} 缺少 frontmatter")
    fields = lines[1:lines.index("---", 1)]
    names = [line.removeprefix("name:").strip() for line in fields if line.startswith("name:")]
    require(names == ["pmic-workbench"], f"{SKILL} 的技能名应为 pmic-workbench")
    geometry = json.loads(entries[GEOMETRY].decode("utf-8-sig"), parse_constant=reject_constant)
    require(isinstance(geometry, dict) and geometry.get("schema") == "aw.design.geometry.v1",
            f"{GEOMETRY} 格式错误")
    require(entries[WAVEFORM].decode("utf-8-sig").strip(), f"{WAVEFORM} 缺少数据")
    CORE.audit_organizations(entries)


def build(source, output):
    return release.build_package(source, output, FILES, audit, PREFIX, "PMIC_ONLY", MARKER, verify_extract)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="可信的干净 Git 导出目录")
    parser.add_argument("--out", type=Path, required=True, help="全新 ZIP 路径，父目录须存在")
    args = parser.parse_args()
    try:
        build(args.source, args.out)
    except (OSError, ValueError, SyntaxError, BadZipFile, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
