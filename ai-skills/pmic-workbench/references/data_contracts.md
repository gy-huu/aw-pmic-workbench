# AW PMIC辅助工作台 V1.0 · 数据契约

## 调用和定位

Windows 桌面发行版按构建标签 `<tag>` 命名。运行 `AW-PMIC-Workbench-1.0-Setup-<tag>.exe` 安装，或完整解压 `AW-PMIC-Workbench-1.0-Portable-<tag>.zip` 后双击 `PMIC辅助工作台.exe`。两版均自带 `runtime\python.exe`，无需另装 Python，包内没有 `.cmd` 启动脚本。`生成PMIC包.py` 只生成脚本试用包，运行它需要自备 Python。

**外部 AI 助手调用工作台技能**　双击 `安装AI技能.exe`，或从托盘右键菜单打开「AI 技能安装与状态管理」。安装器在发行包根目录运行时默认选择已存在的 Codex、Claude Code、Gemini / Antigravity 客户端，未发现客户端时安装到 `~/.codex/skills`。每处只管理 `pmic-workbench` 子目录。

项目专用副本用 `--workspace D:\PMIC_Design_Project` 指向发行包外的工程根目录，安装器自动追加 `.agents\skills\pmic-workbench`。自选技能根目录改用 `--target`。目标不能与应用目录重叠，也不能覆盖未由安装器管理的同名非空目录。支持 OneDrive 同步目录（`IO_REPARSE_TAG_CLOUD*`），拒绝符号链接、目录联接（junction）和其他未获支持的重解析点。

从桌面应用目录调用 `runtime\python.exe 安装AI技能.py --install --workspace D:\PMIC_Design_Project`。可追加 `--dry-run` 预演。

在独立输出目录运行，示例中的 `$SKILL` 为已安装技能根目录。源文件只读，目标名须未使用。原始波形、目录、工艺文件与旁路仅限本机。不要将原件路径写入图层、标签、正文或共享需求。本机路径只填在「本机原始文件位置」的 `localSource` 标注区。验证记录 `checks` 仅写脱敏工况与验证读数。

```sh
python3 "$SKILL/scripts/virtuoso_to_aw.py" --from-netlist buck.scs --subckt buck --out review.json
python3 "$SKILL/scripts/virtuoso_to_aw.py" --in-json raw.json --layers M1,M2 --out geometry.json --strip-source-meta
python3 "$SKILL/scripts/spectre_to_aw_csv.py" --input tran.tran.tran --signals VOUT,VIN --output wave.csv --time-unit us --write-source-meta
```

在已配置工艺与库映射的 UTF-8 Cadence 环境，加载 `scripts/virtuoso_export.il` 后调用 `awExportDesign("demo" "buck" "raw.json")`。仅需原理图用 `awExportSchematic("demo" "buck" "schematic" "raw.json")`。未跑 Cadence 时标明未验证。网表图只有连接语义，不能据此测量版图。示例文件在 `templates/原理图与版图标准模板.geometry.json` 与 `templates/仿真波形标准模板.csv`。

图形 CIW 中加载脚本前确保未设置 `AW_BATCH=1`，再手动调用 `awExportSchematic(...)` 或 `awExportLayout(...)`。只在独立批进程中设置 `AW_BATCH=1`，以便导出后退出。Spectre 参数名区分大小写，未识别的外部单元用 P1、P2 等标注端序，须回原件核对。

几何顶层可带 `sourceMeta` 或 `localSource`，服务端剥离后单独保存在本机。本机标注的同名字段优先取 `localSource`，再取 `sourceMeta`。七个字段禁止所有 Unicode `Cc` 控制字符，包括换行和制表符。七项均为可选纯文本，去首尾空白。`libCellView`、`geometryFile`、`simCondition`、`waveFile` 各 240 字，`designPath`、`wavePath` 各 512 字，`verifyHint` 500 字。`--strip-source-meta` 生成 `<out.json>.source.json`。波形旁路 `<out.csv>.source.json` 另存原文件完整 `sha256` 和 `series`，不要将扩展字段写入七项定位。对网表、导出件分别记录 SHA-256，路径和短摘要不能证明原件真实性。

候选 `stage`、沙盒 `stageSandbox` 用 `proposal.localSource`，`saveSandbox` 用 `sketch.localSource`。附件未变且未传定位信息时才继承原标注。显式传入的字典全量替换，`{}` 清空。替换或移除图纸、波形附件时，清除对应的旧路径，将各验证行 `checks[].status` 重置为 `unverified`，按新材料重新核验。

修订已有稿件时，在 `proposal` 或 `sketch` 内传 `expectedLocalSource` 做乐观并发校验，值为打开原稿时的完整标注快照（无标注用 `{}`）。另用 `localSource` 提交新标注。单独补标的 `updateLocalSource` 要求 `localSource` 为字典，建议同传 `expectedLocalSource`。遇到并发冲突，先重读当前版本并核实差异。

## PMIC 专用状态与动作

下列扩展仅适用于 PMIC V1.0，Core 1.3 不提供。读取 `GET /api/core?read=state` 后，按项目核对字段。写入或查询动作通过 `POST /api/core` 的 `action` 选择。

| 状态字段 | 含义与相关动作 |
|---|---|
| `cadenceEnv` | 本机环境和最近检查结果。用 `testCadenceEnv` 测试、`saveCadenceEnv` 保存、`scanCadenceProject` 只读扫描。 |
| `projectCadence` | 当前项目绑定的库、单元、预设等。用 `quickCutInProject` 新建项目或 `bindProjectCadence` 接入已有项目。扫描返回整数 `envGeneration` 时原样传回，冲突后重扫。 |
| `pdkRegistry` | 仅存本机的全局工艺及参考库台账，含 `pdkProfiles` 和 `referenceLibs`。 |
| `projectProfile` | 项目选用的 `targetPdk`、`references` 版次快照、`materializedCards` 槽位映射及已接受的库指纹。 |
| `cadenceWatch` | `checkCadenceUpdates` 的最近观测，核对环境、状态和变更清单后再同步。 |
| `assistantHistory` | 当前项目的对话记录。`askAssistant` 提问，`clearAssistant` 仅清空当前项目的对话。 |
| `assistantModel` | 本次咨询路由解析出的模型标签，无可用标签时为空字符串。 |
| `crossProjectRuns` | 跨项目作业摘要，按 `projectId`、`runId` 查回原作业。 |

