# AW PMIC辅助工作台 V1.0

面向电源管理芯片（Buck / Boost / LDO / 多轨 PMIC）全流程研发的本地 Windows 辅助工作台。以**项目硬边界与定量规格**为标尺，串联顶层芯片架构规划、AI 多岗位分工与独立复核、Virtuoso 原理图/版图与 Spectre 仿真波形对照审阅，以及「项目模块经验 ↔ 本人跨项目知识」双向沉淀。

---

## 一、开箱即用下载（推荐 · 免配 Python 无黑框桌面版）

如果你使用 **Windows 10 / 11 (x64)**，希望获得**双击即装、桌面图标启动、系统托盘常驻、零 CMD 黑框**的完整体验，请直接前往本仓库右侧 **[Releases](https://github.com/gy-huu/aw-pmic-workbench/releases/latest)** 下载已内置独立 Python 3.12.10 + `pypdf` 运行时的正式发行包（体积约 10.6 MB，无需本机预装 Python）：

| 发行件 | 适用场景 | SHA-256（`v1.0-fa15000` / `fa15000`） |
| :--- | :--- | :--- |
| **`AW-PMIC-Workbench-1.0-Setup-fa15000.exe`** | **标准单文件安装程序（推荐）**<br>一键安装至 `%LOCALAPPDATA%\Programs\AW-PMIC-Workbench`，自动创建桌面/开始菜单快捷方式并支持保留用户数据库的平滑升级与卸载 | `c06f7c15ab493a1ac7ed1e6827ac3d03294b1323969abac2535b10e8c2c100fc` |
| **`AW-PMIC-Workbench-1.0-Portable-fa15000.zip`** | **免安装绿色便携包**<br>解压至任意本地普通目录后双击 `PMIC辅助工作台.exe` 即可运行 | `2f5c497faafc833711c9146811bf5e15d1ff150aab7c1659cd9a593a62490299` |

> **AI 模型调用说明**：工作台的界面交互、本地图纸/波形审阅、离线文档预提取、知识库本地查重与 EDA 导出脚本**开箱即用**；执行「AI 提炼规格书 / AI 派工研发」时，需本机已登录 **OpenAI Codex CLI**，或在工作台右上角「模型与运行配置」中填入你自己的 **Google Gemini API Key**（经 Windows DPAPI 本机加密存储）。

---

## 二、核心特性

1. **`6+1` 芯片研发工作区与四层工程边界解耦**
   - **主控台**：全链路生命周期进度条 + 左右双栏芯片研发驾驶舱（顶层模块覆盖地图 🟢已进验证 / 🔵已沉淀 / ⚪待设计、已完成研发脉络、紧凑待办收件箱与下一步一键接力）。
   - **目标与规格**：0 秒立项后台提炼 PDF/Word 规格书（保留 `[p.页码]` 溯源），自动剥离竞品料号与市场包装语，将**硬边界规则（常驻随附派工）**、**定量电气规格（验收标尺，不混入跨项目经验库）**与**立项待拍板项**严格分层。
   - **项目架构**：版本化管理全芯片系统架构详述与 **TI 数据手册级 4-Zone 交互式原理框图 SVG**（片外输入 + 片内四色功能分区 + Buck/LDO 自适应片外输出网络，支持精简主干/全部连线切换、点击高亮信号流及按模块边界一键派工）。
   - **图纸与验证**：宽屏审阅 Virtuoso 原理图/版图几何 JSON（支持两段式测距标尺）与 Spectre 瞬态波形 CSV，支持单独标注本机 OA/波形原件路径（`localSource` 严格留存本机不外发）。
   - **AI 作业**：明确区分 `系统架构总览` / `模块经验卡` / `专项分析报告` 三态产出归宿；配备左/下/右三向伴随式追问与退回面板（划选报告原文一键引用，不遮挡正文）；目标升版时支持一键抢救在途或旧版成果。
   - **知识库**：100% 全宽双列折叠索引卡，支持**页级批量分类查重/冲突检测与单事务原子采纳**、多电源轨（`Buck1/Buck2`、`LDO1/LDO2`）识别，以及「项目经验（`K###`）↔ 本人跨项目知识（`M###`）」双向转化与结项归档回放。
   - **团队协同（`+1` 按需开启）**：单人项目默认隐藏保持极简；开启后支持公司局域网内免证书对等加密配对、模块职责域强锁、点图提需求单与自动打包移交。
2. **只读 Virtuoso / Spectre 轻量转换工具链（[`EDA导出工具/`](EDA导出工具/README.md)）**
   - `virtuoso_export.il`：经典 Cadence SKILL 只读打开（`"r"`）OA 原理图与版图导出脱敏几何 JSON。
   - `virtuoso_to_aw.py`：几何 JSON 校验/筛层，以及 `.scs / .sp / .cdl` 网表直接生成连接框图（支持三端带衬底阻容与五端高压 BCD LDMOS）。
   - `spectre_to_aw_csv.py`：PSF ASCII、ViVA `.vcsv` 与 print 表格转标准瞬态 CSV（保护极值点降采样，支持电学与温度通道）。
3. **原生 `SKILL.md` 全局技能库与外部 AI 接入**
   - 工作台内置全局模型技能库（支持导入 `SKILL.md` / `.zip` 或一键接入本机 `~/.{codex,claude,gemini,agents}/skills`），内部 AI 员工可通过 `use_skill` 按需调用。
   - 双击 `安装AI技能.exe`（或运行 `py -B -X utf8 安装AI技能.py --install`）可一键将 [`pmic-workbench`](ai-skills/pmic-workbench/SKILL.md) 技能安装至本机 Codex / Claude Code / Gemini 客户端。
4. **严格的数据主权与本机隔离**
   - 服务仅绑定回环地址 `127.0.0.1:18746`（开启局域网协同前绝不监听外部网卡）；
   - 用户项目 SQLite 数据库、规格书快照与加密密钥库独立保存在 `%LOCALAPPDATA%\AW-PMIC-Workbench`，源码升级或重装均完整保留既有工程资产。

---

## 三、从源码运行与自行离线编译安装包

### 1. 从源码直接运行（需 Python 3.11+）

```powershell
# 可选：安装 pypdf 以获得最佳 PDF 规格书页码与表格文本提取效果
py -3 -m pip install pypdf

# 环境完整性自检
.\打开PMIC辅助工作台.cmd diagnose

# 启动 PMIC 辅助工作台（监听 http://127.0.0.1:18746）
.\打开PMIC辅助工作台.cmd
```

### 2. 自行编译 Windows x64 原生无黑框桌面安装包

在 **Windows 10 / 11 + 64 位标准 CPython 3.12（基础环境已安装 `pypdf`）** 下，无需安装 Visual Studio，直接调用系统自带 `.NET Framework 4.x` 编译器离线打包：

```powershell
py -B -X utf8 联调/生成PMIC桌面软件.py --source . --out-dir dist --tag v1.0.0
```

执行完成后将在 `dist/` 下生成经过 PE 子系统、CRC 与全文件 `SHA256SUMS.txt` 校验的 `Setup.exe` 与 `Portable.zip`。

---

## 四、仓库结构与指南导航

- [`工程师使用指南.html`](工程师使用指南.html) / [`docs/PMIC工程师使用指南.md`](docs/PMIC工程师使用指南.md)：面向芯片设计工程师的完整图文与公式复算操作手册（无外链离线可用）
- [`AI接入与协作指南.md`](AI接入与协作指南.md) & [`ai-skills/pmic-workbench/`](ai-skills/pmic-workbench/SKILL.md)：面向外部 AI 编程助手的接入协议与数据契约
- [`EDA导出工具/`](EDA导出工具/README.md)：Virtuoso SKILL 导出脚本、网表转换器、Spectre 波形转换器与标准模板
- [`docs/模型运行配置.md`](docs/模型运行配置.md)：Codex CLI 与 Gemini API 多级模型路由及推理强度说明
- [`员工工作台/`](员工工作台/)：42 个前后端核心运行时模块（纯 Python 标准库后端 + 原生零框架前端）与自动化测试套件
- [`桌面启动器/`](桌面启动器/)：Windows x64 托盘启动器、单文件安装器、卸载器与 AI 技能图形管理器的原生 C# 源码
- [`联调/`](联调/)：离线代码审计器、桌面发行包构建器与安装卸载回归测试
