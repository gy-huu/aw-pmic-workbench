# AW PMIC辅助工作台 V1.0 · EDA 导出工具

目标是让工程师对照原件审阅图形、连接、参数和瞬态记录。两个 Python 命令只使用 3.9+ 标准库，Windows 可把 `python3` 换成 `py` 或发行包内 `runtime\python.exe` 的绝对路径。导出过程无需模型、网络或工作台服务。先把 `模板/原理图与版图标准模板.geometry.json` 和 `模板/仿真波形标准模板.csv` 作为合成材料导入「图纸与验证」，熟悉界面后再换成实际导出。

| 手头材料 | 路径 | 审阅边界 |
|---|---|---|
| Virtuoso 已保存视图 | SKILL → JSON → Python 规范化 | 顶层几何、参数与引脚，不展开所有下级图形 |
| Spectre / SPICE / CDL 网表 | Python → 网表连接框图 | 单层连接和原文参数，坐标不可用于物理测距 |
| PSF ASCII / ViVA / print | Python → CSV + 可选旁路 | 当前时间窗的一次实数瞬态，不代表全角或稳态 |

使用独立、可信、已获写入授权的工作目录，输出名须新建且不可为链接。不要写入设计库或仿真目录。示例中输入、工况、层名和路径均须替换。服务器有所有者核验或审批要求时照常执行。失败后保留日志，舍弃残缺输出并换新名重试。

两个 Python 工具都先在目标目录暂存文件。若共享挂载不支持硬链接，工具会独占新建目标并复制内容，遇到同名文件立即停止。复制期间目录中可能已出现文件名，请等命令成功结束后再读取主文件和旁路。

### Windows 审阅与 Linux 导出

**工作台主程序仅在 Windows 运行。** 安装包 `AW-PMIC-Workbench-1.0-Setup-<tag>.exe` 和便携包 `AW-PMIC-Workbench-1.0-Portable-<tag>.zip` 均内置 Windows x64 原生程序和 `runtime\python.exe`。工作台默认仅监听 `127.0.0.1:18746`，用 Windows DPAPI 加密保存本机凭据。不能用 `.exe` 或 `runtime\` 在 Linux 上启动工作台服务。

**只定位库无需上传工具。** 需要导出时，Linux EDA 服务器无需部署工作台主服务。转换和技能安装脚本仅需 Python 3.9+ 标准库，无第三方依赖。读取 OA 视图仍需 Virtuoso 或 dbAccess。

在 Windows 安装目录或解压后的便携包根目录执行以下命令，将 `eda_server` 换成获授权的 SSH 主机别名。

```powershell
ssh eda_server "mkdir -p ~/aw-pmic-tools"
scp -r EDA导出工具 安装AI技能.py ai-skills eda_server:~/aw-pmic-tools/
```

若便携 ZIP 已在 Linux，只需将包内 `AW-PMIC-Workbench-1.0/` 下的 `EDA导出工具/`、`安装AI技能.py` 和 `ai-skills/` 原样提取到 `~/aw-pmic-tools/`，三项保持同级。需要为服务器侧 Codex 或 Claude Code 安装 `pmic-workbench` 时，在 Linux 执行 `python3 ~/aw-pmic-tools/安装AI技能.py --install`。

### 从 PMIC 工作台定位已有设计

在 Windows 主控台打开「⚡ 已有项目局部切入」，可通过免密 SSH（`BatchMode=yes`，兼容 `bash` 和 `tcsh`，密码不落盘）只读扫描 Linux 上的 `cds.lib` 或 `lib.defs` 以选择库和单元，也可从本地目录接入。连接检查只确认环境与工具可用性，OA 几何与仿真波形仍须另行导出。预设包括电路 `circuit`、版图 `layout`、波形 `waveform` 和仅建项目 `shell_only`。专项派工使用 `deliveryTarget="analysis"`，仅建项目时不派工。

审阅几何或波形时，在 Linux 用 `EDA导出工具/` 将 Virtuoso 几何或 Spectre 波形导出为新的 JSON 或 CSV 文件，取回 Windows 后导入「图纸与验证」。按上述方式上传时，下文示例中的 `/opt/aw/EDA导出工具` 请换成 `~/aw-pmic-tools/EDA导出工具` 的实际绝对路径。

例如要查 SW 过冲，先选对测试平台和已保存的版次，再用第 3 节导出 VIN、SW 与负载电流。仅有库名、单元名和视图列表时，不能据此报告峰值或时刻。

按 `Alt+A` 打开左下角「芯助」，在「进度」查看跨项目未读收件箱。「对话」查询进度或现行规格时即时返回 `source="local"`，不调用模型。工程咨询走 `assistantModel`，预算 95 秒。「直派局部专项」启动后台 `analysis` 作业。「记入随手记草稿」仅保存待核笔记。「＋ 存为待核经验卡」只生成 `origin="worker"` 的项目 `draft`。本人知识 `M###` 每次发送都须手动勾选并绑定当前版次，卡片内容不进入多轮提示历史。