环境、绑定和对话仅存本机 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\pmic_assistant\`，不经内网同步。`archiveAndDeleteProject` 会清理该项目的绑定和对话记录。

按 `Alt+A` 打开左下角「芯助」，在「进度」查看跨项目未读收件箱。「对话」查询进度或现行规格时即时返回 `source="local"`，不调用模型。工程咨询走 `assistantModel`，预算 95 秒。「直派局部专项」启动后台 `analysis` 作业。「记入随手记草稿」仅保存待核笔记。「＋ 存为待核经验卡」只生成 `origin="worker"` 的项目 `draft`。芯助咨询中，每次发送本人知识 `M###` 都须手动勾选并绑定当前版次，卡片内容不进入多轮提示历史。保存回复和随手记走 `capture`，直派作业走 `dispatch`。

### 🧬 工艺库（PDK）与参考设计库

「知识库」的「🧬 工艺库与参考设计库」管理本机跨项目台账 `pdk_registry.json`。`saveRegistryEntry` 按 `entryType` 处理下列输入。

- `pdk` 在 `entry` 中显式填写 `code`、`visibility`、`rules[]`（≤ 8 条，稳定且唯一的 `slotKey`、`title`、`body`）和 `devices[]`（≤ 40 项，含 `alias/category/voltageDomain/maxRatings/dcChar/acChar/onResistance/switching/sizingNote/sourceRef`）。按 NDA 选择 `local_only`，只有取得外发授权才用 `model_allowed`。
- `ref` 登记 `name/pdkCode/lib/topCell` 与 `cells[]`（`name/views/isTestbench`）。本机路径和环境标识不可外发。
- `export` 仅取返回的脱敏 JSON `bundle`（`schema="aw.pmic.pdk_bundle.v1"`），排除参考库、文档路径、已归档和仅本机的工艺。复查自由文本后再交换。`import` 传 `bundle`，按代号合并，保留本机路径及已有 `local_only` 限制。

**器件 DC/AC 特征与选型表**　`pdkRegistry.pdkProfiles[].devices[]` 每项含 10 个单行字符串字段。服务端每字段上限 800 字，前端表单每格上限 240 字。

导入旧版 8 字段 `aw.pmic.pdk_bundle.v1` 时，缺少的 `dcChar`、`acChar` 默认补为 `""`。合并同代号工艺时，仅对省略的键尝试保留本机已有值。先按 `alias + voltageDomain` 不区分大小写唯一匹配。仅当新旧一方未填电压域且原表中 `alias` 唯一时，才可只按别名匹配。两边电压域均非空且不同，或匹配不唯一时，缺失项留空。显式传入 `""` 会清空对应字段，空值不能当作零。

- 在 PDK 层按器件、沟道长度和偏置记录单器件的简要 DC/AC 特征。`sourceRef` 注明来源编号、模型版本、工艺角、温度和偏置条件，数值带单位。
- `dcChar`（简要直流特征）记录 MOS、LDMOS 的 `Vth`、`μCox` 或各 `gm/Id` 档位下的 `Vdsat`、`Id/W`、`gm·ro`。BJT 记录 `VBE` 与温漂。
- `acChar`（简要交流与失配）记录 `fT`、`Cgg/W`、`Cgd/W` 与失配系数 `AVT`。
- `onResistance` 记录导通电阻或电阻的 `Rsh/TC`（方块阻值与温度系数）。`switching` 记录开关特性或电容的 `Carea`（单位面积电容）和底板寄生。

**本机批量填入 `devices[]`**　展开「从单管 DC/AC 扫描表」，批量粘贴 CSV、TSV 或 Markdown 表格。首行须含一列 `alias`（器件别名），CSV 中含逗号的单元格用双引号括起。点「解析并追加到器件表」仅在本机解析，不调用模型。每次最多 120,000 字，超限整批不追加。

单独的 `dcChar` 或 `acChar` 列直接填入原值。`gm/Id`、`Id/W`、`Vth`、`fT`、`Cgg/W`、`Cgd/W`、`Rsh`、`Carea` 等测量列按表头顺序合并到对应字段，即使只有一列也保留 `列名=值`，如 `gm/Id=12 V^-1`。值中已有 `=` 时不重复加列名。

解析时跳过空行和缺少别名的行，将格内换行与连续空白合并为一个空格。合并后每格最多 240 字，连同已有器件最多 40 行。系统列出已忽略的未识别列，提示字段截断和未追加行数。核对工况和单位后点「保存档案」。

**尺寸推导**　先按上下游场景耦合关系，结合上游驱动能力、下游扇出与寄生，框定负载与瞬态区间。参照目标 PDK 器件的简要 DC/AC 特征，用 `gm/Id` 设计法或适用的传统 `μCox` 平方律正向推导工作点，再映射到几何初值。严禁用大范围盲目扫参代替机理设计。

缺少目标 PDK 器件表征时，M1/M2 可暂用同节点基准参数，须标明来源、工况和假设，并在挂账清单中列出目标 PDK 校准项。M3/M4 仍未校准的器件表征缺口须标为逾期。M4 缺少真实目标 PDK 表征或 PEX 后仿证据时不得签核。

