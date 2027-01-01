---
name: pmic-workbench
description: "为 AW PMIC辅助工作台 V1.0 准备可追溯审阅材料、核对 AI 作业与模型技能、解读项目架构和结项存档。Use for AW PMIC Workbench geometry, Virtuoso or Spectre netlist and waveform conversion, aw-calc reports and draft knowledge handoff."
---

# PMIC 工程审阅助手

## 按 6+1 工作区确认任务

1. **主控台**　核对顶部全链路进度条 `目标 R* · 项目架构 V* · 现行规格 · 图纸基线 · AI 作业 · 模块经验`，从统一待办收件箱和最近工程变更确认要接续的版本。
2. **目标与规格**　核对项目目标、规格书提炼结果、硬边界规则、定量电气规格和立项待拍板疑问。仅由工程师操作底部「项目管理与结项归档…」。
3. **项目架构**　对照系统架构 Markdown 与一张三列交互式 SVG 中的典型应用原理图和芯片内部模块框图。目标或规格升版后可选「依据有更新 · 带入新版规格局部刷新架构」，保留旧版。点 SVG 模块或章节标题可「按此模块边界发起子模块设计」，也可选段提炼小型知识卡。
4. **图纸与验证**　在工作台内用「专注宽屏」与页内对照审阅。批准或退回不自动生成决定卡。按需显式「提炼为模块经验卡」或「发起架构修订」。本机跨模块沙盒支持「以此沙盒稿起草工程候选版」和「发送沙盒示意稿与协同需求」，操作前核对职责与授权。
5. **AI 作业**　左侧可点「＋ 新建 AI 作业」，或按「进行中」「待你裁决」「历史作业」查找。右侧全宽主画布支持伴随式追问与退回，可停靠在左、下、右三侧。可以从单步交付提炼小型知识卡。
6. **知识库**　顶部区分「本项目模块经验」「本人跨项目知识」「历史结项存档」。右侧「依据与变更影响」抽屉追溯设计演进。无活跃项目也可从首屏进入知识存档，回放封存的项目架构全文与 SVG 拓扑。
7. **团队协同**　个人项目默认隐藏此侧栏项。工程师从顶栏「个人项目 · 邀请同事」启用内网协同后显示。

### 从左右双栏研发驾驶舱接续工作

在主控台左栏按「芯片模块覆盖地图」定位模块，沿「已完成研发脉络」查回原作业和证据。右栏先核对「待你处理」统一待办收件箱，再查看「建议下一步推进」接力卡片。向工程师说明所引用的版次、未验证项和接续建议，等待派工确认。

### 接续局部项目或芯助答复