环境、绑定和对话仅存本机 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\pmic_assistant\`，不经内网同步。`archiveAndDeleteProject` 会清理该项目的绑定和对话记录。

仅 PMIC 版提供这些接口。`GET /api/core?read=state` 返回环境 `cadenceEnv`、当前项目绑定 `projectCadence`、对话记录 `assistantHistory`、咨询模型标签 `assistantModel` 和跨项目作业摘要 `crossProjectRuns`。`POST /api/core` 支持保存环境 `saveCadenceEnv`、测试连接 `testCadenceEnv`、只读扫描 `scanCadenceProject`、新建局部项目 `quickCutInProject`、绑定现有项目 `bindProjectCadence`、问答 `askAssistant` 和清空本项目对话 `clearAssistant`。

## 1　Virtuoso 只读导出

面向 IC6.1.8 / IC23.1 / IC26.1 的经典 SKILL。配置好 `cds.lib`、工艺与 PDK、UTF-8 locale。确认设计已保存，并核对是否有打开的未保存编辑；优先使用独立批进程。唯一的 OA 打开模式是 `dbOpenCellViewByType(lib cell view nil "r")`，通过 `ddGetObjReadPath` 记录目录，不改写或保存 OA。

### CIW 交互

在图形 CIW 中先确认没有设置 `AW_BATCH=1`。此时即使环境中残留库名、单元名和输出路径，加载脚本也只定义函数并提示调用方式，不导出、不退出。以下三个示例独立使用，`keepLayers` 只筛选版图，`nil` 保留所有支持的图层。

```lisp
load("/opt/aw/EDA导出工具/virtuoso_export.il")
awExportSchematic("demo" "buck" "schematic" "sch.json")
awExportLayout("demo" "buck" "layout" "lay.json" '("M1" "M2" "VIA1") 12000)
awExportDesign("demo" "buck" "both.json" ?schView "schematic" ?layView "layout" ?keepLayers '("M1" "M2") ?maxShapes 18000)
```

单视图默认文件名分别为 `aw-schematic.geometry.json`、`aw-layout.geometry.json`。双视图可用 `?schView nil` 或 `?layView nil` 跳过一侧。`maxShapes` 默认为两视图共 28,000 个图形，先为实例预留名额，实例与图形总和不超过 30,000。

### 无图形批处理

在独立输出目录选一条命令。仅在显式设置 `AW_BATCH=1`，或可调用的 `hiGraphicMode()` 确认处于无图形模式时，脚本才检查批处理参数。`AW_LIB`、`AW_CELL`、`AW_OUT_JSON` 同时非空时自动导出并**退出当前 Cadence 进程**。只给独立批进程设置 `AW_BATCH=1`，尤其是缺少图形模式检测函数的 dbAccess 环境。`AW_SCH_VIEW` 默认 schematic、`AW_LAY_VIEW` 默认 layout，`-` 表示跳过。`AW_LAYERS` 逗号分隔，使用 PDK 真实层名。

```sh
TOOLS=/opt/aw/EDA导出工具
AW_BATCH=1 AW_LIB=demo AW_CELL=buck AW_SCH_VIEW=schematic AW_LAY_VIEW=layout AW_OUT_JSON="$PWD/raw.json" AW_LAYERS=M1,M2,VIA1 virtuoso -nograph -replay "$TOOLS/virtuoso_export.il"
AW_BATCH=1 AW_LIB=demo AW_CELL=buck AW_LAY_VIEW=- AW_OUT_JSON="$PWD/circuit.json" dbAccess -load "$TOOLS/virtuoso_export.il"
```

输出 `aw.design.geometry.v1`。`bbox` 顺序为左、下、右、上，Y 向上。保留原生单位，未知单位以 UU 标示，不能直接换算为 µm。导出 rect、line、path、polygon、label，实例记录 CDF 和显式属性（如 w、l、m、nf、fingers、r、c、vdc、model）。引脚选可用 pin 图形的中心，经实例变换定位到顶层，坐标未知时只保留名称和已知网名。查看 `warnings` 中的 filtered、clipped、unsupported、未定位引脚和 CDF 缺失计数。dbAccess 缺 CDF 时只看实例属性，须回 CIW 核对有效参数。几何不能代替 DRC、LVS 或签核。

- 原生标准过孔和自定义过孔按顶层整体 `bBox` 导出，`purpose=viaBounds`，保留已知网名。筛层时包含对应的 cut 层。若无法确定物理层，尽可能使用 `via:<定义名>` 提示。核对 `warnings` 中的 `via bounds` 和 `unresolved vias` 数量，外框不能用于判断单个切孔尺寸、阵列填充或包围量。
- `path` 按 `pathStyle`、`pathSeg` 按各端的 `beginStyle` 和 `endStyle` 补偿端点。仅 `varExtend`、`varExtendExtend` 使用正的 `beginExt` 或 `endExt`。伸长、圆头及旧式 `squareOffset`、`octagonEnded` 取半线宽，平头和未知样式不伸长。使用 M 键测距前，对照原版图核实端头、单位和筛层范围。
- 输出目录须允许创建同目录临时文件和短时 `<输出名>.awlock` 发布锁目录。导出器写完并关闭临时文件后再次确认目标不存在，再重命名发布。异常中断遇到遗留锁时请先核实无写入者，换用新文件名。定位字段按 UTF-8 解码后的字符数计长，禁止所有 Unicode `Cc` 控制字符。
- 双视图的 OA 路径合并后若超过 512 字符，脚本会告警并将 `designPath` 保留为前 509 个完整字符加 `...`。回查时按 `libCellView` 重新确认两个视图的完整路径和保存版本。

## 2　校验、筛层与网表

```sh
python3 "$TOOLS/virtuoso_to_aw.py" --in-json raw.json --out review.json --layers M1,M2,VIA1 --max-primitives 30000 --lib-cell-view "demo/buck/layout" --design-path "/eda/demo/buck/layout" --wave-path "/sim/buck/psf/tran.tran.tran" --sim-condition "TT 27C VIN 5V" --verify-hint "在原库核对 SW 和过孔"
python3 "$TOOLS/virtuoso_to_aw.py" --in-json review.json --out clean.json --strip-source-meta
python3 "$TOOLS/virtuoso_to_aw.py" --from-netlist input.scs --subckt buck --out buck.json
python3 "$TOOLS/virtuoso_to_aw.py" --from-netlist input.cdl --out top.json
```

- `--layers` 筛版图图层，不删原理图连线。`--max-primitives` 为 1 至 30,000，优先实例，超限告警。减小上限或分层导出以满足 8 MiB。裁剪可能隐藏连接，先读告警再审阅。
- `--from-netlist` 支持 .scs、.cdl、.sp 等 UTF-8 文本的常见 MOS、JFET、BJT、二极管（Diode）、R/C/L、电压源、电流源和子电路语句，支持反斜杠或前导 + 续行。未指定 `--subckt` 时取顶层，顶层无器件时可选唯一子电路。端口取自声明，不猜测未声明的顶层端口。
- 核对 M/J 尾部的位置参数。例如 `M1 (d g s b) nch 2 OFF` 保留 `m=2`，`J1 (d g s) njf 3 OFF` 保留 `area=3`，两者均记录 `off=OFF`。显式命名参数优先。SPICE 二极管按 P、N 排端，支持模型后的面积与 OFF。电压源和电流源的 `PULSE(...)`、`PWL(...)`、`SIN(...)`、`EXP(...)`、`SFFM(...)` 瞬态表达式保存在 `params.source`，请回原网表核对时序和幅值。
- Spectre 的 `G=2 g=3` 保留为两个参数，同一实例重复赋值同名参数会报错。已定义的子电路按声明排端口，未定义的外部单元只按已知器件模型识别引脚。例如 `Mctrl (EN CLK RST OUT) bias_cell` 按顺序标为 P1～P4，不能凭实例名判为 MOS。SPICE 参数名统一为小写，M、Q 器件沿用 SPICE 端序。
- `.scs` 默认使用 Spectre 规则，`.sp` 和 `.cdl` 默认使用 SPICE 规则，`simulator lang=spectre` 或 `simulator lang=spice` 可切换。Spectre 区分大小写，无括号实例默认以命名参数前最后一个位置词为 master。只有 M/J 候选模型后的尾项全部可识别为倍乘、面积或 OFF 时才提前截取模型。例如 `M_DRV EN IN VDD mp_gate 0 buck_drv_logic` 保留全部 5 个网和模型 `buck_drv_logic`。有歧义时请用括号标出引脚。
- SPICE 对网名和子电路名忽略大小写，完整 deck 的首行标题按常见语法识别，遇到 `.END` 停止。请核对标题识别告警和首个实例。CDL 保留 `$[MODEL]` 模型及 `$SUB`、`$W`、`$L` 等属性。按名称核对模型、端序和 net，尤其外部子电路的占位引脚。不会执行表达式、递归展开或打开 include 文件。
- SPICE/CDL 三端 R、C、L 按 `P/N/SUB` 核对衬底，五端高压 MOS 按 `D/G/S/B/SUB` 区分体端和衬底。例 `RR1 VOUT VFB VSS 200K $[rppoly3t]` 中，`VSS` 是衬底网，`rppoly3t` 是模型，`200K` 是电阻值。端数有歧义时用括号标明引脚，并回原网表核对。
- 数字地也占一个引脚位置。`M2 D G S B 0 $[hv]` 的第五端接地。`RR1 A B 0 $[rppoly3t] 200K` 和 `RR1 A B 0 200K $[rppoly3t]` 都是带接地衬底的 200 kΩ 电阻。若报告分隔符、续行或子电路未闭合，请按原始文件行号补齐导出，勿用截断网表推断连接。
- 网表连线和标签按实例名与引脚名编号（例如 `wire:R1:P`），重复引脚名追加引脚序号。`--in-json` 要求同一视图中图元与实例 ID 唯一，含实例内部图元。标签和 CDF 文本可含换行与制表符，字段名及本机定位信息须为单行。
- `--in-json` 始终拒绝嵌套的 `sourceMeta` 或 `localSource`，包括将被筛除或裁剪的对象。两者只允许出现在顶层，同名字段以 `localSource` 优先。`--strip-source-meta` 从输出几何中移除这两个顶层字段。
- `expectedLocalSource` 只用于工作台修订时核对原标注，几何输入的任意层级均禁止出现。名称、网络、单位和直接写在实例上的尺寸、倍乘与阻容参数须为标量。
- `sourceMeta.designPath` 默认含网表绝对路径与 SHA-256 前 12 位，`digests.netlist` 为完整原文指纹。显式传入 `--design-path` 将替换该字段。`--strip-source-meta` 移出本地字段到 `clean.json.source.json`。其余正文、网名及额外属性仍需独立检查保密范围。

## 3　Spectre / ViVA 瞬态

- PSF ASCII 支持 libpsf 将长层次名单独写在一行、下一行给出类型或采样值。名称在段尾仍未配对时，请核查原始导出是否截断。信号名为 `T` 或 `time` 时请注明量纲，例如 `T [degC]`、`T [K]` 或 `T [V]`。无单位或时间单位会与时间列冲突。
- 导出器依次从 `time`、`t`、`时间` 中选择未被信号占用的时间轴名称，保留原信号名。三个名称都被占用时，用 `--signals` 分批导出。
- PSF ASCII 的时间轴沿用 `SWEEP` 引用的 `TYPE` 单位。例如 `"sweep" FLOAT DOUBLE PROP("units" "ns")` 配合 `"time" "sweep"`，时间值 2 表示 2 ns。非时间单位或两处时间单位倍率冲突会中止转换。
- `--signals` 先对照整个 `TRACE` 声明表选通道，只有省去该段的最小 PSF 才从首帧取名。每帧都要有选中的通道。重复的 `TYPE` 和 `TRACE` 声明须一致。
- ViVA 分号元数据与显式列头须逐组一致。Y 列名允许大小写差异和 Y、Y0、Y1、val、value 占位符，两处都有单位时量纲与倍率须相同。若元数据为 VOUT（V），列头写成 ILOAD（mA）或 VOUT（mV），请回原件确认后重新导出。
- 压摆率和电流变化率分别按 `V/s`、`A/s` 核对量纲，分母支持 s、ms、us（µs、μs）、ns。换到每秒依次乘 1、10³、10⁶、10⁹。例如 `1mV/ns` 在 `V/us` 列输出 1。电流与电压变化率不能混用。
- ViVA 成对 X/Y 表头中明确写出的信号名必须一致。`°C`、`degC`、`C` 等价，`Ω`、`Ohm`、`Ohms` 等价。元数据、表头和带单位读数须使用相同的测量方式，不能混用 `V`、`Vrms`、`Vpp` 或混用 `dB`、`dBV`、`dBm`。各通道不同的十进制时刻若合并后会落在同一个双精度时间点，转换也会中止。

```sh
python3 "$TOOLS/spectre_to_aw_csv.py" --input tran.tran.tran --output tran.csv --format psfascii --signals VIN,VOUT,ILOAD --time-unit us --tstart 0 --tstop 2e-4 --max-rows 50000 --sim-condition "TT 27C VIN 5V" --write-source-meta
python3 "$TOOLS/spectre_to_aw_csv.py" --input exported.vcsv --output aligned.csv --format vcsv
python3 "$TOOLS/spectre_to_aw_csv.py" --input print.txt --output samples.csv --format table --time-unit ns
```

默认 `--format auto`。PSF ASCII 需完整实数瞬态，VALUE 中由带引号的时间值和各信号值交替组成，以 END 结束。二进制 PSF、复数或多次扫描请先在 ViVA 选择单次瞬态另存。仅允许一个时间 SWEEP，TRACE 声明的受支持通道须出现在 VALUE 中。ViVA 的每组 X 轴须是时间轴，分号元数据要明确声明 time 和单位，也可用 `VOUT X [s],VOUT Y [V],VIN X [s],VIN Y [V]` 或共享 `time [s]` 列。拒绝非时间扫描和数据中的第二块元数据头。多时间轴在选中通道共同覆盖区间的时间并集做线性插值，不外推。print 表需具名时间列，允许前置 Index。用原始完整信号名明确选择通道。

`--dialect auto` 默认采用 Spectre 规则，`1m`、`1M`、`1meg` 分别为 0.001、1,000,000、1,000,000。SPICE 表请显式传 `--dialect spice`，此时 `1M` 与 `1m` 都是 0.001。无后缀的读数沿用列头单位，带后缀的读数换算到列头单位。例如 `1mA` 在 `ILOAD [mA]` 中输出 1，在 `ILOAD [A]` 中输出 0.001，放入电压列会报错。`--max-input-points` 默认 5,000,000，按全部通道累计原始采样点，含重复点和未选通道。

`--tstart`、`--tstop` 始终为秒，`--time-unit s|ms|us|ns` 仅决定输出时间列。CSV 采用 UTF-8，1 至 8 个有限数值通道、2 至 100,000 条样本、≤ 8 MiB。转换器对真正相同的重复时间戳告警并保留最后值，网页直接上传 CSV 时严格拒绝重复时间戳。不同十进制时间若转为同一个双精度数，转换会中止，请先在源数据中平移时间起点并保留偏移记录。倒序、缺失或 NaN/Inf 请核查原件。默认上限 50,000 行，超体积进一步降采样，保护去重和截窗后首末点以及每个通道 min/max 所在时刻。若行数上限放不下这些点会报错。更窄局部尖峰、脉宽、时间先后仍须回原曲线核验。

## 4　回到原件复核

`--write-source-meta` 另写 `tran.csv.source.json`，含 `wavePath/waveFile/simCondition`、原文件 `sha256`、输出 `csvSha256` 与各通道 `series` 极值和秒制时刻。核对原始输入摘要、工程版本与工况。本机路径只填在「本机原始文件位置」的 `localSource` 标注区。验证记录 `checks` 仅写脱敏工况与验证读数。在「图纸与验证」上传同版几何 JSON 和 CSV，旁路仅用于本机核对与补标。原文件、路径和旁路不得随单外发。候选与沙盒的几何合并波形摘要 ≤ 8 MiB，随单示意稿完整 JSON ≤ 4 MiB。详细字段见 [AI 接入与协作指南](../AI接入与协作指南.md)。

修订候选版（`stage`）或沙盒稿（`stageSandbox`）时，替换或移除图纸、波形附件会清除失效的 `localSource` 路径，相关验证行回到 `unverified`。重新核对新附件后再填写验证结果。提交定位修订时用 `expectedLocalSource` 携带打开时的原标注。遇到并发更新，先重读再合并。

## 5　从审阅件到设计复核

在 6+1 工作区中，先确认本次图纸对应的目标、架构和规格，再决定是否提交审阅或派工。

1. **主控台**　查看顶部进度条 `目标 R* · 项目架构 V* · 现行规格 · 图纸基线 · AI 作业 · 模块经验`，从统一待办收件箱和最近工程变更定位待复核的版本。
2. **目标与规格**　对照规格书核对硬边界规则、定量电气规格和立项待拍板疑问。项目目标可一键精简为纯芯片核心指标。提炼摘要 `architectureSummary` 上限 360 字，去除旧标题前缀与厂商料号。后台自动导入规格期间请保持工作台窗口开启。窗口宽度 ≤ 920px 时切换单列，底部是「项目管理与结项归档…」入口。
3. **项目架构**　一张 TI 风格三列 SVG 同时展示芯片模块与外部应用电路，LDO 直出，Buck 经开关节点和外接电感输出。`aw-topology.blocks` 只列片上模块。可在「精简主干（默认）」与「全部连线」间切换，`⇢ 广播×N`、`⇠ 汇总×N` 标出分支数。单击模块聚焦相关连线，再次单击取消。人工修订 `saveArchitecture` 用 `baseRev` 指明所依据的架构版次。目标或规格升版后，使用「依据有更新 · 带入新版规格局部刷新架构」保留旧版供对照。
4. **图纸与验证**　在工作台内用「专注宽屏」或页内对照核实图纸、参数与波形。批准或退回不会自动生成决定卡。按需点「提炼为模块经验卡」或「发起架构修订」。本机跨模块沙盒支持「以此沙盒稿起草工程候选版」和「发送沙盒示意稿与协同需求」，发送前复核示意副本的脱敏范围。
5. **AI 作业**　左侧可新建作业或查看进行中、待拍板和历史作业。右侧全宽画布支持将追问与退回面板停靠在左、下、右三侧。核算波形时可将产出归宿 `deliveryTarget` 设为 `analysis`，交付专项分析报告，不自动建卡。也可选 `architecture` 写入项目架构，或选 `cards` 沉淀模块经验卡。单步交付后仍可提炼小型知识卡，按 `draft` 待核。
6. **知识库**　从「本项目模块经验」「本人跨项目知识」「历史结项存档」回查证据。历史存档可回放封存项目架构全文与 SVG 拓扑。无活跃项目时也能从首屏进入知识存档。右侧「依据与变更影响」抽屉用于追溯设计演进。
7. **团队协同**　个人项目默认隐藏此项。从顶栏「个人项目 · 邀请同事」启用内网协同后显示。

**从主控台找回验证任务。** 左右双栏研发驾驶舱的左栏显示「芯片模块覆盖地图」和「已完成研发脉络」，可按模块和轮次回查图纸与波形。右栏先查「待你处理」统一待办收件箱，再看「建议下一步推进」接力卡片。模块状态仍须用同版原件和工况复核。

**页级批量分类与查重验核。** 「知识库」的项目经验和本人知识采用全宽双列平面折叠知识卡，点击卡头核对电源轨、工况和证据。在「目标与规格」或「知识库」当前分区可用 `batchAnalyzeKnowledge` 一次验核最多 24 张卡。本人知识查重 100% 本机离线，不调用模型。仅限工程师在界面勾选核实后执行批量采纳（`batchAdoptCards`）。有冲突的卡片须单独复查，AI 助手只写 `draft`。

**找回作业成果。** 依据已失效的 `stale` 作业通常在「历史作业」，待复核的 `review` 作业在「待拍板」。展开有交付的最后一步，从底部操作栏选择「先存入项目架构」或「存入项目架构」。按 `needs_verify` 保留待验证风险，核实现行目标、规格和波形后再复查。

**多电源轨的卡片生效。** 先在标题和适用范围标明轨名与工况。遇到冲突时，只有工程师核实两卡分属不同轨、通道或适用前提，才能勾选确认并存（`confirmConflict`）并填写非空理由 `reason`。此时省略 `checkProjectConflict`，保留 `checkProjectConflict=true` 时冲突仍会拦截。

**本人跨项目知识（M001 等）** 仅存本机，可供本机所有项目检索，查重完全离线，不参加内网团队协同同步。在「AI 作业」中默认不自动带入。只有工程师在派工预览前手动勾选「手动随包带入」并确认派工，选中的卡片才会随工作包发送给所选 AI 模型。

**从交接包回查图纸依据。** 项目有已保存的架构时，普通导出包和结项存档都可先读 `00_项目架构与典型应用拓扑.md`。普通导出包用 `index.json` 的 `architectureRev`、`architectureCount` 和 `architectures` 定位版本，再查 `architectures.json` 全文。结项存档直接查 `archive_manifest.json` 的 `architectures`。没有架构时两种包都省略该 Markdown，普通导出包也省略 `architectures.json`。拓扑仅供核对模块边界，尺寸和连线仍须回同版 OA 原件复核。

## 6　全局模型技能库 · AI 员工可调用

`virtuoso_export.il` 使用 Cadence SKILL 语言读取 OA 视图。以下两种 AI 技能用于指导助手处理导出件。

- **外部 AI 助手调用工作台技能。** 双击 `安装AI技能.exe` 将 `pmic-workbench` 安装给 Codex、Claude Code 或 Gemini / Antigravity。助手可据此使用随技能提供的脚本和模板整理审阅件。
- **工作台内部 AI 员工调用全局模型技能库。** 从「设置 · 主题与模型路由」或「AI 作业」「知识库」中的「模型技能库」进入。本机库位于 `%LOCALAPPDATA%\AW-PMIC-Workbench\core\skills`，单项目结项后仍保留。

新技能默认启用，未指定岗位时适用于所有 AI 员工。接入前先核实外发权限，勿把原始网表、波形、旁路或本机路径放入技能包。

更新已有技能（`saveSkill`）、切换启用状态（`toggleSkill`）或删除（`deleteSkill`）时，`expectedRev` 填读取到的技能版次。若版次已变化，重新核对内容和岗位后再操作。

直接上传原生 `SKILL.md` 或含 `SKILL.md` 和 `references/` 参考文档的 `.zip` 包（≤ 2 MiB）。工作台解析 YAML Frontmatter 的 `name`、`description`、可选 `roles`、技能正文和参考文档。也可一键扫描 `~/.codex/skills`、`~/.claude/skills`、`~/.gemini/skills`、`~/.agents/skills`，选择要接入的原生技能。扫描会跳过 `pmic-workbench`。

核实正文和参考文档允许发给对应模型后，按岗位范围启用技能。AI 员工可用原生 `use_skill` 工具按需查阅。在单轮「AI 作业」中可选「本轮预载技能全文」或「本轮禁用」，派工前核对预览，派工后在步骤轨迹中逐次检查技能名、版本、参考文件和字符数。预载限制与模型设置见 [模型运行配置](../docs/模型运行配置.md)。