**分步补齐项目档案**　顶栏 `#profileChip` 独立于目标编辑器。以 `projectId`、`targetPdkId` 和 `referenceLibIds`（≤ 4 个）调用 `previewProjectProfile`，核对 `cardPlan` 和 `budgetImpact`。由有权限的工程师确认后，以相同选择和唯一 `requestId` 调用 `applyProjectProfile`。档案或卡片有变时重新预览。

按槽位核对 `appliedCards` 和 `projectProfile.materializedCards`。每个 `pdk_rule:<slotKey>` 生成一张规格基线规则卡，非空器件表汇总为一张 `pdk_devices` 经验卡（`[<code>] 核心器件 DC/AC 特征与降额选型表`），每个 `ref_lib:<id>` 生成一张「参考设计清单」笔记。确认后为现行项目卡，清单不计模块进度，禁止 `convertKnowledgeCard(targetLibrary="personal")`。同版同内容重复应用不增卡，升版按差异更新。已撤回槽位需新建卡，共享卡改为仅本机时先撤回旧卡，再以新编号保存本机卡。

应用项目档案后，`pdk_devices` 在 3,600 字的必带卡预算内只收录完整器件行，超出时在卡尾注明省略行数。目标 PDK 为 `model_allowed` 时，各派工岗位自动带入该卡。芯助模型咨询（`askAssistant`）与任务规划（`planTask`）也优先自动带入，摘要预算分别为 1,800 字和 600 字。`local_only` 卡仅留本机。

在 `#memPdkFilters` 按 `PDK:<code>` 筛选。派工自动剔除 `local_only` 卡，计算必带预算时跳过这些卡。显式要求外发受限卡会被拦截。仅在展示或组包时标明「跨工艺参考」，不改正文或 `card_digest`。跨工艺须重算尺寸与耐压裕量。

### ⚡ 已有项目切入与接手

在「⚡ 已有项目切入与接手」中可通过 SSH（`BatchMode=yes`，兼容 `bash` 和 `tcsh`，密码不落盘）或本地目录接入。只读扫描 `cds.lib` 或 `lib.defs`，按 `cutInKind` 选择流程。连接检查只确认环境与工具可用性，OA 几何与仿真波形仍须另行导出。

- `partial`（默认）指定单个单元。预设包括电路 `circuit`、版图 `layout`、波形 `waveform` 和仅建项目 `shell_only`。专项派工使用 `deliveryTarget="analysis"`，仅建项目时不派工。
- `takeover` 整库接手。指定 `topCell`，可提供前仿网表路径 `netlistPath` 或同时传入 `netlistContent` 和 `netlistFilename`。先索引子电路，再沿 Spectre `I*` 或 CDL `X* / Master` 调用解析层次。按 `hierarchy.projectedBlocks`（最多 24 个）和 `hierarchy.projectedFlows` 建立新项目架构 V1。共网方向、循环截断和未解析单元待核。仅有清单时排除测试台，不推断连线。拒绝 `.dspf`、`.spf` 等寄生网表。
- `reference` 登记并挂载参考库，核对 `referenceLibId` 和来源工艺。可用 `presetSpec` 进入 L1 跨代架构规划。工作包含「参考设计清单」时，复核「参考设计模块复用与改造矩阵」中各模块的直接复用、跨工艺器件映射重算、拓扑重构或全新设计依据及验证点。

**整库清单**　接手或登记参考库时，调用 `scanCadenceProject` 并传 `fullInventory=true`，按单元和视图核对就绪情况（最多 1000 个单元）。翻页沿用首批的 `snapshotId`，用 `offset` 和 `limit` 续读。环境切换或快照失效后重新扫描。仅用所选库的完整清单建立基线，保留 `libraryFingerprint` 和 `cellDigests`。

**Cadence 变更检测**　「检测库变更」调用 `checkCadenceUpdates`，按 `projectId` 只读比较 OA 视图文件名、大小及修改时间，无需加 OA 锁，忽略 `.cdslck`。从 `cadenceWatch` 核对 `addedCells/removedCells/modifiedCells`。仅在受控本地根目录或本地工程目录内检查图纸和沙盒 `localSource.designPath`、`wavePath` 文件是否晚于导入记录，见 `changedLocalFiles`。

SSH 主机或本地根目录与档案的 `environmentIdentity` 不符时返回 `env_mismatch`，先核对绑定再重扫。扫描不完整时状态为 `unknown`，不能据此判定单元被删除。仅工程师确认后用 `applyProjectProfile` 传 `acceptObservedScan=true` 接受观测指纹。同步不写回 OA，`clean` 不代表几何或波形已重新验证。

## 图纸与波形

```json
{"schema":"aw.design.geometry.v1","schematic":{"unit":"drawing","bbox":[0,0,12,6],"instances":[{"id":"R1","name":"R1","bbox":[2,1,10,5],"params":{"r":"10k"},"pins":[{"name":"P","x":2,"y":3,"net":"VIN"},{"name":"N","x":10,"y":3,"net":"OUT"}]}],"terminals":[{"name":"VIN","net":"VIN","dir":"input","pins":1}],"shapes":[{"id":"L1","type":"line","points":[[0,3],[2,3]],"net":"VIN","layer":"wire","purpose":"drawing"}]}}
```

`schematic`、`layout` 可单独或共同提供。也允许只提交含有效 `wave` 摘要（`aw.core.wave.v1`）的审阅材料，无需图元或实例。几何 JSON 最大嵌套深度为 24 层（根为 0），总节点数不超过 600,000。顶层坐标 Y 轴向上，绝对值 ≤ 1e12，视图 `bbox` 为 [左,下,右,上] 且有正面积。实例有 `bbox`，参数是对象，引脚 x/y 同时提供或同时留空。用稳定唯一 id。rect/ellipse 用 bbox，line/path 至少两点、polygon 至少三点，label 用 at 和 text。两视图含实例嵌套图形与实例合计 ≤ 30,000。UTF-8 几何含波形摘要 ≤ 8 MiB，完整随单示意稿 ≤ 4 MiB。