- 在 Windows 主控台打开「⚡ 已有项目切入与接手」，可通过免密 SSH（`BatchMode=yes`，兼容 `bash` 和 `tcsh`，密码不落盘）只读扫描 Linux 上的 `cds.lib` 或 `lib.defs` 以选择库和单元，也可从本地目录接入。连接检查只确认环境与工具可用性，OA 几何与仿真波形仍须另行导出。局部单点切入预设包括电路 `circuit`、版图 `layout`、波形 `waveform` 和仅建项目 `shell_only`。专项派工使用 `deliveryTarget="analysis"`，仅建项目时不派工。
- 按 `Alt+A` 打开左下角「芯助」，在「进度」查看跨项目未读收件箱。「对话」查询进度或现行规格时即时返回 `source="local"`，不调用模型。工程咨询走 `assistantModel`，预算 95 秒。「直派局部专项」启动后台 `analysis` 作业。「记入随手记草稿」仅保存待核笔记。
- 「＋ 存为待核经验卡」只生成 `origin="worker"` 的项目 `draft`。芯助咨询中，每次发送本人知识 `M###` 都须手动勾选并绑定当前版次，卡片内容不进入多轮提示历史。不得沿用上一轮选择，也不能据助手的答复直接启用卡片。
- 环境、绑定和对话仅存本机 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\pmic_assistant\`，不经内网同步。`archiveAndDeleteProject` 会清理该项目的绑定和对话记录。

仅 PMIC 版提供这些接口。`GET /api/core?read=state` 返回环境 `cadenceEnv`、当前项目绑定 `projectCadence`、对话记录 `assistantHistory`、咨询模型标签 `assistantModel` 和跨项目作业摘要 `crossProjectRuns`。`POST /api/core` 支持保存环境 `saveCadenceEnv`、测试连接 `testCadenceEnv`、只读扫描 `scanCadenceProject`、新建局部项目 `quickCutInProject`、绑定现有项目 `bindProjectCadence`、问答 `askAssistant` 和清空本项目对话 `clearAssistant`。扫描回执带有 `envGeneration` 时，绑定前须核实环境未变，随请求原样传回。

### 页级批量分类与查重验核

「知识库」以全宽双列平面折叠知识卡显示项目经验和本人知识。展开卡头核对编号、版次和适用范围。「目标与规格」或「知识库」当前分区的 `batchAnalyzeKnowledge` 每次只读验核 1 至 24 张待核或需复查卡。本人知识查重 100% 本机离线，不调用模型，内容不外发。

按 `verdict` 区分可采纳、需融合、冲突或待补充。仅限工程师在界面勾选已核实且可采纳的卡片并执行批量采纳（`batchAdoptCards`）。AI 助手只写 `draft`，不得代为勾选或调用采纳接口。

### 核对交付与修订

- 按 TI 数据手册风格的三列 SVG 核对输入、芯片与输出。切换「精简主干（默认）」和「全部连线」，查看「⇢ 广播×N」「⇠ 汇总×N」。点击模块聚焦相关连线，再点取消。`aw-topology.blocks` 仅列片内模块。外部电路按拓扑适配，Buck 从 SW/LX 经电感输出，LDO 直接接输出电容与负载。
- 工程师可在「历史作业」找到 `stale` 交付，在「待你裁决」找到 `review` 交付，从最后一步底部操作栏存入「项目架构」。待验证稿（`needs_verify`）保留风险，逐项复查。人工修订 `saveArchitecture` 以 `baseRev` 指明所依据的架构版本。
- `stage`、`stageSandbox` 替换或移除图纸、波形时会清除对应的旧 `localSource` 路径，验证行重置为 `unverified`。修订时传原标注快照 `expectedLocalSource`，并发冲突先重读。按新原件复核。
- 多路电源在卡片标题和范围中标明电源轨与工况。项目卡生效默认 `checkProjectConflict=true`。仅工程师核实不同电源轨、通道或适用前提并勾选并存生效后，界面才省略该标志，提交 `confirmConflict=true` 和非空 `reason`。AI 只保存草稿。

### 核对派工方式与授权

从主控台「＋ 发起 AI 设计 / 复核」进入 AI 作业，先核对本轮产出归宿 `deliveryTarget`。

- `architecture` 写入项目架构，核对版本与风险。
- `cards` 沉淀模块经验卡，逐条存为待核草稿。
- `analysis` 专项分析 · 不自动建卡，交付报告，后续可由工程师显式提炼或收录。

**本人跨项目知识（M001 等）** 仅存本机，可供本机所有项目检索。「本机分析分类与查重校验」查重完全离线，不参加内网团队协同同步或云端知识审核。新建独立作业时，`M###` 默认不自动带入。首次选入或跨项目使用时，工程师须先选「手动随包带入」，所选卡片才会随工作包发送给所选 AI 模型。在已生效且未过期的本人卡上点「用于新任务」，会预选该卡并绑定当前版次。

同项目跨轮接力自动沿用上轮已选、仍生效且版次未变的本人卡，换版后需重新确认。可选「本轮排除」。禁止根据关键词或 M 编号替工程师授权。

工程师核对任务、验收条件与外发范围后，可点「⚡ 直接派工」，也可点「预览工作包」逐岗核对后再点「确认派工」。开放本地只读目录时，系统会自动弹出派工预览，须核对目录范围后再确认。

