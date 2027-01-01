# AW PMIC辅助工作台 V1.0 正式版

面向电源管理芯片（Buck / Boost / LDO / 多轨 PMIC）全流程研发的原生 Windows x64 桌面辅助工作台。

## 获取与安装（GitHub Releases）

从 [GitHub Releases](https://github.com/gy-huu/aw-pmic-workbench/releases/latest) 下载最新版。
`<tag>` 是构建标签。请将下载文件的 SHA-256 与同版 `SHA256-*.txt` 核对。

| 发行件 | 使用方法 |
| --- | --- |
| `AW-PMIC-Workbench-1.0-Setup-<tag>.exe` | 双击单文件原生安装器，完成后从桌面打开工作台。 |
| `AW-PMIC-Workbench-1.0-Portable-<tag>.zip` | 免安装便携包。完整解压后双击 `PMIC辅助工作台.exe`。 |

**工作台主程序仅在 Windows 运行。** 两版均内置 Windows x64 原生程序、独立 Python 3.12（`runtime\python.exe`）和 `pypdf`，启动时不弹出命令行黑框。工作台默认仅监听本机 `127.0.0.1:18746`，用 Windows DPAPI 加密保存本机凭据。不能用 `.exe` 或 `runtime\` 在 Linux 上启动工作台服务。
升级时 100% 保留 `%LOCALAPPDATA%\AW-PMIC-Workbench` 下的用户 SQLite 数据。升级前请从托盘彻底退出后台服务。

## Linux EDA 服务器需要哪些文件

仅定位已有库时可直接从 Windows 通过 SSH 只读扫描，无需上传文件。Linux 无需部署工作台主服务，转换和技能安装脚本仅需 Python 3.9+ 标准库，无第三方依赖。

需要导出或安装技能时，在 Windows 安装目录或解压后的便携包根目录执行以下命令，将 `eda_server` 换成获授权的 SSH 主机别名。

```powershell
ssh eda_server "mkdir -p ~/aw-pmic-tools"
scp -r EDA导出工具 安装AI技能.py ai-skills eda_server:~/aw-pmic-tools/
```

若便携 ZIP 已在 Linux，只需从包内 `AW-PMIC-Workbench-1.0/` 提取 `EDA导出工具/`、`安装AI技能.py` 和 `ai-skills/`，在 `~/aw-pmic-tools/` 下保持三项同级。

- 审阅几何或波形时，在 Linux 用 `EDA导出工具/` 导出新的 Virtuoso 几何 JSON 或 Spectre 波形 CSV，取回 Windows 后导入「图纸与验证」。
- 为服务器侧 Codex 或 Claude Code 安装 `pmic-workbench` 时，在 Linux 执行 `python3 ~/aw-pmic-tools/安装AI技能.py --install`。

## 6+1 芯片研发生命周期工作区

| 工作区 | 工程师在这里做什么 |
| --- | --- |
| 主控台 | 查看芯片模块覆盖情况、待办和变更影响，回查每轮交付。 |
| 目标与规格 | 从规格书提炼目标，核对工况、定量指标和待拍板问题。 |
| 项目架构 | 对照应用原理图和芯片内部框图，划分模块边界并保留架构版次。 |
| 图纸与验证 | 对照图纸基线、仿真波形与验证记录，标记仍需复核的工况。 |
| AI 作业 | 直接派工或先预览工作包，追问、退回或复核交付，回查步骤轨迹。 |
| 知识库 | 分开管理项目经验、本人知识与历史结项存档。 |
| 按需团队协同 | 个人项目默认隐藏。邀请同事后，在内网分配职责并审核团队知识提案。 |

## 项目架构的四阶段闭环

1. **🧭 多架构路线比选**　在主控台按相同工况比较瞬态优先、低功耗优先、外围精简与鲁棒性优先三条路线。在「L1 架构路线比选裁决」选定主路线，点「🏛 按选定路线展开全芯片架构拆分」。
2. **🏛 L1 系统拆解（Top-Down）**　由 `architect + rd_budget + rd_interface` 三岗分解四本全局总账（静态电流 Iq、精度、带宽与延迟、功率损耗），交付 Spectre `Verilog-A` 行为模型和片内《个体模块设计任务书》。L1 不计算小信号管 `W/L`。
3. **🧩 L2/L3 个体模块按序攻关**　按 `aw-topology.blocks[]` 的 `phase` 先做 P1 基准、偏置与功率级，再做 P2 控制与调制环路、P3 保护监测与时序。点击模块带入定量配额 `targets` 和端口边界 `interface`，参照目标 PDK 的 DC/AC 特征，用 `gm/Id` 或适用的 `μCox` 平方律推导工作点和尺寸。
4. **🔄 已完成模块反哺校准顶层架构（Bottom-Up）**　点「🔄 模块实算反哺架构」，核对来源、版次和工况后派工。根据模块实算值与原配额的差额重调平四本总账，更新行为模型和接口，交付新版架构。未验证项保留待核。

## M1–M4 四阶渐进宽容度

在「AI 作业 → 本轮迭代阶段与宽容度」选择本轮要核实的边界。新建作业可点「⚡ 直接派工」，也可点「预览工作包」查看各岗上下文预算后点「确认派工」。开放本地只读目录时，系统自动弹出派工预览，请核对目录范围后再确认派发。

**登记工艺特征**　在「知识库 → 工艺库与参考设计库」登记器件 DC/AC 特征。`devices[]` 每行含 10 个单行字符串字段，依次为 `alias/category/voltageDomain/maxRatings/dcChar/acChar/onResistance/switching/sizingNote/sourceRef`。服务端每字段上限 800 字，前端表单每格上限 240 字。

粘贴 CSV、TSV 或 Markdown 表格时仅在本机解析。每次最多 120,000 字，超限整批不追加。连同已有器件最多 40 行，合并后每格最多 240 字。`gm/Id`、`Id/W`、`Vth`、`fT`、`Cgg/W`、`Cgd/W`、`Rsh`、`Carea` 等测量列即使单列也保留 `列名=值`，已有 `=` 时不重复加列名。系统会列出忽略的未识别列。保存前核对截断提示、来源与工况。

导入旧版 8 字段 `aw.pmic.pdk_bundle.v1` 时，缺少的 `dcChar`、`acChar` 默认补为 `""`。合并同代号工艺时，仅对省略的键尝试保留本机已有值。先按 `alias + voltageDomain` 不区分大小写唯一匹配。仅当新旧一方未填电压域且原表中 `alias` 唯一时，才可只按别名匹配。两边电压域均非空且不同，或匹配不唯一时，缺失项留空。显式传入 `""` 会清空对应字段，空值不能当作零。

应用项目档案后，`pdk_devices` 在 3,600 字的必带卡预算内只收录完整器件行，超出时在卡尾注明省略行数。目标 PDK 为 `model_allowed` 时，各派工岗位自动带入该卡。芯助模型咨询（`askAssistant`）与任务规划（`planTask`）也优先自动带入，摘要预算分别为 1,800 字和 600 字。`local_only` 卡仅留本机。

**复核 AI 尺寸推导**　先按上下游场景耦合关系，结合上游驱动能力、下游扇出与寄生，框定负载与瞬态区间。参照目标 PDK 器件的简要 DC/AC 特征，用 `gm/Id` 设计法或适用的传统 `μCox` 平方律正向推导工作点，再映射到几何初值。严禁用大范围盲目扫参代替机理设计。

用 Virtuoso/Spectre 验证推导结果。初值保留 2～4 位工程有效数字，列出 4～12 条核心物理算式。次级假设列入挂账清单，随 M1–M4 迭代逐项核销。

缺少目标 PDK 器件表征时，M1/M2 可暂用同节点基准参数，须标明来源、工况和假设，并在挂账清单中列出目标 PDK 校准项。M3/M4 仍未校准的器件表征缺口须标为逾期。M4 缺少真实目标 PDK 表征或 PEX 后仿证据时不得签核。

| 阶段 | 宽容度 | 本轮核对重点 |
| --- | --- | --- |
| M1 初版破局 | 高宽容 | 确认主拓扑与场景边界，参照 PDK 特征正向推导，将扇出与寄生等次级假设挂账。 |
| M2 内部与 PVT | 中宽容 | 复核支路衔接、偏置失配与极限工艺、电压、温度角的裕量。 |
| M3 接口联调 | 严接口 | 用真实扇出、阻抗和阈值核销接口假设，核对启动与保护时序。 |
| M4 后仿签核 | 零宽容 | 回代 PEX 寄生，核对热电安全工作区（SOA），清零挂账、未决缺陷和待复核算式。 |

## 10 秒方向性裁决台

从「待你裁决」打开作业，先看 AI 建议、重点结论、已完成项与剩余问题。展开步骤可查原文和算式。由主工程师核对证据并确认操作。

- **一键带挂账放行**　方向可接受、仅余可挂账假设时放行。已交付的末步直接结案，暂停在汇总前的作业会再调用一次汇总岗。候选经验卡进入待核区，仍需工程师核实。
- **精准勾选打回**　若存在真断点，点「打回问题步骤修改重核」，核对预选步骤，补充修正条件后确认。下游复核与汇总随之重做。
- **跨轮接力**　点「带挂账项进入下一轮」，核对阶段、依据和挂账清单，可直接派工或经派工预览确认。
- **L3 多方案裁决**　点「🛡 沉淀淘汰方案为反例卡」，先将反例存为本项目的待核草稿（`draft`）。经工程师核实启用后，反例卡才参与后续同模块任务的自动召回。

## 接续已有设计与跟进作业

在 Windows 主控台打开「⚡ 已有项目切入与接手」，选择「局部单点切入」。可通过免密 SSH（`BatchMode=yes`，兼容 `bash` 和 `tcsh`，密码不落盘）只读扫描 Linux 上的 `cds.lib` 或 `lib.defs` 以选择库和单元，也可从本地目录接入。连接检查只确认环境与工具可用性，OA 几何与仿真波形仍须另行导出。预设包括电路 `circuit`、版图 `layout`、波形 `waveform` 和仅建项目 `shell_only`。专项派工使用 `deliveryTarget="analysis"`，仅建项目时不派工。

按 `Alt+A` 打开左下角「芯助」，在「进度」查看跨项目未读收件箱。「对话」查询进度或现行规格时即时返回 `source="local"`，不调用模型。工程咨询走 `assistantModel`，预算 95 秒。「直派局部专项」启动后台 `analysis` 作业。「记入随手记草稿」仅保存待核笔记。「＋ 存为待核经验卡」只生成 `origin="worker"` 的项目 `draft`。在「芯助」中，本人知识 `M###` 每次发送都须手动勾选并绑定当前版次，卡片内容不进入多轮提示历史。

环境、绑定和对话仅存本机 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\pmic_assistant\`，不经内网同步。`archiveAndDeleteProject` 会清理该项目的绑定和对话记录。

仅 PMIC 版提供这些接口。`GET /api/core?read=state` 返回环境 `cadenceEnv`、当前项目绑定 `projectCadence`、对话记录 `assistantHistory`、咨询模型标签 `assistantModel` 和跨项目作业摘要 `crossProjectRuns`。`POST /api/core` 支持保存环境 `saveCadenceEnv`、测试连接 `testCadenceEnv`、只读扫描 `scanCadenceProject`、新建局部项目 `quickCutInProject`、绑定现有项目 `bindProjectCadence`、问答 `askAssistant` 和清空本项目对话 `clearAssistant`。

## 工程边界与本地安全隔离

- `localSource` 原始工程路径仅留本机，不外发。Virtuoso/Spectre 只读转换工具链将结果导出到新文件，保留原始设计、网表和仿真数据。
- `M001` 等本人跨项目知识只在本机离线查重。首次选入或跨项目使用时，工程师须选「手动随包带入」，所选卡片才会随工作包发送给所选 AI 模型。在有效本人卡上点「用于新任务」会预选该卡并绑定当前版次。同项目跨轮接力只自动沿用上轮已选、仍有效且版次未变的卡，换版后需重新确认。
- `K001` 等项目模块经验先存待核草稿。工程师核实来源、版次和适用工况，经冲突核验后再显式启用。
- 全局模型技能库按岗位授权调用。手动导入的原生技能默认启用。从外部资料库用 AI 归纳生成的 `SKILL.md` 默认禁用，请工程师核对正文、参考资料、适用岗位和外发范围后再启用。AI 交付须由工程师复核和签核。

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