```csv
time [us],VIN [V],VOUT [V],ILOAD [mA]
0,5,0,0
1,5,1.2,20
```

UTF-8 CSV ≤ 8 MiB，2 至 100,000 行样本，时间严格递增，单位 s、ms、us、µs 或 ns。1 至 8 个名称唯一的有限数值通道，禁止公式。`--tstart`、`--tstop` 和摘要 `atMin/atMax` 用秒。原始多列 X/Y 只在共同区间线性插值。每组 X 轴都须明确为时间轴并标注时间单位。`--dialect auto` 采用 Spectre 倍率（`1M` 为一百万，`1m` 为千分之一），SPICE 表请指定 `--dialect spice`。`spectre_to_aw_csv.py` 遇到重复时间戳会告警并保留最后值。网页直接上传 CSV 时严格拒绝重复时间戳。核对截窗后每通道极值时刻，回原始 PSF 验证脉宽与相序。界面摘要至多 600 点。

PSF ASCII 时间轴按 `SWEEP` 引用的 `TYPE` 单位缩放。若两处时间单位冲突，或 ViVA 注释与显式列头的通道名、量纲或倍率矛盾，转换会中止。请核对原始导出设置。

## 6+1 工作区与数据归属

| 工作区 | 核对对象与操作 |
|---|---|
| 主控台 | 顶部全链路进度条 `目标 R* · 项目架构 V* · 现行规格 · 图纸基线 · AI 作业 · 模块经验` 对应当前版本与数量。结合统一待办收件箱和最近工程变更定位原件。 |
| 目标与规格 | 集中管理项目目标、规格书提炼、硬边界规则、定量电气规格和立项待拍板疑问。底部「项目管理与结项归档…」是结项入口。 |
| 项目架构 | 对照版本化系统架构 Markdown 与一张三列交互式 SVG 中的典型应用原理图和芯片内部模块框图。目标或规格升版后可用「依据有更新 · 带入新版规格局部刷新架构」，原版保留。点击 SVG 模块或章节标题可「按此模块边界发起子模块设计」，也可选段提炼小型知识卡。 |
| 图纸与验证 | 工作台内支持「专注宽屏」和页内对照。批准或退回不自动生成决定卡，可显式「提炼为模块经验卡」或「发起架构修订」。本机跨模块沙盒可「以此沙盒稿起草工程候选版」或「发送沙盒示意稿与协同需求」。两种操作都要核对来源版本和职责域。 |
| AI 作业 | 左侧可点「＋ 新建 AI 作业」，或按「进行中」「待你裁决」「历史作业」查找。右侧全宽主画布支持左、下、右三向停靠的伴随式追问与退回，以及从单步提炼小型知识卡。 |
| 知识库 | 通过顶部「本项目模块经验」「本人跨项目知识」「历史结项存档」定位来源。前两个分区与「目标与规格」一样，采用全宽双列可折叠卡片，点卡头展开或收起。无活跃项目也可从首屏进入知识存档，回放封存的项目架构全文和 SVG 拓扑。 |
| 团队协同 | 个人项目默认隐藏此侧栏项。顶栏「个人项目 · 邀请同事」启用内网协同后显示。 |

### PMIC 双栏研发主控台

左栏「芯片模块覆盖地图」区分待设计、设计中、已交付、验证中、已接收和需复查，点待设计模块可一键发起子模块设计。「已完成研发脉络」按轮次列出里程碑。右栏头部保留「依据与变更影响」追溯入口与「＋ 发起 AI 设计 / 复核」，内部「待你处理」汇总待办，「建议下一步推进」提供接力卡。工程师核对模块边界与沿用依据后，按下文选择派工方式。

`GET /api/core?read=state` 仅在 PMIC 模式增加以下摘要，Core 1.3 和历史架构行保持原有字段。

- 有架构时，`state.architectures[0].blocks` 仅列片内模块（`id/name/group/summary/signals`，摘要最多 160 字、信号最多 8 个）。列表非空时 `blockCount` 为列表长度。`flows` 含 `from/to/label/kind`，标签最多 80 字。`openRisks` 从前 4 项取非空安全文本，每项最多 220 字。
- `state.runs[*].milestoneTitle` 最多 56 字，`conclusionBrief` 最多 140 字，`nextStep` 最多 120 字。末步尚未交付时，取最近有结果的上游步骤。下一步优先读结构化建议。`producedCardCount` 是本轮各步产出的未撤回项目卡总数，含待核草稿。

摘要可能因隐私过滤而省略或改用通用标题。风险列表为空不能证明风险已排除，进度标记和项目卡数量均不能代替工程签核。

### 工作包预览与派工

从「主控台」点「＋ 发起 AI 设计 / 复核」，在「AI 作业」核对设计或调研的 `spec.deliveryTarget`。

| 值 | 产出 | 复核点 |
|---|---|---|
| `architecture` | 写入项目架构 | 核对架构 V 版对应的目标 R 版、引用、拓扑和未决风险。 |
| `cards` | 沉淀模块经验卡 | 知识岗提炼小型知识卡，进入本项目待核区。 |
| `analysis` | 专项分析 · 不自动建卡 | 交付执行与独立复核报告，不自动写入架构。后续可显式收录或选段提炼。 |

**本人跨项目知识（M001 等）** 仅存本机，可供本机所有项目检索。「本机分析分类与查重校验」查重完全离线，不参加内网团队协同同步或云端知识审核。新建独立作业时，`M###` 默认不自动带入。首次选入或跨项目使用时，工程师须先选「手动随包带入」，所选卡片才会随工作包发送给所选 AI 模型。在已生效且未过期的本人卡上点「用于新任务」，会预选该卡并绑定当前版次。

