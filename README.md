# AW PMIC辅助工作台 V1.0

面向电源管理芯片（Buck / Boost / LDO / 多轨 PMIC）全流程研发的原生 Windows x64 桌面辅助工作台。

## 获取与安装（GitHub Releases）

从 [GitHub Releases](https://github.com/gy-huu/aw-pmic-workbench/releases/latest) 下载最新版。
`<tag>` 是构建标签。请将下载文件的 SHA-256 与同版 `SHA256-*.txt` 核对。

| 发行件 | 使用方法 |
| --- | --- |
| `AW-PMIC-Workbench-1.0-Setup-<tag>.exe` | 双击单文件原生安装器，完成后从桌面打开工作台。 |
| `AW-PMIC-Workbench-1.0-Portable-<tag>.zip` | 免安装便携包。完整解压后双击 `PMIC辅助工作台.exe`。 |

两版均内置独立 Python 3.12 和 `pypdf`，启动时不弹出命令行黑框。默认仅监听本机 `127.0.0.1:18746`。
升级时 100% 保留 `%LOCALAPPDATA%\AW-PMIC-Workbench` 下的用户 SQLite 数据。升级前请从托盘彻底退出后台服务。

## 6+1 芯片研发生命周期工作区

| 工作区 | 工程师在这里做什么 |
| --- | --- |
| 主控台 | 查看芯片模块覆盖情况、待办和变更影响，回查每轮交付。 |
| 目标与规格 | 从规格书提炼目标，核对工况、定量指标和待拍板问题。 |
| 项目架构 | 对照应用原理图和芯片内部框图，划分模块边界并保留架构版次。 |
| 图纸与验证 | 对照图纸基线、仿真波形与验证记录，标记仍需复核的工况。 |
| AI 作业 | 预览派工材料，追问、退回或复核交付，回查步骤轨迹。 |
| 知识库 | 分开管理项目经验、本人知识与历史结项存档。 |
| 按需团队协同 | 个人项目默认隐藏。邀请同事后，在内网分配职责并审核团队知识提案。 |

## 接续已有设计与跟进作业

「⚡ 已有项目局部切入」可通过 SSH（`BatchMode=yes`，兼容 `bash` 和 `tcsh`，密码不落盘）或本地目录接入。只读扫描 `cds.lib` 或 `lib.defs` 以选择库和单元。连接检查只确认环境与工具可用性，OA 几何与仿真波形仍须另行导出。预设包括电路 `circuit`、版图 `layout`、波形 `waveform` 和仅建项目 `shell_only`。专项派工使用 `deliveryTarget="analysis"`，仅建项目时不派工。

按 `Alt+A` 打开左下角「芯助」，在「进度」查看跨项目未读收件箱。「对话」查询进度或现行规格时即时返回 `source="local"`，不调用模型。工程咨询走 `assistantModel`，预算 95 秒。「直派局部专项」启动后台 `analysis` 作业。「记入随手记草稿」仅保存待核笔记。「＋ 存为待核经验卡」只生成 `origin="worker"` 的项目 `draft`。本人知识 `M###` 每次发送都须手动勾选并绑定当前版次，卡片内容不进入多轮提示历史。

环境、绑定和对话仅存本机 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\pmic_assistant\`，不经内网同步。`archiveAndDeleteProject` 会清理该项目的绑定和对话记录。

仅 PMIC 版提供这些接口。`GET /api/core?read=state` 返回环境 `cadenceEnv`、当前项目绑定 `projectCadence`、对话记录 `assistantHistory`、咨询模型标签 `assistantModel` 和跨项目作业摘要 `crossProjectRuns`。`POST /api/core` 支持保存环境 `saveCadenceEnv`、测试连接 `testCadenceEnv`、只读扫描 `scanCadenceProject`、新建局部项目 `quickCutInProject`、绑定现有项目 `bindProjectCadence`、问答 `askAssistant` 和清空本项目对话 `clearAssistant`。

## 工程边界与本地安全隔离

- `localSource` 原始工程路径仅留本机，不外发。Virtuoso/Spectre 只读转换工具链将结果导出到新文件，保留原始设计、网表和仿真数据。
- `M001` 等本人跨项目知识只在本机离线查重。派工预览前逐条勾选「手动随包带入」，仅授权本轮所选 AI 模型使用。
- `K001` 等项目模块经验先存待核草稿。工程师核实来源、版次和适用工况，经冲突核验后再显式启用。
- 全局模型技能库支持原生 `SKILL.md`，按岗位授权调用。AI 交付须由工程师复核和签核。

## 从源码运行与离线构建桌面安装包

在仓库根目录双击 `打开PMIC辅助工作台.cmd`，或运行以下命令。

```powershell
py -B -X utf8 launch.py pmic
```

离线构建需要 Windows x64、64 位 Python 3.12、基础环境中的 `pypdf` 和 .NET Framework 64 位 C# 编译器。
构建会在相邻的 `dist` 目录生成安装器、便携包和两份 SHA-256 校验文件。

```powershell
py -B -X utf8 联调/生成PMIC桌面软件.py --source . --out-dir ../dist
```

安装外部客户端 AI 技能时，请在安装版或便携版根目录双击 `安装AI技能.exe`，或运行 `runtime\python.exe 安装AI技能.py --install`。

## 核心文档导航

- [离线工程师使用指南](工程师使用指南.html)
- [Markdown 版使用指南](docs/PMIC工程师使用指南.md)
- [AI 接入与协作指南](AI接入与协作指南.md)
- [Virtuoso/Spectre 只读导出工具](EDA导出工具/README.md)
- [pmic-workbench AI 技能说明](ai-skills/pmic-workbench/SKILL.md)
- [模型运行配置说明](docs/模型运行配置.md)

### 当前最新版（`@57d1863`）发行件 SHA-256

| Windows x64 发行件 | SHA-256 |
| --- | --- |
| `AW-PMIC-Workbench-1.0-Setup-57d1863.exe` | `6037855d3375d4a875bc2ff0b64b75b2114d63f7e3584bee8fd0738b379f5a12` |
| `AW-PMIC-Workbench-1.0-Portable-57d1863.zip` | `f93df30a8d30f1a2d012a30beec970cf5ec94e74d0d920b58c3c47ed566bfd98` |