在「待你裁决」打开「本轮重点与裁决台」，按各步版次复核交付，由工程师放行或打回。在「L3 多方案裁决」点「🛡 沉淀淘汰方案为反例卡」只生成项目待核草稿（`draft`）。工程师核实启用后，反例卡才参与后续同模块任务的自动召回。

### 全局模型技能库 · AI 员工可调用

工作台内部 AI 员工调用全局模型技能库。由工程师从「设置 · 主题与模型路由」或「AI 作业」「知识库」中的「模型技能库」入口打开。技能保存在本机 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\skills`，跨项目可用。

- 原生技能和手动导入的技能默认启用，未指定岗位时适用于所有 AI 员工。外部资料库用 AI 自动识别与归纳生成 SKILL.md 时，技能默认禁用（待审阅启用）。同批含归纳技能时，「导入后立即启用」默认不勾选。工程师核对正文、引用、岗位、同名版本和外发授权后再启用。
- 变更已有技能时，`saveSkill`、`toggleSkill`、`deleteSkill` 均带读取时的技能版次 `expectedRev`。冲突后先刷新核对。
- 上传原生 `SKILL.md` 或 `.zip` 技能包（≤ 2 MiB），工作台解析 YAML Frontmatter 的 `name`、`description`、可选 `roles`、正文和包内 `references/` 参考文档。也可一键扫描 `~/.codex/skills`、`~/.claude/skills`、`~/.gemini/skills`、`~/.agents/skills`，选中后接入。扫描跳过本技能 `pmic-workbench`。
- 核实可发给模型的正文与引用，再按岗位范围启用。AI 员工可用原生 `use_skill` 按需调用。在单轮作业选「本轮预载技能全文」或「本轮禁用」，预览时检查预载内容，在作业步骤轨迹逐次核对调用的技能名、版本、参考文件和字数。技能不授予执行包内脚本或外发工程原件的权限。

## 准备审阅材料

1. 确认项目、职责域、目标版本、可读输入与独立输出目录。只处理获授权材料，保留原设计、网表与仿真结果。转换无需启动服务或连接模型。遵守工程目录和服务器的写入审批。
2. 按 [数据契约](references/data_contracts.md) 选择流程。安装后以本技能目录为基准使用 `scripts/` 与 `templates/`，发行包源码中对应 `../../EDA导出工具/` 和其 `模板/`。调用时传绝对路径，Python 3.9+ 无需安装依赖。
   - 已保存的 OA 视图用 `virtuoso_export.il` 只读导出，再用 `virtuoso_to_aw.py --in-json` 校验。只有网表时用 `--from-netlist`，标注自动框图，列出未解析项。图形 CIW 加载前确保未设置 `AW_BATCH=1`。该开关只给导出后退出的独立批进程使用。Spectre 保留参数名大小写，未知外部单元按位置复核引脚。
   - 瞬态结果用 `spectre_to_aw_csv.py --write-source-meta`。列出截窗、插值与降采样告警，核对极值和发生时间。`spectre_to_aw_csv.py` 遇到重复时间戳会告警并保留最后值。网页直接上传 CSV 时严格拒绝重复时间戳。PSF ASCII 时间轴按 `SWEEP` 引用的 `TYPE` 单位缩放。若两处时间单位冲突，或 ViVA 注释与显式列头的通道名、量纲或倍率矛盾，转换会中止。请核对原始导出设置。
   - 规格与交接材料保留原文定位、适用工况与冲突，AI 写入的知识卡强制为 `draft`。算术放在一个 `aw-calc` 块中。
   - `ingestDocument` 提炼需先核实外发授权。按下方字段核对 `source`、`engine` 和原件。
   - 「目标与规格」收本项目的 `target`、`question` 及带「规格基线」或「文档导入」的项目 `rule`、`note`。「知识库」收可复用的 `lesson`、`counterexample`、`rule`、`decision`、`evidence`、`note`。
   - 本人跨项目知识（`library: "personal"`，M 卡）拒绝 `kind: "target"` 和 `kind: "question"`。吸收可复用规则或将其转回项目时，转化编辑器和一键转化都会移除「规格基线」「文档导入」两个标签。保存前核对跨项目适用条件。
   - 「一键直接存为待核草稿」按原卡生成不共享的 `draft`，不带原引用，记录来源编号与版次。转化编辑器默认未勾选生效，直接保存为 `draft`。若生效选项锁定，先保存待核稿，再打开草稿核实。工程师核对并显式勾选生效时须通过冲突核查，提报团队知识提案须由负责人审批。
   - `retired_trace`（已撤回留痕）仅作历史留痕。若提取复用，系统会在适用范围前加上 `[原存档状态：已撤回留痕 · 复用前须重新核验]`，新卡强制存为 `draft`，须重新核实后才能启用。
3. 输出文件清单、输入 SHA-256、审阅范围、证据类型、待核问题与原件复现步骤。只在本机留存定位字段与旁路文件。本机路径只填在「本机原始文件位置」的 `localSource` 标注区。验证记录 `checks` 仅写脱敏工况与验证读数。
4. 只读接续时先验 `SHA256SUMS.txt`。有架构的常规导出用 `index.json` 定位 `architectures.json`，结项存档查 `archive_manifest.json` 的 `architectures`。两种包都可对照 `00_项目架构与典型应用拓扑.md`。不得把提取、计算或审阅描述成已完成的工程验证与签核。

## 立项与规格提炼

**0 秒立项**　新建项目时上传规格书，提炼过程中可点「立即创建项目（后台自动导入规格）」。后台自动导入规格期间请保持工作台窗口开启。目标留空时先显示占位提示，工作包预览、派工和结项归档均被拦截。等后台填入目标，或由工程师在「修订项目目标」中核对并保存实际目标后再继续。导入的规格卡仍须逐张核实。

**当前目标**　目标摘要已去除旧版标题前缀和厂商料号。修订时可一键精简为纯芯片核心指标，按原文核对 VIN/VOUT/IOUT、IQ/ISD、RDS(on)、拓扑、频率、精度和结温 TJ，功能与保护只列名称。把保护阈值与迟滞、负载条件和模式切换行为拆为规格卡，保留原文定位和工况。

**操作入口**　「目标与规格」顶部双栏显示「当前目标」与「规格基线概览」。下方平面索引卡分两列叠放，点卡头展开或收起，支持「展开全部」「叠放收起」，窗口宽度 ≤ 920px 时切换为单列。「撤回」「修订或采纳」「修订项目目标」按对象提供 IC 工程常用理由，一键填入后仍要核对依据。

先确认外发授权。工作台在本机清理 PDF 页眉页脚、筛选规格章节，向模型提供定位符与最多 240 个选段，正文合计不超过 18,000 字符。文件名用于本机溯源，仍需检查选段中的敏感信息。`ingestReady` 为真且 `ingestModel` 非空时才显示提炼模型。进度提示不能证明模型已成功返回。

**模型选择**　架构师（`architect`）继承默认 Codex 路由时，工作台从本机 `~/.codex/models_cache.json` 依次查找 `gpt-6-luna` → `gpt-5.6-luna` → `gpt-6.2-sol`，选用首个可用模型，采用 `low` 推理强度和 `priority` 服务档位。显式指定的架构师模型和档位优先。未发现快速模型时沿用原路由。

**等待与回退**　规格书提炼的模型调用共用 95 秒预算，首次最多 48 秒。若首次失败、原路由模型不同且剩余至少 15 秒，才用原模型补试一次。模型不可用、材料涉及隐私、超时或校验未通过时，使用本机规则模板生成草稿。以回执 `source`、`engine` 为准，若有 `aiFallbackReason` 请一并查看。

**模型内部结构**　`architectureSummary` ≤ 360 字，`hardBoundaries` ≤ 9 条，`targetSpecs` ≤ 11 项，`openQuestions` ≤ 4 条，`deliverables` ≤ 8 项。硬边界、指标、待拍板问题合计最多 24 张卡，交付物另列。

**接口回执**　`ingestDocument` 返回目标草稿 `goalDraft`、约束 `constraints`、指标 `metrics`、待核事项 `checkNotes`、交付物 `deliverables` 和候选草稿 `candidateCards`。待拍板问题随警告一起列入 `checkNotes`。请从 `candidateCards` 选择待导入条目。

**核对引用**　PDF 用 `[p.页码]` 回查。`.docx` 的自由文本可用 `[表N]` 指向有行证据的整张表。结构化 `loc` 只能逐字选自本次实际发送的定位符枚举，不加方括号。例如只发送了 `表1·行3`，正文可引用 `[表1]`，`loc` 必须填 `表1·行3`。整表引用不代表已读取所有行。

## 外部 AI 助手调用工作台技能

**工作台主程序仅在 Windows 运行。** Windows 桌面发行版按构建标签 `<tag>` 命名。运行 `AW-PMIC-Workbench-1.0-Setup-<tag>.exe` 安装，或完整解压 `AW-PMIC-Workbench-1.0-Portable-<tag>.zip` 后双击 `PMIC辅助工作台.exe`。两版均内置 Windows x64 原生程序和 `runtime\python.exe`，无需另装 Python，包内没有 `.cmd` 启动脚本。工作台默认仅监听 `127.0.0.1:18746`，用 Windows DPAPI 加密保存本机凭据。不能用 `.exe` 或 `runtime\` 在 Linux 上启动工作台服务。`生成PMIC包.py` 只生成脚本试用包，运行它需要自备 Python。

**安装 AI 技能**　双击 `安装AI技能.exe`，或从托盘右键菜单打开「AI 技能安装与状态管理」。安装器在发行包根目录运行时默认选择已存在的 Codex、Claude Code、Gemini / Antigravity 客户端，未发现客户端时安装到 `~/.codex/skills`。每处只管理 `pmic-workbench` 子目录。

项目专用副本用 `--workspace D:\PMIC_Design_Project` 指向发行包外的工程根目录，安装器自动追加 `.agents\skills\pmic-workbench`。自选技能根目录改用 `--target`。目标不能与应用目录重叠，也不能覆盖未由安装器管理的同名非空目录。支持 OneDrive 同步目录（`IO_REPARSE_TAG_CLOUD*`），拒绝符号链接、目录联接（junction）和其他未获支持的重解析点。

从桌面应用目录调用 `runtime\python.exe 安装AI技能.py --install --workspace D:\PMIC_Design_Project`。可追加 `--dry-run` 预演。默认安装不会在当前工程新建 `.agents`。若当前工程已有本安装器管理的技能副本，默认安装会一并更新它。

### 在 Linux EDA 服务器上使用导出工具和技能

只读定位库无需上传文件，服务器也无需部署工作台主服务。转换和技能安装脚本仅需 Python 3.9+ 标准库，无第三方依赖。需要导出或安装技能时，在 Windows 安装目录或解压后的便携包根目录执行以下命令，`eda_server` 代表获授权的 SSH 主机。

```powershell
ssh eda_server "mkdir -p ~/aw-pmic-tools"
scp -r EDA导出工具 安装AI技能.py ai-skills eda_server:~/aw-pmic-tools/
```

若便携 ZIP 已在 Linux，只提取包内 `AW-PMIC-Workbench-1.0/` 下的 `EDA导出工具/`、`安装AI技能.py` 和 `ai-skills/` 到 `~/aw-pmic-tools/`。三项须同级，安装器会从两个目录读取脚本、模板和技能说明。

- 经授权为服务器侧 Codex 或 Claude Code 安装 `pmic-workbench` 时，在 Linux 执行 `python3 ~/aw-pmic-tools/安装AI技能.py --install`。
- 需要审阅几何或波形时，在 Linux 用 `EDA导出工具/` 导出新的 Virtuoso 几何 JSON 或 Spectre 波形 CSV，取回 Windows 后导入「图纸与验证」。