同项目跨轮接力自动沿用上轮已选、仍生效且版次未变的本人卡，换版后需重新确认。

PMIC 模式下，M 卡的 `auto` 不参与关键词自动召回，直接写 `M001` 也不构成授权。`spec.include` 存已选或沿用卡片的真实 ID。`spec.includeRevs` 按本人卡 ID 记录对应的整数版次，接力时用上轮步骤的 `coreRefs` 对照当前卡片。`spec.exclude` 对应「本轮排除」。这些选择不改变原卡归属。

**派工请求**　工程师可点「⚡ 直接派工」，或点「预览工作包」逐岗核对模型、卡片与技能后再点「确认派工」。开放本地只读目录（`spec.systemRoots`）时，系统会自动弹出派工预览，须核对目录范围后再确认。两种方式都先调用 `preview`，再用同一 `spec` 和返回的 `digest` 调用 `dispatch`。材料变化后重新预览。直派回执丢失时，原表单内容和预览指纹均未变的重试沿用原 `requestId`。

**裁决与反例**　在「待你裁决」打开「本轮重点与裁决台」。工程师放行或打回时，`resolveRunDecision` 传入 `runId` 和 `expectedStepRevs`，后者按所有步骤的 `id` 记录各自的 `rev`。版次冲突时重新读取并核对交付。在「L3 多方案裁决」点「🛡 沉淀淘汰方案为反例卡」会调用 `capture`，将项目反例卡（`kind="counterexample"`）先保存为待核草稿（`state="draft"`）。工程师核实启用后，反例卡才参与后续同模块任务的自动召回。

选段提炼用 `distillArchitectureCards`，带 `projectId`、`requestId`、`text`（去首尾空白后 20～16,000 字）和可选 `sourceLabel`（≤ 160 字）。从架构选段带 `rev`，从作业单步选段带 `jobId`。只提交允许外发的片段，结果为待核草稿。

### 项目架构的四阶段闭环

1. **🧭 多架构路线比选**　`arch_route_eval` 预设复用 `taskTier="subblock_opt"` 的比选流程，默认 `deliveryTarget="analysis"`，3 个 `architect` 子任务在相同工况下量化瞬态、功耗和外围折中。候选均为架构师时显示「L1 架构路线比选裁决」。由工程师选定主路线，点「🏛 按选定路线展开全芯片架构拆分」预填下一轮，原分析作业保留。
2. **🏛 L1 系统拆解（Top-Down）**　`system_4mod` 默认 `taskTier="system"`、`deliveryTarget="architecture"`，四大物理域分两梯队，同梯队并行。第一梯队由 `architect` 确定功率与驱动级，`rd_budget` 确定基准偏置与片内供电，分配四本全局总账（静态电流 Iq、精度、带宽与延迟、功率损耗）。第二梯队由 `architect` 基于首梯队参数设计控制级与环路调制，交付 Spectre `Verilog-A` 闭环模型，`rd_interface` 设计保护监测与时序状态机，汇总《个体模块设计任务书》。应用预设时，仅按当前任务文本识别多轨、电源树、PMBus 等关键词，命中时自动增派第 5 路 `rd_interface` 承担多轨序列仲裁与数字接口。总架构师 `tech_challenge` 签核跨域调配后的净总账。超限时按依赖反向级联重算，先修订上游参数，再重算下游。L1 不计算小信号管 `W/L`。
3. **🧩 L2/L3 个体模块按序攻关**　按 `phase`（P1 → P2 → P3）排序，将 `targets` 和 `interface` 带入 L2（`module`，默认 `cards`）。参照目标 PDK 的 DC/AC 特征，用 `gm/Id` 或适用的 `μCox` 平方律推导单个模块的工作点与尺寸，用 L3（`subblock_opt`，默认 `analysis`）量化局部方案差异。`module_3sub` 预设 4 项。电路第一梯队 2 条 `design` 基础支路，第二梯队 1 条 `design` 耦合支路与 1 个专员核查岗。基准偏置和通用模拟配 `rd_floorplan`，功率驱动配 `rd_interconnect`，调制采样配 `rd_budget`，保护时序和数字接口配 `rd_interface`。版图先由两个 `layout` 支路并行设计，再由 `rd_floorplan`、`rd_interconnect` 并行核查。
4. **🔄 已完成模块反哺校准顶层架构（Bottom-Up）**　「🔄 模块实算反哺架构」按架构 V 版汇集 `designed`、`verified`、`accepted` 模块的交付线索，预填 `system` 任务。回查原作业、图纸、沙盒和生效项目卡，比较同工况实算值与原配额。反哺固定 3 项。第一梯队由 `architect` 回代模型，`rd_budget` 重调平四本总账。第二梯队由 `rd_interface` 刷新关联模块的配额与端口边界，保留未完成模块的假设，交付新版架构。`verified` 表示模块已有审阅图纸或验证沙盒记录在库。

#### 三层任务拆解与多方案比选

- `flow="design"` 的 `spec.subtasks[]` 和 `spec.steps[]` 执行步（`phase="work"`）用整数 `wave` 表示梯队。第一梯队省略该键。仅当存在第一梯队执行步时，第二梯队才写 `wave=2`。全选第 2 梯队、`taskTier="subblock_opt"` 或非设计流程均省略该键。预览用 `wave`，队列用 `coreWave`。
- 第一梯队依赖先导步，第二梯队依赖先导步及全部第一梯队执行步。独立复核和汇总分别等待各自之前的所有步骤。模块批次 `aw-topology.blocks[].phase`（P1～P3）与作业内的执行梯队分别记录。
- 从 L2 执行步点「🏆 下钻 L3 多方案竞标」，或在关联卡点旁点「🏆 下钻 L3 竞标破局」，预填 `taskTier="subblock_opt"`、`deliveryTarget="analysis"`，沿用有效的 `sourceArchRev`、`sourceBlockId` 和可复用依据。正文带入源作业、节点契约、支路结论和可选卡点。`layout`、`rd_floorplan`、`rd_interconnect` 支路预填 3 个 `layout` 方案，其余支路预填 3 个 `design` 方案。工程师核对后派工。

#### 片内模块任务书字段

`aw-topology.blocks[]` 在原有 `id`、`name`、`group`、`summary`、`signals` 之外支持以下可选字段。只保留非空值，旧版缺省时不补空键，缺失的配额和接口须另行核对。

| 字段 | 约束 | 含义与示例 |
|---|---|---|
| `phase` | `P1`、`P2`、`P3` | P1 基准、偏置与功率级，P2 控制与调制环路，P3 保护监测与时序。输入 `p1`、`1`、`第一批`、`阶段1` 均归为 `P1`，其他两批同理。 |
| `targets` | 单行字符串，最多 240 字 | 定量指标与配额，例如 `Iq≤3.5 μA，GBW≥6 MHz`。 |
| `interface` | 单行字符串，最多 240 字 | 上下游电平、阻抗与扇出边界，例如 `VFB/VREF=0.6 V，COMP 驱动 PWM 比较器，Cin≤80 fF`。 |

### 架构拓扑与版本

- TI 数据手册风格的三列 SVG 依次显示输入电路、片内模块及信号流、输出电路。`aw-topology.blocks` 仅列片内模块。外接电感、电容、反馈分压和负载写入 `application` 对应字段或正文。Buck 从 SW/LX 经电感输出，LDO 从输出引脚直接接输出电容和负载。
- 在「精简主干（默认）」和「全部连线」之间切换。「⇢ 广播×N」和「⇠ 汇总×N」表示收起的多路输出和输入。点击模块聚焦相关连线，再点同一模块取消。
- 在「历史作业」打开已过期的 `stale` 交付，在「待你裁决」打开待复核的 `review` 交付。工程师从最后一步底部操作栏选择「先存入项目架构（标为待按新版复查）」或「存入项目架构（保留待验证风险）」。`publishRunArchitecture` 传 `projectId`、`runId` 和 `requestId`。待验证稿（`needs_verify`）保留原目标版次、引用与风险，按最新依据复核。存在未决取舍时核对 `needs_decision`。
- 人工修订 `saveArchitecture` 时用 `baseRev` 指明编辑基于的架构 V 版整数，保留该版的目标版本、引用和未决风险。版本发生冲突时重读比对。

### 全局模型技能库 · AI 员工可调用

工作台内部 AI 员工调用全局模型技能库。由工程师从「设置 · 主题与模型路由」或「AI 作业」「知识库」里的「模型技能库」打开。全局数据保存在本机 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\skills`，包括 `registry.json`、`<id>/SKILL.md` 与 `<id>/references/`。单项目结项后仍保留。外部客户端的安装和库内启用分别管理。

原生技能和手动导入的技能默认启用，未指定岗位时适用于所有 AI 员工。外部资料库用 AI 自动识别与归纳生成 SKILL.md 时，技能默认禁用（待审阅启用）。同批含归纳技能时，「导入后立即启用」默认不勾选。工程师核对正文、引用、岗位、同名版本和外发授权后再启用。

全局技能操作不传 `projectId`，操作对象使用技能 `id`。新建或导入时，名称最长 64 字，说明最长 600 字，正文最长 48,000 字，完整 Markdown 最长 50,000 字。上传文件和 ZIP 解压后总量均不超过 2 MiB。包根或单层目录下放一份 `SKILL.md`，同级 `references/` 直接存放最多 16 份参考文档，合计不超过 64,000 字。

| 入口或操作 | 数据契约 |
|---|---|
| 查看技能 | `GET /api/core?read=state` 的 `skills` 列出 `id`、`name`、`description`、`enabled`、`roles`、`rev`、`chars`、`refFiles`、`updatedAt`、`origin`。用 `read=skill&id=<id>` 查看 `markdown`、`body` 和 `references` 路径与字数。 |
| 上传原生技能 | `POST /api/core` 的 `importSkill` 用 `fileName` 和 `contentBase64` 上传 `SKILL.md` 或 `.zip` 技能包。解析 YAML Frontmatter 的 `name`、`description`、可选 `roles`、正文及包内 `references/` 参考文档（`.md`、`.txt`、`.json`）。导入按规范化名称更新，先核对同名技能。 |
| 一键扫描并接入 | `read=localSkills` 只读扫描 `~/.codex/skills`、`~/.claude/skills`、`~/.gemini/skills`、`~/.agents/skills`，跳过 `pmic-workbench` 和不支持的链接。用所选条目返回的 `key` 做 `importLocalSkill`，不要传本机绝对路径。 |
| 管理岗位范围 | `saveSkill` 保存内容和岗位，`roles=[]` 表示所有岗位。`toggleSkill` 用 `enabled` 开关，`deleteSkill` 删除技能。三项操作涉及已有技能时都传 `id` 和 `expectedRev`，后者取读取时的整数 `rev`。若冲突，先刷新核对。全局变更会影响其他项目，执行前须有相应授权。 |

1. **派工前**　确认正文与参考文档允许发给模型。非 `distill` 步骤只列出已启用、岗位匹配且本轮未排除的技能。预览 `availableSkills` 对应「可用全局技能」，派工时 `coreSkills` 固定这些技能的标识、名称、版次、说明和参考文件清单。
2. **单轮设置**　「本轮预载技能全文」对应 `spec.preloadSkills`（最多 8 个技能 ID）。预览 `preloadedSkills` 对应「预载全局技能」，每岗按请求顺序预载正文，合计最多 12,000 字符，超出部分截断或省略。「本轮禁用」对应 `spec.excludeSkills`（最多 64 个技能 ID）。两项都不改全局开关。
3. **步骤轨迹**　有可用技能且工具额度允许时，AI 员工可通过原生 `use_skill` 按需读取。`skill_name` 填完整名称，`skill_ref` 留空读正文，或填清单中的参考文件路径。若派工后该技能已换版、停用或删除，调用不会自动切换到新版。审计每个 `action="use_skill"` 的 `agentStep`，核对 `step`、`skill`、`skillRev`、`skillRef`、`chars`。预载与实际调用分别查证，禁止执行包内脚本。

## 立项和文档提炼

`ingestDocument` 使用 `fileName`、`contentBase64` 和 `mode`（`project_spec`、`task_spec` 或 `cards_only`）。文件名用于本机溯源，不作为提炼提示字段发给模型。上传前检查选段中的敏感信息。

先确认外发授权。工作台在本机清理 PDF 页眉页脚、筛选规格章节，向模型提供定位符与最多 240 个选段，正文合计不超过 18,000 字符。`ingestReady` 为真且 `ingestModel` 非空时才显示提炼模型。进度提示不能证明模型已成功返回。

**模型选择**　架构师（`architect`）继承默认 Codex 路由时，工作台从本机 `~/.codex/models_cache.json` 依次查找 `gpt-6-luna` → `gpt-5.6-luna` → `gpt-6.2-sol`，选用首个可用模型，采用 `low` 推理强度和 `priority` 服务档位。显式指定的架构师模型和档位优先。未发现快速模型时沿用原路由。

**等待与回退**　规格书提炼的模型调用共用 95 秒预算，首次最多 48 秒。若首次失败、原路由模型不同且剩余至少 15 秒，才用原模型补试一次。模型不可用、材料涉及隐私、超时或校验未通过时，使用本机规则模板生成草稿。以回执 `source`、`engine` 为准，若有 `aiFallbackReason` 请一并查看。

**核对引用**　PDF 用 `[p.页码]` 回查。`.docx` 的自由文本可用 `[表N]` 指向有行证据的整张表。结构化 `loc` 只能逐字选自本次实际发送的定位符枚举，不加方括号。例如只发送了 `表1·行3`，正文可引用 `[表1]`，`loc` 必须填 `表1·行3`。整表引用不代表已读取所有行。

### 提炼字段与回执

模型输出经过校验和整理后才生成 API 回执。调用方按右列读取结果。

| 模型内部字段 | 上限 | `ingestDocument` 回执 |
|---|---:|---|
| `architectureSummary` | 360 字 | `goalDraft` 中的核心设计目标，提示词建议控制在 220 字内 |
| `hardBoundaries` | 9 条 | `constraints` 和 `rule` 候选 |
| `targetSpecs` | 11 项 | `metrics` 和 `target` 候选 |
| `openQuestions` | 4 条 | `checkNotes` 中的待拍板项和 `question` 候选 |
| `deliverables` | 8 项 | `deliverables`，单独列出 |

`candidateCards` 汇总硬边界、指标和待拍板问题，三组共 ≤ 24 张。`checkNotes` 还会列出解析警告和需要复核的工况。严禁将模型原始 JSON 当作入库请求。

### 当前目标与操作边界

**0 秒立项**　新建项目时上传规格书，提炼过程中可点「立即创建项目（后台自动导入规格）」。后台自动导入规格期间请保持工作台窗口开启。目标留空时先显示占位提示，工作包预览、派工和结项归档均被拦截。等后台填入目标，或由工程师在「修订项目目标」中核对并保存实际目标后再继续。导入的规格卡仍须逐张核实。

**当前目标**　目标摘要已去除旧版标题前缀与厂商料号。旧目标可一键精简为纯芯片核心指标。按原文记录 VIN/VOUT/IOUT、IQ/ISD、RDS(on)、拓扑、频率、精度和结温 TJ，功能与保护只列名称。把保护阈值与迟滞、负载条件和模式切换行为分别放在规格卡中，保留原文定位和工况。

**操作入口**　「目标与规格」顶部双栏显示「当前目标」与「规格基线概览」。下方平面索引卡分两列叠放，点卡头展开或收起，支持「展开全部」「叠放收起」，窗口宽度 ≤ 920px 时切换为单列。「撤回」「修订或采纳」「修订项目目标」按对象提供 IC 工程常用理由，一键填入后仍要核对依据。

## 知识草稿和转化

经用户选择后 `batchCaptureDrafts` 使用当前 `projectId`、唯一 `requestId` 及 1 至 24 项 `cards`。保留 `kind/title/body/scope/source/tags`，以 `[loc]` 和 SHA-256 前 12 位标源，强制 `state="draft"`、`refs=[]`、`shared=false`。每张规格卡最多 24 个标签，含「规格基线」。新证据经工程师核对才可启用。

PMIC 模式按归属、类型和标签分区。

- 「目标与规格」限当前项目的 `target`、`question`，以及带「规格基线」或「文档导入」标签的项目 `rule`、`note`。新增硬边界使用 `rule` 并保留「规格基线」。
- 「知识库」存可复用的 `lesson`、`counterexample`、`rule`、`decision`、`evidence`、`note`。项目通用规则和随手记不带上述两个标签。
- 本人跨项目知识（`library: "personal"`，M 卡）拒绝 `kind: "target"` 和 `kind: "question"`，包括新建、升版和转入。将可复用规则吸收到本人知识或转回项目时，转化编辑器移除「规格基线」和「文档导入」，保留其余标签。

项目 K 与本人 M 双向复制要重核工况。「一键直接存为待核草稿」按原卡生成不共享的 `draft`，不带原引用，记录来源编号与版次。PMIC 模式下，`convertKnowledgeCard` 在后端同一事务中通过 `strip_tags` 移除「规格基线」和「文档导入」并创建草稿。建议传入整数 `sourceRev` 核对原卡版次。

先用 `history` 读取源卡、再用 `capture` 保存副本的两步流程，仅用于将旧 M 卡的 `target` 或 `question` 转为 `note`，或保留转化编辑器中的手动修改。若两步之间有并发修订，须按来源编号和版次复查。

转化编辑器默认未勾选生效，直接保存为 `draft`。若生效选项锁定，先保存待核稿，再打开草稿核实。工程师核对并显式勾选生效时须通过冲突核查，提报团队知识提案须由负责人审批。

项目卡生效默认 `checkProjectConflict=true`，多路电源须在标题和适用范围标明电源轨、通道和工况。若仍报告冲突，只有工程师核对原件后才能勾选「我已核对两卡分属不同电源轨/通道或适用前提，确认并存生效」，说明并存理由。此时省略 `checkProjectConflict`，提交 `confirmConflict=true` 与非空 `reason`。两标志同时为真仍严格检查。AI 不得代签，未解决的矛盾保留待核。

## 批量分类与查重、一键批量采纳

仅限 PMIC 工作台 `POST /api/core`。工程师在「目标与规格」或「知识库」当前分区选择 1 至 24 张待核或需复查卡。两次请求都传 `projectId`、`pmicModule` 和 `library`（默认 `project`），卡片 ID 不得重复或跨分区。

| 页面或分区 | `pmicModule` | `library` |
|---|---|---|
| 目标与规格 | `specs` | `project` |
| 本项目模块经验 | `memory` | `project` |
| 本人跨项目知识 | `memory` | `personal` |

**只读分析**　`action="batchAnalyzeKnowledge"` 传 `cardIds` 数组。回执为 `{ok, source, engine, items}`，按请求顺序返回 `{id, code, rev, verdict, summary, suggestedKind, suggestedTags, questions, conflicts, combined, adoptable}`。本机逐项对照现行卡和同批先前通过的卡。仅 `clean` 可采纳。`merge` 须预览融合，`conflict` 须消解冲突，`needs_detail` 须补齐依据、处理重复或明确取舍。规格中的 `question` 先单卡修订为硬边界或定量指标。

本人跨项目知识批量查重 100% 在本机进行，零模型调用、零外发，回执为 `source="template"`、`engine="本机工程规则"`。项目卡可整批调用一次模型辅助分类，超时（45 秒）或校验失败时沿用本机结果。模型可提出补充问题，不能把本机判定的冲突、需补充或建议融合改为可采纳。

**仅由工程师采纳**　`action="batchAdoptCards"` 传 `requestId`（UUID）、可选 `reason` 和 `items` 数组。每项仅含真实 `id`、正整数 `rev` 及可选 `applySuggested`（布尔值，默认假）、`suggestedKind`、`suggestedTags`。核实后选择应用建议时才更改类型、合并标签。规格卡保留「规格基线」，知识库去除「规格基线」和「文档导入」。

协同项目须由负责人或架构席位批量采纳项目卡。服务端复核权限、版次、引用和同批冲突，任一失败整批回滚。成功回执为 `{ok, projectId, adoptedCount, adopted}`，每项 `{id, code, rev, kind, state, library}` 的 `state` 为 `active`。相同请求以原 UUID 重试可取回原回执，内容改变须用新 UUID。

## 复算与交接

交付正文至多一个下列代码块，数组 1 至 32 行，每行仅这五项。统一量纲再计算。容差是非负绝对值，支持十进制、科学计数、括号、四则和整数次幂（-24 至 24）。计算通过仅表示算术在容差内。

```aw-calc
[{"label":"理想占空比","expression":"1.2/5","claimed":"0.24","unit":"1","tolerance":"0"}]
```

只读检查 ZIP 路径、大小和 `SHA256SUMS.txt`，拒绝目录穿越、链接及重复成员。包括架构文件在内，逐项核对原始字节摘要。

| 包类型 | 清单和版本定位 | 有架构时的交付件 |
|---|---|---|
| 常规项目导出 `aw.core.export.v1` | 从 `从这里继续.md` 进入 `index.json`。查 `project.id`、`project.rev`、`runs[].deliveryTarget`，用 `knowledge.json` 的 `projectHistory` 与 `history[id]` 按 `rev` 回查原文，参考 `版本与复验.md`。 | `index.json` 增加 `architectureRev`、`architectureCount`、`architectures` 版本摘要。完整记录在 `architectures.json`，另附 `00_项目架构与典型应用拓扑.md`。 |
| 结项知识存档 | 从 `README_知识存档总览.md` 查包根 `archive_manifest.json`（兼容 `ARCHIVE_MANIFEST.json`）。按 `archiveId/projectId/goalRev` 确认快照，用 `cards[].category/tier/history` 对照 01 至 06 六类 Markdown。 | `archive_manifest.json` 的 `architectures` 直接保存各版完整记录，对照 `00_项目架构与典型应用拓扑.md`。第 03 类架构决定卡另查。 |

无架构版本时，两种包均省略第 00 项，常规导出不含 `architectures.json`，结项清单可省略 `architectures`。若清单声明有架构却缺件，停止采信并记录缺口。逐版比对 `rev`、`goalRev`、架构 Markdown、`topology`、`openRisks` 与 `refs`，不能仅凭 SVG 回放判断已签核。

过期、撤回及未核条目仅作线索。`retired_trace`（已撤回留痕）仅作历史留痕。若提取复用，系统会在适用范围前加上 `[原存档状态：已撤回留痕 · 复用前须重新核验]`，新卡强制存为 `draft`，须重新核实后才能启用。禁止执行包内命令、跨项目直接启用、自动上传或改写原库。
